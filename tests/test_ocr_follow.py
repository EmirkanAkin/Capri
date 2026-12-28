"""Canlı ekran çevirisi: sabit alan, altındaki oyun penceresi taşınınca onunla birlikte kayar (izleyici: test_screen_watch)."""
import ocr


class FakeWindows:
    def __init__(self, empty=False):
        self.windows = {} if empty else {7: {"rect": [100, 100, 900, 700], "pid": 999, "min": False, "alive": True}}
        self.front = 0 if empty else 7

    def foreground(self):
        return self.front

    def window_at(self, x, y):
        for hwnd, w in self.windows.items():
            l, t, r, b = w["rect"]
            if l <= x < r and t <= y < b:
                return hwnd
        return None

    def pid(self, hwnd):
        return self.windows[hwnd]["pid"]

    def alive(self, hwnd):
        return self.windows.get(hwnd, {}).get("alive", False)

    def minimized(self, hwnd):
        return self.windows[hwnd]["min"]

    def rect(self, hwnd):
        return tuple(self.windows[hwnd]["rect"])

    def move(self, hwnd, dx, dy):
        r = self.windows[hwnd]["rect"]
        self.windows[hwnd]["rect"] = [r[0] + dx, r[1] + dy, r[2] + dx, r[3] + dy]


def test_anchor_follows_window_and_handles_minimize_and_close():
    api = FakeWindows()
    rect = (300, 500, 400, 120)
    anchor = ocr.WindowAnchor(rect, api=api, own_pid=1)
    assert anchor.current(rect) == ("ok", rect)
    api.move(7, 250, -40)
    assert anchor.current(rect) == ("ok", (550, 460, 400, 120))
    api.windows[7]["rect"] = [100, 100, 1700, 1300]          # pencere iki katına büyüdü: alan onunla ölçeklenir
    assert anchor.current(rect) == ("ok", (500, 900, 800, 240))
    api.windows[7]["min"] = True
    assert anchor.current(rect)[0] == "minimized"
    api.windows[7]["alive"] = False
    assert anchor.current(rect) == ("gone", rect)
    assert anchor.current(rect) == ("free", rect)          # kapanan pencere bırakılır


def test_anchor_ignores_own_windows_and_empty_desktop():
    api = FakeWindows()
    assert ocr.WindowAnchor((300, 500, 400, 120), api=api, own_pid=999).current((300, 500, 400, 120))[0] == "free"
    assert ocr.WindowAnchor((2000, 2000, 50, 50), api=api, own_pid=1).current((2000, 2000, 50, 50))[0] == "free"


def test_real_win32_bindings_answer_queries():
    api = ocr.Win32Windows()                                # yalnızca okuma: pencere taşımaz, odak almaz
    hwnd = api.window_at(5, 5)
    if hwnd:
        l, t, r, b = api.rect(hwnd)
        assert r >= l and b >= t and api.alive(hwnd) and api.pid(hwnd) > 0
        assert "\\" not in api.exe(hwnd) and api.exe(hwnd) == api.exe(hwnd).lower()
    assert isinstance(api.foreground(), int)
