"""
Capri — BepInEx + XUnity.AutoTranslator otomatik kurulumu
=============================================================
Metinleri dosyada açık olmayan (IL2CPP / paketli) Unity oyunlarında çevirinin oyun içinde
görünmesi için gereken eklentileri GitHub sürümlerinden indirip oyun klasörüne kurar.

- Mono   → BepInEx 5 (BepInEx_win_<arch>_5.x) + XUnity.AutoTranslator-BepInEx
- IL2CPP → BepInEx 6 (BepInEx-Unity.IL2CPP-win-<arch>-6.x) + XUnity.AutoTranslator-BepInEx-IL2CPP

Kurulan her dosya `_capri_backups/bepinex_install.json` manifestine yazılır; üzerine yazılan
dosyalar önce yedeklenir. `uninstall()` her şeyi kurulum öncesi hâline döndürür.
"""
from __future__ import annotations

import json
import shutil
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import file_journal
import pinned_tools
from fileio import atomic_write_text, inside, safe_rel, sync_files
from paths import APP_DIR
from unity_bepinex import detect_unity_architecture

DOWNLOAD_DIR = APP_DIR / "portable_cache" / "downloads"
MANIFEST = "_capri_backups/bepinex_install.json"
JOB = "bepinex_install"
LEGACY_MANIFEST = "_omnitrans_backups/bepinex_install.json"
LogFn = Callable[[str], None]


def choose_assets(runtime: str, arch: str) -> Dict[str, pinned_tools.Tool]:
    """{'bepinex': …, 'xunity': …}: oyunun çalışma zamanına ve mimarisine uygun paketler (sabit sürüm)."""
    kind = "il2cpp" if runtime.upper() == "IL2CPP" else "mono"
    if (kind, arch) not in pinned_tools.BEPINEX:
        raise RuntimeError(f"BepInEx için uygun paket yok ({runtime}, {arch}).")
    return {"bepinex": pinned_tools.BEPINEX[kind, arch], "xunity": pinned_tools.XUNITY[kind]}


def is_installed(game_root: Path) -> bool:
    root = Path(game_root)
    return (root / "BepInEx").is_dir() and ((root / "winhttp.dll").exists() or (root / "doorstop_config.ini").exists())


def _plan(root: Path, archives: List[Path], log: LogFn) -> Dict[str, Tuple[Path, zipfile.ZipInfo]]:
    """Kurulacak dosyalar: {oyun köküne göre yol: (zip, girdi)}. Aynı dosya iki pakette de varsa sonraki geçerlidir."""
    plan: Dict[str, Tuple[Path, zipfile.ZipInfo]] = {}
    for archive in archives:
        with zipfile.ZipFile(archive) as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                target = inside(root, member.filename)
                if target:
                    plan[target.relative_to(root).as_posix()] = (archive, member)
                else:
                    log(f"Atlandı (güvensiz yol): {member.filename}")
    return plan


