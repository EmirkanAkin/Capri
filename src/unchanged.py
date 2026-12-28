"""
Capri — Aynen kalan satırlar
============================
Çevirisi kaynağıyla aynı olan satır ya gerçekten aynen kalmalıdır (ad, ses, kod adı, zaten hedef dilde olan metin) ya da
çevrilmeden geçmiştir ("Kitchen", "Several hours later"). translation_check.problem yalnızca kesin durumları söyler; bu
modül kalanlara oyunun kendi çevirilerine bakarak karar verir: bir sözcük çevrilmiş cümlelerde hep aynen duruyorsa addır
("Susan"), hep değişmişse sıradan bir sözcüktür ("right" → "sağ").

Kararsız kalınan satır modele bir kez daha sorulur. Yanıt yine aynıysa kabul edilir ve not edilir (remember): aynı satır
sonraki çevirilerde yeniden sorulmaz.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Set

import text_discovery
import translation_check
from engine_common import interjection_only

SMALL_MODELS = ("opus", "nllb")
FINE, UNSURE, ORDINARY = 0, 1, 2       # aynen kalabilir · bilinmiyor · çevrilmesi gereken sıradan sözcük var

_CODE = re.compile(r"\{[^{}]*\}|\[[^\[\]]*\]|<[^<>]*>|\\[A-Za-z]+(?:\[[^\]]*\]|<[^>]*>)?|%\([^)]*\)\w|%\w+"
                   r"|\b(?:if|en)\([^()\r\n]*\)|https?://\S+|www\.\S+|\S*[\w-]\.[a-z]{2,4}(?:/\S*)?(?=\s|$)|#[0-9A-Fa-f]{3,8}\b"
                   r"|\b\w*[\d_]\w*\b")
_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)*")
_TURKISH = re.compile(r"[ğışĞİŞ]")
_LOWER_WORD = re.compile(r"(?<![^\W\d_])[a-z]{3,}(?![^\W\d_])")
_TURKISH_WORDS = frozenset("ve bir çok daha gibi için hem ile beni seni bana sana değil evet hayır yok".split())


def _words(text: str) -> list:
    return _WORD.findall(_CODE.sub(" ", text.replace("\u2019", "'")))


def _key(word: str) -> str:
    """Sayım anahtarı: küçük harf, iyelik ve Türkçe ek ayrılmış ("Susan's", "Susan'ın" → "susan"; "don't" kalır)."""
    word = word.replace("İ", "i").lower()
    head, _sep, tail = word.partition("'")
    return word if tail in ("t", "re", "ve", "ll", "m", "d") else head


def _sound(word: str) -> bool:
    return bool(re.search(r"(.)\1\1", word.lower())) or interjection_only(word)


class Judge:
    """Oyunun şimdiye kadarki çevirilerinden sözcük kanıtı: kaynakta kaç satırda geçiyor, kaçında aynen kalmış."""

    def __init__(self, translations: Mapping[str, str], target_lang: str = "tr", lines: Iterable[str] = ()):
        """lines: oyunun satırları; içlerinde küçük harfle geçen sözcük ("the kitchen") ad değildir. İlk çeviride,
        henüz çeviri kanıtı yokken işe yarar."""
        self.turkish, self.english = target_lang.startswith("tr"), target_lang.startswith("en")
        self.common = {w for text in lines for w in _LOWER_WORD.findall(_CODE.sub(" ", text))}
        self.seen: Dict[str, int] = {}
        self.kept: Dict[str, int] = {}
        self.target: Set[str] = set()
        for source, target in translations.items():
            if isinstance(target, str) and target and target != source:
                there = {_key(w) for w in _words(target)}
                self.target |= there
                for key in {_key(w) for w in _words(source)}:
                    self.seen[key] = self.seen.get(key, 0) + 1
                    if key in there:
                        self.kept[key] = self.kept.get(key, 0) + 1

    def level(self, text: str) -> int:
        """Aynen kalmış bir satır için karar: FINE, UNSURE ya da ORDINARY."""
        words = _words(text)
        if not words or ("_" in text and " " not in text.strip()):
            return FINE
        if self.turkish and (text_discovery.already_turkish(text)
                             or ((_TURKISH.search(text) or any(_key(w) in _TURKISH_WORDS for w in words))
                                 and not any(_key(w) in translation_check.ENGLISH for w in words))):
            return FINE
        if self.english and any(_key(w) in translation_check.ENGLISH for w in words):
            return FINE                                    # zaten hedef dilde
        if len(words) == 1 and words[0] == text.strip() and text.strip().islower() and words[0].isascii():
            return FINE                                    # tek başına küçük harfli sözcük: çoğunlukla kod adı ("vpgrid")
        level = FINE
        for word in words:
            key = _key(word)
            if len(key) < 2 or (word.isupper() and len(word) <= 3) or _sound(word):
                continue
            seen = self.seen.get(key, 0)
            if seen:
                if self.kept.get(key, 0) * 2 >= seen:
                    continue                               # cümlelerde de aynen kalıyor: ad ya da ödünç sözcük
                return ORDINARY
            if key in self.target:
                continue                                   # hedef dilin sözcüğü
            if not self.english and (key in translation_check.ENGLISH or key in self.common
                                     or (word.islower() and len(word) >= 3 and len(words) > 1)):
                return ORDINARY
            level = UNSURE
        return level


# ── Bir kez daha sorulup yine aynen gelenler ─────────────────────────────────────
def asked_path(cache_path: Path) -> Path:
    return Path(cache_path).with_suffix(".asked")


def asked(cache_path: Optional[Path]) -> Set[str]:
    if not cache_path:
        return set()
    try:
        data = json.loads(asked_path(cache_path).read_text(encoding="utf-8"))
        return set(data) if isinstance(data, list) else set()
    except (OSError, ValueError):
        return set()


def remember(sent: Iterable[str], cache: Mapping[str, str], cache_path: Optional[Path], failed: Iterable[str] = ()) -> None:
    """Çeviri bitince: modele sorulup aynen gelen satırlar not edilir. Çevrilemeyenler (failed) edilmez."""
    if not cache_path:
        return
    failed = set(failed)
    same = {s for s in sent if cache.get(s) == s and s not in failed}
    known = asked(cache_path)
    if same - known:
        from fileio import atomic_write_text
        atomic_write_text(asked_path(cache_path), json.dumps(sorted(known | same), ensure_ascii=False))


def outdated(lines: Iterable[str], cache: Mapping[str, str], cache_path: Optional[Path] = None, target_lang: str = "tr",
             model: str = "", keep: Iterable[str] = ()) -> Set[str]:
    """Bellekte duran ama yeniden istenmesi gereken satırlar: bozuk / kaynak dilde kalmış olanlar ve daha önce ikinci kez
    sorulmamış kararsız satırlar. model: küçük çevrimdışı modeller (SMALL_MODELS) adları da çevirdiği için onlara
    yalnızca sıradan sözcük içerenler gider. keep: karşılığı sözlükten gelen, dokunulmayacak satırlar. Editörde
    onaylanan satırlar da yeniden istenmez."""
    from project_store import approved_lines
    keep = set(keep) | set(approved_lines(cache_path, cache))
    found, same = set(), []
    for src in lines:
        old = cache.get(src)
        if not isinstance(old, str) or src in keep or interjection_only(src):
            continue
        if translation_check.stale(src, old, target_lang):
            found.add(src)
        elif old == src:
            same.append(src)
    if same:
        done = asked(cache_path)
        same = [s for s in same if s not in done]
    if same:
        judge, least = Judge(cache, target_lang), ORDINARY if model in SMALL_MODELS else UNSURE
        found.update(s for s in same if judge.level(s) >= least)
    return found


def untranslated(sent: Iterable[str], cache: Mapping[str, str], target_lang: str = "tr", failed: Iterable[str] = ()) -> List[str]:
    """Bu çalışmada modele gidip aynen geri gelen, sıradan sözcük içeren satırlar: çalışma sonunda, oyunun bütün
    çevirileri kanıt olarak eldeyken bir kez daha istenir. Yanıt yine aynıysa satır öyle kabul edilir."""
    failed = set(failed)
    same = [s for s in dict.fromkeys(sent) if cache.get(s) == s and s not in failed and not interjection_only(s)]
    if not same:
        return []
    judge = Judge(cache, target_lang)
    return [s for s in same if judge.level(s) == ORDINARY][:translation_check.RETRY_LIMIT]


def retry_note(target_lang: str) -> str:
    """İkinci sorunun talimatına eklenen not."""
    if target_lang == "tr":
        return ("\n\nBu satırlar önceki yanıtta çevrilmeden geri geldi. Her birini çevir; yalnızca özel ad ya da ses "
                "taklidi olan satırı aynen bırak.")
    return ("\n\nThese lines came back untranslated in the previous answer. Translate every one of them; leave a line as it "
            "is only if it is a proper name or a sound.")


__all__ = ["Judge", "FINE", "UNSURE", "ORDINARY", "SMALL_MODELS", "outdated", "untranslated", "retry_note", "remember", "asked", "asked_path"]
