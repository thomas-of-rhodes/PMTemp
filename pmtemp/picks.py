"""Measures each pick, and labels it by what was measured: how many channels were weak.

For each channel of each pick we keep the pressure it held just before release, how far
below ambient that was (the "drop"), and how long it took to get to full vacuum. The label is worked out later, for a whole run
of picks, because what counts as weak depends on the vacuum available at the time: a
channel is weak if its drop is under a set % of the best in the run (or, if so chosen, under
a fixed number of kPa). The colour then follows from the rules in labelling.py.

A capped channel (an ejector that isn't in use, with its line closed off) goes straight to
full vacuum, the same every time: real cups have to touch the product first, which takes
several times as long. Capped channels aren't counted. In the code, the CSVs and the API
they're called "plugged", the word for it until December 2026.

An open channel is the other way round: an ejector running with nothing on its line, neither
capped nor with cups, such as one that should have been capped and wasn't. It barely pulls at
all, and the same every time: under a fifth of the run's best (PP18, December 2026: 7%), where
cups that failed to latch still get about a third. It isn't counted in the pick's colour either, as
every pick would be red, but unlike a capped one it's a fault: it wastes air, may starve the
other channels, and looks just like a hose come off its cups.
"""
import collections
import math

from . import middle
from array import array

AMBIENT_S = 0.3            # ambient is measured over this long before the pick...
AMBIENT_SKIP_S = 0.03      # ...but not right up to it, as the pressure may already be falling
HELD_FROM_S, HELD_TO_S = 0.25, 0.03   # held pressure: this long before release
MIN_HOLD_S = 0.5           # anything shorter isn't a pick that can be measured
MAX_HOLD_S = 20.0
RELEASED_KPA = 5.0         # without solenoid data: "back at ambient" tolerance

ON_KPA = 5.0               # this far below ambient, the vacuum is on
FULL = 0.95                # full vacuum: this share of the deepest within FULL_S of that
FULL_S = 1.0
CAPPED_MS = 75             # a capped channel is there within this (35-65 ms; with cups it's 90-400)...
CAPPED_MIN_KPA = 35        # ...with a real vacuum...
CAPPED_KPA = 1.5           # ...that's as deep every time
CAPPED_PICKS = 20          # judged over this many picks in a row, or a whole run of at least...
CAPPED_MIN_PICKS = 10
CAPPED_ODD = 0.1           # share of them that can be odd
OPEN_PCT = 20              # an open channel is under this % of the run's best...
OPEN_KPA = 2.0             # ...and as shallow every time, over as many picks as for capped...
OPEN_MIN_PICKS = 5         # ...or a whole run of at least this many: it's unlike anything else (cups that failed to latch get a third)

BUILT_KPA = 35             # touch_ms: this far below ambient is a real vacuum, not cups in open air...
OPEN_AIR_KPA = 20          # ...which sit about this far below it

BLOWN_KPA = 5.0            # above ambient by this much is a blow-off, so it's no time to measure ambient...
AMBIENT_MAX_KPA = 125.0    # ...and nor is anything above this (as in trigger.py)
AMBIENT_RETRY = 3          # but after this many picks in a row that couldn't, ambient has really gone up

AIR_FROM_S, AIR_TO_S = 0.03, 0.08   # in air: this long after the vacuum solenoid comes on, the cups haven't touched yet...
AIR_FLAT_KPA = 5.0         # ...if it's as flat as this. Without solenoid data a pick starts already on its way down
AIR_KPA = 4.0              # a cup that holds no deeper than its open-air level and this much has no seal
AIR_MAX_PCT = 85           # an open-air level that's this much of the run's best is the cups touching early, not air
AIR_MIN_PICKS = 10
UNLATCHED_SHARE = 0.8     # a channel that failed to latch on this share of picks has failed: its cup or hose

