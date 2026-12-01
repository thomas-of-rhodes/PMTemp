"""Tiny, very wide SVG thumbnails of a recording CSV.

Each channel is drawn as a min/max envelope over ~300 time buckets, so pick dips
and blow-off spikes stay visible even in a 10-minute file. A thin green strip
along the bottom shows when the vacuum solenoid was on (if the file has it).
"""
import csv
import os

W, H = 600, 36
BUCKETS = 300
Y_MIN, Y_MAX = 0.0, 160.0
SOL_H = 3
COLORS = ["#4fc3f7", "#ff8a65", "#81c784", "#ba68c8", "#ffd54f",
          "#4db6ac", "#f06292", "#a1887f", "#90a4ae", "#dce775"]


def thumb_path(csv_path):
    return csv_path[:-4] + ".svg"


def _y(p):
    p = min(Y_MAX, max(Y_MIN, p))
    return (H - SOL_H - 1) * (1 - (p - Y_MIN) / (Y_MAX - Y_MIN)) + 0.5


def make_thumb(csv_path):
    """Write <name>.svg next to the CSV. Returns the SVG path, or None if empty."""
    with open(csv_path, newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        rows = [r for r in reader if header and len(r) == len(header)]
    if not header or len(rows) < 2:
        return None
    skip = [i for i, h in enumerate(header) if h.startswith("solenoid") or h == "sku"]
    pcols = [i for i in range(3, len(header)) if i not in skip]
    vac = header.index("solenoid_vacuum") if "solenoid_vacuum" in header else None
    try:
        t = [float(r[0]) for r in rows]
    except ValueError:
        return None
    t0, span = t[0], (t[-1] - t[0]) or 1.0

    nb = min(BUCKETS, len(rows))
    lo = [[None] * nb for _ in pcols]
    hi = [[None] * nb for _ in pcols]
    von = [False] * nb
    for k, r in enumerate(rows):
        b = min(nb - 1, int((t[k] - t0) / span * nb))
        for c, col in enumerate(pcols):
            try:
                v = float(r[col])
            except ValueError:
                continue
            if lo[c][b] is None or v < lo[c][b]:
                lo[c][b] = v
            if hi[c][b] is None or v > hi[c][b]:
                hi[c][b] = v
        if vac is not None and r[vac].strip().lower() in ("1", "true"):
            von[b] = True

    bw = W / nb
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
             f'width="{W}" height="{H}" preserveAspectRatio="none">',
             f'<rect width="{W}" height="{H}" fill="#0b0f14"/>',
             f'<line x1="0" x2="{W}" y1="{_y(100):.1f}" y2="{_y(100):.1f}" stroke="#1c2733" stroke-width="1"/>']
    for c in range(len(pcols)):
        top, bot = [], []
        for b in range(nb):
            if lo[c][b] is None:
                continue
            x = (b + 0.5) * bw
            top.append(f"{x:.1f},{_y(hi[c][b]):.1f}")
            bot.append(f"{x:.1f},{_y(lo[c][b]):.1f}")
        if not top:
            continue
        color = COLORS[c % len(COLORS)]
        poly = " ".join(top + bot[::-1])
        parts.append(f'<polygon points="{poly}" fill="{color}" fill-opacity="0.35" '
                     f'stroke="{color}" stroke-width="0.8" stroke-linejoin="round"/>')
    run = None
    for b in range(nb + 1):
        on = b < nb and von[b]
        if on and run is None:
            run = b
        elif not on and run is not None:
            parts.append(f'<rect x="{run * bw:.1f}" y="{H - SOL_H}" width="{(b - run) * bw:.1f}" '
                         f'height="{SOL_H}" fill="#3ddc97"/>')
            run = None
    parts.append("</svg>")

    out = thumb_path(csv_path)
    tmp = out + ".tmp"
    with open(tmp, "w") as f:
        f.write("".join(parts))
    os.replace(tmp, out)
    return out
