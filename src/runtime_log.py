"""
Capri — oyunun kendi hata kaydı
===============================
Çeviriden sonra oyun açıldıysa, motorun yazdığı kayıtta çeviriyle ilgili olabilecek hatalar aranır:

* Unity: LocalLow/<şirket>/<ürün>/Player.log — bozuk varlık dosyası, uyuşmayan CRC, çözülemeyen JSON / biçim dizgisi
* Godot: %APPDATA%/Godot/app_userdata/<oyun>/logs/godot.log — yamadaki dosyalardan birinin okunamaması
* Unreal: Saved/Logs/<oyun>.log — yama paketinin ya da metin tablosunun açılamaması
* KiriKiri: krkr.console.log — değişen bir senaryoda hata
* bütün motorlar: çeviriden sonra oyun klasörüne düşen hata / çökme kaydı

Oyunların kendi kayıtları çeviriden önce de hatayla doludur; bu yüzden yalnızca Capri'nin değiştirdiği bir dosyanın adını
anan ya da dosyanın bozulduğunu söyleyen satırlar bildirilir. RPG Maker MV / MZ ile TyranoScript hatayı ekrana yazar, dosyaya
yazmaz; onlarda yalnızca son madde geçerlidir. Ren'Py'nin kaydı satır numarası verdiği için ayrı okunur (engine_renpy).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List

MAX_LOG = 32 << 20
_DAMAGED = re.compile(
    r"CRC Mismatch|Failed to read data for the AssetBundle|Unable to read header from archive file|is corrupted[!.]|"
    r"mismatched serialization version|out of bounds! \[position|has a different serialization layout|"
    r"Json\w*Exception:|JSON parse error|XmlException:|"
    r"FormatException: (?:Input string was not in a correct format|Index \(zero based\))", re.I)
_UNREAL = re.compile(r"Fatal error|\bError: ", re.I)
_UNREAL_TEXT = re.compile(r"LogPakFile|LogTextLocalization|LogLocalization|\.locres", re.I)
_KAG_ERROR = re.compile(r"エラー|例外|error|exception", re.I)
_CRASH_FILE = re.compile(r"(?:error|crash|exception|traceback)[^/]*\.(?:log|txt)$", re.I)
_CRASH_LINE = re.compile(r"error|exception|エラー|例外", re.I)


@dataclass(frozen=True)
class LogError:
    file: str              # kaydın adı
    message: str           # ilk satırı
    count: int = 1


def _read(path: Path, since: float) -> str:
    """Kaydın metni; çeviriden önce yazıldıysa (ya da okunamıyorsa) boş."""
    try:
        stat = path.stat()
        if stat.st_mtime <= since or stat.st_size > MAX_LOG:
            return ""
        data = path.read_bytes()
    except OSError:
        return ""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp932", errors="replace")


def _summary(path: Path, messages: Iterable[str]) -> List[LogError]:
    counts: Dict[str, int] = {}
    for message in messages:
        message = re.sub(r"\s+", " ", message).strip()[:200]
        if message:
            counts[message] = counts.get(message, 0) + 1
    return [LogError(path.name, message, count) for message, count in counts.items()]


def _mentions(names: Iterable[str]):
    """Metinde Capri'nin değiştirdiği dosyalardan birinin adı geçiyor mu ("level1", "level10"a uymaz)."""
    names = sorted({name for name in names if len(name) >= 4}, key=len, reverse=True)[:3000]
    if not names:
        return lambda text: False
    pattern = re.compile(rf"(?<![\w.\-])(?:{'|'.join(map(re.escape, names))})(?![\w\-])", re.I)
    return lambda text: bool(pattern.search(text))


def _unity(info: Any, since: float, _mentioned) -> List[LogError]:
    from engine_unity import player_log_paths
    return [error for path in player_log_paths(info)
            for error in _summary(path, (line for line in _read(path, since).splitlines() if _DAMAGED.search(line)))]


def _godot_logs(info: Any) -> List[Path]:
    settings = getattr(info, "settings", None) or {}
    name = str(settings.get("application/config/name") or "")
    base = Path(os.environ.get("APPDATA") or "")
    if settings.get("application/config/use_custom_user_dir"):
        folder = base / str(settings.get("application/config/custom_user_dir_name") or name)
    else:
        folder = base / "Godot" / "app_userdata" / re.sub(r'[\\/:*?"<>|]', "-", name)
    return [folder / "logs" / file for file in ("godot.log", "log.txt")] if name else []


def _godot(info: Any, since: float, mentioned) -> List[LogError]:
    out: List[LogError] = []
    for path in _godot_logs(info):
        found = []
        # "ERROR: …" ve altındaki girintili "at: …" satırları bir hatadır
        for block in re.findall(r"^(?:[A-Z]+ )?ERROR: .*(?:\n[ \t]+.*)*", _read(path, since), re.M):
            if mentioned(block):
                found.append(block.split("\n")[0].split("ERROR: ", 1)[1])
        out += _summary(path, found)
    return out


def _unreal(info: Any, since: float, mentioned) -> List[LogError]:
    root = Path(info.root)
    folders = [*root.glob("*/Saved/Logs"), root / "Saved" / "Logs"]
    local = Path(os.environ.get("LOCALAPPDATA") or "")
    folders += [local / content.parent.name / "Saved" / "Logs" for content in root.glob("*/Content")]
    out: List[LogError] = []
    for path in dict.fromkeys(p for folder in folders if folder.is_dir() for p in sorted(folder.glob("*.log"))):
        out += _summary(path, (line for line in _read(path, since).splitlines()
                               if _UNREAL.search(line) and (mentioned(line) or _UNREAL_TEXT.search(line))))
    return out


def _kirikiri(info: Any, since: float, mentioned) -> List[LogError]:
    root = Path(info.root)
    out: List[LogError] = []
    for path in (root / "krkr.console.log", root / "savedata" / "krkr.console.log", root / "hwexcept.log"):
        out += _summary(path, (line for line in _read(path, since).splitlines() if _KAG_ERROR.search(line) and mentioned(line)))
    return out


def _crash_files(root: Path, since: float) -> List[LogError]:
    out: List[LogError] = []
    for pattern in ("*", "logs/*", "www/*", "game/*", "data/*", "save/*"):
        for path in sorted(root.glob(pattern)):
            if not _CRASH_FILE.search(path.name) or not path.is_file():
                continue
            lines = [line for line in _read(path, since).splitlines() if line.strip()]
            if lines:
                out += _summary(path, [next((line for line in lines if _CRASH_LINE.search(line)), lines[-1])])
    return out


_READERS = {"unity": _unity, "godot": _godot, "unreal": _unreal, "kirikiri": _kirikiri}


def errors(engine: str, info: Any, root: Path, since: float, names: Iterable[str] = ()) -> List[LogError]:
    """since'ten (çevirinin yazıldığı an) sonra kaydedilmiş, çeviriyle ilgili olabilecek hatalar.
    names: Capri'nin değiştirdiği dosyaların adları."""
    reader = _READERS.get(engine)
    found = reader(info, since, _mentions(names)) if reader and info is not None else []
    return found + _crash_files(Path(root), since)


__all__ = ["LogError", "errors"]
