"""Capri — eksik harfler için yedek font (Noto Sans, SIL Open Font License 1.1).

Oyunun fontunda hedef dilin harfleri (ğ, ş, ı, İ…) yoksa motorlar bu fontu yalnızca o harfler için yedek olarak ekler:
RPG Maker MV (rpgm_fonts) oyunun fonts klasörüne, Godot 3 (engine_godot) çeviri yaması paketine. Font sabit bir
sürümden indirilir, boyutu ve SHA-256'sı doğrulanır.
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, NamedTuple

import download

NOTO_COMMIT = "28b15b4b43b7bed62b5cf6e6b0b5ff5846270535"
NOTO_URL = (f"https://raw.githubusercontent.com/notofonts/notofonts.github.io/{NOTO_COMMIT}"
            "/fonts/NotoSans/hinted/ttf/NotoSans-Regular.ttf")
NOTO_SIZE = 621_572
NOTO_SHA256 = "478c558ea716033cd60c03438f628dfa75694dcf6b5f6d505a2f05fd2b4f3823"


class CjkFont(NamedTuple):
    name: str
    size: int
    sha256: str

    @property
    def url(self) -> str:
        return (f"https://raw.githubusercontent.com/notofonts/noto-cjk/{CJK_COMMIT}/Sans/SubsetOTF/"
                f"{self.name.split('-')[0][len('NotoSans'):]}/{self.name}")


# Çince, Japonca, Korece hedefler için oyuna eklenen fontlar (Ren'Py)
CJK_COMMIT = "f8d157532fbfaeda587e826d4cd5b21a49186f7c"
CJK_FONTS: Dict[str, CjkFont] = {
    "ja": CjkFont("NotoSansJP-Regular.otf", 4_533_028, "dff723ba59d57d136764a04b9b2d03205544f7cd785a711442d6d2d085ac5073"),
    "zh-CN": CjkFont("NotoSansSC-Regular.otf", 8_331_336, "faa6c9df652116dde789d351359f3d7e5d2285a2b2a1f04a2d7244df706d5ea9"),
    "zh-TW": CjkFont("NotoSansTC-Regular.otf", 5_683_368, "5bab0cb3c1cf89dde07c4a95a4054b195afbcfe784d69d75c340780712237537"),
    "ko": CjkFont("NotoSansKR-Regular.otf", 4_644_748, "69975a0ac8472717870aefeab0a4d52739308d90856b9955313b2ad5e0148d68"),
}
TURKISH = "ğĞşŞıİçÇöÖüÜ"
# Noto Sans Latin ve Kiril alfabelerini kapsar; Arapça ve Doğu Asya dilleri için başka font gerekir
SUPPORTED_TARGETS = ("tr", "de", "es", "fr", "it", "pt", "pt-BR", "pl", "nl", "ru", "uk")


def target_chars(target_lang: str) -> str:
    """Hedef dilin ASCII dışı harfleri (büyük ve küçük)."""
    from languages import LANGUAGE_CHARS
    out = set()
    for c in LANGUAGE_CHARS.get(target_lang, ""):
        for variant in (c, c.upper(), c.lower()):      # "İ".lower() iki karakterdir (i + birleşik nokta): alınmaz
            if len(variant) == 1 and variant not in "Ii":
                out.add(variant)
    if target_lang == "tr":
        out |= {"İ", "ı"}
    return "".join(sorted(out))


def download_noto(target: Path) -> None:
    """Fontu indirip doğrular ve target'a yazar; doğrulanamazsa hiçbir şey yazmaz."""
    download.fetch(NOTO_URL, target, NOTO_SHA256, NOTO_SIZE, label="Noto Sans")


def noto_bytes(cache_dir: Path) -> bytes:
    """Fontun içeriği; cache_dir'de doğrulanmış bir kopya varsa indirmeden oradan."""
    path = Path(cache_dir) / "NotoSans-Regular.ttf"
    if not download.verified(path, NOTO_SHA256, NOTO_SIZE):
        download_noto(path)
    return path.read_bytes()
