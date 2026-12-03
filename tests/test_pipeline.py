"""Uçtan uca testler. Çalıştırma: python -m pytest tests -q"""

from __future__ import annotations

import json
import os
import shutil
import subprocess

import numpy as np
import pytest

from videocutter.analyze import analyze
from videocutter.ffmpeg_utils import probe
from videocutter.render import Renderer, make_groups, pick_encoder
from videocutter.segments import Settings, _hysteresis, compute_segments, summarize

HAS_TTS = shutil.which("espeak-ng") is not None


def overlap(a0, a1, segs):
    return sum(max(0.0, min(a1, b) - max(a0, a)) for a, b in segs)


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    if not HAS_TTS:
        pytest.skip("espeak-ng yok")
    from tests.make_test_media import build

    d = tmp_path_factory.mktemp("media")
    return build(str(d), minutes=2.0)


@pytest.fixture(scope="session")
def analysis(media, tmp_path_factory):
    os.environ["VIDEOCUTTER_CACHE"] = str(tmp_path_factory.mktemp("cache"))
    return analyze(media["video"])


def test_hysteresis():
    p = np.array([0.1, 0.6, 0.4, 0.4, 0.2, 0.4, 0.7, 0.1])
    out = _hysteresis(p, 0.5, 0.35)
    assert out.tolist() == [False, True, True, True, False, False, True, False]


def test_speech_kept_keyboard_removed(media, analysis):
    s = Settings()
    segs = compute_segments(analysis.vad, analysis.db, analysis.hop, analysis.info.duration, s,
                            analysis.info.fps_float)
    for lab in media["labels"]:
        dur = lab["end"] - lab["start"]
        cov = overlap(lab["start"], lab["end"], segs) / dur
        if lab["kind"] in ("host", "phone"):
            assert cov > 0.98, f"konuşma kesildi: {lab} kapsama={cov:.2f}"
        else:
            assert cov < 0.2, f"klavye tutuldu: {lab} kapsama={cov:.2f}"
    st = summarize(segs, analysis.info.duration)
    assert 10 < st["removed_pct"] < 70


def test_padding_and_min_silence(media, analysis):
    base = Settings(pad_before=0.0, pad_after=0.0, min_silence=0.0)
    padded = Settings(pad_before=0.3, pad_after=0.6, min_silence=0.0)
    a = compute_segments(analysis.vad, analysis.db, analysis.hop, analysis.info.duration, base)
    b = compute_segments(analysis.vad, analysis.db, analysis.hop, analysis.info.duration, padded)
    ka = sum(e - s for s, e in a)
    kb = sum(e - s for s, e in b)
    assert kb > ka
    # 2 sn altı boşluklar kesilmesin => tüm boşluklar >= 2 sn olmalı
    c = compute_segments(analysis.vad, analysis.db, analysis.hop, analysis.info.duration,
                         Settings(min_silence=2.0, pad_before=0, pad_after=0))
    gaps = [c[i + 1][0] - c[i][1] for i in range(len(c) - 1)]
    assert all(g >= 2.0 - analysis.hop * 2 for g in gaps)


def test_energy_mode_runs(media, analysis):
    s = Settings(mode="energy")
    segs = compute_segments(analysis.vad, analysis.db, analysis.hop, analysis.info.duration, s)
    host = [l for l in media["labels"] if l["kind"] == "host"]
    for lab in host:
        assert overlap(lab["start"], lab["end"], segs) / (lab["end"] - lab["start"]) > 0.9


def test_groups_preserve_order():
    segs = [(i * 2.0, i * 2.0 + 1.0) for i in range(500)]
    groups = make_groups(segs, jobs=4)
    flat = [s for g in groups for s in g]
    assert flat == segs
    assert len(groups) > 1


def test_render_duration_and_sync(tmp_path):
    """Her saniyede bir beyaz kare + aynı anda bip içeren videoyu keser,
    çıktıda flaşlarla biplerin hâlâ aynı anda olduğunu doğrular."""
    src = tmp_path / "sync.mp4"
    dur = 60
    subprocess.run([
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"color=c=black:s=320x240:r=30:d={dur}",
        "-f", "lavfi", "-i", f"sine=f=1000:sample_rate=48000:d={dur}",
        "-filter_complex",
        "[0:v]drawbox=c=white:t=fill:enable='lt(mod(t\\,1)\\,0.1)'[v];"
        "[1:a]volume=enable='gte(mod(t\\,1)\\,0.1)':volume=0[a]",
        "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "ultrafast", "-g", "90",
        "-c:a", "aac", str(src)], check=True)
    info = probe(str(src))
    rng = np.random.default_rng(0)
    segs = []
    t = 0.0
    while t < dur - 2:
        a = t + rng.uniform(0.2, 1.5)
        b = min(dur, a + rng.uniform(0.5, 3.0))
        a = round(a * 30) / 30
        b = round(b * 30) / 30
        segs.append((a, b))
        t = b
    out = tmp_path / "out.mp4"
    Renderer(info, segs, str(out), jobs=3).run()
    oinfo = probe(str(out))
    expected = sum(b - a for a, b in segs)
    assert abs(oinfo.duration - expected) < 0.15, (oinfo.duration, expected)

    # görüntü parlaklığı (kare başına) ve ses seviyesi (kare süresi başına) karşılaştır
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-vf", "scale=8:8,format=gray",
                          "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    vid = np.frombuffer(raw, np.uint8).reshape(-1, 64).mean(axis=1) > 128
    araw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-ac", "1", "-ar", "48000",
                           "-f", "f32le", "-"], capture_output=True, check=True).stdout
    aud = np.frombuffer(araw, np.float32)
    spf = 1600
    n = min(len(vid), len(aud) // spf)
    aon = np.abs(aud[: n * spf]).reshape(n, spf).max(axis=1) > 0.1
    vid = vid[:n]
    # Hem flaş hem bip başlangıçlarını bul, her flaş başlangıcına en yakın bip <= 1 kare olmalı
    vstarts = np.flatnonzero(np.diff(vid.astype(int)) == 1) + 1
    astarts = np.flatnonzero(np.diff(aon.astype(int)) == 1) + 1
    assert len(vstarts) > 10
    late = [int(np.min(np.abs(astarts - v))) for v in vstarts]
    assert max(late) <= 1, f"ses-görüntü kayması (kare): {late}"



def test_short_word_near_speech_kept_isolated_blip_removed():
    hop = 0.032
    vad = np.zeros(400, dtype=np.float32)
    vad[100:106] = 1.0  # 0.19 sn'lik kısa kelime ("Evet,")
    vad[113:200] = 1.0  # hemen ardından uzun konuşma
    vad[330:334] = 1.0  # tek başına kısa ses (klavye tıkı)
    db = np.zeros_like(vad)
    s = Settings(pad_before=0, pad_after=0, min_silence=0.6, min_speech=0.25)
    segs = compute_segments(vad, db, hop, 400 * hop, s)
    assert len(segs) == 1
    assert segs[0][0] <= 100 * hop + 1e-6 and segs[0][1] >= 200 * hop - 1e-6
