"""The fixed rules behind each state a channel or pick can be in, in words, for the Labelling page.

The numbers come from the constants in picks.py, middle.py and tile.py, so this can't go out of date. They describe what a
capped hose, a bare hose or an unsealed cup does, which is the same on every robot and product, so they can't be changed
on the page (see the user's rule of no setup per SKU). What can be changed is the colours, on the same page.
"""
from . import middle, picks as p


def _g(x):
    return f"{x:g}"


def _ms(s):
    return f"{s * 1000:g} ms"


def fixed():
    """[{"name", "rule"}], in the order they're worked out."""
    return [
        {"name": "Ambient",
         "rule": f"Each channel's pressure over {_ms(p.AMBIENT_S)} before the pick, leaving out the last {_ms(p.AMBIENT_SKIP_S)}, "
                 f"as the pressure may already be falling. It's not taken during a blow-off: when the pressure is more than "
                 f"{_g(p.BLOWN_KPA)} kPa above the last ambient, or above {_g(p.AMBIENT_MAX_KPA)} kPa, the last one is kept. After "
                 f"{p.AMBIENT_RETRY} picks in a row like that, the air pressure really has gone up, and the new level is taken."},
        {"name": "% vacuum",
         "rule": "How far below its own ambient a channel is, as a share of ambient: 0% at ambient, 100% a perfect vacuum. "
                 "Ambient is about 100 kPa, so 1 kPa is about 1% vacuum. Above ambient by more than "
                 f"{_g(p.BLOWN_KPA)} kPa is drawn as blow-off."},
        {"name": "A pick",
         "rule": f"Starts when the vacuum solenoid comes on, or, on a robot without solenoid data, when a channel falls "
                 f"{_g(p.ON_KPA)} kPa below ambient. Held between {_g(p.MIN_HOLD_S)} and {_g(p.MAX_HOLD_S)} s, or it isn't measured."},
        {"name": "Vacuum held",
         "rule": f"The pressure from {_ms(p.HELD_FROM_S)} to {_ms(p.HELD_TO_S)} before release, as % vacuum."},
        {"name": "The run's best",
         "rule": "The vacuum that only 5% of the channels' picks in the run beat, so that one blip doesn't set it. "
                 "Weak and very weak are a % of this, unless the limits are set as fixed % vacuum (above)."},
        {"name": "Primary channel",
         "rule": "The usual kind: a channel that isn't capped, open, secondary or ignored. Each one is judged on its own as "
                 "weak or very weak, by the limits above, and counts towards the pick's colour."},
        {"name": "Not measured",
         "rule": f"A grey pick: held under {_g(p.MIN_HOLD_S)} s or over {_g(p.MAX_HOLD_S)} s, or with no ambient to measure "
                 f"against, as straight after a blow-off with no ambient before it."},
        {"name": "Capped",
         "rule": f"A channel that isn't in use, with its line closed off. It reaches full vacuum ({_g(p.FULL * 100)}% of its "
                 f"deepest) within {p.CAPPED_MS} ms, where cups take 90 to 400 ms, at least {_g(p.CAPPED_MIN_KPA)} kPa below "
                 f"ambient, and the same within {_g(p.CAPPED_KPA)} kPa, on {_g(p.CAPPED_PICKS * (1 - p.CAPPED_ODD))} of "
                 f"{p.CAPPED_PICKS} picks in a row, or a whole run of at least {p.CAPPED_MIN_PICKS}. Not counted."},
        {"name": "Open",
         "rule": f"An ejector running with nothing on its line, neither capped nor with cups. Under {p.OPEN_PCT}% of the run's "
                 f"best, and the same within {_g(p.OPEN_KPA)} kPa, on {_g(p.CAPPED_PICKS * (1 - p.CAPPED_ODD))} of "
                 f"{p.CAPPED_PICKS} picks in a row, or a whole run of at least {p.OPEN_MIN_PICKS}. Not counted, but a fault: "
                 f"cap it, or check its hose."},
        {"name": "Open-air level",
         "rule": f"How deep a channel's cups pull before they touch anything: its pressure {_ms(p.AIR_FROM_S)} to "
                 f"{_ms(p.AIR_TO_S)} after the vacuum solenoid comes on, if it's flat there (within {_g(p.AIR_FLAT_KPA)} kPa). "
                 f"The median over the run, once there are {p.AIR_MIN_PICKS} picks. Not used when it's {p.AIR_MAX_PCT}% of the "
                 f"best or more, as that's cups touching early. Needs solenoid data."},
        {"name": "Failed to latch",
         "rule": f"The cups never sealed on the product: the channel held no deeper than its open-air level and "
                 f"{_g(p.AIR_KPA)} kPa. That's very weak, so the pick is red. Not on secondary channels. On punnets the "
                 f"very weak limit catches it anyway; on salad bags, where cups in open air pull about 60% of the best, only this does."},
        {"name": "Consistent latch failure",
         "rule": f"A channel that failed to latch on {_g(p.UNLATCHED_SHARE * 100)}% of the picks the tile looks at (at least "
                 f"{p.AIR_MIN_PICKS}): a cup off, or a hose. Normal bag picks miss on up to about half."},
        {"name": "Unreliable sensor",
         "rule": f"At rest every sensor feels the same air. A channel whose median at rest, over at least {p.AIR_MIN_PICKS} picks, is "
                 f"more than {_g(p.SENSOR_KPA)} kPa from the median of the others (healthy ones stay within 3). Needs "
                 f"{p.SENSOR_MIN} channels in use, so it can tell which one is off. Still counted, as a pick is judged by how far "
                 f"each channel falls from its own level, but its kPa and % vacuum are said to be unreliable wherever they're shown."},
        {"name": "Suspected secondary channel",
         "rule": f"On a triple pick, the channel feeding the middle cups. Found by when each channel touches, never by how weak "
                 f"it is: at least {middle.CLEAR_MS} ms after the next channel, last in at least "
                 f"{_g(middle.SHARE * 100)}% of the picks, the same in both halves of the run, with {middle.IN_USE} channels in use, "
                 f"over the newest {middle.LOOK} picks. Not when it's more than {middle.FAR_MS} ms behind. Only when the SKU's "
                 f"name says triple pick, and never over a channel set by hand."},
        {"name": "Ignored",
         "rule": "Set by a person on this page, for a channel: never counts at all."},
    ]


def undetected():
    """States that are known about but not looked for yet."""
    return [
        {"name": "No bag",
         "rule": "Every channel failed to latch on the same pick: most likely nothing was there to pick (77 picks in the "
                 "PP10 bag data, 2025). Each such pick is red, as any pick that failed to latch is, but nothing says why."},
        {"name": "Low air supply",
         "rule": "Every channel weaker together, and the blow-off weaker with it (PP10, 14 May 2025). Only seen through the "
                 "run's best vacuum, if a limit for that is set on the tile."},
    ]
