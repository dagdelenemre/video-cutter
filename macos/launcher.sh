#!/bin/bash
# Video Boşluk Kesici.app başlatıcısı.
# - İlk açılışta Python ortamını ~/Library/Application Support altına kurar.
# - Program zaten açıksa sadece tarayıcıyı açar.
# - Programı arka planda başlatır; tarayıcı kapanınca program kendiliğinden kapanır.

# Finder, betik tabanlı uygulamaları Apple Silicon'da Intel modunda (Rosetta) başlatabiliyor.
# Öyleyse kendimizi yerel (arm64) modda yeniden başlatalım; yoksa kütüphaneler uyuşmaz.
if [ "$(sysctl -n sysctl.proc_translated 2>/dev/null)" = "1" ]; then
  exec /usr/bin/arch -arm64 /bin/bash "$0" "$@"
fi

RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
SUPPORT="$HOME/Library/Application Support/VideoBoslukKesici"
LOG="$HOME/Library/Logs/VideoBoslukKesici.log"
VENV="$SUPPORT/venv"
PORTFILE="$SUPPORT/port"
VERSION="$(cat "$RES/VERSION" 2>/dev/null || echo dev)-$(uname -m)"
TITLE="Video Boşluk Kesici"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

mkdir -p "$SUPPORT" "$(dirname "$LOG")"
echo "=== $(date) başlatılıyor (sürüm $VERSION)" >>"$LOG"

say_dialog() {  # $1 mesaj, $2 simge (note|caution|stop), $3 kaç sn sonra kendiliğinden kapansın
  [ -n "$VIDEOCUTTER_NO_DIALOG" ] && { echo "DIALOG: $1" >>"$LOG"; return; }
  local giving=""
  [ -n "$3" ] && giving=" giving up after $3"
  osascript -e "display dialog \"$1\" with title \"$TITLE\" buttons {\"Tamam\"} default button 1 with icon $2$giving" >/dev/null 2>&1
}

fail() {
  say_dialog "Bir sorun oluştu: $1\n\nAyrıntılar şu dosyada:\n~/Library/Logs/VideoBoslukKesici.log\n\nBu dosyayı geliştiriciye gönderebilirsiniz." stop
  exit 1
}

open_ui() {
  [ -n "$VIDEOCUTTER_NO_BROWSER" ] || open "http://127.0.0.1:$1/"
}

# 1) Zaten açık mı?
if [ -f "$PORTFILE" ]; then
  PORT="$(cat "$PORTFILE")"
  if curl -fsS -m 3 "http://127.0.0.1:$PORT/api/state" >/dev/null 2>&1; then
    echo "zaten açık, port $PORT" >>"$LOG"
    open_ui "$PORT"
    exit 0
  fi
  rm -f "$PORTFILE"
fi

# 2) İlk kurulum (veya güncelleme sonrası)
if [ ! -x "$VENV/bin/python" ] || [ "$(cat "$SUPPORT/installed" 2>/dev/null)" != "$VERSION" ]; then
  say_dialog "İlk kurulum yapılıyor. İnternet bağlantısı gerekir ve birkaç dakika sürebilir.\n\nBitince program tarayıcıda kendiliğinden açılacak." note 15 &
  (
    if ! command -v uv >/dev/null 2>&1; then
      echo "uv kuruluyor..."
      curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh || exit 1
    fi
    uv venv --allow-existing --python 3.12 "$VENV" || exit 1
    uv pip install --python "$VENV/bin/python" -r "$RES/requirements.txt" || exit 1
  ) >>"$LOG" 2>&1 || fail "Kurulum tamamlanamadı. İnternet bağlantınızı kontrol edip uygulamayı tekrar açın."
  echo "$VERSION" >"$SUPPORT/installed"
fi

# 3) Programı arka planda başlat
cd "$SUPPORT" || fail "Klasöre erişilemedi."
BROWSER_FLAG=""
[ -n "$VIDEOCUTTER_NO_BROWSER" ] && BROWSER_FLAG="--tarayici-acma"
PYTHONPATH="$RES/app" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
  nohup "$VENV/bin/python" -m videocutter --otomatik-kapan 300 --port-dosyasi "$PORTFILE" $BROWSER_FLAG \
  >>"$LOG" 2>&1 </dev/null &
PID=$!
disown 2>/dev/null

# Program hazır olana kadar bekle (ilk açılışta biraz sürebilir)
for _ in $(seq 1 240); do
  [ -f "$PORTFILE" ] && exit 0
  kill -0 "$PID" 2>/dev/null || fail "Program başlatılamadı."
  sleep 0.5
done
fail "Program zamanında açılmadı."
