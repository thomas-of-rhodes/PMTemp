"""Reads the recording CSVs back as one timeline of picks and runs, for the History page.

The CSVs are the only store: something from 2 minutes ago and something from 2 weeks ago
are read the same way. Each CSV gets a small <name>.idx (JSON) beside it with the times it
covers and every pick's start and measurements, so finding things doesn't mean reading
every file. An .idx can always be rebuilt from its CSV, which happens for files from older
versions or after a power cut.

A *run* is picking one SKU without a break of RUN_GAP_S. Runs and labels are worked out
from the indexes when asked for, not stored.

A *kept* pick is a small CSV of its own in <data>/picks, which clean-up never touches.

Times are seconds since 1970, as elsewhere in PMTemp. Functions that read CSVs run in a
worker process (see workers.py).
"""
import bisect
import csv
import gzip
import io
import json
import math
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from array import array
from datetime import datetime

from . import labelling
from . import picks as measure
from .csvformat import META, channel_columns, column
from .settings import picks_dir, recordings_dir, replay_dir, robot_code, temp_dir
from .trigger import TriggerDetector
from .workers import run

NAME_TIME_RE = re.compile(r"(\d{4}-\d\d-\d\d)_(\d\d-\d\d)(?:-(\d\d))?(?!\d)")
INDEX_VERSION = 5          # 4: when each channel touched (touch), for the middle cups. 5: open-air level (air), for bags;
                           # also ambient no longer taken during a blow-off
RUN_GAP_S = 20 * 60       # no picks for this long ends a run
SPAN_GAP_S = 2.0          # a jump in the rows longer than this is a break in the recording
SAME_PICK_S = 0.005       # the same pick in two files can differ by a rounding error
MAX_WINDOW_S = 120
MAX_OVERVIEW_S = 3 * 86400
MAX_TILES = 100
MAX_PICKS_ZIP = 1000
BEFORE_S, AFTER_S = 0.5, 6.0   # what a pick's own CSV holds around its start
TILE_BEFORE_S, TILE_STEP_S = 0.3, 0.035
# vacuum_pct: % vacuum (0 at ambient, 100 a perfect vacuum). of_best_pct: % of the run's best, which the colour goes by.
# Until December 2026 vacuum_pct held what of_best_pct does now, and of_best_pct wasn't there (see _read_kept)
PICK_META = ["pick_result", "weak_channels", "plugged_channels", "held_kpa", "vacuum_pct", "pick_colour", "open_channels", "of_best_pct"]
COLOUR_WORDS = {"g": "green", "a": "amber", "r": "red", "p": "capped", "n": "not measured"}


def index_path(csv_path):
    return csv_path[:-4] + ".idx"


def start_from_name(name):
    m = NAME_TIME_RE.search(name)
    try:
        return datetime.strptime(f"{m[1]} {m[2]}-{m[3] or '00'}", "%Y-%m-%d %H-%M-%S").timestamp() if m else None
    except (ValueError, OSError):
        return None


