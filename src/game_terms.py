"""
Capri — Oyuna özel terim kuralları
==================================
Sözlükteki karakter ve yer adlarının çeviride korunup korunmadığını denetler (inceleme listesi, editör, tutarsızlıklar).
"""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple


_NO_SPACES = r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\u0e00-\u0e7f]"      # sözcükleri boşlukla ayırmayan yazılar


def _bounded(source: str) -> str:
    """Terimin deseni: sözcük sınırında aranır; Japonca, Çince gibi yazılarda sözcük sınırı boşlukla belli olmaz."""
    before = "" if re.match(_NO_SPACES, source[0]) else r"(?<![\w])"
    after = "" if re.match(_NO_SPACES, source[-1]) else r"(?![\w])"
    return before + re.escape(source) + after


class TermRules:
    """Oyuna özel terim kuralları. Bütün terimler tek bir birleşik desenle önce elenir (satırların çoğunda hiçbir terim
    geçmez); yalnızca eşleşen satırlarda, metninde geçen terimlerin kendi kuralı denetlenir. Sonuç terim başına ayrı
    arayan eski yöntemle birebir aynıdır, ama satır × terim kadar regex araması yapılmaz."""

    def __init__(self, terms: Dict[str, str], shortest: int = 3):
        """shortest: bundan kısa Latin harfli terimler alınmaz ("HP" başka bir sözcüğün parçası sanılabilir)."""
        self.rules: List[Tuple["re.Pattern", str, str]] = []
        self.names: Dict[str, Tuple[str, str]] = {}      # küçük harfli kaynak → (kaynak, hedef) özgün yazımlarıyla
        sources = set()
        for source, target in (terms or {}).items():
            source, target = str(source).strip(), str(target or "").strip()
            if not source or not target or (len(source) < shortest and not re.match(_NO_SPACES, source)):
                continue
            flags = 0 if source[:1].isupper() else re.IGNORECASE
            self.rules.append((re.compile(_bounded(source), flags), target.casefold(),
                               source.casefold()))
            self.names[source.casefold()] = (source, target)
            sources.add(source)
        # Ön eleme özgün yazımla kurulur: "İ".casefold() iki karakterdir ve büyük/küçük harf duyarsız regex onu "İ" ile eşleştirmez
        alternatives = sorted((_bounded(x) for x in sources), key=len, reverse=True)
        self.any = re.compile("|".join(alternatives), re.IGNORECASE) if alternatives else None

    def __bool__(self) -> bool:
        return bool(self.rules)

    def lost(self, src: str, tr: str) -> bool:
        if not self.rules or not tr or tr == src or not self.any.search(src):
            return False
        lowered, folded = src.casefold(), tr.casefold()
        return any(key in lowered and target not in folded and rx.search(src) for rx, target, key in self.rules)

    def within(self, texts: Iterable[str]) -> List[str]:
        """Bu satırlarda geçen terimler (özgün yazımlarıyla, ilk geçiş sırasıyla)."""
        found: Dict[str, None] = {}
        for text in texts if self.any else ():
            if self.any.search(text):
                lowered = text.casefold()
                for rx, _target, key in self.rules:
                    if key in lowered and key not in found and rx.search(text):
                        found[key] = None
        return [self.names[key][0] for key in found]

    def missing(self, src: str, tr: str) -> List[str]:
        """Kaynakta geçip çeviride bulunmayan terimlerin küçük harfli anahtarları (lost ile aynı kural)."""
        if not self.lost(src, tr):
            return []
        lowered, folded = src.casefold(), tr.casefold()
        return [key for rx, target, key in self.rules if key in lowered and target not in folded and rx.search(src)]

    def groups(self, cache: Dict[str, str], limit: int = 200, per_group: int = 50) -> List[Dict[str, Any]]:
        """Sözlükteki terimi kaybeden satırlar, terime göre gruplu (Editör'deki "Tutarsız" sekmesi). En çok satırı
        etkileyen terim önce gelir."""
        found: Dict[str, List[Dict[str, str]]] = {}
        counts: Dict[str, int] = {}
        for src, tr in cache.items():
            if isinstance(tr, str):
                for key in self.missing(src, tr):
                    counts[key] = counts.get(key, 0) + 1
                    rows = found.setdefault(key, [])
                    if len(rows) < per_group:
                        rows.append({"src": src, "tr": tr})
        out = []
        for key in sorted(found, key=lambda k: -counts[k])[:limit]:
            source, target = self.names[key]
            out.append({"kind": "term", "key": source, "target": target, "count": counts[key], "items": found[key]})
        return out


def term_rules(terms: Dict[str, str]) -> TermRules:
    return TermRules(terms)


def term_lost(src: str, tr: str, rules: Optional[TermRules]) -> bool:
    return bool(rules) and rules.lost(src, tr)


def term_inconsistencies(cache: Dict[str, str], terms: Dict[str, str], limit: int = 5000) -> List[str]:
    """Oyuna özel terimler (karakter adları, yer adları…) kaynakta geçip çeviride hiç geçmiyorsa o satırlar.
    Türkçe ekler sorun olmaz ("Elena'ya" içinde "Elena" var). Genel sözlük kullanılmaz: "Save" gibi sözcükler cümle
    içinde başka türlü çevrilebilir."""
    rules = term_rules(terms)
    if not rules:
        return []
    found = []
    for src, tr in cache.items():
        if term_lost(src, tr, rules):
            found.append(src)
            if len(found) >= limit:
                break
    return found
