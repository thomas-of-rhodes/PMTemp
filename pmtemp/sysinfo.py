"""RAM use and CPU temperature, standard library only."""
import ctypes
import os

CPU_TEMP = "/sys/class/thermal/thermal_zone0/temp"  # the SoC sensor on a Raspberry Pi


def memory():
    """{"total_mb", "used_mb"}, or None if it can't be read."""
    try:
        if os.name == "nt":
            total, avail = _windows_memory()
        else:
            info = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    key, val = line.split(":", 1)
                    info[key] = int(val.split()[0]) * 1024
            # MemAvailable, not MemFree: Linux fills spare RAM with disk cache it can drop.
            total, avail = info["MemTotal"], info["MemAvailable"]
    except (OSError, KeyError, ValueError, IndexError):
        return None
    return {"total_mb": round(total / 1e6), "used_mb": round((total - avail) / 1e6)}


def cpu_temp_c():
    """Degrees C, or None where there's no sensor (e.g. the simulator on Windows)."""
    try:
        with open(CPU_TEMP) as f:
            return round(int(f.read()) / 1000, 1)
    except (OSError, ValueError):
        return None


def _windows_memory():
    class Status(ctypes.Structure):
        _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
            (n, ctypes.c_ulonglong) for n in ("total", "avail", "total_page", "avail_page",
                                              "total_virtual", "avail_virtual", "avail_ext")]
    s = Status()
    s.length = ctypes.sizeof(s)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
        raise OSError("GlobalMemoryStatusEx failed")
    return s.total, s.avail