# At rest every sensor feels the same air, so one that reads far from the others is wrong. Healthy ones stay within 3 kPa of
# the others (every recording to December 2026); the sensors' own error margin is 5.5. PP6's third read 7 to 19 kPa high in
# December 2026, and a PP16 one 7 kPa low in March 2026
SENSOR_KPA = 6.0           # a channel's median at rest this far from the median of the others: unreliable sensor
SENSOR_MIN = 3             # channels needed, to tell which one is off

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
        self.lead = []                      # what came just before it
        self.released = None                # set by feed() when a pick that counts lets go: its key
        self.refused = 0                    # picks in a row whose ambient looked too high
        self.by_solenoid = False            # the pick under way started when the vacuum solenoid came on

    def feed(self, t, pressures, vac, key=None):
        """key: not None when a pick starts at this sample. Returns [(key, (drops, held, full, touch, air))]."""
        done, self.released = [], None
        if key is not None:
            done = self.flush()
            before = [p for s, p in self.recent if t - AMBIENT_S <= s <= t - AMBIENT_SKIP_S]
            if before and len(before[0]) == len(pressures):
                self._ambient([median(c) for c in zip(*before)], [p for _, p in self.recent])
            if self.ambient and len(self.ambient) == len(pressures):
                self.key, self.start, self.rows, self.lead = key, t, [], list(self.recent)
                self.by_solenoid = vac == 1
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

    def _ambient(self, level, recent):
        """Take level as ambient, unless a blow-off was still going: on a machine that blows the product off
        the cups, the next pick can start before the pressure is back down."""
        same = self.ambient is not None and len(self.ambient) == len(level)
        blown = (any(a > AMBIENT_MAX_KPA for a in level)
                 or any(p > a + BLOWN_KPA for row in recent if len(row) == len(level) for p, a in zip(row, level))
                 or same and any(a > b + BLOWN_KPA for a, b in zip(level, self.ambient)))
        if not blown:
            self.ambient, self.refused = level, 0
            return
        self.refused += 1
        if not same:
            self.ambient = None             # nothing to go on: better not measured than measured from a blow-off
        if self.refused > AMBIENT_RETRY and not any(a > AMBIENT_MAX_KPA for a in level):
            self.ambient, self.refused = level, 0   # it's been like this for a while: it's the new ambient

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
        early = [p for t, p in rows if AIR_FROM_S <= t - self.start <= AIR_TO_S] if self.by_solenoid else []
        air = [round(a - median(c), 2) if max(c) - min(c) <= AIR_FLAT_KPA else NAN
               for a, c in zip(self.ambient, zip(*early))] if early else [NAN] * len(held)
        rows = self.lead + rows
        times = [t for t, _ in rows]
        full = [time_to_full(times, [p[c] for _, p in rows], a) for c, a in enumerate(self.ambient)]
        touch = [touch_ms(times, [p[c] for _, p in rows], a) for c, a in enumerate(self.ambient)]
        return [(key, ([round(a - h, 2) for a, h in zip(self.ambient, held)], [round(h, 2) for h in held], full, touch, air))]


def _falls_to(times, values, i, level):
    """(when values first falls to level, from i on, and the index after), or (None, None)."""
    for k in range(max(i, 1), len(values)):
        if values[k] <= level < values[k - 1]:
            part = (values[k - 1] - level) / (values[k - 1] - values[k])
            return times[k - 1] + (times[k] - times[k - 1]) * part, k
    return None, None


def time_to_full(times, values, ambient):
    """ms from the vacuum coming on to full vacuum, for one channel of one pick. NaN if it didn't come on."""
    on, i = _falls_to(times, values, 1, ambient - ON_KPA)
    if on is None:
        return NAN
    deepest = min(v for t, v in zip(times[i:], values[i:]) if t <= max(on + FULL_S, times[i]))
    full, _ = _falls_to(times, values, i, ambient - FULL * (ambient - deepest))
    return NAN if full is None else round((full - on) * 1000)


def _steady(drops, ok, spread, least=CAPPED_MIN_PICKS):
    """The picks (by number) in a stretch where nearly every pick is ok and the drop is nearly the same."""
    at = [k for k, d in enumerate(drops) if not math.isnan(d)]
    size = min(CAPPED_PICKS, len(at))
    if size < least:
        return set()
    odd = int(size * CAPPED_ODD)
    good = [ok(k) for k in at]
    out, count = set(), sum(good[:size])
    for j in range(len(at) - size + 1):
        if j:
            count += good[j + size - 1] - good[j - 1]
        if count < size - odd:
            continue
        depth = sorted(drops[k] for k in at[j:j + size])
        if depth[-1 - odd] - depth[odd] <= spread:
            these = [k for k in range(j, j + size) if good[k]]
            out.update(at[these[0]:these[-1] + 1])      # not the odd ones at the ends: it may have just been opened
    return out


