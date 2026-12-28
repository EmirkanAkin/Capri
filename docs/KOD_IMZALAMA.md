# Kod imzalama politikası (Code signing policy)

**Durum:** Capri'nin yayımlanan sürümleri henüz imzalı değil. İmza için açık kaynak projelere ücretsiz sertifika veren
SignPath Foundation'a başvurulması planlanıyor. Başvuru kabul edilince imzalı sürümler için şu geçerli olacak:

> Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by
> [SignPath Foundation](https://signpath.org/).

## Neler imzalanır
- Yalnızca bu depodaki kaynaktan derlenen `Capri.exe`. Dosyanın Özellikler → Ayrıntılar sayfasında ürün adı (Capri) ve
  sürüm numarası yazar.
- Pakette bulunan başkalarına ait kütüphaneler ([liste](../THIRD_PARTY_NOTICES.md)) ve uygulamanın sonradan indirdiği
  araçlar Capri adına imzalanmaz.

## Nasıl derlenir
- Sürümler GitHub'ın kendi makinelerinde, [sürüm iş akışıyla](../.github/workflows/release.yml) etiketlenen kaynaktan
  derlenir. Kişisel bilgisayarda derlenen dosya sürüm olarak yayımlanmaz.
- Kütüphanelerin sürümleri ve SHA-256 özetleri [requirements-lock.txt](../requirements-lock.txt) dosyasında sabittir;
  biri farklıysa derleme durur. İş akışındaki araçlar da sabit sürümdedir.
- Testlerden geçmeyen kaynak derlenmez.

## Roller
| Rol | Kim |
|---|---|
| Kodu yazan ve değişiklikleri inceleyen (Authors, Reviewers) | [EmirkanAkin](https://github.com/EmirkanAkin) |
| Sürümü onaylayan (Approvers) | [EmirkanAkin](https://github.com/EmirkanAkin) |

Başkalarından gelen değişiklikler incelenmeden depoya alınmaz. Her imza isteği elle onaylanır. GitHub ve SignPath
hesaplarında iki aşamalı doğrulama kullanılır.

## Gizlilik
Capri kullanım verisi toplamaz. İnternete ne zaman bağlandığı ve ne gönderdiği [gizlilik sayfasında](../PRIVACY.md) yazar.

## Kaldırma
Adımlar [README'de](../README.md#kaldırma) ve paketteki `BENIOKU.txt` dosyasındadır.

## Sorun bildirme
İmzalı bir dosyanın zararlı olduğunu ya da bu politikaya uymadığını düşünüyorsan
[GitHub'da bildir](https://github.com/EmirkanAkin/Capri-Ceviri-Araci/issues).
