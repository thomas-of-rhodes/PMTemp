"""The layout of a recording CSV, shared by everything that writes or reads one.

timestamp, human_time, reading_number, <one column per channel>, solenoid_vacuum,
solenoid_eject, then META columns. Older files have fewer META columns, or none. A pick
saved as a file of its own has a few more (see PICK_META in history.py).
"""
META = ["sku", "pikpak", "pick", "pick_id"]
FIRST_CHANNEL = 3


def channel_columns(header):
    """Indexes of the pressure columns."""
    header = [h.strip() for h in header]
    if "solenoid_vacuum" in header[FIRST_CHANNEL:]:
        # Channel names are free text, so go by position rather than by name.
        return list(range(FIRST_CHANNEL, header.index("solenoid_vacuum", FIRST_CHANNEL)))
    named = [i for i, h in enumerate(header) if h.lower().startswith("pressure")]
    return named or [i for i, h in enumerate(header)
                     if i >= FIRST_CHANNEL and not h.startswith("solenoid") and h not in META + ["pick_label"]]


def column(header, name):
    """Index of a column that isn't a channel, or None. (A channel may have the same name.)"""
    channels = channel_columns(header)
    return next((i for i, h in enumerate(header) if h.strip() == name and i not in channels), None)
