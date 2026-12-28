"""
Capri — Ren'Py şablon hazırlığı (betik arşivlerini geçici açma)
================================================================
Ren'Py'nin `translate` komutu .rpa içindeki kaynak betikleri görmez. Bu yüzden komut çalışırken betikler `game/` altına
çıkarılır, arşivin adı değiştirilir, yerine yalnızca resim/ses dosyalarını taşıyan küçük arşiv konur; komut bitince hepsi
geri alınır. Elektrik kesilirse oyun, bir sonraki açılışta eski hâline döner (file_journal). Kayıt tutmayan eski
sürümlerin yarım bıraktığı hazırlığı `repair_old` onarır.
"""
from __future__ import annotations

import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple

import file_journal
from fileio import sync_files
from rpa_archive import ArchiveInfo, extract_entry, inspect_archive, safe_archive_member, write_asset_archive

LogFn = Callable[[str], None]
JOB = "renpy_hazirlik"
TL_JOB = "renpy_ceviri"
HIDDEN = ".renptr_backup"


def _scripts(archive: ArchiveInfo, game_dir: Path) -> Iterator[Tuple[Path, list]]:
    """Arşivdeki kaynak betikler (çeviriler hariç): (game/ altındaki yeri, parçalar)."""
    for raw_name, chunks in archive.entries.items():
        name = raw_name.replace("\\", "/")
        if name.endswith(".rpy") and not name.startswith("tl/"):
            yield game_dir.joinpath(*safe_archive_member(name).parts), chunks


def foreign(path: Path, size: Optional[int]) -> bool:
    """Arşivin yerindeki dosya bizim koyduğumuz betiksiz arşiv mi, yoksa sonradan gelen (ör. güncelleme) oyun dosyası mı?"""
    if path.suffix.lower() == ".rpa":
        info = inspect_archive(path)
        return bool(info and (info.rpy_count or info.rpyc_count))
    return size is not None and path.is_file() and path.stat().st_size > size


@contextmanager
def opened_scripts(root: Path, game_dir: Path, archives: List[ArchiveInfo], log: LogFn = print) -> Iterator[None]:
    """`with` içinde arşivlerdeki kaynak betikler açık dosya olarak durur; çıkışta oyun eski hâlindedir."""
    root, game_dir = Path(root).resolve(), Path(game_dir).resolve()

    def rel(path: Path) -> str:
        return path.relative_to(root).as_posix()

    extract: Dict[Path, Tuple[Path, list]] = {}
    created: Dict[str, Optional[int]] = {}
    copies: List[str] = []
    for archive in archives:
        for target, chunks in _scripts(archive, game_dir):
            if target.exists() or target in extract:
                continue
            extract[target] = (archive.path, chunks)
            created[rel(target)] = sum(length for _offset, length, _prefix in chunks)
            compiled = target.with_name(target.name + "c")          # komut betiği derler; oyununki varsa kopyası saklanır
            if compiled.exists():
                copies.append(rel(compiled))
            else:
                created[rel(compiled)] = None
    hidden = {archive.path: archive.path.with_name(archive.path.name + HIDDEN) for archive in archives}
    saved = {rel(path): {"to": rel(kept), "size": None} for path, kept in hidden.items()}
    cache = game_dir / "cache"
    if cache.exists():
        saved[rel(cache)] = {"to": rel(cache.with_name(cache.name + HIDDEN)), "size": None}
    with file_journal.guarded(root, JOB, created=created, saved=saved, copies=copies,
                              temporary=[*created, *saved, *copies], foreign=foreign, log=log):
        if cache.exists():
            cache.replace(cache.with_name(cache.name + HIDDEN))
        for target, (source, chunks) in extract.items():
            extract_entry(source, chunks, target)
        for archive in archives:
            kept_path = hidden[archive.path]
            archive.path.replace(kept_path)
            # Betikler gizlenir ama aynı arşivdeki resim/ses/Live2D dosyaları yerinde kalır
            kept = write_asset_archive(kept_path, archive.entries, archive.path)
            if kept:
                log(f"{archive.path.name}: {kept} görsel/ses dosyası oyun açılabilsin diye yerinde bırakıldı")
        yield


