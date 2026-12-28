"""
Capri — çeviriyi oyundaki yazının üstünde gösteren katman
=========================================================
- `compose()`: okunan satırların yerine, aynı yer, boy ve renklere yakın çeviriyi çizer (PIL).
- `Overlay`  : çizimi tıklamaların içinden geçtiği, odak almayan, ekran yakalamaya görünmeyen saydam bir pencerede tutar.

Oyunun dosyasına ya da belleğine dokunulmaz; bu yalnızca oyunun üstünde duran ayrı bir penceredir.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import queue
import threading
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import ocr

FONT_DIR = Path("C:/Windows/Fonts")
_LATIN = ("seguisb.ttf", "segoeuib.ttf", "arialbd.ttf")
FONTS = {"ja": ("YuGothB.ttc", "meiryob.ttc", "msgothic.ttc"), "ko": ("malgunbd.ttf", "malgun.ttf"),
         "zh-CN": ("msyhbd.ttc", "msyh.ttc", "simsun.ttc"), "zh-TW": ("msjhbd.ttc", "msjh.ttc")}
UNDRAWABLE = ("ar", "fa", "he", "ur", "hi", "th")      # sağdan sola ya da birleşen yazı: Pillow'un düz dizgisi bozar
SPACELESS = ("ja", "zh-CN", "zh-TW")
SMALLEST, SMALLEST_RATIO = 13, 0.62                    # yazı en çok bu orana kadar küçülür
CONTRAST = 4.5                                         # okunurluk için en az karşıtlık (WCAG AA)


def font_file(target: str) -> Optional[Path]:
    if target in UNDRAWABLE:
        return None
    return next((FONT_DIR / name for name in FONTS.get(target, _LATIN) if (FONT_DIR / name).is_file()), None)


def can_draw(target: str) -> bool:
    return font_file(target) is not None


@lru_cache(maxsize=64)
def _font(path: str, size: int):
    from PIL import ImageFont
    return ImageFont.truetype(path, size)


def _luminance(color: Sequence[float]) -> float:
    r, g, b = ((c / 255 / 12.92) if c <= 10 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in color)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: Sequence[float], b: Sequence[float]) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def pick_colors(pixels) -> Tuple[Tuple[int, int, int], Tuple[int, int, int]]:
    """Yazının bulunduğu yerin (BGR pikselleri) zemin ve yazı rengi; yazı rengi okunmuyorsa beyaz ya da siyah."""
    import numpy as np
    flat = pixels.reshape(-1, pixels.shape[-1])[:, 2::-1].astype(np.float32)
    if len(flat) > 40000:
        flat = flat[:: len(flat) // 40000 + 1]
    ground = np.median(flat, axis=0)
    away = np.abs(flat - ground).sum(axis=1)
    ink = np.median(flat[away >= np.quantile(away, 0.95)], axis=0)
    if contrast(ground, ink) < CONTRAST:
        ink = max(((255, 255, 255), (12, 12, 14)), key=lambda c: contrast(ground, c))
    return tuple(int(v) for v in ground), tuple(int(v) for v in ink)


def wrap(text: str, font, limit: float, spaced: bool) -> List[str]:
    """Metni genişliğe böler; tek başına sığmayan sözcük harften bölünür."""
    out: List[str] = []
    for part in text.split("\n"):
        line = ""
        for unit in (part.split() if spaced else list(part)):
            trial = f"{line} {unit}" if spaced and line else line + unit
            if font.getlength(trial) <= limit:
                line = trial
                continue
            if line:
                out.append(line)
            while len(unit) > 1 and font.getlength(unit) > limit:
                cut = next((n for n in range(len(unit) - 1, 1, -1) if font.getlength(unit[:n]) <= limit), 1)
                out.append(unit[:cut])
                unit = unit[cut:]
            line = unit
        out.append(line)
    return [line for line in out if line.strip()] or [""]


def blocks_for(result: "ocr.OcrResult", translation: str) -> List[Tuple[List["ocr.OcrLine"], str]]:
    """Paragraf sayısı tutuyorsa her paragraf kendi yerine, tutmuyorsa hepsi tek blok."""
    groups = [g for g in result.groups() if any(line.text.strip() for line in g)]
    parts = [p.strip() for p in translation.split("\n") if p.strip()]
    if len(groups) == len(parts):
        return list(zip(groups, parts))
    return [([line for g in groups for line in g], "\n".join(parts))] if groups and parts else []


def is_centered(lines: Sequence["ocr.OcrLine"], width: int) -> bool:
    """Ortalanmış yazı mı: satırların ortası aynı hizada, başları değil. Tek satırda alanın ortasında olması aranır."""
    middles, starts = [line.x + line.w / 2 for line in lines], [line.x for line in lines]
    if len(lines) > 1 and max(starts) - min(starts) > 0.03 * width:
        return max(middles) - min(middles) < 0.03 * width
    return len(lines) == 1 and starts[0] > 0.06 * width and abs(middles[0] - width / 2) < 0.04 * width


def compose(shot: "ocr.Shot", result: "ocr.OcrResult", translation: str, target: str):
    """
    Çevirinin çizimi ve alanın sol üst köşesine göre yeri: (RGBA resim, dx, dy); çizilemezse None. Uzun çeviri önce sağa,
    sonra aşağıya doğru yer açar, yetmezse küçülür. Yazının altı zeminin rengiyle kapanır, özgün yazı görünmez.
    """
    import numpy as np
    from PIL import Image, ImageDraw
    path = font_file(target)
    blocks = blocks_for(result, translation)
    if path is None or not blocks:
        return None
    pixels = np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)
    spaced = target not in SPACELESS
    extra = max(80, shot.height // 2)                  # son blok alanın altına taşabilir
    canvas = Image.new("RGBA", (shot.width, shot.height + extra), (0, 0, 0, 0))
    pen = ImageDraw.Draw(canvas)
    tops = [min(line.y for line in lines) for lines, _t in blocks]
    for i, (lines, text) in enumerate(blocks):
        x0, y0 = min(line.x for line in lines), tops[i]
        x1, y1 = max(line.x + line.w for line in lines), max(line.y + line.h for line in lines)
        heights = sorted(line.h for line in lines)
        height = heights[len(heights) // 2]
        ys = sorted(line.y for line in lines)
        pitches = sorted(b - a for a, b in zip(ys, ys[1:]) if b - a > 0.6 * height)
        largest = max(SMALLEST, round(min([0.86 * height] + ([0.88 * pitches[len(pitches) // 2]] if pitches else []))))
        pad = max(4, round(height * 0.25))
        centered = is_centered(lines, shot.width)
        limit = shot.width - 2 * pad if centered else max(x1 - x0, shot.width - pad - x0)
        floor = min([t for t in tops if t > y0 + 1], default=canvas.height) - 2 * pad
        for size in range(largest, max(SMALLEST, round(largest * SMALLEST_RATIO)) - 1, -1):
            font = _font(str(path), size)
            rows, step = wrap(text, font, limit, spaced), round(size * 1.28)
            if y0 + len(rows) * step <= floor:
                break
        width = max(font.getlength(row) for row in rows)
        left = (x0 + x1 - width) / 2 if centered else x0
        left = min(max(left, pad), max(pad, shot.width - pad - width))
        top = max(0.0, y0 + min(0.0, (y1 - y0 - len(rows) * step) / 2))
        part = pixels[max(0, int(y0)):int(y1) + 1, max(0, int(x0)):int(x1) + 1]
        if not part.size:
            continue
        ground, ink = pick_colors(part)
        box = (min(x0, left) - pad, min(y0, top) - pad / 2, max(x1, left + width) + pad, max(y1, top + len(rows) * step) + pad / 2)
        pen.rounded_rectangle(tuple(round(v) for v in box), round(pad * 0.8), fill=(*ground, 255))
        for n, row in enumerate(rows):
            x = left + (width - font.getlength(row)) / 2 if centered else left
            pen.text((round(x), round(top + n * step + step / 2)), row, font=font, fill=(*ink, 255), anchor="lm")
    bounds = canvas.getbbox()
    return (canvas.crop(bounds), bounds[0], bounds[1]) if bounds else None


# ═══════════════════════════════════════════════════════════════════════════════
# Saydam pencere
# ═══════════════════════════════════════════════════════════════════════════════

_STYLE = 0x80000 | 0x20 | 0x08000000 | 0x80 | 0x8      # LAYERED | TRANSPARENT | NOACTIVATE | TOOLWINDOW | TOPMOST
_WM_WAKE = 0x8001


class _Blend(ctypes.Structure):
    _fields_ = [("op", ctypes.c_byte), ("flags", ctypes.c_byte), ("alpha", ctypes.c_ubyte), ("format", ctypes.c_byte)]


def _premultiplied(image) -> bytes:
    import numpy as np
    px = np.asarray(image.convert("RGBA"), np.uint16)
    alpha = px[..., 3:4]
    return np.concatenate([(px[..., 2::-1] * alpha + 127) // 255, alpha], axis=2).astype(np.uint8).tobytes()


class Overlay:
    """
    Her anahtar (izlenen alan) için bir pencere. Pencereler kendi iş parçacığında yaşar, çağrılar sıraya konur.
    `hidden=True` (testler): pencereler kurulur ve çizilir ama hiçbir zaman gösterilmez.
    """

    def __init__(self, on_error: Callable[[str], None] = lambda message: None, hidden: bool = False):
        self.on_error, self.hidden = on_error, hidden
        self.windows: Dict[int, int] = {}
        self.private = True                           # ekran yakalamaya görünmüyor (Windows 10 2004 ve üstü)
        self._jobs: "queue.Queue[Optional[Callable[[], None]]]" = queue.Queue()
        self._thread_id = 0
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="ocr-overlay")
        self._thread.start()
        self._ready.wait(3)

    def show(self, key: int, image, x: int, y: int) -> None:
        self._post(lambda: self._draw(key, image, x, y))

    def hide(self, key: Optional[int] = None) -> None:
        def job() -> None:
            for name, hwnd in self.windows.items():
                if key is None or key == name:
                    self._u.ShowWindow(wt.HWND(hwnd), 0)
        self._post(job)

    def close(self) -> None:
        self._post(None)

    def flush(self, timeout: float = 2.0) -> bool:
        """Sıradaki işler bitene kadar bekler (testler için)."""
        done = threading.Event()
        self._post(done.set)
        return done.wait(timeout)

    def _post(self, job: Optional[Callable[[], None]]) -> None:
        self._jobs.put(job)
        if self._thread_id:
            ctypes.windll.user32.PostThreadMessageW(self._thread_id, _WM_WAKE, 0, 0)

    def _window(self, key: int) -> int:
        hwnd = self.windows.get(key)
        if hwnd:
            return hwnd
        self._u.CreateWindowExW.restype = wt.HWND
        hwnd = self._u.CreateWindowExW(_STYLE, "Static", "Capri OCR Katman", 0x80000000, 0, 0, 1, 1, None, None, None, None)
        if not hwnd:
            raise OSError("katman penceresi açılamadı")
        if not self._u.SetWindowDisplayAffinity(wt.HWND(hwnd), ocr.WDA_EXCLUDEFROMCAPTURE):
            self.private = False
        self.windows[key] = hwnd
        return hwnd

    def _draw(self, key: int, image, x: int, y: int) -> None:
        g, hwnd = ctypes.windll.gdi32, wt.HWND(self._window(key))
        for name in ("CreateCompatibleDC", "CreateDIBSection", "SelectObject"):
            getattr(g, name).restype = ctypes.c_void_p
        width, height = image.size
        header = (ctypes.c_uint32 * 10)(40, width, (-height) & 0xFFFFFFFF, 1 | (32 << 16), 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        dc = ctypes.c_void_p(g.CreateCompatibleDC(None))
        bitmap = ctypes.c_void_p(g.CreateDIBSection(dc, header, 0, ctypes.byref(bits), None, 0))
        try:
            if not bitmap or not bits:
                raise OSError("katman resmi oluşturulamadı")
            ctypes.memmove(bits, _premultiplied(image), width * height * 4)
            old = ctypes.c_void_p(g.SelectObject(dc, bitmap))
            place, size, origin = wt.POINT(x, y), wt.SIZE(width, height), wt.POINT(0, 0)
            ok = self._u.UpdateLayeredWindow(hwnd, None, ctypes.byref(place), ctypes.byref(size), dc, ctypes.byref(origin),
                                             0, ctypes.byref(_Blend(0, 0, 255, 1)), 2)
            g.SelectObject(dc, old)
            if not ok:
                raise OSError("katman çizilemedi")
        finally:
            g.DeleteObject(bitmap)
            g.DeleteDC(dc)
        if not self.hidden:                           # TOPMOST; boyut, yer ve odak değişmez, pencere görünür olur
            self._u.SetWindowPos(hwnd, wt.HWND(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x40)

    def _loop(self) -> None:
        self._u = ctypes.windll.user32
        self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
        message = wt.MSG()
        self._u.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)            # ileti kuyruğu kurulsun
        try:
            self._window(0)                           # ekran yakalamadan gizlenebildiği baştan bilinsin
        except OSError as exc:
            self.private = False
            self.on_error(str(exc))
        self._ready.set()
        while True:
            while True:
                try:
                    job = self._jobs.get_nowait()
                except queue.Empty:
                    break
                if job is None:
                    for hwnd in self.windows.values():
                        self._u.DestroyWindow(wt.HWND(hwnd))
                    self.windows.clear()
                    return
                try:
                    job()
                except Exception as exc:
                    self.on_error(str(exc))
            if self._u.GetMessageW(ctypes.byref(message), None, 0, 0) <= 0:
                return
            self._u.DispatchMessageW(ctypes.byref(message))
