# Model karşılaştırması

`compare_models.py`, çeviri modellerini aynı satırlarda ve Capri'nin kendi istemiyle ölçer. Gemini'nin model sırası
(`src/providers.py`) ve yeni yerel modellerin kitaplığa girmesi (`src/local_llm.py`) bu sonuçlara dayanır. Sağlayıcı bir
modeli kapatınca ya da yenisi çıkınca yeniden çalıştırılır.

```
python bench/compare_models.py --gemini gemini-3.1-flash-lite,gemini-3.5-flash-lite --runs 2 --out C:/gecici/olcum
python bench/compare_models.py --local hymt3-7b --languages --out C:/gecici/olcum
```

Gemini ölçümü Capri'de kayıtlı anahtarı kullanır. Ücretsiz anahtarla para harcamaz ama günlük kotadan düşer (model ve tur
başına yaklaşık 4 istek). Betiğin başındaki açıklama bütün seçenekleri ve ölçülenleri anlatır.

## Satırlar

- `game_lines.json`: bu ölçüm için yazılmış 64 oyun satırı (etiketli, kısa, çok anlamlı sözcüklü). Her birinin yanında
  çeviride geçmesi gereken kökün kuralı var; hiçbiri bir oyundan alınmadı.
- WMT24++ İngilizce → Türkçe, 60 cümle. Betik çalışırken indirir.

## Bulut: 28 Aralık 2026

