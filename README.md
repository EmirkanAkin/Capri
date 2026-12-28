<div align="center">

<img src="assets/capri.png" width="96" alt="Capri logosu">

# Capri

**Oyunları yapay zekâyla Türkçeye (ve 16 dile daha) çeviren masaüstü uygulaması.**

![Windows 10/11](https://img.shields.io/badge/Windows-10%20%7C%2011-0078D4?logo=windows&logoColor=white)
[![Son sürüm](https://img.shields.io/github/v/release/EmirkanAkin/Capri-Ceviri-Araci?label=son%20s%C3%BCr%C3%BCm&color=dfe86b)](https://github.com/EmirkanAkin/Capri-Ceviri-Araci/releases/latest)
[![Testler](https://github.com/EmirkanAkin/Capri-Ceviri-Araci/actions/workflows/test.yml/badge.svg)](https://github.com/EmirkanAkin/Capri-Ceviri-Araci/actions/workflows/test.yml)

<img src="docs/media/studio.png" width="860" alt="Capri Stüdyo sayfası">

</div>

## Neler yapar?
**Çeviri**
- **Tek tıkla:** Oyununu sürükle; motoru tanınır, dosyaları yedeklenir, çeviri oyuna yazılır.
- **Bulut ya da internetsiz:** Gemini, OpenAI, Claude, DeepL ve 11 bulut motoru daha; ya da bilgisayarında çalışan yerel
  modeller.
- **Bağlamı görür:** Sohbet modellerine satırı kimin söylediği, komşu satırlar, karakterler ve oyuna özel terimler de
  gider. Karakter ve terim önerileri sen onaylamadan kullanılmaz.
- **Önce dene:** Büyük oyunlarda ilk 300 satırı ya da yalnızca seçtiğin dosyaları çevir, oyunda bak, beğenirsen kaldığı
  yerden devam et.
- **Ücreti düşürür:** Çevrilen satır yeniden gönderilmez; oyunun yeni sürümü başka klasörde olsa da eski çeviri kullanılır.
  Gemini, OpenAI ve Claude'da acelesi olmayan çeviri yarı fiyatına yapılabilir.

**Oyunun güvenliği**
- **Kodlar korunur:** `{i}`, `[mc]`, `\C[3]`, `<color>` gibi kodlar bozulmaz; biçimi bozuk bir çeviri oyuna yazılmaz.
- **Geri alınır:** Her değişiklik tek tıkla geri döner. Hazırlık yarıda kesilirse oyun Capri'de yeniden açılınca onarılır.
- **Sonucu açıkça söyler:** Nelerin neden çevrilemediğini analizde gösterir; fontta olmayan harfler için yedek font önerir.

**Düzeltme ve paylaşma**
- **Editör:** Sorunlu satırları türüne göre ayırır, konuşanı ve komşu satırları gösterir. Satır onaylama, toplu
  bul-değiştir, modelleri karşılaştırma ve adım adım geri alma vardır.
- **Paylaşım:** Çevirini yama olarak ya da Capri'si olmayanlar için tek zip olarak ver; çeviri belleğini TMX olarak dışa aktar.

**Ekran çevirisi**
- Dosyası çevrilemeyen oyunlarda ekrandaki yazıyı okur. Akan yazının bitmesini bekler; çeviriyi istersen özgün yazının
  üstünde gösterir.
- Birden çok alan izleyebilir ve alanları oyun başına hatırlar. İsteğe bağlı PP-OCR (47 MB) yazıyı daha doğru okur ve
  bilgisayarında çalışır.

Arayüz dokuz dilde kullanılabilir; koyu ve açık teması, yazı boyutu ayarı ve tam klavye desteği vardır.

## İndir
1. **[Capri-win64.zip](https://github.com/EmirkanAkin/Capri-Ceviri-Araci/releases/latest/download/Capri-win64.zip)**
   dosyasını indir, istediğin klasöre aç ve **`Capri.exe`**'yi çalıştır. Kurulum gerekmez.
2. **Çeviri motorları**'na bir API anahtarı gir (Gemini'nin ücretsiz anahtarı yeter) ya da **Yerel modeller**'den
   internetsiz bir model indir.
3. Oyununu Stüdyo'ya sürükle ve **Çeviriyi başlat**'a bas.

Güncellemeler uygulamanın içinden gelir. Capri henüz kod imzalı değil; SmartScreen uyarısında
**Ek bilgi → Yine de çalıştır** de ([kod imzalama politikası](docs/KOD_IMZALAMA.md)).

### Kaldırma
1. Oyunların eski hâline dönsün istiyorsan önce **Yedekler**'den geri yükle. Yedekler oyunların kendi klasöründe durur;
   çeviri kalsın istiyorsan bu adımı atla.
2. API anahtarı kaydettiysen **Çeviri motorları**'ndan sil. Anahtarlar Capri klasöründe değil, Windows'un Kimlik
   Bilgisi Yöneticisi'nde durur.
3. Capri'yi kapatıp klasörünü sil. Ayarlar, çeviri belleği ve indirilen modeller de bu klasördedir.

## Desteklenen oyunlar
Hedef dil Türkçe, İngilizce ya da 15 dilden biri olabilir. Kaynak dil metinden kendiliğinden algılanır.

| Motor | Ne çevrilir |
| --- | --- |
| **Ren'Py** | `.rpy`, `.rpyc`, `.rpa`; Türkçe font yaması, derleme denetimi |
| **Unity** | Metin dosyaları (JSON, CSV, XML dahil), Unity Localization, I2, Utage, Naninovel; gerekirse BepInEx ile anlık çeviri |
| **Unreal Engine 4/5** | `.locres` (`.pak` ve IoStore içinde de) |
| **RPG Maker MV / MZ / XP / VX / VX Ace** | Diyaloglar, seçenekler, veritabanı, eklenti metinleri, şifreli arşivler |
| **RPG Maker 2000 / 2003** | Diyaloglar, seçenekler, veritabanı |
| **Godot 3 / 4** | Çeviri tabloları, sahne ve betik metinleri, kaynak ve diyalog dosyaları (Dialogic, Dialogue Manager, Ink) |
| **TyranoScript · KiriKiri · WOLF RPG** | Senaryolar, seçenekler, veritabanı, şifreli arşivler |
| **Diğer** | JSON dil dosyaları, `.srt / .vtt / .ass` altyazılar |

Dil dosyası olmayan Unreal oyunları gibi dosyası çevrilemeyen oyunlarda Capri bunu söyler ve ekran çevirisini önerir.

## Görünüm
| Editör | Çeviri motorları |
| --- | --- |
| <img src="docs/media/editor.png" alt="Editör"> | <img src="docs/media/providers.png" alt="Çeviri motorları"> |
| **Ekran çevirisi** | **Maskot Capri ile tur** |
| <img src="docs/media/ocr.png" alt="Ekran çevirisi"> | <img src="docs/media/tour.png" alt="Maskot Capri ile tanıtım turu"> |

## Maskot Capri
<p>
<img src="web/mascot/selam.webp" width="120" alt="Capri selam veriyor">
<img src="web/mascot/bak.webp" width="120" alt="Capri bir yeri gösteriyor">
<img src="web/mascot/kalem.webp" width="120" alt="Capri kalemle düzeltiyor">
<img src="web/mascot/basardik.webp" width="120" alt="Capri seviniyor">
</p>

İlk açılışta, ilk oyunu ekleyince ve her sayfada Capri kısa bir turla neyin nerede olduğunu gösterir. Anlatılana
uyan 30 pozu var; tıklayınca pozu değişir. Turları başlıkların yanındaki **?** ile ya da Rehber'den yeniden
açabilirsin.

## Güvenlik ve gizlilik
- Oyun dosyaları değişmeden önce yedeklenir; Yedekler'den tek tıkla orijinale dönülür.
- Metinler yalnızca seçtiğin motora gider; yerel modellerde bilgisayarından çıkmaz. Capri kullanım verisi toplamaz
  ([gizlilik](PRIVACY.md)).
- API anahtarları Windows'un Kimlik Bilgisi Yöneticisi'nde durur; arayüzde ve günlükte yalnızca maskeli görünür.
- Ek araçlar (BepInEx, yerel model ortamı, yedek font…) yalnızca gerektiğinde, onayınla ve resmî kaynaklarından iner.

## Geliştirme
```bash
git clone https://github.com/EmirkanAkin/Capri-Ceviri-Araci.git
cd Capri-Ceviri-Araci
pip install --require-hashes -r requirements-lock.txt   # Python 3.11, denenmiş kesin sürümler
pythonw Capri.pyw                   # kaynak koddan çalıştır
python -m pytest -m "not slow"      # testler ve kod denetimi
python build_exe.py --zip           # dist/Capri-win64.zip
```
Kodun haritası: [docs/KOD_YAPISI.md](docs/KOD_YAPISI.md) · Yol haritası: [docs/YOL_HARITASI.md](docs/YOL_HARITASI.md)

## Lisans
[MIT](LICENSE) · [Üçüncü taraf bildirimleri](THIRD_PARTY_NOTICES.md) · [Değişiklikler](CHANGELOG.md) ·
Yazar: [EmirkanAkin](https://github.com/EmirkanAkin)
