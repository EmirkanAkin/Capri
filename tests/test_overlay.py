"""Çevirinin oyundaki yazının üstüne çizilmesi ve tıklamayı geçiren saydam pencere (testte hiç gösterilmez)."""
import ctypes
import ctypes.wintypes as wt
import re
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont

import app_modern
import ocr
import overlay
import screen_watch
from ocr import OcrLine, OcrResult
from test_app import make_bridge
from test_ocr import FakeWatcher, FakeWindow, payloads

BOX = (30, 40, 90)


def scene(lines, size=(800, 160), color=(250, 250, 250)):
    """(x, y, yazı) satırlarıyla düz zeminli görüntü ve okunmuş hâli."""
    image = Image.new("RGB", size, BOX)
    draw, font, found = ImageDraw.Draw(image), ImageFont.truetype("segoeui.ttf", 28), []
    for x, y, text in lines:
        draw.text((x, y), text, fill=color, font=font)
        found.append(OcrLine(text, x, y + 6, font.getlength(text), 28))
    shot = ocr.Shot(image.convert("RGBA").tobytes("raw", "BGRA"), *size)
    return image, shot, OcrResult(found)


def put(image, drawn):
    out = Image.new("RGB", (image.width, image.height + 200), (0, 0, 0))
    out.paste(image, (0, 0))
    out.paste(drawn[0], (drawn[1], drawn[2]), drawn[0])
    return out


def test_translation_covers_the_original_with_its_colors():
    image, shot, result = scene([(40, 20, "The bridge is old, so we should cross"), (40, 60, "it one at a time.")])
    drawn = overlay.compose(shot, result, "Köprü eski.", "tr")
    after = np.asarray(put(image, drawn))
    assert (after[60:100, 200:700] == BOX).all(), "özgün yazının ikinci satırından iz kalmaz"
    assert (after[20:60, 420:700] == BOX).all() and (after[20:100, 40:200] > 200).any(), "çeviri özgün yazının başladığı yerde"


def test_long_translation_wraps_and_stays_inside_the_area():
    _image, shot, result = scene([(40, 20, "Short line.")], size=(420, 90))
    drawn = overlay.compose(shot, result, "Bu çeviri özgün yazıdan epeyce uzun olduğu için birkaç satıra bölünmesi gerekiyor.", "tr")
    assert drawn[1] >= 0 and drawn[1] + drawn[0].width <= 420 and drawn[0].height > 40


def test_centered_subtitle_stays_centered():
    _image, shot, result = scene([(120, 20, "The harbor gates close at sundown and never"), (300, 60, "open before dawn.")])
    assert overlay.is_centered([OcrLine("", 120, 0, 560, 20), OcrLine("", 300, 40, 200, 20)], 800)
    assert not overlay.is_centered([OcrLine("", 40, 0, 700, 20), OcrLine("", 42, 40, 300, 20)], 800)
    result.lines[0].x, result.lines[0].w, result.lines[1].x, result.lines[1].w = 120, 560, 300, 200
    picture, dx, _dy = overlay.compose(shot, result, "Kapılar gün batımında kapanır.", "tr")
    ink = np.nonzero((np.asarray(picture)[..., :3] > 200).all(axis=2).any(axis=0))[0]
    assert abs((ink[0] + ink[-1]) / 2 + dx - 400) < 8


def test_paragraphs_keep_their_own_places():
    lines = [OcrLine("Mira", 40, 10, 60, 26), OcrLine("We should rest here for the night.", 40, 80, 400, 26)]
    blocks = overlay.blocks_for(OcrResult(lines), "Mira\nGeceyi burada geçirelim.")
    assert [(len(ls), t) for ls, t in blocks] == [(1, "Mira"), (1, "Geceyi burada geçirelim.")]
    assert len(overlay.blocks_for(OcrResult(lines), "Mira: Geceyi burada geçirelim.")) == 1, "paragraf sayısı tutmazsa tek blok"
    assert overlay.blocks_for(OcrResult([]), "x") == [] and overlay.blocks_for(OcrResult(lines), " ") == []


def test_text_color_is_replaced_when_unreadable():
    flat = np.full((20, 60, 4), 128, np.uint8)
    flat[5:9, 5:50, :3] = 150                                             # zemine çok yakın yazı rengi
    ground, ink = overlay.pick_colors(flat)
    assert overlay.contrast(ground, ink) >= overlay.CONTRAST and ink in ((255, 255, 255), (12, 12, 14))


