"""Run with:  python3 -m pmtemp
Environment overrides: PMTEMP_DATA (data folder), PMTEMP_PORT (web port)."""
import os
import signal
import sys

from .engine import Engine
from .server import serve


def main():
    sys.stdout.reconfigure(line_buffering=True)
    # Let a waiting thread in after 0.5 ms rather than 5: the sampler has to win its turn back
    # after every system call, so this decides how far a busy web thread can hold it up.
    sys.setswitchinterval(0.0005)
    engine = Engine()
    engine.start()

    def stop(*_):  # systemctl restart, or the Pi being shut down
        engine.recorder.shutdown("PMTemp is stopping")
        os._exit(0)
    signal.signal(signal.SIGTERM, stop)
    port = int(os.environ.get("PMTEMP_PORT") or engine.settings.get()["http_port"])
    print(f"[pmtemp] version {engine.version['commit']}, data in {os.path.dirname(engine.settings.path)}")
    serve(engine, port)


if __name__ == "__main__":
    main()
