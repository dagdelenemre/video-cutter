#!/bin/bash
# Paketlenmiş uygulamayı kullanıcı gibi baştan sona dener:
# kurulum -> başlatma -> ikinci kez açma -> analiz -> render -> kapatma.
# Kullanım: scripts/smoke_test_app.sh  (önce scripts/build_mac_app.py çalıştırın)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/dist/Video Boşluk Kesici.app"
SUPPORT="$HOME/Library/Application Support/VideoBoslukKesici"
LOG="$HOME/Library/Logs/VideoBoslukKesici.log"
export VIDEOCUTTER_NO_DIALOG=1 VIDEOCUTTER_NO_BROWSER=1

trap 'echo "---- uygulama günlüğü ----"; cat "$LOG" 2>/dev/null || true' EXIT

echo "[1] İlk açılış (kurulum dahil)"
t0=$(date +%s)
"$APP/Contents/MacOS/launcher"
echo "    $(( $(date +%s) - t0 )) sn sürdü"
PORT="$(cat "$SUPPORT/port")"
echo "    port: $PORT"

echo "[2] İkinci açılış: aynı programı bulmalı"
"$APP/Contents/MacOS/launcher"
[ "$(cat "$SUPPORT/port")" = "$PORT" ] || { echo "HATA: ikinci kopya başlatıldı"; exit 1; }

PY="$SUPPORT/venv/bin/python"
FF="$("$PY" -c 'import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())')"
W="$(mktemp -d)"

echo "[3] Test videosu hazırlanıyor"
TEXT="Merhaba arkadaşlar, bugün yayında telefonla bir arkadaşımızı arayacağız."
if command -v say >/dev/null 2>&1; then
  say -o "$W/s.aiff" "$TEXT"; SPEECH="$W/s.aiff"
elif command -v espeak-ng >/dev/null 2>&1; then
  espeak-ng -v tr -w "$W/s.wav" "$TEXT"; SPEECH="$W/s.wav"
else
  echo "say veya espeak-ng gerekli"; exit 1
fi
"$FF" -v error -y -i "$SPEECH" -f lavfi -i "anullsrc=r=48000:cl=stereo" \
  -filter_complex "[0:a]aresample=48000,aformat=channel_layouts=stereo,asplit=3[a][b][c];[1:a]atrim=0:6,asplit=2[g1][g2];[a][g1][b][g2][c]concat=n=5:v=0:a=1[out]" \
  -map "[out]" "$W/audio.wav"
"$FF" -v error -y -f lavfi -i "testsrc2=s=1280x720:r=30" -i "$W/audio.wav" -shortest \
  -c:v libx264 -preset ultrafast -c:a aac "$W/test.mp4" 2>/dev/null \
  || "$FF" -v error -y -f lavfi -i "testsrc2=s=1280x720:r=30" -i "$W/audio.wav" -shortest \
     -c:v mpeg4 -q:v 4 -c:a aac "$W/test.mp4"

echo "[4] Arayüz üzerinden analiz + render"
"$PY" "$ROOT/scripts/smoke_api.py" "$PORT" "$W/test.mp4" "$W/out.mp4"

echo "[5] Kapatma"
for _ in $(seq 1 40); do [ -f "$SUPPORT/port" ] || break; sleep 0.5; done
[ ! -f "$SUPPORT/port" ] || { echo "HATA: program kapanmadı"; exit 1; }
echo "TAMAM: tüm adımlar başarılı"
