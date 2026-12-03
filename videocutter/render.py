"""Tutulacak parçalardan yeni videoyu oluşturur.

Hız için parçalar gruplara ayrılır ve gruplar aynı anda (paralel) kodlanır,
en sonunda kayıpsız birleştirilir. Kesimler kare hassasiyetindedir ve ses
örnek hassasiyetinde kesildiği için saatlik videolarda bile ses-görüntü
kayması olmaz.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache

from .ffmpeg_utils import FFmpegError, MediaInfo, ffmpeg_path


@dataclass
class Encoder:
    name: str
    args: list[str]
    hardware: bool


@lru_cache(maxsize=1)
def _available_encoders() -> str:
    r = subprocess.run([ffmpeg_path(), "-hide_banner", "-encoders"], capture_output=True, text=True)
    return r.stdout


def _encoder_works(args: list[str]) -> bool:
    cmd = [ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error",
           "-f", "lavfi", "-i", "color=c=black:s=320x240:r=30:d=0.2",
           *args, "-pix_fmt", "yuv420p", "-f", "null", "-"]
    try:
        return subprocess.run(cmd, capture_output=True, timeout=30).returncode == 0
    except Exception:
        return False


@lru_cache(maxsize=1)
def _videotoolbox_works() -> bool:
    return _encoder_works(["-c:v", "h264_videotoolbox", "-b:v", "2000000", "-allow_sw", "1"])


def _target_bitrate(info: MediaInfo) -> int:
    if info.video_bitrate > 0:
        br = info.video_bitrate
    else:
        br = int(info.width * info.height * info.fps_float * 0.1) or 8_000_000
    return int(min(60_000_000, max(2_000_000, br)))


def pick_encoder(info: MediaInfo, prefer_hw: bool = True) -> Encoder:
    enc = _available_encoders()
    br = _target_bitrate(info)
    if prefer_hw and "h264_videotoolbox" in enc:
        args = ["-c:v", "h264_videotoolbox", "-b:v", str(br), "-maxrate", str(int(br * 1.5)),
                "-bufsize", str(br * 2), "-allow_sw", "1", "-profile:v", "high"]
        if _videotoolbox_works():
            return Encoder("h264_videotoolbox", args, True)
    if "libx264" in enc:
        return Encoder("libx264", ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"], False)
    if "h264_videotoolbox" in enc:
        args = ["-c:v", "h264_videotoolbox", "-b:v", str(br), "-allow_sw", "1"]
        return Encoder("h264_videotoolbox", args, True)
    return Encoder("mpeg4", ["-c:v", "mpeg4", "-q:v", "3"], False)


def default_jobs(encoder: Encoder) -> int:
    cpu = os.cpu_count() or 4
    if encoder.hardware:
        return max(2, min(4, cpu // 2))
    return max(2, min(6, cpu // 3))


def make_groups(segments: list[tuple[float, float]], jobs: int, max_segs: int = 60,
                ) -> list[list[tuple[float, float]]]:
    """Parçaları zaman sırasını koruyarak gruplara böl (paralel iş için)."""
    if not segments:
        return []
    total = sum(b - a for a, b in segments)
    target = max(total / max(1, jobs * 3), 20.0)
    groups: list[list[tuple[float, float]]] = [[]]
    acc = 0.0
    for seg in segments:
        if groups[-1] and (acc >= target or len(groups[-1]) >= max_segs):
            groups.append([])
            acc = 0.0
        groups[-1].append(seg)
        acc += seg[1] - seg[0]
    return groups


def _filter_for_group(group: list[tuple[float, float]], base: float) -> str:
    k = len(group)
    vs = "".join(f"[vs{i}]" for i in range(k))
    as_ = "".join(f"[as{i}]" for i in range(k))
    parts = [f"[0:v:0]split={k}{vs}", f"[0:a:0]asplit={k}{as_}"]
    cat = []
    for i, (a, b) in enumerate(group):
        s, e = a - base, b - base
        parts.append(f"[vs{i}]trim=start={s:.6f}:end={e:.6f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(f"[as{i}]atrim=start={s:.6f}:end={e:.6f},asetpts=PTS-STARTPTS[a{i}]")
        cat.append(f"[v{i}][a{i}]")
    parts.append(f"{''.join(cat)}concat=n={k}:v=1:a=1[v][a]")
    return ";".join(parts)


class Cancelled(Exception):
    pass


class Renderer:
    def __init__(self, info: MediaInfo, segments: list[tuple[float, float]], output: str,
                 jobs: int | None = None, encoder: Encoder | None = None,
                 progress=None, log=None):
        if not info.has_video:
            raise FFmpegError("Bu dosyada görüntü yok.")
        if not segments:
            raise FFmpegError("Tutulacak konuşma bulunamadı – ayarları kontrol edin.")
        self.info = info
        self.segments = segments
        self.output = output
        self.encoder = encoder or pick_encoder(info)
        self.jobs = jobs or default_jobs(self.encoder)
        self.progress = progress
        self.log = log or (lambda msg: None)
        self._procs: set[subprocess.Popen] = set()
        self._lock = threading.Lock()
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()
        with self._lock:
            for p in list(self._procs):
                try:
                    p.kill()
                except Exception:
                    pass

    def _run(self, cmd: list[str], on_time=None) -> None:
        if self._cancel.is_set():
            raise Cancelled()
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             stdin=subprocess.DEVNULL)
        with self._lock:
            self._procs.add(p)
        err_lines: list[str] = []
        t = threading.Thread(target=lambda: err_lines.extend(p.stderr), daemon=True)
        t.start()
        try:
            for line in p.stdout:
                if on_time and line.startswith("out_time_us="):
                    try:
                        on_time(max(0, int(line.split("=", 1)[1])) / 1e6)
                    except ValueError:
                        pass
            p.wait()
            t.join(timeout=5)
        finally:
            with self._lock:
                self._procs.discard(p)
        if self._cancel.is_set():
            raise Cancelled()
        if p.returncode != 0:
            raise FFmpegError("ffmpeg hatası:\n" + "".join(err_lines)[-1500:])

    def run(self) -> str:
        ff = ffmpeg_path()
        out_dir = os.path.dirname(os.path.abspath(self.output)) or "."
        tmp = tempfile.mkdtemp(prefix=".videocutter_", dir=out_dir)
        groups = make_groups(self.segments, self.jobs)
        total = sum(b - a for a, b in self.segments)
        done = [0.0] * len(groups)
        started = time.monotonic()
        self.log(f"Kodlayıcı: {self.encoder.name}, paralel iş: {self.jobs}, grup: {len(groups)}")

        def report():
            if self.progress:
                frac = min(1.0, sum(done) / total) if total else 0.0
                el = time.monotonic() - started
                eta = (el / frac - el) if frac > 0.02 else None
                self.progress(frac * 0.97, eta)

        threads_per_job = max(1, (os.cpu_count() or 4) // self.jobs)

        def encode(i: int) -> str:
            g = groups[i]
            base = g[0][0]
            span = g[-1][1] - base
            gdur = sum(b - a for a, b in g)
            out = os.path.join(tmp, f"part_{i:05d}.mkv")
            cmd = [ff, "-nostdin", "-hide_banner", "-loglevel", "error", "-nostats",
                   "-progress", "pipe:1",
                   "-ss", f"{base:.6f}", "-t", f"{span + 1.0:.6f}", "-i", self.info.path,
                   "-filter_complex", _filter_for_group(g, base),
                   "-map", "[v]", "-map", "[a]",
                   *self.encoder.args,
                   "-threads", str(threads_per_job),
                   "-pix_fmt", "yuv420p", "-r", f"{self.info.fps.numerator}/{self.info.fps.denominator}",
                   "-c:a", "pcm_s16le", "-ar", "48000",
                   out]

            def on_time(t):
                done[i] = min(gdur, t)
                report()

            self._run(cmd, on_time)
            done[i] = gdur
            report()
            return out

        try:
            with ThreadPoolExecutor(max_workers=self.jobs) as ex:
                futures = [ex.submit(encode, i) for i in range(len(groups))]
                parts = []
                try:
                    for f in futures:
                        parts.append(f.result())
                except BaseException:
                    self.cancel()  # bir grup hata verirse diğerlerini de durdur
                    raise
            self.log("Parçalar birleştiriliyor...")
            list_file = os.path.join(tmp, "list.txt")
            with open(list_file, "w", encoding="utf-8") as fh:
                for p in parts:
                    fh.write("file '" + p.replace("'", "'\\''") + "'\n")
            ext = os.path.splitext(self.output)[1].lower()
            extra = ["-movflags", "+faststart"] if ext in (".mp4", ".mov", ".m4v") else []
            tmp_out = os.path.join(tmp, "final" + (ext or ".mp4"))
            cmd = [ff, "-nostdin", "-hide_banner", "-loglevel", "error", "-nostats",
                   "-progress", "pipe:1", "-f", "concat", "-safe", "0", "-i", list_file,
                   "-map", "0:v", "-map", "0:a", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                   *extra, tmp_out]

            def on_concat(t):
                if self.progress and total:
                    self.progress(0.97 + 0.03 * min(1.0, t / total), None)

            self._run(cmd, on_concat)
            shutil.move(tmp_out, self.output)
            if self.progress:
                self.progress(1.0, 0)
            return self.output
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def default_output_path(input_path: str, suffix: str = "_kesilmis") -> str:
    base, _ = os.path.splitext(input_path)
    out = f"{base}{suffix}.mp4"
    n = 2
    while os.path.exists(out):
        out = f"{base}{suffix}_{n}.mp4"
        n += 1
    return out
