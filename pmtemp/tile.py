"""This robot's tile on PMT-Emperor, the fleet TV: its colour, and why.

It's decided here rather than there because the rules are per robot and SKU (see
labelling.py). Emperor reads it from /api/status. The one thing a Pi can't say about itself is
that it's offline, so Emperor works that out.
"""
import threading
import time

from . import labelling
from .history import _classify_all
from .picks import AIR_MIN_PICKS, UNLATCHED_SHARE, sensors_off
from .workers import run

LOOK_S = 4
RANK = {"green": 0, "amber": 1, "red": 2}


def judge(rule, c, channels, plugged_before=None):
    """The verdict on a run. c: picks.classify() of it. plugged_before: names of the channels
    that were capped in this SKU's run before, None if there wasn't one.
    Returns {"level": None (too few picks) or a colour, "reasons", "window"}."""
    t = rule["tile"]
    counted = [x for x in c["colour"] if x in "gar"][-t["window"]:]
    n, good = len(counted), counted.count("g")
    window = {"picks": n, "green": good, "amber": counted.count("a"), "red": counted.count("r"),
              "good_pct": round(100 * good / n, 1) if n else None}
    reasons = []

    def why(level, text):
        reasons.append({"level": level, "text": text})

    enough = n >= t["min_picks"]
    if enough:
        pct = 100 * good / n
        level = "red" if pct < t["good_red"] else "amber" if pct < t["good_amber"] else None
        if level:
            why(level, f"{pct:.0f}% good, limit {t['good_red' if level == 'red' else 'good_amber']:g}%")
        if c["best_vac"] is not None:
            for level in ("red", "amber"):
                limit = t[f"best_{level}"]
                if limit and c["best_vac"] < limit:
                    why(level, f"best vacuum {c['best_vac']:g}%, limit {limit:g}%")
                    break
        if t["plugged"] != "off" and plugged_before is not None:
            kinds = c["kinds"]
            now = [p for p, x in zip(c["plugged"], c["colour"]) if x != "n"][-t["window"]:]
            for i, name in enumerate(channels):
                if kinds[i] != "ignore" and name not in plugged_before and 2 * sum(p >> i & 1 for p in now) > len(now):
                    why(t["plugged"], f"{name} newly capped")
    if t["open"] != "off":
        # Said as soon as it's found, however few picks: it's a fault to fix, not a matter of how picks went
        kinds = c["kinds"]
        now = [p for p, x in zip(c["open"], c["colour"]) if x != "n"][-t["window"]:]
        for i, name in enumerate(channels):
            if kinds[i] != "ignore" and 2 * sum(p >> i & 1 for p in now) > len(now):
                why(t["open"], f"{name} open: cap it or check its hose")
    if t["latch"] != "off":
        # Normal bag picks miss on up to about half of 50 in a row; a failed cup or hose on all of them (picks.py)
        kinds = c["kinds"]
        now = [p for p, x in zip(c["unlatched"], c["colour"]) if x != "n"][-t["window"]:]
        if len(now) >= AIR_MIN_PICKS:
            for i, name in enumerate(channels):
                if kinds[i] == "critical" and sum(p >> i & 1 for p in now) >= UNLATCHED_SHARE * len(now):
                    why(t["latch"], f"{name}: consistent latch failure, check its cup and hose")
    if t["sensor"] != "off":
        # Said however few picks, as soon as it's sure: it's about the data, not how picks went
        looked = [k for k, x in enumerate(c["colour"]) if x in "gar"][-t["window"]:]
        for i, off in sensors_off(len(channels), c["offset"], looked).items():
            why(t["sensor"], f"{channels[i]}: unreliable sensor, reads {abs(off):g} kPa "
                f"{'above' if off > 0 else 'below'} the others at rest")
    reasons.sort(key=lambda r: -RANK[r["level"]])
    return {"level": (reasons[0]["level"] if reasons else "green") if enough else reasons[0]["level"] if reasons else None,
            "reasons": reasons, "window": window}


def plugged_names(channels, c):
    """Channels that were capped for most of a run."""
    n = len(c["plugged"])
    return [name for i, name in enumerate(channels) if 2 * sum(p >> i & 1 for p in c["plugged"]) > n]