class FileIndex:
    """Row times are base + the row's timestamp column. drops, held and full are flat arrays with
    one value per channel per pick (see picks.py), NaN if not measured."""

    def __init__(self, path, base, spans, channels):
        self.path, self.name = path, os.path.basename(path)
        self.base, self.spans, self.channels = base, spans, channels
        self.rows = self.size = 0
        self.picks = array("d")
        self.drops, self.held, self.full, self.touch = array("f"), array("f"), array("f"), array("f")
        self.air = array("f")
        self.skus = []             # [(first pick, sku)]
        self.last_sku = None
        self.simulated = "_SIM_" in self.name
        # Where files overlap, the lowest rank is used
        self.rank = 1 if "episode_" in self.name else 0
        self._stretches = None

    start = property(lambda self: self.spans[0][0])
    end = property(lambda self: self.spans[-1][1])

    def add_pick(self, t, sku):
        if sku != self.last_sku or not self.skus:
            self.skus.append((len(self.picks), sku))
            self.last_sku = sku
        self.picks.append(t)
        blank = measure.nans(len(self.channels))
        self.drops.extend(blank)
        self.held.extend(blank)
        self.full.extend(blank)
        self.touch.extend(blank)
        self.air.extend(blank)
        self._stretches = None
        return len(self.picks) - 1

    def set_result(self, i, drops, held, full, touch=None, air=None):
        n = len(self.channels)
        if air is not None:
            self.air[i * n:i * n + n] = array("f", air)
        if touch is not None:
            self.touch[i * n:i * n + n] = array("f", touch)
        self.drops[i * n:i * n + n] = array("f", drops)
        self.held[i * n:i * n + n] = array("f", held)
        self.full[i * n:i * n + n] = array("f", full)

    def copy(self, upto=None):
        """A copy that won't change, optionally without anything after a moment in the last span."""
        c = FileIndex(self.path, self.base, [list(s) for s in self.spans], self.channels)
        k = len(self.picks)
        if upto is not None:
            c.spans[-1][1] = max(c.spans[-1][0], upto)
            k = bisect.bisect_right(self.picks, upto + 0.00005)
        n = len(self.channels)
        c.rows, c.size, c.last_sku = self.rows, self.size, self.last_sku
        c.picks, c.drops, c.held = self.picks[:k], self.drops[:k * n], self.held[:k * n]
        c.full, c.touch, c.air = self.full[:k * n], self.touch[:k * n], self.air[:k * n]
        c.skus = [s for s in self.skus if s[0] < k]
        return c

    def bare(self):
        """Just enough to read rows with: small enough to send to a worker."""
        c = FileIndex(self.path, self.base, self.spans, self.channels)
        c.rank = self.rank
        return c

    def sku_at(self, i):
        sku = None
        for first, s in self.skus:
            if first > i:
                break
            sku = s
        return sku

    def stretches(self):
        """[(first pick, past the last, sku)]: the parts of runs in this file."""
        if self._stretches is None:
            out, marks = [], dict(self.skus)
            first, sku, now = 0, None, None
            for i, t in enumerate(self.picks):
                now = marks.get(i, now)
                if i and (t - self.picks[i - 1] >= RUN_GAP_S or (now and sku and now != sku)):
                    out.append((first, i, sku))
                    first, sku = i, None
                sku = sku or now
            if len(self.picks):
                out.append((first, len(self.picks), sku))
            self._stretches = out
        return self._stretches

    def save(self):
        def numbers(a):
            return [None if math.isnan(x) else round(x, 2) for x in a]
        data = {"v": INDEX_VERSION, "size": self.size, "base": self.base, "spans": self.spans,
                "channels": self.channels, "rows": self.rows, "sku": self.last_sku, "skus": self.skus,
                "picks": list(self.picks), "drops": numbers(self.drops), "held": numbers(self.held),
                "full": numbers(self.full), "touch": numbers(self.touch), "air": numbers(self.air)}
        tmp = f"{index_path(self.path)}.{uuid.uuid4().hex[:6]}.tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, index_path(self.path))

    @classmethod
    def load(cls, path, size):
        """From the .idx, or None if there isn't one that fits a CSV of this size."""
        def numbers(a):
            return array("f", [measure.NAN if x is None else x for x in a])
        try:
            with open(index_path(path)) as f:
                d = json.load(f)
            if d["v"] != INDEX_VERSION or d["size"] != size or not d["spans"]:
                return None
            c = cls(path, d["base"], d["spans"], d["channels"])
            c.rows, c.size, c.last_sku = d["rows"], size, d["sku"]
            c.skus = [tuple(s) for s in d["skus"]]
            c.picks, c.drops, c.held = array("d", d["picks"]), numbers(d["drops"]), numbers(d["held"])
            c.full, c.touch, c.air = numbers(d["full"]), numbers(d["touch"]), numbers(d["air"])
            return c if (len(c.drops) == len(c.held) == len(c.full) == len(c.touch) == len(c.air)
                         == len(c.picks) * len(c.channels)) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None


# ---------------------------------------------------------------- reading CSVs (in a worker)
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


def build_index(path, trigger_kpa):
    """Read a whole CSV. Returns None if it holds no data."""
    size = os.path.getsize(path)
    index, detect = None, None
    meter = measure.PickMeter()
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.reader(line.replace("\0", "") for line in f)  # a power cut can leave NULs
        header = next(reader, None)
        pcols = channel_columns(header) if header else []
        if not pcols:
            return None
        vac_col, pick_col, sku_col, human = (
            column(header, n) for n in ("solenoid_vacuum", "pick", "sku", "human_time"))
        if pick_col is None:
            # Older file: find the picks the way the live page does, at 100 Hz
            detect = TriggerDetector(trigger_kpa, 100)
        sku, before = None, ""
        for r in reader:
            if len(r) != len(header):
                continue
            try:
                ts = float(r[0])
                pressures = [float(r[i]) for i in pcols]
            except ValueError:
                continue
            if index is None:
                at = _human(r[human]) if human is not None else None
                base = (at if at is not None else start_from_name(os.path.basename(path)) or 0) - ts
                if pick_col is not None and not re.search("continuous_|episode_", os.path.basename(path)):
                    # An hourly file counts from the hour, which is exact; human_time is cut to 1 ms
                    hour = start_from_name(os.path.basename(path))
                    if hour is not None and abs(hour - base) < 0.01:
                        base = hour
                index = FileIndex(path, base, [], [header[i].strip() for i in pcols])
            t = round(index.base + ts, 4)
            if not index.spans or t - index.spans[-1][1] > SPAN_GAP_S:
                index.spans.append([t, t])
            index.spans[-1][1] = t
            index.rows += 1
            sku = (r[sku_col].strip() if sku_col is not None else "") or sku
            vac = _sol(r[vac_col]) if vac_col is not None else None
            if detect:
                picked = detect.update(pressures, vac)
            else:
                picked = r[pick_col] != before and r[pick_col] != ""
                before = r[pick_col]
            for i, result in meter.feed(t, pressures, vac, index.add_pick(t, sku) if picked else None):
                index.set_result(i, *result)
    if index is None:
        return None
    for i, result in meter.flush():
        index.set_result(i, *result)
    index.size, index.last_sku = size, sku
    return index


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


