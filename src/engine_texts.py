"""
Capri — Unity ve Unreal satırlarını çevirme
===========================================
İki motorun metinleri aynı yoldan geçer: önbellek, sözlük, ünlemler, çevrilmeden kalmış satırları yeniden isteme ve
seçilen model. Motora özgü olan yalnızca korunacak etiketler, modele söylenen ad ve hazır menü terimleridir.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

import cloud_providers
import swallowed
import unchanged
from engine_common import (Glossary, LogFn, ProgressFn, ProgressTracker, TranslationCache, interjection_only,
                           localize_interjection)
from menu_terms import menu_terms


def translate_texts(
    unique_sources: List[str],
    cache_path: Path,
    target_lang: str = "tr",
    source_lang: str = "en",
    glossary: Optional[Glossary] = None,
    log: LogFn = print,
    progress: ProgressFn | None = None,
    tracker: Optional[ProgressTracker] = None,
    model_kind: str = "gemini",
    model_dir: Optional[Path] = None,
    ollama_model: str = "translategemma:4b",
    ollama_host: str = "http://127.0.0.1:11434",
    failed_out: Optional[set] = None,
    extra_instruction: str = "",
    *,
    pattern: re.Pattern[str],
    game_engine: str,
    terms: str,
) -> Dict[str, str]:
    """
    Satırları seçilen motorla çevirir; önbellek, sözlük ve onaylı satırlar modele gitmez.
    pattern: korunacak etiketler, game_engine: modele söylenen motor adı, terms: motorun hazır menü terimleri.
    """
    cache: Dict[str, str] = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            swallowed.note("Kayıtlı çevirileri okuma", cache_path.name)
            cache = {}
    from project_store import approved_lines
    approved = approved_lines(cache_path, cache)         # Editör'de onaylanan satır sözlük ve kurallardan önce gelir

    cache.update(menu_terms(target_lang, terms))
    if glossary and hasattr(glossary, "entries"):
        cache.update(glossary.entries)

    # Metin filtreleme: harf içermeyenler veya tek harflileri olduğu gibi bırak
    failed_out = set() if failed_out is None else failed_out
    untouched: set = set()                  # bu motorun çeviremeyeceği satırlar: kaynakta kalır, önbelleğe yazılmaz
    for s in unique_sources:
        if not re.search(r"[^\W\d_]", s):      # harf yok (sayı / noktalama); Japonca, Çince, Rusça satırlar çevrilir
            cache[s] = s
        elif model_kind == "opus" and not re.search(r"[A-Za-z]", s):    # yalnızca İngilizceden çeviren model
            untouched.add(s)
        elif interjection_only(s):      # ünlemler modele gitmez: Türkçede sabit tablo (Hmm → Hımm), yoksa aynen
            cache[s] = localize_interjection(s, target_lang)
    cache.update(approved)

    # Kaynak dilde kalmış ya da bozuk eski çeviriler yeniden istenir (sözlük ve ünlem karşılıkları hariç)
    fixed = set(glossary.entries) if glossary and hasattr(glossary, "entries") else set()
    stale = unchanged.outdated(unique_sources, cache, cache_path, target_lang, model_kind, keep=fixed)
    for s in stale:
        del cache[s]
    if stale:
        log(f"Önbellekteki {len(stale)} bozuk ya da çevrilmemiş satır yeniden çevrilecek")
    missing = [s for s in unique_sources if s not in cache and s not in untouched]
    log(f"Toplam benzersiz: {len(unique_sources)} | Önbellekte: {len(unique_sources) - len(missing)} | Çevrilecek: {len(missing)}")
    import translation_plan
    missing = translation_plan.prepare(missing, unique_sources, cache, cache_path, log)

    if not missing:
        log("Tüm metinler önbellekte mevcut, yeni çeviri gerekmiyor.")
        return cache

    selected_model = model_kind.casefold()

    if selected_model == "gemini":
        from gemini_translate import load_gemini_api_key, translate_with_gemini
        api_key = load_gemini_api_key()
        if not api_key:
            raise RuntimeError("Gemini API Anahtarı bulunamadı! Lütfen gemini_api_key.txt dosyasına geçerli bir anahtar kaydedin.")

        translate_with_gemini(
            missing=missing,
            cache=cache,
            cache_path=cache_path,
            api_key=api_key,
            log=log,
            progress=progress,
            target_lang=target_lang,
            source_lang=source_lang,
            game_engine=game_engine,
            failed_out=failed_out,
            extra_instruction=extra_instruction,
        )

    elif selected_model in cloud_providers.TRANSLATE_IDS:
        from providers import translate_with_cloud
        translate_with_cloud(
            selected_model, missing, cache, cache_path, log=log, progress=progress,
            target_lang=target_lang, source_lang=source_lang,
            game_engine=game_engine, failed_out=failed_out, extra_instruction=extra_instruction,
        )

    elif selected_model in ("ollama", "local"):     # local: Capri'nin dahili llama.cpp modeli
        from engine_common import make_llm_engine
        engine = make_llm_engine(selected_model, ollama_model, ollama_host, TranslationCache(cache_path, cache),
                                 pattern, log, target_lang, source_lang, glossary=glossary)
        cache.update(engine.translate_batch(missing, progress=progress, tracker=tracker, failed_out=failed_out))
    else:
        from engine_common import TranslationEngine
        trans_cache = TranslationCache(cache_path, cache)
        engine = TranslationEngine(
            model_dir=model_dir or __import__("paths").APP_DIR / "model",
            model_kind=selected_model,
            cache=trans_cache,
            glossary=glossary,
            protected_pattern=pattern,
            log=log,
            source_lang=source_lang,
            target_lang=target_lang,
        )
        cache.update(engine.translate_batch(missing, progress=progress, tracker=tracker))

    unchanged.remember(missing, cache, cache_path, failed_out)
    return cache
