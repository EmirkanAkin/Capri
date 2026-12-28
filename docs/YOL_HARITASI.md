# Capri — Yol Haritası

## Maskot
- **Kalan pozların kareleri:** Göz kırpma ve konuşma 30 pozun 6'sında var. Diğer 24 poz için de aynı çizimin göz
  kapalı / ağız açık hâlleri `web/mascot/`'a `<poz>_blink.webp` ve `<poz>_talk.webp` olarak konunca çalışır.

## Ekran çevirisi
- **Rusça ve Korece için PP-OCR:** İndirilen model bu dilleri okumuyor, Windows OCR kullanılıyor. PP-OCR'ın bu dillere
  ait ayrı modelleri `bench/ocr_compare.py` ile ölçülüp daha iyiyse eklenebilir.

## Motorlar ve modeller
- **Unreal metin tabloları (`.uasset`):** Denendi, bırakıldı. Unreal'ın kendi metin yapısı (FText, StringTable) dosyadan
  güvenle okunuyor ve `.locres` ile karşılığı gösterilebilir; ama dil dosyası olmayan gerçek oyunda asıl diyaloglar oyuna
  özel düz metin alanlarındaydı, okunabilenlerin çoğu sayı, yer tutucu ya da geliştirici notuydu. Düz alanları yazmak, paketi her motor
  sürümüne göre yeniden kurmayı gerektiriyor. Capri bu oyunlarda durumu söyleyip ekran çevirisini öneriyor.
- **Hy-MT2 1.8B (1,25 / 2 bit):** Bu küçük sürümler llama.cpp'de henüz birleşmemiş, yalnızca ARM işlemcilere yönelik
  çekirdeklere (PR #22836 ve #19357) dayanıyor. x86 / Vulkan desteği gelince kitaplığa eklenecek.

## Gerçek oyunda denenmesi gerekenler
Kod hazır ve testlerden geçiyor; satışta olan bir oyunda açıp bakmak gerekiyor.
- **Eksik harf için yedek font:** Unity (BepInEx + XUnity, Arial), RPG Maker MV / MZ (Noto Sans) ve Godot 3 (Noto Sans).
  Godot 3 yaması gerçek motorda henüz çalıştırılmadı.
- **BepInEx'siz Unity:** Eksik harfleri oyunun TextMeshPro atlasına doğrudan eklemek; biçim Unity sürümüne göre
  değiştiği için birkaç gerçek oyunla denenerek yapılmalı.
- **Motorlar:** Godot, TyranoScript (NW.js içindeki paket), KiriKiri (`patch.xp3`), WOLF RPG (veritabanı ve arşivi geri
  koyma), Unreal (şifresiz oyunda `~mods` yaması), RPG Maker şifreli arşivleri, Utage / I2 / Naninovel / PlayMaker
  (oyun içi görünüm).
- **XUnity sayı kalıpları:** Sayısı değişen metinler ("Gold: 1234") yalnızca sayı tutan düzenli ifade olarak
  yazılıyor ve tek değer kayıtları siliniyor; XUnity'nin bunu oyunda birebir eşleşmeden sonra uyguladığı bir oyunda
  görülmeli.
- **Bulut sağlayıcılarında paralel istek:** Aynı anda 3 istek (Groq / Cerebras 2, kendi sunucun 1); gerçek OpenAI,
  Claude ve DeepL anahtarlarıyla hız sınırına takılmadan hızlandığı ölçülmeli.
- **Yeni varsayılan bulut modelleri:** `gpt-6-luna`, `claude-haiku-5-5` ve `deepseek-flash` istekleri sahte sunucuyla
  denendi; gerçek anahtarla birer satır çevirip ayarların kabul edildiği görülmeli.
- **Karma motorda yerel LLM:** Kısa satırlar dahili yerel modelle (Hy-MT3 / MiLMMT) ya da Ollama ile çevrilebiliyor;
  kurulu bir modelle hız ve menü sözcüklerinin doğruluğu ölçülmeli.
- **Addressables paketindeki metinler oyunda:** İkili katalogla (`catalog.bin`) gelen paketler artık yerinde yazılıyor.
  Gerçek bir oyunun kopyasında yazılıp geri okundu; oyun açılarak bakılmadı. Çok büyük paketlerdeki metinler XUnity ile
  gösteriliyor; Naninovel'in bu yoldan yakalanması da gerçek bir oyunda denenmeli.
- **RPG Maker 2000 / 2003:** Açık kaynak EasyRPG Player ile denendi. Özgün `RPG_RT.exe` Türkçe harfleri Windows'un kod
  sayfasına göre çizer; Türkçe Windows'ta bir oyunla bakılmalı.
- **Godot 3 kaynak dosyaları (`.res`):** Godot 4.7 ile gerçek motorda denendi, 3.x sürümüyle denenmedi.
- **Unity'de dosya seçimi:** Sahne adları BuildSettings'ten okunuyor (tek paketli oyunda data.unity3d'nin içinden); gerçek bir oyunda
  adların doğru dosyaya düştüğü görülmeli.
- **Hedef dil İngilizce:** Her motorda küçük örnek oyunlarla denendi; gerçek bir Japonca oyun İngilizceye çevrilip oyunda
  bakılmadı.
- **Pencere yakalama:** Seçilen pencere PrintWindow ile okunuyor; çizimi boş dönen (özel tam ekran DirectX) oyunlarda
  ekrandaki yerine düşülüyor. Farklı oyunlarda denenmeli.
- **Çeviriyi yazının üstünde gösterme:** Çizim karelerle, pencere gizli açılarak denendi. Açık bir oyunda konumuna, titreme
  yapıp yapmadığına ve oyunun üstünde kalıp kalmadığına bakılmalı. Özel tam ekran oyunda görünmesi beklenmiyor.

## Yalnızca proje sahibinin yapabileceği
- **Kod imzalama:** SmartScreen uyarısını yalnızca güvenilir bir sertifika azaltır. SignPath Foundation (ücretsiz, açık
  kaynak) için gerekenler hazır: [imza politikası](KOD_IMZALAMA.md), kaldırma bilgisi, exe'de ad ve sürüm, sabit sürümlü
  derleme. Kalanlar: GitHub hesabında iki aşamalı doğrulama, signpath.org'dan başvuru. Kabul edilirse sürüm iş akışına
  imzalama adımı eklenir: imzasız paket `actions/upload-artifact` ile yüklenir, `signpath/github-action-submit-signing-request`
  ile imzalanır, sürüme imzalı dosya konur. Capri şifreli oyun arşivlerini açabildiği için SignPath başvuruyu
  koşullarına (koruma aşan araçlar) göre ayrıca değerlendirebilir.
