# Kod yapısı

Capri iki parçadan oluşur: Python tarafı (`src/`) oyun dosyalarını okuyup yazar ve çeviriyi yapar, web arayüzü (`web/`)
pywebview penceresinde çalışır. Arayüz Python'a yalnızca `src/app_modern.py` içindeki `CapriBridge` köprüsünden ulaşır.

```
Capri.pyw            uygulamayı başlatır (src/app_modern.py)
build_exe.py         PyInstaller ile dist/Capri-win64.zip üretir; --lock kilit dosyasını yeniler; --audit bilinen açıkları sorar
requirements*.txt    core: uygulamanın kütüphaneleri, dev: test ve derleme araçları, lock: hepsi özetleriyle (kurulum ve
                     derleme bundan), requirements.txt: yerel modellerle birlikte geliştirme
src/                 uygulama kodu (aşağıda)
web/                 arayüz: index.html, app.js, app.css, i18n.js, OCR pencereleri (ocr_*.html ve .js), mascot/ görselleri.
                     Sayfalar yalnızca bu klasördeki betikleri çalıştırır (Content-Security-Policy): satır içi betik yazılmaz.
                     Pencere app.js'teki openDialog (evet / hayır sorusu: askYesNo) ile açılır: ad, odak, Tab ve Esc oradan gelir
data/                sözlükler (glossary*.json, terms.json) ve hazır arayüz dilleri (ui_lang/)
assets/              simge ve bildirim sesleri
tests/               pytest testleri; tests/data küçük örnek oyun dosyaları
bench/               çeviri modellerini ve yazı okuyucuları karşılaştıran ölçüm betikleri, satırları ve sonuçları
                     (bench/README.md); kendi oyun karelerin bench/local/ içinde durur, depoya girmez
docs/                yol haritası, imza politikası, optimizasyon denetimi, README görselleri (media/)
```

Kullanıcı verisi (`portable_cache/`), indirilen modeller (`model*/`, `models_llm/`,
`models_ocr/`), çalışma ortamları (`runtime/`,
`tools/`) ve derleme çıktıları (`dist/`, `build/`) depoya girmez (bkz. `.gitignore`).

## src/

**Uygulama**

