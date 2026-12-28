"""
Capri — Ren'Py kalite geçişi
============================
`QualitySteps`, CapriBridge'in parçası: çeviriden sonra şüpheli satırları bulup seçilen motora düzelttirme.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List

import packed_text
import providers as prov
from engine_catalog import MODEL_LABELS
from engine_common import TranslationCache
from languages import renpy_language_name
from project_store import approved_lines, quality_path_for, read_json, thousands, write_json
from user_errors import UserError


class QualitySteps:
    def _quality_provider(self) -> str:
        import local_llm
        from engine_common import ollama_family
        model = self._settings["model"]
        if model == "local" and local_llm.family(self._local_model_id()) == "gemma4":
            return "local"                                          # dahili Gemma 4 sohbet modeli
        translation_only = model == "local" or (
            model == "ollama" and ollama_family(prov.load_provider_config().ollama_model) != "chat")
        if model in prov.LLM_PROVIDERS and not translation_only:   # TranslateGemma/MiLMMT düzeltme yazamaz
            return model
        if prov.load_provider_config().gemini_keys:
            return "gemini"
        raise UserError("Kalite editörü bir sohbet modeli ister: Gemini, OpenAI, Claude, Ollama ya da yerel Gemma 4 seçin.")

    def _completer(self, provider: str, cfg: Any) -> Callable[[str, str], str]:
        if provider != "local":
            return lambda system, user: prov.llm_complete(provider, system, user, cfg)
        local = self._local_model_id()
        return lambda system, user: prov.llm_complete(provider, system, user, cfg, local_model=local)

    def _quality_edits(self, sources: List[str], translations: Dict[str, str]) -> Dict[str, str]:
        """Ren'Py dışı motorlar: sorunlu taslakları düzeltir, önbelleğe yazar ve düzeltmeleri döndürür."""
        from renpy_quality import quality_edit_pairs
        provider = self._quality_provider()
        cfg = prov.load_provider_config()
        self._stage("translate", f"Kalite editörü sorunlu satırları düzeltiyor ({MODEL_LABELS[provider]})")
        cache_path = self._cache_path()
        seen_path = quality_path_for(cache_path)
        seen = read_json(seen_path, {})
        settled = seen.setdefault(provider, {})      # başka modele geçilirse satırlara o da bakar
        before, edits = dict(settled), {}
        approved = approved_lines(cache_path, translations)
        try:
            quality_edit_pairs([s for s in sources if s not in approved], translations, self._completer(provider, cfg),
                               target_lang=self._settings["target"], log=self._log, progress=self._progress,
                               extra_instruction=self._extra_instruction(), settled=settled, edits=edits,
                               brief=self._run_brief(translations))
        finally:                          # iş durdurulsa da gelen düzeltmeler önbellekte kalır
            if edits:
                cache = TranslationCache(cache_path)
                cache.load()
                cache.update(edits)
                cache.save()
            if settled != before:
                seen_path.parent.mkdir(parents=True, exist_ok=True)
                write_json(seen_path, seen, indent=None)
        if edits:
            self._notify("Kalite editörü tamamlandı", f"{thousands(len(edits))} satır düzeltildi ({MODEL_LABELS[provider]}).", "ok", "edit")
        return edits

    def _run_quality(self, tl_dir: Path) -> Dict[str, int]:
        from renpy_quality import quality_edit_with_llm
        provider = self._quality_provider()
        cfg = prov.load_provider_config()
        self._status(f"Kalite editörü çalışıyor ({MODEL_LABELS[provider]})…")
        cache = read_json(self._cache_path(), {})
        result = quality_edit_with_llm(
            tl_dir, self._cache_path(), self._completer(provider, cfg),
            log=self._log, progress=self._progress, extra_instruction=self._extra_instruction(),
            target_lang=self._settings["target"], brief=self._run_brief(cache),
            skip=approved_lines(self._cache_path(), cache),
        )
        self._notify("Kalite editörü tamamlandı",
                     f"{thousands(result['candidates'])} sorunlu taslaktan {thousands(result['edited'])} satır düzeltildi "
                     f"({MODEL_LABELS[provider]}).", "ok", "edit")
        return result

    def quality_pass(self) -> bool:
        """Mevcut Ren'Py çevirisinde yalnızca kalite editörünü çalıştırır."""
        def task():
            game = self._require_game()
            from engine_renpy import analyze_game
            if game["type"] != "renpy":
                uniques = game.get("uniques") or []
                cache = read_json(self._cache_path(), {})
                if not uniques or not cache:
                    raise UserError("Önce çeviriyi başlat; düzeltilecek çeviri yok.")
                if self._quality_edits(uniques, {u: cache[u] for u in uniques if u in cache}):
                    written = getattr(self, f"_apply_{game['type']}")(game, packed_text.writable(read_json(self._cache_path(), {})))
                    self._status(f"Düzeltmeler oyuna yazıldı: {thousands(written)} satır.", "ok")
                return
            tl_dir = analyze_game(game["root"], self._log, language=renpy_language_name(self._settings["target"])).tl_dir
            if not tl_dir.is_dir():
                raise UserError("Önce çeviriyi başlatın; Türkçe çeviri klasörü yok.")
            self._run_quality(tl_dir)

        return self._run_task("Kalite editörü", task)
