"""Which SKU is being packed.

On robots with ROS1 it comes with the solenoid messages (see solenoids.py). On the others
we ask the robot PC's web server every few seconds. The answer is JSON with, among others:

    "current": {"model": "pikpak2", "sku": "primafruit_kiwi_triplepick", ...}

If the robot PC stops answering, the last SKU stands: the product doesn't change because we
lost sight of it. If it answers that no SKU is set, that's recorded as "unknown".
"""
import json
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

POLL_S = 5
TIMEOUT_S = 3
MAX_BYTES = 2_000_000
UNKNOWN = "unknown"
LOCAL = ("localhost", "127.0.0.1")


def read_sku(body):
    """The SKU in an answer, "" if none is set. ValueError if it isn't the answer we expect."""
    try:
        sku = json.loads(body)["current"]["sku"]
    except (ValueError, KeyError, TypeError):
        raise ValueError("answered, but without a current SKU")
    if sku is not None and not isinstance(sku, str):
        raise ValueError("answered, but the SKU isn't text")
    return " ".join((sku or "").split())[:200]


class SkuSource:
    def __init__(self, engine):
        self.engine = engine
        self.sku = None           # from the robot PC; None until first heard
        self.error = None         # why the last try failed
        self.heard = None         # when it last answered
        self.empty = 0            # answers in a row without a SKU
        self.last = (None, None)  # the last body, and the SKU in it
        # Straight to the robot PC, whatever proxy the Pi may be set up with
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def start(self):
        threading.Thread(target=self._run, name="sku", daemon=True).start()

    @property
    def value(self):
        """Read for every sample, so it must stay quick."""
        return self.engine.solenoids.sku or self.sku

    def info(self):
        ros = self.engine.solenoids.sku
        return {"sku": ros or self.sku, "source": "ROS1" if ros else "robot PC" if self.sku else None,
                "error": None if ros else self.error,
                "heard_age_s": time.time() - self.heard if self.heard else None}

    def _run(self):
        while True:
            try:
                self._poll()
            except Exception as e:  # must never end: nothing would restart it
                self._failed(f"{type(e).__name__}: {e}")
            time.sleep(POLL_S)

    def _poll(self):
        url = self.engine.settings.get()["sku_url"]
        ros = self.engine.solenoids
        if not url:
            self.sku, self.error = None, "no address in Settings"
            return
        if ros.sku or ros.proc is not None or ros.status == "starting":
            self.error = None   # ROS1 is there, or we don't know yet
            return
        if self.engine.sampler.mode == "starting":
            return              # the ADC isn't open yet
        if self.engine.sampler.simulated and urlparse(url).hostname not in LOCAL:
            self.error = "not asked for while simulating"   # this is somebody's PC, not a robot
            return
        try:
            with self.opener.open(url, timeout=TIMEOUT_S) as r:
                body = r.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError("the answer is far too long")
            if body != self.last[0]:
                self.last = (body, read_sku(body))
        except urllib.error.HTTPError as e:
            return self._failed(f"answered with error {e.code}")
        except (OSError, urllib.error.URLError) as e:
            return self._failed(f"no answer ({getattr(e, 'reason', None) or e})")
        except ValueError as e:
            return self._failed(str(e))
        self.error, self.heard = None, time.time()
        self._heard(self.last[1])

    def _heard(self, sku):
        self.empty = 0 if sku else self.empty + 1
        if not sku and self.sku and self.empty < 2:
            return              # may just be between two products
        sku = sku or UNKNOWN
        if sku != self.sku:
            print(f"[sku] {sku}")
            self.sku = sku

    def _failed(self, why):
        if why != self.error:
            print(f"[sku] robot PC: {why}")
        self.error = why
