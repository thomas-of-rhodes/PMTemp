"""CSV recordings and their clean-up.

Two kinds can run at once:
- an *episode* (manual or scheduled): one file of a set length, named <robot>_episode_<time>.csv
- *continuous* ("record all the time while picking"): a file opens at the first
  pick (with a few seconds of ambient before it), rolls over at the first pick
  after split_min, and closes after idle_min with no picks. Files are named
  <robot>_continuous_<time>.csv.

These files are the only history PMTemp keeps: the History page reads them back.
Data from the simulator has SIM in the file name, so it can't pass for real data.

When the SKU being picked is known (from ROS1), it goes in the file name,
e.g. PP18_continuous_<time>__TE_regal_tomatoes_18_triplepick_ALDI_fulltray.csv, and
in a last "sku" column (filled on the first row only, to keep files small).
A SKU change closes the file and carries on in a new one, so each file holds
one SKU.

Next to a CSV there can be <name>.svg (thumbnail), <name>.idx (see history.py) and
<name>.keep (an empty file: clean-up must leave this recording alone).
"""
import csv
import os
import re
import shutil
import threading
import time
from datetime import datetime

from .csvformat import META
from .history import FileIndex, index_path, start_from_name
from .settings import recordings_dir, robot_code
from .thumb import make_thumb, thumb_path
from .workers import run

FILE_RE = re.compile(r"^[\w.\-]+\.csv$")
SKU_IN_NAME_RE = re.compile(r"__([\w.\-]+)\.csv$")
PREROLL_S = 5.0         # ambient kept before the pick that opens a continuous file
ROLLOVER_IDLE_S = 60.0  # on a SKU change, wait for the next pick if one happened this recently
FLUSH_S = 1.0           # how far behind live the file on disk can be


def safe_path(name):
    if not FILE_RE.match(name or ""):
        raise ValueError("Bad file name")
    return os.path.join(recordings_dir(), name)


def _for_name(text):
    return re.sub(r"[^\w.\-]+", "_", text).strip("_.-")[:80] if text else ""


def robot_tag(name):
    """The robot's name as used in file names and pick IDs."""
    return robot_code(name) or _for_name(name) or "PikPak"


def keep_path(csv_path):
    return csv_path[:-4] + ".keep"


def sku_from_name(name):
    m = SKU_IN_NAME_RE.search(name)
    return m.group(1) if m else None


def _remove_sidecars(csv_path):
    for path in (thumb_path(csv_path), index_path(csv_path), keep_path(csv_path)):
        try:
            os.remove(path)
        except OSError:
            pass


class Recording:
    def __init__(self, kind, names, minutes, reason, simulated, start=None, sku=None, robot="PikPak"):
        self.start = start or time.time()
        now = datetime.fromtimestamp(self.start)
        prefix = "continuous" if kind == "continuous" else "episode"
        stem = f"{robot}_{'SIM_' if simulated else ''}{prefix}_{now:%Y-%m-%d_%H-%M-%S}"
        tag = f"__{_for_name(sku)}" if _for_name(sku) else ""
        name = f"{stem}{tag}.csv"
        n = 2
        while os.path.exists(os.path.join(recordings_dir(), name)):
            name = f"{stem}_{n}{tag}.csv"
            n += 1
        self.kind, self.name, self.reason, self.sku = kind, name, reason, sku
        self.duration = float(minutes) * 60
        self.rows = 0
        self.nch = len(names)
        self.names = list(names)
        self.simulated = simulated
        self.robot = robot
        self.picks = []            # start times, as they read back from the file
        self.last_t = self.start   # time of the newest row
        self.saved_t = None        # time of the newest row that is on disk
        self.flush_at = 0.0
        self.file = open(os.path.join(recordings_dir(), name), "w", newline="")
        self.writer = csv.writer(self.file)
        self.writer.writerow(["timestamp", "human_time", "reading_number", *names,
                              "solenoid_vacuum", "solenoid_eject", *META])

    def write(self, sample):
        t, pressures, vac, eject, picked = sample
        self.rows += 1
        self.last_t = t
        pick_id = ""
        if picked:
            self.picks.append(round(self.start + round(t - self.start, 4), 4))
            at = datetime.fromtimestamp(t)
            pick_id = f"{self.robot}-{at:%Y%m%d-%H%M%S}-{at.microsecond // 1000:03d}"
        first = self.rows == 1
        self.writer.writerow([
            f"{t - self.start:.4f}",
            datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            self.rows, *pressures,
            "" if vac is None else vac, "" if eject is None else eject,
            (self.sku or "") if first else "", self.robot if first else "",
            len(self.picks) or "", pick_id, "",
        ])
        if t >= self.flush_at:
            self.file.flush()
            self.saved_t, self.flush_at = t, t + FLUSH_S

    def index(self, end=None):
        """What History needs to know about this file, up to the newest saved row."""
        end = end or self.saved_t or self.start
        return FileIndex(os.path.join(recordings_dir(), self.name), self.start, self.start, end,
                         self.names, [p for p in self.picks if p <= end + 0.001], self.sku)

    def info(self):
        return {"name": self.name, "rows": self.rows, "reason": self.reason, "sku": self.sku,
                "elapsed_s": time.time() - self.start, "duration_s": self.duration,
                "simulated": self.simulated}


