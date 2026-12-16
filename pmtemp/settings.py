"""Settings stored as JSON in the data folder, edited from the web page."""
import copy
import json
import os
import re
import socket
import threading
from urllib.parse import unquote

from . import labelling
from .adc import RATE_CODES

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULT_SLOPE = 0.002421
DEFAULT_INTERCEPT = -0.00842
NUM_CHANNELS = 10  # ADS1263 AIN0-AIN9
ADC_MODES = ("auto", "hardware", "simulate", "replay")
FILE_RE = re.compile(r"^[\w .()\-]+\.csv$")
SOLENOID_SOURCES = ("auto", "ros1", "none")
SCHEMA = 4  # bump when saved settings need migrating
NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,32}$")


DEFAULT_NAME = "PikPak"    # means nobody has named this robot yet
ROBOT_RE = re.compile(r"(?:^|[^a-z])(?:pikpak|pp)[ _\-]*0*(\d+)(?!\d)", re.I)


def robot_code(text):
    """"pp018-pmt", "PikPak 18" or "PP18" -> "PP18". None if there's no robot number."""
    m = ROBOT_RE.search(text or "")
    return f"PP{m.group(1)}" if m else None


def data_dir():
    path = os.environ.get("PMTEMP_DATA") or os.path.join(ROOT, "data")
    os.makedirs(path, exist_ok=True)
    return path


def recordings_dir():
    path = os.path.join(data_dir(), "recordings")
    os.makedirs(path, exist_ok=True)
    return path


def picks_dir():
    """Kept picks: one CSV each, never cleaned up."""
    path = os.path.join(data_dir(), "picks")
    os.makedirs(path, exist_ok=True)
    return path


def photos_dir():
    path = os.path.join(data_dir(), "photos")
    os.makedirs(path, exist_ok=True)
    return path


def temp_dir():
    path = os.path.join(data_dir(), "temp")
    os.makedirs(path, exist_ok=True)
    return path


def replay_dir():
    path = os.path.join(data_dir(), "replay")
    os.makedirs(path, exist_ok=True)
    return path


def _default_channels():
    return [
        {"ain": i, "enabled": i < 4, "name": f"pressure_{i + 1}",
         "slope": DEFAULT_SLOPE, "intercept": DEFAULT_INTERCEPT, "offset_kpa": 0.0}
        for i in range(NUM_CHANNELS)
    ]


DEFAULTS = {
    "pikpak_name": DEFAULT_NAME,
    "http_port": 80,
    "sample_rate_hz": 100,
    "adc_mode": "auto",        # auto = real HAT if /dev/spidev0.0 exists, else simulator
    "replay_file": "",         # CSV in <data>/replay used when adc_mode == "replay"
    "adc_rate_sps": 1200,
    "vref": 5.15,              # ADC reference (AVDD) in volts
    "vs": 5.0,                 # sensor supply in volts
    "channels": _default_channels(),
    "solenoid_source": "auto",   # auto = use ROS1 if it's there, else pressure only
    "ros1_master": "http://2.2.2.2:11311",
    "sku_url": "http://2.2.2.2:8765/api/selectors",  # asked for the SKU if there's no ROS1. "" = don't
    "schema": SCHEMA,
    "trigger_kpa": 10.0,       # pick detected when any channel drops this far below ambient
    "sweep_s": 2.5,            # heart-monitor sweep length
    "history_pct": 15,         # % of the heart-monitor width used for live history
    "echoes": 10,              # faded previous sweeps kept on screen
    "continuous": True,        # record while the robot is picking
    "continuous_idle_min": 10,  # stop after N minutes without a pick
    "labelling": labelling.clean({}),   # how picks and the Emperor tile are coloured: see labelling.py
    "advanced": False,         # features still being tried out: for now, photos of placements
    "photos": False,           # take a small photo after each placement
    "photo_source": "camera",  # or "feed"
    "feed_url": "http://2.2.2.105:5000/display_crop_feed",  # QC Camera Feed: JPEGs, cropped already
    "camera_url": "",          # a Reolink camera: rtsp://2.2.2.6:554/Preview_01_sub or http://2.2.2.6
    "camera_user": "",
    "camera_password": "",     # never sent to the page: see public()
    "photo_delays": [0.5],     # seconds after the release
    "photo_region": None,      # corners as fractions: top left, top right, bottom right, bottom left
    "retention_days": 30,
    "min_free_mb": 500,
}


