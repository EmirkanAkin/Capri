"""
Capri — Modele giden paket
==========================
Bir çeviri paketinin biçimi ve bağlamı; bütün sohbet modelleri (Gemini, bulut sağlayıcıları, Ollama) bunu kullanır.

- Biçim: satırlar numaralı bir JSON nesnesiyle gider ve yanıt numarayla eşlenir. Model bir satırı atlarsa öbürleri
  kaymaz, yalnızca eksik satır yeniden istenir.
- Bağlam (`BatchContext.note`): yalnızca bu pakette geçen terimler ve karakterler, satırı kimin söylediği, kısa sözcüğün
  oyundaki yeri (menü, seçenek, eşya…) ve paketten önceki / sonraki satırlar. Her bölümün harf sınırı vardır: uzun
  sözlük ya da dağınık satırlar isteği şişirmez.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from game_terms import TermRules

TERM_CHARS = 1500           # paket başına bağlam bölümlerinin harf sınırları
PEOPLE_CHARS = 900
LINE_CHARS = 1600
LINE_CUT = 160              # bağlam satırı en çok bu kadar yazılır
BEFORE = 2                  # paketten (ya da pakette kopan yerden) önce gelen satır sayısı
PLACE_WORDS = 3             # yer bilgisi yalnızca bu kadar sözcüğe kadar olan satırlarda yazılır

PLACES = {                  # yer: (Türkçe, İngilizce)
    "menu": ("menü / arayüz", "menu / UI"), "choice": ("oyuncunun seçeneği", "player choice"),
    "item": ("eşya adı", "item name"), "skill": ("yetenek adı", "skill name"), "map": ("yer adı", "place name"),
    "name": ("kişi ya da yaratık adı", "character or creature name"), "text": ("diyalog", "dialogue"),
}
GENDERS = {"f": ("kadın", "female"), "m": ("erkek", "male")}


# ── Biçim ────────────────────────────────────────────────────────────────────
def numbered(items: Sequence[str]) -> str:
    return json.dumps({str(n): text for n, text in enumerate(items, 1)}, ensure_ascii=False)


def ask(items: Sequence[str]) -> str:
    """Kullanıcı mesajı: çevrilecek satırlar."""
    return f"Çevrilecek metinler (JSON):\n{numbered(items)}"


# "numara": "metin"; ikinci seçenek modelin açılış tırnağını unuttuğu satır ("20": Sana söyledim.",)
_PAIR = re.compile(r'"(\d+)"\s*:\s*(?:("(?:\\.|[^"\\])*")|([^\s"{\[](?:\\.|[^"\\\n])*")(?=\s*(?:[,}]|$)))')


def _pairs(raw: str) -> Dict[str, str]:
    """Yarıda kesilmiş, tırnağı eksik ya da çevresine yazı eklenmiş yanıttaki sağlam "numara": "metin" çiftleri."""
    found = {}
    for m in _PAIR.finditer(raw):
        try:
            found[m.group(1)] = json.loads(m.group(2) or '"' + m.group(3), strict=False)
        except ValueError:
            continue
    return found


def numbered_answer(raw: str) -> Dict[int, str]:
    """Numaralı JSON yanıtı: {numara: metin}."""
    try:
        data = json.loads(raw)
    except ValueError:
        data = _pairs(raw)
    if not isinstance(data, dict):
        return {}
    return {int(k): v.strip() for k, v in data.items() if str(k).isdigit() and isinstance(v, str) and v.strip()}


def _load(raw: str) -> Any:
    """Yanıttaki JSON; kod bloğu işareti ve çevresindeki yazı atılır. Çözülemezse sağlam satırlar, o da yoksa None."""
    text = re.sub(r"^\s*`{3}(?:json)?\s*|\s*`{3}\s*$", "", raw.strip(), flags=re.I)
    try:
        return json.loads(text, strict=False)
    except ValueError:
        pass
    for opening, closing in ("{}", "[]"):
        start, end = text.find(opening), text.rfind(closing)
        if 0 <= start < end:
            try:
                return json.loads(text[start:end + 1], strict=False)
            except ValueError:
                continue
    return _pairs(text) or None


def answers(raw: str, count: int) -> Optional[List[str]]:
    """Modelin yanıtı, gönderilen sırayla; gelmeyen satır "" olur. Numaralı nesne beklenir; numarasız liste yalnızca
    satır sayısı tutuyorsa kabul edilir. Hiçbir satır okunamıyorsa None."""
    data = _load(raw)
    for _ in range(2):                              # {"translations": {...}} gibi sarmalayan nesne açılır
        if isinstance(data, dict) and not any(str(k).isdigit() for k in data):
            data = next((v for v in data.values() if isinstance(v, (dict, list))), None)
    if isinstance(data, list):
        if len(data) != count or any(isinstance(x, (dict, list)) for x in data):
            return None
        return ["" if x is None else str(x) for x in data]
    if not isinstance(data, dict) or ("0" in data and str(count) not in data):       # sıfırdan numaralanmış: kaymış olabilir
        return None
    out = [data.get(str(n)) for n in range(1, count + 1)]
    out = ["" if x is None or isinstance(x, (dict, list)) else str(x) for x in out]
    return out if any(out) else None


# ── Bağlam ───────────────────────────────────────────────────────────────────
def _fitting(parts: Iterable[str], limit: int) -> List[str]:
    out, used = [], 0
    for part in parts:
        used += len(part) + 2
        if used > limit:
            break
        out.append(part)
    return out


def _cut(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= LINE_CUT else text[:LINE_CUT].rstrip() + "…"


def describe_person(person: Mapping[str, str], turkish: bool) -> str:
    """Karakter kartının modele giden hâli: "kadın; kraliçe, resmi konuşur"."""
    gender = GENDERS.get(str(person.get("gender") or ""))
    return "; ".join(x for x in ((gender[0 if turkish else 1] if gender else ""), str(person.get("note") or "").strip()) if x)


class BatchContext:
    """Oyunun çeviri boyunca değişmeyen bilgisi; `note` bir pakete düşen kısmını yazar.

    terms: {kaynak: karşılık}; people: {ad: {"gender": "f" / "m" / "", "note": …}}; speakers: {satır: konuşan};
    places: {satır: PLACES anahtarı}; order: satırların oyundaki sırası; known: hazır çeviriler (canlı bellek)."""

    def __init__(self, terms: Optional[Mapping[str, str]] = None, people: Optional[Mapping[str, Mapping[str, str]]] = None,
                 speakers: Optional[Mapping[str, str]] = None, places: Optional[Mapping[str, str]] = None,
                 order: Sequence[str] = (), known: Optional[Mapping[str, str]] = None):
        self.terms = TermRules(dict(terms or {}), shortest=1)
        self.people = {str(k): v for k, v in (people or {}).items() if isinstance(v, Mapping)}
        self._cast = TermRules({name: name for name in self.people}, shortest=1)
        self.speakers: Dict[str, str] = dict(speakers or {})
        self.places: Dict[str, str] = dict(places or {})
        self.known: Mapping[str, str] = known if known is not None else {}
        self.set_order(order)

    def set_order(self, order: Sequence[str]) -> None:
        self.order = list(dict.fromkeys(order))
        self._at = {src: i for i, src in enumerate(self.order)}

    def neighbours(self, src: str) -> Tuple[str, str]:
        """Oyunda satırdan hemen önce ve sonra gelen satır; bilinmiyorsa ""."""
        at = self._at.get(src)
        if at is None:
            return "", ""
        return self.order[at - 1] if at else "", self.order[at + 1] if at + 1 < len(self.order) else ""

    def _line(self, src: str) -> str:
        ready = self.known.get(src)
        shown = json.dumps(_cut(src), ensure_ascii=False)
        return f"{shown} → {json.dumps(_cut(ready), ensure_ascii=False)}" if isinstance(ready, str) and ready and ready != src else shown

    def _around(self, items: Sequence[str], turkish: bool) -> List[str]:
        """Paketin oyunda koptuğu yerlerden önceki satırlar ve son satırdan sonraki satır."""
        if not self.order:
            return []
        inside, out, shown = set(items), [], set()
        for n, src in enumerate(items, 1):
            at = self._at.get(src)
            if not at or (n > 1 and self._at.get(items[n - 2]) == at - 1):
                continue                                   # oyunun ilk satırı ya da bir önceki satırın devamı
            before = [s for s in self.order[max(0, at - BEFORE):at] if s not in inside and s not in shown]
            if before:
                shown.update(before)
                out.append((f"{n}. satırdan önce: " if turkish else f"before line {n}: ") + " | ".join(map(self._line, before)))
        last = self._at.get(items[-1])
        after = self.order[last + 1] if last is not None and last + 1 < len(self.order) else None
        if after and after not in inside and after not in shown:
            out.insert(1 if out else 0, (f"{len(items)}. satırdan sonra: " if turkish else f"after line {len(items)}: ")
                       + self._line(after))
        return _fitting(out, LINE_CHARS)

    def note(self, items: Sequence[str], target_lang: str = "tr", lines: bool = True, numbers: bool = True) -> str:
        """Paketin talimata eklenen bilgisi; söyleyecek bir şey yoksa "". lines=False: komşu satırlar yazılmaz (küçük
        yerel modeller onları da çevirmeye kalkar). numbers=False: satır numarasına bağlı bilgiler de yazılmaz (paketi
        başka biçimde gönderen kalite editörü)."""
        if not items:
            return ""
        tr = target_lang == "tr"
        who = {n: self.speakers[src] for n, src in enumerate(items, 1) if self.speakers.get(src)}
        people = list(dict.fromkeys([*(name for name in who.values() if name in self.people), *self._cast.within(items)]))
        cards = [(name, describe_person(self.people[name], tr)) for name in people]
        terms = [f"{src} → {self.terms.names[src.casefold()][1]}" for src in self.terms.within(items)]
        places = [(n, PLACES[self.places[src]][0 if tr else 1]) for n, src in enumerate(items, 1)
                  if self.places.get(src) in PLACES and self.places[src] != "text" and len(src.split()) <= PLACE_WORDS]
        around = self._around(items, tr) if lines else []
        rows: List[Tuple[str, str, str]] = [
            ("Terimler, tam bu karşılıklarla (Türkçe ek alabilir)", "Terms, use exactly these renderings",
             "; ".join(_fitting(terms, TERM_CHARS))),
            ("Karakterler (hitap, cinsiyet ve üslup için)", "Characters (for gender, formality and tone)",
             "; ".join(_fitting([f"{name}: {card}" for name, card in cards if card], PEOPLE_CHARS))),
            ("Satırı söyleyen (adı çeviriye ekleme)", "Who says the line (do not add the name to the translation)",
             ", ".join(f"{n}: {name}" for n, name in who.items()) if numbers else ""),
            ("Kısa metnin oyundaki yeri", "Where the short text appears in the game",
             ", ".join(f"{n}: {place}" for n, place in places) if numbers else ""),
            ("Oyunda çevresinde geçen satırlar", "Neighbouring lines in the game", " || ".join(around)),
        ]
        body = "\n".join(f"- {turkish if tr else english}: {text}" for turkish, english, text in rows if text)
        if not body:
            return ""
        head = ("Bu paketin bağlamı (yalnızca bilgi; çevirme, yanıta ekleme):" if tr else
                "Context for this batch (information only; do not translate it or include it in the answer):")
        return f"\n\n{head}\n{body}"


def place_of(context: str) -> str:
    """Motorların kullandığı yer adından (RPG Maker "items_name", KAG "choice"…) PLACES anahtarı; bilinmiyorsa ""."""
    context = str(context or "").lower()
    if context.startswith(("item", "weapon", "armor")) and context.endswith("name"):
        return "item"
    if context.startswith(("skill", "state")) and context.endswith("name"):
        return "skill"
    if context.startswith(("actor", "enem", "class", "troop")) and context.endswith("name") or context == "name":
        return "name"
    return {"system_term": "menu", "system": "menu", "ui": "menu", "choice": "choice", "map_name": "map",
            "dialogue": "text", "scroll": "text"}.get(context, "")


def places_of(texts: Iterable[Any]) -> Dict[str, str]:
    """{satır: yer}. Birden çok yerde geçen satırın yeri yazılmaz: tek karşılık hepsine uymalı."""
    found: Dict[str, set] = {}
    for t in texts:
        place = place_of(getattr(t, "context", ""))
        if place:
            found.setdefault(t.original, set()).add(place)
    return {src: next(iter(kinds)) for src, kinds in found.items() if len(kinds) == 1}


__all__ = ["BatchContext", "GENDERS", "PLACES", "answers", "ask", "describe_person", "numbered", "numbered_answer", "place_of",
           "places_of"]