class Recorder:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()
        self.episode = None
        self.continuous = None
        self.last = None
        # "record all the time while picking"
        self.cont_enabled = False
        self.cont_split_min = 10
        self.cont_idle_min = 10
        self.last_pick_t = None
        self.retry_at = 0.0        # after a write error, when to try again

    # -- control --
    def _new(self, kind, minutes, reason, start=None):
        if self.engine.sampler.mode == "replay":
            raise RuntimeError("Replaying a CSV, so there is nothing new to record")
        channels = list(self.engine.sampler.channels)
        if not channels:
            raise RuntimeError("No channels are enabled")
        rec = Recording(kind, [c["name"] for c in channels], minutes, reason,
                        self.engine.sampler.simulated, start, self._sku(),
                        robot_tag(self.engine.settings.get()["pikpak_name"]))
        print(f"[recorder] started {rec.name} ({minutes} min, {reason})")
        return rec

    def set_continuous(self, enabled, split_min, idle_min):
        """Called by the scheduler every second with the current settings."""
        self.cont_split_min, self.cont_idle_min = split_min, idle_min
        if enabled != self.cont_enabled:
            self.cont_enabled = enabled
            if not enabled:
                self.stop_continuous("turned off")
            return True
        return False

    def start(self, minutes, reason="manual"):
        with self.lock:
            if self.episode:
                raise RuntimeError("Already recording")
            self.episode = self._new("episode", minutes, reason)
            return self.episode.name

    def stop(self, why="stopped"):
        with self.lock:
            if self.episode:
                self._finish("episode", why)

    def stop_continuous(self, why="stopped"):
        with self.lock:
            if self.continuous:
                self._finish("continuous", why)

    def stop_all(self, why):
        with self.lock:
            for kind in ("episode", "continuous"):
                if getattr(self, kind):
                    self._finish(kind, why)

    def _sku(self):
        sol = getattr(self.engine, "solenoids", None)
        return sol.sku if sol is not None else None

    # -- per sample (sampler thread) --
    def on_sample(self, sample):
        t, picked = sample[0], sample[4]
        if picked:
            self.last_pick_t = t
        if self.engine.sampler.mode == "replay":
            return
        if self.episode is None and self.continuous is None and not (self.cont_enabled and picked):
            return
        sku = self._sku()
        with self.lock:
            try:
                self._record(sample, t, picked, sku)
            except OSError as e:  # e.g. the card is full: stop, but keep sampling
                print(f"[recorder] could not write: {e}")
                self.retry_at = t + 60
                for kind in ("episode", "continuous"):
                    if getattr(self, kind):
                        self._finish(kind, f"could not write: {e}")

    def _record(self, sample, t, picked, sku):
        # Episode (manual / scheduled)
        rec = self.episode
        if rec is not None and sku and sku != rec.sku:
            # New SKU: carry on in a new file for the rest of the episode
            left_min = (rec.duration - (t - rec.start)) / 60
            self._finish("episode", f"SKU changed to {sku}")
            if left_min * 60 >= 1:
                self.episode = rec = self._new("episode", left_min, rec.reason, start=t)
            else:
                rec = None
        if rec is not None:
            if len(sample[1]) != rec.nch:
                self._finish("episode", "channels changed")
            else:
                rec.write(sample)
                if t - rec.start >= rec.duration:
                    self._finish("episode", "completed")

        # Continuous while picking
        if not self.cont_enabled:
            return
        rec = self.continuous
        if rec is None:
            if picked and t >= self.retry_at:
                self._open_continuous(t, preroll=True)
                if self.continuous:
                    self.continuous.write(sample)
            return
        if len(sample[1]) != rec.nch:
            self._finish("continuous", "channels changed")
            return
        idle = t - (self.last_pick_t or rec.start)
        new_sku = sku and sku != rec.sku
        if new_sku and idle >= ROLLOVER_IDLE_S:  # not picking: the next pick opens the new file
            self._finish("continuous", f"SKU changed to {sku}")
            return
        # Files only change over as a pick starts, so no pick is cut in half.
        if picked and (new_sku or t - rec.start >= rec.duration):
            self._finish("continuous", f"SKU changed to {sku}" if new_sku else "completed")
            self._open_continuous(t, preroll=False)
            rec = self.continuous
            if rec is None:
                return
        rec.write(sample)
        if idle >= self.cont_idle_min * 60:
            self._finish("continuous", f"no picks for {self.cont_idle_min:g} min")

    def _open_continuous(self, t, preroll):
        start, before = t, []
        if preroll:
            before = [s for s in self.engine.sampler.snapshot(PREROLL_S + 1)
                      if t - PREROLL_S <= s[0] < t]
            if before:
                start = before[0][0]
        try:
            self.continuous = self._new("continuous", self.cont_split_min,
                                        "picking started" if preroll else "picking continues", start)
        except RuntimeError as e:
            print(f"[recorder] continuous: {e}")
            return
        for s in before:
            if len(s[1]) == self.continuous.nch:
                self.continuous.write(s)

    def _finish(self, kind, why):
        rec = getattr(self, kind)
        setattr(self, kind, None)
        try:
            rec.file.close()
        except OSError as e:
            print(f"[recorder] closing {rec.name}: {e}")
        index = rec.index(end=rec.last_t)
        self.engine.history.put(index)
        if kind == "episode":
            self.last = {"name": rec.name, "rows": rec.rows, "why": why, "at": time.time()}
        print(f"[recorder] {rec.name} {why}, {rec.rows} rows")
        cfg = self.engine.settings.get()
        path = os.path.join(recordings_dir(), rec.name)

        def after():  # off the sampler thread: draw the thumbnail, then tidy old files
            index.save()
            try:
                run(make_thumb, path)
            except Exception as e:
                print(f"[recorder] thumbnail for {rec.name} failed: {e}")
            self.cleanup(cfg["retention_days"], cfg["min_free_mb"])
        threading.Thread(target=after, daemon=True).start()

    def thumbnail(self, name):
        """Path of the SVG thumbnail for a finished recording, drawing it if needed."""
        path = safe_path(name)
        if not os.path.isfile(path):
            raise FileNotFoundError(name)
        if name in self.active_names():
            return None
        svg = thumb_path(path)
        if not os.path.isfile(svg) or os.path.getmtime(svg) < os.path.getmtime(path):
            svg = run(make_thumb, path)
        return svg

    # -- info --
    def active_indexes(self):
        """{file name: FileIndex} for the files being written now."""
        with self.lock:
            return {r.name: r.index() for r in (self.episode, self.continuous) if r}

    def set_keep(self, name, keep):
        path = safe_path(name)
        if not os.path.isfile(path):
            raise FileNotFoundError(name)
        if keep:
            open(keep_path(path), "w").close()
        elif os.path.exists(keep_path(path)):
            os.remove(keep_path(path))

    def status(self):
        with self.lock:
            ep, co = self.episode, self.continuous
            out = {"active": ep is not None, "last": self.last,
                   "continuous": co.info() if co else None,
                   "continuous_on": self.cont_enabled}
            if ep:
                out.update(ep.info())
            return out

    def active_names(self):
        return {r.name for r in (self.episode, self.continuous) if r}

    def list(self):
        active = self.active_names()
        items = []
        entries = list(os.scandir(recordings_dir()))
        kept = {e.name[:-5] for e in entries if e.name.endswith(".keep")}
        for entry in entries:
            if entry.is_file() and FILE_RE.match(entry.name):
                st = entry.stat()
                items.append({"name": entry.name, "size": st.st_size, "mtime": st.st_mtime,
                              "active": entry.name in active, "sku": sku_from_name(entry.name),
                              "start": start_from_name(entry.name),
                              "keep": entry.name[:-4] in kept})
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return items

    def delete(self, name):
        path = safe_path(name)
        if name in self.active_names():
            raise RuntimeError("That recording is still in progress")
        os.remove(path)
        _remove_sidecars(path)

    def cleanup(self, retention_days, min_free_mb):
        """Delete recordings older than retention_days, then oldest-first while
        free space is below min_free_mb. Recordings marked Keep are never deleted.
        Returns the names deleted."""
        deleted = []
        files = [f for f in self.list() if not f["active"] and not f["keep"]]
        cutoff = time.time() - retention_days * 86400
        for f in files:
            if f["mtime"] < cutoff:
                self._remove(f["name"], deleted)
        remaining = sorted((f for f in files if f["name"] not in deleted), key=lambda x: x["mtime"])
        for f in remaining:
            if shutil.disk_usage(recordings_dir()).free / 1e6 >= min_free_mb:
                break
            self._remove(f["name"], deleted)
        if deleted:
            print(f"[recorder] cleanup removed {len(deleted)} file(s)")
        return deleted

    def _remove(self, name, deleted):
        try:
            os.remove(safe_path(name))
            _remove_sidecars(safe_path(name))
            deleted.append(name)
        except OSError as e:
            print(f"[recorder] could not delete {name}: {e}")
