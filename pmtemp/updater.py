"""Get Latest Software.

On the Pi, ~/PMTemp is a git checkout whose 'origin' reaches GitHub through the
robot PC (see setup-updates.sh). An update is: fetch, hard-reset the code to
origin/main, then exit so systemd restarts PMTemp on the new code. Recordings
and settings live in the data folder, outside the code, so they are untouched.

Fallback: upload the GitHub "Download ZIP" of the repo and it is copied over
the code instead.
"""
import io
import os
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile

from .settings import ROOT

BRANCH = "main"


def _as_owner():
    """When running as root (the service), run git as the code folder's owner,
    whose SSH key and config give it the route to GitHub."""
    if os.name != "nt" and os.geteuid() == 0:
        owner_uid = os.stat(ROOT).st_uid
        if owner_uid != 0:
            import pwd
            return ["runuser", "-u", pwd.getpwuid(owner_uid).pw_name, "--"]
    return []


def git(*args, timeout=30):
    proc = subprocess.run(_as_owner() + ["git", "-C", ROOT, *args],
                          capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip().splitlines()
        raise RuntimeError(msg[-1] if msg else f"git {args[0]} failed")
    return proc.stdout.strip()


class Updater:
    def __init__(self, engine):
        self.engine = engine
        self.lock = threading.Lock()

    def is_git(self):
        return os.path.isdir(os.path.join(ROOT, ".git"))

    def update(self):
        """Fetch and, if there's anything new, install it and restart."""
        if not self.lock.acquire(blocking=False):
            raise RuntimeError("An update is already running")
        try:
            if not self.is_git():
                raise RuntimeError("This copy isn't set up for updates from GitHub yet; use the zip upload")
            git("fetch", "--quiet", "origin", BRANCH, timeout=90)
            current = git("rev-parse", "--short", "HEAD")
            latest = git("rev-parse", "--short", f"origin/{BRANCH}")
            if current == latest and not git("status", "--porcelain", "--untracked-files=no"):
                self.lock.release()
                return {"status": "up_to_date", "commit": current}
            changes = git("log", "--format=%h %s", f"HEAD..origin/{BRANCH}").splitlines()
            git("reset", "--hard", "--quiet", f"origin/{BRANCH}")
            try:
                os.remove(os.path.join(ROOT, "VERSION"))  # git now says which version this is
            except OSError:
                pass
            self._restart(f"updated {current} -> {latest}")
            return {"status": "updating", "from": current, "to": latest, "changes": changes}
        except subprocess.TimeoutExpired:
            self.lock.release()
            raise RuntimeError("GitHub didn't answer in time (is the robot PC reachable?)")
        except Exception:
            if self.lock.locked():
                self.lock.release()
            raise

    def install_zip(self, data):
        """Install from a GitHub 'Download ZIP' of the repository."""
        if not self.lock.acquire(blocking=False):
            raise RuntimeError("An update is already running")
        try:
            try:
                zf = zipfile.ZipFile(io.BytesIO(data))
            except zipfile.BadZipFile:
                raise ValueError("That isn't a zip file")
            names = zf.namelist()
            mains = [n for n in names if n.endswith("pmtemp/__main__.py")]
            if not mains:
                raise ValueError("That zip doesn't contain PMTemp")
            prefix = mains[0][: -len("pmtemp/__main__.py")]
            with tempfile.TemporaryDirectory() as tmp:
                zf.extractall(tmp)
                src = os.path.join(tmp, prefix)
                st = os.stat(ROOT)
                for dirpath, dirnames, filenames in os.walk(src):
                    dirnames[:] = [d for d in dirnames if d not in (".git", "data", "__pycache__")]
                    rel = os.path.relpath(dirpath, src)
                    dest_dir = os.path.normpath(os.path.join(ROOT, rel))
                    os.makedirs(dest_dir, exist_ok=True)
                    for f in filenames:
                        dest = os.path.join(dest_dir, f)
                        shutil.copyfile(os.path.join(dirpath, f), dest)
                        if os.name != "nt" and os.geteuid() == 0:
                            os.chown(dest, st.st_uid, st.st_gid)
            with open(os.path.join(ROOT, "VERSION"), "w") as f:
                f.write(f"zip {time.strftime('%Y-%m-%d %H:%M')}\n")
            self._restart("installed from zip")
            return {"status": "updating", "from": self.engine.version["commit"], "to": "zip upload"}
        except Exception:
            self.lock.release()
            raise

    def _restart(self, why):
        """Stop recordings cleanly, then exit; systemd (Restart=always) starts the new code."""
        print(f"[updater] {why}; restarting")
        self.engine.recorder.stop_all("software update")

        def bye():
            time.sleep(1.5)  # let the web reply go out first
            os._exit(0)
        threading.Thread(target=bye, daemon=True).start()
