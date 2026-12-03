"""Yerel web arayüzü. Sadece bu bilgisayardan (127.0.0.1) erişilebilir."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

from . import __version__
from .analyze import Analysis, analyze
from .render import Cancelled, Renderer, default_jobs, default_output_path, pick_encoder
from .segments import Settings, compute_segments, summarize, waveform

STATIC = Path(__file__).parent / "static"
IS_MAC = sys.platform == "darwin"


class AppState:
    def __init__(self):
        self.lock = threading.Lock()
        self.analysis: Analysis | None = None
        self.job: dict = {"kind": None, "running": False}
        self.cancel_flag = threading.Event()
        self.renderer: Renderer | None = None
        self.last_ping = time.monotonic()
        self.httpd = None

    def set_job(self, **kw):
        with self.lock:
            self.job.update(kw)

    def job_snapshot(self) -> dict:
        with self.lock:
            return dict(self.job)


STATE = AppState()


def _osascript(lines: list[str]) -> str | None:
    args = ["osascript"]
    for ln in lines:
        args += ["-e", ln]
    r = subprocess.run(args, capture_output=True, text=True)
    if r.returncode != 0:
        return None  # kullanıcı vazgeçti
    return r.stdout.strip() or None


def pick_file() -> str | None:
    return _osascript([
        "activate",
        'POSIX path of (choose file with prompt "Kesilecek videoyu seçin" of type {"public.movie"})',
    ])


def pick_save(default_path: str) -> str | None:
    d, name = os.path.split(default_path)
    name = name.replace('"', "")
    d = d.replace('"', "")
    return _osascript([
        "activate",
        f'POSIX path of (choose file name with prompt "Nereye kaydedilsin?" default name "{name}" '
        f'default location (POSIX file "{d}"))',
    ])


def run_analyze(path: str):
    STATE.cancel_flag.clear()
    STATE.set_job(kind="analyze", running=True, stage="Ses okunuyor", progress=0.0, eta=None,
                  error=None, done=False, result=None)
    t0 = time.monotonic()

    def prog(stage, r):
        # ses çıkarma ~%60, VAD ~%40 süre alır
        p = 0.6 * r if stage == "audio" else 0.6 + 0.4 * r
        name = "Ses okunuyor" if stage == "audio" else "Konuşmalar algılanıyor"
        el = time.monotonic() - t0
        eta = (el / p - el) if p > 0.03 else None
        STATE.set_job(stage=name, progress=p, eta=eta)

    try:
        a = analyze(path, progress=prog, cancel=STATE.cancel_flag.is_set)
        STATE.analysis = a
        STATE.set_job(running=False, done=True, progress=1.0, stage="Analiz tamam",
                      result={"info": a.info.to_dict()})
    except InterruptedError:
        STATE.set_job(running=False, error="İptal edildi.")
    except Exception as exc:
        traceback.print_exc()
        STATE.set_job(running=False, error=str(exc))


def run_render(settings: Settings, output: str, jobs: int | None):
    a = STATE.analysis
    STATE.cancel_flag.clear()
    STATE.set_job(kind="render", running=True, stage="Video oluşturuluyor", progress=0.0, eta=None,
                  error=None, done=False, result=None)
    try:
        segs = compute_segments(a.vad, a.db, a.hop, a.info.duration, settings, a.info.fps_float)

        def prog(p, eta):
            STATE.set_job(progress=p, eta=eta,
                          stage="Birleştiriliyor" if p >= 0.97 else "Video oluşturuluyor")

        r = Renderer(a.info, segs, output, jobs=jobs, progress=prog,
                     log=lambda m: print(m, flush=True))
        STATE.renderer = r
        if STATE.cancel_flag.is_set():
            raise Cancelled()
        t0 = time.monotonic()
        r.run()
        STATE.set_job(running=False, done=True, progress=1.0, stage="Bitti",
                      result={"output": output, "seconds": time.monotonic() - t0,
                              "encoder": r.encoder.name})
    except Cancelled:
        STATE.set_job(running=False, error="İptal edildi.")
    except Exception as exc:
        traceback.print_exc()
        STATE.set_job(running=False, error=str(exc))
    finally:
        STATE.renderer = None


class Handler(BaseHTTPRequestHandler):
    server_version = "VideoCutter"

    def log_message(self, fmt, *args):  # sessiz
        pass

    # ---- yardımcılar
    def _json(self, obj, status=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        try:
            return json.loads(self.rfile.read(n))
        except json.JSONDecodeError:
            return {}

    def _check_origin(self) -> bool:
        # Başka sitelerin bu yerel sunucuya istek atmasını engelle
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if not re.fullmatch(r"(127\.0\.0\.1|localhost):\d+", host):
            return False
        return origin is None or origin == f"http://{host}"

    # ---- GET
    def do_GET(self):
        if not self._check_origin():
            return self._json({"error": "forbidden"}, 403)
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            return self._file(STATIC / "index.html", "text/html; charset=utf-8")
        if path == "/api/state":
            a = STATE.analysis
            return self._json({
                "version": __version__,
                "is_mac": IS_MAC,
                "job": STATE.job_snapshot(),
                "info": a.info.to_dict() if a else None,
                "defaults": Settings().to_dict(),
            })
        if path == "/api/analysis":
            a = STATE.analysis
            if not a:
                return self._json({"error": "Önce analiz yapın."}, 400)
            q = np.clip((a.db + 80.0) / 80.0 * 255.0, 0, 255).astype(np.uint8)
            enc = pick_encoder(a.info)
            return self._json({
                "info": a.info.to_dict(),
                "hop": a.hop,
                "db_u8": base64.b64encode(q.tobytes()).decode(),
                "overview": waveform(a.db, 2000),
                "default_output": default_output_path(a.info.path),
                "encoder": enc.name,
                "default_jobs": default_jobs(enc),
            })
        if path == "/media":
            return self._media()
        self._json({"error": "not found"}, 404)

    def _file(self, p: Path, ctype: str):
        data = p.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _media(self):
        """Önizleme için videoyu parça parça (Range) sunar."""
        a = STATE.analysis
        if not a:
            return self._json({"error": "yok"}, 404)
        p = a.info.path
        size = os.path.getsize(p)
        ctype = mimetypes.guess_type(p)[0] or "video/mp4"
        if ctype == "video/quicktime" and not IS_MAC:
            ctype = "video/mp4"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        status = 200
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    if m.group(2):
                        end = min(size - 1, int(m.group(2)))
                elif m.group(2):
                    start = max(0, size - int(m.group(2)))
                status = 206
        if start > end or start >= size:
            self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return
        length = end - start + 1
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        try:
            with open(p, "rb") as fh:
                fh.seek(start)
                left = length
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # ---- POST
    def do_POST(self):
        if not self._check_origin():
            return self._json({"error": "forbidden"}, 403)
        path = self.path.split("?", 1)[0]
        body = self._body()
        busy = STATE.job_snapshot().get("running")

        if path == "/api/pick":
            if not IS_MAC:
                return self._json({"error": "Dosya penceresi sadece macOS'ta var; yolu elle yazın."}, 400)
            return self._json({"path": pick_file()})

        if path == "/api/pick_save":
            if not IS_MAC:
                return self._json({"error": "Sadece macOS"}, 400)
            return self._json({"path": pick_save(body.get("default") or "")})

        if path == "/api/analyze":
            if busy:
                return self._json({"error": "Şu an başka bir işlem sürüyor."}, 409)
            p = (body.get("path") or "").strip().strip("'\"")
            p = os.path.expanduser(p)
            if not os.path.isfile(p):
                return self._json({"error": f"Dosya bulunamadı: {p}"}, 400)
            STATE.analysis = None
            threading.Thread(target=run_analyze, args=(p,), daemon=True).start()
            return self._json({"ok": True})

        if path == "/api/segments":
            a = STATE.analysis
            if not a:
                return self._json({"error": "Önce analiz yapın."}, 400)
            s = Settings.from_dict(body.get("settings"))
            segs = compute_segments(a.vad, a.db, a.hop, a.info.duration, s, a.info.fps_float)
            return self._json({"segments": segs, "stats": summarize(segs, a.info.duration)})

        if path == "/api/render":
            if busy:
                return self._json({"error": "Şu an başka bir işlem sürüyor."}, 409)
            a = STATE.analysis
            if not a:
                return self._json({"error": "Önce analiz yapın."}, 400)
            out = os.path.expanduser((body.get("output") or "").strip()) or default_output_path(a.info.path)
            if not os.path.splitext(out)[1]:
                out += ".mp4"
            if os.path.abspath(out) == os.path.abspath(a.info.path):
                return self._json({"error": "Çıktı, orijinal videonun üzerine yazılamaz."}, 400)
            if not os.path.isdir(os.path.dirname(os.path.abspath(out))):
                return self._json({"error": "Kayıt klasörü bulunamadı."}, 400)
            jobs = body.get("jobs")
            jobs = int(jobs) if jobs else None
            s = Settings.from_dict(body.get("settings"))
            threading.Thread(target=run_render, args=(s, out, jobs), daemon=True).start()
            return self._json({"ok": True, "output": out})

        if path == "/api/ping":
            STATE.last_ping = time.monotonic()
            return self._json({"ok": True})

        if path == "/api/quit":
            if busy and not body.get("force"):
                return self._json({"error": "Şu an bir işlem sürüyor. Önce iptal edin."}, 409)
            self._json({"ok": True})
            threading.Thread(target=shutdown, daemon=True).start()
            return

        if path == "/api/cancel":
            STATE.cancel_flag.set()
            r = STATE.renderer
            if r:
                r.cancel()
            return self._json({"ok": True})

        if path == "/api/reveal":
            p = body.get("path") or ""
            if IS_MAC and os.path.exists(p):
                subprocess.Popen(["open", "-R", p])
            return self._json({"ok": True})

        self._json({"error": "not found"}, 404)


def _free_port(preferred: int) -> int:
    for port in [preferred] + list(range(preferred + 1, preferred + 50)):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return 0


def shutdown():
    STATE.cancel_flag.set()
    if STATE.renderer:
        STATE.renderer.cancel()
    if STATE.httpd:
        STATE.httpd.shutdown()


def _idle_watchdog(timeout: float):
    """Tarayıcı sekmesi kapandıktan bir süre sonra (ve iş yoksa) programı kapat."""
    while True:
        time.sleep(10)
        idle = time.monotonic() - STATE.last_ping
        if idle > timeout and not STATE.job_snapshot().get("running"):
            print(f"{int(idle)} sn boyunca arayüz açık değildi, kapanıyor.", flush=True)
            shutdown()
            return


def serve(port: int = 8765, open_browser: bool = True, auto_exit: float = 0,
          port_file: str | None = None):
    port = _free_port(port)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    STATE.httpd = httpd
    real_port = httpd.server_address[1]
    url = f"http://127.0.0.1:{real_port}/"
    print("\n  Video Boşluk Kesici çalışıyor:", url)
    print("  Kapatmak için bu pencereyi kapatın (veya Ctrl+C).\n", flush=True)
    if port_file:
        tmp = port_file + ".tmp"
        with open(tmp, "w") as fh:
            fh.write(str(real_port))
        os.replace(tmp, port_file)
    if auto_exit > 0:
        STATE.last_ping = time.monotonic() + 120  # ilk açılışta tarayıcıya zaman tanı
        threading.Thread(target=_idle_watchdog, args=(auto_exit,), daemon=True).start()
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        STATE.cancel_flag.set()
        if STATE.renderer:
            STATE.renderer.cancel()
        httpd.server_close()
        if port_file:
            try:
                if open(port_file).read().strip() == str(real_port):
                    os.remove(port_file)
            except OSError:
                pass
