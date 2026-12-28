"""
Capri — Öğrenilenler
====================
`LearnedMemory`, CapriBridge'in parçası: oyunlar arası ortak çeviri belleği, kullanıcının düzeltmeleri ve metin kutusuna
sığma sınırları.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Optional

import project_store
import text_fit
from engine_common import cache_file_for
from game_detect import MEMORY_LIMIT, is_ui_text
from languages import renpy_language_name
from library import ProjectLibrary
from project_store import read_json, thousands, write_json


class LearnedMemory:
    def _memory_file(self) -> Path:
        return project_store.DATA_DIR / "memory" / f"ui_{self._settings['target']}.json"

    def _fixes_file(self) -> Path:
        return project_store.DATA_DIR / "memory" / f"fixes_{self._settings['target']}.json"

    def _seed_memory(self, cache_path: Path) -> int:
        """Başka oyunlarda çevrilmiş arayüz metinlerini ve Çeviri Editörü'nde elle yapılmış düzeltmeleri bu oyunun
        önbelleğine ekler. Bu oyunda zaten çevrilmiş satırlara dokunmaz."""
        if not self._settings.get("memory", True):
            return 0
        memory = read_json(self._memory_file(), {})
        fixes = read_json(self._fixes_file(), {})
        memory = memory if isinstance(memory, dict) else {}
        fixes = fixes if isinstance(fixes, dict) else {}
        if not memory and not fixes:
            return 0
        cache = read_json(cache_path, {})
        if not isinstance(cache, dict):
            return 0
        from_fixes = {s: t for s, t in fixes.items() if isinstance(s, str) and isinstance(t, str) and t and s not in cache}
        from_memory = {s: t for s, t in memory.items() if s not in cache and s not in from_fixes}
        if from_fixes or from_memory:
            cache.update(from_memory)
            cache.update(from_fixes)
            write_json(cache_path, cache, indent=None)
        if from_memory:
            self._log(f"Ortak çeviri belleği: {thousands(len(from_memory))} arayüz metni hazır (başka oyunlarda çevrilmişti)")
        if from_fixes:
            self._log(f"Düzeltme belleği: {thousands(len(from_fixes))} satır başka oyunlarda elle düzelttiğin hâliyle geldi")
        return len(from_memory) + len(from_fixes)

    def _learn_fixes(self, fixes: Dict[str, str]) -> int:
        """Çeviri Editörü'nde elle düzeltilen satırlar: aynı cümle başka oyunda (ör. serinin devamında) geçerse
        makine çevirisi yerine bu hâli kullanılır. Kısa arayüz metinleri ortak bellekte de güncellenir."""
        fixes = {s: t for s, t in fixes.items() if isinstance(s, str) and isinstance(t, str) and s and t and t != s}
        if not fixes or not self._settings.get("memory", True):
            return 0
        stored = read_json(self._fixes_file(), {})
        stored = stored if isinstance(stored, dict) else {}
        for source in fixes:
            stored.pop(source, None)            # yeniden düzeltilen satır en yeniler arasına geçer
        stored.update(fixes)
        if len(stored) > MEMORY_LIMIT:
            stored = dict(list(stored.items())[-MEMORY_LIMIT:])
        write_json(self._fixes_file(), stored)
        ui = {s: t for s, t in fixes.items() if is_ui_text(s)}
        if ui:
            memory = read_json(self._memory_file(), {})
            memory = memory if isinstance(memory, dict) else {}
            memory.update(ui)
            write_json(self._memory_file(), memory)
        return len(fixes)

    def _learn_memory(self, cache_path: Path, cache: Optional[Dict[str, str]] = None) -> int:
        """Bu oyunda çevrilen kısa arayüz metinlerini ortak belleğe ekler. cache: zaten okunmuş önbellek."""
        if not self._settings.get("memory", True):
            return 0
        cache = read_json(cache_path, {}) if cache is None else cache
        memory = read_json(self._memory_file(), {})
        if not isinstance(cache, dict) or not isinstance(memory, dict):
            return 0
        new = {s: t for s, t in cache.items()
               if isinstance(t, str) and t and t != s and s not in memory and is_ui_text(s)}
        if new:
            memory.update(new)
            if len(memory) > MEMORY_LIMIT:            # en eskiler düşer
                memory = dict(list(memory.items())[-MEMORY_LIMIT:])
            write_json(self._memory_file(), memory)
        return len(new)

    def _fit_path(self, game: Dict[str, Any]) -> Path:
        return project_store.DATA_DIR / "reports" / f"{cache_file_for(Path(game['root']), project_store.DATA_DIR).stem}_{game['type']}.fit.json"

    def _save_fit(self, game: Dict[str, Any], limits: Dict[str, int]) -> None:
        text_fit.save_limits(self._fit_path(game), limits)

    def _fit_limits(self, game: Dict[str, Any]) -> Dict[str, int]:
        """Kaynak satır → metin kutusuna sığan en çok karakter. Ren'Py'de çeviri klasöründen hesaplanır (bir kez)."""
        path = self._fit_path(game)
        if game["type"] == "renpy" and not path.exists():
            if ProjectLibrary.key(game["root"]) in self._fit_missing:   # çeviri klasörü yok: analiz her seferinde yinelenmez
                return {}
            from engine_renpy import analyze_game
            info = analyze_game(game["root"], lambda s: None, language=renpy_language_name(self._settings["target"]))
            if not info.tl_dir.is_dir():
                self._fit_missing.add(ProjectLibrary.key(game["root"]))
                return {}
            self._save_fit(game, text_fit.renpy_limits(info.game_dir, info.tl_dir))
        return text_fit.load_limits(path)
