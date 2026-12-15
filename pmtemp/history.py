"""Reads the recording CSVs back as one continuous timeline, for the History page.

The CSVs are the only store: something from 2 minutes ago and something from 2 weeks
ago are read the same way. Each CSV gets a small <name>.idx (JSON) beside it with its
start, end, channels and pick times, so finding things doesn't mean reading every
file. An .idx can always be rebuilt from its CSV, and is for files made before .idx
existed or cut off by a power cut.

Times are seconds since 1970, as elsewhere in PMTemp.
"""
import csv
import gzip
import json
import os
import re
import threading
import time
from array import array
from datetime import datetime

from .csvformat import channel_columns, column
from .settings import recordings_dir, replay_dir
from .trigger import TriggerDetector
from .workers import run

NAME_TIME_RE = re.compile(r"(\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d)")
INDEX_VERSION = 1
SAME_PICK_S = 0.005       # the same pick in two files can differ by a rounding error
MAX_WINDOW_S = 120
MAX_OVERVIEW_S = 3 * 86400


def index_path(csv_path):
    return csv_path[:-4] + ".idx"


def start_from_name(name):
    m = NAME_TIME_RE.search(name)
    try:
        return datetime.strptime(m.group(1), "%Y-%m-%d_%H-%M-%S").timestamp() if m else None
    except (ValueError, OSError):
        return None


