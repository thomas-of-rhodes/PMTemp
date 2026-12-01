"""Recording scheduler: a weekly timetable of slots, plus "record all the time".

A slot fires at its start time on its days. If it is marked "only while
picking", it waits (up to pick_wait_min) for the first detected pick and then
records; if no pick comes, it is skipped and logged.
"""
import collections
import json
import os
import threading
import time
from datetime import datetime, timedelta

from .settings import data_dir

DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
PLAIN_WINDOW = timedelta(minutes=2)   # a plain slot still fires if PMTemp starts up within this


class Scheduler:
    def __init__(self, engine):
        self.engine = engine
        self.log = collections.deque(maxlen=30)
        self.waiting = None
        self.state_path = os.path.join(data_dir(), "schedule_state.json")
        self.fired = self._load()
        self.thread = threading.Thread(target=self._run, name="scheduler", daemon=True)

    def start(self):
        self.thread.start()

    def note(self, text):
        self.log.appendleft({"at": time.time(), "text": text})
        print(f"[scheduler] {text}")

    # -- persistence of which slots already fired --
    def _load(self):
        try:
            with open(self.state_path) as f:
                return set(json.load(f))
        except (OSError, ValueError):
            return set()

    def _save(self):
        cutoff = (datetime.now() - timedelta(days=8)).date().isoformat()
        self.fired = {k for k in self.fired if k.rsplit("|", 1)[-1] >= cutoff}
        try:
            with open(self.state_path, "w") as f:
                json.dump(sorted(self.fired), f)
        except OSError as e:
            print(f"[scheduler] could not save state: {e}")

    # -- loop --
    def _run(self):
        while True:
            try:
                self.tick()
            except Exception as e:
                print(f"[scheduler] {type(e).__name__}: {e}")
            time.sleep(1)

    def tick(self, now=None):
        cfg = self.engine.settings.get()
        rec = self.engine.recorder
        sampler = self.engine.sampler
        now = now or datetime.now()

        # Record all the time
        if cfg["continuous"]:
            if rec.continuous is None and sampler.channels and not sampler.error:
                try:
                    rec.start_continuous(cfg["continuous_split_min"])
                except RuntimeError as e:
                    print(f"[scheduler] continuous: {e}")
        elif rec.continuous is not None:
            rec.stop_continuous("turned off")
            self.note("Record all the time: turned off")

        # A slot waiting for the robot to start picking
        w = self.waiting
        if w:
            trig = sampler.trigger
            if trig is not w["trig"]:  # sampler restarted; count from the new detector
                w["trig"], w["picks0"] = trig, trig.count
            if trig.count > w["picks0"]:
                self.waiting = None
                self._start(w["minutes"], f"scheduled {w['label']}, picks detected")
            elif now >= w["until"]:
                self.waiting = None
                self.note(f"{w['label']}: skipped, no picks within {cfg['pick_wait_min']} min")

        # Timetable
        for i, r in enumerate(cfg["schedule"]):
            if not r["enabled"] or now.weekday() not in r["days"]:
                continue
            hh, mm = map(int, r["start"].split(":"))
            start = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            window = timedelta(minutes=cfg["pick_wait_min"]) if r["only_picking"] else PLAIN_WINDOW
            if not start <= now < start + window:
                continue
            key = f"{i}|{r['start']}|{now.date().isoformat()}"
            if key in self.fired:
                continue
            self.fired.add(key)
            self._save()
            label = f"{DAY_NAMES[now.weekday()]} {r['start']} slot"
            if rec.episode is not None or self.waiting:
                self.note(f"{label}: skipped, another recording was already running")
            elif r["only_picking"]:
                self.waiting = {"label": label, "minutes": r["minutes"], "until": start + window,
                                "trig": sampler.trigger, "picks0": sampler.trigger.count}
                self.note(f"{label}: waiting for picks (until {(start + window):%H:%M})")
            else:
                self._start(r["minutes"], f"scheduled {label}")

    def _start(self, minutes, reason):
        try:
            name = self.engine.recorder.start(minutes, reason)
            self.note(f"Recording {name} ({minutes:g} min): {reason}")
        except RuntimeError as e:
            self.note(f"Could not start a scheduled recording: {e}")

    # -- info --
    def next_slot(self, cfg, now=None):
        now = now or datetime.now()
        best = None
        for d in range(8):
            day = (now + timedelta(days=d)).date()
            for i, r in enumerate(cfg["schedule"]):
                if not r["enabled"] or day.weekday() not in r["days"]:
                    continue
                hh, mm = map(int, r["start"].split(":"))
                at = datetime(day.year, day.month, day.day, hh, mm)
                if at <= now or f"{i}|{r['start']}|{day.isoformat()}" in self.fired:
                    continue
                if best is None or at < best[0]:
                    best = (at, r)
        if not best:
            return None
        at, r = best
        return {"at": at.timestamp(), "text": f"{DAY_NAMES[at.weekday()]} {at:%d %b %H:%M}",
                "minutes": r["minutes"], "only_picking": r["only_picking"]}

    def status(self):
        cfg = self.engine.settings.get()
        w = self.waiting
        return {
            "next": self.next_slot(cfg),
            "waiting": {"label": w["label"], "until": w["until"].timestamp()} if w else None,
            "log": list(self.log),
        }
