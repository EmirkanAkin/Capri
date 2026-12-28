"""
Capri — metnin içinde saklanan JSON
===================================
Oyunlar bir yazıyı başka bir yazının içine JSON olarak koyabilir: tırnaklı ("\\"Hello\\\\nthere\\""), liste (["…", "…"]) ya da
nesne ({"text": "…"}). Oyun bu değeri JSON olarak okur; çeviride tek bir kaçış bozulursa ekran yerine hata gösterir.

Hangi motordan gelirse gelsin kural aynıdır: böyle bir değer modele paketiyle gitmez. İçindeki yazılar çıkarılır, tek tek
çevrilir ve değer aynı biçimde yeniden kurulur (translate). Paketi bozulmuş bir çeviri de hiçbir yoldan kabul edilmez
(broken: translation_check.problem ve patch_safety kullanır).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

_ENDS = {'"': '"', "[": "]", "{": "}"}
_LETTER = re.compile(r"[^\W\d_]")
_DEPTH = 6


def is_json(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except (ValueError, RecursionError):
        return False


def parse(text: Any) -> Any:
    """Metin bir JSON paketiyse içindeki değer (str / list / dict), değilse None. Kaçışı olmayan tırnaklı cümle
    ("Hello.") paket sayılmaz: konuşmaların çoğu böyle yazılır ve modelin tırnağı değiştirmesi zararsızdır."""
    if not isinstance(text, str):
        return None
    body = text.strip()
    if len(body) < 3 or _ENDS.get(body[0]) != body[-1] or (body[0] == '"' and "\\" not in body):
        return None
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, str) or (isinstance(value, (list, dict)) and value) else None


def _same_shape(a: Any, b: Any) -> bool:
    if isinstance(a, dict):
        return isinstance(b, dict) and a.keys() == b.keys() and all(_same_shape(v, b[k]) for k, v in a.items())
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(map(_same_shape, a, b))
    if isinstance(a, str):
        return isinstance(b, str) and not broken(a, b)
    return type(a) is type(b) and a == b


def broken(source: str, target: str) -> bool:
    """Kaynak bir JSON paketi, çevirisi ise aynı biçimde okunamıyor mu."""
    value = parse(source)
    if value is None or source == target:
        return False
    try:
        return not _same_shape(value, json.loads(target.strip()))
    except (ValueError, RecursionError):
        return True


def _map(value: Any, change: Callable[[str], str], lang: str, depth: int = 0) -> Any:
    """Değerin içindeki okunacak yazılara change uygular; kod adları, dosya yolları ve sayılar aynen kalır."""
    if isinstance(value, str):
        return _change(value, change, lang, depth)
    from engine_json import _leaves, select_strings
    places = {place for place, _text in select_strings(_leaves(value), lang)}

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, dict):
            return {k: walk(v, f"{path}.{k}" if path else str(k)) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, f"{path}[{i}]") for i, v in enumerate(node)]
        if isinstance(node, str) and (path in places or parse(node) is not None):
            return _change(node, change, lang, depth)
        return node
    return walk(value, "")


def _change(text: str, change: Callable[[str], str], lang: str, depth: int) -> str:
    inner = parse(text) if depth < _DEPTH else None
    if inner is None:
        return change(text) if _LETTER.search(text) else text
    new = _map(inner, change, lang, depth + 1)
    if new == inner:
        return text
    lead, tail = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
    spaced = json.dumps(inner, ensure_ascii=False) == text.strip()
    plain = re.search(r"\\u[0-9a-fA-F]{4}", text) is None        # oyun harfleri \uXXXX olarak yazıyorsa öyle kalır
    return lead + json.dumps(new, ensure_ascii=not plain, separators=None if spaced else (",", ":")) + tail


def texts(source: str, lang: str = "en") -> List[str]:
    """Paketin içindeki çevrilecek yazılar (tekrarsız, sırayla)."""
    found: List[str] = []

    def collect(text: str) -> str:
        found.append(text)
        return text
    _change(source, collect, lang, 0)
    return list(dict.fromkeys(found))


def rebuild(source: str, translations: Mapping[str, str], lang: str = "en") -> str:
    """Paket, içindeki yazılar çevrilmiş olarak."""
    return _change(source, lambda text: translations.get(text) or text, lang, 0)


def translate(sources: Iterable[str], call: Callable[[List[str]], Dict[str, str]], cache_path: Optional[Path] = None,
              lang: str = "en") -> Dict[str, str]:
    """call(metinler) → {metin: çeviri} işlevini, paketleri açarak çağırır. Paketlerin yeni hâli de sonuçta ve bellekte
    durur (ilerleme tahmini ve oyuna yeniden yazma onları da çevrilmiş görsün)."""
    import translation_plan
    sources = list(sources)
    packed = {s: texts(s, lang) for s in sources if parse(s) is not None}
    if not packed:
        return call(sources)
    skipped = translation_plan.current().exclude            # seçilmeyen dosyadaki paket açılmaz
    inner = [t for s, found in packed.items() if s not in skipped for t in found]
    result = call(list(dict.fromkeys([s for s in sources if s not in packed] + inner)))
    done = {}
    for source in packed:
        new = source if source in skipped else rebuild(source, result, lang)
        if new != source:
            done[source] = new
        elif source in result:                              # paketiyle çevrilmiş eski kayıt: geçerliyse kalır
            if broken(source, result[source]):
                result[source] = source
        else:
            result[source] = source
    result.update(done)
    if done and cache_path is not None:
        from engine_common import TranslationCache
        cache = TranslationCache(cache_path)
        cache.load()
        cache.update(done)
        cache.save()
    return result


def writable(translations: Mapping[str, str]) -> Dict[str, str]:
    """Oyuna yazılabilecek çeviriler: paketi bozulmuş olanlar (ör. Editör'de elle değiştirilen) alınmaz, özgünü kalır."""
    return {s: t for s, t in translations.items() if not (isinstance(t, str) and broken(s, t))}


__all__ = ["broken", "is_json", "parse", "rebuild", "texts", "translate", "writable"]
