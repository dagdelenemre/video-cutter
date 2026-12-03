"""Sesi analiz eder: her 32 ms'lik dilim için konuşma olasılığı (Silero VAD) ve ses seviyesi.

Analiz sonucu önbelleğe yazılır; ayarlar değiştirildiğinde video tekrar
analiz edilmez, sadece kesim noktaları yeniden hesaplanır (anında).
"""

from __future__ import annotations

import hashlib
import os
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .ffmpeg_utils import ANALYSIS_SR, MediaInfo, extract_audio, probe

FRAME = 512  # Silero VAD 16 kHz için 512 örnek = 32 ms
HOP_SEC = FRAME / ANALYSIS_SR
CONTEXT = 64
MODEL_PATH = Path(__file__).parent / "models" / "silero_vad.onnx"
CACHE_VERSION = 2


@dataclass
class Analysis:
    info: MediaInfo
    vad: np.ndarray  # float32, dilim başına konuşma olasılığı (0..1)
    db: np.ndarray  # float32, dilim başına ses seviyesi (dBFS, normalize edilmiş ses)
    hop: float = HOP_SEC

    @property
    def n_frames(self) -> int:
        return len(self.vad)


def cache_dir() -> Path:
    base = os.environ.get("VIDEOCUTTER_CACHE")
    if base:
        p = Path(base)
    elif os.uname().sysname == "Darwin":
        p = Path.home() / "Library" / "Caches" / "video-cutter"
    else:
        p = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "video-cutter"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _cache_key(path: str, normalize: bool) -> str:
    st = os.stat(path)
    raw = f"{CACHE_VERSION}|{os.path.abspath(path)}|{st.st_size}|{int(st.st_mtime)}|{normalize}"
    return hashlib.sha1(raw.encode()).hexdigest()[:20]


class SileroVAD:
    def __init__(self, threads: int | None = None):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = threads or max(1, min(4, os.cpu_count() or 1))
        opts.log_severity_level = 3
        self.sess = ort.InferenceSession(
            str(MODEL_PATH), sess_options=opts, providers=["CPUExecutionProvider"]
        )

    def run(self, audio: np.ndarray, progress=None, cancel=None, streams: int = 64,
            warmup_frames: int = 32) -> np.ndarray:
        """Tüm ses için dilim başına konuşma olasılığı döndürür.

        Hız için ses `streams` parçaya bölünür ve parçalar tek seferde (batch)
        modele verilir. Her parça, bir öncekinin son ~1 saniyesiyle başlar
        (ısınma) ki parça sınırlarında doğruluk düşmesin.
        """
        n = len(audio) // FRAME
        if n == 0:
            return np.zeros(0, dtype=np.float32)
        frames = audio[: n * FRAME].reshape(n, FRAME)
        streams = max(1, min(streams, n // 64 or 1))
        per = -(-n // streams)  # tavan bölme
        total_steps = per + warmup_frames
        # her akış için dilim indeksleri (ısınma dahil); sınır dışı => sessizlik
        starts = np.arange(streams) * per - warmup_frames
        sr = np.array(ANALYSIS_SR, dtype=np.int64)
        state = np.zeros((2, streams, 128), dtype=np.float32)
        context = np.zeros((streams, CONTEXT), dtype=np.float32)
        out = np.zeros((streams, total_steps), dtype=np.float32)
        zero = np.zeros(FRAME, dtype=np.int16)
        scale = np.float32(1.0 / 32768.0)
        last_report = 0.0
        for t in range(total_steps):
            idx = starts + t
            valid = (idx >= 0) & (idx < n)
            batch = np.where(valid[:, None], frames[np.clip(idx, 0, n - 1)], zero).astype(np.float32) * scale
            x = np.concatenate([context, batch], axis=1)
            prob, state = self.sess.run(None, {"input": x, "state": state, "sr": sr})
            out[:, t] = prob[:, 0]
            context = x[:, -CONTEXT:]
            if progress or cancel:
                now = time.monotonic()
                if now - last_report > 0.2:
                    last_report = now
                    if cancel and cancel():
                        raise InterruptedError("İptal edildi")
                    if progress:
                        progress(t / total_steps)
        result = out[:, warmup_frames:].reshape(-1)[:n]
        return result.astype(np.float32)


def frame_db(audio: np.ndarray) -> np.ndarray:
    n = len(audio) // FRAME
    if n == 0:
        return np.zeros(0, dtype=np.float32)
    frames = audio[: n * FRAME].reshape(n, FRAME)
    out = np.empty(n, dtype=np.float32)
    step = 20000  # bellek dostu: ~10 dk'lık parçalar
    for i in range(0, n, step):
        x = frames[i: i + step].astype(np.float32) / 32768.0
        out[i: i + step] = 20 * np.log10(np.sqrt(np.mean(x * x, axis=1) + 1e-12))
    return out


def analyze(path: str, normalize: bool = True, progress=None, cancel=None,
            use_cache: bool = True) -> Analysis:
    """progress(aşama, oran) şeklinde çağrılır. aşama: 'audio' | 'vad'."""
    info = probe(path)
    if not info.has_audio:
        raise RuntimeError("Bu videoda ses yok, kesilecek boşluk bulunamaz.")
    cfile = cache_dir() / f"{_cache_key(path, normalize)}.npz"
    if use_cache and cfile.exists():
        try:
            d = np.load(cfile)
            return Analysis(info, d["vad"], d["db"])
        except Exception:
            pass

    def p_audio(sec):
        if progress and info.duration:
            progress("audio", min(1.0, sec / info.duration))

    audio = extract_audio(path, normalize=normalize, progress=p_audio, cancel=cancel)
    db = frame_db(audio)
    vad = SileroVAD().run(audio, progress=(lambda r: progress("vad", r)) if progress else None,
                          cancel=cancel)
    m = min(len(vad), len(db))
    vad, db = vad[:m], db[:m]
    if use_cache:
        tmp = cfile.with_suffix(".tmp.npz")
        np.savez_compressed(tmp, vad=vad, db=db)
        os.replace(tmp, cfile)
    return Analysis(info, vad, db)
