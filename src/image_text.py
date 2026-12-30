"""
Capri — resimlerin içindeki yazılar
===================================
Resim olarak çizilmiş yazılar (başlık ekranı, menü düğmeleri, mektuplar) çevrilmez; ama oyunda böyle yazılar varsa bu
söylenmelidir. Oyun klasöründe açık duran resimlerden yazı taşıması en olası olanlar Windows'un kendi OCR'ı ile okunur.

Süre ve sayı sınırlıdır: sonuç "bakılan şu kadar resmin şu kadarında yazı var" der, bütün resimlere bakıldığını söylemez.
Arşivlerin (Unity varlıkları, .pck, .rpa) içindeki resimlere bakılmaz. RPG Maker'ın karıştırılmış resimleri (.rpgmvp,
.png_) yalnızca bellekte açılır: yalnızca ilk 16 baytı karışıktır ve bir PNG'nin ilk 16 baytı hep aynıdır.
"""
from __future__ import annotations

import io
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import text_discovery as td

EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".rpgmvp", ".png_")
# Oyun klasöründeki resme güvenilmez: Pillow'un nadir biçim okuyucuları (TIFF, FPX, PSD…) hiç çalıştırılmaz.
# Uzantısı yanlış olan resim (PNG adıyla JPEG) yine açılır.
FORMATS = ("PNG", "JPEG", "WEBP", "BMP", "GIF")
_PNG_START = bytes.fromhex("89504e470d0a1a0a0000000d49484452")
# Yazı taşımayan resim klasörleri: karakter, zemin ve efekt sayfaları
_SKIP_DIRS = {"_capri_backups", "tilesets", "characters", "faces", "sv_actors", "sv_enemies", "enemies", "animations",
              "battlers", "autotiles", "charset", "faceset", "chipset", "battlecharset", "monster", "icons", "icon",
              "node_modules", "locales", "renpy", "lib", "bepinex", ".git", "save", "saves"}
_LIKELY = re.compile(r"text|title|logo|button|btn|menu|tutorial|tuto|howto|how_to|guide|credit|gameover|game_over|letter|"
                     r"note|news|sign|command|option|config|message|word|warning|caution|label|telop|chapter|ending|"
                     r"タイトル|文字|説明|操作|メニュー", re.I)
_WORD = re.compile(r"[^\W\d_]{3,}")
WORKERS = 4


@dataclass
class ImageTexts:
    checked: int = 0                                        # okunan resim
    found: List[Tuple[str, str]] = field(default_factory=list)      # (oyun köküne göre yol, okunan yazı)


def _candidates(root: Path, limit: int) -> List[Path]:
    """Yazı taşıması en olası resimler: önce adı öyle söyleyenler, sonra klasörü az resimli olanlar."""
    found = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS and not d.lower().endswith("_data")]
        images = [f for f in files if f.lower().endswith(EXTENSIONS) and not f.lower().startswith("iconset")]
        for name in images:
            path = Path(folder) / name
            likely = bool(_LIKELY.search(path.stem)) + bool(_LIKELY.search(path.parent.name))
            found.append((-likely, len(images), str(path)))
    found.sort()
    return [Path(p) for _score, _count, p in found[:limit]]


def load(path: Path) -> Optional[object]:
    """Resmi açar (en çok 1600 piksel genişlikte RGBA); okunamıyorsa ya da yazı sığmayacak kadar küçükse None."""
    from PIL import Image
    try:
        data = path.read_bytes()
        if path.suffix.lower() in (".rpgmvp", ".png_"):
            data = _PNG_START + data[32:]
        image = Image.open(io.BytesIO(data), formats=FORMATS)
        if image.width < 60 or image.height < 16 or image.width * image.height > 40_000_000:
            return None
        image = image.convert("RGBA")
        if max(image.size) > 1600:
            image.thumbnail((1600, 1600))
        return image
    except Exception:       # noqa: BLE001 — bozuk ya da tanınmayan resim: bakılmamış sayılır
        return None


def _read(image: object, lang: str) -> str:
    """Windows OCR ile resimdeki yazı. Saydam zeminin üstündeki açık renkli yazı kaybolmasın diye koyu zemine konur."""
    from PIL import Image
    import ocr
    canvas = Image.new("RGBA", image.size, (40, 40, 40, 255))
    canvas.alpha_composite(image)
    shot = ocr.Shot(canvas.tobytes("raw", "BGRA"), image.width, image.height)
    return ocr.OCR.recognize(shot, lang, thorough=False).text


def real_text(text: str, lang: str) -> str:
    """OCR'ın okuduğu gerçekten yazı mı: çizimlerdeki çizgilerden çıkan rastgele harfler sayılmaz."""
    lines = [line.strip() for line in text.splitlines()]
    kept = [line for line in lines if td.sentence_score(line, lang) >= td.LABEL
            and (lang in td.CJK_LANGS or any(re.search(r"[aeiouyAEIOUY]", w) for w in _WORD.findall(line)))]
    letters = sum(ch.isalpha() for line in kept for ch in line)
    return " ".join(kept) if letters >= (3 if lang in td.CJK_LANGS else 5) else ""


def survey(root: Path, lang: str = "", seconds: float = 4.0, limit: int = 60,
           read: Callable[[object, str], str] = _read) -> ImageTexts:
    """Oyun klasöründeki yazılı resimler. OCR kullanılamıyorsa boş sonuç (checked = 0)."""
    lang = lang or td.DEFAULT_LANG
    root, end = Path(root), time.monotonic() + seconds

    def look(path: Path) -> Optional[str]:
        """Resimdeki yazı ("" = yazı yok); süre dolduysa ya da resim okunamıyorsa None."""
        image = load(path) if time.monotonic() <= end else None
        return None if image is None else real_text(read(image, lang), lang)

    out = ImageTexts()
    paths = _candidates(root, limit)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:       # açma ve okuma GIL'i bırakır: 4 iş parçacığı ~3 kat hızlı
        jobs = [pool.submit(look, path) for path in paths]
        try:
            for path, job in zip(paths, jobs):
                text = job.result()
                out.checked += text is not None
                if text:
                    out.found.append((path.relative_to(root).as_posix(), text[:80]))
        except Exception:       # noqa: BLE001 — Windows OCR yok ya da dil paketi eksik
            for job in jobs:
                job.cancel()
    return out
