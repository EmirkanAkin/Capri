"""
Capri — İndirilen sürümü yerine koyma
=====================================
Hazır sürümün dosyalarını uygulama klasörüne kurar. İş file_journal kaydıyla yürür: bir dosya kilitliyse, elektrik
kesilirse ya da işlem kapanırsa uygulama bütünüyle eski sürümüne döner; hiçbir dosyanın tek kopyası silinmez.

Sıra: yeni dosyalar kopyalanıp diske işlenir → eskilerin yedeği alınır → yenileri tek adımda üstlerine konur → kayıt
silinir. Yarıda kesilirse bir sonraki açılışta `resume` geri alır ve Capri'yi yeniden başlatır. O anda dosyaların bir
bölümü yeni sürümden olabilir: bu modül bu yüzden öteki modüllerden önce çalışır ve yalnızca standart kütüphaneyi kullanan
modülleri içe aktarır.
"""
from __future__ import annotations

import filecmp
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import file_journal
import single_instance
from fileio import atomic_write_text, copy_durable, inside, sync_files
from paths import APP_DIR

STAGING_DIR = APP_DIR / "portable_cache" / "update"
RESULT_FILE = "update_result.json"
JOB = "surum"
# Güncelleme paketinin asla dokunmayacağı yollar (kullanıcı verisi)
PROTECTED = ("portable_cache", "model", "model_nllb", "models_llm", "models_ocr", "runtime", "tools", "data",
             "config_providers.json", "gemini_api_key.txt", "glossary.json", "glossary_rpgm.json", "glossary_nsfw.json",
             "terms.json")
_NEW, _OLD, _BUSY = (f"{file_journal.scratch(JOB)}/{part}" for part in ("y", "e", "m"))    # kısa: uzun yol sınırı
OWNED = "_internal"                # bütünüyle paketin klasörü: yeni sürümde olmayan dosya eski sürümden kalmıştır
OLD_SUFFIX = ".capri-old"          # 1.2.0 ve öncesinin bıraktığı yedekler
LogFn = Callable[[str], None]


def protected(rel: Path) -> bool:
    return bool(rel.parts) and rel.parts[0].casefold() in PROTECTED


def _wait_for_exit(pid: int, seconds: float = 60) -> None:
    """Eski sürüm kapanana kadar bekler; kapanmazsa sonlandırır (kendi sürecimiz)."""
    import ctypes
    kernel = ctypes.windll.kernel32
    handle = kernel.OpenProcess(0x00100000 | 0x0001, False, pid)   # SYNCHRONIZE | TERMINATE
    if not handle:
        return
    try:
        if kernel.WaitForSingleObject(handle, int(seconds * 1000)) != 0:
            kernel.TerminateProcess(handle, 0)
            kernel.WaitForSingleObject(handle, 5000)
    finally:
        kernel.CloseHandle(handle)


def _retry(action: Callable[[], Any], seconds: float = 15) -> None:
    """Antivirüs veya kapanan süreç dosyayı kısa süre kilitleyebilir: kısa aralıklarla tekrar dener."""
    end = time.monotonic() + seconds
    while True:
        try:
            action()
            return
        except PermissionError:
            if time.monotonic() > end:
                raise
            time.sleep(0.25)


def _move_aside(app_dir: Path, path: Path, patience: float = 15) -> None:
    """Çalışan programın dosyasının üstüne yazılamaz ama adı değiştirilebilir."""
    busy = app_dir / _BUSY / f"{time.monotonic_ns()}_{path.name}"
    busy.parent.mkdir(parents=True, exist_ok=True)
    _retry(lambda: os.replace(path, busy), patience)


def _put(app_dir: Path, source: Path, target: Path, patience: float = 5) -> None:
    """source'u target'ın yerine koyar. Tek adımdır: target bir an bile eksik kalmaz (kullanımdaysa önce kenara çekilir)."""
    try:
        _retry(lambda: os.replace(source, target), patience)
    except PermissionError:
        if not target.exists():
            raise
        _move_aside(app_dir, target)
        _retry(lambda: os.replace(source, target))


def _back_up(path: Path, kept: Path) -> None:
    """Dosyanın yedeği: aynı diskte ikinci ad (yer tutmaz, anlıktır); disk bunu desteklemiyorsa kopya."""
    kept.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(path, kept)
    except OSError:
        part = kept.with_name(kept.name + ".part")       # yarım kopya yedek sanılmasın
        copy_durable(path, part)
        os.replace(part, kept)


