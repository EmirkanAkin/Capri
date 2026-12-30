"""
Capri — Ren'Py arşivleri (.rpa)
===============================
RPA-2.0 / 3.0 dizinini okuma, tek dosya çıkarma ve betik dışı dosyalarla yeni arşiv yazma.
"""
from __future__ import annotations

import io
import pickle
import shutil
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from fileio import inflate, parsing


class RestrictedUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        raise pickle.UnpicklingError(f"RPA dizininde sınıfa izin verilmiyor: {module}.{name}")


@dataclass
class ArchiveInfo:
    path: Path
    version: str
    entries: dict
    rpy_count: int
    rpyc_count: int


def read_rpa_index(path: Path) -> tuple[str, dict]:
    """(sürüm, {ad: [(konum, uzunluk, ön ek)]}). Bozuk ya da tanınmayan arşivde ValueError."""
    with parsing(path), path.open("rb") as handle:
        header = handle.readline()
        if header.startswith(b"RPA-3.0 "):
            parts = header.decode("ascii").split()
            version, offset, key = "3.0", int(parts[1], 16), int(parts[2], 16)
        elif header.startswith(b"RPA-2.0 "):
            version, offset, key = "2.0", int(header[8:].strip(), 16), 0
        else:
            raise ValueError(f"Desteklenmeyen RPA biçimi: {path.name}")
        handle.seek(offset)
        index = RestrictedUnpickler(io.BytesIO(inflate(handle.read()))).load()
        decoded = {}
        for name, chunks in index.items():
            fixed = []
            for start, length, *rest in chunks:
                prefix = rest[0] if rest else b""
                if isinstance(prefix, str):
                    prefix = prefix.encode("latin-1")
                fixed.append((start ^ key, length ^ key, prefix or b""))
            decoded[str(name)] = fixed
    return version, decoded


def inspect_archive(path: Path) -> ArchiveInfo | None:
    """Arşivin içeriği; okunamıyorsa None."""
    try:
        version, entries = read_rpa_index(path)
    except (OSError, ValueError):
        return None
    names = [name.replace("\\", "/") for name in entries]
    return ArchiveInfo(
        path,
        version,
        entries,
        sum(name.endswith(".rpy") and not name.startswith("tl/") for name in names),
        sum(name.endswith(".rpyc") and not name.startswith("tl/") for name in names),
    )


def safe_archive_member(name: str) -> PurePosixPath:
    member = PurePosixPath(name.replace("\\", "/"))
    if member.is_absolute() or ".." in member.parts:
        raise ValueError(f"Güvensiz arşiv yolu: {name}")
    return member


SCRIPT_SUFFIXES = (".rpy", ".rpyc")


def write_asset_archive(source: Path, entries: dict, target: Path) -> int:
    """Arşivdeki betik dışı dosyaları (resim, ses, Live2D modeli…) yeni bir RPA-3.0 arşivine kopyalar.

    Şablon üretimi sırasında betik arşivi gizlenir; aynı arşivdeki varlıklar da kaybolursa oyunun açılış kodu
    (ör. `Live2D("…model3.json")`) çöker. Bu arşiv gizlenen arşivin yerine konur, sonra orijinal geri gelir."""
    keep = {name: chunks for name, chunks in entries.items() if not name.lower().endswith(SCRIPT_SUFFIXES)}
    if not keep:
        return 0
    need = sum(length for chunks in keep.values() for _offset, length, _prefix in chunks)
    if shutil.disk_usage(target.parent).free < need + (200 << 20):
        raise RuntimeError(f"Diskte yer yok: {source.name} için geçici olarak {need >> 20} MB boş alan gerekiyor.")
    index = {}
    with source.open("rb") as handle, target.open("wb") as output:
        output.write(b" " * 51)                      # başlık sonda yazılır
        for name, chunks in keep.items():
            start = output.tell()
            for offset, length, prefix in chunks:
                output.write(prefix)
                handle.seek(offset)
                remaining = length - len(prefix)       # Ren'Py'de uzunluk ön eki de kapsar
                while remaining > 0:
                    block = handle.read(min(remaining, 1 << 20))
                    if not block:
                        raise RuntimeError(f"Arşiv okunamadı: {source.name} / {name}")
                    output.write(block)
                    remaining -= len(block)
            index[name] = [(start, output.tell() - start)]
        index_offset = output.tell()
        output.write(zlib.compress(pickle.dumps(index, protocol=2)))
        output.seek(0)
        output.write(f"RPA-3.0 {index_offset:016x} {0:08x}\n".encode("ascii"))
    return len(keep)


def extract_entry(archive: Path, chunks, target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    with archive.open("rb") as handle, target.open("wb") as output:
        for offset, length, prefix in chunks:
            output.write(prefix)
            handle.seek(offset)
            output.write(handle.read(length - len(prefix)))      # Ren'Py'de uzunluk ön eki de kapsar
