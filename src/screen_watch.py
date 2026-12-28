"""
Capri — canlı ekran çevirisinin izleme döngüsü
==============================================
- `TextSettler`: okunan yazıyı izler, harf harf yazılıyorsa bitmesini bekler; akan bir cümle tek kez bildirilir.
- `AreaWatcher`: bir ya da birkaç alanı aynı döngüde yakalar, yalnız görüntüsü değişeni okutur, oyun penceresini izler.

Yakalama ve pencere sorguları ocr.py'dedir. Buradaki sınıflar arayüzü bilmez; olayları `on_event` ile bildirir.
"""
from __future__ import annotations

import difflib
import os
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

import ocr

Rect = Tuple[int, int, int, int]                      # x, y, genişlik, yükseklik (ekran pikseli)

CHANGE_THRESHOLD = 0.02                               # değişen piksel yüzdesi: altı "aynı görüntü"
MAX_SKIPPED_FRAMES = 3                                # zemin hep hareketliyse en çok bu kadar kare okumadan geçilir
MAX_AREAS, MAX_IGNORED = 4, 6

# Bir yazının "bitti" sayılması için değişmeden kalması gereken süre (saniye)
QUIET = 0.3                                           # bir anda beliren yazı
STREAMING = 0.9                                       # harf harf yazılan ve cümle sonu işaretiyle biten yazı
STREAMING_OPEN = 1.4                                  # harf harf yazılan, cümlesi açık kalmış yazı
FLICKER = 1.5                                         # bildirilenin neredeyse aynısı: büyük olasılıkla okuma titremesi
LONGEST = 10.0                                        # hiç durulmayan yazı (kayan jenerik) en geç bu sürede bildirilir

_TOKEN = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7a3]|[^\W_]+")
_END = re.compile(r"[.!?…。！？♪～~][\"'”’»」』)\]]*$")
_CONFUSED = str.maketrans({"ı": "i", "İ": "i", "I": "i", "l": "i", "|": "i", "1": "i", "0": "o", "O": "o"})


def nearly_same(a: str, b: str) -> bool:
    """İki okuma aynı yazının titremesi olabilir mi: sözcük sayısı ve sayılar aynı, en çok beşte biri birkaç harf farklı."""
    if a == b:
        return True
    if re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return False
    # Tek harflik parçalar çoğunlukla zeminden gelen gürültüdür
    first, second = ([t for t in _TOKEN.findall(s) if len(t) > 1 or not t.isascii()] for s in (a, b))
    if len(first) != len(second) or not first:
        return False
    odd = [(x, y) for x, y in zip(first, second) if x.translate(_CONFUSED).casefold() != y.translate(_CONFUSED).casefold()]
    if len(odd) > len(first) / 5:
        return False
    return all(difflib.SequenceMatcher(None, x, y).ratio() >= 0.4 or len(x) == len(y) == 1 for x, y in odd)      # tek harf: Çince, Japonca


def has_grown(old: str, new: str) -> bool:
    """Yeni okuma eskisinin devamı mı (daktilo efekti): baştaki kısım aynı, yazı uzamış."""
    if not old or len(new) <= len(old):
        return False
    same = next((i for i, (x, y) in enumerate(zip(old, new)) if x != y), len(old))
    return same >= max(1, 0.8 * len(old) - 1)