def touch_ms(times, values, ambient):
    """ms from the vacuum coming on to halfway down onto the product, for one channel of one pick: when its cups
    touched, give or take. NaN if it never built a real vacuum. The same as EmperorLabs' contact time (labs/vacuum.py)."""
    on, i = _falls_to(times, values, 1, ambient - ON_KPA)
    if on is None or len(values) - i < 3:
        return NAN
    deepest = min(median(values[k:k + 3]) for k in range(i, len(values) - 2))
    if ambient - deepest < BUILT_KPA:
        return NAN
    mid, _ = _falls_to(times, values, i, (deepest + ambient - OPEN_AIR_KPA) / 2)
    return NAN if mid is None else round((mid - on) * 1000)


def capped(drops, full):
    """The picks (by number) in which one channel was capped. Each has a value per pick, NaN if not measured."""
    return _steady(drops, lambda k: full[k] <= CAPPED_MS and drops[k] >= CAPPED_MIN_KPA, CAPPED_KPA)  # NaN is never quick


def opened(drops, best):
    """The picks (by number) in which one channel was open: hardly any vacuum, the same every time."""
    return _steady(drops, lambda k: drops[k] < best * OPEN_PCT / 100, OPEN_KPA, OPEN_MIN_PICKS)


def vacuum(drop, ambient):
    """% vacuum: how far a pressure drop is from ambient (0) to a perfect vacuum (100)."""
    return round(100 * drop / ambient, 1) if ambient and ambient > 0 else NAN


def air_levels(n, air, best):
    """Each channel's open-air level over a run (kPa below ambient), or None where it couldn't be told: too few
    picks, or so deep that its cups must touch the product almost at once, so it isn't air at all."""
    out = []
    for c in range(n):
        values = [a for a in air[c::n] if not math.isnan(a)]
        level = median(values) if len(values) >= AIR_MIN_PICKS else None
        out.append(round(level, 1) if level is not None and 0 < level < best * AIR_MAX_PCT / 100 else None)
    return out