def _num(value, name, lo, hi, integer=False):
    try:
        number = int(value) if integer else float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number")
    if not lo <= number <= hi:
        raise ValueError(f"{name} must be between {lo} and {hi}")
    return number


def _delays(value):
    parts = re.split(r"[,;\s]+", value.strip()) if isinstance(value, str) else value
    if not isinstance(parts, list) or not 1 <= len(parts) <= 4:
        raise ValueError("Give 1 to 4 photo times, such as 0.5 or 0.3, 0.6, 1")
    return sorted({round(_num(p, "Photo time", 0, 5), 2) for p in parts})


def _region(value):
    if value is None:
        return None
    try:
        pts = [[round(float(v), 4) for v in (x, y)] for x, y in value]
    except (TypeError, ValueError):
        raise ValueError("The photo region needs four corners")
    if len(pts) != 4 or not all(0 <= v <= 1 for p in pts for v in p):
        raise ValueError("The photo region needs four corners inside the picture")
    for i in range(4):  # going round clockwise, every corner must turn the same way
        (ax, ay), (bx, by), (cx, cy) = pts[i], pts[(i + 1) % 4], pts[(i + 2) % 4]
        if (bx - ax) * (cy - by) - (by - ay) * (cx - bx) < 1e-4:
            raise ValueError("The corners are crossed over or too close: 1 top left, 2 top right, "
                             "3 bottom right, 4 bottom left")
    return pts


VPN_NAME_RE = re.compile(r"(?<=://)(\d+)-(\d+)-(\d+)-(\d+)\.pikpak(\d+)\.leapautomation\.com", re.I)


def _local(url, robot):
    """The VPN's names work from a laptop but not from the Pi, which is
    on the robot's own network, so they're turned into the address there."""
    if url and "://" not in url:
        url = "http://" + url
    m = VPN_NAME_RE.search(url)
    if m:
        here = re.search(r"\d+", robot_code(robot) or "")
        if here and int(here[0]) != int(m[5]):
            raise ValueError(f"That camera is on PikPak {int(m[5])}, but this is {robot}")
        url = VPN_NAME_RE.sub(".".join(m.group(1, 2, 3, 4)), url)
    return url


def _feed(url, robot):
    url = _local(url, robot)
    if url and not re.match(r"^https?://[\w.\-]+(:\d+)?(/[\w./\-?=&%]*)?$", url):
        raise ValueError("QC Camera Feed address must look like http://2.2.2.105:5000/display_crop_feed")
    return url


def _camera(url, robot):
    url = _local(url, robot)
    if not url:
        return ""
    if url.lower().startswith("http"):
        url = url.rstrip("/")
    if not re.match(r"^(https?://[\w.\-]+(:\d+)?|rtsps?://[\w.\-]+(:\d+)?/[\w./\-?=&%]+)$", url):
        raise ValueError("Camera address must look like rtsp://2.2.2.6:554/Preview_01_sub or http://2.2.2.6")
    return url


def _split_login(patch):
    """A pasted address may hold the user and password: rtsp://user:password@..."""
    m = re.match(r"^\s*(\w+://)([^/@:]*)(?::(.*))?@([^@]*)$", str(patch.get("camera_url") or ""))
    if not m:
        return patch
    password = unquote(m[3] or "")
    if re.match(r"^\{.*\}$", password):
        raise ValueError(f"Put the real password in place of {password}")
    patch = dict(patch, camera_url=m[1] + m[4], camera_user=unquote(m[2]))
    if password:
        patch["camera_password"] = password
    return patch


