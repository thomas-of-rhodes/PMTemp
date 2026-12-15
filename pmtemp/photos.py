"""A tiny photo of each placement, from the robot's QC Camera Feed or the Reolink Camera Feed.

Shortly after the product is released, a picture is taken: from a stream (see stream.py), or
by asking a camera for a snapshot if its address is http://. Of the Reolink picture, only the region
that was drawn on the live page is kept: cropped, straightened and shrunk to a few KB. The
full picture is thrown away.

Photos are in <data>/photos/<hour>/<pick start, ms since 1970>_<delay ms>_<took ms>.jpg, where
"took" is how long the camera needed to answer: the picture is from some moment in that time.
They're deleted along with the recording of that hour. A kept pick has its own copies.

Nothing here may hold up the sampler: it only puts a note in a queue. If the camera or the Pi
can't keep up, photos are skipped.
"""
import base64
import http.client
import importlib.util
import io
import json
import math
import os
import queue
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime
from urllib.parse import quote

from .settings import _region, photos_dir, recordings_dir, temp_dir
from .stream import CameraError, FeedCamera, LoginRefused, StreamCamera
from .workers import run

TIMEOUT_S = 4
LATE_S = 1.0             # give up on a photo that would be this much too late
LONG_SIDE = 200          # pixels
WHOLE = [[0, 0], [1, 0], [1, 1], [0, 1]]   # the QC Camera Feed is cropped already
QUALITY = 72
SAME_PICK_MS = 5
MEASURE_S = 15
MAX_BYTES = 20_000_000
PHOTO_RE = re.compile(r"^(\d+)_(\d+)_(\d+)\.jpg$")
KEPT_RE = re.compile(r"__photo_(\d+)_(\d+)\.jpg$")


# ---------------------------------------------------------------- pictures (in a worker)
def _perspective(corners, w, h):
    """Coefficients that map (x, y) in a w by h picture to the source, for PIL's PERSPECTIVE."""
    rows = []
    for (x, y), (u, v) in zip([(0, 0), (w, 0), (w, h), (0, h)], corners):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y, u])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y, v])
    for i in range(8):
        p = max(range(i, 8), key=lambda r: abs(rows[r][i]))
        if abs(rows[p][i]) < 1e-9:
            raise ValueError("The four corners don't make a shape")
        rows[i], rows[p] = rows[p], rows[i]
        rows[i] = [v / rows[i][i] for v in rows[i]]
        for r in range(8):
            if r != i:
                f = rows[r][i]
                rows[r] = [a - f * b for a, b in zip(rows[r], rows[i])]
    return [r[8] for r in rows]


def crop(body, region, path):
    """Cut the region (corners as fractions: top left, top right, bottom right, bottom left) out
    of a JPEG, straighten it and save it small. Returns the size of the file."""
    from PIL import Image
    img = Image.open(io.BytesIO(body))
    W, H = img.size

    def sides(W, H):
        p = [(x * W, y * H) for x, y in region]
        return ((math.dist(p[0], p[1]) + math.dist(p[3], p[2])) / 2,
                (math.dist(p[0], p[3]) + math.dist(p[1], p[2])) / 2)
    w, h = sides(W, H)
    scale = min(1, LONG_SIDE / max(w, h))
    out = (max(8, round(w * scale)), max(8, round(h * scale)))
    # Decode at a reduced size: much quicker, and it smooths instead of skipping pixels
    img.draft("RGB", (math.ceil(W * scale * 1.5), math.ceil(H * scale * 1.5)))
    img = img.convert("RGB")
    if img.width > W * scale * 2:
        img = img.resize((math.ceil(W * scale * 1.5), math.ceil(H * scale * 1.5)), Image.BILINEAR)
    corners = [(x * img.width, y * img.height) for x, y in region]
    kind = getattr(Image, "Transform", Image).PERSPECTIVE
    img = img.transform(out, kind, _perspective(corners, *out), Image.BICUBIC)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img.save(path + ".part", "JPEG", quality=QUALITY, optimize=True)
    os.replace(path + ".part", path)
    return os.path.getsize(path)


def shrink(body, width):
    """The whole picture, for drawing the region on."""
    from PIL import Image
    img = Image.open(io.BytesIO(body))
    size = (width, round(img.height * width / img.width))
    if img.width > width:
        img.draft("RGB", size)
        img = img.convert("RGB").resize(size, Image.BILINEAR)
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=80)
    return out.getvalue()


