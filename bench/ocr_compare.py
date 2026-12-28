"""
Ekran okuyucularının karşılaştırması (Windows OCR ve PP-OCR)
===========================================================
İki kaynaktan kare okur:
- **Yapay kareler:** `ocr_lines.json` içindeki, bu ölçüm için yazılmış cümleler oyunlarda sık görülen on yazı biçimiyle
  (koyu kutu, konturlu altyazı, piksel yazı, el yazısı…) desenli zeminlere çizilir. Doğru metin kesin bilinir.
- **Kendi karelerin** (isteğe bağlı, `--frames klasör`): klasördeki `frames.json` listesi
  `[{"file": "a.png", "lang": "en", "text": "doğru metin", "area": [x, y, genişlik, yükseklik]}]`. Kareler depoya konmaz;
  `bench/local/` .gitignore'dadır.

Ölçülenler: harf hatası oranı (okunanı doğruya çevirmek için gereken harf düzeltmesi / doğru metnin uzunluğu; bir kare
en çok %100 sayılır), hatasız okunan kare oranı ve kare başına süre. Okuyucular uygulamadaki kodla çalışır.

    python bench/ocr_compare.py --pp C:/gecici/ppocr --out C:/gecici/olcum
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
import ocr  # noqa: E402

FONTS = Path("C:/Windows/Fonts")
CJK = {"ja": ["YuGothB.ttc", "msgothic.ttc"], "zh-CN": ["msyh.ttc", "msyhbd.ttc"], "ko": ["malgun.ttf", "malgunbd.ttf"]}
# ad: (yazı tipi, boyut, yazı rengi, kontur rengi, kontur, kutu (RGBA) ya da None, zemin, piksel büyütme)
STYLES = {
    "koyu kutu": ("segoeui.ttf", 28, (255, 255, 255), None, 0, (10, 12, 24, 205), "forest", 1),
    "ince kutu, küçük yazı": ("segoeui.ttf", 17, (235, 235, 235), None, 0, (0, 0, 0, 170), "night", 1),
    "mavi pencere, gölgeli": ("arial.ttf", 24, (255, 255, 255), (20, 20, 40), 2, (24, 40, 120, 225), "tiles", 1),
    "açık kutu, koyu yazı": ("georgia.ttf", 26, (70, 48, 30), None, 0, (240, 226, 196, 245), "tiles", 1),
    "kutusuz, gökyüzünde kontur": ("arialbd.ttf", 32, (255, 255, 255), (0, 0, 0), 3, None, "sky", 1),
    "kutusuz, ormanda kontur": ("arialbd.ttf", 30, (255, 230, 90), (0, 0, 0), 2, None, "forest", 1),
    "kutusuz, konturu yok": ("segoeuib.ttf", 30, (255, 255, 255), None, 0, None, "forest", 1),
    "piksel yazı": ("tahoma.ttf", 11, (255, 255, 255), None, 0, (20, 20, 60, 255), "tiles", 3),
    "el yazısı": ("segoesc.ttf", 30, (60, 40, 30), None, 0, (232, 214, 178, 240), "night", 1),
    "eğik, süslü": ("timesbi.ttf", 32, (250, 240, 210), (50, 20, 10), 1, (40, 16, 20, 190), "night", 1),
}


def background(kind: str, width: int, height: int, rng: np.random.Generator) -> Image.Image:
    """Oyun sahnesine benzeyen desenli zemin (hazır resim kullanılmaz)."""
    if kind == "tiles":
        tile = Image.fromarray(rng.integers(60, 190, (4, 4, 3), dtype=np.uint8)).resize((32, 32), Image.NEAREST)
        out = Image.new("RGB", (width, height))
        for y in range(0, height, 32):
            for x in range(0, width, 32):
                out.paste(tile.rotate(90 * int(rng.integers(4))), (x, y))
        return out
    low, high = {"sky": ((120, 170, 215), (235, 240, 250)), "forest": ((20, 40, 15), (150, 185, 110)),
                 "night": ((5, 8, 20), (70, 60, 90))}[kind]
    noise = np.zeros((height, width), np.float32)
    for cell, weight in ((160, 1.0), (48, 0.6), (12, 0.35 if kind != "sky" else 0.05), (3, 0.25 if kind == "forest" else 0.0)):
        small = rng.random((height // cell + 2, width // cell + 2), dtype=np.float32)
        noise += weight * np.asarray(Image.fromarray(small).resize((width, height), Image.BICUBIC))
    noise = (noise - noise.min()) / (noise.max() - noise.min())
    a, b = np.array(low, np.float32), np.array(high, np.float32)
    return Image.fromarray((a + noise[..., None] * (b - a)).clip(0, 255).astype(np.uint8))


def wrap(text: str, font: ImageFont.FreeTypeFont, limit: int, spaced: bool) -> list:
    lines, line = [], ""
    for unit in (text.split(" ") if spaced else list(text)):
        trial = (line + " " + unit).strip() if spaced else line + unit
        if line and font.getlength(trial) > limit:
            lines.append(line)
            line = unit
        else:
            line = trial
    return lines + [line]


def draw(text: str, lang: str, style: str, seed: int) -> Image.Image:
    name, size, color, stroke_color, stroke, box, kind, pixel = STYLES[style]
    rng = np.random.default_rng(seed)
    if lang in CJK:
        name, size = CJK[lang][seed % 2], max(size, 12)
    font = ImageFont.truetype(str(FONTS / name), size)
    width = 900 if pixel == 1 else 400
    lines = wrap(text, font, width - 6 * size // 2 - 20, lang not in ("ja", "zh-CN"))
    step = round(size * 1.45)
    height = step * max(2, len(lines)) + 2 * size
    image = background(kind, width, height, rng).convert("RGBA")
    if box:
        layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
        ImageDraw.Draw(layer).rounded_rectangle((6, 6, width - 7, height - 7), 8 // pixel, fill=box,
                                                outline=tuple(min(255, c + 70) for c in box[:3]) + (255,), width=2)
        image = Image.alpha_composite(image, layer)
    pen = ImageDraw.Draw(image)
    pen.fontmode = "1" if pixel > 1 else "L"
    for i, line in enumerate(lines):
        x = size + 6 if box else (width - font.getlength(line)) / 2
        pen.text((x, size * 0.75 + i * step), line, font=font, fill=color, stroke_width=stroke, stroke_fill=stroke_color)
    if pixel > 1:
        image = image.resize((width * pixel, height * pixel), Image.NEAREST)
    elif seed % 3 == 2:                               # oyun düşük çözünürlükte çalışıp ekrana büyütülüyor
        image = image.resize((round(width * 0.75), round(height * 0.75)), Image.BILINEAR).resize(image.size, Image.BILINEAR)
    return image.convert("RGB")


def to_shot(image: Image.Image) -> ocr.Shot:
    return ocr.Shot(image.convert("RGBA").tobytes("raw", "BGRA"), image.width, image.height)


def plain(text: str) -> str:
    """Çeviriyi etkilemeyen farklar sayılmaz: boşluk sayısı, eğik/düz tırnak, üç nokta biçimi, tam genişlik işaretler."""
    for a, b in (("’", "'"), ("‘", "'"), ("“", '"'), ("”", '"'), ("…", "..."), ("！", "!"), ("？", "?"), ("，", ","),
                 ("：", ":"), ("；", ";"), ("、", ","), ("。", "."), ("･", "・")):
        text = text.replace(a, b)
    text = re.sub(r"\.{2,}", "...", text)
    text = re.sub(r"\s+", " ", text).strip()
    return re.sub(r"(?<=[^\x00-\u024f\u0400-\u04ff\uac00-\ud7a3]) | (?=[^\x00-\u024f\u0400-\u04ff\uac00-\ud7a3])", "", text)


def distance(a: str, b: str) -> int:
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (ca != cb))
    return row[-1]


def frames(folder: str, langs: list, only_frames: bool = False) -> list:
    out = []
    lines = {} if only_frames else json.loads((HERE / "ocr_lines.json").read_text(encoding="utf-8"))
    seed = 0
    for lang, texts in lines.items():
        for i, text in enumerate(texts):
            # İngilizce: her cümle beş biçimde; diğer diller: her cümle iki biçimde
            names = list(STYLES)
            picked = names[i % 2::2] if lang == "en" else [names[(2 * i) % 10], names[(2 * i + 5) % 10]]
            for style in picked:
                seed += 1
                if not langs or lang in langs:
                    out.append((lang, style, text, draw(text, lang, style, seed)))
    if folder:
        base = Path(folder)
        for item in json.loads((base / "frames.json").read_text(encoding="utf-8")):
            image = Image.open(base / item["file"]).convert("RGB")
            if item.get("area"):
                x, y, w, h = item["area"]
                image = image.crop((x, y, x + w, y + h))
            if not langs or item["lang"] in langs:
                out.append((item["lang"], "gerçek kare", item["text"], image))
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--pp", default="", help="PP-OCR klasörleri (det.onnx, rec.onnx, rec.yml), virgülle")
    p.add_argument("--frames", default="", help="kendi karelerin (frames.json içeren klasör)")
    p.add_argument("--only-frames", action="store_true", help="yapay kareler atlanır")
    p.add_argument("--langs", default="")
    p.add_argument("--out", default="", help="kareler ve okunanlar buraya yazılır")
    args = p.parse_args()
    engines = {"Windows OCR": ocr.OCR.recognize}
    for folder in filter(None, args.pp.split(",")):
        from ocr_pp import PpOcr
        engines["PP-OCRv6 " + Path(folder).name] = PpOcr(Path(folder)).recognize
    items = frames(args.frames, [x for x in args.langs.split(",") if x], args.only_frames)
    print(f"{len(items)} kare; Windows OCR paketleri: {', '.join(ocr.OCR.languages())}\n")
    report = []
    for name, read in engines.items():
        read(to_shot(items[0][3]), "en")              # ilk okuma model yüklemesini içerir, sayılmaz
        groups, times = defaultdict(list), []
        for index, (lang, style, truth, image) in enumerate(items):
            shot = to_shot(image)
            started = time.perf_counter()
            result = read(shot, lang)
            times.append((time.perf_counter() - started) * 1000)
            got, want = plain(" ".join(result.paragraphs())), plain(truth)
            if want.isupper():                        # küçük boyda büyük harfli yazı tipi: harf boyu ölçülmez
                got = got.upper()
            wrong = min(len(want), distance(got, want))
            for key in ((lang, "hepsi"), (lang, style)):
                groups[key].append((wrong, len(want)))
            report.append({"engine": name, "frame": index, "lang": lang, "style": style, "want": want, "got": got, "wrong": wrong})
        print(f"== {name}: ortanca {statistics.median(times):.0f} ms, en yavaş %5 {sorted(times)[int(len(times) * .95)]:.0f} ms")
        for (lang, style), rows in groups.items():
            if style == "hepsi" or lang == "en" or style == "gerçek kare":
                error = 100 * sum(w for w, _ in rows) / sum(n for _, n in rows)
                print(f"   {lang:6} {style:28} {len(rows):3} kare   harf hatası %{error:5.1f}   hatasız {sum(not w for w, _ in rows)}/{len(rows)}")
    if args.out:
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        for index, item in enumerate(items):
            item[3].save(out / f"{index:03}.png")
        (out / "okunanlar.json").write_text(json.dumps(report, ensure_ascii=False, indent=0), encoding="utf-8")


if __name__ == "__main__":
    main()
