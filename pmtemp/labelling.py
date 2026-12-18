"""The rules that turn measurements into colours, set on the Labelling page.

Two sets of rules: how one pick is coloured (see picks.classify), and how this robot's tile
on PMT-Emperor, the fleet TV, is coloured (see tile.py). There is a default for both, and a
SKU can differ from it in any of them. Only the differences are stored:

    {"default": {...}, "skus": {"primafruit_kiwi_triplepick": {"amber_pct": 70, "tile": {...}}}}

Every channel is *automatic* unless told otherwise: critical, unless it's the suspected secondary channel, the middle
cups of a triple pick, found by middle.py. Otherwise it's set as a *critical channel*. A *secondary channel* is one
that's known to read badly without causing trouble, such as the line to the middle cups on a
triple pick of tomatoes, which often sit on a perforation. Being weak doesn't count against a
pick there, unless it nearly stops pulling. An *ignored* channel never counts.
In the rules a secondary channel is called "noncritical", the word for it until December 2026.
"""
import copy
import json

CAPPED_RULE = 4               # goes up when picks.capped() or picks.opened() changes, so that what was labelled by the old one is done again
KINDS = ("auto", "critical", "noncritical", "ignore")
LEVELS = ("off", "amber", "red")

DEFAULT = {
    "unit": "pct",            # limits are a % of the run's best vacuum, or "vac": a fixed % vacuum
    "amber_pct": 80,          # a channel under this is weak
    "red_pct": 40,            # a channel under this is very weak, which makes the pick red
    "amber_vac": 50,          # % vacuum: how far from ambient (0%) to a perfect vacuum (100%)
    "red_vac": 25,
    "red_count": 3,           # this many weak channels also make the pick red
    "stop_pct": 20,           # a secondary channel only counts under this (always a %)
    "channels": {},           # name -> "noncritical" or "ignore"
    "tile": {
        "window": 50,         # the newest picks of the run that are looked at
        "min_picks": 20,      # no verdict before this many
        "good_amber": 90,     # % of those picks that are green
        "good_red": 80,
        "best_amber": None,   # the run's best vacuum, % vacuum. None = not checked
        "best_red": None,
        "plugged": "amber",   # a channel is capped that wasn't in this SKU's run before
        "open": "red",        # a channel is open: running with nothing on it (see picks.py)
        "latch": "red",       # consistent latch failure: a channel failed to latch on nearly every pick (see picks.py)
        "sensor": "amber",    # unreliable sensor: a channel reads far from the others at rest (see picks.py)
        "fault": "red",       # the sensors can't be read
        "idle_min": 2,        # no picks for this long is idle, which has no colour
    },
}
# name: (lowest, highest, whole number, may be blank)
NUMBERS = {
    "amber_pct": (1, 100, False, False), "red_pct": (0, 100, False, False),
    "amber_vac": (1, 100, False, False), "red_vac": (0, 100, False, False),
    "red_count": (1, 10, True, False), "stop_pct": (0, 100, False, False),
}
TILE_NUMBERS = {
    "window": (5, 500, True, False), "min_picks": (1, 500, True, False),
    "good_amber": (0, 100, False, False), "good_red": (0, 100, False, False),
    "best_amber": (1, 100, False, True), "best_red": (1, 100, False, True),
    "idle_min": (0.5, 120, False, False),
}
WORDS = {
    "amber_pct": "Amber limit (%)", "red_pct": "Red limit (%)", "amber_vac": "Amber limit (% vacuum)",
    "red_vac": "Red limit (% vacuum)", "red_count": "Weak channels that make a pick red",
    "stop_pct": "Nearly stopped pulling (%)", "window": "Picks looked at", "min_picks": "Picks before a verdict",
    "good_amber": "Good picks, amber (%)", "good_red": "Good picks, red (%)",
    "best_amber": "Best vacuum, amber (% vacuum)", "best_red": "Best vacuum, red (% vacuum)", "idle_min": "Idle after (min)",
}
MAX_SKUS = 500