def public(s):
    """Settings as the page may see them."""
    return dict(s, camera_password="", camera_password_set=bool(s["camera_password"]))


def validate(s):
    out = {}
    name = str(s.get("pikpak_name", "")).strip()
    if not 1 <= len(name) <= 40:
        raise ValueError("PikPak name must be 1-40 characters")
    out["pikpak_name"] = name
    out["http_port"] = _num(s["http_port"], "HTTP port", 1, 65535, integer=True)
    out["sample_rate_hz"] = _num(s["sample_rate_hz"], "Sample rate", 1, 1000)
    if s["adc_mode"] not in ADC_MODES:
        raise ValueError(f"ADC mode must be one of {ADC_MODES}")
    out["adc_mode"] = s["adc_mode"]
    replay = str(s.get("replay_file") or "").strip()
    if replay and not FILE_RE.match(replay):
        raise ValueError("Bad replay file name")
    if out["adc_mode"] == "replay" and not replay:
        raise ValueError("Pick a CSV file to replay")
    out["replay_file"] = replay
    rate = _num(s["adc_rate_sps"], "ADC data rate", 2.5, 38400)
    match = [r for r in RATE_CODES if abs(r - rate) < 1e-6]
    if not match:
        raise ValueError(f"ADC data rate must be one of {sorted(RATE_CODES)}")
    out["adc_rate_sps"] = match[0]
    out["vref"] = _num(s["vref"], "Vref", 0.1, 10)
    out["vs"] = _num(s["vs"], "Sensor supply", 0.1, 10)

    channels = s.get("channels")
    if not isinstance(channels, list) or len(channels) != NUM_CHANNELS:
        raise ValueError(f"Expected {NUM_CHANNELS} channels")
    clean, seen = [], set()
    for i, ch in enumerate(channels):
        cname = str(ch.get("name", "")).strip()
        if not NAME_RE.match(cname):
            raise ValueError(f"AIN{i} name must be 1-32 letters, digits, _ or -")
        if cname in seen:
            raise ValueError(f"Channel name '{cname}' is used twice")
        seen.add(cname)
        slope = _num(ch.get("slope"), f"AIN{i} slope", -1e6, 1e6)
        if slope == 0:
            raise ValueError(f"AIN{i} slope can't be zero")
        clean.append({
            "ain": i,
            "enabled": bool(ch.get("enabled")),
            "name": cname,
            "slope": slope,
            "intercept": _num(ch.get("intercept"), f"AIN{i} intercept", -1e6, 1e6),
            "offset_kpa": _num(ch.get("offset_kpa", 0), f"AIN{i} offset", -1000, 1000),
        })
    out["channels"] = clean

    if s["solenoid_source"] not in SOLENOID_SOURCES:
        raise ValueError(f"Solenoid source must be one of {SOLENOID_SOURCES}")
    out["solenoid_source"] = s["solenoid_source"]
    uri = str(s.get("ros1_master", "")).strip()
    if not re.match(r"^http://[\w.\-]+:\d+/?$", uri):
        raise ValueError("ROS1 master must look like http://2.2.2.2:11311")
    out["ros1_master"] = uri
    url = str(s.get("sku_url") or "").strip()
    if url and not re.match(r"^https?://[\w.\-]+(:\d+)?(/\S*)?$", url):
        raise ValueError("SKU address must look like http://2.2.2.2:8765/api/selectors")
    out["sku_url"] = url
    out["schema"] = SCHEMA
    out["trigger_kpa"] = _num(s["trigger_kpa"], "Trigger drop", 1, 100)
    out["sweep_s"] = _num(s["sweep_s"], "Sweep time", 0.5, 20)
    out["history_pct"] = _num(s["history_pct"], "History width", 5, 50)
    out["echoes"] = _num(s["echoes"], "Echoes", 0, 30, integer=True)
    out["continuous"] = bool(s.get("continuous"))
    out["labelling"] = labelling.clean(s["labelling"])
    out["continuous_idle_min"] = _num(s["continuous_idle_min"], "Idle time before stopping", 1, 240, integer=True)
    out["advanced"] = bool(s.get("advanced"))
    out["photos"] = bool(s.get("photos"))
    if s["photo_source"] not in ("camera", "feed"):
        raise ValueError("Photos come from the QC Camera Feed or the Reolink Camera Feed")
    out["photo_source"] = s["photo_source"]
    out["feed_url"] = _feed(str(s.get("feed_url") or "").strip(), name)
    out["camera_url"] = _camera(str(s.get("camera_url") or "").strip(), name)
    out["camera_user"] = str(s.get("camera_user") or "").strip()[:64]
    out["camera_password"] = str(s.get("camera_password") or "")[:128]
    out["photo_delays"] = _delays(s["photo_delays"])
    out["photo_region"] = _region(s.get("photo_region"))
    out["retention_days"] = _num(s["retention_days"], "Keep recordings for", 1, 3650, integer=True)
    out["min_free_mb"] = _num(s["min_free_mb"], "Minimum free space", 0, 100000, integer=True)
    return out