def test_languages_that_cannot_be_drawn_fall_back_to_the_window():
    assert overlay.can_draw("tr") and overlay.can_draw("ru") and not overlay.can_draw("ar")
    _image, shot, result = scene([(40, 20, "Hello")])
    assert overlay.compose(shot, result, "مرحبا", "ar") is None


def test_layer_window_lets_clicks_through_and_hides_from_capture():
    errors = []
    layer = overlay.Overlay(on_error=errors.append, hidden=True)
    layer.show(0, Image.new("RGBA", (120, 40), (200, 0, 0, 128)), 50, 60)
    assert layer.flush() and errors == []
    user, hwnd, rect, affinity = ctypes.windll.user32, wt.HWND(layer.windows[0]), wt.RECT(), wt.DWORD()
    user.GetWindowRect(hwnd, ctypes.byref(rect))
    assert (rect.left, rect.top, rect.right, rect.bottom) == (50, 60, 170, 100)
    style = user.GetWindowLongW(hwnd, -20)
    assert style & 0x20 and style & 0x80000 and style & 0x08000000, "tıklama geçer, odak almaz"
    user.GetWindowDisplayAffinity(hwnd, ctypes.byref(affinity))
    assert not layer.private or affinity.value == ocr.WDA_EXCLUDEFROMCAPTURE
    assert not user.IsWindowVisible(hwnd)
    layer.close()
    layer._thread.join(2)
    assert not layer._thread.is_alive() and not user.IsWindow(hwnd)


class FakeLayer:
    def __init__(self, on_error=None):
        self.log, self.private = [], True

    def show(self, key, image, x, y):
        self.log.append(("show", key, x, y))

    def hide(self, key=None):
        self.log.append(("hide", key))

    def close(self):
        self.log.append(("close",))


@pytest.fixture
def live(tmp_path, monkeypatch):
    """Yazının üstünde gösteren canlı izleme; sahte pencere, izleyici, katman ve motor."""
    bridge = make_bridge(tmp_path, monkeypatch, model="gemini")
    windows = {k: FakeWindow() for k in ("select", "popup", "pin")}
    bridge.set_ocr_windows(windows, (1920, 1080), 1.0)
    monkeypatch.setattr(screen_watch, "AreaWatcher", FakeWatcher)
    monkeypatch.setattr(overlay, "Overlay", FakeLayer)
    monkeypatch.setattr(bridge, "_ocr_target", lambda rect: 7)
    asked = []
    monkeypatch.setattr(app_modern.prov, "translate_single_text", lambda text, *a, **k: (asked.append(text), (True, "TR " + text, 5))[1])
    bridge._settings["ocr_place"] = "over"
    return bridge, windows, asked


def settle(bridge):
    for _ in range(200):
        if not bridge._pin_busy:
            return
        time.sleep(0.01)
    raise AssertionError("çeviri bitmedi")


def test_overlay_mode_shows_moves_and_hides_with_the_text(live):
    bridge, windows, asked = live
    bridge._ocr_start_pin([(100, 500, 600, 120), (900, 50, 300, 60)])
    watcher, layer = bridge._pin_watcher, bridge._overlay
    assert bridge._pin_place == "over" and not windows["pin"].visible, "denetim penceresi oyunun üstünü kapatmaz"
    watcher.say(0, "Hello there.")
    settle(bridge)
    watcher.say(1, "New quest.")
    settle(bridge)
    shows = [e for e in layer.log if e[0] == "show"]
    assert [e[1] for e in shows] == [0, 1] and shows[0][2] >= 100 and shows[0][3] >= 500 and shows[1][2] >= 900
    assert payloads(windows["pin"], "OCRPIN.update")[-1]["items"] == ["TR Hello there.", "TR New quest."], "sesli okuma için gizli pencere de güncel"
    watcher.areas[0].settler.feed("Something else entirely.", 100)
    watcher.on_event("changed", 0)
    assert layer.log[-1] == ("hide", 0)
    watcher.areas[1].rect = (950, 80, 300, 60)
    watcher.on_event("moved", -1)
    assert layer.log[-1][:2] == ("show", 1) and layer.log[-1][2] >= 950, "yalnızca yazısı duran alan yeni yerinde çizilir"
    watcher.visible = False
    watcher.on_event("hidden", -1)
    assert layer.log[-1] == ("hide", None)
    watcher.on_event("visible", -1)
    assert layer.log[-1] == ("hide", None), "pencere örtülüyken çizilmez"
    watcher.visible = True
    watcher.on_event("visible", -1)
    assert layer.log[-1][:2] == ("show", 1) and asked == ["Hello there.", "New quest."]
    watcher.on_event("gone", -1)
    assert layer.log[-1] == ("close",) and bridge._pin_watcher is None


