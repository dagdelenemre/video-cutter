# Video Boşluk Kesici

Uzun videolardaki (yayın kayıtları, telefon görüşmeli içerikler…) konuşma olmayan yerleri otomatik keser.
CapCut'ta sesi sonuna kadar açıp dalga formunda alçak yerleri elle kesmenin otomatik hâli.

- **Kısık sesleri kaçırmaz:** Telefondaki kişinin sesi yayıncıdan çok daha kısık olsa bile ses önce normalize edilir, sonra bir yapay zekâ modeli ([Silero VAD](https://github.com/snakers4/silero-vad)) "burada biri konuşuyor mu" diye bakar.
- **Klavye sesine dayanıklı:** Model konuşmaya özel eğitildiği için klavye tıkırtısını konuşma saymaz. Ayrıca çok kısa ses patlamaları da filtrelenir.
- **Milimetrik kesmez:** Konuşmadan önce ve sonra bırakılacak payı siz ayarlarsınız.
- **Hızlı:** 1 saatlik videonun analizi yaklaşık yarım dakika sürer. Video oluşturma birden fazla parça aynı anda işlenerek yapılır, Mac'lerde donanım hızlandırması kullanılır.
- **Önizleme:** Ayarları değiştirdikçe neyin kesileceğini zaman çizelgesinde anında görürsünüz. Videoyu oynatıp kesilmiş hâlini dinleyebilirsiniz, video oluşturmadan önce.
- **Gizli:** Her şey kendi bilgisayarınızda çalışır, video hiçbir yere yüklenmez.

## Mac'te kurulum (teknik bilgi gerekmez)

1. Sağ taraftaki **Releases** bölümünden **`VideoBoslukKesici-mac.zip`** dosyasını indirin ve çift tıklayarak açın.
2. Çıkan **Video Boşluk Kesici** uygulamasını **Uygulamalar** (Applications) klasörüne sürükleyin.
3. Uygulamaya çift tıklayın. Uygulama Apple'a kayıtlı olmadığı için Mac ilk seferde açmayı engelleyebilir:
   - **macOS 15 (Sequoia) ve sonrası:** Uyarıyı kapatın, **Sistem Ayarları → Gizlilik ve Güvenlik**'e gidin, aşağıda "Video Boşluk Kesici engellendi" yazısının yanındaki **Yine de Aç**'a basın.
   - **Daha eski macOS:** Uygulamaya **sağ tıklayıp → Aç** deyin, çıkan pencerede yine **Aç**'a basın.

   Bu sadece ilk seferde gerekir.
4. **İlk açılışta** "kurulum yapılıyor" mesajı çıkar. Gerekli her şey otomatik indirilir (birkaç dakika sürebilir, internet gerekir). Sonra program tarayıcıda açılır.

Sonraki açılışlarda uygulamaya tıklamanız yeterli. Tarayıcı sekmesini kapattıktan birkaç dakika sonra program kendiliğinden kapanır, sağ üstteki **Kapat** düğmesiyle hemen de kapatabilirsiniz. Sorun çıkarsa günlük dosyası: `~/Library/Logs/VideoBoslukKesici.log`

<details>
<summary>Alternatif: Uygulama yerine kaynak koddan çalıştırma</summary>

Yeşil **Code → Download ZIP** ile indirip klasördeki `Baslat.command`'a sağ tıklayıp → Aç deyin. Program bir Terminal penceresiyle birlikte açılır, pencere açık kaldığı sürece çalışır.
</details>

## Kullanım

1. **Video Seç…** ile videoyu seçin. Analiz otomatik başlar (1 saatlik video ≈ yarım dakika).
2. Ayarları kaydırın, zaman çizelgesinde **yeşil = kalacak**, **kırmızı = kesilecek**. Videoyu oynatarak sonucu dinleyin.
3. **Videoyu Oluştur**'a basın. Yeni video orijinalin yanına `..._kesilmis.mp4` adıyla kaydedilir, orijinal video değişmez.

### Ayarlar

| Ayar | Ne işe yarar | Varsayılan |
|---|---|---|
| Konuşma hassasiyeti | Yükseltirseniz kısık sesler (telefondaki kişi) de konuşma sayılır. Gereksiz yerler kalıyorsa düşürün. | %55 |
| Konuşmadan önce bırakılan pay | Konuşma başlamadan ne kadar önce kesileceği | 0.15 sn |
| Konuşmadan sonra bırakılan pay | Konuşma bittikten sonra ne kadar bekleneceği | 0.35 sn |
| Kesilecek en kısa boşluk | Bundan kısa sessizlikler kesilmez | 0.6 sn |
| En kısa konuşma | Bundan kısa sesler (klavye, tık) konuşma sayılmaz | 0.25 sn |

Ayarlarınız tarayıcıda hatırlanır.

## Nasıl çalışır?

1. **Ses çıkarma:** ffmpeg videonun sesini 16 kHz mono olarak çıkarır ve `dynaudnorm` ile kısık yerleri yükseltir.
2. **Konuşma algılama:** Silero VAD (ONNX, ~2 MB) her 32 ms için konuşma olasılığı hesaplar. Hız için ses 64 parçaya bölünüp tek seferde işlenir. Parça sınırlarında doğruluk düşmesin diye her parça bir öncekinin son 1 saniyesiyle "ısınır". Sonuç önbelleğe alınır, ayar değiştirmek yeniden analiz gerektirmez.
3. **Kesim noktaları:** Kısa ses patlamaları atılır, kısa boşluklar birleştirilir, paylar eklenir ve kesimler video karelerine hizalanır.
4. **Video oluşturma:** Tutulacak parçalar gruplara ayrılır, gruplar paralel olarak kodlanır (Mac'te `h264_videotoolbox`, diğerlerinde `libx264`), sonra kayıpsız birleştirilir. Ses örnek hassasiyetinde kesildiği için saatlik videolarda bile ses-görüntü kayması olmaz.

## Geliştiriciler için

```bash
uv run python -m videocutter              # arayüz
uv run python -m videocutter video.mp4    # komut satırından direkt kes
uv run python -m videocutter video.mp4 --sadece-analiz --sonra 0.5
uv run python -m videocutter --help
```

Testler (Türkçe sentetik konuşma için `espeak-ng` gerekir):

```bash
uv run --extra test pytest tests -q
```

Mac uygulamasını paketlemek (her işletim sisteminde çalışır) ve uçtan uca denemek:

```bash
python scripts/build_mac_app.py      # dist/VideoBoslukKesici-mac.zip
scripts/smoke_test_app.sh            # kurulum, analiz, render, kapatma
```

GitHub Actions her push'ta testleri çalıştırır, uygulamayı paketler ve gerçek bir macOS makinesinde uçtan uca dener. `main`'e push'ta Releases'taki indirme dosyası güncellenir.

Testler şunları doğrular: yayıncı ve kısık telefon sesinin tamamen tutulması, klavye tıkırtılarının kesilmesi, ayarların doğru uygulanması ve paralel render sonrası ses-görüntü senkronunun 1 kare içinde kalması.

## English

Automatically removes non-speech gaps from long videos using Silero VAD and ffmpeg. Runs locally with a browser UI (`python -m videocutter`) or CLI (`python -m videocutter input.mp4`). Speech detection is robust to quiet phone-call voices and keyboard noise; padding before/after speech, minimum silence and minimum speech length are configurable. Rendering is frame-accurate, parallelized and uses VideoToolbox on macOS.

## Lisans

MIT. Silero VAD modeli MIT lisanslıdır (`videocutter/models/SILERO_VAD_LICENSE`).
