"""Measures each pick, and labels it by what was measured: how many channels were weak.

For each channel of each pick we keep the pressure it held just before release, and how
far below ambient that was (the "drop"). The label is worked out later, for a whole run
of picks, because what counts as weak depends on the vacuum available at the time: a
channel is weak if its drop is under a set % of the best in the run (or, if so chosen, under
a fixed number of kPa). The colour then follows from the rules in labelling.py.

A plugged channel (an ejector with no cups on it) gives the same reading every time,
which real cups on real product never do. Plugged channels aren't counted.
"""
import collections
import math
from array import array

AMBIENT_S = 0.3            # ambient is measured over this long before the pick...
AMBIENT_SKIP_S = 0.03      # ...but not right up to it, as the pressure may already be falling
HELD_FROM_S, HELD_TO_S = 0.25, 0.03   # held pressure: this long before release
MIN_HOLD_S = 0.5           # anything shorter isn't a pick that can be measured
MAX_HOLD_S = 20.0
RELEASED_KPA = 5.0         # without solenoid data: "back at ambient" tolerance

PLUG_PICKS = 20            # a plugged channel stays within PLUG_KPA for this many picks in a row
PLUG_MIN_PICKS = 10        # in a short run, the whole run will do if it has this many
PLUG_KPA = 1.0
PLUG_SHORT_KPA = 0.8        # stricter when there are fewer picks to go by
PLUG_MIN_PCT = 90          # and it pulls about as deep as anything else

NAN = float("nan")


def median(values):
    values = sorted(values)
    n = len(values)
    return (values[(n - 1) // 2] + values[n // 2]) / 2


class PickMeter:
    """Feed it every sample; it hands back each pick's measurements once the pick is over."""

    def __init__(self):
        self.recent = collections.deque()   # the last AMBIENT_S of (t, pressures)
        self.ambient = None
        self.key = None                     # the caller's name for the pick under way
        self.start = 0.0
        self.rows = []
        self.released = None                # set by feed() when a pick that counts lets go: its key

    def feed(self, t, pressures, vac, key=None):
        """key: not None when a pick starts at this sample. Returns [(key, (drops, held))]."""
        done, self.released = [], None
        if key is not None:
            done = self.flush()
            before = [p for s, p in self.recent if t - AMBIENT_S <= s <= t - AMBIENT_SKIP_S]
            if before and len(before[0]) == len(pressures):
                self.ambient = [median(c) for c in zip(*before)]
            if self.ambient and len(self.ambient) == len(pressures):
                self.key, self.start, self.rows = key, t, []
        if self.key is not None:
            if len(pressures) != len(self.ambient) or t - self.start > MAX_HOLD_S:
                done += self.flush()
            elif self._released(t, pressures, vac):
                over = self.flush()
                self.released = over[0][0] if over else None
                done += over
            else:
                self.rows.append((t, pressures))
        self.recent.append((t, pressures))
        while self.recent[0][0] < t - AMBIENT_S:
            self.recent.popleft()
        return done

    def _released(self, t, pressures, vac):
        if vac is not None:
            return vac != 1
        if t - self.start <= AMBIENT_S:
            return False
        back = sum(p > a - RELEASED_KPA for p, a in zip(pressures, self.ambient))
        return back * 2 > len(pressures)

    def flush(self):
        """End the pick under way, if there is one."""
        key, rows, self.key, self.rows = self.key, self.rows, None, []
        if key is None or not rows or rows[-1][0] - self.start < MIN_HOLD_S:
            return []
        end = rows[-1][0]
        held = [p for t, p in rows if end - HELD_FROM_S <= t <= end - HELD_TO_S] or [p for _, p in rows[-3:]]
        held = [median(c) for c in zip(*held)]
        return [(key, ([round(a - h, 2) for a, h in zip(self.ambient, held)], [round(h, 2) for h in held]))]


def classify(n, drops, held, rule, kinds):
    """Label the picks of one run. drops and held are flat: n channels per pick, NaN if not measured.
    rule: see labelling.py. kinds: "critical", "noncritical" or "ignore" for each channel.

    Returns best (the best drop, kPa), best_kpa and limit_kpa (as pressures), and for each
    pick: weak, very (weak) and plugged (bit masks of channels), pct (flat; -1 if not measured),
    and colour: g(reen), a(mber), r(ed), p (nothing but plugged channels) or n(ot measured)."""
    picks = len(drops) // n if n else 0
    good = sorted((d for d in drops if not math.isnan(d)), reverse=True)
    out = {"best": None, "best_kpa": None, "limit_kpa": None, "weak": [0] * picks, "very": [0] * picks,
           "plugged": [0] * picks, "pct": [-1] * (picks * n), "colour": ["n"] * picks}
    if not good:
        return out
    best = max(0.1, good[int(len(good) * 0.05)])   # not the very best, which may be a blip
    ambient = median([d + h for d, h in zip(drops, held) if not math.isnan(d)])
    fixed = rule["unit"] == "kpa"
    amber, red = (rule["amber_kpa"], rule["red_kpa"]) if fixed else (rule["amber_pct"], rule["red_pct"])
    out.update(best=round(best, 1), best_kpa=round(ambient - best, 1),
               limit_kpa=round(ambient - (amber if fixed else best * amber / 100), 1))
    pct = out["pct"]
    for i, d in enumerate(drops):
        if not math.isnan(d):
            pct[i] = max(0, round(100 * d / best))
    for c in range(n):
        at = [k for k in range(picks) if pct[k * n + c] >= 0]
        values = [held[k * n + c] for k in at]
        size = PLUG_PICKS if len(at) >= PLUG_PICKS else len(at)
        if size < PLUG_MIN_PICKS:
            continue
        spread = PLUG_KPA if size == PLUG_PICKS else PLUG_SHORT_KPA
        marked = 0   # at[:marked] has been dealt with
        for j in range(len(at) - size + 1):
            window = values[j:j + size]
            if max(window) - min(window) <= spread and pct[at[j] * n + c] >= PLUG_MIN_PCT:
                for k in at[max(j, marked):j + size]:
                    out["plugged"][k] |= 1 << c
                marked = j + size
    for k in range(picks):
        if pct[k * n] < 0:
            continue
        weak = very = against = counted = 0
        for c in range(n):
            if out["plugged"][k] >> c & 1 or kinds[c] == "ignore":
                continue
            counted += 1
            value = drops[k * n + c] if fixed else pct[k * n + c]
            spare = kinds[c] == "noncritical"
            if value < amber:
                weak |= 1 << c
                against += not spare
            if pct[k * n + c] < rule["stop_pct"] if spare else value < red:
                very |= 1 << c
        out["weak"][k], out["very"][k] = weak, very
        out["colour"][k] = ("p" if not counted else "r" if very or against >= rule["red_count"]
                            else "a" if against else "g")
    return out


def result(n, weak, plugged, measured):
    """The label in words."""
    if not measured:
        return "not measured"
    if plugged == (1 << n) - 1:
        return "all plugged"
    count = bin(weak).count("1")
    return f"{count} weak" if count else "all strong"


def names(channels, mask):
    return [c for i, c in enumerate(channels) if mask >> i & 1]


def nans(n):
    return array("f", [NAN] * n)