def _same(kept: Optional[Path], path: Optional[Path]) -> bool:
    """Yedeği alınmış ama henüz değiştirilmemiş dosya mı?"""
    if not kept or not path or not kept.is_file() or not path.is_file():
        return False
    return os.path.samefile(kept, path) or (kept.stat().st_size == path.stat().st_size and filecmp.cmp(kept, path, shallow=False))


def _leftovers(app_dir: Path, names: List[str]) -> List[str]:
    """Eski sürümde olup yenisinde olmayan dosyalar (kalırsa eski kitaplık yenisinin yanında yüklenebilir)."""
    new = {rel.casefold() for rel in names}
    if not any(rel.startswith(f"{OWNED.casefold()}/") for rel in new):
        return []
    here = (p.relative_to(app_dir).as_posix() for p in (app_dir / OWNED).rglob("*") if p.is_file())
    return sorted(rel for rel in here if rel.casefold() not in new)


def _drop(app_dir: Path, old: List[str], log: LogFn) -> None:
    for rel in old:
        try:
            _move_aside(app_dir, app_dir / rel, 1)
        except OSError as error:                         # yeni sürüm bütün: bir artık yüzünden geri dönülmez
            log(f"Eski sürümden kalan dosya silinemedi: {rel}: {error}")
    file_journal.remove_empty(app_dir, {parent.as_posix() for rel in old for parent in list(Path(rel).parents)[:-1]})


def install_staged(staged: Path, app_dir: Path, log: LogFn = print) -> int:
    """Hazırlanan sürümü kurar ve dosya sayısını döndürür. Hata verirse uygulama eski sürümündedir."""
    staged, app_dir = Path(staged).resolve(), Path(app_dir).resolve()
    if file_journal.pending(app_dir, JOB):
        roll_back(app_dir, log)
    cleanup(app_dir)
    found = [p.relative_to(staged) for p in staged.rglob("*") if p.is_file()]
    # Önce exe: eski sürümün exe'si (1.2.0 ve öncesi) yarım güncellemeyi geri almayı bilmez
    names = sorted((rel.as_posix() for rel in found if not protected(rel)), key=lambda rel: ("/" in rel or not rel.endswith(".exe"), rel))
    replaced = [rel for rel in names if (app_dir / rel).exists()]
    created: Dict[str, Optional[int]] = {rel: None for rel in names if rel not in set(replaced)}
    old = _leftovers(app_dir, names)
    saved = {rel: {"to": f"{_OLD}/{rel}", "size": None} for rel in [*replaced, *old]}
    try:
        with file_journal.guarded(app_dir, JOB, created=created, saved=saved, log=log):
            for rel in names:
                new = app_dir / _NEW / rel
                new.parent.mkdir(parents=True, exist_ok=True)
                _retry(lambda: shutil.copy2(staged / rel, new))
            sync_files(app_dir / _NEW / rel for rel in names)
            for rel in [*replaced, *old]:
                _retry(lambda: _back_up(app_dir / rel, app_dir / _OLD / rel))
            for rel in names:
                (app_dir / rel).parent.mkdir(parents=True, exist_ok=True)
                _put(app_dir, app_dir / _NEW / rel, app_dir / rel)
            _drop(app_dir, old, log)
    except Exception:
        if file_journal.pending(app_dir, JOB):           # geri alma da kilide takıldı: sabırla bir kez daha
            roll_back(app_dir, log)
        raise
    log(f"Güncelleme kuruldu: {len(names)} dosya")
    return len(names)


def roll_back(app_dir: Path = APP_DIR, log: LogFn = print) -> bool:
    """Yarıda kalmış kurulumu geri alır, öncekinden kalan artıkları siler. Geri alınan bir şey varsa True. Dosya hâlâ
    kilitliyse OSError verir; kayıt ve yedekler durur, sonra yeniden denenir."""
    app_dir = Path(app_dir).resolve()
    record = file_journal.pending(app_dir, JOB) or {}
    untouched = [rel for rel, item in record.get("saved", {}).items() if _same(inside(app_dir, item["to"]), inside(app_dir, rel))]
    if untouched:                                        # sırası gelmemiş dosya kilitli olsa da geri almayı durdurmaz
        record["saved"] = {rel: item for rel, item in record["saved"].items() if rel not in set(untouched)}
        atomic_write_text(file_journal.journal_path(app_dir, JOB), json.dumps(record, ensure_ascii=False))
    # recover, çalışan programın dosyasını geri koyamaz. Sondan başa: geri almayı bilen exe en son değişir
    for rel, item in reversed(record.get("saved", {}).items()):
        kept, target = inside(app_dir, item["to"]), inside(app_dir, rel)
        if kept and target and kept.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            _put(app_dir, kept, target, 0)
    for rel in record.get("created", {}):
        extra = inside(app_dir, rel)
        if extra and extra.is_file():
            _move_aside(app_dir, extra)
    return JOB in file_journal.recover(app_dir, log=log)