# ---------------------------------------------------------------- the camera
class Camera:
    """Just enough of Reolink's HTTP API to take a snapshot."""

    def __init__(self, url, user, password):
        self.url, self.user, self.password = url.rstrip("/"), user, password
        self.token, self.until = None, 0.0
        self.refused = False
        self.lock = threading.Lock()
        tls = ssl.create_default_context()   # cameras have home-made certificates
        tls.check_hostname, tls.verify_mode = False, ssl.CERT_NONE
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=tls))

    def _ask(self, query, body=None):
        req = urllib.request.Request(f"{self.url}/cgi-bin/api.cgi?{query}",
                                     json.dumps(body).encode() if body else None,
                                     {"Content-Type": "application/json"} if body else {})
        try:
            with self.opener.open(req, timeout=TIMEOUT_S) as r:
                return r.read(MAX_BYTES)
        except urllib.error.HTTPError as e:
            raise CameraError(f"the camera answered with error {e.code}")
        except (OSError, http.client.HTTPException) as e:
            raise CameraError(f"no answer from the camera ({getattr(e, 'reason', None) or e or type(e).__name__})")

    @staticmethod
    def _reply(body):
        """(value, error code, error text) of a JSON answer."""
        try:
            r = json.loads(body)[0]
            e = r.get("error") or {}
            return r.get("value") or {}, e.get("rspCode", r.get("code")), e.get("detail", "")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise CameraError("that address doesn't answer like a Reolink camera")

    def _login(self):
        if self.refused:   # a few wrong tries and the camera locks the user out: don't repeat it
            raise LoginRefused("the camera refused the user name or password. Enter them again")
        value, code, text = self._reply(self._ask("cmd=Login", [{"cmd": "Login", "action": 0, "param": {
            "User": {"Version": "0", "userName": self.user, "password": self.password}}}]))
        try:
            self.token = value["Token"]["name"]
            self.until = time.time() + max(60, float(value["Token"].get("leaseTime", 3600)) - 60)
        except (KeyError, TypeError, ValueError):
            if code in (-5, -100):  # too many logins at once: nothing wrong with the password
                raise CameraError(f"the camera is busy ({text or code})")
            self.refused = True
            raise LoginRefused(f"the camera refused the login ({text or code})")

    def snapshot(self):
        """(JPEG, time asked, time answered)"""
        with self.lock:
            for retry in (False, True):
                if not self.token or time.time() > self.until:
                    self._login()
                t0 = time.time()
                body = self._ask(f"cmd=Snap&channel=0&rs={int(t0 * 1000)}&token={quote(self.token)}")
                t1 = time.time()
                if body[:2] == b"\xff\xd8":
                    return body, t0, t1
                _, code, text = self._reply(body)
                self.token = None     # it may have expired, or the camera restarted
                if retry:
                    raise CameraError(f"the camera gave no picture ({text or code})")

    def logout(self):
        if self.token:
            try:
                self._ask(f"cmd=Logout&token={quote(self.token)}", [{"cmd": "Logout", "action": 0, "param": {}}])
            except CameraError:
                pass


# ---------------------------------------------------------------- one photo per placement
def on_card(stat):
    """Bytes a file takes up on the card, which is in whole blocks: 12 KB for a 9 KB photo."""
    return getattr(stat, "st_blocks", 0) * 512 or stat.st_size


def measure(folders):
    """{folder: (bytes, photos)}. Run in a worker: there can be hundreds of thousands of photos."""
    out = {}
    for folder in folders:
        size = count = 0
        try:
            for entry in os.scandir(folder):
                try:
                    size += on_card(entry.stat())
                    count += entry.name.endswith(".jpg")
                except OSError:      # deleted a moment ago
                    pass
        except OSError:
            continue
        out[folder] = (size, count)
    return out


def _hour_dir(t):
    return os.path.join(photos_dir(), f"{datetime.fromtimestamp(t):%Y-%m-%d_%H}-00")