class TextSettler:
    """
    Bir alanın art arda okumalarından bildirilecek anı seçer. `feed()` şunlardan birini döndürür:
    "changed" (bildirilenden başka bir yazı başladı), "ready" (yazı bitti, `sent` çevrilecek), "empty" (yazı kalktı),
    "back" (bildirilen yazı yeniden göründü) ya da "".
    """

    def __init__(self) -> None:
        self.sent = ""                                # son bildirilen yazı
        self.waiting = False                          # henüz bildirilmemiş bir yazı izleniyor
        self._text = ""
        self._shown = False
        self._since = self._first = 0.0
        self._typed = 0                               # bu alanda harf harf yazıldı: sonraki birkaç yazı da beklenir

    @property
    def shown(self) -> bool:
        """Bildirilen yazı şu an ekranda mı."""
        return self._shown

    def _quiet_time(self) -> float:
        if self._shown:                               # "changed" gönderilmedi: bildirilenin neredeyse aynısı
            return FLICKER
        if self._typed:
            return STREAMING if _END.search(self._text) else STREAMING_OPEN
        return QUIET

    def feed(self, text: str, now: float) -> str:
        if not text or text == self.sent:
            self.waiting, self._text = False, text
            was, self._shown = self._shown, bool(text)
            return "" if was == self._shown else "back" if text else "empty"
        event = ""
        if not self.waiting:
            self.waiting, self._first, self._since = True, now, now
        elif text != self._text:
            grown = has_grown(self._text, text)
            if grown:
                self._typed = 4
            if grown or self._shown or not nearly_same(self._text, text):
                self._since = now
        self._text = text
        if self._shown and not nearly_same(self.sent, text):
            self._shown, event = False, "changed"
        if now - self._since >= self._quiet_time() or (not self._shown and now - self._first >= LONGEST):
            self.sent, self.waiting, self._shown = text, False, True
            self._typed = max(0, self._typed - 1)
            return "ready"
        return event


@dataclass
class Area:
    """İzlenen bir alan ve son okuması."""
    rect: Rect
    settler: TextSettler = field(default_factory=TextSettler)
    shot: Optional[ocr.Shot] = None                   # son okunan görüntü (çeviriyi üstüne çizerken renkler buradan)
    result: Optional[ocr.OcrResult] = None
    read_signature: Optional[bytes] = None
    seen_signature: Optional[bytes] = None
    skipped: int = 0

    def forget_image(self) -> None:
        self.read_signature = self.seen_signature = None
        self.skipped = 0


def blank_out(shot: ocr.Shot, ignored: Sequence[Rect]) -> ocr.Shot:
    """Yok sayılacak yerleri kenarlarının ortanca rengiyle boyar: ne okunur ne de değişiklik sayılır."""
    import numpy as np
    pixels = None
    for x, y, w, h in ignored:
        x0, y0 = max(0, x - shot.left), max(0, y - shot.top)
        x1, y1 = min(shot.width, x + w - shot.left), min(shot.height, y + h - shot.top)
        if x1 <= x0 or y1 <= y0:
            continue
        if pixels is None:
            pixels = np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4).copy()
        part = pixels[y0:y1, x0:x1]
        pixels[y0:y1, x0:x1] = np.median(np.concatenate([part[0], part[-1], part[:, 0], part[:, -1]]), axis=0)
    return shot if pixels is None else ocr.Shot(pixels.tobytes(), shot.width, shot.height, shot.left, shot.top)


