"""
Capri — Unreal Engine .pak desteği (repak)
==========================================
Metinleri .pak içinde duran oyunlar için açık kaynak `repak` aracı (github.com/trumank/repak)
kullanılır. Araç uygulamayla gelmez: ilk gerektiğinde kullanıcıya sorulup GitHub'dan indirilir
(sabit sürüm, pinned_tools.py) ve `tools/repak/` altına kurulur.

Akış: paketlerdeki .locres dosyaları önbelleğe çıkarılır → çevrilir → `Paks/~mods/` altına
`zzz_Capri_<dil>_P.pak` yama paketi olarak paketlenir. Oyunun kendi dosyalarına dokunulmaz;
yamayı kaldırmak için bu tek dosyayı silmek yeter.
UE5 IoStore oyunlarında da .locres dosyaları genellikle klasik .pak içinde durur; orada yoksa .utoc
kapsayıcıları `retoc` (github.com/trumank/retoc) ile aranır. Yama yine klasik .pak olarak paketlenir.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import zipfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import pinned_tools
import processes
import untranslated
from engine_unreal import game_locres
from fileio import atomic_write, atomic_write_text, inside
from paths import APP_DIR

TOOLS_DIR = APP_DIR / "tools" / "repak"
RETOC_DIR = APP_DIR / "tools" / "retoc"
MOD_PREFIX = "zzz_Capri_"
MANIFEST = "_capri_backups/unreal_pak.json"
LogFn = Callable[[str], None]


class UnsupportedContainer(RuntimeError):
    """Paket/kapsayıcı sürümü aracın tanıdığından yeni (ör. yeni bir Unreal 5 IoStore sürümü)."""


_UNSUPPORTED = re.compile(r"EIoStoreTocVersion|unsupported\s+(?:version|container|pak)|unknown\s+(?:pak\s+)?version",
                          re.IGNORECASE)


class NeedsAesKey(RuntimeError):
    """Paket AES ile şifreli ve anahtar verilmemiş / yanlış."""


def repak_path() -> Optional[Path]:
    exe = TOOLS_DIR / "repak.exe"
    return exe if exe.exists() else None


def retoc_path() -> Optional[Path]:
    exe = RETOC_DIR / "retoc.exe"
    return exe if exe.exists() else None


def install_repak(log: LogFn = print) -> Path:
    """repak'ı GitHub'dan indirip tools/repak/ altına kurar (yalnızca repak.exe çıkarılır)."""
    return _install_tool(pinned_tools.REPAK, TOOLS_DIR, log)


def install_retoc(log: LogFn = print) -> Path:
    """retoc'u GitHub'dan indirip tools/retoc/ altına kurar (yalnızca retoc.exe çıkarılır)."""
    return _install_tool(pinned_tools.RETOC, RETOC_DIR, log)


def _install_tool(tool: pinned_tools.Tool, folder: Path, log: LogFn) -> Path:
    archive = pinned_tools.fetch(tool, folder, log)
    exe = folder / f"{tool.label}.exe"
    with zipfile.ZipFile(archive) as zf:
        member = next((n for n in zf.namelist() if n.lower().endswith(exe.name)), None)
        if not member:
            raise RuntimeError(f"İndirilen pakette {exe.name} yok.")
        atomic_write(exe, zf.read(member))
    archive.unlink(missing_ok=True)
    atomic_write_text(folder / "VERSION.txt", tool.version)
    log(f"{tool.label} kuruldu: {exe}")
    return exe


def run(args: List[str], aes_key: str = "", timeout: float = 600) -> str:
    exe = repak_path()
    if not exe:
        raise FileNotFoundError("repak kurulu değil.")
    return _execute(exe, args, aes_key, timeout)


def run_retoc(args: List[str], aes_key: str = "", timeout: float = 600) -> str:
    exe = retoc_path()
    if not exe:
        raise FileNotFoundError("retoc kurulu değil.")
    return _execute(exe, args, aes_key, timeout)


def _execute(exe: Path, args: List[str], aes_key: str, timeout: float) -> str:
    cmd = [str(exe)] + (["--aes-key", aes_key] if aes_key else []) + args
    proc = processes.run(cmd, timeout=timeout)
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or "").strip()
        if _UNSUPPORTED.search(message):
            raise UnsupportedContainer(message[-400:])
        if re.search(r"aes|encrypt|decrypt", message, re.IGNORECASE):
            raise NeedsAesKey(message)
        raise RuntimeError(f"{exe.stem} hatası: {message[-400:]}")
    return proc.stdout


def pak_info(pak: Path, aes_key: str = "") -> Dict[str, str]:
    out = run(["info", str(pak)], aes_key)
    return {k.strip(): v.strip() for k, v in (line.split(":", 1) for line in out.splitlines() if ":" in line)}


def list_files(pak: Path, aes_key: str = "") -> List[str]:
    return [line.strip() for line in run(["list", str(pak)], aes_key).splitlines() if line.strip()]


def is_mod_pak(pak: Path) -> bool:
    return pak.name.startswith(MOD_PREFIX)


def game_paks(paks_dir: Path) -> List[Path]:
    return sorted(p for p in Path(paks_dir).rglob("*.pak") if not is_mod_pak(p))


def find_localization(paks: List[Path], source_lang: str, aes_key: str = "", log: LogFn = print) -> Dict[Path, List[str]]:
    """{pak: [kaynak dildeki .locres yolları]} — en yüksek öncelikli (sonradan yüklenen) paket kazanır."""
    found: Dict[Path, List[str]] = {}
    owner: Dict[str, Path] = {}
    encrypted, unsupported, failed = [], [], []
    for pak in paks:
        try:
            files = list_files(pak, aes_key)
        except NeedsAesKey:
            encrypted.append(pak.name)
            continue
        except UnsupportedContainer:
            unsupported.append(pak.name)
            continue
        except RuntimeError as error:        # bozuk/tanınmayan tek paket diğerlerini durdurmasın
            log(f"{pak.name} okunamadı: {str(error)[-160:]}")
            failed.append(error)
            continue
        for path in files:
            parts = path.lower().split("/")
            if path.lower().endswith(".locres") and "localization" in parts and len(parts) >= 2 \
                    and parts[-2] in (source_lang.lower(), source_lang.lower().split("-")[0]):
                owner[path] = pak                       # sonraki paket öncekini ezer (yama paketleri)
    for path in game_locres(owner):
        found.setdefault(owner[path], []).append(path)
    _note_unread(encrypted, unsupported)
    _raise_if_nothing(found, encrypted, unsupported, failed)
    return found


def _note_unread(encrypted: List[str], unsupported: List[str]) -> None:
    """Açılamayan paketler "Çevrilemeyenler" listesine girer (öbür paketler okunmuş olabilir)."""
    for kind, names in ((untranslated.ENCRYPTED, encrypted), (untranslated.FORMAT, unsupported)):
        for name in names:
            untranslated.note(kind, name)


def _raise_if_nothing(found: dict, encrypted: list, unsupported: list, failed: list) -> None:
    if found:
        return
    if encrypted:
        raise NeedsAesKey(", ".join(encrypted[:3]))
    if unsupported:
        raise UnsupportedContainer(", ".join(unsupported[:3]))
    if failed:
        raise failed[0]


# retoc list --path: <kapsayıcı> <24 hane parça kimliği> <tür> <yol>
RETOC_LINE = re.compile(r"\b([0-9a-fA-F]{24})\s+\S+\s+(.+?)\s*$")


def _is_source_locres(path: str, source_lang: str) -> bool:
    parts = path.lower().split("/")
    return path.lower().endswith(".locres") and "localization" in parts and len(parts) >= 2 \
        and parts[-2] in (source_lang.lower(), source_lang.lower().split("-")[0])


def find_iostore_localization(paks_dir: Path, source_lang: str, aes_key: str = "",
                              log: LogFn = print) -> Dict[Path, List[Tuple[str, str]]]:
    """{.utoc: [(parça kimliği, yol)]}: kaynak dildeki .locres dosyaları; sonraki kapsayıcı öncekini ezer."""
    owner: Dict[str, Tuple[Path, str]] = {}
    encrypted, unsupported, failed = [], [], []
    for utoc in sorted(Path(paks_dir).rglob("*.utoc")):
        try:
            output = run_retoc(["list", str(utoc), "--path"], aes_key)
        except NeedsAesKey:
            encrypted.append(utoc.name)
            continue
        except UnsupportedContainer:
            unsupported.append(utoc.name)
            continue
        except RuntimeError as error:
            log(f"{utoc.name} okunamadı: {str(error)[-160:]}")
            failed.append(error)
            continue
        for line in output.splitlines():
            match = RETOC_LINE.search(line)
            if match and _is_source_locres(match.group(2), source_lang):
                owner[re.sub(r"^(\.\./)+", "", match.group(2))] = (utoc, match.group(1))
    found: Dict[Path, List[Tuple[str, str]]] = {}
    for path in game_locres(owner):
        utoc, chunk = owner[path]
        found.setdefault(utoc, []).append((chunk, path))
    _note_unread(encrypted, unsupported)
    _raise_if_nothing(found, encrypted, unsupported, failed)
    return found


def extract_iostore(found: Dict[Path, List[Tuple[str, str]]], out_dir: Path, aes_key: str = "") -> List[Path]:
    """Yalnızca .locres parçalarını çıkarır (büyük oyunda tüm kapsayıcıyı açmak gigabaytlar tutar)."""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    for utoc, entries in found.items():
        for chunk, path in entries:
            target = inside(out_dir, path)
            if not target:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            run_retoc(["get", str(utoc), chunk, str(target)], aes_key)
    return sorted(out_dir.rglob("*.locres"))


def extract(found: Dict[Path, List[str]], out_dir: Path, aes_key: str = "") -> List[Path]:
    """Seçilen .locres dosyalarını out_dir altına (paket içi yollarıyla) çıkarır."""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    for pak, paths in found.items():
        args = ["unpack", str(pak), "--output", str(out_dir), "--quiet", "--force"]
        for path in paths:
            args += ["--include", re.sub(r"([\[\]?*])", r"[\1]", path)]
        run(args, aes_key)
    return sorted(out_dir.rglob("*.locres"))


def pack_mod(staging: Path, paks_dir: Path, target_lang: str, version: str = "V11", log: LogFn = print) -> Path:
    """Çevrilmiş dosyaları Paks/~mods/zzz_Capri_<dil>_P.pak olarak paketler. Paket önce oyunun okumadığı bir adla yazılır:
    yarım kalan .pak oyunun açılmasını engelleyebilir."""
    mods = Path(paks_dir) / "~mods"
    mods.mkdir(exist_ok=True)
    target = mods / f"{MOD_PREFIX}{target_lang.upper()}_P.pak"
    part = target.with_suffix(".capri_tmp")
    try:
        run(["pack", str(staging), str(part), "--mount-point", "../../../", "--version", version or "V11", "--quiet"])
        with open(part, "r+b") as handle:
            os.fsync(handle.fileno())
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)
    log(f"Yama paketi oluşturuldu: {target}")
    return target


def write_manifest(game_root: Path, pak: Path, files: List[str]) -> None:
    path = Path(game_root) / MANIFEST
    atomic_write_text(path, json.dumps({"pak": str(Path(pak).relative_to(game_root)), "files": files}, indent=1,
                                       ensure_ascii=False))