class FileIndex:
    """Row times are base + the row's timestamp column."""

    def __init__(self, path, base, start, end, channels, picks, sku=None):
        self.path, self.name = path, os.path.basename(path)
        self.base, self.start, self.end = base, start, end
        self.channels, self.sku = channels, sku
        self.picks = array("d", picks)
        self.simulated = "_SIM_" in self.name
        self.continuous = "continuous_" in self.name

    def save(self):
        data = {"v": INDEX_VERSION, "size": os.path.getsize(self.path), "base": self.base,
                "start": self.start, "end": self.end, "channels": self.channels,
                "sku": self.sku, "picks": list(self.picks)}
        tmp = index_path(self.path) + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, index_path(self.path))

    @classmethod
    def load(cls, path, size):
        try:
            with open(index_path(path)) as f:
                d = json.load(f)
            if d["v"] == INDEX_VERSION and d["size"] == size:
                return cls(path, d["base"], d["start"], d["end"], d["channels"], d["picks"], d["sku"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        return None


def _human(text):
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text.strip(), fmt).timestamp()
        except (ValueError, OSError):
            pass
    return None


def _sol(text):
    text = text.strip().lower()
    return 1 if text in ("1", "true") else 0 if text in ("0", "false") else None


def _open(path):
    return open(path, newline="", encoding="utf-8", errors="replace")


def build_index(path, trigger_kpa):
    """Read a whole CSV. Returns None if it holds no data."""
    with _open(path) as f:
        reader = csv.reader(line.replace("\0", "") for line in f)  # a power cut can leave NULs
        header = next(reader, None)
        if not header:
            return None
        pcols = channel_columns(header)
        if not pcols:
            return None
        vac, pick, sku_col = (column(header, n) for n in ("solenoid_vacuum", "pick", "sku"))
        human = column(header, "human_time")
        base = sku = first = last = None
        picks, rows, before = [], [], ""
        for r in reader:
            if len(r) != len(header):
                continue
            try:
                ts = float(r[0])
                pressures = [float(r[i]) for i in pcols]
            except ValueError:
                continue
            if first is None:
                first = ts
                at = _human(r[human]) if human is not None else None
                base = (at if at is not None else start_from_name(os.path.basename(path)) or 0) - ts
                sku = (r[sku_col].strip() or None) if sku_col is not None else None
            last = ts
            if pick is None:
                rows.append((ts, pressures, _sol(r[vac]) if vac is not None else None))
            elif r[pick] != before:
                before = r[pick]
                picks.append(round(base + ts, 4))
    if first is None:
        return None
    if rows:  # older file: find the picks the way the live page does
        rate = (len(rows) - 1) / (last - first) if last > first else 100
        detect = TriggerDetector(trigger_kpa, rate)
        picks = [round(base + ts, 4) for ts, p, v in rows if detect.update(p, v)]
    return FileIndex(path, base, base + first, base + last,
                     [header[i].strip() for i in pcols], picks, sku)


def _first_row_at(f, lo, hi, target):
    """Offset of a line at or shortly before the first row with timestamp >= target."""
    while hi - lo > 4096:
        mid = (lo + hi) // 2
        f.seek(mid)
        f.readline()
        pos = f.tell()
        try:
            late = pos >= hi or float(f.readline().split(b",", 1)[0]) >= target
        except ValueError:
            late = True  # damaged end of file
        if late:
            hi = mid
        else:
            lo = pos
    return lo


def read_rows(index, a, b):
    """Rows [t, p1..pn, vacuum, eject] with a <= t < b, without reading the rest of the file."""
    with open(index.path, "rb") as f:
        header = next(csv.reader([f.readline().decode("utf-8", "replace")]))
        pcols = channel_columns(header)
        sols = [column(header, "solenoid_vacuum"), column(header, "solenoid_eject")]
        f.seek(_first_row_at(f, f.tell(), os.path.getsize(index.path), a - index.base))
        rows = []
        for line in f:
            if not line.endswith(b"\n"):
                break  # still being written
            r = next(csv.reader([line.decode("utf-8", "replace").replace("\0", "")]), [])
            if len(r) != len(header):
                continue
            try:
                t = round(index.base + float(r[0]), 4)
                if t < a:
                    continue
                if t >= b:
                    break
                rows.append([t, *(float(r[i]) for i in pcols),
                             *(_sol(r[i]) if i is not None else None for i in sols)])
            except ValueError:
                continue
    return rows


def window_json(parts, a):
    """The answer to a window request as gzipped JSON. parts: [(start, end, file)]."""
    out = []
    for s, e, f in parts:
        try:
            rows = read_rows(f, _from(s, a), e)
        except OSError:  # deleted a moment ago
            continue
        if rows:
            out.append({"file": f.name, "channels": f.channels, "sku": f.sku,
                        "simulated": f.simulated, "start": s, "end": e, "rows": rows,
                        "keep": os.path.exists(f.path[:-4] + ".keep")})
    return gzip.compress(json.dumps({"segments": out}, separators=(",", ":")).encode(), 3)


def pieces(files, a, b):
    """Split a..b into [(start, end, file)] so that each moment comes from one file
    only, even where a manual recording ran during continuous recording."""
    covered, out = [], []
    for f in sorted(files, key=lambda f: (not f.continuous, f.start)):
        free = [(max(a, f.start), min(b, f.end + 0.001))]
        for c0, c1 in covered:
            left = []
            for s, e in free:
                if c1 <= s or c0 >= e:
                    left.append((s, e))
                    continue
                if s < c0:
                    left.append((s, c0))
                if c1 < e:
                    left.append((c1, e))
            free = left
        free = [(s, e) for s, e in free if e - s > 0.02]
        out += [(s, e, f) for s, e in free]
        covered += free
    return sorted(out, key=lambda p: p[0])


def _from(s, a):
    """Where to start reading a piece: exactly at a (so that neighbouring requests never
    share a row), or a hair before the start of a file, to allow for rounding."""
    return s if s == a else s - 0.0005


class History:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()   # held while an index is built: never take it when sampling
        self.cache = {}                # path -> (size, FileIndex or None)
        self.fresh = {}                # path -> FileIndex of files finished in this run

    def start(self):
        threading.Thread(target=self._index_old_files, name="history", daemon=True).start()

    def put(self, index):
        self.fresh[index.path] = index

    def _index_old_files(self):
        """Once at start-up, so the first look at an old day isn't slow."""
        time.sleep(20)
        for _, _, load in self._files():
            try:
                load()
            except OSError:
                pass
            time.sleep(0.02)

    # -- files --
    def _index(self, path):
        done = self.fresh.get(path)
        if done:
            return done
        size = os.path.getsize(path)
        hit = self.cache.get(path)
        if hit and hit[0] == size:
            return hit[1]
        with self.lock:
            hit = self.cache.get(path)
            if hit and hit[0] == size:
                return hit[1]
            index = FileIndex.load(path, size)
            if index is None:
                index = run(build_index, path, self.engine.settings.get()["trigger_kpa"])
                if index is not None:
                    try:
                        index.save()
                    except OSError as e:
                        print(f"[history] could not save the index of {index.name}: {e}")
            self.cache[path] = (size, index)
            return index

    def _files(self, source=None):
        """[(start, end, load)]: rough times, and a function giving the FileIndex (or None)."""
        if source:
            path = os.path.join(replay_dir(), source)
            index = self._index(path)
            if index is None:
                raise ValueError(f"{source} has no pressure data")
            return [(index.start, index.end, lambda: index)]
        active = self.engine.recorder.active_indexes()
        out, seen = [], set()
        for entry in os.scandir(recordings_dir()):
            if not entry.name.endswith(".csv"):
                continue
            seen.add(entry.path)
            index = active.get(entry.name) or self.fresh.get(entry.path)
            if index is None:
                index = self.cache.get(entry.path, (0, None))[1]
            if index is not None:
                out.append((index.start, index.end, lambda i=index: i))
                continue
            try:
                start, end = start_from_name(entry.name), entry.stat().st_mtime + 2
            except OSError:
                continue
            load = lambda p=entry.path: self._index(p)
            if start is None or end < start:  # renamed or copied: only the contents can tell
                index = self._load(load)
                if index:
                    out.append((index.start, index.end, lambda i=index: i))
            else:
                out.append((start - 1, end, load))
        for store in (self.cache, self.fresh):
            for path in [p for p in list(store) if p not in seen and os.path.dirname(p) == recordings_dir()]:
                store.pop(path, None)
        return out

    @staticmethod
    def _load(load):
        try:
            return load()
        except OSError:  # deleted a moment ago
            return None

    def _between(self, a, b, source):
        found = (self._load(load) for start, end, load in self._files(source) if start < b and end >= a)
        return [f for f in found if f is not None and f.start < b and f.end >= a]

    # -- questions the page asks --
    def range(self, source=None):
        """First and last moment recorded."""
        files = self._files(source)
        if not files:
            return {"first": None, "last": None}
        first = self._load(min(files, key=lambda f: f[0])[2])
        last = self._load(max(files, key=lambda f: f[1])[2])
        return {"first": first.start if first else min(f[0] for f in files),
                "last": last.end if last else max(f[1] for f in files)}

    def find_pick(self, t, forward, source=None):
        """Start of the nearest pick after (or before) t, or None."""
        files, best = self._files(source), None
        if forward:
            for start, end, load in sorted(files, key=lambda f: f[0]):
                if best is not None and start > best:
                    break
                index = self._load(load) if end > t else None
                p = next((p for p in index.picks if p > t + SAME_PICK_S), None) if index else None
                if p is not None and (best is None or p < best):
                    best = p
        else:
            for start, end, load in sorted(files, key=lambda f: -f[1]):
                if best is not None and end < best:
                    break
                index = self._load(load) if start < t else None
                p = next((p for p in reversed(index.picks) if p < t - SAME_PICK_S), None) if index else None
                if p is not None and (best is None or p > best):
                    best = p
        return best

    def overview(self, a, b, source=None):
        """What was recorded between a and b: spans of time, and every pick."""
        if not 0 < b - a <= MAX_OVERVIEW_S:
            raise ValueError("Bad time range")
        spans, picks = [], []
        for s, e, f in pieces(self._between(a, b, source), a, b):
            if spans and s - spans[-1][1] < 1:
                spans[-1][1] = e
            else:
                spans.append([s, e])
            picks += [p for p in f.picks if _from(s, a) <= p < e]
        return {"spans": spans, "picks": picks}

    def window(self, a, b, source=None):
        """Every row between a and b, in segments that each come from one file (gzipped JSON)."""
        if not 0 < b - a <= MAX_WINDOW_S:
            raise ValueError("Bad time range")
        # The pick times aren't needed to read rows, so don't send them to the worker
        parts = [(s, e, FileIndex(f.path, f.base, f.start, f.end, f.channels, (), f.sku))
                 for s, e, f in pieces(self._between(a, b, source), a, b)]
        return run(window_json, parts, a) if parts else window_json([], a)
