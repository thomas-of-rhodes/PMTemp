"""Settings stored as JSON in the data folder, edited from the web page."""
import copy
import json
import os
import re
import socket
import threading

from .adc import RATE_CODES

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

DEFAULT_SLOPE = 0.002421
DEFAULT_INTERCEPT = -0.00842
NUM_CHANNELS = 10  # ADS1263 AIN0-AIN9
ADC_MODES = ("auto", "hardware", "simulate", "replay")
FILE_RE = re.compile(r"^[\w .()\-]+\.csv$")
SOLENOID_SOURCES = ("auto", "ros1", "none")
SCHEMA = 3  # bump when saved settings need migrating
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
    "weak_pct": 80,            # a channel is weak below this % of the run's best vacuum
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
    out["weak_pct"] = _num(s["weak_pct"], "Weak limit", 10, 100)
    out["continuous_idle_min"] = _num(s["continuous_idle_min"], "Idle time before stopping", 1, 240, integer=True)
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
        with self.lock:
            old = copy.deepcopy(self.values)
            merged = copy.deepcopy(self.values)
            merged.update({k: v for k, v in patch.items() if k in DEFAULTS})
            self.values = validate(merged)
            self._save()
            return old, copy.deepcopy(self.values)

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.values, f, indent=2)
        os.replace(tmp, self.path)
