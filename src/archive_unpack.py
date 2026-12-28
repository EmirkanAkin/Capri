"""
Capri — Oyun arşivini klasöre açma ve geri koyma
================================================
RPG Maker (rgss_archive) ve WOLF RPG (wolf_archive) arşivleri aynı yolla açılır: girdiler oyun klasörüne yazılır, yerinde
farklı bir dosya varsa kenara konur, arşiv yedeğe taşınır ve geri alma kaydı (manifest) yazılır. Yarıda kesilirse oyun
eski hâline döner (file_journal).
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import file_journal
from fileio import atomic_write_text, inside, sync_files

LogFn = Callable[[str], None]
ProgressFn = Callable[[int, int], None]
Item = Tuple[str, int, Callable[[], bytes]]        # (oyun köküne göre yol, boyut, içeriği okuyan işlev)


def _left_over(path: Path, data: bytes) -> bool:
    """Dosya, girdinin kendisi ya da yarım kalmış başı mı (eski sürümde kesilen açma işinden kalmış)?"""
    return path.stat().st_size <= len(data) and data.startswith(path.read_bytes())


def unpack(root: Path, archives: List[Path], items: List[Item], *, backup: str, manifest: str, extra: Dict[str, Any],
           log: LogFn = print, progress: Optional[ProgressFn] = None) -> Dict[str, Any]:
    root = Path(root).resolve()
    kept = f"{backup}/replaced"
    interrupted = (root / backup).is_dir() and not (root / manifest).exists()      # kayıt tutmayan eski sürümden kalma
    created: Dict[str, Optional[int]] = {}
    saved: Dict[str, Dict[str, Any]] = {}
    write: Dict[str, Item] = {}
    for item in items:
        rel, size, read = item
        target = inside(root, rel)
        if target is None:                                                         # çağıran süzer; burada son denetim
            raise ValueError(f"Güvensiz arşiv yolu: {rel}")
        if rel in write:
            write[rel] = item
        elif not target.exists():
            created[rel], write[rel] = size, item
        else:
            data = read()
            set_aside = interrupted and (root / kept / rel).exists()               # özgünü zaten kenarda
            if interrupted and not set_aside and _left_over(target, data):
                created[rel], write[rel] = size, item                              # bizim yarım dosyamız
            elif set_aside or target.stat().st_size != len(data) or target.read_bytes() != data:
                saved[rel], write[rel] = {"to": f"{kept}/{rel}", "size": size}, item
    written, replaced = list(write), list(saved)
    moved = [p.relative_to(root).as_posix() for p in archives]
    saved.update({rel: {"to": f"{backup}/{rel}", "size": 0} for rel in moved})
    result = {**extra, "archives": moved, "extracted": written, "replaced": replaced}
    with file_journal.guarded(root, Path(manifest).stem, created=created, saved=saved, texts=[manifest], log=log):
        for index, (rel, (_rel, _size, read)) in enumerate(write.items(), 1):
            target = root / rel
            data = read()
            if rel in saved:
                keep = root / saved[rel]["to"]
                keep.parent.mkdir(parents=True, exist_ok=True)
                if not keep.exists():
                    target.replace(keep)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            if progress and (index % 25 == 0 or index == len(write)):
                progress(index, len(write))
        sync_files(root / rel for rel in written)            # arşiv ancak dosyalar diske işlendikten sonra taşınır
        for path, rel in zip(archives, moved):
            keep = root / saved[rel]["to"]
            keep.parent.mkdir(parents=True, exist_ok=True)
            Path(path).replace(keep)
        atomic_write_text(root / manifest, json.dumps(result, indent=1, ensure_ascii=False))
    return result


def restore(root: Path, *, backup: str, manifest: str) -> int:
    """unpack() işlemini geri alır: çıkarılan dosyaları siler, arşivleri ve değişen dosyaları geri koyar. Arşiv önce
    gelir (oyun arşivi açık dosyalara tercih eder), kayıt en son silinir: yarıda kalırsa yeniden çağrılabilir."""
    root = Path(root).resolve()
    data = json.loads((root / manifest).read_text(encoding="utf-8"))
    archives = data.get("archives") or ([data["archive"]] if data.get("archive") else [])
    for rel in archives:
        keep, target = root / backup / rel, inside(root, rel)
        if target and keep.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            keep.replace(target)
    removed, replaced = 0, set(data["replaced"])
    for rel in data["extracted"]:
        target, keep = inside(root, rel), root / backup / "replaced" / rel
        if rel in replaced:
            if target and keep.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                keep.replace(target)
                removed += 1
        elif target and target.is_file():
            target.unlink()
            removed += 1
    folders = {parent.as_posix() for rel in data["extracted"] for parent in list(Path(rel).parents)[:-1]}
    file_journal.remove_empty(root, folders)
    (root / manifest).unlink()
    shutil.rmtree(root / backup, ignore_errors=True)
    return removed


__all__ = ["unpack", "restore", "Item"]
