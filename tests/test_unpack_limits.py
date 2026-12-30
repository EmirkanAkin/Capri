"""Sıkıştırma bombası: birkaç KB'lık bozuk ya da kötü niyetli oyun dosyası belleği dolduramaz; okuyucu bozuk dosya gibi davranır."""
import gzip
import re
import struct
import zipfile
import zlib
from pathlib import Path

import pytest

import archives
import engine_renpy
import fileio
import font_tables
import godot_formats
import godot_resources
import rgss_scripts
import rpa_archive
import wolf_archive
from rgss_marshal import RArray, RString
from test_kag import _xp3

LIMIT = 1 << 20
BOMB = zlib.compress(b"\0" * (LIMIT * 4), 9)


@pytest.fixture(autouse=True)
def small_limit(monkeypatch):
    for module in (fileio, archives, godot_resources):
        monkeypatch.setattr(module, "MAX_UNPACKED", LIMIT)


def test_inflate_stops_at_the_stated_size():
    data = b"abc" * 100
    packed = zlib.compress(data)
    assert fileio.inflate(packed) == fileio.inflate(packed, 300) == data
    assert fileio.inflate(gzip.compress(data), 300, 31) == data
    with pytest.raises(ValueError, match="beklenenden büyük"):
        fileio.inflate(packed, 299)
    with pytest.raises(ValueError, match="beklenenden büyük"):
        fileio.inflate(BOMB)
    with pytest.raises(ValueError, match="çok büyük"):
        fileio.inflate(packed, LIMIT + 1)
    with pytest.raises(zlib.error):
        fileio.inflate(packed[:-5])


def test_zip_entry_larger_than_its_header_says_is_refused(tmp_path):
    path = tmp_path / "package.nw"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("iyi.txt", "Hello")
        zf.writestr("bomba.txt", b"\0" * (LIMIT // 2))
    box = archives.ZipContainer(path)
    assert box.read("iyi.txt") == b"Hello"
    box._by_name["bomba.txt"].file_size = 100                       # başlıkta yazan boy yalan
    with pytest.raises(zipfile.BadZipFile):
        box.read("bomba.txt")
    box._by_name["bomba.txt"].file_size = LIMIT + 1
    with pytest.raises(zipfile.BadZipFile, match="çok büyük"):
        box.read("bomba.txt")


def test_xp3_index_and_segments_are_limited(tmp_path):
    path = tmp_path / "data.xp3"
    _xp3(path, {"a.ks": b"Hello", "bomba.ks": b"\0" * (LIMIT * 2)})
    archive = archives.Xp3Archive(path)
    assert archive.read("a.ks") == b"Hello"
    with pytest.raises(ValueError, match="çok büyük"):
        archive.read("bomba.ks")
    path.write_bytes(archives.XP3_MAGIC + struct.pack("<Q", 19) + b"\x01" + struct.pack("<QQ", len(BOMB), 50) + BOMB)
    with pytest.raises(ValueError):
        archives.Xp3Archive(path)


def test_renpy_archive_and_compiled_script_are_limited(tmp_path):
    path = tmp_path / "bomba.rpa"
    path.write_bytes(f"RPA-3.0 {51:016x} {0:08x}\n".encode().ljust(51, b" ") + BOMB)
    with pytest.raises(ValueError):
        rpa_archive.read_rpa_index(path)
    assert engine_renpy._rpyc_body(b"RENPY RPC2" + struct.pack("<III", 1, 34, len(BOMB)) + bytes(12) + BOMB) == b""
    assert engine_renpy._rpyc_body(BOMB) == b""


def test_font_godot_rgss_and_wolf_readers_are_limited():
    woff = b"wOFF" + bytes(8) + struct.pack(">H", 1) + bytes(30) + struct.pack(">4sIIII", b"cmap", 64, len(BOMB), len(BOMB) + 1, 0) + BOMB
    with pytest.raises(ValueError):
        font_tables.tables(woff)
    for mode, packed in ((1, BOMB), (3, gzip.compress(b"\0" * LIMIT * 4))):
        with pytest.raises(ValueError):
            godot_resources._inflate(mode, packed, 4096)
    with pytest.raises(godot_formats.GodotFormatError):
        godot_resources.decompress(b"RSCC" + struct.pack("<3I", 1, 4096, LIMIT + 1) + bytes(64))
    section = RArray([1, RString(b"Main"), RString(BOMB)])
    assert list(rgss_scripts.sections(RArray([section]))) == []
    with pytest.raises(wolf_archive.WolfArchiveError, match="çok büyük"):
        wolf_archive._lz_decode(struct.pack("<II", 1 << 31, 20) + bytes(12))
    # 9 baytlık başlıkta 10 bayt yazıyor; her geri başvuru çıktıyı büyütüyor
    key, repeat = 0xFF, bytes([0xFF, 0xFC, 0xFF, 0x00])
    body = b"A" + repeat * 2000
    with pytest.raises(wolf_archive.WolfArchiveError):
        wolf_archive._lz_decode(struct.pack("<II", 10, 9 + len(body)) + bytes([key]) + body)


def test_every_reader_uses_the_limited_way():
    """Yeni bir okuyucu zlib'i sınırsız açmasın: tek kapı fileio.inflate."""
    src = Path(fileio.__file__).parent
    direct = {path.name for path in src.rglob("*.py") if re.search(r"\b(?:zlib|gzip|bz2|lzma)\.(?:decompress|decompressobj|open)\b",
                                                                 path.read_text(encoding="utf-8"))}
    assert direct == {"fileio.py"}