class AreaWatcher:
    """
    Alanları düzenli aralıkla yakalar. `on_event(ad, alan sırası)`:
    "ready" / "changed" / "empty" / "back" (bkz. TextSettler), "moved" (alanlar pencereyle kaydı), "hidden" / "visible"
    (oyun penceresi küçültüldü ya da başka bir programın altında kaldı), "gone" (oyun kapandı, izleme biter) ve
    "error:<ileti>". Pencere olaylarında sıra -1'dir.
    """

    def __init__(self, rects: Sequence[Rect], read: Callable[[ocr.Shot], ocr.OcrResult],
                 on_event: Callable[[str, int], None], ignored: Sequence[Rect] = (), interval: float = 0.35,
                 hwnd: Optional[int] = None, api: Optional[object] = None, own_pid: Optional[int] = None):
        self.areas = [Area(tuple(r)) for r in rects]
        self.ignored: List[Rect] = [tuple(r) for r in ignored]
        self.read, self.on_event = read, on_event
        self.interval = max(0.15, interval)
        self.hwnd = hwnd                              # verilirse alanlar bu pencerenin kendi görüntüsünden kırpılır
        self.paused = False
        self.visible = True
        self._api = api or ocr.Win32Windows()
        first = ocr.WindowAnchor(self.areas[0].rect, api=self._api, own_pid=own_pid, hwnd=hwnd)
        self._anchors = [first] + [ocr.WindowAnchor(r, api=self._api, own_pid=own_pid, hwnd=first.hwnd)
                                   for r in [a.rect for a in self.areas[1:]] + self.ignored]
        self._own_pid = own_pid if own_pid is not None else os.getpid()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="ocr-watch")

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return self._thread.is_alive() and not self._stop.is_set()

    @property
    def window(self) -> Optional[int]:
        """Alanların bağlı olduğu oyun penceresi (yoksa None)."""
        return self._anchors[0].hwnd

    def _covered(self) -> bool:
        """Öndeki pencere başka bir programın ve alanların üstüne geliyor (Capri'nin kendi pencereleri sayılmaz)."""
        front, game = self._api.foreground(), self.window
        if not front or not game or front == game or self._api.pid(front) in (self._own_pid, self._api.pid(game)):
            return False
        left, top, right, bottom = self._api.rect(front)
        return any(x < right and left < x + w and y < bottom and top < y + h for x, y, w, h in (a.rect for a in self.areas))

    def _follow(self) -> bool:
        """Alanları pencereyle taşır; şu an okunacak bir şey yoksa False."""
        rects = [a.rect for a in self.areas] + self.ignored
        placed = [anchor.current(rect) for anchor, rect in zip(self._anchors, rects)]
        state = placed[0][0]
        if state == "gone":
            self.stop()
            self.on_event("gone", -1)
            return False
        minimized = state == "minimized"
        if not minimized and [r for _s, r in placed] != rects:
            for area, (_state, rect) in zip(self.areas, placed):
                area.rect = rect
                area.forget_image()
            self.ignored = [r for _s, r in placed[len(self.areas):]]
            self.on_event("moved", -1)
        visible = not minimized and not self._covered()
        if visible != self.visible:
            self.visible = visible
            self.on_event("visible" if visible else "hidden", -1)
        return visible or bool(self.hwnd and not minimized)      # örtülüyken ekrandan başka programın yazısı okunurdu

    def _grab(self) -> List[ocr.Shot]:
        """Alanların görüntüsü. Pencere bir kez çizdirilir, alanlar ondan kırpılır."""
        rects = [a.rect for a in self.areas]
        whole = None
        if self.hwnd:
            x0, y0 = min(r[0] for r in rects), min(r[1] for r in rects)
            x1, y1 = max(r[0] + r[2] for r in rects), max(r[1] + r[3] for r in rects)
            whole = ocr.capture_window(self.hwnd, (x0, y0, x1 - x0, y1 - y0))
        if whole is None:
            return [ocr.capture(*r) for r in rects]
        if len(rects) == 1:
            return [whole]
        return [whole.crop(x - whole.left, y - whole.top, x - whole.left + w, y - whole.top + h) for x, y, w, h in rects]

    def _look(self, area: Area, index: int, shot: ocr.Shot, now: float) -> None:
        signature = shot.signature()
        if ocr.signature_diff(signature, area.read_signature) > CHANGE_THRESHOLD:
            still = area.seen_signature is not None and ocr.signature_diff(signature, area.seen_signature) <= CHANGE_THRESHOLD
            area.seen_signature = signature
            if still or area.settler.waiting or area.skipped >= MAX_SKIPPED_FRAMES:
                area.result, area.shot = self.read(shot), shot
                area.read_signature, area.skipped = signature, 0
            else:
                area.skipped += 1
                return
        if area.result is not None:
            event = area.settler.feed(area.result.text.strip(), now)
            if event:
                self.on_event(event, index)

    def tick(self, now: float) -> None:
        if self._follow():
            for index, (area, shot) in enumerate(zip(self.areas, self._grab())):
                self._look(area, index, blank_out(shot, self.ignored) if self.ignored else shot, now)

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not self.paused:
                try:
                    self.tick(time.monotonic())
                except Exception as exc:
                    self.on_event(f"error:{exc}", -1)
                    self._stop.wait(1.0)
            self._stop.wait(self.interval)
