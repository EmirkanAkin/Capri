"""
Capri — Ayarlar
===============
Varsayılan ayarlar, kayıtlı ayarları okuma (eski sürümlerin ayarlarını yeni düzene geçirme) ve yazma.
"""
from __future__ import annotations

from typing import Any, Dict

import ocr_profiles
import project_store
import providers as prov
from project_store import read_json, write_json
from ui_language import UI_TARGETS

SETTINGS_FILE = project_store.DATA_DIR / "settings.json"
DEFAULT_SETTINGS = {
    "source": "en", "target": "tr", "model": "gemini", "nsfw": True, "backup": True, "quality_pass": False,
    "gpu_auto": True,
    "ocr_hotkey": "Ctrl+Shift+T", "pin_hotkey": "Ctrl+Shift+Y", "ocr_model": "",
    "ocr_interval": 350, "ocr_place": "below",
    "ocr_window_title": "",    # ekran çevirisinde seçilen oyun penceresinin başlığı: oyun yeniden açılınca yine seçilir
    "ocr_used": False,         # ekran çevirisi hiç kullanıldı mı: pencereleri açılışta ancak o zaman hazırlanır (~125 MB)
    "ocr_profiles": [],        # oyun başına izlenen ve yok sayılan alanlar (ocr_profiles.py)
    "ocr_reader": "pp",        # yazıyı okuyan: "pp" (PP-OCR indirilmişse) ya da "windows"
    "update_repo": "", "update_check": True, "ocr_speak": False, "tour_done": False, "game_tour_done": False, "tours_seen": [],
    "scan_on_start": True, "renpy_compile_check": True, "scan_folders": [], "scan_dismissed": [], "sound": True, "notify": True, "memory": True, "ui_language": None,
    "auto_names": True,        # ilk çeviride karakter adlarını tarayıp oyuna özel sözlüğe ekle
    "hybrid": False,           # karma motor: bulut seçiliyken kısa satırlar indirilmiş OPUS-MT / NLLB ile
    "hybrid_engine": "auto",   # karma motorda kısa satırlar: auto (OPUS-MT, yoksa NLLB), opus, nllb, local, ollama
    "ui_theme": "dark",        # arayüz teması: dark / light / system
    "ui_scale": 1.0,           # yazı boyutu (CSS yakınlaştırması): 0.9 / 1 / 1.1 / 1.25
    "local_model": None,       # dahili yerel model (local_llm.CATALOG kimliği); None: ekran kartına göre önerilen
}


def load_settings() -> Dict[str, Any]:
    settings = dict(DEFAULT_SETTINGS)
    settings["model"] = prov.load_provider_config().active_provider or "gemini"
    first_run = not SETTINGS_FILE.exists()
    saved = read_json(SETTINGS_FILE, {})
    settings.update(saved if isinstance(saved, dict) else {})
    if not settings.get("nsfw_default_on"):
        # 1.1.1: yetişkin sözlüğü varsayılan olarak açık. Eski kurulumlarda bir kez açılır; sonra kapatan kapalı tutar.
        settings["nsfw"] = settings["nsfw_default_on"] = True
    if not settings.get("ui_language"):
        # Yeni kullanıcı: arayüz ve hedef dil Windows'un dilinden. Mevcut kullanıcı Türkçe kullanıyordu: değişmez.
        import i18n
        settings["ui_language"] = i18n.system_language() if first_run else "tr"
        if first_run and settings["ui_language"] in UI_TARGETS:
            settings["target"] = settings["ui_language"]
    ocr_profiles.migrate(settings)
    return settings


def save_settings(settings: Dict[str, Any]) -> None:
    write_json(SETTINGS_FILE, settings)
