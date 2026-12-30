"""
Capri — Güvenli dosya yazma
==========================
Bütün kalıcı yazımlar buradan geçer: veri önce aynı klasördeki geçici dosyaya yazılır, diske işlenir (fsync), sonra tek
adımda asıl dosyanın yerine konur. Elektrik kesilirse ya da yazma yarıda kalırsa asıl dosya eski hâliyle kalır; hata
yolunda geçici dosya silinir.
"""
from __future__ import annotations

import os
import shutil
import stat
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Iterator, Optional, Union

Writer = Callable[[BinaryIO], None]


def safe_rel(name: object) -> Optional[str]:
    """Kayıttan ya da arşivden okunan göreli yol, "/" ile; klasörden dışarı çıkan ya da mutlak yol için None."""
    if not isinstance(name, (str, os.PathLike)):
        return None
    text = os.fspath(name).replace("\\", "/")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or text.startswith("/") or ".." in parts or ":" in text or "\0" in text:
        return None
    return "/".join(parts)


def inside(root: Union[str, Path], name: object) -> Optional[Path]:
    """root/name; root'un dışına çıkıyorsa None. Oyun klasöründeki kayıtlara ve arşivlerdeki adlara güvenilmez: bir yol
    ancak buradan geçtikten sonra yazılır ya da silinir."""
    rel = safe_rel(name)
    if rel is None:
        return None
    base = Path(root).resolve()
    path = (base / rel).resolve()
    return path if base in path.parents else None


@contextmanager
def parsing(path: Union[str, Path]) -> Iterator[None]:
    """Oyunun arşivi çözümlenirken: yarım ya da beklenmedik yapıdaki dosyanın verdiği her hata (struct, zlib, pickle, tür,
    dizin…) ValueError olur. Çağıran tek türü yakalar; bir bozuk dosya yüzünden oyunun tamamı tanınmaz olmaz. Diskten
    okuma hatası (OSError) olduğu gibi geçer."""
    try:
        yield
    except (OSError, ValueError):
        raise
    except Exception as error:
        raise ValueError(f"{Path(path).name} bozuk: {type(error).__name__}: {error}") from error


MAX_UNPACKED = 512 << 20          # tek bir dizin, betik ya da metin dosyası için; gerçek oyunlarda bunun çok altında


def inflate(data: bytes, size: Optional[int] = None, wbits: int = zlib.MAX_WBITS) -> bytes:
    """Oyundan gelen zlib verisini açar. size: dosyada yazan açık boy. Birkaç KB'lık bozuk ya da kötü niyetli veri belleği
    dolduramaz: yazandan ya da MAX_UNPACKED'den büyük açılan veride durup ValueError verir."""
    limit = MAX_UNPACKED if size is None else size
    if limit > MAX_UNPACKED:
        raise ValueError(f"açılınca çok büyük: {limit} bayt")
    unpacker = zlib.decompressobj(wbits)
    out = unpacker.decompress(data, limit + 1)
    if len(out) > limit:
        raise ValueError("açılan veri beklenenden büyük")
    if not unpacker.eof:
        raise zlib.error("incomplete or truncated stream")
    return out


def temp_path(path: Path) -> Path:
    return path.with_name(path.name + ".capri_tmp")


def replace_file(source: Union[str, Path], target: Union[str, Path]) -> None:
    """os.replace; hedef salt okunursa (eski oyunlarda olağan) işaretini kaldırıp yeniden dener. Yedek, işareti de
    sakladığından orijinale dönünce geri gelir."""
    try:
        os.replace(source, target)
    except PermissionError:
        if not os.path.isfile(target) or os.stat(target).st_mode & stat.S_IWRITE:
            raise
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
        os.replace(source, target)


def atomic_write(path: Union[str, Path], data: Optional[bytes] = None, writer: Optional[Writer] = None,
                 durable: bool = True, in_place_fallback: bool = False) -> Path:
    """data ya da writer(dosya) ile yazar. in_place_fallback: Windows yerine koymaya izin vermezse (dosyayı başka bir
    süreç açık tutuyorsa) içerik doğrudan dosyanın üzerine yazılır — yalnızca data verilmişse."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = temp_path(path)
    try:
        with open(tmp, "wb") as out:
            if writer is not None:
                writer(out)
            else:
                out.write(data or b"")
            out.flush()
            if durable:
                os.fsync(out.fileno())
        try:
            replace_file(tmp, path)
        except PermissionError:
            if not in_place_fallback or data is None:
                raise
            with open(path, "r+b") as handle:
                handle.write(data)
                handle.truncate()
                handle.flush()
                if durable:
                    os.fsync(handle.fileno())
    finally:
        if tmp.exists():
            tmp.unlink()
    return path


def atomic_write_text(path: Union[str, Path], text: str, encoding: str = "utf-8", durable: bool = True,
                      newline: str = "") -> Path:
    """Metni olduğu gibi yazar; newline verilirse bütün satır sonları ona çevrilir."""
    if newline:
        text = text.replace("\r\n", "\n").replace("\n", newline)
    return atomic_write(path, text.encode(encoding), durable=durable)


def sync_files(paths: Iterable[Union[str, Path]]) -> None:
    """Yazılmış dosyaları diske işler (fsync). Çok sayıda küçük dosyada bekleme paylaşılsın diye paralel."""
    def sync(path: Union[str, Path]) -> None:
        with open(path, "r+b") as handle:
            os.fsync(handle.fileno())
    with ThreadPoolExecutor(max_workers=8) as pool:
        for _ in pool.map(sync, paths):
            pass


def copy_durable(source: Union[str, Path], target: Union[str, Path]) -> Path:
    """Dosyayı tarihiyle kopyalar ve diske işler (fsync): kopya güvendeyken asıl dosya değiştirilebilir."""
    with open(source, "rb") as src, open(target, "wb") as out:
        shutil.copyfileobj(src, out, 1 << 20)
        out.flush()
        os.fsync(out.fileno())
    shutil.copystat(source, target)
    return Path(target)


__all__ = ["atomic_write", "atomic_write_text", "copy_durable", "inflate", "inside", "parsing", "replace_file", "safe_rel", "sync_files", "temp_path"]
