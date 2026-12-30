"""
Capri — Yarıda kesilen işi geri alma
====================================
Oyun klasöründe birden çok dosyayı birlikte değiştiren işler (şifreli arşivi açma, BepInEx kurma, Ren'Py şablon hazırlığı)
başlamadan önce ne yapacağını `_capri_backups/<ad>.islem.json` dosyasına yazar. İş bitince kayıt silinir. Elektrik
kesilir ya da Capri kapanırsa kayıt yerinde kalır; oyun yeniden açılınca `recover` her şeyi işten önceki hâline döndürür.
Hata ve iptalde de aynı yol kullanılır.

Kayıt: created   {yol: beklenen boyut ya da null}  işten önce olmayan, iş sırasında oluşan dosyalar
       saved     {yol: {"to": yedek yolu, "size": …}}  yerine başkası yazılan dosya / klasör ve kenara konduğu yer
       temporary created / saved içinden, iş başarıyla bitse de geri alınacak yollar
       folders   işten önce olmayan klasörler (geri alınca boşsa silinir)
       trees     işten önce olmayan, bütünüyle işin oluşturduğu klasörler (geri alınca içiyle silinir)
       texts     {yol: eski metin ya da null}  işin sonunda yazılan kurulum kayıtları

Kesintiden sonra yerine başka (ör. mağazanın getirdiği) bir dosya konmuşsa o dosyaya dokunulmaz, eski kopya
`_capri_backups/yarim_kalan/` altına taşınır. İş sürerken gereken kopyalar `_capri_backups/<ad>.gecici/` altındadır.
"""
from __future__ import annotations

import filecmp
import json
import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, Optional

from fileio import atomic_write_text, copy_durable, inside, sync_files

BACKUPS = "_capri_backups"
SUFFIX = ".islem.json"
KEPT_ASIDE = f"{BACKUPS}/yarim_kalan"
LogFn = Callable[[str], None]
Foreign = Callable[[Path, Optional[int]], bool]

_active: set = set()          # bu süreçte süren işler: `recover` onlara dokunmaz


def _foreign(path: Path, size: Optional[int]) -> bool:
    """Bizim yarım bıraktığımız dosya beklenenden büyük olamaz; büyükse sonradan gelmiştir."""
    return size is not None and path.is_file() and path.stat().st_size > size


def journal_path(root: Path, name: str) -> Path:
    return Path(root) / BACKUPS / f"{name}{SUFFIX}"


def scratch(name: str) -> str:
    """İş sürerken kullanılan, bitince silinen klasör (oyun köküne göre)."""
    return f"{BACKUPS}/{name}.gecici"


