#!/bin/bash
# Video Boşluk Kesici – Mac'te çift tıklayarak başlatın.
# İlk açılışta gerekli her şey otomatik kurulur (internet gerekir, birkaç dakika sürebilir).

cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

echo ""
echo "  Video Boşluk Kesici başlatılıyor..."
echo ""

if ! command -v uv >/dev/null 2>&1; then
  echo "  İlk kurulum: gerekli araç (uv) indiriliyor..."
  if ! curl -LsSf https://astral.sh/uv/install.sh | sh; then
    echo ""
    echo "  Kurulum başarısız oldu. İnternet bağlantınızı kontrol edip tekrar deneyin."
    read -r -p "  Kapatmak için Enter'a basın..." _
    exit 1
  fi
  export PATH="$HOME/.local/bin:$PATH"
fi

uv run --quiet --python 3.12 python -m videocutter "$@"
status=$?
if [ $status -ne 0 ]; then
  echo ""
  echo "  Bir hata oluştu (kod $status). Bu pencerenin ekran görüntüsünü geliştiriciye gönderin."
  read -r -p "  Kapatmak için Enter'a basın..." _
fi
