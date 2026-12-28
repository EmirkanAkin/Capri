"""
Capri — çevrilemeyen içeriğin listesi
=====================================
Capri'nin çeviremediği şeyler sessizce geçilmez: analizde toplanır, Stüdyo'da "Çevrilemeyenler" başlığı altında gösterilir.

- Motorların okuyucuları bir dosyayı atladığında ``note(tür, dosya)`` çağırır (günlüğe yazmanın yanında).
- ``survey`` oyun klasöründe, hiçbir okuyucunun açmadığı ama metin taşıyabilecek dosyaları imzasından tanır.
- ``rows`` bunları, resimlerdeki yazılarla (image_text) ve kapsam taramasının bulduğu cümlelerle birleştirip arayüzün
  gösterdiği satırlara çevirir: {kind, title, text, files}.

Türler: encrypted (şifreli), format (biçimi okunamıyor), images (resimdeki yazı), gap (okunmayan yerde kalan cümle).
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Dict, Iterable, List

from project_store import thousands

ENCRYPTED, FORMAT, IMAGES, GAP = "encrypted", "format", "images", "gap"
MAX_LISTED = 40                 # arayüzde gösterilen dosya adı
_SKIP_DIRS = {"_capri_backups", "bepinex", "managed", "monobleedingedge", "il2cpp_data", "locales", "swiftshader",
              "node_modules", ".git", "engine", "save", "saves", "renpy", "lib", "cache", "redist", "_commonredist"}
_SIGNATURES = (b"SQLite format 3\0", b"PSB\0", b"mdf\0")       # veritabanı, KiriKiri derlenmiş senaryosu (düz / sıkıştırılmış)
_MIN_SIZE, _MAX_LOOK = 64, 20000

_lock = threading.Lock()
_notes: Dict[str, Dict[str, None]] = {}


def begin() -> None:
    """Yeni analiz: önceki oyunun kayıtları silinir."""
    with _lock:
        _notes.clear()


def note(kind: str, where: Any) -> None:
    """Okuyucu bir dosyayı okuyamadı (sıra korunur, aynı dosya bir kez)."""
    with _lock:
        _notes.setdefault(kind, {})[str(where).replace("\\", "/")] = None


def noted() -> Dict[str, List[str]]:
    with _lock:
        return {kind: list(files) for kind, files in _notes.items()}


def survey(root: Path) -> List[str]:
    """Açık klasördeki, metin taşıyabilecek ama Capri'nin okuyucusu olmayan dosyalar (imzasından)."""
    found, looked = [], 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d.lower() not in _SKIP_DIRS)
        for name in sorted(files):
            path = Path(folder) / name
            lower = name.lower()
            try:
                if path.stat().st_size < _MIN_SIZE:
                    continue
                looked += 1
                if looked > _MAX_LOOK:
                    return found
                if lower.endswith((".xlsx", ".xls", ".ods")):
                    found.append(path.relative_to(root).as_posix())
                    continue
                with open(path, "rb") as handle:
                    if handle.read(16).startswith(_SIGNATURES):
                        found.append(path.relative_to(root).as_posix())
            except OSError:
                continue
    return found


def _row(kind: str, title: str, text: str, files: Iterable[str]) -> Dict[str, Any]:
    files = list(files)
    return {"kind": kind, "title": title, "text": text, "count": len(files), "files": files[:MAX_LISTED]}


def gap_row(total: int, leftovers: List[Any]) -> Dict[str, Any]:
    """Oyunun dosyalarında olup çeviriye alınmayan cümleler (coverage_scan / motorun kendi denetimi)."""
    return _row(GAP, "Okunmayan yerdeki cümleler",
                f"{thousands(total)} cümle Capri'nin çeviriye almadığı yerlerde duruyor.",
                [f"{item.where} ({thousands(item.count)})" for item in leftovers])


def rows(notes: Dict[str, List[str]], images: Any = None) -> List[Dict[str, Any]]:
    out = []
    encrypted, unread = notes.get(ENCRYPTED) or [], notes.get(FORMAT) or []
    if encrypted:
        out.append(_row(ENCRYPTED, "Şifreli dosyalar",
                        f"{thousands(len(encrypted))} dosya şifreli; içindeki metin okunamadı.", encrypted))
    if unread:
        out.append(_row(FORMAT, "Okunamayan dosyalar",
                        f"{thousands(len(unread))} dosyanın biçimi okunamıyor; içinde metin varsa çevrilmez.", unread))
    if images is not None and images.found:
        out.append(_row(IMAGES, "Resimlerdeki yazılar",
                        f"Bakılan {thousands(images.checked)} resmin {thousands(len(images.found))} tanesinde yazı var; "
                        "resimlerin içi çevrilmez.", [f"{path}: {text}" for path, text in images.found]))
    return out


def with_gap(current: List[Dict[str, Any]], total: int, leftovers: List[Any], minimum: int = 10) -> List[Dict[str, Any]]:
    """Listedeki "okunmayan yerdeki cümleler" satırını yeni sayıyla değiştirir (azsa kaldırır)."""
    kept = [row for row in current if row["kind"] != GAP]
    return [gap_row(total, leftovers), *kept] if total >= minimum else kept


__all__ = ["begin", "note", "noted", "survey", "rows", "with_gap", "gap_row", "ENCRYPTED", "FORMAT", "IMAGES", "GAP"]
