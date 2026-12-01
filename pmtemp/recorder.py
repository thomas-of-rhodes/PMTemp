"""CSV recordings ("episodes") and their clean-up."""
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


class Recorder:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()
        self.active = None
        self.last = None

    def start(self, minutes, reason="manual"):
        with self.lock:
            if self.active:
                raise RuntimeError("Already recording")
            channels = list(self.engine.sampler.channels)
            if not channels:
                raise RuntimeError("No channels are enabled")
            names = [c["name"] for c in channels]
            now = datetime.now()
            name = f"episode_{now:%Y-%m-%d_%H-%M-%S}.csv"
            path = os.path.join(recordings_dir(), name)
            f = open(path, "w", newline="")
            writer = csv.writer(f)
            writer.writerow(["timestamp", "human_time", "reading_number", *names,
                             "solenoid_vacuum", "solenoid_eject"])
            self.active = {
                "file": f, "writer": writer, "name": name, "start": time.time(),
                "duration": float(minutes) * 60, "rows": 0, "reason": reason,
                "nch": len(names), "simulated": self.engine.sampler.simulated,
            }
            print(f"[recorder] started {name} ({minutes} min, {reason})")
            return name

    def on_sample(self, sample):
        if self.active is None:
            return
        t, pressures, vac, eject, _pick = sample
        with self.lock:
            a = self.active
            if a is None:
                return
            if len(pressures) != a["nch"]:
                self._finish("channels changed")
                return
            a["rows"] += 1
            a["writer"].writerow([
                f"{t - a['start']:.4f}",
                datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                a["rows"], *pressures,
                "" if vac is None else vac, "" if eject is None else eject,
            ])
            if t - a["start"] >= a["duration"]:
                self._finish("completed")

    def stop(self, why="stopped"):
        with self.lock:
            if self.active:
                self._finish(why)

    def _finish(self, why):
        a, self.active = self.active, None
        a["file"].close()
        self.last = {"name": a["name"], "rows": a["rows"], "why": why, "at": time.time()}
        print(f"[recorder] {a['name']} {why}, {a['rows']} rows")
        cfg = self.engine.settings.get()
        threading.Thread(target=self.cleanup, args=(cfg["retention_days"], cfg["min_free_mb"]),
                         daemon=True).start()

    def status(self):
        with self.lock:
            a = self.active
            if a:
                return {"active": True, "name": a["name"], "rows": a["rows"],
                        "elapsed_s": time.time() - a["start"], "duration_s": a["duration"],
                        "reason": a["reason"], "simulated": a["simulated"]}
            return {"active": False, "last": self.last}

    def list(self):
        active = self.active["name"] if self.active else None
        items = []
        for entry in os.scandir(recordings_dir()):
            if entry.is_file() and FILE_RE.match(entry.name):
                st = entry.stat()
                items.append({"name": entry.name, "size": st.st_size, "mtime": st.st_mtime,
                              "active": entry.name == active})
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return items

    def delete(self, name):
        path = safe_path(name)
        if self.active and self.active["name"] == name:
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