def _lines(f, base, a, b):
    """(t, line) for the rows with a <= t < b, without reading the rest of the file.
    f is at the end of the header line."""
    f.seek(_first_row_at(f, f.tell(), os.path.getsize(f.name), a - base))
    for line in f:
        if not line.endswith(b"\n"):
            break  # still being written
        try:
            t = round(base + float(line.split(b",", 1)[0]), 4)
        except ValueError:
            continue
        if t >= b:
            break
        if t >= a:
            yield t, line


def _header(f):
    return next(csv.reader([f.readline().decode("utf-8", "replace")]))


def read_rows(index, a, b):
    """Rows [t, p1..pn, vacuum, eject] with a <= t < b."""
    with open(index.path, "rb") as f:
        header = _header(f)
        pcols = channel_columns(header)
        sols = [column(header, "solenoid_vacuum"), column(header, "solenoid_eject")]
        rows = []
        for t, line in _lines(f, index.base, a, b):
            r = next(csv.reader([line.decode("utf-8", "replace").replace("\0", "")]), [])
            if len(r) != len(header):
                continue
            try:
                rows.append([t, *(float(r[i]) for i in pcols),
                             *(_sol(r[i]) if i is not None else None for i in sols)])
            except ValueError:
                continue
    return rows


def _from(s, a):
    """Where to start reading a piece: exactly at a (so that neighbouring requests never
    share a row), or a hair before the start of a file, to allow for rounding."""
    return s if s == a else s - 0.0005


def _read_parts(parts, a):
    rows = []
    for s, e, f in parts:
        try:
            rows += read_rows(f, _from(s, a), e)
        except OSError:  # deleted a moment ago
            pass
    return rows


def window_json(parts, a):
    """The answer to a window request, as gzipped JSON. parts: [(start, end, file)]."""
    out = []
    for s, e, f in parts:
        rows = _read_parts([(s, e, f)], a)
        if rows:
            out.append({"file": f.name, "kept": f.rank == 2, "channels": f.channels,
                        "simulated": f.simulated, "start": s, "end": e, "rows": rows})
    return gzip.compress(json.dumps({"segments": out}, separators=(",", ":")).encode(), 3)


def tiles_json(jobs):
    """Coarse traces for tiles, as gzipped JSON. jobs: [(pick, start, parts)]. Each trace is
    x (ms from the pick's start) and, per channel, the mean pressure around then."""
    out = []
    for pick, a, parts in jobs:
        n = len(parts[0][2].channels) if parts else 0
        buckets = {}
        for r in _read_parts([p for p in parts if len(p[2].channels) == n], a):
            buckets.setdefault(math.floor((r[0] - pick) / TILE_STEP_S), []).append(r)
        keys = sorted(buckets)
        out.append({"t": pick, "x": [round(1000 * (k + 0.5) * TILE_STEP_S) for k in keys],
                    "y": [[round(sum(r[1 + c] for r in buckets[k]) / len(buckets[k]), 1) for k in keys]
                          for c in range(n)]})
    return gzip.compress(json.dumps({"tiles": out}, separators=(",", ":")).encode(), 3)


def pick_csv(parts, info):
    """One pick as a CSV of its own, with its label. Its timestamps count from the pick's start."""
    text = io.StringIO()
    w = csv.writer(text)
    w.writerow(["timestamp", "human_time", "reading_number", *info["channels"], "solenoid_vacuum",
                "solenoid_eject", *META, *PICK_META])
    rows = _read_parts(parts, parts[0][0] if parts else 0)
    for k, r in enumerate(rows):
        first = k == 0
        started = r[0] >= info["t"] - 0.00005
        w.writerow([
            f"{r[0] - info['t']:.4f}", datetime.fromtimestamp(r[0]).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            k + 1, *r[1:-2], *("" if v is None else v for v in r[-2:]),
            (info["sku"] or "") if first else "", info["robot"] if first else "",
            1 if started else "", info["id"] if first else "",
            *([info["result"], " ".join(info["weak"]), " ".join(info["plugged"]),
               " ".join(map(str, info["held"])), " ".join(map(str, info["vac"])), info["colour"], " ".join(info["open"]),
               " ".join(map(str, info["pct"]))]
              if first else [""] * len(PICK_META)),
        ])
    return text.getvalue().encode()


def picks_zip(jobs, path):
    """Several picks in one zip. jobs: [(parts, info)]."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as z:
        for parts, info in jobs:
            z.writestr(info["file"], pick_csv(parts, info))


def _picks_table(infos):
    text = io.StringIO()
    w = csv.writer(text)
    channels = infos[0]["channels"]
    w.writerow(["pick_id", "human_time", "sku", "result", "colour", "weak_channels", "plugged_channels", "open_channels",
                *(f"{c}_held_kpa" for c in channels), *(f"{c}_vacuum_pct" for c in channels),
                *(f"{c}_of_best_pct" for c in channels)])
    for i in infos:
        w.writerow([i["id"], datetime.fromtimestamp(i["t"]).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], i["sku"] or "",
                    i["result"], i["colour"], " ".join(i["weak"]), " ".join(i["plugged"]), " ".join(i["open"]),
                    *i["held"], *i["vac"], *i["pct"]])
    return text.getvalue()


def run_zip(parts, name, infos, path):
    """A whole run in one zip: its part of each recording file, and a table of its picks."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        z.writestr(f"{name}__picks.csv", _picks_table(infos))
        for k, (s, e, f) in enumerate(parts, 1):
            with open(f.path, "rb") as src, z.open(f"{name}__{k:02d}.csv", "w", force_zip64=True) as out:
                out.write(src.readline())
                for _, line in _lines(src, f.base, _from(s, parts[0][0]), e):
                    out.write(line)


