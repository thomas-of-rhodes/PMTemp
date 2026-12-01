"""Detects the start of each pick cycle, for the heart-monitor sweep.

With solenoid data (ROS, replayed CSVs) a pick starts when the vacuum solenoid
switches on. Without it, a pick starts when any channel drops more than
trigger_kpa below its own ambient level. Old recordings showed the two agree
to within one 10 ms sample.
"""

AMBIENT_MIN, AMBIENT_MAX = 85.0, 125.0   # plausible atmospheric range, kPa absolute
NEAR_KPA = 3.0                           # "back at ambient" tolerance
REARM_S = 0.25                           # ambient this long before the next pick can trigger
STUCK_S = 5.0                            # re-arm anyway after this long


class TriggerDetector:
    def __init__(self, threshold_kpa, rate_hz):
        self.threshold = threshold_kpa
        self.rearm_n = max(1, int(REARM_S * rate_hz))
        self.stuck_n = max(1, int(STUCK_S * rate_hz))
        self.base = None
        self.armed = True
        self.quiet = 0
        self.since = 0
        self.prev_vac = None
        self.count = 0
        self.source = "pressure"

    def update(self, pressures, vac):
        n = len(pressures)
        if self.base is None or len(self.base) != n:
            self.base = [None] * n

        # Track each channel's ambient level while nothing is happening.
        if self.armed:
            for i, p in enumerate(pressures):
                b = self.base[i]
                if b is None:
                    if AMBIENT_MIN <= p <= AMBIENT_MAX:
                        self.base[i] = p
                elif AMBIENT_MIN <= p <= AMBIENT_MAX:
                    self.base[i] = b + 0.05 * (p - b)

        if vac is not None:
            self.source = "solenoid"
            fired = vac == 1 and self.prev_vac == 0
            self.prev_vac = vac
            if fired:
                self.count += 1
            return fired

        self.source = "pressure"
        if self.armed:
            for p, b in zip(pressures, self.base):
                if b is not None and p < b - self.threshold:
                    self.armed = False
                    self.quiet = self.since = 0
                    self.count += 1
                    return True
            return False

        self.since += 1
        near = all(b is None or abs(p - b) < NEAR_KPA for p, b in zip(pressures, self.base))
        self.quiet = self.quiet + 1 if near else 0
        if self.quiet >= self.rearm_n or self.since >= self.stuck_n:
            self.armed = True
        return False
