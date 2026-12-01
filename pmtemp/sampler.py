"""The sampling loop: reads every enabled channel at the set rate and hands each
sample to the live stream subscribers and the CSV recorder."""
import collections
import os
import queue
import threading
import time
import traceback

from .adc import ADS1263, SimADC


class Subscriber:
    def __init__(self):
        self.q = queue.Queue(maxsize=5000)


class Sampler:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()
        self.subs = set()
        self.history = collections.deque(maxlen=6000)
        self.adc = None
        self.simulated = False
        self.mode = "starting"
        self.error = None
        self.channels = []          # enabled channel dicts in use
        self.gen = 0                # bumps whenever the channel set changes
        self.rate_target = 0.0
        self.rate_actual = 0.0
        self.overruns = 0
        self._reconfig = threading.Event()
        self._reconfig.set()
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="sampler", daemon=True)

    # -- public --
    def start(self):
        self.thread.start()

    def stop(self):
        self._stop.set()
        self.thread.join(timeout=2)

    def reconfigure(self):
        self._reconfig.set()

    def subscribe(self):
        sub = Subscriber()
        with self.lock:
            self.subs.add(sub)
        return sub

    def unsubscribe(self, sub):
        with self.lock:
            self.subs.discard(sub)

    def snapshot(self, seconds):
        cutoff = time.time() - seconds
        with self.lock:
            return [s for s in self.history if s[0] >= cutoff]

    # -- internals --
    def _open(self, cfg):
        self._close()
        mode = cfg["adc_mode"]
        if mode == "auto":
            mode = "hardware" if os.path.exists("/dev/spidev0.0") else "simulate"
        self.mode = mode
        if mode == "simulate":
            cal = {c["ain"]: (c["slope"], c["intercept"]) for c in cfg["channels"]}
            self.adc = SimADC(cfg["vs"], cal)
        else:
            self.adc = ADS1263(cfg["vref"], cfg["adc_rate_sps"])
        self.simulated = self.adc.simulated
        self.error = None

    def _close(self):
        if self.adc is not None:
            try:
                self.adc.close()
            except Exception:
                pass
            self.adc = None

    def _solenoids(self, t):
        if self.simulated:
            vac, eject = self.adc.solenoids(t)
            return int(vac), int(eject)
        return None, None  # ROS sources arrive in a later phase

    def _run(self):
        cfg = None
        retry_at = 0.0
        count, rate_t0 = 0, time.time()
        next_t = time.perf_counter()
        while not self._stop.is_set():
            if self._reconfig.is_set():
                self._reconfig.clear()
                cfg = self.engine.settings.get()
                self._close()
                with self.lock:
                    self.channels = [c for c in cfg["channels"] if c["enabled"]]
                    self.history.clear()
                    self.gen += 1
                self.rate_target = cfg["sample_rate_hz"]
                retry_at = 0.0

            if self.adc is None:
                if time.time() < retry_at:
                    time.sleep(0.2)
                    continue
                try:
                    self._open(cfg)
                except Exception as e:
                    self.error = f"{type(e).__name__}: {e}"
                    print(f"[sampler] ADC open failed: {self.error}")
                    retry_at = time.time() + 5
                    continue
                next_t = time.perf_counter()
                count, rate_t0 = 0, time.time()

            if not self.channels:
                self.rate_actual = 0.0
                time.sleep(0.5)
                continue

            period = 1.0 / cfg["sample_rate_hz"]
            try:
                volts = [self.adc.read_channel(c["ain"]) for c in self.channels]
            except Exception as e:
                self.error = f"{type(e).__name__}: {e}"
                print(f"[sampler] read failed: {self.error}")
                traceback.print_exc()
                self._close()
                retry_at = time.time() + 2
                continue

            t = time.time()
            vs = cfg["vs"]
            pressures = [
                round(((v / vs) - c["intercept"]) / c["slope"] + c["offset_kpa"], 3)
                for v, c in zip(volts, self.channels)
            ]
            vac, eject = self._solenoids(t)
            sample = (t, pressures, vac, eject)

            with self.lock:
                self.history.append(sample)
                subs = list(self.subs)
            for sub in subs:
                try:
                    sub.q.put_nowait(sample)
                except queue.Full:
                    pass
            self.engine.recorder.on_sample(sample)

            count += 1
            if t - rate_t0 >= 2.0:
                self.rate_actual = count / (t - rate_t0)
                count, rate_t0 = 0, t

            next_t += period
            delay = next_t - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            elif delay < -period:
                self.overruns += 1
                next_t = time.perf_counter()
        self._close()