class Tile:
    def __init__(self, engine):
        self.engine = engine
        self.found = None         # the verdict on the newest run
        self.seen = None          # what it was based on
        self.before = (None, None)   # (start of the newest run, what was capped in the one before)

    def start(self):
        threading.Thread(target=self._watch, name="tile", daemon=True).start()

    def _watch(self):
        time.sleep(3)
        while True:
            try:
                self._look()
            except Exception as e:
                print(f"[tile] {type(e).__name__}: {e}")
            time.sleep(LOOK_S)

    def _look(self):
        h = self.engine.history
        r = h.latest_run()
        if r is None:
            self.found = self.seen = None
            return
        rules = self.engine.settings.get()["labelling"]
        rule = labelling.resolve(rules, r.sku)
        c = h.classified(r)
        seen = (r.start, len(r), sum(x != "n" for x in c["colour"]), str(rule))
        if seen == self.seen:
            return
        if self.before[0] != r.start:
            old = h.run_before(r)
            self.before = (r.start, plugged_names(old.channels, h.classified(old)) if old else None)
        verdict = judge(rule, c, r.channels, self.before[1])
        self.found = dict(verdict, sku=r.sku, last_pick=r.last, run=h._summary(r, c),
                          own_rules=r.sku in rules["skus"], idle_min=rule["tile"]["idle_min"],
                          fault=rule["tile"]["fault"])
        self.seen = seen

    def status(self):
        """What Emperor shows. state: "fault", "picking" or "idle"."""
        f, error = self.found, self.engine.sampler.error
        if error:
            level = f["fault"] if f else self.engine.settings.get()["labelling"]["default"]["tile"]["fault"]
            if level != "off":
                return dict(f or {}, state="fault", level=level,
                            reasons=[{"level": level, "text": f"sensors can't be read: {error}"}])
        if f is None:
            return {"state": "idle", "level": None, "reasons": []}
        picking = time.time() - f["last_pick"] < f["idle_min"] * 60
        return dict(f, state="picking" if picking else "idle", level=f["level"] if picking else None)


# ---------------------------------------------------------------- trying rules out on past runs
MAX_RUNS = 6


def preview(engine, sku, given):
    """What these rules would make of the newest runs of a SKU (None: of any SKU), next to
    what the saved ones do, and how often each channel is weak."""
    h, saved = engine.history, engine.settings.get()["labelling"]
    rules = labelling.clean(given)
    runs = [r for r in h._runs()[0] if sku is None or (r.sku or "unknown") == sku][-MAX_RUNS:]
    jobs = []
    for r in runs:
        for which in (rules, saved):
            rule = labelling.resolve(which, r.sku)
            jobs.append((len(r.channels), r.join(lambda f: (f.drops, len(f.channels))),
                         r.join(lambda f: (f.held, len(f.channels))),
                         r.join(lambda f: (f.full, len(f.channels))), rule, labelling.kinds(rule, r.channels),
                         r.join(lambda f: (f.touch, len(f.channels))), r.sku,
                         r.join(lambda f: (f.air, len(f.channels)))))
    answers = run(_classify_all, jobs) if jobs else []
    out, weak, seen = [], {}, {}
    plugged = None
    for k, r in enumerate(runs):
        item = {"start": r.start, "end": r.last, "sku": r.sku, "picks": len(r)}
        for name, which, c in (("new", rules, answers[2 * k]), ("saved", saved, answers[2 * k + 1])):
            rule = labelling.resolve(which, r.sku)
            item[name] = {"colours": {x: c["colour"].count(x) for x in "garpn"},
                          "tile": judge(rule, c, r.channels, plugged)}
        c, n = answers[2 * k], len(r.channels)
        limit = labelling.resolve(rules, r.sku)["amber_pct"]
        for i, name in enumerate(r.channels):
            values = [p for p, m in zip(c["pct"][i::n], c["plugged"]) if p >= 0 and not m >> i & 1]
            weak[name] = weak.get(name, 0) + sum(p < limit for p in values)
            seen[name] = seen.get(name, 0) + len(values)
        plugged = plugged_names(r.channels, c) if sku is not None else None
        out.append(item)
    channels = [{"name": name, "picks": seen[name], "weak_pct": round(100 * weak[name] / seen[name]) if seen[name] else None}
                for name in seen]
    # One that's usually weak while most of the others hardly ever are is probably meant to be
    shares = sorted(c["weak_pct"] for c in channels if c["weak_pct"] is not None)
    usual = shares[(len(shares) - 1) // 2] if shares else 0
    for c in channels:
        c["suggest"] = bool(sku and c["picks"] >= 50 and c["weak_pct"] >= 40 and usual <= 15)
    return {"runs": out[::-1], "channels": channels}