def _read(path: Path) -> Optional[Dict]:
    """Kaydı okur; biçimi bozuksa ya da Capri'nin yazdığı biçimde değilse None (oyunla gelen bir dosyaya güvenilmez)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    size = lambda value: value is None or isinstance(value, int)
    text = lambda value: value is None or isinstance(value, str)
    kinds = {"created": size, "texts": text, "temporary": text, "trees": text, "folders": text,
             "saved": lambda item: isinstance(item, dict) and isinstance(item.get("to"), str) and size(item.get("size"))}
    if not isinstance(data, dict):
        return None
    for key, good in kinds.items():
        part = data.get(key, {})
        values = part.values() if isinstance(part, dict) else part if isinstance(part, list) else [0.5]
        if isinstance(part, dict) != (key in ("created", "texts", "saved")) and part or not all(map(good, values)):
            return None
    return data


def pending(root: Path, name: str) -> Optional[Dict]:
    """Yarıda kalmış işin kaydı; yoksa None."""
    path = journal_path(root, name)
    return _read(path) if path.is_file() else None


def _undo(root: Path, data: Dict, only: Optional[Iterable[str]] = None, foreign: Foreign = _foreign,
          log: LogFn = print) -> int:
    """Kayıttaki değişiklikleri (only verilirse yalnızca o yolları) geri alır. Yarıda kalırsa yeniden çağrılabilir."""
    wanted = None if only is None else set(only)
    count = 0
    for rel, size in data.get("created", {}).items():
        path = inside(root, rel) if wanted is None or rel in wanted else None
        if path and path.is_file() and not foreign(path, size):
            path.unlink()
            count += 1
    for rel, item in data.get("saved", {}).items():
        target = inside(root, rel) if wanted is None or rel in wanted else None
        kept = inside(root, item["to"])
        if not target or not kept or not kept.exists():          # henüz kenara konmamış: yerindeki özgün dosyadır
            continue
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists() and foreign(target, item.get("size")):
            if target.stat().st_size == kept.stat().st_size and filecmp.cmp(target, kept, shallow=False):
                kept.unlink()                                    # mağaza aynı dosyayı yeniden indirmiş
                continue
            aside = root / KEPT_ASIDE / time.strftime("%Y%m%d_%H%M%S") / rel
            aside.parent.mkdir(parents=True, exist_ok=True)
            os.replace(kept, aside)
            log(f"{rel} sonradan değişmiş; dokunulmadı. Eski kopyası: {aside.relative_to(root).as_posix()}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(kept, target)
        count += 1
    if wanted is None:
        for rel in data.get("trees", []):
            path = inside(root, rel)
            if path and path.is_dir():
                shutil.rmtree(path)
        for rel, text in data.get("texts", {}).items():
            path = inside(root, rel)
            if path and text is not None:
                atomic_write_text(path, text)
            elif path:
                path.unlink(missing_ok=True)
    remove_empty(root, data.get("folders", []))
    return count


def remove_empty(root: Path, folders: Iterable[str]) -> None:
    """Boş kalan klasörleri içten dışa siler."""
    for rel in sorted(set(folders), key=lambda r: r.count("/"), reverse=True):
        path = inside(root, rel)
        if path and path.is_dir() and not any(path.iterdir()):
            path.rmdir()


def new_folders(root: Path, files: Iterable[str]) -> List[str]:
    """files yazılınca oluşacak, şu an olmayan klasörler."""
    found = set()
    for rel in files:
        for parent in list(Path(rel).parents)[:-1]:
            if parent.as_posix() not in found and not (root / parent).exists():
                found.add(parent.as_posix())
    return sorted(found)


def _copy(source: Path, target: Path) -> None:
    """Kopya ancak bütünüyle diske işlendikten sonra yerine geçer: yarım kopya geri yüklenemez."""
    part = target.with_name(target.name + ".part")
    part.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, part)
        sync_files(p for p in part.rglob("*") if p.is_file())
    else:
        copy_durable(source, part)
    os.replace(part, target)


def _close(root: Path, name: str) -> None:
    """Kaydı kapatır. Kayıt silinince iş kesinleşir; geçici klasör ancak ondan sonra silinebilir."""
    path = journal_path(root, name)
    path.unlink()
    shutil.rmtree(root / scratch(name), ignore_errors=True)
    if not any(path.parent.iterdir()):
        path.parent.rmdir()


@contextmanager
def guarded(root: Path, name: str, *, created: Dict[str, Optional[int]], saved: Dict[str, Dict],
            temporary: Iterable[str] = (), texts: Iterable[str] = (), copies: Iterable[str] = (),
            trees: Iterable[str] = (), foreign: Foreign = _foreign, log: LogFn = print) -> Iterator[None]:
    """`with` içindeki iş ya bütünüyle olur ya hiç olmaz. Yollar oyun köküne göre "/" ile yazılır; planın tamamı
    (oluşacak ve kenara konacak dosyalar) işten önce verilir. copies: yerinde değişecek dosya ve klasörler; kopyaları
    burada alınır."""
    root = Path(root).resolve()
    path = journal_path(root, name)
    if path.exists():
        recover(root, {name: foreign}, log)
    shutil.rmtree(root / scratch(name), ignore_errors=True)
    copied = {rel: {"to": f"{scratch(name)}/{rel}", "size": None} for rel in copies}
    saved = {**saved, **copied}
    before = {}
    for rel in texts:
        old = root / rel
        before[rel] = old.read_text(encoding="utf-8") if old.is_file() else None
    trees = list(trees)
    data = {"created": created, "saved": saved, "temporary": list(temporary), "texts": before, "trees": trees,
            "folders": new_folders(root, [*created, *saved, *trees, *(item["to"] for item in saved.values())])}
    _active.add(str(path))
    try:
        atomic_write_text(path, json.dumps(data, ensure_ascii=False))
        try:
            for rel, item in copied.items():
                _copy(root / rel, root / item["to"])
            yield
            _undo(root, data, data["temporary"], foreign, log)
        except BaseException:
            _undo(root, data, None, foreign, log)
            _close(root, name)
            raise
        _close(root, name)
    finally:
        _active.discard(str(path))


def recover(root: Path, foreign: Optional[Dict[str, Foreign]] = None, log: LogFn = print) -> List[str]:
    """Oyunda yarıda kalmış işleri geri alır; geri alınanların adları döner. foreign: {iş adı: özel denetim}.
    Dosya kullanımdaysa OSError verir ve kayıt durur; sonraki açılışta yeniden denenir."""
    root = Path(root).resolve()
    done = []
    folder = root / BACKUPS
    for path in sorted(folder.glob(f"*{SUFFIX}")) if folder.is_dir() else []:
        if str(path) in _active:
            continue
        name = path.name[:-len(SUFFIX)]
        data = _read(path)
        if data is None:                            # kayıt tek adımda yazılır; bozuksa Capri'nin değildir
            log(f"Okunamayan işlem kaydı atlandı: {path.name}")
            continue
        count = _undo(root, data, None, (foreign or {}).get(name, _foreign), log)
        _close(root, name)
        log(f"Yarıda kalan işlem geri alındı ({name}): {count} dosya eski hâline döndü")
        done.append(name)
    if folder.is_dir() and not any(Path(p).parent == folder for p in _active):
        for path in list(folder.iterdir()):                                    # tam kapanış anında kesilen işten kalan
            if path.suffix == ".gecici" and not journal_path(root, path.stem).exists():
                shutil.rmtree(path, ignore_errors=True)
            elif path.name.endswith(".json.capri_tmp"):
                path.unlink()
        if not any(folder.iterdir()):
            folder.rmdir()
    return done


__all__ = ["guarded", "recover", "pending", "journal_path", "scratch", "remove_empty", "new_folders", "BACKUPS", "SUFFIX", "KEPT_ASIDE"]
