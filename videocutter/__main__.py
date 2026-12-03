"""Komut satırı.

    python -m videocutter                 # arayüzü açar
    python -m videocutter video.mp4       # ayarlarla direkt keser
    python -m videocutter video.mp4 --sadece-analiz
"""

from __future__ import annotations

import argparse
import os
import sys
import time

from . import __version__
from .segments import Settings


def _fmt(sec: float) -> str:
    sec = int(round(sec))
    return f"{sec // 3600:d}:{sec // 60 % 60:02d}:{sec % 60:02d}"


def main(argv=None):
    d = Settings()
    ap = argparse.ArgumentParser(prog="videocutter", description="Videodaki konuşma boşluklarını keser.")
    ap.add_argument("input", nargs="?", help="Video dosyası (boş bırakılırsa arayüz açılır)")
    ap.add_argument("-o", "--output", help="Çıktı dosyası (varsayılan: <ad>_kesilmis.mp4)")
    ap.add_argument("--mod", dest="mode", choices=["vad", "energy"], default=d.mode,
                    help="vad: yapay zekâ ile konuşma algılama (önerilen); energy: ses seviyesi")
    ap.add_argument("--hassasiyet", dest="sensitivity", type=float, default=d.sensitivity,
                    help=f"0-1 arası, yüksek = kısık sesleri de yakalar (varsayılan {d.sensitivity})")
    ap.add_argument("--esik-db", dest="energy_margin_db", type=float, default=d.energy_margin_db)
    ap.add_argument("--once", dest="pad_before", type=float, default=d.pad_before,
                    help=f"konuşmadan önce bırakılan pay, sn (varsayılan {d.pad_before})")
    ap.add_argument("--sonra", dest="pad_after", type=float, default=d.pad_after,
                    help=f"konuşmadan sonra bırakılan pay, sn (varsayılan {d.pad_after})")
    ap.add_argument("--min-bosluk", dest="min_silence", type=float, default=d.min_silence,
                    help=f"bundan kısa boşluklar kesilmez, sn (varsayılan {d.min_silence})")
    ap.add_argument("--min-konusma", dest="min_speech", type=float, default=d.min_speech,
                    help=f"bundan kısa sesler yok sayılır, sn (varsayılan {d.min_speech})")
    ap.add_argument("--is", dest="jobs", type=int, help="paralel iş sayısı")
    ap.add_argument("--sadece-analiz", action="store_true", help="video oluşturmadan istatistik göster")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--tarayici-acma", action="store_true", help="arayüzde tarayıcıyı otomatik açma")
    ap.add_argument("--otomatik-kapan", dest="auto_exit", type=float, default=0,
                    help="arayüz bu kadar saniye açık değilse kapan (Mac uygulaması için)")
    ap.add_argument("--port-dosyasi", dest="port_file", help="çalışılan portu bu dosyaya yaz")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args(argv)

    if not a.input:
        from .server import serve

        if a.auto_exit and hasattr(os, "setsid"):
            try:
                os.setsid()  # başlatan uygulama kapansa da çalışmaya devam et
            except OSError:
                pass
        serve(a.port, open_browser=not a.tarayici_acma, auto_exit=a.auto_exit,
              port_file=a.port_file)
        return 0

    from .analyze import analyze
    from .render import Renderer, default_output_path
    from .segments import compute_segments, summarize

    s = Settings.from_dict(vars(a))
    t0 = time.monotonic()

    def prog(stage, r):
        print(f"\r  analiz ({stage}): %{r * 100:5.1f}", end="", file=sys.stderr, flush=True)

    an = analyze(a.input, progress=prog)
    print(f"\r  analiz bitti: {time.monotonic() - t0:.1f} sn" + " " * 20, file=sys.stderr)
    segs = compute_segments(an.vad, an.db, an.hop, an.info.duration, s, an.info.fps_float)
    st = summarize(segs, an.info.duration)
    print(f"  orijinal: {_fmt(st['original'])}  yeni: {_fmt(st['kept'])}  "
          f"kesilen: %{st['removed_pct']:.1f}  parça: {st['segments']}", file=sys.stderr)
    if a.sadece_analiz:
        return 0
    out = a.output or default_output_path(a.input)

    def rprog(p, eta):
        e = f"  kalan ~{_fmt(eta)}" if eta else ""
        print(f"\r  video oluşturuluyor: %{p * 100:5.1f}{e}   ", end="", file=sys.stderr, flush=True)

    t1 = time.monotonic()
    r = Renderer(an.info, segs, out, jobs=a.jobs, progress=rprog,
                 log=lambda m: print("  " + m, file=sys.stderr))
    r.run()
    print(f"\n  bitti ({_fmt(time.monotonic() - t1)}): {out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
