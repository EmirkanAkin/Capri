"""
Capri — Önceki sürümün çevirisi
===============================
Çeviri belleği oyunun klasörüne bağlıdır; yeni sürüm başka bir klasöre inince eski çeviri bulunamaz ve her satır yeniden
istenir. Burada aynı motorla ve aynı hedef dile yapılmış belleklere bakılır, diyaloglarının yeterince büyük bölümü ortak
olan oyun "önceki sürüm" sayılır. Karar kullanıcınındır (PreviousVersion, CapriBridge'e katılır); kabul edilirse
çeviriler, onaylar ve oyuna özel sözlük yeni klasörün belleğine kopyalanır, eskisi olduğu gibi kalır.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

import project_store
import translation_plan
from engine_catalog import MODEL_LABELS
from engine_common import cache_file_for
from project_store import (approved_path_for, cache_path_for, cache_suffix, project_glossary_path, read_json, review_path_for,
                           thousands, write_json)
from unchanged import asked_path

MIN_SHARED = 50             # en az bu kadar ortak diyalog
MIN_SHARE = 0.4             # iki oyundan kısa olanının diyaloglarının en az bu kadarı ortak
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def telling(line: str) -> bool:
    """Satır oyunu tanıtır mı: birkaç sözcüklük cümleler tanıtır, her oyunda geçen menü metinleri tanıtmaz."""
    return len(line.split()) >= 4 or (len(line) >= 8 and bool(_CJK.search(line)))


@dataclass
class Previous:
    """Bulunan önceki sürüm. models: {motor: bellek dosyası}."""
    stem: str
    title: str
    ready: int                                        # yeni sürümde de olan, çevirisi hazır satır (tahmini)
    models: Dict[str, Path] = field(default_factory=dict)
    best: str = ""                                    # en çok ortak satırı olan motor


def find(lines: Sequence[str], root: Path, engine: str, target: str, projects: Iterable[Dict[str, Any]] = (),
         have: Iterable[str] = (), total: Optional[int] = None) -> Optional[Previous]:
    """lines: yeni sürümün satırları (Ren'Py'de betiklerden alınan örnek; total: tahmini satır sayısı). have: bu klasörün
    belleğinde zaten hazır satırlar; bunların dışında kazanç yoksa önerilmez."""
    have = set(have)
    told: Set[str] = {line for line in lines if telling(line)}
    if len(told) < MIN_SHARED:
        return None
    scale = max(1.0, (total or len(lines)) / max(1, len(lines)))
    own = cache_file_for(root, project_store.DATA_DIR).stem
    suffixes = {cache_suffix(engine, model, target): model for model in MODEL_LABELS}
    found: Dict[str, Previous] = {}
    most: Dict[str, int] = {}
    for path in sorted((project_store.DATA_DIR / "cache").glob("*.json")):
        stem, suffix = path.stem[:12], path.stem[12:]
        if stem == own or suffix not in suffixes:
            continue
        cache = read_json(path, {})
        if not isinstance(cache, dict) or len(cache) < MIN_SHARED:
            continue
        shared = [line for line in told if line in cache]
        shorter = min(len(told) * scale, sum(map(telling, cache)))
        if len(shared) < MIN_SHARED or len(shared) * scale < shorter * MIN_SHARE \
                or sum(line not in have for line in shared) < MIN_SHARED:
            continue
        item = found.setdefault(stem, Previous(stem, "", 0))
        item.models[suffixes[suffix]] = path
        if len(shared) > most.get(stem, 0):
            most[stem], item.best = len(shared), suffixes[suffix]
            item.ready = int(sum(line in cache for line in lines) * scale)
    if not found:
        return None
    best = found[max(most, key=lambda stem: most[stem])]
    titles = {cache_file_for(Path(p["path"]), project_store.DATA_DIR).stem: p.get("title") or "" for p in projects if p.get("path")}
    best.title = titles.get(best.stem, "")
    return best


def _merge(old: Path, new: Path) -> None:
    """Eski dosyadaki kayıtlar yenisine eklenir; yenisinde olan değişmez."""
    before, now = read_json(old, None), read_json(new, None)
    if isinstance(before, dict):
        merged: Any = {**before, **(now if isinstance(now, dict) else {})}
    elif isinstance(before, list):
        merged = list(dict.fromkeys([*(now if isinstance(now, list) else []), *before]))
    else:
        return
    if merged != now:
        write_json(new, merged, indent=None)


def adopt(previous: Previous, root: Path, engine: str, target: str, model: str) -> int:
    """Çevirileri, inceleme / onay listelerini ve oyuna özel sözlüğü yeni klasöre kopyalar. Seçili motorla yapılmış
    çeviri yoksa en dolu bellek o motorun belleğine de yazılır. Seçili motorun belleğindeki satır sayısını döndürür."""
    sources = {**previous.models, **({} if model in previous.models else {model: previous.models[previous.best]})}
    for name, path in sources.items():
        own = cache_path_for(root, engine, name, target)
        for place in (lambda p: p, asked_path, review_path_for, approved_path_for):
            _merge(place(path), place(own))
    old = read_json(project_store.DATA_DIR / "glossaries" / f"{previous.stem}.json", {})
    path = project_glossary_path(root)
    now = read_json(path, {})
    if old:
        # Boş alanlar ve varsayılan hitap ("sen") eski sürümde seçilmiş olanı ezmesin
        keep = {k: v for k, v in now.items() if v not in ("", {}, [], None, False) and (k, v) != ("address", "sen")}
        write_json(path, {**old, **keep, **{part: {**(old.get(part) or {}), **(now.get(part) or {})} for part in ("terms", "people")}})
    return len(read_json(cache_path_for(root, engine, model, target), {}))


class PreviousVersion:
    """CapriBridge'in önceki sürüm yöntemleri."""

    def _find_previous(self, game: Dict[str, Any], lines: Optional[List[str]] = None) -> Optional[Previous]:
        """Kullanıcının reddetmediği önceki sürüm. lines verilmezse analizdeki satırlar kullanılır."""
        lines = lines or game.get("uniques") or game.get("sample") or []
        s, stats = self._settings, (game.get("analysis") or {}).get("stats") or {}
        total = None if game.get("uniques") else max(len(lines), stats.get("unique") or 0)
        found = find(lines, Path(game["root"]), game["type"], s["target"], self._library.list(),
                     read_json(self._cache_path(), {}), total)
        declined = (self._library.get(game["root"]) or {}).get("previous_declined") or []
        return found if found and found.stem not in declined else None

    def _previous_advice(self, game: Dict[str, Any], analysis: Dict[str, Any]) -> None:
        analysis["advice"] = [a for a in analysis.get("advice") or [] if a.get("action") != "adopt-previous"]
        found = self._find_previous({**game, "analysis": analysis})
        if found:
            analysis["advice"].insert(0, {
                "tone": "info", "action": "adopt-previous", "action_label": "Çeviriyi kullan",
                "text": f"Bu oyunun önceki sürümünün çevirisi bulundu: {self._previous_name(found)}. Kullanırsan değişmeyen "
                        f"satırlar (yaklaşık {thousands(found.ready)}) yeniden çevrilmez."})

    @staticmethod
    def _previous_name(found: Previous) -> str:
        return " · ".join(x for x in (found.title, MODEL_LABELS[found.best]) if x)

    def _offer_previous(self, game: Dict[str, Any], lines: Optional[List[str]] = None) -> bool:
        """Çeviri başlarken: önceki sürümün çevirisi varsa sorar ve alır. Toplu çeviride soru yanıtsız kalacağı için
        sorulmadan alınır: aynı satırın hazır çevirisidir, oyuna başka bir şey eklemez."""
        found = self._find_previous(game, lines)
        if not found:
            return False
        if not self._queue_running and not self._ask(
                "Önceki sürümün çevirisi bulundu",
                f"{self._previous_name(found)}\n\nKullanılsın mı? Değişmeyen satırlar (yaklaşık {thousands(found.ready)}) yeniden "
                "çevrilmez ve ücret harcamaz; yalnızca yeni satırlar çevrilir. Hayır dersen oyunun tamamı baştan çevrilir.",
                default=True):
            declined = (self._library.get(game["root"]) or {}).get("previous_declined") or []
            self._library.upsert(game["root"], touch=False, previous_declined=[*declined, found.stem])
            return False
        self._adopt_previous(game, found)
        return True

    def _adopt_previous(self, game: Dict[str, Any], found: Previous) -> int:
        count = adopt(found, Path(game["root"]), game["type"], self._settings["target"], self._settings["model"])
        self._log(f"Önceki sürümün çevirisi alındı: {self._previous_name(found)}")
        self._library.upsert(game["root"], touch=False, last_action="Önceki sürümün çevirisi alındı", last_action_at=time.time())
        self._notify("Önceki sürümün çevirisi alındı", f"{thousands(count)} satır hazır; yalnızca yeni satırlar çevrilecek.",
                     "ok", "archive")
        brief = translation_plan.current().brief
        fresh = self._brief()                          # terimler ve karakterler de geldi
        fresh.speakers, fresh.places = brief.speakers, brief.places
        fresh.set_order(brief.order)
        translation_plan.current().brief = fresh
        return count

    def adopt_previous(self) -> bool:
        """Stüdyo'daki "Çeviriyi kullan" düğmesi."""
        def task():
            game = self._require_game()
            found = self._find_previous(game)
            if not found:
                self._toast("Önceki sürümün çevirisi bulunamadı.", "warn")
                return
            self._adopt_previous(game, found)
            if game.get("analysis"):
                self._previous_advice(game, game["analysis"])
                self._emit_estimate(game)
                self._ui.emit("analysis", game["analysis"])
            self._emit_project(game["root"])

        return self._run_task("Önceki sürümün çevirisi", task)


__all__ = ["Previous", "PreviousVersion", "adopt", "find", "telling"]
