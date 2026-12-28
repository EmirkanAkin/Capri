"""
Capri — Karakter ve terim önerisi
=================================
Çeviriden önce oyunun karakterleri ve sık geçen özel adları toplanır, seçili sohbet modeline tek istekle sorulur; model
adın karşılığını, cinsiyeti ve kısa bir üslup notunu önerir. Öneriler oyuna özel sözlükte onay bekler: kullanıcı
Sözlük → Bu oyun sayfasında düzeltip kabul etmeden çeviriye girmez.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from batch_request import GENDERS

PEOPLE = 30                 # bir istekte sorulan en çok karakter ve terim
TERMS = 50
SAMPLES = 3                 # karakter başına örnek satır
SAMPLE_CUT = 120
LEAST = 3                   # terim oyunda en az bu kadar geçmeli
TARGET_CUT = 60
_CAPITAL = r"[A-ZÀ-ÖØ-Þ][\w'’-]+"
# Cümle ortasında büyük harfle başlayan sözcükler ("the Moonlight Order of Aster"); cümle başındaki büyük harf ad değildir
_NAMED = re.compile(rf"(?<=[a-zß-ÿ,;:] )({_CAPITAL}(?: (?:(?:of|the|de|la|von) )?{_CAPITAL}){{0,3}})")
_KATAKANA = re.compile(r"[\u30a1-\u30fa\u30fc]{3,}")
_WORDS = re.compile(r"\b[a-z][\w'’-]+")
_TAGS = re.compile(r"\{[^{}]*\}|\[[^\[\]]*\]|<[^<>]*>|\\[A-Za-z]+(?:\[[^\]]*\])?")
_CALENDAR = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january", "february", "march", "april",
             "may", "june", "july", "august", "september", "october", "november", "december", "english", "god", "ok", "okay"}


def _shown(line: str) -> str:
    line = " ".join(_TAGS.sub(" ", line).split())
    return line if len(line) <= SAMPLE_CUT else line[:SAMPLE_CUT].rstrip() + "…"


def _folded(name: str) -> str:
    """Karşılaştırma için ad: küçük harf, düz kesme işareti ("Li’sar" = "Li'sar")."""
    return name.casefold().replace("’", "'")


def recurring(lines: Iterable[str], skip: Iterable[str] = ()) -> List[Tuple[str, int, str]]:
    """Sık geçen özel adlar: [(terim, kaç satırda, örnek satır)], çok geçen önce. Küçük harfli hâli de yaygın olan
    sözcükler ("Captain" / "captain") alınmaz."""
    counts, first, common = Counter(), {}, Counter()
    for line in lines:
        text = _shown(line) if len(line) < 400 else line[:400]
        common.update(set(_WORDS.findall(text)))
        for term in dict.fromkeys([*_NAMED.findall(text), *_KATAKANA.findall(text)]):
            term = re.sub(r"['’]s$", "", term)
            if re.match(r"I['’]", term):               # "I'm", "I'll"
                continue
            counts[term] += 1
            first.setdefault(term, text)
    skip = {_folded(s) for s in skip} | _CALENDAR
    return [(term, n, first[term]) for term, n in counts.most_common()
            if n >= LEAST and not {_folded(term), _folded(term.split("-")[0])} & skip
            and common[term.lower()] * 2 < n and len(term) <= TARGET_CUT]


def candidates(lines: Sequence[str], speakers: Mapping[str, str], names: Iterable[str] = (),
               known: Iterable[str] = ()) -> Dict[str, List[Dict[str, Any]]]:
    """Modele sorulacak karakterler ve terimler. names: oyunun karakter listesi; known: kullanıcının tablosunda zaten
    bilgisi olanlar, yeniden sorulmaz."""
    known = {k.casefold() for k in known}
    said: Dict[str, List[str]] = {}
    for src, who in speakers.items():
        said.setdefault(who, []).append(src)
    order = sorted(said, key=lambda who: -len(said[who])) + [n for n in names if n not in said]
    people = []
    for name in dict.fromkeys(order):
        if name.casefold() in known or not re.search(r"[^\W\d_]", name) or len(people) >= PEOPLE:
            continue
        spoken = sorted(said.get(name, ()), key=len, reverse=True)[:SAMPLES]
        people.append({"name": name, "says": [_shown(x) for x in spoken], "about": []})
    rx = re.compile("|".join(rf"(?<!\w){re.escape(p['name'])}(?!\w)" for p in people)) if people else None
    by_name = {p["name"]: p for p in people}
    for line in lines if rx else ():
        for name in set(rx.findall(line)):
            if len(by_name[name]["about"]) < SAMPLES and speakers.get(line) != name:
                by_name[name]["about"].append(_shown(line))           # başkalarının söylediği: cinsiyet çoğu kez buradan belli olur
    people = [p for p in people if p["says"] or p["about"]]
    terms = [{"term": term, "line": line} for term, _n, line in recurring(lines, [*known, *order])[:TERMS]]
    return {"people": people, "terms": terms}


def prompt(language: str) -> str:
    return (
        f"You prepare the character and term table for a video game that will be translated into {language}.\n"
        "Input: JSON with the characters (lines they say, lines about them) and recurring names from the game.\n"
        f"For each character give: the name as it must appear in {language} (keep real names unchanged; translate roles such as "
        "\"Guard\" or \"Mom\"), gender (f, m, or empty when the lines do not show it), and a note of at most ten words, written "
        f"in {language}, about how the character speaks or is addressed (empty when unclear).\n"
        f"For each term give its {language} rendering as it must appear in every line. Leave out ordinary words and anything "
        "you are not sure is a name of a place, group, object or concept of this game.\n"
        'Return ONLY valid JSON: {"people": [{"name": "", "target": "", "gender": "", "note": ""}], '
        '"terms": [{"term": "", "target": "", "note": ""}]}'
    )


def _clean(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit] if not isinstance(value, (dict, list)) else ""


def read_answer(raw: str, asked: Dict[str, List[Dict[str, Any]]]) -> Optional[Dict[str, List[Dict[str, str]]]]:
    """Modelin önerileri; yalnızca sorulan adlar ve terimler alınır (model uydurduysa atılır). Okunamazsa None."""
    start, end = raw.find("{"), raw.rfind("}")
    try:
        data = json.loads(raw[start:end + 1], strict=False) if 0 <= start < end else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return None
    out: Dict[str, List[Dict[str, str]]] = {"people": [], "terms": []}
    for part, key in (("people", "name"), ("terms", "term")):
        left = {item[key] for item in asked[part]}
        for row in data.get(part) if isinstance(data.get(part), list) else ():
            name = _clean(row.get(key), TARGET_CUT) if isinstance(row, dict) else ""
            target = _clean(row.get("target"), TARGET_CUT) if name in left else ""
            if not target:
                continue
            left.discard(name)
            gender = str(row.get("gender") or "").strip().lower()[:1]
            out[part].append({key: name, "target": target, "note": _clean(row.get("note"), 160),
                              **({"gender": gender if gender in GENDERS else ""} if part == "people" else {})})
    return out


__all__ = ["candidates", "prompt", "read_answer", "recurring"]
