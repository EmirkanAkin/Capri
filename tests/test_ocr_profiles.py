"""Ekran çevirisinin oyun profilleri: kayıt, eşleşme, eski ayarların taşınması, kısayolla başlama."""
import ocr
import ocr_profiles
import screen_watch
from test_app import make_bridge
from test_ocr import FakeWatcher, FakeWindow

A, B = [0.1, 0.7, 0.8, 0.2], [0.2, 0.1, 0.3, 0.1]


def test_profile_is_found_by_title_then_by_program():
    settings = {}
    ocr_profiles.remember(settings, "demo.exe", "Demo Quest v1.2", [A], [B], "over")
    ocr_profiles.remember(settings, "game.exe", "First Story", [B], [], "below")
    saved = settings["ocr_profiles"]
    assert ocr_profiles.find(saved, "demo.exe", "Demo Quest v1.3")["place"] == "over", "sürüm ve FPS sayısı fark etmez"
    assert ocr_profiles.find(saved, "demo.exe", "Chapter Two")["exe"] == "demo.exe", "başlığı değişen oyun programından tanınır"
    assert ocr_profiles.find(saved, "game.exe", "First Story")["areas"] == [B]
    assert ocr_profiles.find(saved, "game.exe", "Another Story") is None, "birçok oyunun ortak program adı yetmez"
    assert ocr_profiles.find(saved, "other.exe", "Demo Quest v1.2") is None and ocr_profiles.find([], "", "") is None


def test_saving_again_replaces_and_moves_to_front():
    settings = {}
    for name in ("One", "Two", "One"):
        ocr_profiles.remember(settings, name.lower() + ".exe", name, [A], [], "below")
    assert [p["title"] for p in settings["ocr_profiles"]] == ["One", "Two"]
    for i in range(60):
        ocr_profiles.remember(settings, f"g{'x' * i}.exe", f"Game {'x' * i}", [A], [], "below")
    assert len(settings["ocr_profiles"]) == ocr_profiles.MAX_PROFILES
    assert ocr_profiles.forget(settings, "gx.exe", "Game x") is False
    assert ocr_profiles.forget(settings, f"g{'x' * 59}.exe", f"Game {'x' * 59}") is True


def test_broken_records_are_dropped_and_old_area_is_migrated():
    bad = [None, 5, {"areas": "x"}, {"areas": [["a"]]}, {"exe": "OK.exe", "title": "Fine", "areas": [A] * 9, "ignored": "?", "place": 3}]
    kept = ocr_profiles.clean(bad)
    assert len(kept) == 1 and kept[0]["exe"] == "ok.exe" and len(kept[0]["areas"]) == screen_watch.MAX_AREAS and kept[0]["place"] == "below"
    settings = {"ocr_window_title": "Demo", "ocr_window_area": A, "ocr_place": "over"}
    ocr_profiles.migrate(settings)
    assert settings["ocr_profiles"][0]["areas"] == [A] and "ocr_window_area" not in settings
    assert ocr_profiles.find(settings["ocr_profiles"], "demo.exe", "Demo")["place"] == "over", "programı bilinmeyen eski kayıt başlıkla bulunur"


def test_hotkey_starts_the_saved_areas_of_the_game_in_front(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch, model="gemini")
    windows = {k: FakeWindow() for k in ("select", "popup", "pin")}
    bridge.set_ocr_windows(windows, (1920, 1080), 1.0)
    front = {"hwnd": 42}
    for name, value in {"foreground": lambda s: front["hwnd"], "exe": lambda s, h: {42: "demo.exe", 43: "new.exe"}[h],
                        "title": lambda s, h: {42: "Demo Quest", 43: "New"}[h], "alive": lambda s, h: True,
                        "minimized": lambda s, h: False, "rect": lambda s, h: (100, 100, 1100, 600)}.items():
        monkeypatch.setattr(ocr.Win32Windows, name, value)
    monkeypatch.setattr(ocr, "list_windows", lambda *a: [{"hwnd": 42, "title": "Demo Quest", "width": 1000, "height": 500}])
    monkeypatch.setattr(screen_watch, "AreaWatcher", FakeWatcher)
    monkeypatch.setattr(ocr.OCR, "available", lambda: (True, "tr"))
    asked = []
    monkeypatch.setattr(bridge, "ocr_start", lambda mode: asked.append(mode))
    ocr_profiles.remember(bridge._settings, "demo.exe", "Demo Quest", [A], [B], "below")
    bridge._pin_hotkey()
    assert [a.rect for a in bridge._pin_watcher.areas] == [(200, 450, 800, 100)] and bridge._pin_watcher.hwnd == 42 and not asked
    assert bridge.ocr_profiles() == [{"exe": "demo.exe", "title": "Demo Quest", "areas": 1, "ignored": 1, "place": "below", "hwnd": 42}]
    bridge._pin_hotkey()
    assert bridge._pin_watcher is None, "ikinci basış kapatır"
    front["hwnd"] = 43
    bridge._pin_hotkey()
    assert asked == ["pin"], "kaydı olmayan oyunda alan seçtirir"
    assert bridge.ocr_profile_start(42) and bridge.ocr_profile_forget("demo.exe", "Demo Quest") and bridge.ocr_profiles() == []
