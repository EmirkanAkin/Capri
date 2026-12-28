"""
Capri — Satır denetimleri
=========================
Çevirinin kaynağıyla uyuşmadığı, kuralla görülebilen durumlar: sayı farkı, cümle sonu noktalaması ve aşırı uzunluk.
Etiket, terim ve kutuya sığma denetimleri kendi modüllerindedir; `LineReview` hepsini birleştirir. Editör satırları bu
türlere göre süzer ve her türü ayrı düzelttirir (KINDS).
"""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Set, Tuple

import text_fit
from batch_request import BatchContext
from game_terms import TermRules, term_lost, term_rules
from providers import placeholders_valid


# tür: Editör'de satırda ve süzgeçte yazan ad
KINDS: Dict[str, str] = {
    "untranslated": "Çevrilmedi", "tags": "Etiket ya da değişken farklı", "term": "Oyun terimi çeviride yok",
    "number": "Sayı farklı", "ending": "Cümle sonu farklı", "long": "Çok uzun çeviri",
    "fit": "Kutuya sığmayabilir", "review": "İncelenmeli",
}
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_TAGS = re.compile(r"\{[^{}]*\}|\[[^\[\]]*\]|<[^<>]*>|\\[A-Za-z]+(?:\[[^\]]*\])?|%[A-Za-z]|\$\w+")
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_ENDING = re.compile(r"([.!?…。！？]+)[\"'”’»)\]*~\s]*$")
_CLOCK = re.compile(r"\d{1,2}(?:[:.]\d{2})?\s*[ap]\.?m\b", re.I)      # "10:20PM" → "22:20": saat biçimi değişebilir
_TIME = re.compile(r"\b\d{1,2}[:.]\d{2}\b")
_WONDER = re.compile(r"\bwonder\b", re.I)
SPELLED = 20                # bu sayıya kadar olanlar ve yuvarlak sayılar yazıyla da yazılabilir ("2 elma" → "iki elma")
ROUND = {"100", "1000", "1000000"}


def _plain(text: str) -> str:
    return _TAGS.sub(" ", text)


def _numbers(text: str) -> Counter:
    return Counter(re.sub(r"[.,]", "", n).lstrip("0") or "0" for n in _NUMBER.findall(text))


def number_differs(src: str, tr: str) -> bool:
    """Kaynaktaki sayı çeviride başka bir sayı olmuş ya da büyük bir sayı düşmüş. Yalnızca çeviride olan sayı sorun
    sayılmaz: kaynakta yazıyla geçmiş olabilir ("thirty minutes" → "30 dakika")."""
    src, tr = unicodedata.normalize("NFKC", _plain(src)), unicodedata.normalize("NFKC", _plain(tr))
    if _CLOCK.search(src):
        src, tr = _CLOCK.sub(" ", src), _TIME.sub(" ", _CLOCK.sub(" ", tr))
    a, b = _numbers(src), _numbers(tr)
    lost, new = a - b, b - a
    return bool(lost and new) or any(int(n) > SPELLED and n not in ROUND for n in lost)


def _end(text: str) -> str:
    match = _ENDING.search(_plain(text))
    marks = match.group(1) if match else ""
    return "?" if re.search("[?？]", marks) else "." if marks else ""


def ending_differs(src: str, tr: str) -> bool:
    """Soru işareti ya da cümle sonu kaybolmuş: çoğu kez cümlenin sonu çevrilmemiştir. Tersi (kaynakta olmayan soru
    işareti) sorun sayılmaz: "I wonder if…" Türkçede soru olur."""
    a, b = _end(src), _end(tr)
    if a == "." and not b:
        return len(src.split()) > 2 or bool(_CJK.search(src))        # "Cont.", "Mr.": kısaltma
    return a != b and (not b or (a == "?" and "!" not in src[-4:] and not _WONDER.search(src)))


def too_long(src: str, tr: str) -> bool:
    a, b = len(" ".join(_plain(src).split())), len(" ".join(_plain(tr).split()))
    return not _CJK.search(src) and b > 40 and b > a * 2 + 15