def _numbers(given, spec, out):
    for key, (lo, hi, whole, blank) in spec.items():
        if key not in given:
            continue
        value = given[key]
        if blank and value in (None, ""):
            out[key] = None
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{WORDS[key]} must be a number")
        if not lo <= number <= hi:
            raise ValueError(f"{WORDS[key]} must be between {lo} and {hi}")
        out[key] = int(number) if whole or number == int(number) else number


def _clean_one(given):
    """A checked copy of one set of rules, holding only what was given."""
    if not isinstance(given, dict):
        raise ValueError("Bad labelling rules")
    out = {}
    if "unit" in given:
        unit = "vac" if given["unit"] == "kpa" else given["unit"]   # kPa below ambient until December 2026: unused
        if unit not in ("pct", "vac"):
            raise ValueError("Limits are either % of the best or % vacuum")
        out["unit"] = unit
    _numbers(given, NUMBERS, out)
    channels = given.get("channels")
    if channels is not None:
        if not isinstance(channels, dict) or len(channels) > 50 or any(k not in KINDS for k in channels.values()):
            raise ValueError(f"A channel must be one of {', '.join(KINDS)}")
        out["channels"] = {str(name)[:32]: kind for name, kind in channels.items()}
    tile = given.get("tile")
    if tile is not None:
        if not isinstance(tile, dict):
            raise ValueError("Bad tile rules")
        out["tile"] = {}
        _numbers(tile, TILE_NUMBERS, out["tile"])
        for key in ("plugged", "open", "latch", "sensor", "fault"):
            if key in tile:
                if tile[key] not in LEVELS:
                    raise ValueError(f"Choose one of {', '.join(LEVELS)}")
                out["tile"][key] = tile[key]
    return out


def _check(rule, where):
    """The limits have to make sense together."""
    tile = rule["tile"]
    for low, high, what in ((rule["red_pct"], rule["amber_pct"], "the red limit (%)"),
                            (rule["red_vac"], rule["amber_vac"], "the red limit (% vacuum)"),
                            (tile["good_red"], tile["good_amber"], "red for good picks"),
                            (tile["min_picks"], tile["window"], "the picks before a verdict")):
        if low > high:
            raise ValueError(f"{where}: {what} can't be above {high:g}")
    if tile["best_red"] and tile["best_amber"] and tile["best_red"] > tile["best_amber"]:
        raise ValueError(f"{where}: red for best vacuum can't be above {tile['best_amber']:g}")


def _merge(rule, over):
    out = copy.deepcopy(rule)
    for key, value in over.items():
        if key in ("channels", "tile"):
            out[key].update(value)
        else:
            out[key] = value
    return out


def clean(given):
    """Checked rules, ready to store. Raises ValueError."""
    given = given or {}
    if not isinstance(given, dict) or not isinstance(given.get("skus") or {}, dict):
        raise ValueError("Bad labelling rules")
    default = _merge(DEFAULT, _clean_one(given.get("default") or {}))
    default["channels"] = {c: k for c, k in default["channels"].items() if k != "auto"}
    _check(default, "All SKUs")
    skus = {}
    for sku, rule in (given.get("skus") or {}).items():
        rule = _clean_one(rule)
        rule = {k: v for k, v in rule.items() if v != {}}
        if rule:
            _check(_merge(default, rule), sku)
            skus[str(sku)[:200]] = rule
    if len(skus) > MAX_SKUS:
        raise ValueError(f"At most {MAX_SKUS} SKUs can have rules of their own")
    return {"default": default, "skus": skus}


def resolve(rules, sku):
    """The rules in full for one SKU."""
    return _merge(rules["default"], rules["skus"].get(sku) or {})


def kinds(rule, channels):
    return [rule["channels"].get(c, "auto") for c in channels]


def key(rule):
    """Changes whenever the colour of a pick might."""
    return json.dumps({"capped_rule": CAPPED_RULE, **{k: v for k, v in rule.items() if k != "tile"}}, sort_keys=True)