def classify(n, drops, held, full, rule, kinds, touch=None, sku=None, air=None):
    """Label the picks of one run. drops, held, full, touch and air are flat: n channels per pick, NaN if not measured.

    air is how deep each channel was just after the vacuum came on, before its cups touched. A channel that held
    no deeper than that (give or take AIR_KPA) never latched on: its cups never sealed on the product. That's very weak, however
    it compares with the best. On punnets the cups pull a third of the best in open air, so the red limit
    catches them anyway; on bags they pull 60%, as the film gives so little seal (PP10, 2025).
    rule: see labelling.py. kinds: "auto", "critical", "noncritical" or "ignore" for each channel, as set by a person.
    An "auto" one is critical, unless it's the suspected secondary channel (middle.py), which needs touch and the SKU.

    Also returns kinds as they were applied (critical, noncritical or ignore), and middle: what middle.suspect() made of it.

    Returns best (the best drop, kPa), best_kpa and limit_kpa (as pressures, for drawing), ambient (kPa, and per channel
    as ambients), best_vac and limit_vac (% vacuum: 0 at ambient, 100 a perfect vacuum, which is what people read), and for each
    pick: weak, very (weak), plugged (capped) and open (bit masks of channels), pct (flat; -1 if not measured),
    and colour: g(reen), a(mber), r(ed), p (nothing but capped channels) or n(ot measured).
    A pick with nothing counted but an open channel is red: nothing held it."""
    picks = len(drops) // n if n else 0
    good = sorted((d for d in drops if not math.isnan(d)), reverse=True)
    out = {"best": None, "best_kpa": None, "limit_kpa": None, "ambient": None, "ambients": [None] * n,
           "best_vac": None, "limit_vac": None, "weak": [0] * picks, "very": [0] * picks,
           "plugged": [0] * picks, "open": [0] * picks, "pct": [-1] * (picks * n), "colour": ["n"] * picks,
           "kinds": ["critical" if k == "auto" else k for k in kinds], "middle": None, "air": [None] * n,
           "unlatched": [0] * picks, "offset": [NAN] * (picks * n)}
    if not good:
        return out
    best = max(0.1, good[int(len(good) * 0.05)])   # not the very best, which may be a blip
    if air is not None and len(air) == len(drops):
        out["air"] = air_levels(n, air, best)
    ambient = median([d + h for d, h in zip(drops, held) if not math.isnan(d)])
    fixed = rule["unit"] == "vac"
    amber, red = (rule["amber_vac"], rule["red_vac"]) if fixed else (rule["amber_pct"], rule["red_pct"])
    limit = ambient * amber / 100 if fixed else best * amber / 100     # kPa below ambient
    out.update(best=round(best, 1), best_kpa=round(ambient - best, 1), limit_kpa=round(ambient - limit, 1),
               ambient=round(ambient, 1), best_vac=vacuum(best, ambient), limit_vac=vacuum(limit, ambient))
    for c in range(n):
        levels = [d + h for d, h in zip(drops[c::n], held[c::n]) if not math.isnan(d)]
        out["ambients"][c] = round(median(levels), 1) if levels else None
    pct = out["pct"]
    for i, d in enumerate(drops):
        if not math.isnan(d):
            pct[i] = max(0, round(100 * d / best))
    for c in range(n):
        for k in capped(drops[c::n], full[c::n]):
            out["plugged"][k] |= 1 << c
        for k in opened(drops[c::n], best):
            out["open"][k] |= 1 << c
    if touch is not None and len(touch) == len(drops):
        off = {c for c in range(n) if 2 * sum((p | o) >> c & 1 for p, o in zip(out["plugged"], out["open"])) > picks}
        m = middle.suspect(sku, n, touch, off)
        out["middle"] = m
        if m["applied"] and kinds[m["channel"]] == "auto":
            out["kinds"][m["channel"]] = "noncritical"
    kinds = out["kinds"]
    for k in range(picks):
        use = [c for c in range(n) if not (out["plugged"][k] | out["open"][k]) >> c & 1 and kinds[c] != "ignore"
               and not math.isnan(drops[k * n + c])]
        if len(use) >= SENSOR_MIN:
            rest = {c: drops[k * n + c] + held[k * n + c] for c in use}
            for c in use:
                out["offset"][k * n + c] = round(rest[c] - median([rest[o] for o in use if o != c]), 2)
    for k in range(picks):
        if pct[k * n] < 0:
            continue
        weak = very = against = counted = 0
        for c in range(n):
            if (out["plugged"][k] | out["open"][k]) >> c & 1 or kinds[c] == "ignore":
                continue
            counted += 1
            value = vacuum(drops[k * n + c], drops[k * n + c] + held[k * n + c]) if fixed else pct[k * n + c]
            spare = kinds[c] == "noncritical"
            if value < amber:
                weak |= 1 << c
                against += not spare
            if pct[k * n + c] < rule["stop_pct"] if spare else value < red:
                very |= 1 << c
            level = out["air"][c]
            if not spare and level is not None and drops[k * n + c] <= level + AIR_KPA:
                out["unlatched"][k] |= 1 << c
                if not weak >> c & 1:
                    weak |= 1 << c
                    against += 1
                very |= 1 << c
        out["weak"][k], out["very"][k] = weak, very
        out["colour"][k] = (("r" if out["open"][k] else "p") if not counted else "r" if very or against >= rule["red_count"]
                            else "a" if against else "g")
    return out


def sensors_off(n, offset, picks=None):
    """{channel: how far it reads above (+) or below the others at rest, kPa} for the unreliable sensors, over these
    picks (by number), or all of them. offset: from classify()."""
    out = {}
    for c in range(n):
        values = [offset[k * n + c] for k in (range(len(offset) // n) if picks is None else picks) if not math.isnan(offset[k * n + c])]
        if len(values) >= AIR_MIN_PICKS:
            m = median(values)
            if abs(m) > SENSOR_KPA:
                out[c] = round(m, 1)
    return out


def result(n, weak, plugged, measured, opened=0):
    """The label in words."""
    if not measured:
        return "not measured"
    if plugged == (1 << n) - 1:
        return "all capped"
    count, gaps = bin(weak).count("1"), bin(opened).count("1")
    if (plugged | opened) == (1 << n) - 1:
        return "all open" if gaps == n else "all capped or open"
    words = f"{count} weak" if count else "all strong"
    return f"{words}, {gaps} open" if gaps else words


def names(channels, mask):
    return [c for i, c in enumerate(channels) if mask >> i & 1]


def nans(n):
    return array("f", [NAN] * n)