def _read_kept(path):
    """What a kept pick's CSV says about it, or None if it isn't one."""
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        reader = csv.reader(f)
        header, first = next(reader, []), next(reader, [])
    if len(first) != len(header) or PICK_META[0] not in header:
        return None
    channels = [header[i] for i in channel_columns(header)]
    at = {name: column(header, name) for name in ["sku", *PICK_META]}
    row = {name: first[i] if i is not None else "" for name, i in at.items()}

    def mask(text):
        marked = text.split()
        return sum(1 << i for i, c in enumerate(channels) if c in marked)

    def numbers(text):
        return [float(x) if x else None for x in text.split()] or [None] * len(channels)
    words = {"plugged": "p", **{word: c for c, word in COLOUR_WORDS.items()}}     # "plugged": the old word
    colour = words.get(row["pick_colour"])
    if colour is None:   # kept before there were colours: go by the number of weak channels
        colour = {"not measured": "n", "all plugged": "p", "all capped": "p", "all strong": "g", "1 weak": "a", "2 weak": "a"}.get(
            row["pick_result"], "r")
    return {"colour": colour, "channels": channels, "sku": row["sku"] or None, "simulated": "_SIM_" in os.path.basename(path),
            "weak": mask(row["weak_channels"]), "plugged": mask(row["plugged_channels"]), "open": mask(row["open_channels"]),
            "held": numbers(row["held_kpa"]), "pct": [-1 if p is None else round(p) for p in numbers(row["of_best_pct" if at["of_best_pct"] is not None else "vacuum_pct"])]}


# ---------------------------------------------------------------- putting files together
def pieces(files, a, b):
    """Split a..b into [(start, end, file)] so that each moment comes from one file
    only, even where an old manual recording ran during continuous recording."""
    covered, out = [], []
    for f in sorted(files, key=lambda f: (f.rank, f.start)):
        free = [(max(a, s), min(b, e + 0.001)) for s, e in f.spans if s < b and e >= a]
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


class Run:
    def __init__(self, sku, parts, test=None):
        self.sku, self.parts = sku, parts       # parts: [(file, first pick, past the last)]
        self.test = test                        # which test it was (see testmode.py), None if it's real work
        f, i, _ = parts[0]
        self.channels, self.simulated, self.start = f.channels, f.simulated, f.picks[i]

    @property
    def last(self):
        f, _, j = self.parts[-1]
        return f.picks[j - 1]

    def __len__(self):
        return sum(j - i for _, i, j in self.parts)

    def join(self, of):
        """One flat array out of each file's array; of(file) -> (array, values per pick)."""
        out = None
        for f, i, j in self.parts:
            a, n = of(f)
            piece = a[i * n:j * n]
            out = piece if out is None else out + piece
        return out

    def picks(self):
        return self.join(lambda f: (f.picks, 1))


def _cut(bits, edges):
    """Split stretches of picks, (start, sku, file, first pick, past the last), wherever Test Mode went on or off."""
    out = []
    for t, sku, f, i, j in bits:
        for e in edges[bisect.bisect_right(edges, t):]:
            if e > f.picks[j - 1]:
                break
            k = bisect.bisect_left(f.picks, e, i, j)
            if k > i:
                out.append((f.picks[i], sku, f, i, k))
                i = k
        out.append((f.picks[i], sku, f, i, j))
    return out


