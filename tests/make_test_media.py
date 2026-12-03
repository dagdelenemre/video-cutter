"""Test videosu üretir: yayıncı sesi, kısık telefon sesi, klavye tıkırtısı ve sessizlikler.

Kullanım: python tests/make_test_media.py ÇIKTI_KLASÖRÜ [--minutes N]
Gerçek konuşma için espeak-ng gerekir (yoksa test atlanır).
Ayrıca ground-truth etiketlerini (konuşma aralıkları) JSON olarak yazar.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

import numpy as np

SR = 16000

HOST_LINES = [
    "Merhaba arkadaşlar, bugün yayında yine telefonla birilerini arayacağız.",
    "Evet, şimdi bakalım kim açacak telefonu, biraz bekleyelim.",
    "Alo, merhaba, beni duyabiliyor musunuz?",
    "Tamam tamam, anladım, peki o zaman şöyle yapalım.",
    "Şimdi bir şey yazıyorum, bir saniye.",
    "Peki siz ne düşünüyorsunuz bu konuda?",
    "Çok teşekkür ederim, iyi günler dilerim.",
]
PHONE_LINES = [
    "Alo, efendim, buyrun.",
    "Evet duyuyorum, kimsiniz acaba?",
    "Valla ben bilmiyorum, bir sorayım.",
    "Tamam abi, olur, görüşürüz.",
]


def tts(text: str, voice: str, speed: int, tmpdir: str) -> np.ndarray:
    path = os.path.join(tmpdir, "t.wav")
    subprocess.run(["espeak-ng", "-v", voice, "-s", str(speed), "-w", path, text], check=True,
                   capture_output=True)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", str(SR),
                          "-f", "f32le", "-"], check=True, capture_output=True).stdout
    x = np.frombuffer(raw, dtype=np.float32).copy()
    # espeak başta/sonda sessizlik bırakır; kırp
    nz = np.flatnonzero(np.abs(x) > 0.01)
    if len(nz):
        x = x[nz[0]: nz[-1] + 1]
    return x / (np.max(np.abs(x)) + 1e-9)


def phone_filter(x: np.ndarray) -> np.ndarray:
    """Telefon hattı: 300–3400 Hz bant geçiren (basit FFT filtresi)."""
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    X[(f < 300) | (f > 3400)] = 0
    return np.fft.irfft(X, len(x)).astype(np.float32)


def keyboard(duration: float, rng: np.random.Generator) -> np.ndarray:
    out = np.zeros(int(duration * SR), dtype=np.float32)
    t = 0.05
    while t < duration - 0.05:
        n = int(0.015 * SR)
        click = rng.normal(0, 1, n).astype(np.float32) * np.exp(-np.linspace(0, 6, n)).astype(np.float32)
        i = int(t * SR)
        out[i: i + n] += click * rng.uniform(0.15, 0.3)
        t += rng.uniform(0.08, 0.25)
    return out


def build(out_dir: str, minutes: float = 2.0, seed: int = 1) -> dict:
    if not shutil.which("espeak-ng"):
        raise RuntimeError("espeak-ng gerekli")
    rng = np.random.default_rng(seed)
    os.makedirs(out_dir, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        host = [tts(t, "tr", 165, td) for t in HOST_LINES]
        phone = [phone_filter(tts(t, "tr+f3", 175, td)) for t in PHONE_LINES]
    pieces: list[np.ndarray] = []
    labels: list[dict] = []
    pos = 0.0

    def add(x: np.ndarray, kind: str | None):
        nonlocal pos
        pieces.append(x.astype(np.float32))
        d = len(x) / SR
        if kind:
            labels.append({"start": round(pos, 3), "end": round(pos + d, 3), "kind": kind})
        pos += d

    def silence(sec: float):
        add(np.zeros(int(sec * SR), dtype=np.float32), None)

    total = minutes * 60
    i = 0
    while pos < total:
        r = i % 6
        if r in (0, 2, 4):
            add(host[rng.integers(len(host))] * 0.8, "host")  # ~ -2 dBFS tepe
        elif r == 1:
            add(phone[rng.integers(len(phone))] * 0.08, "phone")  # ~ -22 dB daha kısık
        elif r == 3:
            add(keyboard(rng.uniform(2.0, 4.0), rng), "keyboard")
        else:
            add(phone[rng.integers(len(phone))] * 0.05, "phone")  # daha da kısık
        # boşluk: bazen kısa (kesilmemeli), bazen uzun (kesilmeli)
        silence(float(rng.choice([0.3, 0.5, 1.5, 3.0, 6.0])))
        i += 1
    audio = np.concatenate(pieces)
    audio += rng.normal(0, 0.002, len(audio)).astype(np.float32)  # oda gürültüsü
    audio = np.clip(audio, -1, 1)
    wav = os.path.join(out_dir, "test_audio.f32")
    audio.tofile(wav)
    video = os.path.join(out_dir, "test.mp4")
    dur = len(audio) / SR
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=s=640x360:r=30:d={dur:.3f}",
        "-f", "f32le", "-ar", str(SR), "-ac", "1", "-i", wav,
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "60", "-c:a", "aac", "-ar", "48000",
        "-ac", "2", "-shortest", video,
    ], check=True)
    os.remove(wav)
    meta = {"video": video, "duration": dur, "labels": labels}
    with open(os.path.join(out_dir, "labels.json"), "w") as fh:
        json.dump(meta, fh, indent=1, ensure_ascii=False)
    return meta


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--minutes", type=float, default=2.0)
    a = ap.parse_args()
    m = build(a.out_dir, a.minutes)
    print(f"{m['video']}  ({m['duration']:.1f} sn, {len(m['labels'])} etiket)", file=sys.stderr)
