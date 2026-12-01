"""Solenoid state source. Same code on every PMT Pi:

- "auto" (default): use ROS1 if a ROS1 master answers and rospy is installed,
  otherwise run pressure-only. Re-checks every 30 s, so a robot PC that boots
  later is picked up, and a ROS link that dies falls back to pressure-only.
- "ros1": the same, but the page reports a problem if ROS1 isn't there.
- "none": pressure only.

ROS runs in a child process (pmtemp.ros1_listener) so it can't stall the sampler.
"""
import importlib.util
import json
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse

from .settings import ROOT
from .updater import _as_owner

RECHECK_S = 30
STALE_S = 15   # no heartbeat for this long = listener hung


def _master_reachable(uri):
    u = urlparse(uri)
    try:
        with socket.create_connection((u.hostname, u.port or 11311), timeout=2):
            return True
    except OSError:
        return False


def _rospy_present():
    """Check as the code folder's owner (who runs the listener), not as root:
    on some Pis rospy is only in that user's ~/.local (pip --user)."""
    if importlib.util.find_spec("rospy") is not None:
        return True
    owner = _as_owner()
    if not owner:
        return False
    try:
        return subprocess.run(owner + [sys.executable, "-c", "import rospy"],
                              capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _local_ip_towards(host):
    """Our address on the network that reaches the ROS master (needed as ROS_IP)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect((host, 11311))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except OSError:
        return ""


class Solenoids:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()
        self.vac = None
        self.eject = None
        # SKU being picked, from ROS1. Kept when the link drops (the product
        # doesn't change because we lost sight of it); None until first heard.
        self.sku = None
        self.status = "starting"
        self.connected = False
        self.last_msg = None
        self.last_alive = None
        self.proc = None
        self.thread = threading.Thread(target=self._run, name="solenoids", daemon=True)

    def start(self):
        self.thread.start()

    def state(self):
        return self.vac, self.eject

    def info(self):
        return {"status": self.status, "connected": self.connected, "sku": self.sku,
                "last_msg_age_s": (time.time() - self.last_msg) if self.last_msg else None}

    # -- loop --
    def _run(self):
        rospy_present = _rospy_present()
        while True:
            mode = self.engine.settings.get()["solenoid_source"]
            uri = self.engine.settings.get()["ros1_master"]
            if mode == "none":
                self._set_off("off (pressure only)")
            elif not rospy_present:
                self._set_off("no ROS1 on this Pi (pressure only)")
            elif not _master_reachable(uri):
                self._set_off(f"no ROS1 master at {urlparse(uri).hostname} (pressure only)")
            else:
                self._listen(uri)  # returns when the listener stops
                time.sleep(5)
                continue
            time.sleep(RECHECK_S)

    def _set_off(self, why):
        with self.lock:
            self.vac = self.eject = None
            self.connected = False
            self.status = why

    def _listen(self, uri):
        ros_ip = _local_ip_towards(urlparse(uri).hostname)
        cmd = _as_owner() + [sys.executable, "-u", "-m", "pmtemp.ros1_listener", uri, ros_ip]
        self.status = "connecting to ROS1…"
        try:
            self.proc = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, text=True)
        except OSError as e:
            self._set_off(f"couldn't start ROS1 listener: {e}")
            return
        self.last_alive = time.time()
        watchdog = threading.Thread(target=self._watchdog, args=(self.proc,), daemon=True)
        watchdog.start()
        for line in self.proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            self.last_alive = time.time()
            if "status" in msg:
                if msg["status"] == "connected":
                    self.connected = True
                    self.status = "ROS1 connected, waiting for solenoid messages"
                elif msg["status"] != "alive":
                    self.status = f"ROS1: {msg['status']}"
                continue
            if "sku" in msg:
                if msg["sku"] != self.sku:
                    print(f"[solenoids] SKU: {msg['sku']}")
                self.sku = msg["sku"]
                continue
            if "pin" not in msg:
                continue
            with self.lock:
                # First message: both solenoids become known (assume the other is off).
                if self.vac is None:
                    self.vac, self.eject = 0, 0
                if msg["pin"] == "solenoid_vacuum":
                    self.vac = int(msg["on"])
                else:
                    self.eject = int(msg["on"])
                self.last_msg = time.time()
                self.status = "ROS1 connected"
        self.proc.wait()
        self.proc = None
        self._set_off("ROS1 link lost, retrying (pressure only meanwhile)")

    def _watchdog(self, proc):
        while proc.poll() is None:
            time.sleep(2)
            if time.time() - (self.last_alive or 0) > STALE_S:
                proc.kill()
                return