class Settings:
    def __init__(self):
        self.path = os.path.join(data_dir(), "settings.json")
        self.lock = threading.Lock()
        self.values = copy.deepcopy(DEFAULTS)
        if os.path.exists(self.path):
            try:
                with open(self.path) as f:
                    saved = json.load(f)
                merged = copy.deepcopy(DEFAULTS)
                merged.update({k: v for k, v in saved.items() if k in DEFAULTS})
                if saved.get("schema", 1) < 2:
                    # Before schema 2, "none"/"ros2" were the only choices, never deliberate.
                    merged["solenoid_source"] = "auto"
                if saved.get("schema", 1) < 3:
                    # Before schema 3 this was off unless asked for, and recordings could be started
                    # by hand or by a timetable. Now it's the only way anything is recorded.
                    merged["continuous"] = True
                if saved.get("schema", 1) < 4 and "weak_pct" in saved:
                    # Before schema 4 this was the only rule there was
                    amber = saved["weak_pct"]
                    merged["labelling"] = labelling.clean(
                        {"default": {"amber_pct": amber, "red_pct": min(amber, labelling.DEFAULT["red_pct"])}})
                self.values = validate(merged)
            except (OSError, ValueError, KeyError) as e:
                print(f"[settings] ignoring bad {self.path}: {e}")
        if self.values["pikpak_name"] == DEFAULT_NAME:
            self.values["pikpak_name"] = robot_code(socket.gethostname()) or DEFAULT_NAME
        self._save()

    def get(self):
        with self.lock:
            return copy.deepcopy(self.values)

    def update(self, patch):
        """Apply a (partial) settings dict. Returns (old, new). Raises ValueError."""
        patch = _split_login(patch)
        with self.lock:
            old = copy.deepcopy(self.values)
            merged = copy.deepcopy(self.values)
            merged.update({k: v for k, v in patch.items() if k in DEFAULTS})
            if not patch.get("camera_password"):
                merged["camera_password"] = old["camera_password"]   # blank means: keep it
            new = validate(merged)
            if (new["camera_url"], new["camera_user"]) != (old["camera_url"], old["camera_user"]):
                # Never send a saved password to a different address than it was entered for
                new["camera_password"] = str(patch.get("camera_password") or "")[:128]
            self.values = new
            self._save()
            return old, copy.deepcopy(self.values)

    def _save(self):
        tmp = self.path + ".tmp"
        # It may hold the camera's password, so only the user PMTemp runs as can read it
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(self.values, f, indent=2)
        os.replace(tmp, self.path)