@contextmanager
def guarded_translation(root: Path, tl_dir: Path, log: LogFn = print) -> Iterator[None]:
    """Şablonlar üretilip boş satırlar doldurulana dek tl/<dil> klasörünün eski hâlini saklar: iş yarıda kalırsa oyunda
    boş satır görünmez."""
    root, tl_dir = Path(root).resolve(), Path(tl_dir).resolve()
    rel = tl_dir.relative_to(root).as_posix()
    there = tl_dir.exists()
    with file_journal.guarded(root, TL_JOB, created={}, saved={}, copies=[rel] if there else [],
                              trees=[] if there else [rel], log=log):
        yield
        sync_files(p for p in tl_dir.rglob("*.rpy") if p.is_file())     # eski hâli silinmeden yenisi diske işlenir


def _set_aside(root: Path, path: Path, folder: Path) -> None:
    target = folder / path.relative_to(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(path, target)


def _our_copy(path: Path, source: Path, chunks: list) -> bool:
    """Açık betik, arşivdekinin aynısı ya da yarım kalmış başı mı?"""
    data = path.read_bytes()
    if len(data) > sum(length for _offset, length, _prefix in chunks):
        return False
    whole = b""
    with source.open("rb") as handle:
        for offset, length, prefix in chunks:
            handle.seek(offset)
            whole += prefix + handle.read(length - len(prefix))
    return whole.startswith(data)


def repair_old(root: Path, game_dir: Path, log: LogFn = print) -> int:
    """Kayıt tutmayan eski sürümlerde yarıda kalan hazırlığı onarır; yerine konan arşiv/klasör sayısı döner. Açıkta kalan
    betikler silinmez, `_capri_backups/yarim_kalan/` altına taşınır."""
    root, game_dir = Path(root).resolve(), Path(game_dir).resolve()
    if file_journal.journal_path(root, JOB).exists():               # kayıtlı iş sürüyor ya da `recover` onarmalı
        return 0
    kept_files = sorted(game_dir.glob("*.rpa" + HIDDEN))
    old_cache = game_dir / ("cache" + HIDDEN)
    if not kept_files and not old_cache.exists():
        return 0
    aside = root / file_journal.KEPT_ASIDE / time.strftime("%Y%m%d_%H%M%S")
    count = 0
    for kept in kept_files:
        target = kept.with_name(kept.name[:-len(HIDDEN)])
        if target.exists() and foreign(target, None):
            log(f"{target.name} sonradan değişmiş; dokunulmadı. Eski kopyası yarim_kalan klasörüne taşındı.")
            _set_aside(root, kept, aside)
            continue
        os.replace(kept, target)
        log(f"Yarıda kalan hazırlık onarıldı: {target.name} yerine kondu")
        count += 1
    if old_cache.exists():
        cache = game_dir / "cache"
        if cache.exists():                                          # Ren'Py'nin yeniden ürettiği derleme önbelleği
            shutil.rmtree(cache)
        os.replace(old_cache, cache)
        count += 1
    moved = 0
    for path in sorted(game_dir.glob("*.rpa")):
        info = inspect_archive(path)
        for loose, chunks in _scripts(info, game_dir) if info else ():
            if loose.is_file() and _our_copy(loose, path, chunks):
                for part in (loose, loose.with_name(loose.name + "c")):
                    if part.is_file():
                        _set_aside(root, part, aside)
                        moved += 1
    if moved:
        log(f"Açıkta kalan {moved} betik dosyası {aside.relative_to(root).as_posix()} klasörüne taşındı")
    return count


__all__ = ["opened_scripts", "guarded_translation", "repair_old", "foreign", "JOB", "TL_JOB", "HIDDEN"]