| Modül | Görevi |
|---|---|
| `app_modern.py` | Pencereler, arayüz köprüsü (`CapriBridge`), proje açma, arka plan görevleri, sürüm ve yenilikler listesi. Köprünün diğer parçaları aşağıdaki sınıflardır; yeni bir sayfa ya da özellik ayrı bir parça olarak eklenir |
| `game_analysis.py` | `GameAnalysis`: satır sayısı, süre ve maliyet, çevrilemeyenler, kapsam denetimi; sonuç oyunun parmak iziyle saklanır |
| `translation_job.py` | `TranslationJob`: "Çeviriyi başlat"tan sonuca giden yol; ön denetimler, yarıda kalan işi sürdürme, satırları motora gönderme, orijinale dönme |
| `engine_steps.py` | `EngineSteps`: Ren'Py, Unity, Unreal ve RPG Maker'da yedek alıp oyuna yazma, editörde düzeltilenleri yeniden uygulama |
| `translation_queue.py` | `TranslationQueue`: birden çok oyunu sırayla çevirme |
| `renpy_quality_steps.py` | `QualitySteps`: çeviriden sonra şüpheli satırları bulup düzelttirme |
| `game_launch.py` | `GameLaunch`: oyunu açma, hata günlüğünden onarma, BepInEx ve yedek font kurma |
| `learned_memory.py` | `LearnedMemory`: ortak çeviri belleği, kullanıcının düzeltmeleri, metin kutusu sınırları |
| `ui_language.py`, `ui_channel.py` | Arayüz dili (`UiLanguage`); günlük, ilerleme ve bildirimleri arayüze toplu iletme (`UiChannel`) |
| `app_settings.py` | Varsayılan ayarlar, kayıtlı ayarları okuma ve yazma |
| `game_detect.py` | Klasördeki oyunun motorunu, kökünü ve adını bulma; hızlı satır tahmini; güncelleme damgası; dosya seçerek çeviri için metin dosyaları |
| `file_engines.py` | `FileEngines`: TyranoScript, KiriKiri, Godot, RPG Maker 2000 / 2003 ve WOLF RPG'de analiz, çeviri ve oyuna yazma adımları |
| `engine_settings.py` | `EngineSettings`: Çeviri motorları ve Yerel modeller sayfaları (anahtarlar, model seçimi, bağlantı denemesi, indirme), ekran kartı hızlandırması |
| `backup_actions.py` | `BackupActions`: Yedekler sayfası, orijinale dönme |
| `patch_sharing.py` | `PatchSharing`: yama dışa / içe aktarma, tanılama dosyası |
| `json_translator.py` | `JsonTranslator`: "Metin ve dosya" sayfasındaki JSON ve altyazı çevirisi |
| `library_scan.py` | `LibraryScan`: bilgisayardaki oyunları arama ve önerme |
| `startup.py` | `Startup`: pencere açılınca yapılanlar, uygulamanın güncellenmesi |
| `screen_translation.py` | Ekran çevirisi köprüsü (`ScreenTranslation`, CapriBridge'in parçası): alan seçme, oyun penceresi, altyazı alanı önizlemesi, canlı izleme, kayıtlı oyunlar, yazı okuyucu seçimi, kısayollar |
| `translation_editor.py` | Çeviri Editörü köprüsü (`TranslationEditor`, CapriBridge'in parçası): sorun türüne göre süzme, onaylama, komşu satırlar, düzenleme ve geri alma, incelenmelileri düzeltme, bul ve değiştir, tutarsızlıklar, CSV / TMX alışverişi |
| `project_glossary.py` | Oyuna özel sözlük köprüsü (`ProjectGlossary`, CapriBridge'in parçası): terimler, karakter kartları, öneri ve onayı, hitap ve notlar; çeviriye ve Editör'e giden oyun bilgisini kurar (`_brief`, `_line_brief`) |
| `previous_version.py` | Oyunun başka klasördeki önceki sürümünü ortak diyaloglardan tanıma ve çevirisini yeni klasöre alma (`PreviousVersion`, CapriBridge'in parçası) |
| `project_store.py` | Projenin yerel dosyaları: `DATA_DIR`, önbellek / sözlük / inceleme / onay / satır bilgisi / geri alma / kalite editörü yolları, JSON okuma ve güvenli yazma |
| `game_terms.py` | Oyuna özel terim kuralları (`TermRules`): sözlükteki adların çeviride korunup korunmadığı |
| `engine_catalog.py` | Oyun motorlarının ve çeviri modellerinin adları, sınıfları (yerinde yazan motorlar, bulut / yerel modeller) |
| `paths.py` | Uygulama klasörleri (taşınabilir önbellek, kaynaklar) |
| `shipped_glossaries.py` | Pakette gelen sözlükleri kullanıcının kopyasıyla birleştirme: yeni terimler eklenir, kullanıcının değiştirdiği, eklediği ve sildiği kalır |
| `pinned_tools.py` | Sonradan indirilen yardımcı araçların (repak, retoc, BepInEx, XUnity) sabit sürümü, boyutu ve SHA-256 özeti; yeni sürüme geçmek için yalnızca burası değişir |
| `library.py` | Proje kütüphanesi ve oyun kapakları |
| `game_scanner.py` | Bilgisayardaki oyunları bulma (Steam, Epic, özel klasörler); oyun açık mı (running_under) |
| `backup_system.py` | Yazmadan önce yedek alma ve geri yükleme; yarım kalan yedeği, yarıda kesilen yazmayı ve oyun güncellemesini tanıma |
| `fileio.py` | Güvenli (atomik) dosya yazma ve diske işlenmiş kopyalama; dışarıdan gelen yolun klasörün içinde kaldığını denetleme (`safe_rel`, `inside`); bozuk arşivin her hatasını ValueError'a indirme (`parsing`); sıkıştırılmış veriyi boy sınırıyla açma (`inflate`) |
| `download.py` | Dosya indirmenin tek yolu: https, zorunlu SHA-256, boyut sınırı, yarım dosyayı silme ya da büyük dosyada kaldığı yerden sürme (`resume=True`; durduran hatanın `kept` alanı inen bölümün kaldığını söyler) |
| `swallowed.py` | Atlanan hatanın teknik günlükteki izi: düşse de işi durdurmayan adımın `except`'inde `swallowed.note("ne yapılıyordu")` |
| `processes.py` | Yardımcı programları (oyunun motoru, repak, PowerShell, nvidia-smi) penceresiz ve süre sınırıyla çalıştırma; Windows araçları yalnızca sistem klasöründen |
| `file_journal.py` | Birden çok oyun dosyasını birlikte değiştiren işlerin kaydı: iş yarıda kalırsa oyun açılınca önceki hâline döner. Böyle yeni bir iş `guarded(...)` içinde yapılmalı |
| `archive_unpack.py` | Oyun arşivini klasöre açma ve geri koyma (RPG Maker ve WOLF ortak) |
| `progress.py` | Süre ve maliyet tahmini |
| `updater.py` | Yeni sürümü denetleme, indirme ve doğrulama |
| `update_install.py` | İndirilen sürümü yerine koyma (`install_staged`), eski sürümün `_internal/` içinde kalan dosyalarını silme, yarıda kalan güncellemeyi açılışta geri alma (`resume`). Öteki modüllerden önce çalışır: yalnızca standart kütüphaneyi kullanan modülleri içe aktarabilir |
| `user_errors.py` | Hataları kullanıcının anlayacağı dile çevirme; olduğu gibi gösterilen beklenen hata (`UserError`) |
| `secrets_store.py` | API anahtarları için Windows Kimlik Bilgisi Yöneticisi; anahtarı maskeleme ve günlükten ayıklama |
| `single_instance.py` | Aynı kurulumun ikinci penceresini engelleme |
| `taskbar.py` | Görev çubuğu simgesinde ilerleme |
| `patch_safety.py` | Başkasından gelen `.capripatch` dosyalarının denetimi |
| `i18n.py`, `i18n_en.py`, `languages.py` | Arayüz dili ve desteklenen hedef diller; dile göre büyük / küçük harf (Türkçede i ↔ İ), aramada I / İ / ı / i ayrımını kaldırma (`search_key`; arayüzde `fold`); metnin dilini tanıma (`identify`, `spoken`); oyunun dil seçim listesindeki adlar (language_names: modele gitmez, kaynak dilin adı hedef dilin adı olur) |

**Çeviri**

| Modül | Görevi |
|---|---|
| `engine_common.py` | Ortak motor: OPUS-MT / NLLB (CTranslate2 veya PyTorch), önbellek, etiket koruma, nidalar, yazı tipi harf denetimi (FontChecker) |
| `font_tables.py` | Yazı tipi dosyası okuyucu (TTF / OTF / WOFF): tablolar, karakter → glif (cmap), harf genişlikleri (hmtx); harf denetimi ve satır ölçüsü bunu kullanır |
| `providers.py` | Çeviri sağlayıcıları (yerel modeller, Ollama, Gemini, OpenAI) ve model indirme; bulut çevirisi (translate_with_cloud: paralel istekler, cloud_parallel); istek gövdeleri (`openai_payload`, `claude_payload`, `gemini_payload`) hem anlık hem yarı fiyatlı istekte kullanılır |
| `half_price.py` | Yarı fiyatlı toplu istek (Gemini, OpenAI, Claude): gönderme, bekleyen işin dosyası (önbelleğin yanında `.batch`), yanıtı alıp denetleme, iptal. Yanıt beklenirken `Waiting` fırlatır |
| `half_price_jobs.py` | Yarı fiyatlı isteğin köprü parçası (`HalfPriceJobs`): fiyat onayı, projedeki bekleme durumu, arka planda denetleme, iptal |
| `cloud_providers.py` | Ek bulut sağlayıcıları |
| `gemini_translate.py` | Gemini ile toplu çeviri (bütün motorların Gemini yolu): model ve anahtar sırası, kota, koşut istekler, yanıtı denetleyip yeniden isteme |
| `cloud_models.py` | Bulut modelleri tablosu: önerilen modeller, kapanış günleri ve yerine geçenler, fiyatlar, modele uygun istek ayarları. Sağlayıcı model kapatınca ya da fiyat değiştirince yalnızca burası güncellenir |
| `cloud_request.py` | Ortak istek kuralları: reddedilen ayarı uyarlayıp yeniden deneme, hata türleri (`CloudError`: anahtar, bakiye, kota, model, bekleme, içerik kuralı), sağlayıcının istediği bekleme süresi |
| `batch_request.py` | Modele giden paket: numaralı satır biçimi (`ask`, `answers`) ve paketin bağlamı (`BatchContext.note`: yalnızca pakette geçen terimler ve karakterler, konuşan, kısa metnin yeri, komşu satırlar; her bölümün harf sınırı var). Bütün sohbet modelleri bunu kullanır; yeni bir yol da kullanmalı |
| `local_llm.py` | Dahili yerel model sunucusu (llama-server + GGUF; her açılışta yeni anahtar, ortam değişkeniyle verilir); satır satır çeviren modellerde satırlara bölünmüş cümleyi birlikte çevirme; model kitaplığı (`CATALOG`), öneri (`recommend`: belleğe sığanların en iyisi), yenisi çıkan modeli gizleme (`offered`) |
| `gpu_runtime.py` | OPUS-MT / NLLB çalışma ortamının (CTranslate2, cuBLAS, PyTorch) kurulumu; yarım kalan PyTorch indirmesini bulma ve silme |
| `text_fit.py` | Metin kutusuna sığma: genişlik ölçüsü (RPG Maker MV/MZ'de oyunun yazı tipi dosyasından harf genişlikleri), RPG Maker mesajlarının pencereye göre satır / sayfa düzeni (eklentilerin pencere ayarları dahil), sabit satırlı mesajlara dağıtma; kendiliğinden kaydırmayan motorlarda (WOLF) kaynaktan ölçülen genişlik / satır sayısına kaydırma |
| `translation_check.py` | Çıktı denetimi: başka alfabe karışan ya da kaynak dilde kalan satırlar başka modelle yeniden çevrilir; bozulmuş sözcük (ek uyumu, harfi değişmiş ad, oyun sözlüğünde tek seferlik eş) içeren satırlar yeniden istenir; ek uyumu bozukluğu kurala göre onarılır (repair_suffixes); model başına hata oranı (sık bozan model sona); çevrilemeyen satırların sondaki küçük partili yeniden denemesi (RETRY_BATCH), nedenleri (`Failed` kümesi, failure_summary) |
| `coverage_scan.py` | Motordan bağımsız "gözden kaçan metin" taraması: oyunun dosyalarında olup çeviriye alınmayan kaynak dil cümleleri (analizde ve çeviri sonunda) |
| `text_discovery.py` | Çevrilecek metni bulma: cümle puanı, kanal kararı, oyunun okuduğu metin dosyaları, iki dilli dizgiler, kapsam denetimi (motordan bağımsız) |
| `untranslated.py` | Çevrilemeyen içeriğin listesi (şifreli dosya, okunamayan biçim, resimdeki yazı, okunmayan yerdeki cümleler). Okuyamadığı dosyayı gören modül `note(...)` ile bildirir; sonuç ekranındaki "Çevrilemeyenler" bölümü buradan gelir |
| `image_text.py` | Oyunun açıkta duran resimlerinden örnek alıp yazı arama (Windows OCR); yalnızca "Çevrilemeyenler" listesi için |
| `runtime_log.py` | Oyun açıldıktan sonra motorun günlüğünden çeviriyle ilgili hataları okuma (Unity, Godot, Unreal, KiriKiri ve oyun klasörüne düşen hata dosyaları). Yalnızca Capri'nin değiştirdiği dosyayı anan ya da dosya bozukluğu bildiren satırlar sayılır |
| `unchanged.py` | Aynen kalan satırlar: oyunun kendi çevirilerine bakarak ad ile sıradan sözcüğü ayırır (`Judge`), yeniden istenecek satırları seçer (`outdated`), çalışma sonunda aynen dönenleri bir kez daha sordurur (`untranslated`) ve ikinci kez aynen gelenleri belleğin yanındaki `.asked` dosyasına yazar (`remember`). Dört çeviri yolu da bunu kullanır; yeni bir yol da kullanmalı |
| `menu_terms.py` | Hazır Türkçe menü sözlüğü (ortak + motora özel ekler). Türkçe dışındaki hedefte boştur; başka hedefin belleğine eskiden yazılmış Türkçe karşılıkları da temizler |
| `translation_plan.py` | Çeviri planı: deneme sınırı, dosya seçimi (`exclude`), karma motor ve çalışmanın bağlamı (`brief`: terimler, karakterler, satır sırası); bütün çeviri yolları modele göndermeden önce uygular. Yazılamayan dosyalar da burada toplanır (`not_written`) |
| `line_checks.py` | Satır denetimleri: sayı farkı, cümle sonu, aşırı uzunluk; `LineReview` bunları etiket, terim ve sığma denetimleriyle birleştirir, onaylı satırları bilir. Editör'ün sorun türleri (`KINDS`) burada tanımlanır |
| `characters.py` | Oyunun karakterleri: Ren'Py ve RPG Maker'dan ad tarama, betikteki diyaloglar ve konuşanlar, özel ad ile rol adını ("Mom") ayırma |
| `term_proposals.py` | Çeviriden önceki karakter ve terim önerisi: sık geçen adları toplama, modele sorulan istek ve yanıtının denetimi |
| `editor_tools.py` | Editör araçları: bul ve değiştir (etiketlere dokunmaz), tutarlılık grupları, TMX alışverişi (sözlük terimi grupları `game_terms.TermRules.groups`) |
| `standalone_patch.py` | Capri'siz yama: değişen/eklenen dosyalar + uygulama ve geri alma betikleri (zip) |
| `font_preview.py` | Font önizlemesi: hedef dilin örnek satırı oyunun fontuyla (ve yedek fontla) |
| `fallback_font.py` | Eksik harfler için yedek font (Noto Sans): sabit sürümden doğrulamalı indirme |
| `ocr.py` | Ekran yakalama ve Windows OCR: pencere takibi, pencere seçip yalnız onu yakalama, okunan satırları sıraya ve paragrafa dizme (`OcrResult.rows` / `groups` / `paragraphs`), altyazı alanını bulma ve pencereye oranla saklama (`clean_area`, `area_pixels`), başka dilin paketinden karışan harfleri ayıklama (`fit_to_language`), yardımcı pencereyi göstermeden yerleştirme (`place_window`; pywebview'in `move` / `resize`'ı gizli pencereyi gösterir) |
| `ocr_pp.py` | İsteğe bağlı yazı okuyucu PP-OCRv6 (ONNX Runtime): sabit sürümden doğrulamalı indirme, yazı kutularını bulma, satırı harfe çevirme. Model `models_ocr/` içinde durur; okuyamadığı dillerde ve hatada Windows OCR kullanılır |
| `screen_watch.py` | Canlı izleme: akan yazının bitmesini bekleme (`TextSettler`), birden çok alan, yok sayılan alanlar, pencere taşınınca ya da kapanınca davranış (`AreaWatcher`) |
| `overlay.py` | Çeviriyi özgün yazının üstüne çizme: zemin ve yazı rengini kareden alma, sığdırma (`compose`), tıklamayı geçiren ve ekran yakalamaya girmeyen pencere (`Overlay`) |
| `ocr_profiles.py` | Oyun başına ekran çevirisi ayarı: izlenen ve yok sayılan alanlar, pencereyi exe adı ve başlıkla tanıma |
| `subtitles.py` | Altyazı dosyaları (.srt, .vtt, .ass) |

**Oyun motorları** — her motorun `engine_*.py` dosyası analiz, çıkarma ve yazmayı yürütür; yanındaki modüller dosya
biçimlerini okur.

| Motor | Modüller |
|---|---|
| Ren'Py | `engine_renpy.py`, `renpy_text.py` (tırnaklı metin, etiket koruma, önbelleği yazma; Gemini yolu ve kalite editörü de kullanır), `renpy_quality.py` (kalite editörü; diğer motorların önbelleğinde de çalışır), `renpy_compile.py` (oyunun kendi Ren'Py'siyle derleme denetimi), `rpa_archive.py` (.rpa okuma / yazma), `renpy_prepare.py` (şablon üretirken betikleri geçici açma ve yarım kalan hazırlığı onarma) |
| RPG Maker 2000 / 2003 | `engine_rpgm2k.py` (metin yerleri, satır düzeni, kodlama), `lcf_formats.py` (LCF dosyalarını okuma ve yalnızca değişen metni yazma) |
| RPG Maker | `engine_rpgmaker.py`, `rgss_archive.py`, `rgss_marshal.py` (XP / VX / VX Ace), `rgss_scripts.py` (XP / VX / VX Ace Ruby betiklerindeki metinler), `rpgm_fonts.py` (MV / MZ yedek font), `rpgm_scripts.py` (eklenti dosyalarındaki ve olay betiklerindeki metinler), `rpgm_slots.py` (MV / MZ veri dosyalarındaki metin yerleri; mesajlar tek birim), `rpgm_plugin_meta.py` (eklenti parametre / komut türleri), `rpgm_coverage.py` (kapsam denetimi) |
| Unity | `engine_unity.py` (oyun kodunun çalışırken ürettiği gün / ay adları dahil), `unity_typed.py` (tip bilgisiyle bileşen metinleri; Addressables paketleri dahil), `unity_i2.py`, `unity_localization.py`, `unity_catalog.py` (Addressables ikili kataloğundaki CRC kaydı), `unity_naninovel.py` (senaryolar, arayüz belgeleri, değişkenli satır taslakları), `unity_utage.py`, `unity_bepinex.py` (XUnity çeviri dosyası ve ayarı; Passthrough uç noktası), `bepinex_installer.py`, `unity_xunity.py` (XUnity dosya biçimi, düzenli ifade satırları, büyük/küçük harf biçimleri, oyunda görülüp çevrilmemiş metinler, sayısı değişen metinlerin kalıpları, oyunda hazır çeviri paketi) |
| Unreal | `engine_unreal.py` (motorun kendi editör metinleri `game_locres` ile ayrılır), `unreal_pak.py` |
| Godot | `engine_godot.py`, `godot_formats.py`, `godot_script.py`, `godot_resources.py` (.tres / .res kaynakları, Dialogic .dtl) |
| TyranoScript / KiriKiri | `engine_kag.py`, `kag_script.py` |
| WOLF RPG Editor | `engine_wolf.py`, `wolf_archive.py`, `wolf_formats.py` |
| Genel JSON | `engine_json.py` |
| Unity ve Unreal | `engine_texts.py` (satırları çevirmenin ortak yolu: önbellek, sözlük, yeniden isteme) |
| Bütün motorlar | `packed_text.py` (metnin içinde saklanan JSON: modele paketiyle gitmez, bozulmuş paket hiçbir yoldan yazılmaz) |
| Oyunun kendi veri dosyaları | `loose_text.py` (JSON, CSV, XML, Ink: Unity StreamingAssets ve Godot paketindeki dosyalar; yalnızca metnin yeri değişir, gerisi bayt bayt aynı kalır) |
| Ortak arşivler | `archives.py` (zip, package.nw, app.asar, xp3) |

## Güvenlik kuralları

Yeni kod da bunlara uyar; `tests/test_security.py` denetler.

- Diske inen her dosya `download.fetch` ile ve kodda yazılı SHA-256 özetiyle iner. İstisna, özeti yayınlandığı yerden
  (GitHub, PyTorch dizini) https ile okunan güncelleme paketi ve PyTorch'tur.
- Arşivden, yedek ya da kurulum kaydından, paylaşılan yamadan gelen yol `fileio.safe_rel` / `inside` geçmeden kullanılmaz:
  oyun klasörü başkasından gelmiş olabilir.
- Oyun arşivinin dizini `fileio.parsing` içinde çözümlenir: bozuk dosya yalnızca ValueError verir, oyunun kalanı okunur.
- Sıkıştırılmış veri `fileio.inflate` ile açılır (`zlib.decompress` değil): küçük dosya belleği dolduramaz.
- Geniş `except Exception` iz bırakır (`swallowed.note`) ya da nedeni satırında yazılıdır; `test_code_check.py` denetler.
- GitHub iş akışında kütüphane kuran iş depoya yazamaz; yazabilen iş (yayın) hiçbir şey kurmaz. Etiket gibi dışarıdan gelen
  metin komuta gömülmez, ortam değişkeniyle verilir.
- Başka bir program `processes.run` ile açılır; Windows aracının yolu `processes.system_tool` ile bulunur.
- Oyun klasöründeki resim `Image.open(..., formats=image_text.FORMATS)` ile açılır: nadir biçim okuyucuları çalışmaz.
- API anahtarı şifresiz (http) bağlantıyla yalnızca bu bilgisayara ya da yerel ağa gönderilir.
- CSV'ye yazılan hücre `patch_safety.csv_cell` geçer: tablo programı metni formül olarak çalıştırmaz.

## tests/

`tests/test_<modül>.py` dosyaları tek bir modülü sınar (`test_engine_renpy.py`, `test_wolf_archive.py` gibi). Birden
çok modülü uçtan uca sınayan özellik testleri konusuna göre toplanır: `test_features.py` (bulut çevirisi, editör,
yama paylaşımı), `test_ux.py` (hata yolları, süre tahmini, analiz), `test_quality_tools.py` (düzeltme belleği, sığma
denetimi, kuyruk), `test_resume.py` (denemeden sonra devam etme ve orijinale dönme, dosyaya yazan her motorda),
`test_roadmap.py` ve `test_roadmap2.py` (yol haritasından gelen özellikler). Arayüz testleri
(`test_ui_headless.py`) pencereyi gizli açar; ekranı, fareyi ya da klavyeyi kullanmaz. Yarıda kesilen işler
`power_cut.py` ile sınanır: elektriği istenen yazma adımında keser, diske işlenmemiş yazıları siler
(`test_interrupted_work.py`). `test_code_check.py` kodu, CSS parantezlerini ve sabit sürümleri denetler; `test_broken_archives.py`
arşiv okuyucularını kesilmiş ve değiştirilmiş dosyalarla, `test_ui_dialogs.py` pencereleri ve klavye odağını sınar; `test_english_target.py` İngilizceye
çeviriyi her motorda dener. `test_ui_access.py` her sayfada alan adlarını, yazı zıtlığını, hareketi azaltmayı ve duyuruları;
`test_unpack_limits.py` sıkıştırma sınırını, `test_download_resume.py` yarıda kalan indirmeyi sınar.
