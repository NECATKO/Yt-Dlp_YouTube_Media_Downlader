# Durum — 24 Aralık 2026

Derin incelemenin ilk altı bulgusu düzeltildi (ayrıntı: `CHANGELOG.md` → `[0.5.1]`): disk takılı değilken arşiv onarımı, vekil sunucu arkasında PIN'in atlanması, uzun GIF onayı, kopan canlı bağlantı, web iş kuyruğu, SIGTERM/SIGHUP temizliği.

- [x] Sürüm 0.5.1 (24 Aralık): sürüm numarası, CHANGELOG (14 Aralık'taki `b730948` dahil), tag `v0.5.1` ve GitHub release (yerelde paketlendi; CI kapalı)
- [x] Geliştirme incelemesi, 1. paket (ayrıntı: `CHANGELOG.md` → `[Unreleased]`): tanınmayan YouTube engeli ve her modda koruma, canlı yayının yarım arşivlenmesi, özel/silinmiş videolu playlist, liste tuzağı, ilerleme çubuğu; arşivde videonun kendi dilindeki altyazı
- [ ] 1. paketin gerçek YouTube'da denenmesi: canlı yayını olan bir kanal, özel videolu bir liste, Türkçe altyazılı bir arşiv
- [x] 2. paket (Web arayüzü; ayrıntı: `CHANGELOG.md` → `[Unreleased]`): sonuç kartı (dosya adı, klasörü aç, telefona kaydet), hata nedeni + "Retry", birden çok link, son seçimleri hatırlama, 720p, GUI açıkken yok sayılan `--lan`
- [ ] 2. paketin elle denenmesi: gerçek tarayıcıda görünüm, telefona kaydetme (Android/iPhone), "Open Folder" (Windows ve WSL)
- [ ] Doğrudan dosya linki (`https://.../video.mp4`) çözünürlük sınırı olan modlarda inmiyor ("Requested format is not available"): `[height<=N]` yüksekliği bilinmeyen biçimi eler; `[height<=?N]` ile çözülebilir. Varsayılan Uyumluluk profili ve arşiv modu etkileniyor
- [ ] 3. paket (uzun ömür): yt-dlp güncellemesini geri alma ve "güncelle ve tekrar dene", yerel sürüm betiği, loglara ilerleme satırı yazmama
- [ ] 4. paket: `downloader.py sync` (arşivlenen kanal ve listeleri güncelleme); önce konsol ve web'in ortak indirme çekirdeği
- [ ] İncelemeden kalan orta öncelikliler: geçersiz ayarın eskisini silmesi, uzak istemcinin ntfy sunucusunu ve indirme klasörünü değiştirebilmesi, GIF izinleri (0600)
- [ ] `kill -9` veya elektrik kesintisinde `cache/web_uploads` yine kalır

---

# Durum — 8 Aralık 2026

24 Kasım'da commit'lenmeden kalan iş `feat/web-gui` dalına alındı. Ayrıntı: `CHANGELOG.md` → `[Unreleased]` → *Added — Web GUI, GIF, notifications*.

- [x] Web arayüzü (`downloader.py gui`), GIF modu, ntfy/Telegram bildirimleri, masaüstü kısayolu — testli (`test_web_gui`, `test_phone_access`, `test_gif`)
- [x] Telefondan erişim artık isteğe bağlı: başlatıcılar `--lan` geçmiyor, sunucu varsayılan olarak yalnız `127.0.0.1`'de
- [x] ruff (0.17), `ruff format`, mypy (CI'daki gibi `--ignore-missing-imports`) temiz; 1139 test geçiyor (yt-dlp kurulu venv'de)
- [x] Yeni kodun incelemesi (web, GIF, bildirim, kısayol, oturum): 10 bulgu, hepsi düzeltildi; regresyon testleri `tests/test_web_robustness.py`. Takılı kalan iş, yavaş istemcinin işin sonunu kaçırması, aynı adlı iki GIF'in birbirini ezmesi, sunucu kapanınca yetim kalan ffmpeg/yt-dlp, `w` ile açılan arayüzde kaydedilen ayarların terminale dönmemesi, ntfy/Telegram'da çökme, yanlış klasöre kısayol, GIF ilerleme çubuğu, `max_colors` çökmesi, kaydedilen GIF hazır ayarının yok sayılması
- [x] Yön kararı (8 Aralık): web arayüzü, GIF ve bildirimler kalıcı
- [x] Çekirdeğin yeniden incelenmesi (8 Aralık; Ekim raporları diskte yok): 5 bulgu, hepsi düzeltildi — GIF modunda kanal/playlist tamamen iniyordu, saklanan kaynak video indirmesi sanılıyordu, taşıma hatası kaynağı siliyordu, ban algılanmıyordu; arşiv kopyası silinmiş video modu dosyasını "var" gösteriyordu. Testler: `tests/test_gif_source_safety.py`
- [ ] Kalan küçük risk: ses modunda `.webm` hem video hem ses uzantısı; video modunun `T [id].webm` dosyası silinmiş bir ses kaydını "var" gösterebilir (kök klasöre göre ayırmak gerek)
- [x] Sürüm 0.5.0 (8 Aralık): README, sürüm numarası, CHANGELOG, tag `v0.5.0` ve GitHub release (yerelde paketlendi; CI kapalı)
- [x] 0.3.1 → 0.5.0 geçişi doğrulandı: eski `update.ps1` yeni ZIP'i uygular, cmd.exe yeni `Run.bat`'ın 323/336. baytından devam eder; o satır `::` ile dolduruldu, gerçek cmd.exe ile test edildi
- [ ] ~~**Yön kararı:** 15 Kasım'da uygulama "çekirdeğe" indirildi, 24 Kasım'da üstüne web arayüzü + GIF + bildirim eklendi. Kalıcı mı? Kalıcıysa README'nin "konsol uygulaması" tanımı ve sürüm numarası (0.5.0?) buna göre~~ (yukarıda karar verildi)
- [ ] Web arayüzü gerçek tarayıcıda ve telefonda (Wi-Fi, Tailscale, WSL portproxy) elle denenmedi; Windows'ta `Run_GUI.bat` ve kısayol çalıştırılmadı
- [ ] ntfy/Telegram gerçek bir hesapla denenmedi
- [ ] `mypy ytdlp_app` (`--ignore-missing-imports` olmadan) eklenti modüllerinde yt-dlp stub'ı bulamıyor; CI bayrakla çalıştığı için sorun değil, ama yerelde aynı bayrak gerekiyor
- [ ] `test_system.py`'deki iki test, çalışan Python'da `yt_dlp` modülü yoksa düşüyor (ortam varsayımı; sistem Python'u ile koşunca görülüyor)

---

# Durum — 13 Kasım 2026

Sadeleştirme kararı: yalnız İngilizce arayüz, yalnız Windows ve Linux terminali.

- [x] Türkçe arayüz ve dil seçimi kaldırıldı (`i18n` tek katalog: `locales/en.json`)
- [x] macOS desteği kaldırıldı (`install.sh`/`run.sh` Homebrew yolu, `~/Library` veri klasörü, CI işi)
- [x] Budandı: kendi kendini güncelleme, ayar menüsü, boyut/süre tahmini + hız testi + çözünürlük sorusu, atlanan öğe raporu
- [x] Uyumluluk profili tek komut; boş disk denetimi sabit eşik (2 GB); arşiv altyazıları yalnız İngilizce
- [x] ~~Doğrulanmadı: 0.3.x kurulumlarının eski güncelleyicisi bu sürüme geçince ne yapıyor~~ (8 Aralık'ta doğrulandı, yukarıda)
- [ ] Kaldı: arşiv denetim aracı (`archive_audit.py`) — kullanılıp kullanılmadığına göre karar

---

# Durum — 15 Ekim 2026

14 Ekim genel durum incelemesi (`degerlendirme-raporlari/2026-10-14/`, yerel) güvenilirlik paketinin
kaynağı; doğrulama ve teslim kanıtları `degerlendirme-raporlari/2026-10-15/` (yerel). Ayrıntı: `CHANGELOG.md` → `[Unreleased]`.

- [x] **Doğrulama zemini:** D18 (`.gitattributes`: `*.sh` LF, `*.bat` CRLF), D15 (Windows test beklentileri)
- [x] **Güncelleme kurtarması:** D03 (yedek yoksa kayıt korunuyor, başarı denmiyor; kayıt göreli yol), D19 (eski sürüm saklanamazsa yedek silinmiyor)
- [x] **Windows süreç ağacı:** D02 (job object; lider çıktıktan sonra da alt süreçler kapanıyor), D16 (Windows mypy)
- [x] **Arşivde kanal kapsamı:** D01 (sekme URL'si kanala genişletiliyor)
- [x] **Dosya kanıtı:** D10 (yalnız sondaki `[id]`), D11 (`.compat.mp4` ara dosya)

Açık kalanlar:
- [ ] Rapordaki diğer bulgular: D04–D09, D12–D14, D17 (komut satırı, config, runtime state, sdist, çıkış kodu…)
- [ ] POSIX'te lider çıktıktan sonra çıktı pipe'ını tutan torun okumayı bekletebilir (koddan görülen risk; yeniden üretilmedi)
- [ ] Windows'ta `\r\n` biten yt-dlp satırları loga `\r\r\n` yazılıyor (log metin kipinde açılıyor)
- [ ] Windows'ta yalnız Python 3.14 denendi; 3.11–3.13 ve gerçek macOS doğrulanmadı; gerçek YouTube indirmesi yapılmadı
- [ ] 2 Ekim yol haritasının kalanı: komut satırı (B07/B08), Transkript, TUI Faz 1 (onay bekliyor), sürüm kararı

---

# Durum — 2 Ekim 2026

Tek dal `main` (feat/tui 2 Ekim'de main'e alındı; PR yok, GitHub CI kapalı). 2 Ekim incelemesi (`degerlendirme-raporlari/2026-10-02/`, yerel)
B01–B16 bulgularını ve Transkript modunu getirdi. Sıra ve çakışma kararları:
`docs/superpowers/plans/2026-10-02-review-roadmap.md`.

- [x] **Aşama 1 — Arşiv kanıtı:** B02 (klasör/yan dosya kanıt sayılmıyor), B04 (tek video yeniden verildiğinde dosyası denetleniyor), B05 (program klasörü taşınabilir manifest yolları)
- [x] **Aşama 2 — Kurulum/güncelleme:** B01 (geri alma başarısızsa kayıt ve yedek korunuyor, başlatıcılar açmıyor), B10, B11, B12, B13. `update.ps1` ve `Run.bat` gerçek Windows PowerShell 5.1 / cmd.exe ile test edildi (WSL interop); macOS yalnızca sahte araçlarla.
- [x] **Aşama 3 — Uygulama doğruluğu:** B03 (WAV'da kapak ayrı dosya), B06 (yt-dlp ≥ 2025.11.12, motor sözleşmesi o sürümde 47/47), B09, B14, B15, B16
- [ ] Aşama 4 — Komut satırı: B07, B08
- [ ] Aşama 5 — Transkript modu
- [ ] Aşama 6 — TUI Faz 1 (`--tui`, Textual) — **kullanıcı onayı bekliyor**
- [ ] Aşama 7 — Teslim raporu, sürüm kararı

---

# Durum — 30 Eylül 2026

Sürüm **0.4.0** (henüz tag/release yok; güncelleyici release'leri çektiği için yayın kararı ayrı).
Tek dal: `main`. PR #1–#5 birleşmişti; yayın öncesi sağlamlaştırma (aşağıda) doğrudan `main`'e commit'lendi
ve yan dallar temizlendi. İnceleme raporu: `degerlendirme-raporlari/2026-09-30-uygulama-analizi.md` (yerel, git'te yok).

## Sağlamlaştırma — bitenler
Ayrıntı ve gerekçe: `CHANGELOG.md` → `[Unreleased]`.

- [x] Dosya adlarına video kimliği (`%(id)s`); eski varsayılan şablonların `config_version` 2 ile göçü
- [x] `--ignore-errors` kalktı: başarısız son işleme öğeyi arşive yazmaz; iki aşamalı profil gerçekten yeniden işler
- [x] Eksik parça (`--abort-on-unavailable-fragments`) ve var olduğu hâlde kaydedilemeyen altyazı/kapak → öğe tamamlanmış sayılmaz
- [x] Uyumluluk profili: H.264 + AAC + MP4 sözleşmesi (`Mp4Compat` eklentisi, ffprobe doğrulaması)
- [x] Kalite/MKV ve arşiv: tek birleşik akışta da MKV (`--remux-video mkv`)
- [x] Süreç yaşam döngüsü: süreç grubu, her çıkış yolunda durdur/bekle/boruları kapat; zaman aşımları; hız testi bütçesi
- [x] Güncelleyiciler işlem bütünlüklü (`update.sh` çalıştırılarak doğrulandı, `update.ps1` yazıldı ama çalıştırılamadı)
- [x] Ortak ağ bağlamı (proxy her çağrıda), `--ignore-config`, vekil sunucu kimlik bilgisi maskeleme
- [x] Ayar doğrulaması, atomik kayıt, geri alma, bozuk config'in kenara alınması, `config_version`
- [x] Arşiv dosya adları güvenli kimlikten; kanal/sekme, `/live`, YouTube dışı URL sınıflandırması
- [x] Sonuç modeli (`outcome.py`), `planning.py` ayrıştırması, atlama yoklamasında iptal/ban
- [x] Arşiv denetimi/onarımı (`a` ya da `downloader.py audit`; önizleme + yedek + `--apply`)
- [x] Tahmin: sınırsız satırı, ses geçici alanı, en az/beklenen bekleme, hız testi kapatma
- [x] Terminal: renksiz yönlendirilmiş çıktı, genişliğe sığan paneller, doğal Türkçe, ses biçimi adı
- [x] README, CHANGELOG, `settings.example.json`, bu dosya

## Doğrulanamayanlar (kalan gerçek iş)
- [ ] **Windows**: `update.ps1`, `install.ps1`, `Run.bat`, Windows süreç ağacı durdurma (`CTRL_BREAK` + `taskkill /T /F`) hiç çalıştırılmadı (bu ortamda pwsh/Windows yok). Yalnızca kararları birim testli.
- [ ] **macOS**: hiçbir şey çalıştırılmadı.
- [ ] Gerçek YouTube indirmesi yapılmadı (izin gerekir); altyazı/kapak/parça davranışları yerel üretilmiş medya ve yerel HTTP ile denendi.
- [ ] `ArchiveComplete`: YouTube'un gerçek altyazı/kapak listeleriyle bir kez denenmeli (özellikle "en iyi kapak 404" durumunda daha düşüğe düşüp tamamlanması).
- [ ] CI'da ffmpeg kurulumu (`continue-on-error`) ve `.sha256` varlığı bir sürüm etiketinde denenmeli.
- [ ] Eski arşivlerdeki yanlış kayıtlar (aynı başlık çakışması, başarısız son işleme) otomatik onarılmaz; `downloader.py audit` yalnızca yolu/kimliği bilinenleri kanıtlayabilir, kimliksiz eski dosyalar "denetlenemedi" çıkar.
- [ ] Bit hızı tablosu değeri kararı (PR #5 merge edildi, karar açık kaldı): tablo gerçek `tbr` değerlerinin ~3,5–4 katı.
- [x] **Git:** `main` tek dal; çalışma commit'lendi, yerel yan dallar silindi.
- [x] **Karar (ikinci karar iptal):** `run.sh` açılışta güncelleme *denetlemez*; otomatik güncelleyici erteleme kararı geçerli. Linux/macOS'ta güncelleme istek üzerine (`bash update.sh`), Windows'ta `Run.bat` eskisi gibi sessizce denetler. Fark README'de belgeli.

## Test durumu
- 30 Eylül son çalıştırma: **1156 test geçti, 1 atlandı** (`unzip` kurulu değil), satır+dal kapsamı **%92** (incelemede 521 test / %86,19). Eski geçerli testler korundu; davranışı bilerek değişen birkaçı (varsayılan şablon, `--ignore-errors`, arşiv komutu, Türkçe sesli mod adı, hız/tahmin metinleri, ses geçici alanı) gerekçesiyle güncellendi.
- ruff, `ruff format --check`, `mypy ytdlp_app --ignore-missing-imports`, `scripts/check_version.py`, `bash -n` (run/install/update) temiz. wheel + sdist üretildi (`uv build --offline`), temiz sanal ortama kurulup AV1→H.264/AAC dönüşümü ve `audit` çalıştırıldı.
- Gerçek motorla (yt-dlp + ffmpeg, üretilmiş medya, ağsız) koşan sözleşme testleri: `tests/test_engine_contract.py`.
- `update.sh` gerçek bash + curl ile, tek kullanımlık kurulumda: `tests/test_update_sh.py`.

---

# Önceki durum — 29 Eylül 2026 (PR #5 ve sonrası için yukarıya bakın)

Arşiv modu ve taşınabilir çalışma ortamı `main`'e birleşti (PR #2, `ce7ba12`).
`en`/`en-orig` düzeltmesi de birleşti (PR #3, `8c9a90a`).
Henüz **tag ya da release yok**: otomatik güncelleyici release'leri çektiği için
yayın kararı ayrıca verilecek.

## Neler değişti

### Arşiv modu (yeni)
MP4 ve MP3'ün yanında üçüncü mod; silinme riski olan bir kanalı korumak için.

- **Her video kendi klasöründe:** `<Videos>/yt-dlp/<kanal>/<tarih> - <başlık> [<id>]/`
  - video: 1080p'ye kadar, bölümler ve metadata gömülü MKV
  - `.description`, `.info.json`, kapak resmi
  - Türkçe/İngilizce altyazılar (`.srt`)
- **Kanal adresi = kanalın tamamı:** Videos, Shorts ve Live sekmeleri iner; "tüm
  liste mi bu video mu" sorusu sorulmaz.
- **Kaldığı yerden devam:** arşiv dosyası kanalın gerçek kimliğiyle adlanır
  (`archives/channel_<UC…>_archive.txt`). `@isim`, `/channel/` ya da sekme
  adresi fark etmez; kanal adını değiştirse bile aynı arşivden devam eder.
  Parçalarından biri (altyazı, kapak) inmeyen video tamamlandı sayılmaz,
  sonraki çalıştırmada yeniden denenir.
- **Yavaş tempo:** istekler arası 1,5 sn, videolar arası 15–45 sn (rastgele),
  altyazı öncesi 5 sn, 10 yeniden deneme (sınırsız değil). Ayarlardan
  (`s` → *Arşiv modu beklemeleri*) değiştirilebilir.
- **Ban koruyucusu:** HTTP 429 ya da "bot olmadığını doğrula" görülünce indirme
  hemen durur, loga `[BAN-GUARD]` yazılır, kullanıcıya "birkaç saat bekle, aynı
  URL'yi tekrar gir" denir.
- **Yalnızca gerçek altyazılar:** programla gelen yt-dlp eklentisi
  (`ytdlp_app/plugins`) iki şeyi indirme başlamadan eler:
  - YouTube'un makine çevirileri (İngilizce videoya Türkçe çeviri gibi). Dünkü
    429 hatalarının sebebi bunlardı.
  - Aynı altyazının ikinci kopyası: YouTube orijinal otomatik altyazıyı aynı
    adresle hem `en` hem `en-orig` olarak listeliyor; yalnızca `en` kalır.
    Böylece video başına bir altyazı isteği daha az gider.

### Taşınabilir çalışma ortamı (Windows ve Linux)
- İlk açılışta Python, ffmpeg ve Deno program klasöründeki `runtime/` içine
  iner (her biri `runtime.lock`'taki SHA-256 ile doğrulanır). Yönetici izni,
  winget/apt ya da PATH değişikliği gerekmez.
- Klasör taşınabilir: USB belleğe ya da başka makineye kopyalanınca çalışmaya
  devam eder. İndirmeler varsayılan olarak `downloads/` klasörüne gider.
- yt-dlp haftada bir kendini günceller.
- macOS eskisi gibi Homebrew + `.venv` kullanır.

### Düzeltilen hatalar
- YouTube altyazıları hiç inmiyordu (`curl_cffi` eksikti → 429).
- Global yt-dlp olmayan makinelerde "yt-dlp bulunamadı" hatası.
- Windows'ta alt süreç çıktısı bozuk kodlanıyordu; ban koruyucusu YouTube'un
  bot uyarısını kaçırabiliyordu.
- Atlanan videolar raporu Türkçe arayüzde bile İngilizceydi.
- Yeni bir klonda `./run.sh` "Permission denied" veriyordu: `.sh` dosyaları
  çalıştırma izni olmadan commit'lenmişti.

### Gereksinim
- yt-dlp 2025.03.21 veya daha yenisi (altyazı eklentisi için). Taşınabilir
  kurulum her zaman en yenisini kullanır.

## Test durumu
- 346 test geçiyor; ruff, format ve mypy temiz.
- CI: Windows, macOS, Ubuntu × Python 3.11/3.12/3.13 yeşil.
- **Gerçek indirme** (tek izinli test videosu:
  https://www.youtube.com/watch?v=izx6nkLpoOA):

  | Deneme | Sonuç | Sebep → çözüm |
  |---|---|---|
  | 1 — 27 Eylül | ❌ `tr` altyazıda 429 | `curl_cffi` eksikti → eklendi |
  | 2 — 27 Eylül | ❌ `tr` altyazıda 429 | `tr` makine çevirisiydi → eklentiyle elendi |
  | 3 — 28 Eylül | ✅ Başarılı | Tüm dosyalar indi, arşive kaydedildi |

  `en`/`en-orig` düzeltmesi 3. denemenin `info.json` verisiyle ağa çıkmadan
  doğrulandı (iki adres aynı; eklenti yalnızca `en`'i bırakıyor).

## Açık işler
- [x] `en`/`en-orig` düzeltmesini `main`'e almak (PR #3)
- [x] `.sh` dosyalarına çalıştırma izni
- [ ] Disk alanı kontrolü + çözünürlük sınırı: tasarımı konuşuldu, spec ve
      uygulama yeni bir oturumda yapılacak
- [ ] Release ZIP'i Windows'ta `Compress-Archive` ile paketleniyor; ZIP'ten
      çıkan `.sh` dosyalarının çalıştırma izni yine kaybolabilir (README'de
      `chmod +x *.sh` notu var). Release kararıyla birlikte ele alınacak.
- [ ] Windows'ta gerçek bir arşiv indirmesi (kurulum ve açılış test edildi,
      arşiv indirmesi yalnızca Linux/WSL'de denendi)
- [ ] **Sonraya bırakıldı:** otomatik güncelleyici ve ilk release kararı.
      O zamana kadar tag ya da release yayınlanmayacak.

## Kurallar
- Testlerde yalnızca yukarıdaki video kullanılır; kanaldan başka hiçbir şey
  indirilmez.
- Tag ya da release yalnızca açık onayla yayınlanır.

## Boyut tahmini, disk kontrolü ve çözünürlük sınırı
Dal: `feat/disk-space-and-resolution` · Spec: `docs/superpowers/specs/2026-09-29-disk-space-and-resolution-design.md` · Plan: `docs/superpowers/plans/2026-09-29-disk-space-and-resolution.md`

- [x] Spec yazıldı ve onaylandı
- [x] Plan yazıldı
- [x] Yeni metinler (`en.json`, `tr.json`)
- [x] Kanal düzleştirme hatası: önce test, sonra düzeltme (`playlist.py`)
- [x] `estimate.py` (hesap ve biçimlendirme)
- [x] `speedtest.py` (ağ hızı ölçümü)
- [x] `max_height` ayarı, `s` menüsü, `settings.example.json`
- [x] Format seçicileri ve `CommandBuilder.set_max_height`
- [x] `preflight.py` (liste sarmalayıcı, tablo, çözünürlük sorusu, disk kontrolü)
- [x] `session.py` entegrasyonu; `resolve_channel_id` kalktı
- [x] README, CHANGELOG
- [x] pytest / ruff / mypy temiz (346'nın altına düşmeden)
- [x] Gerçek deneme (izinli video): MP4, MP3, arşiv tek video
- [x] PR açıldı: #5 (merge kullanıcıda)

### Bu işte bulunanlar
- Kanal düzleştirme hatası doğrulandı: çıplak kanal adresinde `fetch_playlist_entries` 3 video yerine 2 sekme sayıyordu (`['videos-tab', 'shorts-tab']`). `fetch_listing` özyinelemeli düzleştiriyor; açılmamış `YoutubeTab` kalıntıları sayılmıyor.
- Format seçici motoru (ağsız, yt-dlp'nin kendi `build_format_selector`'ı ile) doğruladı: `/b` yedeğine de sınır koymak sınırı tutuyor (yalnızca 2160p birleşik akışı olan videoda eski seçici 2160p indirirdi, yenisi hiçbir şey indirmez). Yüksekliği bilinmeyen video-only akışlar eskiden de yeni seçicide de "format yok" verir. Arşivin sabitlenmiş komut testindeki seçici metni bilinçli olarak `bv*[height<=1080]+ba/b[height<=1080]` oldu.
- **Gerçek deneme (izinli video, izole `XDG_DATA_HOME`, 29 Eylül):** MP4 Kalite/MKV 1440p (yalnızca bu indirme; ayara yazılmadı) ✅ · MP4 Uyumluluk (soru yok, iki aşamada `[height<=1080]`; Aşama 1'de YouTube'dan `HTTP 403`, Aşama 2 devreye girip MP4'ü üretti — Deno'suz ortam, değişiklikten bağımsız) ✅ · MP3 ✅ · Arşiv tek video (çözünürlük sorusu, komutta `[height<=1080]`) ✅ · "Varsayılan olarak kaydet" (`settings.video.max_height: 1440` config'e yazıldı) ✅.
- **Gerçek ortamda doğrulanmadı** (yalnızca fixture/mock): tahmin tablosu, disk kontrolü, süre uyarıları, liste ve kanal akışı, hız testi. İzinli tek video tek video olduğu için tabloya hiç girmiyor.
- **Bit hızı tablosu yüksek — yaklaşık 3,5–4× (tek örnek, izinli video):** gerçek `tbr`: 1080p avc1 1756 / vp9 1516, 1440p vp9 3151, 2160p vp9 6912 kbit/sn; ses opus ~112–126, m4a 129. Tablo (6000/12000/30000 + 160) yalnızca YouTube'un "premium" akışlarıyla (312/617 ≈ 5,8 Mbit/sn; 628 ≈ 30 Mbit/sn) örtüşüyor. Spec'e sadık kalındı; değer kararı kullanıcıda.
- `ruff format` artık Markdown içindeki Python bloklarını da biçimlendiriyor; plandaki kısmi kod parçaları bozuluyordu, `text` bloğuna çevrildi.
- Arşiv başlık satırındaki sabit "en fazla 1080p" metni sınırdan bağımsız hale getirildi (`archive_desc`).
- `mypy ytdlp_app` bayraksız çalıştırılınca eklentideki eksik yt-dlp stub'u yüzünden 1 hata veriyor; CI komutu `--ignore-missing-imports` ile temiz (değişiklikten bağımsız).