124 satır, Türkçe hedef. Sayılar tur başına ortalama; modelin ilk yanıtı ölçülür (Capri'nin yeniden denemeleri sayılmaz).

| Model | Tur | chrF++ | Gelmeyen | Bozuk etiket | Yanlış anlam | İngilizce kalan ya da yabancı metin | Sözlük dışı sözcük | Satır/sn | 1000 satır |
|---|---|---|---|---|---|---|---|---|---|
| gemini-3.1-flash-lite | 2 | **57,4** | 0 | 0 | 0 | 0 | 7,5 | 8,5 | 0,07 $ |
| gemini-3.6-flash (en az düşünme) | 1 | 55,4 | 0 | 0 | 0 | 0 | 14 | 1,3 | 0,38 $ |
| gemini-3.5-flash-lite | 2 | 54,0 | 0 | 0,5 | 1 | 1 | 16 | 6,3 | 0,12 $ |

- "Sözlük dışı sözcük" hata sayısı değildir: özel adlar da sayılır. Gözle bakınca 3.5-flash-lite'ta gerçekten bozuk
  sözcükler ("kollarıın", "Tск"), 3.1-flash-lite'ta yalnızca adlar ve seyrek çekimler çıktı.
- 3.6-flash bir denemede paketin tamamını İngilizce geri verdi; bu yüzden varsayılan sıraya alınmadı.
- 3.1-flash-lite 7 Mayıs 2027'de kapanıyor. Capri o gün kendiliğinden 3.5-flash-lite'a geçer.
- **Ölçülemeyenler:** gemini-3.8-flash yalnızca ilk denemede, biraz farklı bir cümle setiyle tamamlandı (55,9; 0,3 satır/sn),
  son sette yanıt vermedi. gemini-4-hydrogen iki kez zaman aşımına uğradı. gemma-4-31b-it "yoğunluk" yanıtı verdi.
  gemini-2.5-flash-lite yeni anahtarlara kapalı.
- Ücretli modeller (OpenAI, Claude, DeepSeek) ölçülmedi.

## Yerel: 28 Aralık 2026

Aynı 124 satır (1 tur), ayrıca 13 dilden 16'şar cümle. llama.cpp b12426 Vulkan, RTX 5070 12 GB, Q4_K_M. Hız 60 cümleyle,
ekran kartı belleği 8192 jetonluk bağlamla ölçüldü. Dört modelde de gelmeyen, etiketi bozuk ya da İngilizce kalan satır yok.

| Model | Türkçe chrF++ | 14 dil | Yanlış anlam | Sözlük dışı sözcük | Cümle/sn | İşlemcide | Bellek |
|---|---|---|---|---|---|---|---|
| Hy-MT3 7B | **57,3** | **52,8** | 4 | 9 | 1,26 | 0,15 | 6,0 GB |
| Hy-MT2 7B | 55,7 | 50,8 | 4 | 9 | 1,32 | | 5,6 GB |
| Hy-MT3 1.8B | 54,3 | 49,8 | 4 | 19 | 3,77 | 0,56 | 1,9 GB |
| Hy-MT2 1.8B | 50,3 | 46,7 | 10 | 18 | 3,82 | | |

- Hy-MT3 7B genel puanda en iyi ücretsiz bulut modeline yetişiyor. Deyimlerde ve bağlamı olmayan tek sözcüklerde onun
  gerisinde: "Bow" → "Eğil", "cost me an arm and a leg" → "canımı ve malımı aldı". Bulut modeli bu kurallarda hiç hata yapmadı.
- Hy-MT3 1.8B'nin sözlük dışı sözcüklerinin bir bölümü gerçekten bozuk ("omzlarına", "bulutın").
- Hy-MT3 7B'nin 28 katmanı ekran kartındayken (5,2 GB) hız 0,58'e, 24 katmanı oradayken (4,6 GB) 0,42'ye düşüyor. Bu yüzden
  6 GB kartlara Hy-MT2 7B, 8 GB ve üstüne Hy-MT3 7B önerilir. Gerçek bir 6 GB kartta denenmedi.

### Hy-MT istemi

Model kartındaki "ayraçları koru" istemi 1,8B'lik modellerde kullanılmaz hâlde: etiketli 24 satırın 12'sinde (Hy-MT3) ve
18'inde (Hy-MT2) model bu talimatı da çevirip yanıtın başına yazdı. Etiketler yerinde durduğu için eski ölçüm bunu sorunsuz
saymıştı. Düz istemle talimat hiç karışmadı; Türkçe ve Almanca 48 satırda model başına en çok bir etiket kayboldu, onu da
Capri satırı parçalara ayırarak kurtarıyor. Yeni bir model eklenirken yalnızca etikete değil, yanıtın uzunluğuna da bakılmalı.

# Yazı okuma (OCR) karşılaştırması

`ocr_compare.py`, ekran çevirisinin yazı okuyucularını aynı karelerde ölçer: harf hatası oranı (yanlış, eksik ve fazla
harflerin özgün yazıya oranı), hatasız kare sayısı ve kare başına süre. PP-OCR'ın Capri'ye eklenmesi bu sonuca dayanır.

```
python bench/ocr_compare.py --pp models_ocr/ppocrv6-small --out C:/gecici/olcum
python bench/ocr_compare.py --frames C:/karelerim --only-frames
```

## Kareler

- `ocr_lines.json`: bu ölçüm için yazılmış oyun cümleleri. Betik bunları altyazı şeridi, kontürlü yazı, el yazısı, piksel
  yazı gibi biçimlerde kendi çizdiği zeminlere yazar.
- `bench/local/`: gerçek oyunlardan kesilmiş kareler ve gözle yazılmış karşılıkları (`frames.json`). Telif nedeniyle depoya
  girmez; herkes kendi karelerini koyar (biçimi betiğin başında). Aşağıdaki sonuçta açık kaynak oyunların mağaza
  sayfalarındaki ekran görüntülerinden 17 kare var.

## Sonuç: 28 Aralık 2026

165 kare, harf hatası oranı (%). Windows OCR'da yalnızca Türkçe paket yüklüydü; işlemci Ryzen 5 7500F, 4 iş parçacığı.

| Kareler | Windows OCR | PP-OCRv6 small |
|---|---|---|
| Gerçek oyun kareleri (17) | 13,1 | **1,9** |
| İngilizce, bütün kareler | 14,0 | **0,7** |
| Almanca | 4,4 | **0,0** |
| Fransızca | 9,7 | **0,2** |
| İspanyolca | 11,7 | **0,0** |
| Japonca | paket yok | **0,3** |
| Çince (basit) | paket yok | **0,0** |
| Rusça, Korece | paket yok | okuyamıyor |
| Kare başına süre (ortanca) | **13 ms** | 58 ms |

- Gerçek karelerde hatasız okunan: Windows 3 / 17, PP-OCR 11 / 17.
- En büyük fark el yazısı (88,4'e 0,2) ve piksel yazıda (22,1'e 0,6).
- **Seçim "small" boyu oldu.** İlk turda gerçek karelerde "tiny" 9,5, "small" 3,2, "medium" 5,8 hata verdi; "medium" ayrıca
  kare başına 258-363 ms sürdü, "tiny" Japonca okumuyor. (Satır sırası düzeltildikten sonra "small" 1,9'a indi.)
- **Sınırlar:** Windows'un İngilizce paketi ölçülmedi; Türkçe paket İngilizce yazıya "ı", "İ" karıştırıyor, İngilizce paketle
  Windows'un hatası daha düşük olabilir. Çizilen kareler gerçek oyunun yerini tutmaz; asıl sayı ilk satırdaki 17 karedir ve
  o da küçük bir örnek. Açık bir oyundan canlı yakalama ölçülmedi.

## Akan yazı

Saniyede 30 harf yazılan 6 cümle, 0,35 saniyede bir okuma, Windows OCR: eski izleyici 13 çeviri isteği gönderiyordu, yenisi
cümle başına bir istekle 6. Kutunun zemini hareketliyken de sonuç aynı. Bu davranış `tests/test_screen_watch.py` ile korunur.
