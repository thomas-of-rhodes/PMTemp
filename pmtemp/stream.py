"""Keeps the last few seconds of a camera's RTSP stream, so a photo can be taken of any moment in them.

ffmpeg reads the stream in a process of its own at low priority, and hands over 10 small JPEGs a
second, which are only kept in memory. Meant for a camera's low-resolution "sub" stream: the
full one would be a lot of work for a Pi.

It only runs while something wants pictures. A frame's time is when it reached us, so what it
shows is slightly earlier.
"""
import collections
import os
import shutil
import subprocess
import threading
import time
from urllib.parse import quote, urlsplit

FPS = 10
KEEP_S = 8
STALL_S = 12         # no frame for this long: start again
MAX_FRAME = 3_000_000
RETRY_S = (3, 10, 30, 60)
FRAME_END = b"\xff\xd9"


class CameraError(Exception):
    pass


class LoginRefused(CameraError):
    pass


class StreamCamera:
    def __init__(self, url, user, password):
        self.url, self.user, self.password = url, user, password
        self.frames = collections.deque(maxlen=FPS * KEEP_S)   # (time, JPEG)
        self.new = threading.Condition()
        self.until = 0.0           # wanted until then
        self.error = None
        self.refused = False
        self.closed = False
        self.proc = None
        self.thread = None
        self.hurry = threading.Event()   # set to try again now

    # -- for those who want pictures --
    def want(self, seconds):
        """Have pictures ready for this long from now."""
        self.until = max(self.until, time.time() + seconds)
        with self.new:
            if not self.closed and not self.refused and (self.thread is None or not self.thread.is_alive()):
                self.thread = threading.Thread(target=self._run, name="camera-stream", daemon=True)
                self.thread.start()

    def picture(self, when, patience=1.0):
        """(JPEG, its time) of the first frame from `when` on, waiting for it if need be."""
        self.want(30)
        limit = max(when, time.time()) + patience
        with self.new:
            while True:
                for t, jpeg in self.frames:
                    if t >= when:
                        if t > when + 1:
                            raise CameraError("the camera's stream wasn't running at that moment")
                        return jpeg, t
                left = limit - time.time()
                if left <= 0 or self.refused or self.closed:
                    raise (LoginRefused if self.refused else CameraError)(
                        self.error or "the camera's stream hasn't started yet")
                self.new.wait(min(left, 0.5))

    def snapshot(self):
        """(JPEG, time asked, time answered): the next frame. Starting the stream can take a while."""
        t = time.time()
        with self.new:
            if not self.refused:
                self.error = None
        if self.frames and t - self.frames[-1][0] > 2:
            self.frames.clear()
        self.want(60)
        self.hurry.set()
        with self.new:
            while not self.frames or self.frames[-1][0] < t:
                if self.error or self.closed or time.time() > t + 15:
                    raise (LoginRefused if self.refused else CameraError)(self.error or "no picture from the camera's stream")
                self.new.wait(0.5)
            return self.frames[-1][1], t, self.frames[-1][0]

    def rest(self):
        """Stop until pictures are wanted again."""
        self.until = 0.0
        self._stop()

    def logout(self):
        self.closed = True
        self.hurry.set()
        self._stop()

    # -- the stream --
    def _command(self):
        u = urlsplit(self.url)
        who = quote(self.user, safe="") + (":" + quote(self.password, safe="") if self.password else "")
        url = f"{u.scheme}://{who + '@' if who else ''}{u.netloc}{u.path}" + (f"?{u.query}" if u.query else "")
        nice = ["nice", "-n", "10"] if os.name != "nt" else []
        return nice + [shutil.which("ffmpeg") or "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error",
                       "-fflags", "nobuffer", "-flags", "low_delay", "-probesize", "500000", "-analyzeduration", "500000",
                       "-threads", "1", "-rtsp_transport", "tcp", "-i", url,
                       "-an", "-vf", f"fps={FPS}", "-c:v", "mjpeg", "-threads", "1", "-q:v", "4",
                       "-pix_fmt", "yuvj420p", "-flush_packets", "1", "-f", "image2pipe", "-"]

    def _stop(self):
        proc = self.proc
        if proc is not None and proc.poll() is None:
            proc.kill()

    def _wanted(self):
        return not self.closed and time.time() < self.until

    def _run(self):
        fails = 0
        while self._wanted():
            got = self._read()
            if not self._wanted():
                break
            with self.new:
                self.new.notify_all()
            if self.refused:
                # A few wrong tries and the camera locks the user out: wait for new details
                break
            fails = 0 if got else min(fails + 1, len(RETRY_S) - 1)
            self.hurry.wait(RETRY_S[fails])
            self.hurry.clear()
        self._stop()

    def _read(self):
        """Runs ffmpeg until it ends or isn't wanted. Returns whether there were any pictures."""
        got = False
        if not shutil.which("ffmpeg"):
            self.error = "this Pi has no ffmpeg, which is needed for an rtsp address"
            return False
        try:
            self.proc = proc = subprocess.Popen(self._command(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                stderr=subprocess.PIPE, bufsize=0)
        except OSError as e:
            self.error = f"couldn't start ffmpeg ({type(e).__name__})"   # not e itself: it may hold the address
            return False
        beat = [time.time()]
        said = collections.deque(maxlen=20)

        def listen():
            for line in proc.stderr:
                said.append(line.decode("utf-8", "replace"))

        def watch():
            while proc.poll() is None:
                if not self._wanted() or time.time() - beat[0] > STALL_S:
                    proc.kill()
                    return
                time.sleep(0.5)
        ears = threading.Thread(target=listen, daemon=True)
        ears.start()
        threading.Thread(target=watch, daemon=True).start()
        data = b""
        while True:
            chunk = proc.stdout.read(65536)
            if not chunk:
                break
            data += chunk
            while True:
                end = data.find(FRAME_END)
                if end < 0:
                    break
                jpeg, data = data[:end + 2], data[end + 2:]
                if jpeg[:2] == b"\xff\xd8":
                    beat[0] = time.time()
                    with self.new:
                        self.frames.append((beat[0], jpeg))
                        self.error, got = None, True
                        self.new.notify_all()
            if len(data) > MAX_FRAME:
                data = b""
        proc.wait()
        ears.join(1)
        proc.stdout.close()
        if self._wanted():
            text = " ".join(said)
            self.refused = "401" in text or "nauthorized" in text
            self.error = ("the camera refused the user name or password. Enter them again" if self.refused
                          else "the camera has no stream at that address" if "404" in text
                          else "can't reach the camera" if any(w in text for w in ("refused", "timed out", "No route", "resolve", "unreachable"))
                          else "the camera's stream stopped")
        return got
