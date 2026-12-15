"""ADC sources: the Waveshare High-Precision AD HAT (ADS1263), a synthetic
simulator, and a CSV replayer.

All expose read_channel(ain) -> volts, so the rest of PMTemp doesn't care
which one it is talking to.
"""
import bisect
import csv
import math
import os
import random
import time

from .csvformat import channel_columns

# ADS1263 MODE2 data-rate codes (samples per second -> code)
RATE_CODES = {
    2.5: 0, 5: 1, 10: 2, 16.6: 3, 20: 4, 50: 5, 60: 6, 100: 7, 400: 8,
    1200: 9, 2400: 10, 4800: 11, 7200: 12, 14400: 13, 19200: 14, 38400: 15,
}


class ADS1263:
    """ADC1 of the ADS1263, single-ended against AINCOM, PGA bypassed,
    AVDD/AVSS as reference (same setup as Waveshare's library)."""

    simulated = False

    CMD_RESET, CMD_START1, CMD_STOP1, CMD_RDATA1 = 0x06, 0x08, 0x0A, 0x12
    CMD_RREG, CMD_WREG = 0x20, 0x40
    REG_ID, REG_INTERFACE, REG_MODE0, REG_MODE1, REG_MODE2 = 0x00, 0x02, 0x03, 0x04, 0x05
    REG_INPMUX, REG_REFMUX = 0x06, 0x0F
    AINCOM = 0x0A

    # Waveshare HAT wiring (BCM numbers)
    RST_PIN, CS_PIN, DRDY_PIN = 18, 22, 17

    def __init__(self, vref, rate_sps, spi_path="/dev/spidev0.0"):
        from . import hw_linux as hw

        if rate_sps not in RATE_CODES:
            raise ValueError(f"Unsupported ADC data rate {rate_sps}")
        self.vref = vref
        self.rate_sps = rate_sps
        self.out = self.drdy = self.spi = None
        try:
            chip = hw.find_gpiochip()
            self.out = hw.Lines(chip, [self.RST_PIN, self.CS_PIN], output=True)
            self.drdy = hw.Lines(chip, [self.DRDY_PIN], output=False)
            self.spi = hw.SpiDev(spi_path, mode=1, speed_hz=2_000_000)
            self._init_chip()
        except Exception:
            self.close()
            raise

    # -- low level --
    def _cs(self, level):
        self.out.set(1, level)

    def _cmd(self, cmd):
        self._cs(0)
        self.spi.write([cmd])
        self._cs(1)

    def wreg(self, reg, value):
        self._cs(0)
        self.spi.write([self.CMD_WREG | reg, 0x00, value])
        self._cs(1)

    def rreg(self, reg):
        self._cs(0)
        self.spi.write([self.CMD_RREG | reg, 0x00])
        value = self.spi.read(1)[0]
        self._cs(1)
        return value

    def _init_chip(self):
        self._cs(1)
        for level in (1, 0, 1):  # hardware reset pulse
            self.out.set(0, level)
            time.sleep(0.2)
        chip_id = self.rreg(self.REG_ID)
        if chip_id >> 5 not in (0, 1):
            raise RuntimeError(f"ADS1263 not responding (ID register 0x{chip_id:02X}). "
                               "Is the AD HAT fitted and SPI enabled?")
        self._cmd(self.CMD_STOP1)
        config = [
            (self.REG_MODE2, 0x80 | RATE_CODES[self.rate_sps]),  # PGA bypass, gain 1
            (self.REG_REFMUX, 0x24),     # reference = AVDD / AVSS
            (self.REG_MODE0, 0x40 | 0x04),  # pulse (one-shot) mode, 69 us settle delay
            (self.REG_MODE1, 0x00),      # sinc1 filter: settles in one conversion
            (self.REG_INTERFACE, 0x05),  # status byte + checksum on every read
        ]
        for reg, value in config:
            self.wreg(reg, value)
            readback = self.rreg(reg)
            if readback != value:
                raise RuntimeError(f"ADS1263 register 0x{reg:02X} wrote 0x{value:02X} "
                                   f"but read back 0x{readback:02X}")
        self.read_channel(0)  # flush any stale "new data" flag

    def read_channel(self, ain):
        """One-shot conversion of AINn against AINCOM. Returns volts."""
        self.wreg(self.REG_INPMUX, (ain << 4) | self.AINCOM)
        self._cmd(self.CMD_START1)
        deadline = time.perf_counter() + max(0.05, 20.0 / self.rate_sps)
        time.sleep(0.6 / self.rate_sps)  # can't be ready sooner, so don't spend the time asking
        while True:
            # Note the time before looking. Other threads can hold this one up for longer
            # than the deadline, with the answer ready all along, so always look once more.
            expired = time.perf_counter() > deadline
            if self.drdy.get() == 0:
                self._cs(0)
                self.spi.write([self.CMD_RDATA1])
                buf = self.spi.read(6)  # status, 4 data bytes, checksum
                self._cs(1)
                if buf[0] & 0x40:  # ADC1 new-data flag
                    break
            if expired:
                raise TimeoutError(f"ADS1263 timed out on AIN{ain}")
        data = buf[1:5]
        if (sum(data) + 0x9B) & 0xFF != buf[5]:
            raise IOError(f"ADS1263 checksum error on AIN{ain}")
        raw = int.from_bytes(data, "big", signed=True)
        return raw * self.vref / 2**31

    def close(self):
        for part in (self.spi, self.drdy, self.out):
            if part is not None:
                try:
                    part.close()
                except OSError:
                    pass


