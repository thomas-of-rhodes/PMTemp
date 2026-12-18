"""Suspected secondary channel: which channel feeds the middle cups of a triple pick, found from the data alone.

On a triple pick three channels have a punnet each and the fourth has the cups in between. Those often sit on a
perforation, so they can leak without it mattering. Hoses get swapped at product changes, so a channel's number says
nothing. But that channel touches the product some 5 to 20 ms after the others, on good days and bad, and that moves
along with the hose. This is EmperorLabs' Middle cups finder (labs/cups.py), which on PP3 and PP6 followed the hoses
through real swaps in December 2026.

It goes by when each channel touches, never by how weak it is: otherwise it would excuse the very thing to look out
for, holes reaching a punnet's cups (stray perforations). It's a suspicion, not proven until somebody follows the hose.

- Only on a triple pick, by the SKU's name: a penta pick can have a late channel too, and that's a punnet's. When the
  name doesn't say, it's only mentioned, and changes nothing.
- Only when it's clear: at least CLEAR_MS behind the next channel, last in at least half of the picks, and both halves
  of the run agree. Not when it's more than FAR_MS behind, which is something else, such as a gripper being set up.
- A channel a person has set on the Labelling page is never overridden.
"""
import math
import re
from statistics import median

ENOUGH = 5                  # picks in which every channel in use touched
CHANNELS = 3                # with fewer in use, there's no telling which one is the odd one out
IN_USE = 4                  # a triple pick with middle cups has this many in use
CLEAR_MS, LIKELY_MS = 6, 3  # the last one is this much behind the one before it
FAR_MS = 30
SHARE = 0.5                 # of the picks in which it has to be the last one
LOOK = 200                  # the newest picks of the run that are looked at, so that a hose swapped mid-run is followed


def kind_of_pick(sku):
    """"triple", "penta" and so on, or None if the name doesn't say."""
    found = re.search(r"(single|dual|double|triple|quad|penta|hexa)[ _-]?pick", (sku or "").lower())
    return found[1] if found else None


def judge(n, touch, out_of_use):
    """touch: flat, n channels per pick, NaN where it didn't touch. out_of_use: channels (by number) that are capped or open.
    Returns {"late": channel number or None, "lead": ms, "share", "sure": clear, likely, far, none, few or channels}."""
    used = [c for c in range(n) if c not in out_of_use]
    out = {"late": None, "lead": None, "share": None, "sure": "few", "n": 0}
    if len(used) < CHANNELS:
        return dict(out, sure="channels")
    picks = len(touch) // n if n else 0
    rows = []
    for k in range(max(0, picks - LOOK), picks):
        r = [touch[k * n + c] for c in used]
        if not any(math.isnan(v) for v in r):
            mean = sum(r) / len(r)
            rows.append([v - mean for v in r])
    out["n"] = len(rows)
    if len(rows) < ENOUGH:
        return out
    place = lambda some: [median(r[j] for r in some) for j in range(len(used))]        # noqa: E731
    all_of = place(rows)
    order = sorted(range(len(used)), key=lambda j: all_of[j])
    late, lead = order[-1], all_of[order[-1]] - all_of[order[-2]]
    halves = {max(range(len(used)), key=place(h).__getitem__) for h in (rows[::2], rows[1::2])}
    share = sum(max(range(len(used)), key=r.__getitem__) == late for r in rows) / len(rows)
    sure = ("none" if halves != {late} or lead < LIKELY_MS or share < SHARE else "far" if lead > FAR_MS
            else "clear" if lead >= CLEAR_MS else "likely")
    return dict(out, late=used[late], lead=round(lead, 1), share=round(share, 2), sure=sure)


def suspect(sku, n, touch, out_of_use):
    """What to make of a run: {"channel": number or None, "applied": whether it's treated as secondary, "why", ...judge()}."""
    j = judge(n, touch, out_of_use)
    kind = kind_of_pick(sku)
    in_use = n - len(out_of_use)
    channel = j["late"] if j["sure"] == "clear" and in_use == IN_USE and kind in ("triple", None) else None
    applied = channel is not None and kind == "triple"
    why = (None if channel is None else f"touches {j['lead']:g} ms after the others" +
           ("" if applied else ", but the SKU's name doesn't say it's a triple pick, so it still counts"))
    return dict(j, channel=channel, applied=applied, why=why)