def test_error_in_overlay_mode_is_shown_in_the_window(live, monkeypatch):
    bridge, windows, _asked = live
    monkeypatch.setattr(app_modern.prov, "translate_single_text", lambda *a, **k: (False, "Kota doldu.", 0))
    bridge._ocr_start_pin([(100, 500, 600, 120)])
    bridge._pin_watcher.say(0, "Hello there.")
    settle(bridge)
    assert windows["pin"].visible and payloads(windows["pin"], "OCRPIN.update")[-1]["notice"] == "Kota doldu."


def test_error_window_closes_when_translation_works_again(live, monkeypatch):
    bridge, windows, _asked = live
    answers = [(False, "Kota doldu.", 0), (True, "Yeni satır.", 5)]
    monkeypatch.setattr(app_modern.prov, "translate_single_text", lambda *a, **k: answers.pop(0))
    bridge._ocr_start_pin([(100, 500, 600, 120)])
    for text in ("Hello there.", "A new line."):
        bridge._pin_watcher.say(0, text)
        settle(bridge)
    assert not answers and not windows["pin"].visible


def test_placing_a_hidden_window_does_not_show_it():
    """pywebview'in move / resize'ı gizli pencereyi gösteriyordu: çeviri yazının üstündeyken ortada boş siyah kutu kalıyordu."""
    user32 = ctypes.windll.user32
    user32.CreateWindowExW.restype = wt.HWND
    hwnd = user32.CreateWindowExW(0x80, "Static", "Capri test", 0x80000000, 0, 0, 10, 10, None, None, None, None)

    class Handle:
        ToInt32 = staticmethod(lambda: hwnd)
    window = type("Window", (), {"native": type("Form", (), {"Handle": Handle})})
    try:
        ocr.place_window(window, -5000, -4000, 300, 90)
        rect, scale = wt.RECT(), user32.GetDpiForWindow(wt.HWND(hwnd)) / 96
        user32.GetWindowRect(wt.HWND(hwnd), ctypes.byref(rect))
        assert not user32.IsWindowVisible(wt.HWND(hwnd))
        assert (rect.left, rect.top) == (int(-5000 * scale), int(-4000 * scale))
        assert (rect.right - rect.left, rect.bottom - rect.top) == (int(300 * scale), int(90 * scale))
    finally:
        user32.DestroyWindow(wt.HWND(hwnd))
    source = Path(app_modern.__file__).with_name("screen_translation.py").read_text(encoding="utf-8")
    assert not re.search(r"\.(move|resize)\(", source), "yardımcı pencereler yalnızca ocr.place_window ile yerleşir"


def test_place_change_applies_at_once_and_is_kept_for_that_game(live):
    bridge, windows, _asked = live
    bridge._settings["ocr_profiles"] = [{"exe": "demo.exe", "title": "Demo", "areas": [[0, 0, 1, 1]], "ignored": [], "place": "over"}]
    bridge._pin_profile = ("demo.exe", "Demo")
    bridge._ocr_start_pin([(100, 500, 600, 120)], [(110, 510, 20, 20)])
    bridge.update_settings({"ocr_place": "below"})
    assert bridge._pin_place == "below" and windows["pin"].visible and bridge._overlay is None
    assert bridge._pin_watcher.ignored == [(110, 510, 20, 20)] and bridge._settings["ocr_profiles"][0]["place"] == "below"


def test_only_the_newest_waiting_text_of_an_area_is_translated(live, monkeypatch):
    import threading
    bridge, _windows, _asked = live
    gate, asked = threading.Event(), []

    def slow(text, *a, **k):
        asked.append(text)
        gate.wait(3)
        return True, "TR " + text, 5
    monkeypatch.setattr(app_modern.prov, "translate_single_text", slow)
    bridge._ocr_start_pin([(100, 500, 600, 120)])
    watcher = bridge._pin_watcher
    for text in ("First line here.", "Second line follows.", "Third and final one."):
        watcher.say(0, text)
        time.sleep(0.05)
    gate.set()
    settle(bridge)
    assert asked == ["First line here.", "Third and final one."]
    assert [e[0] for e in bridge._overlay.log].count("show") == 1, "geçmiş yazının çevirisi yenisinin üstüne çizilmez"
