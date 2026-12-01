"""Run with:  python3 -m pmtemp
Environment overrides: PMTEMP_DATA (data folder), PMTEMP_PORT (web port)."""
import os
import sys

from .engine import Engine
from .server import serve


def main():
    sys.stdout.reconfigure(line_buffering=True)
    engine = Engine()
    engine.start()
    port = int(os.environ.get("PMTEMP_PORT") or engine.settings.get()["http_port"])
    print(f"[pmtemp] version {engine.version['commit']}, data in {os.path.dirname(engine.settings.path)}")
    serve(engine, port)


if __name__ == "__main__":
    main()
