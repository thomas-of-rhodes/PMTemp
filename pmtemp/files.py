"""Lets PMT-Emperor keep its own copy of the recordings: a list of them, and any part of one.

The file being written can be fetched too, by asking again for what has been added since.
Compressing happens in a worker process, so that it can't hold up the sampler.
"""
import gzip
import os
import time

from .settings import photos_dir, picks_dir, recordings_dir
from .workers import run

PART = 4_000_000          # at most this much of a file at once, before compression
FOLDERS = {"recordings": recordings_dir, "picks": picks_dir}


def listing(engine):
    active = engine.recorder.file
    out = {"time": time.time(), "active": active.name if active else None}
    for what, folder in FOLDERS.items():
        out[what] = files = []
        for entry in os.scandir(folder()):
            if entry.name.endswith(".csv"):
                try:
                    stat = entry.stat()
                except OSError:       # deleted a moment ago
                    continue
                files.append({"name": entry.name, "size": stat.st_size, "changed": round(stat.st_mtime, 3)})
        files.sort(key=lambda f: f["name"])
    out["photo_hours"] = sorted(e.name for e in os.scandir(photos_dir()) if e.is_dir())
    return out


def _part(path, start, whole_lines):
    with open(path, "rb") as f:
        f.seek(start)
        data = f.read(PART)
    if whole_lines:
        data = data[:data.rfind(b"\n") + 1]   # the rest of the last row isn't there yet
    return gzip.compress(data, 5), len(data)


def part(engine, what, name, start):
    """(gzipped bytes, how many they are unzipped, size of the file) from start on."""
    if what not in FOLDERS or os.path.basename(name) != name or not name.endswith(".csv") or "\\" in name or start < 0:
        raise ValueError("Bad file name")
    path = os.path.join(FOLDERS[what](), name)
    active = engine.recorder.file
    size = os.path.getsize(path)
    body, length = run(_part, path, start, bool(active and active.name == name))
    return body, length, size
