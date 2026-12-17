"""Records to CSV all the time while the robot is picking, one file per clock hour.

<robot>_<date>_15-00.csv holds 15:00:00 up to just before 16:00:00, like the CCTV, and its
timestamp column counts seconds from 15:00:00. Writing starts a few seconds before a pick
and stops after idle_min without one; when picking starts again in the same hour, the same
file carries on. A second file for an hour (..._15-00_2.csv) is only made if the first
can't be carried on: the channels changed, the clock went back, or the power was cut.

The sku column is filled on the first row and wherever the SKU changes.

These files are the only history PMTemp keeps: the History page reads them back. Data from
the simulator has SIM in the file name, so it can't pass for real data. Next to a CSV is
<name>.idx (see history.py). Files from older versions, named continuous_... or
episode_..., may also have .svg (a thumbnail) and .keep (clean-up must leave it alone).
"""
import csv
import os
import re
import shutil
import threading
import time
from datetime import datetime

from .csvformat import META
from .history import FileIndex, index_path
from .picks import PickMeter
from .settings import recordings_dir, robot_code

FILE_RE = re.compile(r"^[\w.\-]+\.csv$")
PREROLL_S = 5.0         # ambient kept before the pick that starts the recording
FLUSH_S = 1.0           # how far behind live the file on disk can be
CLOCK_BACK_S = 5.0      # a clock stepping back by more than this starts a new file


def safe_path(name):
    if not FILE_RE.match(name or ""):
        raise ValueError("Bad file name")
    return os.path.join(recordings_dir(), name)


def for_name(text):
    return re.sub(r"[^\w.\-]+", "_", text).strip("_.-")[:80] if text else ""


def robot_tag(name):
    """The robot's name as used in file names and pick IDs."""
    return robot_code(name) or for_name(name) or "PikPak"


def pick_id(robot, t):
    at = datetime.fromtimestamp(t)
    return f"{robot}-{at:%Y%m%d-%H%M%S}-{at.microsecond // 1000:03d}"


def _keep_path(csv_path):
    return csv_path[:-4] + ".keep"


def _remove_sidecars(csv_path):
    for path in (csv_path[:-4] + ".svg", index_path(csv_path), _keep_path(csv_path)):
        try:
            os.remove(path)
        except OSError:
            pass


class HourFile:
    """The CSV being written. `index` is kept up to date as rows go in."""

    def __init__(self, t, names, robot, simulated, finished):
        """finished: {path: FileIndex} of files written earlier in this run."""
        top = datetime.fromtimestamp(t).replace(minute=0, second=0, microsecond=0)
        self.hour, self.robot = top.timestamp(), robot
        stem = f"{robot}_{'SIM_' if simulated else ''}{top:%Y-%m-%d_%H}-00"
        n = 1
        while True:
            path = os.path.join(recordings_dir(), f"{stem}{f'_{n}' if n > 1 else ''}.csv")
            if not os.path.exists(path):
                index = None
                break
            size = os.path.getsize(path)
            index = finished.get(path) or FileIndex.load(path, size)
            if (index and index.size == size and index.base == self.hour
                    and index.channels == names and index.end < t):
                break
            n += 1
        self.path, self.name = path, os.path.basename(path)
        self.sku = index.last_sku if index else None
        self.index = index.copy() if index else FileIndex(path, self.hour, [], names)
        self.saved_t = None        # time of the newest row that is on disk
        self.flush_at = 0.0
        self.file = open(path, "a", newline="")
        self.writer = csv.writer(self.file)
        if not index:
            self.writer.writerow(["timestamp", "human_time", "reading_number", *names,
                                  "solenoid_vacuum", "solenoid_eject", *META])

    def write(self, sample, sku):
        """Returns the pick's position in the index if one starts here, else None."""
        t, pressures, vac, eject, picked = sample
        ix = self.index
        ts = round(t - self.hour, 4)
        first = ix.rows == 0
        new_sku = sku if sku and (first or sku != self.sku) else ""
        if new_sku:
            self.sku = sku
        ix.rows += 1
        row_t = round(self.hour + ts, 4)   # as it reads back from the file
        if self.saved_t is None:           # the first row since the file was opened
            ix.spans.append([row_t, row_t])
        ix.spans[-1][1] = row_t
        started = ix.add_pick(row_t, self.sku) if picked else None
        self.writer.writerow([
            f"{ts:.4f}", datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            ix.rows, *pressures,
            "" if vac is None else vac, "" if eject is None else eject,
            new_sku, self.robot if first else "",
            len(ix.picks) or "", pick_id(self.robot, t) if picked else "",
        ])
        if t >= self.flush_at:
            self.file.flush()
            self.saved_t, self.flush_at = row_t, t + FLUSH_S
        return started

    def close(self):
        try:
            self.file.close()
            self.index.size = os.path.getsize(self.path)
        except OSError as e:
            print(f"[recorder] closing {self.name}: {e}")


