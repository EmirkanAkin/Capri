"""
Capri — Hazır sözlüklerin güncellenmesi
=======================================
Hazır sözlükler (data/*.json) kullanıcının düzenleyebildiği dosyalardır; exe sürümünde ilk açılışta paketten kopyalanır.
Yeni sürümdeki düzeltmeler de kullanıcıya ulaşmalı, ama kullanıcının değişikliği ezilmemeli. Bunun için Capri'nin en son
verdiği hâl portable_cache'te saklanır ve üç yönlü karşılaştırılır:

* kullanıcının dokunmadığı satır yeni sürümdeki hâlini alır, yeni satırlar eklenir, kaldırılanlar silinir;
* kullanıcının değiştirdiği satır kendi hâlinde kalır, sildiği satır geri gelmez.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any, Dict, Optional

from fileio import atomic_write_text

NAMES = ("glossary.json", "glossary_rpgm.json", "glossary_nsfw.json", "terms.json")
RECORD = "shipped_glossaries.json"
# 1.0.0 – 1.1.2 ile gelen sözlükler (hiç değişmedi). Kaydı olmayan eski kurulumda dokunulmamış dosya bununla tanınır.
FIRST_RELEASE = {
    "glossary.json": "a4d5542a1116e145e7de233e27bec9c32c0e871b3db5d92b049eeffba3080f58",
    "glossary_rpgm.json": "ac270af3edd08ea45f3d8284c7df8053bb3d6eb82dad7b79bceb4fef82e50578",
    "glossary_nsfw.json": "a87e2ef4a153ba6d2cc0c54c0869864a1861bf2ace65ba9fdf73eb7e68561024",
    "terms.json": "348129bd5307961facfad02bd85cce39f6045c27ceb4602ada033db70838eecc",
}
_GONE = object()


def digest(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def merge(mine: Any, base: Any, new: Any) -> Any:
    """mine: kullanıcının dosyası, base: Capri'nin en son verdiği hâl, new: bu sürümdeki hâl."""
    if not (isinstance(mine, dict) and isinstance(new, dict)):
        return new if mine == base else mine
    old = base if isinstance(base, dict) else {}
    out: Dict[str, Any] = {}
    for key, value in mine.items():
        if key in new:
            out[key] = merge(value, old.get(key, _GONE), new[key])
        elif key not in old or value != old[key]:        # kullanıcının kendi satırı ya da değiştirdiği satır
            out[key] = value
    for key, value in new.items():
        if key not in mine and key not in old:           # eskide de varsa kullanıcı silmiştir
            out[key] = value
    return out


def _read(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def update(shipped_dir: Path, user_dir: Path, record_file: Path) -> None:
    """Eksik sözlükleri kopyalar, var olanlara yeni sürümün değişikliklerini işler. Okunamayan dosyaya dokunulmaz."""
    record = _read(record_file) or {}
    before = json.dumps(record, sort_keys=True)
    for name in NAMES:
        new = _read(shipped_dir / name)
        if new is None:
            continue
        target = user_dir / name
        try:
            if not target.exists():
                user_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(shipped_dir / name, target)
            elif record.get(name) != new:
                mine = _read(target)
                if mine is None:
                    continue
                base = record.get(name)
                if base is None and FIRST_RELEASE.get(name) in (digest(mine), digest(new)):
                    base = mine if digest(mine) == FIRST_RELEASE[name] else new
                merged = merge(mine, base, new)
                if merged != mine:
                    atomic_write_text(target, json.dumps(merged, ensure_ascii=False, indent=2))
        except OSError:
            continue
        record[name] = new
    if json.dumps(record, sort_keys=True) != before:
        try:
            record_file.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_text(record_file, json.dumps(record, ensure_ascii=False))
        except OSError:
            pass
