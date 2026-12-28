"""Canlı ekran çevirisinin izleme döngüsü: akan yazının bitmesini bekleme, çoklu alan, yok sayılan yer, oyun penceresi."""
import numpy as np
import pytest

import ocr
import screen_watch
from screen_watch import AreaWatcher, TextSettler, blank_out, has_grown, nearly_same
from test_ocr import ocr_ok, text_shot
from test_ocr_follow import FakeWindows

LINE = "Wait, did you hear that? Something is moving under the floorboards."


def feed(settler, readings, step=0.35, start=0.0):
    """(okunan yazı…) → [(sıra, olay)]; her okuma `step` saniye arayla."""
    out = []
    for i, text in enumerate(readings):
        event = settler.feed(text, start + i * step)
        if event:
            out.append((i, event))
    return out


def test_streaming_sentence_is_reported_once_when_it_ends():
    settler = TextSettler()
    typed = [LINE[:i] for i in range(3, len(LINE), 5)] + [LINE] * 8
    events = feed(settler, typed)
    assert [e for _i, e in events] == ["ready"] and settler.sent == LINE
    assert events[0][0] < len(typed) - 3, "cümle bittikten sonra bir saniyeden az beklenir"


def test_short_pause_inside_a_streaming_sentence_is_waited_out():
    settler = TextSettler()
    typed = [LINE[:i] for i in range(3, 24, 4)] + [LINE[:24]] * 2 + [LINE[:i] for i in range(26, len(LINE), 6)] + [LINE] * 6
    assert [e for _i, e in feed(settler, typed)] == ["ready"] and settler.sent == LINE, "soru işaretindeki kısa durak cümleyi bölmez"


def test_text_that_appears_at_once_is_reported_quickly_and_only_once():
    settler = TextSettler()
    assert feed(settler, ["The door is locked."] * 10) == [(1, "ready")]
    assert feed(settler, ["Try the window."] * 3, start=5) == [(0, "changed"), (1, "ready")]


def test_same_text_returning_is_shown_again_without_a_new_request():
    settler = TextSettler()
    events = feed(settler, ["Hello there."] * 2 + [""] * 2 + ["Hello there."] * 3)
    assert events == [(1, "ready"), (2, "empty"), (4, "back")]


def test_reading_flicker_does_not_restart_or_resend():
    settler = TextSettler()
    good, bad = "I never thought we would make it this far.", "I never thought vve would make it this far."
    assert nearly_same(good, bad)
    assert feed(settler, [good, good] + [bad, good, bad, bad, good] * 6) == [(1, "ready")]


def test_a_real_one_word_change_is_still_reported():
    settler = TextSettler()
    events = feed(settler, ["You received a Potion of Greater Health."] * 2 + ["You received a Lotion of Greater Health."] * 8)
    assert [e for _i, e in events] == ["ready", "ready"], "kalıcı değişiklik bir süre sonra bildirilir"
    settler = TextSettler()
    assert [e for _i, e in feed(settler, ["You have 3 coins."] * 2 + ["You have 5 coins."] * 3)] == ["ready", "changed", "ready"]


def test_text_that_never_settles_is_reported_eventually():
    settler = TextSettler()
    events = feed(settler, [f"credits line {'x' * (i % 7 + 2)} {'abcdefghij'[i % 10] * 9}" for i in range(60)])
    assert "ready" in [e for _i, e in events]


def test_similarity_rules():
    assert not nearly_same("I will go", "I will not go") and not nearly_same("", "abc")
    assert nearly_same("If you go", "lf you go") and nearly_same("この橋は古いから", "この橋は吉いから")
    assert has_grown("The har", "The harbor") and has_grown("The harb", "The hanbor gates"), "yarım kalan son harf yanlış okunabilir"
    assert not has_grown("Hello", "Hi") and not has_grown("", "Hello")