class SimADC:
    """Fake pick cycles that look like the real PikPak traces:
    ambient ~107 kPa -> hoover ~82 -> sealed ~30 (or partial/no seal) -> blow-off ~140."""

    simulated = True
    CYCLE_S = 3.2
    SEAL_CHANCE = [0.97, 0.55, 0.9, 0.99, 0.95, 0.8, 0.97, 0.9, 0.85, 0.99]

    def __init__(self, vs, calibration):
        """calibration: {ain: (slope, intercept)} so we can produce matching volts."""
        self.vs = vs
        self.cal = calibration
        self.level = {}
        self.last_t = {}

    def solenoids(self, t=None):
        phase = (t if t is not None else time.time()) % self.CYCLE_S
        return (0.8 <= phase < 2.1), (2.1 <= phase < 2.4)

    def _target(self, ain, t):
        cycle = int(t // self.CYCLE_S)
        phase = t % self.CYCLE_S
        ambient = 107.0 + (ain % 4) * 0.4 - 0.6
        if 0.8 <= phase < 0.95:
            return 82.0
        if 0.95 <= phase < 2.1:
            dice = random.Random(cycle * 31 + ain)
            roll = dice.random()
            chance = self.SEAL_CHANCE[ain % len(self.SEAL_CHANCE)]
            if roll < chance:
                return 30.5 + ain * 0.3 + 4 * dice.random()  # never quite the same twice
            if roll < chance + (1 - chance) / 2:
                return 48.0 + 6 * math.sin(t * 9 + ain)  # partial seal, wobbling
            return 76.0
        if 2.1 <= phase < 2.4:
            return 140.0
        return ambient

    def read_channel(self, ain):
        t = time.time()
        target = self._target(ain, t)
        prev = self.level.get(ain, target)
        dt = t - self.last_t.get(ain, t)
        alpha = 1 - math.exp(-dt / 0.012) if dt > 0 else 1.0
        level = prev + (target - prev) * alpha
        self.level[ain], self.last_t[ain] = level, t
        pressure = level + random.gauss(0, 0.15)
        slope, intercept = self.cal.get(ain, (0.002421, -0.00842))
        return self.vs * (slope * pressure + intercept)

    def close(self):
        pass


def _sol(value):
    value = (value or "").strip().lower()
    if value in ("true", "1"):
        return 1
    if value in ("false", "0"):
        return 0
    return None


class ReplayADC:
    """Plays a recorded episode CSV (old logger2.py or PMTemp format) in real
    time, looping at the end, as if it were coming off the AD HAT."""

    simulated = True

    def __init__(self, path, vs, calibration):
        with open(path, newline="") as f:
            reader = csv.reader(f)
            header = next(reader)
            rows = [r for r in reader if r and len(r) == len(header)]
        pcols = channel_columns(header)
        if not pcols or len(rows) < 2:
            raise ValueError(f"{os.path.basename(path)} has no pressure data")
        vi = header.index("solenoid_vacuum") if "solenoid_vacuum" in header else None
        ei = header.index("solenoid_eject") if "solenoid_eject" in header else None
        t0 = float(rows[0][0])
        self.t = [float(r[0]) - t0 for r in rows]
        self.p = [[float(r[i]) for i in pcols] for r in rows]
        self.vac = [_sol(r[vi]) if vi is not None else None for r in rows]
        self.ej = [_sol(r[ei]) if ei is not None else None for r in rows]
        step = (self.t[-1] - self.t[0]) / (len(self.t) - 1)
        self.duration = self.t[-1] + step
        self.names = [header[i].strip() for i in pcols]
        self.file = os.path.basename(path)
        self.vs = vs
        self.cal = calibration
        self.start = time.time()
        self._cache = (None, 0)

    def _index(self):
        now_ms = int(time.time() * 1000)
        if self._cache[0] != now_ms:  # all channels of one sample share a row
            elapsed = (now_ms / 1000 - self.start) % self.duration
            i = max(0, bisect.bisect_right(self.t, elapsed) - 1)
            self._cache = (now_ms, i)
        return self._cache[1]

    def read_channel(self, ain):
        row = self.p[self._index()]
        pressure = row[ain] if ain < len(row) else 0.0
        slope, intercept = self.cal.get(ain, (0.002421, -0.00842))
        return self.vs * (slope * pressure + intercept)

    def solenoids(self, t=None):
        i = self._index()
        return self.vac[i], self.ej[i]

    def close(self):
        pass
