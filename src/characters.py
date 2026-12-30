"""
Capri — Oyunun karakterleri
===========================
Karakter adlarını, konuşan kişileri ve betikteki diyalogları çeviriden önce oyundan okur; bir adın özel ad mı ("Elena")
yoksa çevrilmesi gereken bir rol mü ("Mom") olduğunu ayırır.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, List, Tuple

import swallowed
from project_store import read_json

CHARACTER_DEFINE = re.compile(
    r"""^\s*define\s+([A-Za-z_]\w*)\s*=\s*(?:Dynamic)?Character\(\s*(?:_\(\s*)?(?:u|r)?(["'])(.+?)\2""", re.M)


def renpy_script_texts(game_dir: Path) -> List[str]:
    """Açık .rpy dosyalarının ve RPA arşivlerindeki .rpy'lerin içeriği (tl/ hariç)."""
    from rpa_archive import read_rpa_index
    texts: List[str] = []
    for path in game_dir.rglob("*.rpy"):
        if "tl" not in {part.lower() for part in path.relative_to(game_dir).parts}:
            try:
                texts.append(path.read_text(encoding="utf-8-sig", errors="ignore"))
            except OSError:
                pass
    for archive in game_dir.glob("*.rpa"):
        try:
            _version, index = read_rpa_index(archive)
            with archive.open("rb") as handle:
                for name, chunks in index.items():
                    if not name.endswith(".rpy") or name.replace("\\", "/").startswith("tl/"):
                        continue
                    data = b""
                    for offset, length, prefix in chunks:
                        handle.seek(offset)
                        data += prefix + handle.read(length - len(prefix))
                    texts.append(data.decode("utf-8", errors="ignore"))
        except Exception:
            swallowed.note("Karakterler için arşiv okuma")
            continue
    return texts


def renpy_character_map(game_dir: Path) -> Dict[str, str]:
    """{karakter değişkeni: görünen ad} — define e = Character("Elena")."""
    found: Dict[str, str] = {}
    for text in renpy_script_texts(game_dir):
        for match in CHARACTER_DEFINE.finditer(text):
            found.setdefault(match.group(1), match.group(3).strip())
    return found


def scan_renpy_characters(game_dir: Path) -> List[str]:
    """Ren'Py `define x = Character("Ad")` tanımlarını açık .rpy dosyalarından ve RPA arşivlerinden toplar."""
    names: List[str] = []
    for text in renpy_script_texts(game_dir):
        for match in CHARACTER_DEFINE.finditer(text):
            name = match.group(3).strip()
            if name and "[" not in name and "{" not in name and name not in names and len(name) <= 40:
                names.append(name)
    return names


# Karakter tanımlarında sık geçen, çevrilmesi gereken genel sözcükler (özel ad değil)
ROLE_WORDS = {
    "mom", "mother", "dad", "father", "mum", "mama", "papa", "sister", "brother", "sis", "bro", "aunt", "uncle", "grandma",
    "grandpa", "grandmother", "grandfather", "son", "daughter", "wife", "husband", "girlfriend", "boyfriend", "friend",
    "guard", "soldier", "knight", "king", "queen", "prince", "princess", "lord", "lady", "sir", "madam", "master", "maid",
    "butler", "servant", "teacher", "student", "professor", "doctor", "nurse", "boss", "manager", "officer", "police",
    "policeman", "detective", "priest", "nun", "monk", "witch", "wizard", "mage", "hero", "heroine", "villain", "demon",
    "angel", "ghost", "monster", "man", "woman", "boy", "girl", "child", "kid", "baby", "old", "young", "stranger",
    "voice", "narrator", "announcer", "unknown", "someone", "everyone", "all", "both", "player", "you", "me", "crowd",
    "customer", "clerk", "waiter", "waitress", "bartender", "driver", "receptionist", "shopkeeper", "merchant", "villager",
    "townsperson", "guest", "host", "neighbor", "neighbour", "classmate", "roommate", "coworker", "colleague", "thug",
    "bandit", "thief", "assistant", "secretary", "scientist", "guy", "dude", "gentleman", "mysterious", "girls",
    "boys", "men", "women", "people", "group", "phone", "tv", "radio", "computer", "system", "note", "letter", "sign",
}
_NAME_WORD = r"[A-ZÀ-ÖØ-Þ](?:[a-zà-öø-ÿ]+|['’-][A-ZÀ-ÖØ-Þ]?[a-zà-öø-ÿ]+)+"
_NAME_SHAPE = re.compile(rf"{_NAME_WORD}(?: {_NAME_WORD})?")
LATIN_TARGETS = {"tr", "en", "es", "de", "fr", "it", "pt-BR", "pt", "pl", "nl", "id", "vi", "cs", "ro", "hu", "sv",
                 "da", "no", "fi"}


def looks_like_name(name: str) -> bool:
    """"Elena", "Mary Jane" gibi özel adlar; "Mom", "Old Man", "???" gibi çevrilmesi gerekenler değil."""
    name = str(name or "").strip()
    if len(name) < 2 or len(name) > 30 or not _NAME_SHAPE.fullmatch(name):
        return False
    return not any(part.casefold().strip("'’") in ROLE_WORDS for part in name.split())


def scan_rpgmaker_characters(data_dir: Path) -> List[str]:
    names: List[str] = []
    actors = read_json(data_dir / "Actors.json", [])
    for actor in actors if isinstance(actors, list) else []:
        if isinstance(actor, dict):
            for key in ("name", "nickname"):
                value = str(actor.get(key) or "").strip()
                if value and value not in names:
                    names.append(value)
    return names


_RENPY_SAY = re.compile(r'''^[ \t]*(?:([A-Za-z_]\w*)[ \t]+(?:\w+[ \t]+)*)?("(?:[^"\\\n]|\\.)+")[ \t]*$''', re.MULTILINE)


def renpy_dialogue(game_dir: Path) -> Tuple[List[str], Dict[str, str]]:
    """(diyaloglar, {diyalog: konuşan}) — açık ya da RPA içindeki .rpy betiklerinden. Yalnızca derlenmiş betiği olan
    oyunda boştur (kesin liste çeviri şablonuyla gelir)."""
    from renpy_text import decode_literal
    texts = renpy_script_texts(game_dir)
    names = {m.group(1): m.group(3).strip() for text in reversed(texts) for m in CHARACTER_DEFINE.finditer(text)}
    order: Dict[str, None] = {}
    speakers: Dict[str, str] = {}
    for text in texts:
        for who, literal in _RENPY_SAY.findall(text):
            try:
                line = decode_literal(literal)
            except (SyntaxError, ValueError):
                continue
            if not re.search(r"[^\W\d_]{2}", line):
                continue
            order.setdefault(line)
            name = names.get(who, "")
            if name and not re.search(r"[\[{]", name):
                speakers.setdefault(line, name)
    return list(order), speakers