def cleanup(app_dir: Path = APP_DIR) -> None:
    """1.2.0 ve öncesinin bıraktığı .capri-old yedekleri: asıl dosya duruyorsa silinir, yoksa geri konur (o sürümler
    kilitli bir dosyada aslını geri koymayı unutabiliyordu)."""
    app_dir = Path(app_dir)
    for top in list(app_dir.iterdir()) if app_dir.is_dir() else []:
        if protected(Path(top.name)):
            continue
        for leftover in list(top.rglob(f"*{OLD_SUFFIX}")) if top.is_dir() else [top] if top.name.endswith(OLD_SUFFIX) else []:
            original = leftover.with_name(leftover.name[:-len(OLD_SUFFIX)])
            try:
                if original.exists():
                    leftover.unlink()
                else:
                    os.replace(leftover, original)
            except OSError:
                pass


def _write_result(app_dir: Path, result: Dict[str, Any]) -> None:
    try:
        (app_dir / "portable_cache").mkdir(parents=True, exist_ok=True)
        (app_dir / "portable_cache" / RESULT_FILE).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def take_result(app_dir: Path = APP_DIR) -> Optional[Dict[str, Any]]:
    """Son güncellemenin sonucunu bir kez okur; indirilen paketi ve artıkları temizler."""
    path = Path(app_dir) / "portable_cache" / RESULT_FILE
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    path.unlink(missing_ok=True)
    shutil.rmtree(STAGING_DIR, ignore_errors=True)
    cleanup(app_dir)
    return result


def _launch(exe: Path) -> None:
    subprocess.Popen([str(exe)], cwd=str(exe.parent), close_fds=True,
                     creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))


def _lock(app_dir: Path, seconds: float = 0) -> bool:
    """Tek pencere kilidi: güncelleme sürerken Capri açılmaz, Capri açıkken dosyaları değiştirilmez."""
    end = time.monotonic() + seconds
    while not single_instance.acquire(app_dir, app_dir / "portable_cache"):
        single_instance.release()
        if time.monotonic() > end:
            return False
        time.sleep(0.25)
    return True


def resume(app_dir: Path = APP_DIR) -> bool:
    """Açılışta ilk iş: yarıda kalmış güncellemeyi geri alıp Capri'yi yeniden başlatır. True: bu süreç kapanmalı."""
    app_dir = Path(app_dir)
    if not (app_dir / file_journal.BACKUPS).is_dir():
        return False
    interrupted = file_journal.pending(app_dir, JOB) is not None
    if not _lock(app_dir):
        return interrupted                               # güncelleme şu anda sürüyor: bitince Capri'yi kendisi açar
    try:
        undone = roll_back(app_dir)
    except OSError as error:
        _write_result(app_dir, {"ok": False, "stuck": True, "error": f"{type(error).__name__}: {error}"})
        undone = False
    finally:
        single_instance.release()
    if undone:
        _write_result(app_dir, {"ok": False, "interrupted": True})
        _launch(app_dir / Path(sys.executable).name)
    return undone


def run_helper(argv: List[str]) -> int:
    """`Capri.exe --apply-update --pid N --target DİZİN --from A --to B`: eski sürüm kapanınca yeni sürümü kurar ve açar."""
    def arg(name: str, default: str = "") -> str:
        return argv[argv.index(name) + 1] if name in argv else default

    target = Path(arg("--target"))
    result: Dict[str, Any] = {"from": arg("--from"), "to": arg("--to"), "ok": False}
    try:
        if arg("--pid"):
            _wait_for_exit(int(arg("--pid")))
        if not _lock(target, 15):
            raise RuntimeError("Capri hâlâ açık.")
        result["files"] = install_staged(Path(sys.executable).resolve().parent, target)
        result["ok"] = True
    except Exception as error:
        result["error"] = f"{type(error).__name__}: {error}"
    _write_result(target, result)
    single_instance.release()
    _launch(target / Path(sys.executable).name)
    return 0 if result["ok"] else 1


__all__ = ["install_staged", "roll_back", "cleanup", "take_result", "resume", "run_helper", "protected", "PROTECTED",
           "STAGING_DIR", "RESULT_FILE", "JOB"]
