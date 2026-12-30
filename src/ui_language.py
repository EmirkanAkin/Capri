"""
Capri — Arayüz dili
===================
`UiLanguage`, CapriBridge'in parçası: arayüz sözlüğünü seçme, eksik dili üretme ve açık pencerelere gönderme.
"""
from __future__ import annotations

import json
import threading
from typing import Any, Dict, List

import cloud_providers
import project_store
import providers as prov
import swallowed
from languages import get_all_target_languages
from paths import RES_DIR
from user_errors import describe_error

UI_TARGETS = {code for _label, code in get_all_target_languages()} - {"en"}      # arayüz dili İngilizce olunca hedef değişmez: İngilizce arayüzü başkaları da kullanır


class UiLanguage:
    def _ui_dictionaries(self):
        import i18n
        return i18n.Dictionaries(project_store.DATA_DIR / "ui_lang", RES_DIR / "data" / "ui_lang")   # üretilen + pakette hazır

    def _ui_payload(self) -> Dict[str, Any]:
        """Arayüz dili ve sözlüğü. Henüz üretilmemiş bir dilse İngilizce gönderilir ve "pending" işaretlenir."""
        import i18n
        code = self._settings.get("ui_language") or "tr"
        dictionaries = self._ui_dictionaries()
        dictionary = dictionaries.get(code)
        if dictionary is None and dictionaries.missing(code) <= 0.1 * len(i18n.EN) and self._ui_translator(code) is None:
            dictionary = dictionaries.with_fallback(code)   # hazır sözlükte birkaç yeni metin eksik, anahtar yok: uyarma
        self._ui_dict = dictionary if dictionary is not None else dict(i18n.EN)
        return {"language": code, "languages": i18n.ui_languages(), "dict": self._ui_dict, "pending": dictionary is None}

    def ui_dictionary(self) -> Dict[str, Any]:
        """Ekran çevirisi pencereleri ana pencereyle aynı arayüz dilini kullanır."""
        code = self._settings.get("ui_language") or "tr"
        return {"language": code, "dict": getattr(self, "_ui_dict", None) or {}}

    def _tr(self, text: str) -> str:
        """Python tarafında doğrudan ekrana yazılan (çeviriden muaf alanlardaki) metinler için arayüz dili."""
        import i18n
        return i18n.translate_text(text, getattr(self, "_ui_dict", None) or {}, self._settings.get("ui_language") or "tr")

    def _push_ui_language(self) -> None:
        """Açık ekran çevirisi pencerelerine yeni sözlüğü gönderir."""
        payload = json.dumps(self.ui_dictionary(), ensure_ascii=False)
        for win in (getattr(self, "_ocr_win", None) or {}).values():
            try:
                win.evaluate_js(f"(function(r){{ if (window.I18N) I18N.set(r.language, r.dict); }})({payload})")
            except Exception:
                swallowed.note("Pencerenin dilini değiştirme")

    def _ui_translator(self, code: str):
        """Arayüz metinlerini İngilizceden hedef dile çeviren bulut motoru (anahtarı olan ilk sağlayıcı)."""
        from gemini_translate import load_gemini_api_key, translate_with_gemini
        cfg = prov.load_provider_config()
        keys = {"gemini": bool(cfg.gemini_keys or load_gemini_api_key()), "openai": bool(cfg.openai_key),
                "anthropic": bool(cfg.anthropic_key), "deepl": bool(cfg.deepl_key),
                **{pid: cloud_providers.configured(cfg, pid) for pid in cloud_providers.ALL}}
        order = [self._settings["model"]] + ["gemini", "openai", "anthropic", "deepl", *cloud_providers.ALL]
        provider = next((p for p in order if keys.get(p)), None)
        if provider is None:
            return None
        cache_path = project_store.DATA_DIR / "ui_lang" / f"_{code}_cache.json"
        engine = "software user interface (buttons, menus, short messages)"

        def run(lines: List[str]) -> Dict[str, str]:
            cache: Dict[str, str] = {}
            if provider == "gemini":
                translate_with_gemini(lines, cache, cache_path, load_gemini_api_key(), log=self._log,
                                      target_lang=code, source_lang="en", game_engine=engine)
            else:
                prov.translate_with_cloud(provider, lines, cache, cache_path, log=self._log, game_engine=engine,
                                          target_lang=code, source_lang="en")
            return cache
        return run

    def set_ui_language(self, code: str) -> Dict[str, Any]:
        """Arayüz dilini değiştirir; hedef dil de (destekleniyorsa) aynı dile geçer: ENG → Almanca gibi."""
        import i18n
        code = i18n.normalize(code) or "en"
        self._settings["ui_language"] = code
        target_changed = code in UI_TARGETS and self._settings.get("target") != code
        if target_changed:
            self._settings["target"] = code
            if self._settings.get("source") == code:
                self._settings["source"] = "auto"
        self._save_settings()
        error = None
        dictionaries = self._ui_dictionaries()
        dictionary = dictionaries.get(code)
        if dictionary is None:
            translator = self._ui_translator(code)
            if translator is None:
                error = ("Bu arayüz dili için bir bulut anahtarı gerekiyor (Gemini, OpenAI, Claude veya DeepL). Şimdilik İngilizce.")
            else:
                self._status("Arayüz çevriliyor…")
                try:
                    dictionary, failed = dictionaries.build(code, translator)
                    self._log(f"Arayüz dili {code}: {len(dictionary) - failed}/{len(dictionary)} metin çevrildi")
                except Exception as exc:
                    self._log(f"Arayüz çevrilemedi: {exc}")
                    error = describe_error(exc)["title"]
        self._ui_dict = dictionary if dictionary is not None else dict(i18n.EN)
        threading.Thread(target=self._push_ui_language, daemon=True, name="ui-lang").start()
        if target_changed and self._game and self._game.get("analysis"):
            game = self._game
            threading.Thread(target=lambda: self._emit_estimate(game), daemon=True, name="estimate").start()
        return {"ok": error is None, "error": error, "language": code, "dict": self._ui_dict,
                "settings": self._settings, "target_changed": target_changed}