# ── İzleyici ─────────────────────────────────────────────────────────────────
class Screen:
    """Sahte ekran: her adımda istenen kareleri verir, okuma yerine karenin yazısını döndürür."""

    def __init__(self, monkeypatch, frames):
        self.frames, self.step, self.reads = frames, 0, []
        monkeypatch.setattr(ocr, "capture", lambda *rect: self.frames[min(self.step, len(self.frames) - 1)](rect))

    def run(self, watcher, steps, interval=0.35):
        for _ in range(steps):
            watcher.tick(self.step * interval)
            self.step += 1


def frame(text, noise=0):
    """Yazısı `text` olan küçük kare; `noise` zemini değiştirir (yazı aynı kalır)."""
    px = np.full((40, 80, 4), 30, np.uint8)
    px[:, : 1 + sum(map(ord, text)) % 60] = 200
    px[20:, :] = (noise * 37) % 200
    return ocr.Shot(px.tobytes(), 80, 40)


def watch(monkeypatch, frames, rects=((0, 0, 80, 40),), **kw):
    screen, events, reads = Screen(monkeypatch, frames), [], []

    def read(shot):
        reads.append(shot)
        text = next(t for t, s in made if s.bgra == shot.bgra)
        return ocr.OcrResult([ocr.OcrLine(text, 0, 0, 10, 10)] if text else [], 1.0, "tr")
    made = kw.pop("made")
    watcher = AreaWatcher(rects, read, lambda e, i: events.append((e, i)), api=kw.pop("api", None) or FakeWindows(empty=True),
                          own_pid=1, **kw)
    return screen, watcher, events, reads


def test_static_screen_is_read_once(monkeypatch):
    made = [("First line.", frame("First line.")), ("Second line.", frame("Second line."))]
    frames = [lambda r: made[0][1]] * 10 + [lambda r: made[1][1]] * 10
    screen, watcher, events, reads = watch(monkeypatch, frames, made=made)
    screen.run(watcher, 20)
    assert [e for e, _i in events] == ["ready", "changed", "ready"] and watcher.areas[0].settler.sent == "Second line."
    assert len(reads) == 2, "görüntü aynıyken yeniden okunmaz"


def test_moving_background_is_read_less_often_and_sent_once(monkeypatch):
    made = [("Same text.", frame("Same text.", n)) for n in range(24)]
    screen, watcher, events, reads = watch(monkeypatch, [lambda r, s=s: s for _t, s in made], made=made)
    screen.run(watcher, 24)
    assert events == [("ready", 0)] and len(reads) <= 9, len(reads)


def test_two_areas_are_followed_separately(monkeypatch):
    left, right, other = frame("Left."), frame("Right."), frame("Changed.")
    frames = [lambda r: left if r[0] == 0 else right] * 6 + [lambda r: left if r[0] == 0 else other] * 6
    screen, watcher, events, _reads = watch(monkeypatch, frames, rects=((0, 0, 80, 40), (200, 0, 80, 40)),
                                            made=[("Left.", left), ("Right.", right), ("Changed.", other)])
    screen.run(watcher, 12)
    assert events == [("ready", 0), ("ready", 1), ("changed", 1), ("ready", 1)]


def test_window_is_drawn_once_for_all_areas(monkeypatch):
    calls = []
    monkeypatch.setattr(ocr, "capture_window", lambda hwnd, area: calls.append((hwnd, area)) or
                        ocr.Shot(bytes(area[2] * area[3] * 4), area[2], area[3], area[0], area[1]))
    monkeypatch.setattr(ocr, "capture", lambda *a: pytest.fail("pencere okunurken ekran yakalanmaz"))
    watcher = AreaWatcher([(150, 250, 200, 60), (400, 500, 100, 40)], None, lambda *a: None, api=FakeWindows(), own_pid=1, hwnd=7)
    shots = watcher._grab()
    assert calls == [(7, (150, 250, 350, 290))]
    assert [(s.left, s.top, s.width, s.height) for s in shots] == [(150, 250, 200, 60), (400, 500, 100, 40)]


