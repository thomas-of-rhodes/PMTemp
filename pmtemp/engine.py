"""Ties settings, sampler and recorder together."""
import os
import shutil
import subprocess
import threading
import time

from . import sysinfo
from .history import RUN_GAP_S, History
from .photos import Photos, on_card
from .recorder import Recorder, recordings_dir
from .sampler import Sampler
from .sku import SkuSource
from .solenoids import Solenoids
from .testmode import TestMode
from .tile import Tile
from .updater import Updater
from .settings import DEFAULT_NAME, ROOT, Settings, picks_dir

# Settings that need the ADC re-opened (and any recording stopped) when changed.
RESTART_KEYS = ("channels", "sample_rate_hz", "adc_mode", "adc_rate_sps", "vref", "vs",
                "replay_file")


def _git(*args):
    try:
        out = subprocess.run(["git", "-C", ROOT, *args], capture_output=True, text=True, timeout=5)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def read_version():
    # A VERSION file is written by copy/zip installs and removed by git updates,
    # so when present it is the most accurate label.
    try:
        with open(os.path.join(ROOT, "VERSION")) as f:
            parts = f.read().split(maxsplit=1)
        return {"commit": parts[0], "date": parts[1].strip() if len(parts) > 1 else None}
    except (OSError, IndexError):
        pass
    commit = _git("rev-parse", "--short", "HEAD")
    if not commit:
        return {"commit": "dev", "date": None}
    return {"commit": commit, "date": _git("log", "-1", "--format=%cd", "--date=format:%Y-%m-%d %H:%M")}


class Engine:
    def __init__(self):
        self.settings = Settings()
        self.tests = TestMode(RUN_GAP_S)
        self.recorder = Recorder(self)
        self.history = History(self)
        self.sampler = Sampler(self)
        self.updater = Updater(self)
        self.solenoids = Solenoids(self)
        self.sku = SkuSource(self)
        self.photos = Photos(self)
        self.tile = Tile(self)
        self.started = time.time()
        self._usage = (0, 0, 0, 0)  # when, bytes of recordings and kept picks, recordings, kept picks
        self.version = read_version()

    def start(self):
        self._configure_recorder(self.settings.get())
        self.photos.configure(self.settings.get())
        self.photos.start()
        self.solenoids.start()
        self.sampler.start()
        self.sku.start()
        self.history.start()
        self.tile.start()
        threading.Thread(target=self._housekeeping, name="housekeeping", daemon=True).start()

    def _housekeeping(self):
        while True:
            try:
                cfg = self.settings.get()
                self.recorder.cleanup(cfg["retention_days"], cfg["min_free_mb"])
                self.photos.cleanup()
            except Exception as e:
                print(f"[housekeeping] {e}")
            time.sleep(3600)

    def _configure_recorder(self, cfg):
        self.recorder.configure(cfg["continuous"], cfg["continuous_idle_min"])

    def update_settings(self, patch):
        old, new = self.settings.update(patch)
        self._configure_recorder(new)
        self.photos.configure(new, again=bool(patch.get("camera_password")) or "@" in str(patch.get("camera_url")))
        if any(old[k] != new[k] for k in RESTART_KEYS):
            self.recorder.stop_all("settings changed")
            self.sampler.reconfigure()
        else:
            self.sampler.trigger.threshold = new["trigger_kpa"]
        return new

    def status(self):
        cfg = self.settings.get()
        s = self.sampler
        rec_dir = recordings_dir()
        disk = shutil.disk_usage(rec_dir)
        # Every open page asks for this each 1.5 s, so don't look at every file every time
        if time.time() - self._usage[0] > 15:
            rec_bytes, rec_files = 0, 0
            for entry in os.scandir(rec_dir):
                try:
                    rec_bytes += entry.stat().st_size
                    rec_files += entry.name.endswith(".csv")
                except OSError:  # deleted a moment ago
                    pass
            kept = 0
            for entry in os.scandir(picks_dir()):
                try:
                    rec_bytes += on_card(entry.stat())
                    kept += entry.name.endswith(".csv")
                except OSError:
                    pass
            self._usage = (time.time(), rec_bytes, rec_files, kept)
        _, rec_bytes, rec_files, kept = self._usage
        return {
            "pikpak": cfg["pikpak_name"],
            "unnamed": cfg["pikpak_name"] == DEFAULT_NAME,
            "retention_days": cfg["retention_days"],
            "version": dict(self.version, git=self.updater.is_git()),
            "uptime_s": time.time() - self.started,
            "time": time.time(),
            "adc": {
                "mode": s.mode,
                "replay_file": s.replay_file,
                "simulated": s.simulated,
                "error": s.error,
                "rate_target": s.rate_target,
                "rate_actual": round(s.rate_actual, 1),
                "overruns": s.overruns,
                "channels": [c["name"] for c in s.channels],
            },
            "solenoid_source": cfg["solenoid_source"],
            "solenoids": self.solenoids.info(),
            "sku": self.sku.info(),
            "photos": self.photos.status(),
            "photo_delays": cfg["photo_delays"],
            "picks": {"count": s.trigger.count, "trigger": s.trigger.source},
            "view": {k: cfg[k] for k in ("sweep_s", "history_pct", "echoes", "trigger_kpa")},
            "recording": self.recorder.status(),
            "tile": self.tile.status(),
            "test": self.tests.status(),
            "disk": {"free_mb": round(disk.free / 1e6), "total_mb": round(disk.total / 1e6),
                     "used_mb": round(disk.used / 1e6), "recordings_mb": round(rec_bytes / 1e6, 1),
                     "recordings_files": rec_files, "kept_picks": kept,
                     "photos_mb": round(self.photos.usage[0] / 1e6, 1), "photos": self.photos.usage[1]},
            "memory": sysinfo.memory(),
            "cpu_temp_c": sysinfo.cpu_temp_c(),
        }
