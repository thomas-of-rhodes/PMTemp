"""CSV recordings and their clean-up.

Two kinds can run at once:
- an *episode* (manual or scheduled): one file of a set length, named episode_<time>.csv
- *continuous* recording: back-to-back files of a set length, named continuous_<time>.csv
"""
import csv
import os
import re
import shutil
import threading
import time
from datetime import datetime

from .settings import data_dir

FILE_RE = re.compile(r"^[\w.\-]+\.csv$")


def recordings_dir():
    path = os.path.join(data_dir(), "recordings")
    os.makedirs(path, exist_ok=True)
    return path


def safe_path(name):
    if not FILE_RE.match(name or ""):
        raise ValueError("Bad file name")
    return os.path.join(recordings_dir(), name)


class Recording:
    def __init__(self, kind, names, minutes, reason, simulated):
        now = datetime.now()
        prefix = "continuous" if kind == "continuous" else "episode"
        name = f"{prefix}_{now:%Y-%m-%d_%H-%M-%S}.csv"
        n = 2
        while os.path.exists(os.path.join(recordings_dir(), name)):
            name = f"{prefix}_{now:%Y-%m-%d_%H-%M-%S}_{n}.csv"
            n += 1
        self.kind, self.name, self.reason = kind, name, reason
        self.start = time.time()
        self.duration = float(minutes) * 60
        self.rows = 0
        self.nch = len(names)
        self.simulated = simulated
        self.file = open(os.path.join(recordings_dir(), name), "w", newline="")
        self.writer = csv.writer(self.file)
        self.writer.writerow(["timestamp", "human_time", "reading_number", *names,
                              "solenoid_vacuum", "solenoid_eject"])

    def write(self, sample):
        t, pressures, vac, eject, _pick = sample
        self.rows += 1
        self.writer.writerow([
            f"{t - self.start:.4f}",
            datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            self.rows, *pressures,
            "" if vac is None else vac, "" if eject is None else eject,
        ])

    def info(self):
        return {"name": self.name, "rows": self.rows, "reason": self.reason,
                "elapsed_s": time.time() - self.start, "duration_s": self.duration,
                "simulated": self.simulated}


class Recorder:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()
        self.episode = None
        self.continuous = None
        self.last = None

    # -- control --
    def _new(self, kind, minutes, reason):
        channels = list(self.engine.sampler.channels)
        if not channels:
            raise RuntimeError("No channels are enabled")
        rec = Recording(kind, [c["name"] for c in channels], minutes, reason,
                        self.engine.sampler.simulated)
        print(f"[recorder] started {rec.name} ({minutes} min, {reason})")
        return rec

    def start(self, minutes, reason="manual"):
        with self.lock:
            if self.episode:
                raise RuntimeError("Already recording")
            self.episode = self._new("episode", minutes, reason)
            return self.episode.name

    def start_continuous(self, split_minutes):
        with self.lock:
            if not self.continuous:
                self.continuous = self._new("continuous", split_minutes, "continuous")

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

    # -- per sample (sampler thread) --
    def on_sample(self, sample):
        if self.episode is None and self.continuous is None:
            return
        with self.lock:
            for kind in ("episode", "continuous"):
                rec = getattr(self, kind)
                if rec is None:
                    continue
                if len(sample[1]) != rec.nch:
                    self._finish(kind, "channels changed")
                    continue
                rec.write(sample)
                if sample[0] - rec.start >= rec.duration:
                    self._finish(kind, "completed")
                    if kind == "continuous":  # roll straight over into the next file
                        try:
                            self.continuous = self._new("continuous", rec.duration / 60, "continuous")
                        except RuntimeError as e:
                            print(f"[recorder] continuous stopped: {e}")

    def _finish(self, kind, why):
        rec = getattr(self, kind)
        setattr(self, kind, None)
        rec.file.close()
        if kind == "episode":
            self.last = {"name": rec.name, "rows": rec.rows, "why": why, "at": time.time()}
        print(f"[recorder] {rec.name} {why}, {rec.rows} rows")
        cfg = self.engine.settings.get()
        threading.Thread(target=self.cleanup, args=(cfg["retention_days"], cfg["min_free_mb"]),
                         daemon=True).start()

    # -- info --
    def status(self):
        with self.lock:
            ep, co = self.episode, self.continuous
            out = {"active": ep is not None, "last": self.last,
                   "continuous": co.info() if co else None}
            if ep:
                out.update(ep.info())
            return out

    def active_names(self):
        return {r.name for r in (self.episode, self.continuous) if r}

    def list(self):
        active = self.active_names()
        items = []
        for entry in os.scandir(recordings_dir()):
            if entry.is_file() and FILE_RE.match(entry.name):
                st = entry.stat()
                items.append({"name": entry.name, "size": st.st_size, "mtime": st.st_mtime,
                              "active": entry.name in active})
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return items

    def delete(self, name):
        path = safe_path(name)
        if name in self.active_names():
            raise RuntimeError("That recording is still in progress")
        os.remove(path)

    def cleanup(self, retention_days, min_free_mb):
        """Delete recordings older than retention_days, then oldest-first while
        free space is below min_free_mb. Returns the names deleted."""
        deleted = []
        files = [f for f in self.list() if not f["active"]]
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
            deleted.append(name)
        except OSError as e:
            print(f"[recorder] could not delete {name}: {e}")