def test_ignored_place_is_neither_read_nor_counted_as_change():
    px = np.full((40, 100, 4), 50, np.uint8)
    a, b = px.copy(), px.copy()
    a[12:20, 62:78], b[12:20, 62:78] = 255, 120                       # saat gibi değişen yer
    shots = [ocr.Shot(p.tobytes(), 100, 40, 500, 300) for p in (a, b)]
    assert ocr.signature_diff(shots[0].signature(), shots[1].signature()) > 0.02
    cleaned = [blank_out(s, [(560, 310, 25, 15), (0, 0, 10, 10)]) for s in shots]
    assert cleaned[0].bgra == cleaned[1].bgra == px.tobytes() and (cleaned[0].left, cleaned[0].top) == (500, 300)
    assert blank_out(shots[0], [(0, 0, 10, 10)]) is shots[0], "alanla kesişmeyen yer için kopya çıkarılmaz"


def test_areas_follow_the_window_and_wait_while_it_is_covered_or_closed(monkeypatch):
    api, still = FakeWindows(), frame("Text.")
    screen, watcher, events, reads = watch(monkeypatch, [lambda r: still], rects=((300, 500, 80, 40), (300, 600, 80, 40)),
                                           ignored=[(310, 505, 10, 10)], made=[("Text.", still)], api=api)
    monkeypatch.setattr(screen_watch, "blank_out", lambda shot, ignored: shot)
    screen.run(watcher, 3)
    assert events == [("ready", 0), ("ready", 1)]
    api.move(7, 30, 10)
    screen.run(watcher, 4)
    assert ("moved", -1) in events and watcher.areas[1].rect == (330, 610, 80, 40) and watcher.ignored == [(340, 515, 10, 10)]
    assert events.count(("ready", 0)) == 1, "taşınan pencerede aynı yazı yeniden çevrilmez"
    api.windows[8] = {"rect": [0, 0, 2000, 1500], "pid": 555, "min": False, "alive": True}
    api.front = 8                                                    # başka bir program oyunun üstünde
    count = len(reads)
    screen.run(watcher, 5)
    assert events[-1] == ("hidden", -1) and len(reads) == count, "örtülüyken başka programın yazısı okunmaz"
    api.windows[8]["rect"] = [3000, 0, 4000, 900]                    # öteki ekranda: oyun görünüyor
    screen.run(watcher, 1)
    assert events[-1] == ("visible", -1)
    api.windows[7]["min"] = True
    screen.run(watcher, 1)
    assert events[-1] == ("hidden", -1)
    api.windows[7]["alive"] = False
    screen.run(watcher, 1)
    assert events[-1] == ("gone", -1) and not watcher.running


@pytest.mark.skipif(not ocr_ok, reason="Windows OCR yok")
def test_streaming_sentence_makes_one_request_with_real_ocr(monkeypatch):
    first, second = "The bridge is old, so we should", "cross it one at a time."
    full = len(first) + len(second)
    typed = []
    for n in list(range(4, full, 4)) + [full] * 8:
        typed.append(text_shot([(30, first[:n]), (76, second[: max(0, n - len(first))])], size=(760, 150), font_size=30))
    monkeypatch.setattr(ocr, "capture", lambda *r: typed[min(step, len(typed) - 1)])
    sent, step = [], 0
    watcher = AreaWatcher([(0, 0, 760, 150)], lambda shot: ocr.OCR.recognize(shot, "en"),
                          lambda e, i: e == "ready" and sent.append(watcher.areas[i].settler.sent), api=FakeWindows(empty=True), own_pid=1)
    for step in range(len(typed)):
        watcher.tick(step * 0.35)
    assert len(sent) == 1 and "bridge" in sent[0] and sent[0].rstrip().endswith("time."), sent
