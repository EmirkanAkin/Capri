"""Atlanan hatalar teknik günlükte iz bırakır; aynı hata günlüğü doldurmaz ve bildirim hiçbir koşulda işi düşürmez."""
import pytest

import swallowed


@pytest.fixture
def lines(monkeypatch):
    out = []
    monkeypatch.setattr(swallowed, "sink", out.append)
    monkeypatch.setattr(swallowed, "_seen", set())
    return out


def _fail(where, detail="", text="olmadı", kind=ValueError):
    try:
        raise kind(text)
    except Exception:
        swallowed.note(where, detail)


def test_one_line_per_place_and_kind(lines):
    for name in ("a.txt", "b.txt"):
        _fail("Kapak", name)
    _fail("Kapak", kind=KeyError)
    _fail("Sahne adı", text="satır\nsonu " + "x" * 500)
    assert len(lines) == 3, "aynı yerdeki aynı hata bir kez"
    assert lines[0].startswith("Atlandı: Kapak (a.txt): ValueError: olmadı [test_swallowed.py:")
    assert "\n" not in lines[2] and len(lines[2]) < 300


def test_never_breaks_the_work(lines, monkeypatch):
    swallowed.note("except dışında")
    assert lines == []
    monkeypatch.setattr(swallowed, "LIMIT", 1)
    _fail("bir")
    _fail("iki")
    assert len(lines) == 1

    def broken(_line):
        raise OSError("günlük yok")
    monkeypatch.setattr(swallowed, "LIMIT", 9)
    monkeypatch.setattr(swallowed, "sink", broken)
    _fail("üç")
    monkeypatch.setattr(swallowed, "sink", None)
    _fail("dört")


def test_capri_writes_them_to_the_technical_log(tmp_path, monkeypatch):
    from test_app import make_bridge
    monkeypatch.setattr(swallowed, "_seen", set())
    make_bridge(tmp_path, monkeypatch)
    channel = swallowed.sink.__self__
    _fail("Kapak")
    waiting = [channel._queue.get_nowait() for _ in range(channel._queue.qsize())]
    assert any(kind == "log" and "Atlandı: Kapak" in text for kind, text in waiting), waiting
