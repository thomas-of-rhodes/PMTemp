"""Web server: the dashboard and History pages, a JSON API and a live Server-Sent Events stream.
Standard library only (http.server)."""
import gzip
import json
import os
import queue
import shutil
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

from . import files, states, tile
from .recorder import safe_path
from .settings import FILE_RE, ROOT, public, replay_dir

MAX_UPLOAD = 50_000_000

WEB_DIR = os.path.join(ROOT, "web")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png",
         ".ico": "image/x-icon"}
STREAM_HISTORY_S = 65   # seconds of history sent to a newly connected page
STREAM_BATCH_S = 0.04   # ~25 updates per second


def make_handler(engine):
    class Handler(BaseHTTPRequestHandler):
        server_version = "PMTemp"

        def log_message(self, fmt, *args):
            pass  # keep the journal quiet; errors are printed where they happen

        # -- helpers --
        def _send(self, code, body, ctype, extra=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _json_zip(self, obj):
            """For big answers: the VPN is slow and rows of numbers shrink a lot."""
            body = json.dumps(obj, separators=(",", ":")).encode()
            if "gzip" in (self.headers.get("Accept-Encoding") or ""):
                return self._send(200, gzip.compress(body, 3), "application/json",
                                  {"Content-Encoding": "gzip"})
            self._send(200, body, "application/json")

        def _zipped(self, body):
            """Send JSON that is already gzipped."""
            if "gzip" in (self.headers.get("Accept-Encoding") or ""):
                return self._send(200, body, "application/json", {"Content-Encoding": "gzip"})
            self._send(200, gzip.decompress(body), "application/json")

        def _temp_file(self, name, path):
            """Send a temporary file as a download, a bit at a time, then delete it."""
            try:
                with open(path, "rb") as f:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(os.path.getsize(path)))
                    self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                    self.end_headers()
                    shutil.copyfileobj(f, self.wfile, 256 * 1024)
            finally:
                os.remove(path)

        def _history_post(self, what, body):
            h, source = engine.history, body.get("file") or None
            if source and not FILE_RE.match(source):
                raise ValueError("Bad file name")
            try:
                ts = [float(t) for t in body["t"]]
            except (KeyError, TypeError, ValueError):
                raise ValueError("Which picks?")
            if what == "tiles":
                return self._zipped(h.tiles(ts, float(body.get("length") or 2.5), source))
            if what == "photos" and not source:
                if len(ts) > 100:
                    raise ValueError("Too much at once")
                delay = body.get("delay")
                return self._json({"photos": engine.photos.load(ts, None if delay is None else float(delay))})
            if what == "zip":
                return self._temp_file(*h.picks_file(ts, source))
            if what == "keep" and not source:
                return self._json({"changed": h.keep(ts, bool(body.get("keep")))})
            self._error(404, "Not found")

        def _history(self, what):
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            source = q.get("file") or None
            if source and not FILE_RE.match(source):
                raise ValueError("Bad file name")
            h = engine.history
            if what == "range":
                return self._json(h.range(source))
            if what == "pick":
                return self._json({"t": h.find_pick(float(q["t"]), q.get("dir") == "next", source)})
            if what == "runs":
                return self._json_zip(h.runs(source))
            if what == "run":
                return self._json_zip(h.run(float(q["t"]), source))
            if what == "kept":
                return self._json_zip(h.kept())
            if what == "pick.csv":
                name, body = h.pick_file(float(q["t"]), source)
                return self._send(200, body, "text/csv", {"Content-Disposition": f'attachment; filename="{name}"'})
            if what == "run.zip":
                return self._temp_file(*h.run_file(float(q["t"]), source))
            a, b = float(q["from"]), float(q["to"])
            if what == "day":
                return self._json_zip(h.overview(a, b, source))
            if what == "window":
                return self._zipped(h.window(a, b, source))
            self._error(404, "Not found")

        def _error(self, code, message):
            self._json({"error": message}, code)

        def _body(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            return json.loads(raw or b"{}")

        def _file(self, path, ctype=None, download_name=None):
            with open(path, "rb") as f:
                body = f.read()
            extra = {}
            if download_name:
                extra["Content-Disposition"] = f'attachment; filename="{download_name}"'
            ctype = ctype or TYPES.get(os.path.splitext(path)[1], "application/octet-stream")
            self._send(200, body, ctype, extra)

        def _labelling(self):
            runs = engine.history._runs()[0]
            skus = {}
            for r in runs:
                skus[r.sku or "unknown"] = skus.get(r.sku or "unknown", 0) + len(r)
            names = {c: None for r in runs[-50:] for c in r.channels}
            names.update({c["name"]: None for c in engine.sampler.channels})
            return {"rules": engine.settings.get()["labelling"], "skus": skus, "channels": list(names),
                    "pikpak": engine.settings.get()["pikpak_name"], "fixed": states.fixed(), "undetected": states.undetected()}

        # -- routes --
        def do_GET(self):
            path = urlparse(self.path).path
            try:
                if path in ("/", "/index.html"):
                    self._file(os.path.join(WEB_DIR, "index.html"))
                elif path == "/history":
                    self._file(os.path.join(WEB_DIR, "history.html"))
                elif path == "/labelling":
                    self._file(os.path.join(WEB_DIR, "labelling.html"))
                elif path == "/api/labelling":
                    self._json(self._labelling())
                elif path == "/api/files":
                    self._json_zip(files.listing(engine))
                elif path == "/api/files/part":
                    q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                    body, length, size = files.part(engine, q.get("folder", "recordings"), q["name"], int(q.get("from", 0)))
                    self._send(200, body, "application/gzip", {"X-Part-Length": str(length), "X-File-Size": str(size)})
                elif path.startswith("/api/history/"):
                    self._history(path[len("/api/history/"):])
                elif path.startswith("/static/"):
                    name = path[len("/static/"):]
                    if name in os.listdir(WEB_DIR):
                        self._file(os.path.join(WEB_DIR, name))
                    else:
                        self._error(404, "Not found")
                elif path == "/api/status":
                    self._json(engine.status())
                elif path == "/api/settings":
                    self._json(public(engine.settings.get()))
                elif path == "/api/replay-files":
                    names = sorted(n for n in os.listdir(replay_dir()) if FILE_RE.match(n))
                    self._json(names)
                elif path.startswith("/recordings/"):
                    name = unquote(path[len("/recordings/"):])
                    file_path = safe_path(name)
                    if not os.path.isfile(file_path):
                        return self._error(404, "No such recording")
                    self._file(file_path, "text/csv", download_name=name)
                elif path == "/api/camera/preview":
                    self._send(200, engine.photos.preview(), "image/jpeg")
                elif path == "/api/stream":
                    self._stream()
                else:
                    self._error(404, "Not found")
            except KeyError as e:
                self._error(400, f"Missing {e}")
            except ValueError as e:
                self._error(400, str(e))
            except FileNotFoundError:
                self._error(404, "Not found")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _upload_replay(self):
            name = unquote(self.headers.get("X-Filename", "")).strip()
            name = os.path.basename(name.replace("\\", "/"))
            if not FILE_RE.match(name):
                raise ValueError("Only .csv files with simple names can be uploaded")
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 < length <= MAX_UPLOAD:
                raise ValueError(f"File must be under {MAX_UPLOAD // 1_000_000} MB")
            data = self.rfile.read(length)
            tmp = os.path.join(replay_dir(), name + ".part")
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, os.path.join(replay_dir(), name))
            self._json({"name": name})

        def do_POST(self):
            path = urlparse(self.path).path
            try:
                if path == "/api/replay/upload":
                    return self._upload_replay()
                if path == "/api/update/upload":
                    length = int(self.headers.get("Content-Length") or 0)
                    if not 0 < length <= MAX_UPLOAD:
                        raise ValueError("Zip must be under 50 MB")
                    return self._json(engine.updater.install_zip(self.rfile.read(length)))
                if path == "/api/update":
                    self.rfile.read(int(self.headers.get("Content-Length") or 0))
                    return self._json(engine.updater.update())
                body = self._body()
                if path == "/api/settings":
                    self._json(public(engine.update_settings(body)))
                elif path == "/api/test":
                    engine.tests.switch(bool(body.get("on")))
                    self._json(engine.tests.status())
                elif path == "/api/labelling":
                    engine.update_settings({"labelling": body.get("rules")})
                    self._json(self._labelling())
                elif path == "/api/labelling/preview":
                    self._json(tile.preview(engine, body.get("sku"), body.get("rules")))
                elif path == "/api/camera/try":
                    self._send(200, engine.photos.try_region(body.get("region")), "image/jpeg")
                elif path.startswith("/api/history/"):
                    self._history_post(path[len("/api/history/"):], body)
                else:
                    self._error(404, "Not found")
            except (ValueError, json.JSONDecodeError) as e:
                self._error(400, str(e))
            except RuntimeError as e:
                self._error(409, str(e))
            except FileNotFoundError:
                self._error(404, "No such recording")
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
            except Exception as e:
                print(f"[server] {path}: {type(e).__name__}: {e}")
                self._error(500, f"{type(e).__name__}: {e}")

        def _event(self, name, data):
            self.wfile.write(f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n".encode())
            self.wfile.flush()

        @staticmethod
        def _batch(samples):
            return {"rows": [[round(t, 3), *p, v, e] for (t, p, v, e, _) in samples],
                    "picks": [round(s[0], 3) for s in samples if s[4]]}

        def _stream(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            sampler = engine.sampler
            sub = sampler.subscribe()
            gen = None
            try:
                while True:
                    if sampler.gen != gen:
                        gen = sampler.gen
                        self._event("config", {"channels": [c["name"] for c in sampler.channels],
                                               "simulated": sampler.simulated})
                        self._event("data", self._batch(sampler.snapshot(STREAM_HISTORY_S)))
                        while not sub.q.empty():  # already covered by the snapshot
                            sub.q.get_nowait()
                    try:
                        batch = [sub.q.get(timeout=1.0)]
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        continue
                    while len(batch) < 2000:
                        try:
                            batch.append(sub.q.get_nowait())
                        except queue.Empty:
                            break
                    self._event("data", self._batch(batch))
                    time.sleep(STREAM_BATCH_S)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                sampler.unsubscribe(sub)

    return Handler


class Server(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second copy silently share the port; refuse instead.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def serve(engine, port):
    handler = make_handler(engine)
    try:
        httpd = Server(("0.0.0.0", port), handler)
    except OSError as e:
        if port == 8080:
            raise
        print(f"[server] port {port} unavailable ({e}); falling back to 8080")
        port = 8080
        httpd = Server(("0.0.0.0", port), handler)
    httpd.daemon_threads = True
    print(f"[server] PMTemp listening on http://0.0.0.0:{port}/")
    httpd.serve_forever()