class History:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()   # held while an index is built: never take it when sampling
        self.cache = {}                # path -> (size, FileIndex or None)
        self.fresh = {}                # path -> FileIndex of files finished in this run of PMTemp
        self.labels = {}               # (file, start, picks, measured, rules) -> classify()
        self.kept_info = {}            # path -> (size, _read_kept())

    def start(self):
        for name in os.listdir(temp_dir()):   # left over from an interrupted download
            try:
                os.remove(os.path.join(temp_dir(), name))
            except OSError:
                pass
        threading.Thread(target=self._index_old_files, name="history", daemon=True).start()

    def put(self, index):
        self.fresh[index.path] = index

    def _index_old_files(self):
        """Once at start-up: files from older versions, newest first."""
        time.sleep(5)
        for _, _, load in sorted(self._files(), key=lambda f: -f[1]):
            self._load(load)

    # -- files --
    def _index(self, path, build=True):
        """The index of a finished file. build=False: only if that's quick, else raise LookupError."""
        done = self.fresh.get(path)
        if done:
            return done
        size = os.path.getsize(path)
        hit = self.cache.get(path)
        if hit and hit[0] == size:
            return hit[1]
        index = FileIndex.load(path, size)
        if index is None:
            if not build:
                raise LookupError(path)
            with self.lock:
                hit = self.cache.get(path)
                if hit and hit[0] == size:
                    return hit[1]
                index = run(build_index, path, self.engine.settings.get()["trigger_kpa"])
                if index is not None:
                    try:
                        index.save()
                    except OSError as e:
                        print(f"[history] could not save the index of {index.name}: {e}")
        if index is not None and os.path.dirname(path) == picks_dir():
            index.rank = 2
        self.cache[path] = (size, index)
        return index

    def _files(self, source=None, kept=False):
        """[(start, end, load)]: rough times, and load(build=True) giving the FileIndex or None."""
        if source:
            path = os.path.join(replay_dir(), source)
            index = self._index(path)
            if index is None:
                raise ValueError(f"{source} has no pressure data")
            return [(index.start, index.end, lambda build=True: index)]
        active = self.engine.recorder.active_index()
        out, seen = [], set()
        for folder in [recordings_dir()] + ([picks_dir()] if kept else []):
            for entry in os.scandir(folder):
                if not entry.name.endswith(".csv"):
                    continue
                seen.add(entry.path)
                if active and entry.path == active.path:
                    index = active
                else:
                    index = self.fresh.get(entry.path) or self.cache.get(entry.path, (0, None))[1]
                if index is not None:
                    out.append((index.start, index.end, lambda build=True, i=index: i))
                    continue
                try:
                    start, end = start_from_name(entry.name), entry.stat().st_mtime + 2
                except OSError:
                    continue
                if start is None or end < start:  # renamed or copied: only the contents can tell
                    start, end = 0, time.time()
                out.append((start - 10, end, lambda build=True, p=entry.path: self._index(p, build)))
        for store in (self.cache, self.fresh):
            for path in list(store):
                if path not in seen and os.path.dirname(path) == recordings_dir():
                    store.pop(path, None)
        return out

    @staticmethod
    def _load(load):
        try:
            return load()
        except OSError:  # deleted a moment ago
            return None

    def _between(self, a, b, source, kept=True):
        found = (self._load(load) for start, end, load in self._files(source, kept) if start < b and end >= a)
        return [f for f in found if f is not None and f.start < b and f.end >= a]

    # -- moments --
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
        files, best = self._files(source, True), None
        if forward:
            for start, end, load in sorted(files, key=lambda f: f[0]):
                if best is not None and start > best:
                    break
                index = self._load(load) if end > t else None
                i = bisect.bisect_right(index.picks, t + SAME_PICK_S) if index else 0
                if index and i < len(index.picks) and (best is None or index.picks[i] < best):
                    best = index.picks[i]
        else:
            for start, end, load in sorted(files, key=lambda f: -f[1]):
                if best is not None and end < best:
                    break
                index = self._load(load) if start < t else None
                i = bisect.bisect_left(index.picks, t - SAME_PICK_S) if index else 0
                if i and (best is None or index.picks[i - 1] > best):
                    best = index.picks[i - 1]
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
            picks += f.picks[bisect.bisect_left(f.picks, _from(s, a)):bisect.bisect_left(f.picks, e)]
        return {"spans": spans, "picks": picks}

    @staticmethod
    def _bare(parts):
        return [(s, e, f.bare()) for s, e, f in parts]

    def window(self, a, b, source=None):
        """Every row between a and b, in segments that each come from one file (gzipped JSON)."""
        if not 0 < b - a <= MAX_WINDOW_S:
            raise ValueError("Bad time range")
        parts = pieces(self._between(a, b, source), a, b)
        return run(window_json, self._bare(parts), a) if parts else window_json([], a)

    # -- runs --
    def _runs(self, source=None, last_s=None):
        """([Run], oldest first; how many files haven't been read yet).
        last_s: only look at files from this long before the newest one ended."""
        files, waiting = [], 0
        found = self._files(source)
        since = max((end for _, end, _ in found), default=0) - last_s if last_s else 0
        for _, end, load in found:
            if end < since:
                continue
            try:
                index = load(build=False)
            except LookupError:
                waiting += 1
                continue
            except OSError:
                continue
            if index is not None and len(index.picks):
                files.append(index)
        files.sort(key=lambda f: (f.rank, f.start))
        bits, taken = [], []
        for f in files:
            over = [s for g in taken if f.rank and g.start < f.end and g.end > f.start for s in g.spans]
            for i, j, sku in f.stretches():
                if not over:
                    bits.append((f.picks[i], sku, f, i, j))
                    continue
                first = None   # leave out picks that a better file has too
                for k in range(i, j + 1):
                    free = k < j and not any(s - 0.001 <= f.picks[k] <= e for s, e in over)
                    if free and first is None:
                        first = k
                    elif not free and first is not None:
                        bits.append((f.picks[first], sku, f, first, k))
                        first = None
            taken.append(f)
        runs = []
        tests = None if source else self.engine.tests     # an uploaded file may be another robot's
        if tests:
            bits = _cut(bits, tests.edges())
        for t, sku, f, i, j in sorted(bits, key=lambda b: b[0]):
            r, test = runs[-1] if runs else None, tests.at(t) if tests else None
            if (r and r.test == test and t - r.last < RUN_GAP_S and (not sku or not r.sku or sku == r.sku)
                    and r.channels == f.channels and r.simulated == f.simulated):
                r.parts.append((f, i, j))
                r.sku = r.sku or sku
            else:
                runs.append(Run(sku, [(f, i, j)], test))
        return runs, waiting

    def _classify(self, runs):
        """{run: classify()} for each run, remembering the answers."""
        rules = self.engine.settings.get()["labelling"]
        out, keys, jobs = {}, {}, []
        for r in runs:
            n = len(r.channels)
            drops = r.join(lambda f: (f.drops, n))
            measured = sum(1 for d in drops[::n] if d == d)
            rule = labelling.resolve(rules, r.sku)
            keys[r] = (r.parts[0][0].path, r.start, len(r), measured, labelling.key(rule))
            hit = self.labels.get(keys[r])
            if hit:
                out[r] = hit
            else:
                jobs.append((r, (n, drops, r.join(lambda f: (f.held, n)), r.join(lambda f: (f.full, n)), rule,
                                 labelling.kinds(rule, r.channels), r.join(lambda f: (f.touch, n)), r.sku,
                                 r.join(lambda f: (f.air, n)))))
        if jobs:
            for (r, _), answer in zip(jobs, run(_classify_all, [args for _, args in jobs])):
                # An earlier answer for this run, from when it was shorter, is no use now
                for old in [k for k in list(self.labels) if k[:2] == keys[r][:2]]:
                    self.labels.pop(old, None)
                self.labels[keys[r]] = out[r] = answer
        return out

    def latest_run(self):
        runs = self._runs(last_s=86400)[0]
        return runs[-1] if runs else None

    def run_before(self, r):
        """The run of the same SKU before this one, or None."""
        return next((x for x in reversed(self._runs()[0]) if x.last < r.start and x.sku == r.sku
                     and (x.test is None or r.test is not None)
                     and x.channels == r.channels), None)

    def classified(self, r):
        return self._classify([r])[r]

    def _summary(self, r, c):
        n, counts = len(r.channels), {}
        rule = labelling.resolve(self.engine.settings.get()["labelling"], r.sku)
        for k in range(len(r)):
            if c["pct"][k * n] < 0:
                label = "none"
            elif c["plugged"][k] == (1 << n) - 1:
                label = "plugged"
            else:
                label = str(bin(c["weak"][k]).count("1"))
            counts[label] = counts.get(label, 0) + 1
        often = [i for i in range(n) if 2 * sum(p >> i & 1 for p in c["plugged"]) > len(r)]
        gaps = [i for i in range(n) if 2 * sum(p >> i & 1 for p in c["open"]) > len(r)]
        counted = [p for p, x in zip(c["unlatched"], c["colour"]) if x != "n"]
        unlatched = [i for i in range(n) if len(counted) >= measure.AIR_MIN_PICKS
                     and sum(p >> i & 1 for p in counted) >= measure.UNLATCHED_SHARE * len(counted)]
        off = measure.sensors_off(n, c["offset"])
        return {"start": r.start, "end": r.last, "sku": r.sku, "picks": len(r), "channels": r.channels,
                "simulated": r.simulated, "test": r.test is not None, "counts": counts, "colours": {x: c["colour"].count(x) for x in "garpn"},
                "kinds": c["kinds"], "set_kinds": labelling.kinds(rule, r.channels), "rules": labelling.key(rule),
                "middle": _middle_words(r.channels, c["middle"]), "plugged_channels": [r.channels[i] for i in often],
                "open_channels": [r.channels[i] for i in gaps], "unlatched_channels": [r.channels[i] for i in unlatched],
                # unreliable sensors, and how far each reads above (+) or below the others at rest, kPa
                "unreliable_channels": [r.channels[i] for i in off], "sensor_kpa": [off.get(i) for i in range(n)],
                "best": c["best"], "best_kpa": c["best_kpa"], "limit_kpa": c["limit_kpa"], "ambient": c["ambient"],
                "ambients": c["ambients"], "best_vac": c["best_vac"], "limit_vac": c["limit_vac"],
                # what each channel's own levels were in this run, as % vacuum: below the second, it failed to latch
                "air_vac": [None if a is None or b is None else measure.vacuum(a, b) for a, b in zip(c["air"], c["ambients"])],
                "latch_vac": [None if a is None or b is None else measure.vacuum(a + measure.AIR_KPA, b)
                              for a, b in zip(c["air"], c["ambients"])]}

    def runs(self, source=None):
        runs, waiting = self._runs(source)
        labels = self._classify(runs)
        return {"runs": [self._summary(r, labels[r]) for r in reversed(runs)], "waiting": waiting,
                "kept": 0 if source else len(self._kept_files())}

    def _run_at(self, t, runs):
        return next((r for r in runs if r.start - SAME_PICK_S <= t <= r.last + SAME_PICK_S), None)

    @staticmethod
    def _next_start(r, runs):
        """When the run after this one starts, so as not to include any of it."""
        return min((x.start for x in runs if x.start > r.last), default=math.inf)

    def run(self, t, source=None):
        """The run that the pick at t belongs to, with every pick's label."""
        r = self._run_at(t, self._runs(source)[0])
        if r is None:
            return {"run": None}
        c, n = self._classify([r])[r], len(r.channels)
        held = [None if h != h else round(h, 1) for h in r.join(lambda f: (f.held, n))]
        vac = [None if d != d else measure.vacuum(d, d + h) for d, h in zip(r.join(lambda f: (f.drops, n)), held)]
        return {"run": self._summary(r, c), "t": list(r.picks()), "weak": c["weak"], "very": c["very"],
                "plugged": c["plugged"], "open": c["open"], "unlatched": c["unlatched"], "colour": "".join(c["colour"]), "pct": c["pct"],
                "held": held, "vac": vac}

    # -- single picks --
    def _robot(self, path):
        """Which robot a file is from. An uploaded one may not say."""
        from .recorder import robot_tag
        return (robot_code(os.path.basename(path).split("_", 1)[0])
                or (robot_tag(self.engine.settings.get()["pikpak_name"])
                    if os.path.dirname(path) != replay_dir() else "unknown"))

    def _details(self, r, c, k):
        """Everything known about pick number k of a run, in words."""
        from .recorder import for_name, pick_id
        n = len(r.channels)
        left = k
        for f, i, j in r.parts:
            if left < j - i:
                break
            left -= j - i
        i += left
        t, held, drops = f.picks[i], f.held[i * n:i * n + n], f.drops[i * n:i * n + n]
        measured = c["pct"][k * n] >= 0
        robot = self._robot(f.path)
        name = f"{robot}_{'SIM_' if r.simulated else ''}pick_{pick_id('', t)[1:]}"
        return {"t": t, "channels": r.channels, "sku": r.sku, "robot": robot, "id": pick_id(robot, t),
                "file": name + (f"__{for_name(r.sku)}" if r.sku else "") + ".csv",
                "result": measure.result(n, c["weak"][k], c["plugged"][k], measured, c["open"][k]),
                "colour": COLOUR_WORDS[c["colour"][k]],
                "weak": measure.names(r.channels, c["weak"][k]),
                "plugged": measure.names(r.channels, c["plugged"][k]),
                "open": measure.names(r.channels, c["open"][k]),
                "held": [round(h, 2) for h in held] if measured else [],
                "vac": [measure.vacuum(d, d + h) if d == d else -1 for d, h in zip(drops, held)] if measured else [],
                "pct": c["pct"][k * n:k * n + n] if measured else []}

    def _find(self, ts, source):
        """[(pick's details, parts of its own CSV)] for picks that are still in the recordings."""
        runs, _ = self._runs(source)
        wanted = {}
        for t in ts:
            r = self._run_at(t, runs)
            if r is not None:
                wanted.setdefault(r, []).append(t)
        labels, out = self._classify(list(wanted)), []
        for r, times in wanted.items():
            all_picks = r.picks()
            for t in times:
                k = bisect.bisect_left(all_picks, t - SAME_PICK_S)
                if k == len(all_picks) or abs(all_picks[k] - t) > SAME_PICK_S:
                    continue
                t = all_picks[k]
                after = all_picks[k + 1] if k + 1 < len(all_picks) else self._next_start(r, runs)
                a, b = t - BEFORE_S, min(after, t + AFTER_S)
                files = [f for f, _, _ in r.parts if f.start < b and f.end >= a]
                out.append((self._details(r, labels[r], k), self._bare(pieces(files, a, b))))
        return out

    def _kept_files(self):
        """{start of pick: path}"""
        out = {}
        for entry in os.scandir(picks_dir()):
            if entry.name.endswith(".csv"):
                index = self._load(lambda p=entry.path: self._index(p))
                if index and len(index.picks):
                    out[index.picks[0]] = entry.path
        return out

    def kept_path(self, t):
        return next((p for at, p in self._kept_files().items() if abs(at - t) <= SAME_PICK_S), None)

    def pick_file(self, t, source=None):
        """(file name, CSV) of one pick."""
        for info, parts in self._find([t], source):
            return info["file"], run(pick_csv, parts, info)
        path = None if source else self.kept_path(t)
        if not path:
            raise ValueError("That pick isn't in the recordings any more")
        with open(path, "rb") as f:
            return os.path.basename(path), f.read()

    def picks_file(self, ts, source=None):
        """(file name, path of a temporary zip) of several picks."""
        if not 0 < len(ts) <= MAX_PICKS_ZIP:
            raise ValueError(f"Choose between 1 and {MAX_PICKS_ZIP} picks")
        path = os.path.join(temp_dir(), uuid.uuid4().hex)
        jobs = [(parts, info) for info, parts in self._find(ts, source)]
        found = {info["t"] for _, info in jobs}
        kept = {} if source else self._kept_files()
        extra = [p for at, p in kept.items() if at not in found and any(abs(at - t) <= SAME_PICK_S for t in ts)
                 and not any(abs(at - t) <= SAME_PICK_S for t in found)]
        if not jobs and not extra:
            raise ValueError("Those picks aren't in the recordings any more")
        run(picks_zip, jobs, path)
        with zipfile.ZipFile(path, "a", zipfile.ZIP_DEFLATED) as z:
            for p in extra:
                z.write(p, os.path.basename(p))
            photos = [] if source else (
                [(info["file"], self.engine.photos.find(info["t"])) for _, info in jobs]
                + [(os.path.basename(p), self.engine.photos.beside(p)) for p in extra])
            for name, shots in photos:
                for delay, took, p in shots:
                    z.write(p, f"{name[:-4]}__photo_{delay}_{took}.jpg", zipfile.ZIP_STORED)
        robot = self._robot(os.path.join(replay_dir(), source) if source else "")
        return f"{robot}_{len(jobs) + len(extra)}_picks_{datetime.now():%Y-%m-%d_%H-%M-%S}.zip", path

    def run_file(self, t, source=None):
        """(file name, path of a temporary zip) of a whole run."""
        from .recorder import for_name
        runs = self._runs(source)[0]
        r = self._run_at(t, runs)
        if r is None:
            raise ValueError("That run isn't in the recordings any more")
        c = self._classify([r])[r]
        infos = [self._details(r, c, k) for k in range(len(r))]
        a, b = r.start - BEFORE_S, min(r.last + AFTER_S, self._next_start(r, runs))
        files = list({f.path: f for f, _, _ in r.parts}.values())
        name = (f"{infos[0]['robot']}_{'SIM_' if r.simulated else ''}run_"
                f"{datetime.fromtimestamp(r.start):%Y-%m-%d_%H-%M}" + (f"__{for_name(r.sku)}" if r.sku else ""))
        path = os.path.join(temp_dir(), uuid.uuid4().hex)
        # One piece per file: gaps inside a file are just jumps in its timestamps
        whole = [(max(a, f.start), min(b, f.end + 0.001), f.bare()) for f in files]
        run(run_zip, sorted(whole, key=lambda p: p[0]), name, infos, path)
        return name + ".zip", path

    def tiles(self, ts, length, source=None):
        """Coarse traces of these picks (gzipped JSON), length seconds from each pick's start."""
        if len(ts) > MAX_TILES or not 0 < length <= 60:
            raise ValueError("Too much at once")
        if not ts:
            return tiles_json([])
        files = self._files(source, True)
        loaded, jobs = {}, []
        for t in ts:
            near = []
            for k, (start, end, load) in enumerate(files):
                if start < t + length and end >= t - 1:
                    if k not in loaded:
                        loaded[k] = self._load(load)
                    if loaded[k] is not None:
                        near.append(loaded[k])
            after = [f.picks[i] for f in near for i in [bisect.bisect_right(f.picks, t + SAME_PICK_S)]
                     if i < len(f.picks)]
            a, b = t - TILE_BEFORE_S, min([t + length, *after])
            jobs.append((t, a, self._bare(pieces(near, a, b))))
        return run(tiles_json, jobs)

    # -- kept picks --
    def keep(self, ts, on):
        """Save picks as files of their own, or delete those files. Returns how many changed."""
        if not 0 < len(ts) <= MAX_PICKS_ZIP:
            raise ValueError(f"Choose between 1 and {MAX_PICKS_ZIP} picks")
        kept = self._kept_files()
        have = {t: next((p for at, p in kept.items() if abs(at - t) <= SAME_PICK_S), None) for t in ts}
        if not on:
            for path in filter(None, have.values()):
                for p in [path, index_path(path)] + [s[2] for s in self.engine.photos.beside(path)]:
                    if os.path.exists(p):
                        os.remove(p)
                self.cache.pop(path, None)
                self.kept_info.pop(path, None)
            return sum(p is not None for p in have.values())
        done = 0
        for info, parts in self._find([t for t, p in have.items() if p is None], None):
            path = os.path.join(picks_dir(), info["file"])
            with open(path + ".part", "wb") as f:
                f.write(run(pick_csv, parts, info))
            os.replace(path + ".part", path)
            index = run(build_index, path, 10)
            # human_time is cut to 1 ms; the exact start is known here
            shift = info["t"] - index.base
            index.base = info["t"]
            index.spans = [[round(s + shift, 4), round(e + shift, 4)] for s, e in index.spans]
            index.picks = array("d", [info["t"]])
            index.save()
            for delay, took, photo in self.engine.photos.find(info["t"]):
                shutil.copyfile(photo, f"{path[:-4]}__photo_{delay}_{took}.jpg")
            done += 1
        return done

    def kept(self):
        """Every kept pick, newest first, in the same form as a run. Channels can differ between picks."""
        out = []
        for t, path in sorted(self._kept_files().items(), reverse=True):
            size = os.path.getsize(path)
            hit = self.kept_info.get(path)
            if not hit or hit[0] != size:
                hit = self.kept_info[path] = (size, _read_kept(path))
            if hit[1]:
                out.append(dict(hit[1], t=t))
        return {"picks": out}


def _middle_words(channels, m):
    """What the run's summary says about the suspected secondary channel, or None."""
    if not m or m["channel"] is None:
        return None
    return {"channel": channels[m["channel"]], "applied": m["applied"], "lead_ms": m["lead"], "why": m["why"]}


def _classify_all(jobs):
    return [measure.classify(*args) for args in jobs]
