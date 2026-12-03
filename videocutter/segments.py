"""Analiz sonucundan "tutulacak" video parçalarını hesaplar."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields

import numpy as np


@dataclass
class Settings:
    # "vad": yapay zekâ ile konuşma algılama (önerilen, klavye sesine dayanıklı)
    # "energy": ses seviyesine göre (CapCut'ta dalga formuna bakmak gibi)
    mode: str = "vad"
    # VAD: 0..1, yüksek = daha kısık konuşmaları da yakalar
    sensitivity: float = 0.55
    # energy: arka plan gürültüsünün kaç dB üstü konuşma sayılır
    energy_margin_db: float = 10.0
    # Konuşma başlamadan önce bırakılan pay (sn)
    pad_before: float = 0.15
    # Konuşma bittikten sonra bırakılan pay (sn) – "tam bittiği yerden kesmeme" payı
    pad_after: float = 0.35
    # Bundan kısa boşluklar kesilmez (sn)
    min_silence: float = 0.6
    # Bundan kısa ses parçaları konuşma sayılmaz – klavye tıkırtısı vb. (sn)
    min_speech: float = 0.25

    @classmethod
    def from_dict(cls, d: dict | None) -> "Settings":
        d = d or {}
        kw = {}
        for f in fields(cls):
            if f.name in d and d[f.name] is not None:
                kw[f.name] = type(f.default)(d[f.name])
        s = cls(**kw)
        s.mode = s.mode if s.mode in ("vad", "energy") else "vad"
        s.sensitivity = min(0.95, max(0.05, s.sensitivity))
        for name in ("pad_before", "pad_after", "min_silence", "min_speech"):
            setattr(s, name, max(0.0, getattr(s, name)))
        return s

    def to_dict(self) -> dict:
        return asdict(self)


def _runs(mask: np.ndarray) -> list[tuple[int, int]]:
    """True olan ardışık dilimlerin [başlangıç, bitiş) indeksleri."""
    if len(mask) == 0:
        return []
    m = np.concatenate([[False], mask.astype(bool), [False]])
    d = np.diff(m.astype(np.int8))
    starts = np.flatnonzero(d == 1)
    ends = np.flatnonzero(d == -1)
    return list(zip(starts.tolist(), ends.tolist()))


def _hysteresis(prob: np.ndarray, on: float, off: float) -> np.ndarray:
    """Silero'nun önerdiği gibi: 'on' üstünde konuşma başlar, 'off' altına inince biter."""
    n = len(prob)
    if n == 0:
        return np.zeros(0, dtype=bool)
    # Her dilim için karar: 1 = konuşma başlat, 0 = bitir, -1 = arada (önceki durumu koru)
    dec = np.full(n, -1, dtype=np.int8)
    dec[prob < off] = 0
    dec[prob >= on] = 1
    idx = np.where(dec >= 0, np.arange(n), -1)
    last = np.maximum.accumulate(idx)
    return np.where(last >= 0, dec[np.maximum(last, 0)] == 1, False)


def _noise_floor(db: np.ndarray, hop: float, window_sec: float = 30.0) -> np.ndarray:
    """Her an için yerel arka plan gürültüsü seviyesi (kayan pencerede alt %10)."""
    n = len(db)
    if n == 0:
        return db
    block = max(1, int(round(5.0 / hop)))  # 5 sn'lik bloklar
    nb = -(-n // block)
    padded = np.full(nb * block, np.nan, dtype=np.float32)
    padded[:n] = db
    blocks = np.nanpercentile(padded.reshape(nb, block), 10, axis=1)
    k = max(1, int(round(window_sec / 5.0)))
    # komşu blokların en düşüğü -> konuşma yoğun bölümlerde tabanı yanlış yükseltmesin
    sm = np.array([np.min(blocks[max(0, i - k // 2): i + k // 2 + 1]) for i in range(nb)])
    floor = np.repeat(sm, block)[:n]
    return floor.astype(np.float32)


def speech_mask(vad: np.ndarray, db: np.ndarray, hop: float, s: Settings) -> np.ndarray:
    if s.mode == "energy":
        floor = _noise_floor(db, hop)
        # çok sessiz kayıtlarda tabanı -70 dB ile sınırla
        thr = np.maximum(floor, -70.0) + s.energy_margin_db
        return db > thr
    on = 1.0 - s.sensitivity
    off = max(0.01, on - 0.15)
    return _hysteresis(vad, on, off)


def compute_segments(vad: np.ndarray, db: np.ndarray, hop: float, duration: float,
                     s: Settings, fps: float | None = None) -> list[tuple[float, float]]:
    """Tutulacak parçaları (saniye cinsinden) döndürür."""
    mask = speech_mask(vad, db, hop, s)
    runs = _runs(mask)
    # 1) Yalnız başına duran kısa ses patlamalarını at (klavye, tık, öksürük...).
    #    Gerçek konuşmanın yakınındaki kısa sesler ("Evet," gibi tek kelimeler) korunur.
    min_len = s.min_speech / hop
    max_gap = s.min_silence / hop
    long_runs = [(a, b) for a, b in runs if (b - a) >= min_len]
    if not long_runs:
        return []
    l_starts = np.array([a for a, _ in long_runs])
    l_ends = np.array([b for _, b in long_runs])
    kept = []
    for a, b in runs:
        if (b - a) >= min_len:
            kept.append((a, b))
            continue
        j = int(np.searchsorted(l_starts, a))  # sonraki uzun parça
        gap_next = l_starts[j] - b if j < len(l_starts) else np.inf
        gap_prev = a - l_ends[j - 1] if j > 0 else np.inf
        if min(gap_next, gap_prev) < max_gap:
            kept.append((a, b))
    runs = kept
    # 2) Kısa boşlukları birleştir (konuşma doğal aksın)
    merged = [list(runs[0])]
    for a, b in runs[1:]:
        if a - merged[-1][1] < max_gap:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    # 3) Pay ekle, saniyeye çevir, kare sınırlarına hizala, çakışanları birleştir
    out: list[list[float]] = []
    for a, b in merged:
        st = max(0.0, a * hop - s.pad_before)
        en = min(duration, b * hop + s.pad_after)
        if fps:
            st = math.floor(st * fps + 1e-6) / fps
            en = min(duration, math.ceil(en * fps - 1e-6) / fps)
        if en - st <= 0:
            continue
        if out and st <= out[-1][1] + 1e-6:
            out[-1][1] = max(out[-1][1], en)
        else:
            out.append([st, en])
    return [(round(a, 6), round(b, 6)) for a, b in out]


def summarize(segments: list[tuple[float, float]], duration: float) -> dict:
    kept = sum(b - a for a, b in segments)
    return {
        "original": duration,
        "kept": kept,
        "removed": max(0.0, duration - kept),
        "removed_pct": (100.0 * (duration - kept) / duration) if duration else 0.0,
        "segments": len(segments),
        "cuts": max(0, len(segments) - 1) + (1 if segments and segments[0][0] > 0 else 0)
        + (1 if segments and segments[-1][1] < duration - 1e-3 else 0),
    }


def waveform(db: np.ndarray, points: int = 3000, floor_db: float = -60.0) -> list[float]:
    """Arayüzde çizmek için küçültülmüş dalga formu (0..1)."""
    if len(db) == 0:
        return []
    points = min(points, len(db))
    edges = np.linspace(0, len(db), points + 1).astype(int)
    peak = np.maximum.reduceat(db, edges[:-1])
    v = np.clip((peak - floor_db) / -floor_db, 0, 1)
    return [round(float(x), 3) for x in v]
