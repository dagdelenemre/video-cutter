"""ffmpeg bulma, video bilgisi okuma ve ses çıkarma."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache

import numpy as np


class FFmpegError(RuntimeError):
    pass


@lru_cache(maxsize=1)
def ffmpeg_path() -> str:
    """Sistemdeki ffmpeg'i, yoksa imageio-ffmpeg ile gelen hazır ffmpeg'i kullan."""
    env = os.environ.get("VIDEOCUTTER_FFMPEG")
    if env:
        return env
    found = shutil.which("ffmpeg")
    if found:
        return found
    for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if os.path.exists(p):
            return p
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # pragma: no cover
        raise FFmpegError(
            "ffmpeg bulunamadı. 'pip install imageio-ffmpeg' veya 'brew install ffmpeg' ile kurun."
        ) from exc


@lru_cache(maxsize=1)
def ffprobe_path() -> str | None:
    if os.environ.get("VIDEOCUTTER_NO_FFPROBE"):
        return None
    ff = ffmpeg_path()
    sibling = os.path.join(os.path.dirname(ff), "ffprobe")
    if os.path.exists(sibling):
        return sibling
    return shutil.which("ffprobe")


@dataclass
class MediaInfo:
    path: str
    duration: float
    fps: Fraction
    has_video: bool
    has_audio: bool
    width: int = 0
    height: int = 0
    video_bitrate: int = 0  # bit/s, bilinmiyorsa 0
    video_codec: str = ""

    @property
    def fps_float(self) -> float:
        return float(self.fps)

    def to_dict(self) -> dict:
        return {
            "path": self.path,
            "duration": self.duration,
            "fps": self.fps_float,
            "fps_fraction": f"{self.fps.numerator}/{self.fps.denominator}",
            "has_video": self.has_video,
            "has_audio": self.has_audio,
            "width": self.width,
            "height": self.height,
            "video_bitrate": self.video_bitrate,
            "video_codec": self.video_codec,
        }


def _parse_rate(s: str | None) -> Fraction | None:
    if not s or s in ("0/0", "0"):
        return None
    try:
        f = Fraction(s)
    except (ValueError, ZeroDivisionError):
        return None
    return f if f > 0 else None


def probe(path: str) -> MediaInfo:
    if not os.path.isfile(path):
        raise FFmpegError(f"Dosya bulunamadı: {path}")
    fp = ffprobe_path()
    if fp:
        return _probe_ffprobe(fp, path)
    return _probe_ffmpeg(path)


def _probe_ffprobe(fp: str, path: str) -> MediaInfo:
    cmd = [fp, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", path]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise FFmpegError(f"Video okunamadı: {r.stderr.strip()[-500:]}")
    data = json.loads(r.stdout)
    fmt = data.get("format", {})
    duration = float(fmt.get("duration") or 0)
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    a = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    fps = Fraction(30)
    width = height = bitrate = 0
    codec = ""
    if v:
        fps = (_parse_rate(v.get("avg_frame_rate")) or _parse_rate(v.get("r_frame_rate")) or Fraction(30))
        fps = fps.limit_denominator(1001)
        width = int(v.get("width") or 0)
        height = int(v.get("height") or 0)
        bitrate = int(v.get("bit_rate") or 0)
        codec = v.get("codec_name", "")
        if not duration:
            duration = float(v.get("duration") or 0)
    if not bitrate:
        total = int(fmt.get("bit_rate") or 0)
        bitrate = max(0, total - 192_000) if total else 0
    return MediaInfo(path, duration, fps, v is not None, a is not None, width, height, bitrate, codec)


def _probe_ffmpeg(path: str) -> MediaInfo:
    """ffprobe yoksa `ffmpeg -i` çıktısını ayrıştır."""
    r = subprocess.run([ffmpeg_path(), "-hide_banner", "-i", path], capture_output=True, text=True)
    err = r.stderr
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
    if not m:
        raise FFmpegError(f"Video okunamadı: {err.strip()[-500:]}")
    duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    total_br = 0
    m = re.search(r"bitrate:\s*(\d+)\s*kb/s", err)
    if m:
        total_br = int(m.group(1)) * 1000
    vline = next((ln for ln in err.splitlines() if "Video:" in ln and "attached pic" not in ln), None)
    aline = next((ln for ln in err.splitlines() if "Audio:" in ln), None)
    fps = Fraction(30)
    width = height = bitrate = 0
    codec = ""
    if vline:
        m = re.search(r"Video:\s*(\w+)", vline)
        codec = m.group(1) if m else ""
        m = re.search(r"(\d{2,5})x(\d{2,5})", vline)
        if m:
            width, height = int(m.group(1)), int(m.group(2))
        m = re.search(r"([\d.]+)\s*fps", vline) or re.search(r"([\d.]+)\s*tbr", vline)
        if m:
            fps = Fraction(m.group(1)).limit_denominator(1001)
            # 29.97 -> 30000/1001 gibi
            for num, den in ((24000, 1001), (30000, 1001), (60000, 1001)):
                if abs(float(fps) - num / den) < 0.01:
                    fps = Fraction(num, den)
        m = re.search(r"(\d+)\s*kb/s", vline)
        if m:
            bitrate = int(m.group(1)) * 1000
    if not bitrate and total_br:
        bitrate = max(0, total_br - 192_000)
    return MediaInfo(path, duration, fps, vline is not None, aline is not None, width, height, bitrate, codec)


ANALYSIS_SR = 16000


def extract_audio(path: str, normalize: bool = True, progress=None, cancel=None) -> np.ndarray:
    """Videonun sesini 16 kHz mono int16 olarak çıkarır.

    normalize=True: ffmpeg'in dynaudnorm filtresiyle kısık yerler yükseltilir
    (CapCut'ta sesi sonuna kadar açmanın karşılığı). Böylece telefondaki
    kişinin kısık sesi de konuşma olarak algılanır.
    """
    af = ["aresample=16000"]
    if normalize:
        af.append("dynaudnorm=f=250:g=15:p=0.9:m=30")
    cmd = [
        ffmpeg_path(), "-nostdin", "-hide_banner", "-loglevel", "error",
        "-i", path, "-vn", "-sn", "-dn", "-map", "0:a:0",
        "-ac", "1", "-af", ",".join(af), "-ar", str(ANALYSIS_SR),
        "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    chunks: list[bytes] = []
    got = 0
    chunk_size = ANALYSIS_SR * 2 * 10  # 10 saniyelik parçalar
    try:
        while True:
            if cancel is not None and cancel():
                proc.kill()
                raise InterruptedError("İptal edildi")
            buf = proc.stdout.read(chunk_size)
            if not buf:
                break
            chunks.append(buf)
            got += len(buf)
            if progress:
                progress(got / (ANALYSIS_SR * 2))
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode(errors="replace")
        proc.stderr.close()
        proc.wait()
    if proc.returncode not in (0, None) and not chunks:
        raise FFmpegError(f"Ses çıkarılamadı: {err.strip()[-500:]}")
    data = b"".join(chunks)
    if len(data) % 2:
        data = data[:-1]
    return np.frombuffer(data, dtype=np.int16)
