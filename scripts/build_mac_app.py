"""Mac uygulamasını (Video Boşluk Kesici.app) ve indirilebilir ZIP'ini üretir.

Herhangi bir işletim sisteminde çalışır (derleme gerektirmez):
    python scripts/build_mac_app.py
Çıktı: dist/Video Boşluk Kesici.app ve dist/VideoBoslukKesici-mac.zip
"""

from __future__ import annotations

import shutil
import stat
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_NAME = "Video Boşluk Kesici.app"
ZIP_NAME = "VideoBoslukKesici-mac.zip"


def version() -> str:
    ns: dict = {}
    exec((ROOT / "videocutter" / "__init__.py").read_text(), ns)
    return ns["__version__"]


def build(dist: Path) -> Path:
    ver = version()
    app = dist / APP_NAME
    if app.exists():
        shutil.rmtree(app)
    contents = app / "Contents"
    macos = contents / "MacOS"
    res = contents / "Resources"
    macos.mkdir(parents=True)
    res.mkdir(parents=True)

    plist = (ROOT / "macos" / "Info.plist").read_text().replace("@VERSION@", ver)
    (contents / "Info.plist").write_text(plist)
    (contents / "PkgInfo").write_text("APPL????")

    launcher = macos / "launcher"
    shutil.copyfile(ROOT / "macos" / "launcher.sh", launcher)
    launcher.chmod(0o755)

    shutil.copyfile(ROOT / "macos" / "AppIcon.icns", res / "AppIcon.icns")
    (res / "VERSION").write_text(ver)
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    (res / "requirements.txt").write_text("\n".join(deps) + "\n")
    shutil.copytree(ROOT / "videocutter", res / "app" / "videocutter",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return app


def make_zip(app: Path, out: Path) -> Path:
    """Çalıştırma izinlerini koruyan ZIP (Mac'te çift tıklayınca açılır)."""
    if out.exists():
        out.unlink()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted([app, *app.rglob("*")]):
            arc = str(p.relative_to(app.parent))
            mode = p.stat().st_mode
            if p.is_dir():
                info = zipfile.ZipInfo(arc + "/")
                info.external_attr = ((stat.S_IFDIR | 0o755) << 16) | 0x10
                z.writestr(info, b"")
            else:
                info = zipfile.ZipInfo.from_file(p, arc)
                perm = 0o755 if mode & stat.S_IXUSR else 0o644
                info.external_attr = (stat.S_IFREG | perm) << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 3  # Unix: izinler korunur
                z.writestr(info, p.read_bytes())
    return out


def main() -> int:
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    app = build(dist)
    z = make_zip(app, dist / ZIP_NAME)
    print(f"{app}\n{z} ({z.stat().st_size / 1e6:.1f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