class Photos:
    def __init__(self, engine):
        self.engine = engine
        self.camera = None
        self.config = None
        self.cfg_lock = threading.Lock()
        self.on = False
        self.advanced = False
        self.tool = importlib.util.find_spec("PIL") is not None
        self.jobs = queue.Queue(maxsize=4)     # releases to take photos of
        self.crops = queue.Queue(maxsize=4)    # snapshots to crop
        self.taken = self.missed = 0
        self.error = None
        self.last = None                       # {"t", "delay", "took", "bytes"} of the newest photo
        self.usage = (0, 0)                    # bytes, photos
        self.sizes = {}                        # folder -> (changed, bytes, photos)
        self.listing = {}                      # folder -> (changed, [(pick ms, delay, took, name)])

    def _measure(self):
        """Keeps usage up to date. Only the folders that changed are looked through again."""
        while True:
            try:
                folders = {e.path: e.stat().st_mtime_ns for e in os.scandir(photos_dir()) if e.is_dir()}
                stale = [f for f, changed in folders.items() if self.sizes.get(f, (None,))[0] != changed]
                found = run(measure, stale) if stale else {}
                self.sizes = {f: (folders[f],) + found[f] if f in found else self.sizes[f]
                              for f in folders if f in found or f in self.sizes}
                self.usage = (sum(s[1] for s in self.sizes.values()), sum(s[2] for s in self.sizes.values()))
            except Exception as e:
                print(f"[photos] couldn't add up their size: {type(e).__name__}: {e}")
            time.sleep(MEASURE_S)

    def start(self):
        threading.Thread(target=self._measure, name="photos-size", daemon=True).start()
        threading.Thread(target=self._take, name="photos", daemon=True).start()
        threading.Thread(target=self._crop, name="photos-crop", daemon=True).start()

    def configure(self, cfg, again=False):
        """again: the password was just entered, so a refused login may be tried again."""
        with self.cfg_lock:
            feed = cfg["photo_source"] == "feed"
            who = (cfg["feed_url"],) if feed else (cfg["camera_url"], cfg["camera_user"], cfg["camera_password"])
            if who != self.config or again:
                old, self.config = self.camera, who
                kind = FeedCamera if feed else StreamCamera if who[0].startswith("rtsp") else Camera
                self.camera = kind(*who) if who[0] else None
                self.error = None
                if old:
                    threading.Thread(target=old.logout, daemon=True).start()
            self.advanced = cfg["advanced"]     # off: the camera is left alone
            self.on = bool(self.advanced and cfg["photos"] and self.camera and (feed or cfg["photo_region"]) and self.tool)
            if not self.on and isinstance(self.camera, StreamCamera):
                self.camera.rest()

    def on_release(self, pick_t, t):
        """Called by the sampler thread: the pick that started at pick_t let go at t."""
        if self.on:
            try:
                self.jobs.put_nowait((pick_t, t))
            except queue.Full:
                self.missed += 1

    def _take(self):
        while True:
            try:
                pick_t, t = self.jobs.get(timeout=3)
            except queue.Empty:
                # Keep the stream running for as long as picking is being recorded
                camera = self.camera
                if self.on and isinstance(camera, StreamCamera) and self.engine.recorder.file:
                    camera.want(15)
                continue
            cfg, camera = self.engine.settings.get(), self.camera
            for delay in cfg["photo_delays"]:
                wait = t + delay - time.time()
                if not self.on or camera is None:
                    break
                if wait < -LATE_S:
                    self.missed += 1
                    continue
                stream = isinstance(camera, StreamCamera)
                if wait > 0 and not stream:
                    time.sleep(wait)
                if not self.on:
                    break
                try:
                    if stream:
                        body, t0 = camera.picture(t + delay)
                        t1 = t0
                    else:
                        body, t0, t1 = camera.snapshot()
                    region = WHOLE if isinstance(camera, FeedCamera) else cfg["photo_region"]
                    self.crops.put_nowait((body, region, pick_t, t0 - t, t1 - t0))
                except queue.Full:
                    self.missed += 1
                except Exception as e:
                    self.missed += 1
                    self._failed(e)
                    if isinstance(e, CameraError):
                        break     # the other delays would only fail too, slowly

    def _crop(self):
        while True:
            body, region, pick_t, delay, took = self.crops.get()
            path = os.path.join(_hour_dir(pick_t), f"{round(pick_t * 1000)}_{max(0, round(delay * 1000))}_{round(took * 1000)}.jpg")
            try:
                size = run(crop, body, region, path)
                self.taken += 1
                self.last = {"t": pick_t, "delay": delay, "took": took, "bytes": size}
                self.error = None
            except Exception as e:
                self.missed += 1
                self._failed(e)

    def _failed(self, e):
        why = str(e) if isinstance(e, CameraError) else f"{type(e).__name__}: {e}"
        if why != self.error:
            print(f"[photos] {why}")
        self.error = why

    def status(self):
        return {"advanced": self.advanced, "on": self.on, "tool": self.tool, "camera": self.camera is not None, "taken": self.taken,
                "missed": self.missed, "error": self.error, "last": self.last}

    def _snapshot(self):
        if not self.advanced:
            raise ValueError("Advanced mode is off")
        if self.camera is None:
            raise ValueError("Fill in the address first")
        if not self.tool:
            raise ValueError("This Pi has no tool to crop pictures (Python's Pillow)")
        try:
            return self.camera.snapshot()[0]
        except CameraError as e:
            raise ValueError(str(e)[:1].upper() + str(e)[1:])

    def preview(self):
        """The whole picture right now, for drawing the region. It isn't saved."""
        return run(shrink, self._snapshot(), 1280)

    def try_region(self, region):
        """A photo right now, as it would be saved."""
        region = _region(region)
        if not region:
            raise ValueError("Draw the region first")
        path = os.path.join(temp_dir(), uuid.uuid4().hex)
        try:
            run(crop, self._snapshot(), region, path)
            with open(path, "rb") as f:
                return f.read()
        finally:
            if os.path.exists(path):
                os.remove(path)

    # -- finding them --
    def find(self, t):
        """[(delay ms, took ms, path)] of a pick's photos, earliest first."""
        folder, ms = _hour_dir(t), t * 1000
        try:
            changed = os.stat(folder).st_mtime_ns
        except OSError:
            return []
        hit = self.listing.get(folder)
        if not hit or hit[0] != changed or time.time() - changed / 1e9 < 5:
            names = [(m, n) for n in os.listdir(folder) for m in [PHOTO_RE.match(n)] if m]
            hit = self.listing[folder] = (changed, [(int(m[1]), int(m[2]), int(m[3]), n) for m, n in names])
            if len(self.listing) > 50:
                self.listing.pop(next(iter(self.listing)), None)
        return sorted((d, took, os.path.join(folder, n)) for at, d, took, n in hit[1] if abs(at - ms) <= SAME_PICK_MS)

    @staticmethod
    def beside(csv_path):
        """The same, for a kept pick's own copies."""
        folder, stem = os.path.split(csv_path[:-4])
        found = [(KEPT_RE.search(n), n) for n in os.listdir(folder) if n.startswith(stem + "__photo_")]
        return sorted((int(m[1]), int(m[2]), os.path.join(folder, n)) for m, n in found if m)

    def load(self, ts, delay=None):
        """Photos of several picks as base64. delay (s): only the one nearest to that."""
        out = []
        for t in ts:
            shots = self.find(t)
            if not shots:
                kept = self.engine.history.kept_path(t)
                shots = self.beside(kept) if kept else []
            if delay is not None and shots:
                shots = [min(shots, key=lambda s: abs(s[0] - delay * 1000))]
            item = {"t": t, "shots": []}
            for d, took, path in shots:
                try:
                    with open(path, "rb") as f:
                        item["shots"].append({"delay": d / 1000, "took": took / 1000,
                                              "jpg": base64.b64encode(f.read()).decode()})
                except OSError:
                    pass
            out.append(item)
        return out

    def cleanup(self, recording=None):
        """Delete the photos of hours whose recordings are gone: of every hour, or just that of
        a recording that was deleted a moment ago."""
        recorded = " ".join(os.listdir(recordings_dir()))
        for name in os.listdir(photos_dir()):
            folder = os.path.join(photos_dir(), name)
            if name in recorded:
                continue
            if name not in recording if recording else time.time() - os.path.getmtime(folder) < 7200:
                continue
            for n in os.listdir(folder):
                if PHOTO_RE.match(n) or n.endswith(".part"):
                    os.remove(os.path.join(folder, n))
            try:
                os.rmdir(folder)
            except OSError:
                pass