def install(game_root: Path, runtime: Optional[str] = None, arch: Optional[str] = None,
            log: LogFn = print) -> Dict[str, Any]:
    """Paketleri indirip kurar. Yeniden kurulumda önceki kurulumun kaydı korunur: Capri'nin kendi dosyası oyunun özgün
    dosyası sayılmaz, ilk kurulumda kenara konan özgün dosyalar da kaldırınca geri gelir. Yarıda kesilirse oyun
    kurulumdan önceki hâline döner (file_journal)."""
    root = Path(game_root).resolve()
    detected_arch, detected_runtime = detect_unity_architecture(root)
    runtime, arch = runtime or detected_runtime, arch or detected_arch
    assets = choose_assets(runtime, arch)
    log(f"BepInEx kurulumu: {runtime} · {arch} · BepInEx {assets['bepinex'].version} · XUnity {assets['xunity'].version}")
    archives = [pinned_tools.fetch(assets[key], DOWNLOAD_DIR, log) for key in ("bepinex", "xunity")]
    plan = _plan(root, archives, log)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    old_path = manifest_file(root)
    old = _read_manifest(old_path) if old_path else {"created": [], "replaced": [], "backup_dir": ""}
    ours, kept = old["created"], old["replaced"]
    backup_dir = old["backup_dir"] or f"_capri_backups/bepinex_replaced_{stamp}"
    mine = {rel.casefold() for rel in ours + kept}                  # önceki kurulumun yazdıkları
    created: Dict[str, Optional[int]] = {}
    saved: Dict[str, Dict[str, Any]] = {}
    previous: List[str] = []
    for rel, (_archive, member) in plan.items():
        if not (root / rel).exists():
            created[rel] = member.file_size
        elif rel.casefold() in mine:
            previous.append(rel)
            saved[rel] = {"to": f"{file_journal.scratch(JOB)}/{rel}", "size": member.file_size}
        else:
            saved[rel] = {"to": f"{backup_dir}/{rel}", "size": member.file_size}
    known = {rel.casefold() for rel in ours + kept}
    all_created = ours + [rel for rel in created if rel.casefold() not in known]
    replaced = kept + [rel for rel in saved if rel not in previous]
    manifest = {"runtime": runtime, "arch": arch, "created": all_created, "replaced": replaced,
                "backup_dir": backup_dir if replaced else "", "time": stamp,
                "versions": {k: v.version for k, v in assets.items()}}
    with file_journal.guarded(root, JOB, created=created, saved=saved, texts=[MANIFEST], log=log):
        for archive in archives:
            with zipfile.ZipFile(archive) as zf:
                for rel, (source, member) in plan.items():
                    if source != archive:
                        continue
                    target = root / rel
                    if rel in saved:
                        keep = root / saved[rel]["to"]
                        keep.parent.mkdir(parents=True, exist_ok=True)
                        target.replace(keep)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as src, target.open("wb") as out:
                        shutil.copyfileobj(src, out)
        sync_files(root / rel for rel in plan)
        atomic_write_text(root / MANIFEST, json.dumps(manifest, indent=2, ensure_ascii=False))
    if old_path and old_path != root / MANIFEST:                    # kaydı yeni yerine taşındı
        old_path.unlink()
    log(f"BepInEx kuruldu: {len(created)} yeni dosya, {len(saved)} dosya yedeklenip güncellendi.")
    return manifest


def manifest_file(game_root: Path):
    """Kurulum manifesti (eski OmniTrans sürümlerinin yazdığı konum da tanınır); yoksa None."""
    for rel in (MANIFEST, LEGACY_MANIFEST):
        if (Path(game_root) / rel).exists():
            return Path(game_root) / rel
    return None


def _read_manifest(path: Path) -> Dict[str, Any]:
    """Kurulum kaydındaki yollar oyun klasörüyle birlikte başkasından gelmiş olabilir: dışarı çıkanlar atılır, yedek
    klasörü yalnızca Capri'nin yedek klasörlerinin altında olabilir."""
    data = json.loads(path.read_text(encoding="utf-8"))
    names = lambda key: [rel for rel in map(safe_rel, data.get(key) or []) if rel]
    folder = safe_rel(data.get("backup_dir")) or ""
    if folder.split("/")[0] not in (Path(MANIFEST).parts[0], Path(LEGACY_MANIFEST).parts[0]):
        folder = ""
    return {"created": names("created"), "replaced": names("replaced"), "backup_dir": folder}


def uninstall(game_root: Path, log: LogFn = print) -> int:
    """Manifestteki dosyaları siler, üzerine yazılanları geri yükler, boş kalan klasörleri temizler."""
    root = Path(game_root).resolve()
    manifest_path = manifest_file(root)
    if not manifest_path:
        raise RuntimeError("Bu oyunda Capri ile yapılmış bir BepInEx kurulumu bulunamadı.")
    manifest = _read_manifest(manifest_path)
    removed = 0
    for rel in manifest["created"]:
        path = inside(root, rel)
        if path and path.is_file():
            path.unlink()
            removed += 1
    for rel in manifest["replaced"]:
        kept, target = inside(root, f"{manifest['backup_dir']}/{rel}"), inside(root, rel)
        if manifest["backup_dir"] and kept and target and kept.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(kept, target)
    dirs = sorted({(root / rel).parent for rel in manifest["created"]}, key=lambda p: len(p.parts), reverse=True)
    for folder in dirs:
        while folder != root and folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
            folder = folder.parent
    manifest_path.unlink()
    log(f"BepInEx kaldırıldı: {removed} dosya silindi, {len(manifest['replaced'])} dosya geri yüklendi.")
    return removed
