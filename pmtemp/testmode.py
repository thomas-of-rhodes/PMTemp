"""Test Mode: a switch for picks that aren't real work, such as an endurance test.

It latches. It's released by the end of the run (see history.py: RUN_GAP_S without a pick, or
another product), or by hand. Runs are worked out from the recordings, so what's kept here is only
when it was on: [{"from", "to" (None while it's on), "last", "sku"}], oldest first. A run never
straddles either end of one, so real picks from before it was pressed still count.
"""
import json
import os
import threading
import time

from .settings import data_dir

UNUSED_S = 3600        # pressed, but no pick came for this long
SAVE_S = 60            # how often the time of the last pick is saved, to spare the SD card
CLOCK_BACK_S = 5.0
KEEP = 1000


class TestMode:
    def __init__(self, gap_s, path=None, now=time.time):
        self.gap_s, self.now = gap_s, now
        self.path = path or os.path.join(data_dir(), "tests.json")
        self.lock = threading.RLock()
        self.saved_last = 0
        try:
            with open(self.path) as f:
                self.spans = [{"from": float(s["from"]), "to": None if s["to"] is None else float(s["to"]),
                               "last": None if s["last"] is None else float(s["last"]), "sku": s["sku"]} for s in json.load(f)]
        except FileNotFoundError:
            self.spans = []
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f"[test mode] ignoring bad {self.path}: {e}")
            self.spans = []

    def _save(self):
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self.spans[-KEEP:], f)
            os.replace(tmp, self.path)
        except OSError as e:      # e.g. the card is full. It still works until a restart
            print(f"[test mode] could not save: {e}")

    def _end(self, to):
        s = self.spans[-1]
        if s["last"] is None or to <= s["from"]:
            self.spans = self.spans[:-1]       # there was nothing in it
        else:
            self.spans = [*self.spans[:-1], dict(s, to=to)]
        self._save()

    def _begin(self, t):
        self.spans = [*self.spans, {"from": t, "to": None, "last": None, "sku": None}]
        self.saved_last = 0
        self._save()

    def current(self):
        """What it's on for, or None. Releases it if the run has ended."""
        with self.lock:
            s = self.spans[-1] if self.spans else None
            if s is None or s["to"] is not None:
                return None
            if s["last"] is None:
                if self.now() - s["from"] >= UNUSED_S:
                    self._end(s["from"])
                    return None
            elif self.now() - s["last"] >= self.gap_s:
                # After a power cut, the last pick can have been up to SAVE_S later than was saved
                self._end(s["last"] + SAVE_S + 1)
                return None
            return self.spans[-1]

    def switch(self, on):
        with self.lock:
            is_on = self.current() is not None
            if on and not is_on:
                self._begin(self.now())
            elif is_on and not on:
                self._end(self.now())

    def on_pick(self, t, sku):
        """A pick was recorded. t: its start, as in the recording's index."""
        with self.lock:
            s = self.current()
            if s is None or t < s["from"] - CLOCK_BACK_S and s["last"] is None:
                return
            if s["last"] is not None and t < s["last"] - CLOCK_BACK_S:      # the clock went back: carry on from there
                self._end(s["last"] + 1)
                self._begin(t)
            elif t < s["from"]:
                return                                                      # it had started just before
            elif sku and s["sku"] and sku != s["sku"]:
                return self._end(t)
            s = self.spans[-1]
            s["last"], s["sku"] = t, sku or s["sku"]
            if t - self.saved_last >= SAVE_S:
                self.saved_last = t
                self._save()

    def at(self, t):
        """Which test a moment belongs to (its "from"), or None."""
        return next((s["from"] for s in reversed(self.spans)
                     if s["from"] <= t and (s["to"] is None or t < s["to"])), None)

    def edges(self):
        return sorted({e for s in self.spans for e in (s["from"], s["to"]) if e is not None})

    def status(self):
        s = self.current()
        return {"on": bool(s), "since": s["from"] if s else None, "started": bool(s and s["last"]),
                "gap_min": round(self.gap_s / 60)}
