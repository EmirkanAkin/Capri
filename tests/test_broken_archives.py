"""Bozuk ya da yarım oyun arşivi: okuyucu hangi baytı görürse görsün yalnızca ValueError (diskte OSError) verir, tek bir
bozuk arşiv oyunun geri kalanını tanınmaz yapmaz ve "Çevrilemeyenler" listesinde görünür."""
import json
import pickle
import shutil
import struct
import zlib
from pathlib import Path

import pytest

import archives
import engine_kag
import engine_renpy
import game_detect
import godot_formats
import renpy_prepare
import rpa_archive
from test_app import make_bridge
from test_kag import _make_asar, _xp3
from test_ux import _write_rpa

GODOT_PACK = Path(__file__).resolve().parent / "data" / "godot4_demo.pck"


def _rpa(index: bytes, header: bytes = b"") -> bytes:
    return (header or f"RPA-3.0 {51:016x} {0:08x}\n".encode()).ljust(51, b" ") + index


def _packed(value) -> bytes:
    return zlib.compress(pickle.dumps(value, protocol=2))


BROKEN_RPA = {
    "boş dosya": b"",
    "dizin yok": _rpa(b""),
    "boş dizin": _rpa(zlib.compress(b"")),
    "yarım dizin": _rpa(zlib.compress(pickle.dumps({"a.rpy": [(0, 1)]}, protocol=2)[:-6])),
    "dizin liste": _rpa(_packed(["a.rpy"])),
    "parçalar sayı": _rpa(_packed({"a.rpy": 5})),
    "konum yazı": _rpa(_packed({"a.rpy": [("x", "y")]})),
    "parça eksik": _rpa(_packed({"a.rpy": [(1,)]})),
    "başlık eksik": _rpa(_packed({}), b"RPA-3.0 \n"),
    "başlık bozuk": _rpa(_packed({}), b"RPA-3.0 \xff\xfe zz\n"),
    "bilinmeyen sürüm": _rpa(_packed({}), b"RPA-9.0 0033 00\n"),
}


def _renpy_game(root: Path) -> Path:
    (root / "game").mkdir(parents=True)
    (root / "Demo.exe").write_bytes(b"MZ")
    (root / "game" / "script.rpy").write_text('label start:\n    "Hello there."\n', encoding="utf-8")
    _write_rpa(root / "game" / "good.rpa", {"extra.rpy": b'label extra:\n    "Good night."\n'})
    return root


@pytest.mark.parametrize("name", BROKEN_RPA)
def test_one_broken_rpa_does_not_hide_the_game(tmp_path, name):
    root = _renpy_game(tmp_path / "Demo")
    bad = root / "game" / "bad.rpa"
    bad.write_bytes(BROKEN_RPA[name])
    with pytest.raises(ValueError):
        rpa_archive.read_rpa_index(bad)
    assert rpa_archive.inspect_archive(bad) is None
    lines = []
    info = engine_renpy.analyze_game(root, lines.append)
    assert [a.path.name for a in info.archives] == ["good.rpa"] and info.unreadable == ["game/bad.rpa"]
    assert any("bad.rpa" in line for line in lines), "atlanan arşiv günlükte yazar"
    assert game_detect.detect_any_game_type(str(root))[0] == "renpy"
    assert renpy_prepare.repair_old(root, root / "game", lambda _m: None) == 0


def test_broken_rpa_is_listed_as_untranslatable(tmp_path, monkeypatch):
    root = _renpy_game(tmp_path / "Demo")
    (root / "game" / "bad.rpa").write_bytes(BROKEN_RPA["dizin liste"])
    bridge = make_bridge(tmp_path, monkeypatch)
    bridge._select_game(str(root))
    rows = {row["kind"]: row for row in bridge._analyze_now(bridge._game)["untranslated"]}
    assert rows["format"]["files"] == ["game/bad.rpa"]


def _cuts(data: bytes):
    """Dosyanın her yerinden kesilmiş ve bir baytı değişmiş hâlleri."""
    step = max(1, len(data) // 60)
    for at in range(0, len(data), step):
        yield data[:at]
        yield data[:at] + bytes([data[at] ^ 0xFF]) + data[at + 1:]


def _samples(folder: Path):
    _write_rpa(folder / "a.rpa", {"a.rpy": b'label a:\n    "Hi."\n', "b.png": b"PNG"})
    _xp3(folder / "a.xp3", {"scenario/a.ks": b"Hello[p]", "startup.tjs": b"x();"})
    _make_asar(folder / "a.asar", {"data/scenario/first.ks": b"Hello[p]"})
    shutil.copy(GODOT_PACK, folder / "a.pck")
    return {"a.rpa": rpa_archive.read_rpa_index, "a.xp3": archives.Xp3Archive, "a.asar": archives.AsarContainer,
            "a.pck": godot_formats.read_pck}


@pytest.mark.parametrize("name", ["a.rpa", "a.xp3", "a.asar", "a.pck"])
def test_every_reader_reports_damage_as_value_error(tmp_path, name):
    read = _samples(tmp_path)[name]
    path = tmp_path / name
    whole = path.read_bytes()
    read(path)
    for data in _cuts(whole):
        path.write_bytes(data)
        try:
            read(path)
        except ValueError:
            pass


@pytest.mark.parametrize("index", [b"", b"\x01", b"\x01" + struct.pack("<QQ", 4, 4) + b"xxxx"], ids=["yok", "yarım", "zlib"])
def test_broken_xp3_is_reported_not_hidden(tmp_path, index):
    (tmp_path / "game.exe").write_bytes(b"MZ")
    (tmp_path / "data.xp3").write_bytes(archives.XP3_MAGIC + struct.pack("<Q", 19) + index)
    info = engine_kag.detect_kirikiri(tmp_path)
    assert info is not None and info.encrypted, "oyun tanınır, arşivin okunamadığı söylenir"


def test_asar_with_unexpected_header_does_not_stop_detection(tmp_path):
    (tmp_path / "resources").mkdir()
    raw = json.dumps(["x"]).encode().ljust(8)
    (tmp_path / "resources" / "app.asar").write_bytes(struct.pack("<IIII", 4, 16, 12, len(raw)) + raw)
    assert engine_kag.detect_kag_game(tmp_path) is None
