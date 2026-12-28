"""
Capri — Projenin yerel dosyaları
================================
Çeviri önbelleği, oyuna özel sözlük, inceleme listesi ve geri alma geçmişinin yerleri; JSON okuma ve güvenli yazma.
DATA_DIR yalnızca buradadır: diğer parçalar project_store.DATA_DIR diye okur (testler tek yerden değiştirir).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from engine_common import cache_file_for
from fileio import atomic_write_text
from paths import APP_DIR

DATA_DIR = APP_DIR / "portable_cache"


def cache_suffix(engine: str, model: str, target: str) -> str:
    """Bellek dosyasının oyun kimliğinden sonraki adı. Eski arayüzle aynı adlandırma korunur, böylece daha önce yapılan
    (ücretli) çeviriler yeniden kullanılır."""
    lang = "" if target == "tr" else f"_{target}"
    if engine == "renpy":
        return ("" if model == "opus" else f"_{model}") + lang
    return f"_{'rpgm' if engine == 'rpgmaker' else engine}_{model}{lang}"


def cache_path_for(root: Path, engine: str, model: str, target: str) -> Path:
    """Oyun + motor + model için önbellek dosyası."""
    base = cache_file_for(root, DATA_DIR)  # .../cache/<kimlik>.json
    name = base.stem + cache_suffix(engine, model, target)
    current = base.parent / f"{name}.json"
    legacy = base.parent / f"{name}.json.json"  # eski sürümün çift uzantı hatası
    if engine != "renpy" and legacy.exists() and not current.exists():
        legacy.replace(current)
    return current


def project_glossary_path(root: Path) -> Path:
    return DATA_DIR / "glossaries" / f"{cache_file_for(root, DATA_DIR).stem}.json"


def review_path_for(cache_path: Path) -> Path:
    return DATA_DIR / "reports" / f"{cache_path.stem}.review.json"


def approved_path_for(cache_path: Path) -> Path:
    """Editörde onaylanan satırlar: {kaynak: onaylanan çeviri}."""
    return DATA_DIR / "reports" / f"{cache_path.stem}.approved.json"


def approved_lines(cache_path: Optional[Path], cache: Any) -> Dict[str, str]:
    """Onayı geçerli satırlar: çevirisi onaylandığı günkü gibi duranlar."""
    stored = read_json(approved_path_for(Path(cache_path)), {}) if cache_path else {}
    return {src: tr for src, tr in stored.items() if cache.get(src) == tr}


def quality_path_for(cache_path: Path) -> Path:
    """Kalite editörünün modele gösterdiği satırlar ({sağlayıcı: {kaynak: o günkü çeviri}}); değişmeyen satır yeniden gönderilmez."""
    return DATA_DIR / "reports" / f"{cache_path.stem}.quality.json"


def lines_path_for(root: Path, engine: str) -> Path:
    """Satırların oyundaki sırası, konuşanları ve yeri ({"order", "speakers", "places"}); çeviri bitince yazılır."""
    return DATA_DIR / "reports" / f"{cache_file_for(root, DATA_DIR).stem}_{engine}.lines.json"


def undo_path_for(cache_path: Path) -> Path:
    return DATA_DIR / "reports" / f"{cache_path.stem}.undo.json"


def mtime_ns(path: Optional[Path]) -> Optional[int]:
    try:
        return path.stat().st_mtime_ns if path else None
    except OSError:
        return None


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return default


def write_json(path: Path, data: Any, indent: Any = 2) -> None:
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=indent))   # elektrik kesilirse yarım kalmaz


def thousands(value: Any) -> str:
    """Türkçe binlik ayırıcı: 21529 → 21.529 (arayüz başka dildeyse i18n.js sayıyı o dilin biçimine çevirir)"""
    return f"{int(value or 0):,}".replace(",", ".")