class Recorder:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()
        self.file = None
        self.meter = PickMeter()
        self.on = False
        self.idle_min = 10
        self.last_pick_t = None
        self.retry_at = 0.0        # after a write error, when to try again

    # -- control --
    def configure(self, on, idle_min):
        self.idle_min = idle_min
        if on != self.on:
            self.on = on
            print(f"[recorder] recording while picking: {'on' if on else 'off'}")
            if not on:
                self.stop_all("turned off")

    def stop_all(self, why):
        with self.lock:
            self._finish(why)

    def shutdown(self, why):
        """PMTemp is about to exit: close the file so that it can be carried on afterwards."""
        self.on = False
        with self.lock:
            index = self.file.index if self.file else None
            self._finish(why)
        if index:
            self._save(index)

    # -- per sample (sampler thread) --
    def on_sample(self, sample):
        t, picked = sample[0], sample[4]
        if not self.on or self.engine.sampler.mode == "replay":
            return
        if self.file is None and (not picked or t < self.retry_at):
            return
        with self.lock:
            if not self.on:  # turned off a moment ago
                return
            try:
                if self.file is None:
                    for s in self.engine.sampler.snapshot(PREROLL_S + 1):
                        if t - PREROLL_S <= s[0] < t and len(s[1]) == len(sample[1]):
                            self._write(s)
                self._write(sample)
            except OSError as e:  # e.g. the card is full: stop, but keep sampling
                print(f"[recorder] could not write: {e}")
                self.retry_at = t + 60
                self._finish(f"could not write: {e}")
                return
            if picked:
                self.last_pick_t = t
            elif self.file and t - (self.last_pick_t or t) >= self.idle_min * 60:
                self._finish(f"no picks for {self.idle_min:g} min")

    def _write(self, sample):
        t, f = sample[0], self.file
        channels = [c["name"] for c in self.engine.sampler.channels]
        if len(channels) != len(sample[1]):
            return  # the channels are being changed right now
        if f is not None:
            last = f.index.end if f.index.spans else t - 1
            if f.index.channels != channels:
                self._finish("channels changed")
            elif t < last - CLOCK_BACK_S:
                self._finish("the clock went back")
            elif t <= last:
                return
            elif t >= f.hour + 3600:
                self._finish("end of the hour", over=False)
        if self.file is None:
            self.file = HourFile(t, channels, robot_tag(self.engine.settings.get()["pikpak_name"]),
                                 self.engine.sampler.simulated, self.engine.history.fresh)
            print(f"[recorder] writing {self.file.name}")
        started = self.file.write(sample, self.engine.sku.value)
        key = None if started is None else (self.file.index, started)
        if started is not None:
            self.engine.tests.on_pick(self.file.index.picks[started], self.file.sku)
        self._measured(self.meter.feed(t, sample[1], sample[2], key))
        if self.meter.released:
            index, i = self.meter.released
            self.engine.photos.on_release(index.picks[i], t)

    def _measured(self, done):
        for (index, i), result in done:
            index.set_result(i, *result)
            if self.file is None or index is not self.file.index:
                # The pick ran past the end of its file: save the index again
                threading.Thread(target=self._save, args=(index,), daemon=True).start()

    @staticmethod
    def _save(index):
        try:
            index.save()
        except OSError as e:
            print(f"[recorder] could not save the index of {index.name}: {e}")

    def _finish(self, why, over=True):
        """over: the recording stops here, rather than carrying on in the next hour's file."""
        f = self.file
        if f is None:
            return
        if over:
            self._measured(self.meter.flush())
            self.meter = PickMeter()
        self.file = None
        f.close()
        self.engine.history.put(f.index)
        print(f"[recorder] closed {f.name}: {why}, {f.index.rows} rows")
        cfg = self.engine.settings.get()

        def after():  # off the sampler thread
            self._save(f.index)
            self.cleanup(cfg["retention_days"], cfg["min_free_mb"])
        threading.Thread(target=after, daemon=True).start()

    # -- info --
    def active_index(self):
        """FileIndex of the file being written, up to the newest row on disk, or None."""
        with self.lock:
            f = self.file
            return f.index.copy(upto=f.saved_t) if f and f.saved_t else None

    def status(self):
        f = self.file
        return {"on": self.on, "file": f.name if f else None, "rows": f.index.rows if f else 0}

    def cleanup(self, retention_days, min_free_mb):
        """Delete recordings older than retention_days, then oldest-first while free space is
        below min_free_mb. Kept picks are files of their own, elsewhere. Returns the names deleted."""
        active = self.file.name if self.file else None
        files, deleted = [], []
        for entry in os.scandir(recordings_dir()):
            if entry.name.endswith(".csv") and entry.name != active and not os.path.exists(_keep_path(entry.path)):
                try:
                    files.append((entry.stat().st_mtime, entry.name))
                except OSError:
                    pass
        cutoff = time.time() - retention_days * 86400
        for mtime, name in sorted(files):
            if mtime >= cutoff and shutil.disk_usage(recordings_dir()).free / 1e6 >= min_free_mb:
                break
            try:
                os.remove(safe_path(name))
                _remove_sidecars(safe_path(name))
                deleted.append(name)
                self.engine.photos.cleanup(name)     # now, so that the space they free counts
            except (OSError, ValueError) as e:
                print(f"[recorder] could not delete {name}: {e}")
        if deleted:
            print(f"[recorder] clean-up removed {len(deleted)} file(s)")
        return deleted