def kinds(src: str, tr: str) -> List[str]:
    """Satırda görülen sorun türleri (KINDS anahtarları); aynen kalmış ya da boş çeviride bakılmaz."""
    if not tr or tr == src:
        return []
    return [kind for kind, wrong in (("number", number_differs), ("ending", ending_differs), ("long", too_long)) if wrong(src, tr)]


@dataclass
class LineReview:
    """Bir çeviri belleğinin inceleme bilgisi: satırın neden incelenmesi gerektiği, onaylı satırlar ve çevresindeki
    satırlar. Onay yalnızca satırın çevirisi onaylandığı günkü gibiyken geçerlidir."""
    terms: Dict[str, str] = field(default_factory=dict)
    limits: Dict[str, int] = field(default_factory=dict)          # metin kutusuna sığan en çok karakter (text_fit)
    engine: str = ""
    brief: BatchContext = field(default_factory=BatchContext)     # satır sırası, konuşanlar
    untranslated: Callable[[str], bool] = lambda text: True       # aynen kalmış satır çevrilmemiş mi sayılır
    listed: Set[str] = field(default_factory=set)                 # çeviride inceleme listesine yazılan satırlar
    approved: Dict[str, str] = field(default_factory=dict)        # {satır: onaylanan çeviri}

    def __post_init__(self) -> None:
        self.rules: TermRules = term_rules(self.terms)
        self._held: Dict[str, Tuple[str, List[str]]] = {}

    def is_approved(self, src: str, tr: str) -> bool:
        return bool(tr) and self.approved.get(src) == tr

    def problems(self, src: str, tr: str) -> List[str]:
        """Kuralla görülen sorunlar (KINDS anahtarları); çevirisi değişmeyen satırda yeniden hesaplanmaz."""
        held = self._held.get(src)
        if held and held[0] == tr:
            return held[1]
        found = []
        if not tr or tr == src:
            if src in self.listed or self.untranslated(src):
                found.append("untranslated")
        elif not placeholders_valid(src, tr):
            found.append("tags")
        if term_lost(src, tr, self.rules):
            found.append("term")
        if text_fit.too_long(src, tr, self.limits.get(src), self.engine):
            found.append("fit")
        found += [kind for kind in kinds(src, tr) if kind != "long" or "fit" not in found]
        self._held[src] = (tr, found)
        return found

    def kinds(self, src: str, tr: str) -> List[str]:
        """Editörde satırın neden işaretli olduğu; onaylı satır işaretlenmez."""
        if self.is_approved(src, tr):
            return []
        return self.problems(src, tr) or (["review"] if src in self.listed else [])

    def label(self, src: str, kind: str) -> str:
        return f"{KINDS[kind]} (en çok {self.limits[src]} karakter)" if kind == "fit" else KINDS[kind]

    def request(self, src: str, found: List[str]) -> str:
        """Düzeltmesi istenen modele giden sorun açıklaması (İngilizce)."""
        pairs = "; ".join(f"{k} → {self.terms[k]}" for k in self.rules.within([src])[:5] if k in self.terms)
        texts = {
            "untranslated": "still untranslated: translate it",
            "tags": "tags/variables differ from the source: keep every tag and variable exactly once",
            "term": f"a game term is missing; use exactly: {pairs}",
            "number": "a number differs from the source: keep every number",
            "ending": "the end of the sentence is missing or its final punctuation differs: translate the whole line",
            "long": "much longer than the source: translate only what this line says, add nothing",
            "fit": text_fit.describe(self.limits[src], self.engine) if self.limits.get(src) else "shorten it",
            "review": "review and improve the translation",
        }
        return "; ".join(texts[kind] for kind in found)

    def ordered(self, lines: List[str]) -> List[str]:
        """Satırlar oyundaki sırayla; sırası bilinmeyenler sonda."""
        known = set(lines)
        return list(dict.fromkeys([*(s for s in self.brief.order if s in known), *lines]))


__all__ = ["KINDS", "LineReview", "ending_differs", "kinds", "number_differs", "too_long"]
