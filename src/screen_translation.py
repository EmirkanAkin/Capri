"""
Capri — Ekran çevirisi (köprünün parçası)
=========================================
Alan seçme, oyun penceresi ve altyazı alanı, canlı izleme, kısayollar ve çeviri pencereleri. Buradaki sınıf
app_modern.CapriBridge'e katılır ve onun ayarlarını, bildirimlerini kullanır. Yardımcı dosyalar: ocr.py (yakalama, Windows
OCR, pencereler), ocr_pp.py (isteğe bağlı PP-OCR), screen_watch.py (izleme döngüsü), overlay.py (yazının üstüne çizim),
ocr_profiles.py (oyun profilleri).
"""
from __future__ import annotations

import base64
import collections
import json
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import ocr_profiles
import providers as prov
import swallowed
from engine_catalog import MODEL_LABELS, TURKISH_ONLY_MODELS


Rect = Tuple[int, int, int, int]

OCR_TITLES = {"select": "Capri OCR Seçim", "popup": "Capri OCR Sonuç", "pin": "Capri OCR Sabit"}      # yardımcı pencereler


class ScreenTranslation:
    """CapriBridge'in ekran çevirisi yöntemleri (web arayüzü ve seçim / çeviri pencereleri çağırır)."""

    def _init_screen_translation(self) -> None:
        self._ocr_win: Dict[str, Any] = {}
        self._ocr_factory: Optional[Callable[[Any], Tuple[Dict[str, Any], Tuple[int, int], float]]] = None
        self._ocr_create_lock = threading.Lock()
        self._screen_scale = 1.0
        self._screen_size = (1920, 1080)
        self._ocr_shot = None
        self._ocr_mode = "once"
        self._ocr_selecting = False
        self._ocr_pack_told = ""
        self._ocr_restore_main = False
        self._ocr_last: Tuple[List[Rect], List[Rect]] = ([], [])       # son izlenen ve yok sayılan alanlar
        self._ocr_hwnd: Optional[int] = None       # Ekran çevirisi sayfasında seçilen oyun penceresi
        self._ocr_preview: Optional[Tuple[int, Any]] = None   # alan ayarlama penceresi açıkken (pencere, görüntüsü)
        self._ocr_anchor: Dict[str, Any] = {}
        self._ocr_cache: "collections.OrderedDict[Tuple[str, str, str], str]" = collections.OrderedDict()
        self._ocr_history: "collections.deque[Dict[str, Any]]" = collections.deque(maxlen=50)   # yalnızca bellekte
        self._pin_watcher = None
        self._pin_lock = threading.Lock()
        self._pin_pending: "collections.OrderedDict[int, str]" = collections.OrderedDict()    # alan → çevrilecek yazı
        self._pin_busy = False
        self._pin_texts: Dict[int, str] = {}       # alan → gösterilen çeviri
        self._pin_place = "below"
        self._pin_profile: Optional[Tuple[str, str]] = None       # izlenen oyun (program, başlık)
        self._overlay = None
        self._overlay_drawn: Dict[int, Tuple[Any, int, int]] = {}
        self._reader_failed = False
        self._hotkeys = None

    def set_ocr_windows(self, windows: Dict[str, Any], screen_size: Tuple[int, int], scale: float) -> None:
        self._ocr_win = windows
        self._screen_size = screen_size
        self._screen_scale = scale or 1.0

    def set_ocr_factory(self, create: Callable[[Any], Tuple[Dict[str, Any], Tuple[int, int], float]]) -> None:
        self._ocr_factory = create

    def _ocr_ready(self) -> bool:
        """Yardımcı pencereler yoksa oluşturur. Üç gizli pencere ~125 MB tutar: ekran çevirisini hiç kullanmayan biri için
        açılışta değil, sayfası açılınca ya da kısayola ilk basılınca hazırlanır."""
        with self._ocr_create_lock:
            if not self._ocr_win and self._ocr_factory:
                create, self._ocr_factory = self._ocr_factory, None
                try:
                    self.set_ocr_windows(*create(self))
                    self._prepare_ocr_windows()
                except Exception as exc:
                    self._log(f"Ekran çevirisi pencereleri oluşturulamadı: {exc}")
        return bool(self._ocr_win)

    def _prepare_ocr_windows(self) -> None:
        """Pencereler ekran yakalamada görünmesin (kendi yazımızı okumayalım)."""
        from ocr import prepare_overlay_window
        waiting = dict(OCR_TITLES)
        for _ in range(40):
            waiting = {key: title for key, title in waiting.items() if not prepare_overlay_window(title, rounded=key != "select")}
            if not waiting:
                return
            time.sleep(0.15)

    def ocr_prepare(self) -> bool:
        """Ekran çevirisi sayfası açıldı: kısayola basılınca beklenmesin diye pencereler arka planda hazırlanır."""
        threading.Thread(target=self._ocr_ready, daemon=True, name="ocr-windows").start()
        return True

    def _ocr_wanted(self) -> bool:
        return bool(self._settings.get("ocr_used") or self._settings.get("ocr_profiles") or self._settings.get("ocr_window_title"))

    def _ocr_model(self) -> str:
        return self._settings.get("ocr_model") or self._settings["model"]

    # ── Okuyucu ──────────────────────────────────────────────────────────────
    def _pp_active(self) -> bool:
        """Yazıyı PP-OCR mı okuyor: indirilmiş, seçili ve oyunun dilini tanıyor."""
        import ocr_pp
        return (self._settings.get("ocr_reader") != "windows" and not self._reader_failed
                and ocr_pp.supports(self._settings["source"]) and ocr_pp.ready())

    def _read_screen(self, shot):
        from ocr import OCR
        if self._pp_active():
            import ocr_pp
            try:
                return ocr_pp.reader().recognize(shot, self._settings["source"])
            except Exception as exc:
                self._reader_failed = True             # bu oturumda Windows'un OCR'ıyla sürer
                self._log(f"PP-OCR çalışmadı, Windows OCR kullanılıyor: {exc}")
        return OCR.recognize(shot, self._settings["source"])

    def _ocr_available(self) -> Tuple[bool, str]:
        from ocr import OCR
        return (True, "") if self._pp_active() else OCR.available()

    def install_ocr_reader(self, from_popup: bool = False) -> bool:
        """PP-OCR'ı (ONNX Runtime + model) onayla indirir. `from_popup`: sonuç penceresindeki düğmeye basıldı (boyutu üstünde
        yazar, onay odur); bitince aynı alan yeni okuyucuyla yeniden okunur."""
        import ocr_pp

        def task() -> None:
            try:
                install()
            finally:
                if from_popup:
                    self._popup_reread()

        def install() -> None:
            if not ocr_pp.ready():
                if not from_popup and not self._ask("PP-OCR'ı indir", f"Açık kaynaklı PP-OCR yazı okuyucusu huggingface.co ve pypi.org'dan "
                                 f"indirilecek (≈{ocr_pp.DOWNLOAD_MB} MB, bir kez). Bilgisayarında çalışır, ekran görüntün "
                                 "dışarı gönderilmez. Devam edilsin mi?"):
                    return
                self._status("PP-OCR indiriliyor…")
                ocr_pp.install(log=self._log, progress=self._progress)
            self._reader_failed = False
            self._settings["ocr_reader"] = "pp"
            self._save_settings()
            self._notify("PP-OCR hazır", "Ekran çevirisi yazıyı artık onunla okuyor.", "ok", "scan")
            self._ui.emit("ocr", self.ocr_status())

        return self._run_task("PP-OCR kurulumu", task)

    def _popup_reread(self) -> None:
        """Sonuç penceresi hâlâ açıksa gösterdiği alanı yeniden okur."""
        rect, shot = self._ocr_anchor.get("popup"), self._ocr_shot
        if rect and shot:
            x, y = rect[0] - shot.left, rect[1] - shot.top
            self._ocr_once(shot.crop(x, y, x + rect[2], y + rect[3]), rect)

    def _reader_advice(self) -> int:
        """Oyunun dilini başka bir dilin Windows paketi okuyorsa ve PP-OCR bunu düzeltecekse indirme boyutu (MB), yoksa 0."""
        import ocr_pp
        try:
            useful = self._settings.get("ocr_reader") != "windows" and not ocr_pp.ready() and self._missing_ocr_pack().get("pp")
        except Exception:
            swallowed.note("Yazı okuyucu önerisi")
            useful = False
        return ocr_pp.DOWNLOAD_MB if useful else 0

    def remove_ocr_reader(self) -> bool:
        import ocr_pp
        self.ocr_pin_stop(silent=True)
        ocr_pp.remove()
        self._ui.emit("ocr", self.ocr_status())
        return True

    def _missing_ocr_pack(self) -> Dict[str, Any]:
        """Oyunun dilini okuyacak Windows OCR paketi yoksa {"level", "language", "pp"}; yazı okunabiliyorsa {}.
        `pp`: bu dili PP-OCR da okur (dil paketi yerine indirilebilir)."""
        import ocr_pp
        from languages import SUPPORTED_LANGUAGES
        from ocr import OCR, missing_pack
        source = self._settings["source"]
        level = "" if self._pp_active() else missing_pack(source, OCR.languages())
        found = SUPPORTED_LANGUAGES.get(source)
        return {"level": level, "language": found.name_native if found else source, "pp": ocr_pp.supports(source)} if level else {}

    def open_language_settings(self) -> bool:
        """Windows'un dil ayarlarını açar (OCR paketi, dil eklenince birlikte yüklenir)."""
        os.startfile("ms-settings:regionlanguage")  # type: ignore[attr-defined]
        return True

    def ocr_status(self) -> Dict[str, Any]:
        import ocr_pp
        pack: Dict[str, Any] = {}
        reader: Dict[str, Any] = {}
        try:
            reader = {"ready": ocr_pp.ready(), "active": self._pp_active(), "mb": ocr_pp.DOWNLOAD_MB,
                      "supported": ocr_pp.supports(self._settings["source"])}
            ok, msg = self._ocr_available()
            pack = self._missing_ocr_pack() if ok else {}
        except Exception as exc:
            ok, msg = False, str(exc)
        return {
            "missing_pack": pack, "reader": reader,
            "available": ok, "languages": msg if ok else "", "error": "" if ok else msg,
            "hotkeys": dict(self._hotkeys.registered) if self._hotkeys else {},
            "pin_active": bool(self._pin_watcher and self._pin_watcher.running),
            "windows": bool(self._ocr_win or self._ocr_factory),
        }

    def _setup_hotkeys(self) -> None:
        from ocr import HotkeyManager
        if self._hotkeys is None:
            def failed(name: str, combo: str) -> None:
                self._notify("Kısayol kaydedilemedi", f"{combo} başka bir uygulama tarafından kullanılıyor. "
                             "Ekran Çevirisi sayfasından farklı bir kısayol seç.", "warn", "alert",
                             {"label": "Ayarla", "page": "ocr"})
            self._hotkeys = HotkeyManager(on_error=failed)
        self._hotkeys.set({
            "ocr": (self._settings["ocr_hotkey"], lambda: self.ocr_start("once")),
            "pin": (self._settings["pin_hotkey"], self._pin_hotkey),
        })
        self._ui.emit("ocr", self.ocr_status())

    def _pin_hotkey(self) -> None:
        """İzleme açıksa kapatır. Öndeki oyunun kayıtlı alanları varsa onlarla hemen başlar, yoksa alan seçtirir."""
        if self._pin_watcher and self._pin_watcher.running:
            self.ocr_pin_stop()
            return
        try:
            from ocr import Win32Windows
            hwnd = Win32Windows().foreground()
            profile = self._profile_of(hwnd) if hwnd else None
        except Exception:
            swallowed.note("Öndeki pencere")
            hwnd, profile = 0, None
        if not (profile and self._start_profile(hwnd, profile)):
            self.ocr_start("pin")

    # ── Oyun profilleri ──────────────────────────────────────────────────────
    def _window_names(self, hwnd: int) -> Tuple[str, str]:
        from ocr import Win32Windows
        api = Win32Windows()
        try:
            return api.exe(hwnd), api.title(hwnd).strip()
        except Exception:        # pencere bu arada kapanmış olabilir
            return "", ""

    def _profile_of(self, hwnd: int) -> Optional[Dict[str, Any]]:
        return ocr_profiles.find(self._settings.get("ocr_profiles") or [], *self._window_names(hwnd))

    def _start_profile(self, hwnd: int, profile: Dict[str, Any]) -> bool:
        from ocr import Win32Windows, area_pixels
        api = Win32Windows()
        ok, _msg = self._ocr_available()
        if not ok or not api.alive(hwnd) or api.minimized(hwnd) or not self._ocr_ready():
            return False
        left, top, right, bottom = api.rect(hwnd)

        def pixels(area: List[float]) -> Rect:
            x, y, w, h = area_pixels(area, right - left, bottom - top)          # type: ignore[arg-type]
            return left + x, top + y, w, h

        if self._settings.get("ocr_place") != profile["place"]:
            self._settings["ocr_place"] = profile["place"]
            self._ui.emit("settings", {"ocr_place": profile["place"]})
        self._pin_profile = (profile["exe"], profile["title"])
        self._ocr_start_pin([pixels(a) for a in profile["areas"]], [pixels(a) for a in profile["ignored"]], hwnd)
        return True

    def ocr_profiles(self) -> List[Dict[str, Any]]:
        """Kayıtlı oyunlar; `hwnd` oyun şu an açıksa penceresi."""
        from ocr import list_windows
        try:
            windows = [(w["hwnd"], *self._window_names(int(w["hwnd"]))) for w in list_windows()]
        except Exception:
            swallowed.note("Pencere listesi")
            windows = []
        saved = self._settings.get("ocr_profiles") or []
        open_now = {id(p): hwnd for hwnd, exe, title in reversed(windows) if (p := ocr_profiles.find(saved, exe, title))}
        return [{"exe": p["exe"], "title": p["title"], "areas": len(p["areas"]), "ignored": len(p["ignored"]),
                 "place": p["place"], "hwnd": open_now.get(id(p), 0)} for p in saved]

    def ocr_profile_start(self, hwnd: int) -> bool:
        profile = self._profile_of(int(hwnd))
        return bool(profile and self._start_profile(int(hwnd), profile))

    def ocr_profile_forget(self, exe: str, title: str) -> bool:
        changed = ocr_profiles.forget(self._settings, exe, title)
        self._save_settings()
        return changed

    def _monitors(self) -> List[Dict[str, Any]]:
        """
        Fiziksel monitörleri (mss, piksel) pywebview ekranlarıyla (mantıksal, DPI ölçekli) eşleştirir.
        Her monitörün kendi ölçeği vardır (ör. 4K %150 + 1080p %100).
        """
        from ocr import _sct
        physical = [dict(m) for m in _sct().monitors[1:]]
        try:
            import webview
            screens = [(s.x, s.y, s.width, s.height) for s in webview.screens]
        except Exception:
            swallowed.note("Ekran listesi")
            screens = []
        if len(screens) != len(physical):
            screens = [(m["left"], m["top"], m["width"], m["height"]) for m in physical]
        out = []
        for m, (x, y, w, h) in zip(sorted(physical, key=lambda m: (m["left"], m["top"])), sorted(screens)):
            out.append({"phys": m, "x": x, "y": y, "w": w, "h": h, "scale": m["width"] / max(1, w)})
        return out

    def _monitor_at(self, px: float, py: float) -> Dict[str, Any]:
        monitors = self._monitors()
        for mon in monitors:
            m = mon["phys"]
            if m["left"] <= px < m["left"] + m["width"] and m["top"] <= py < m["top"] + m["height"]:
                return mon
        return monitors[0]

    def _to_logical(self, px: float, py: float) -> Tuple[int, int, Dict[str, Any]]:
        """Fiziksel ekran noktası → pencere koordinatı (noktanın bulunduğu monitörün ölçeğiyle)."""
        mon = self._monitor_at(px, py)
        m = mon["phys"]
        return int(mon["x"] + (px - m["left"]) / mon["scale"]), int(mon["y"] + (py - m["top"]) / mon["scale"]), mon

    def _logical(self, value: float, mon: Optional[Dict[str, Any]] = None) -> int:
        return int(value / (mon["scale"] if mon else self._screen_scale))

    def ocr_start(self, mode: str = "once", from_ui: bool = False) -> bool:
        """Ekranı dondurur ve alan seçimini açar (kısayol veya arayüz düğmesi)."""
        from ocr import capture, cursor_pos, place_window
        if self._ocr_selecting or not self._ocr_ready():
            return False
        if not self._settings.get("ocr_used"):
            self._settings["ocr_used"] = True
            self._save_settings()
        ok, msg = self._ocr_available()
        if not ok:
            self._notify("Ekran çevirisi kullanılamıyor", msg, "error", "alert")
            return False
        pack = self._missing_ocr_pack()
        if pack.get("level") == "unreadable" and self._ocr_pack_told != pack["language"]:
            self._ocr_pack_told = pack["language"]                     # oturumda dil başına bir kez
            self._notify(f"{pack['language']} yazıları okunamayacak", "Bu dilin Windows OCR paketi yüklü değil. Windows "
                         "Ayarlar > Saat ve dil > Dil ve bölge > Dil ekle ile yükleyip Capri'yi yeniden aç.", "warn", "alert",
                         {"label": "Ekran çevirisi", "page": "ocr"})
        self._ocr_selecting = True
        try:
            self._ocr_win["popup"].hide()
            self._ocr_anchor.pop("popup", None)            # aynı alan yeniden seçilirse pencere yeniden açılsın
            if from_ui and self._window:
                self._window.minimize()
                self._ocr_restore_main = True
                time.sleep(0.35)  # pencere küçülme animasyonu bitsin
            # Farenin bulunduğu monitör yakalanır; seçim ekranı o monitörü kaplar
            mon = self._monitor_at(*cursor_pos())
            m = mon["phys"]
            shot = capture(m["left"], m["top"], m["width"], m["height"])
            self._ocr_shot, self._ocr_mode = shot, mode
            uri = "data:image/jpeg;base64," + base64.b64encode(shot.to_jpeg(82)).decode("ascii")
            selector = self._ocr_win["select"]
            place_window(selector, mon["x"], mon["y"], mon["w"], mon["h"])
            selector.evaluate_js(f"OCRSEL.open({json.dumps(uri)}, {json.dumps(mode)})")
            selector.show()
            return True
        except Exception as exc:
            self._ocr_selecting = False
            self._notify("Ekran yakalanamadı", str(exc), "error", "alert")
            return False

    def ocr_start_ui(self, mode: str = "once") -> bool:
        return self.ocr_start(mode, from_ui=True)

    def _restore_main(self) -> None:
        if self._ocr_restore_main and self._window:
            self._ocr_restore_main = False
            try:
                self._window.restore()
            except Exception:
                swallowed.note("Capri penceresini geri açma")

    def ocr_windows(self) -> Dict[str, Any]:
        """Seçilebilecek pencereler ve şu an seçili olan (pencere kapandıysa seçim düşer)."""
        from ocr import list_windows, match_window
        try:
            found = list_windows()
        except Exception as exc:
            self._log(f"Pencere listesi alınamadı: {exc}")
            found = []
        if self._ocr_hwnd not in {w["hwnd"] for w in found}:
            self._ocr_hwnd = match_window(found, self._settings.get("ocr_window_title") or "")
        return {"windows": found, "selected": self._ocr_hwnd or 0}

    def ocr_set_window(self, hwnd: int = 0) -> bool:
        self._remember_window(int(hwnd or 0) or None)
        return True

    def _remember_window(self, hwnd: Optional[int]) -> None:
        """Seçilen pencere ve başlığı (ayarlara yazılır: oyun kapanıp açılınca aynı başlıklı pencere yine seçilir)."""
        from ocr import Win32Windows
        self._ocr_hwnd = hwnd
        try:
            title = Win32Windows().title(hwnd).strip() if hwnd else ""
        except Exception:
            swallowed.note("Pencere başlığı")
            title = ""
        if title != self._settings.get("ocr_window_title"):
            self._settings["ocr_window_title"] = title
            self._save_settings()

    def _ocr_window(self) -> Optional[int]:
        """Seçili oyun penceresi; kapanmışsa aynı başlıkla yeniden açılmış olanı (yoksa None)."""
        from ocr import Win32Windows, list_windows, match_window
        try:
            if self._ocr_hwnd and Win32Windows().alive(self._ocr_hwnd):
                return self._ocr_hwnd
            title = self._settings.get("ocr_window_title") or ""
            self._ocr_hwnd = match_window(list_windows(), title) if title else None
        except Exception:
            swallowed.note("Seçili pencereyi bulma")
            self._ocr_hwnd = None
        return self._ocr_hwnd

    def _ocr_target(self, rect: Tuple[int, int, int, int]) -> Optional[int]:
        """Seçili oyun penceresi alanı içeriyorsa onun tanıtıcısı: alan yalnız o pencerenin görüntüsünden okunur."""
        from ocr import Win32Windows
        hwnd = self._ocr_window()
        if not hwnd:
            return None
        left, top, right, bottom = Win32Windows().rect(hwnd)
        cx, cy = rect[0] + rect[2] // 2, rect[1] + rect[3] // 2
        return hwnd if left <= cx < right and top <= cy < bottom else None

    def ocr_area_preview(self, hwnd: int = 0, search: bool = False) -> Dict[str, Any]:
        """Oyun penceresinin görüntüsü ve izlenecek alan önerisi (pencereye oranla x, y, genişlik, yükseklik). Bu oyunun
        kayıtlı profili varsa odur; yoksa (ya da `search`) altyazı aranır, bulunmazsa alt kısım önerilir."""
        from ocr import DEFAULT_AREA, capture_window, find_subtitle_area
        hwnd = int(hwnd or self._ocr_window() or 0)
        if not hwnd:
            return {"ok": False, "error": self._tr("Önce oyun penceresini seç.")}
        ok, msg = self._ocr_available()
        if not ok:
            return {"ok": False, "error": msg}
        try:
            shot = capture_window(hwnd)
            if shot is None:
                return {"ok": False, "error": self._tr("Pencere okunamadı; küçültülmüş ya da kapanmış olabilir.")}
            if hwnd != self._ocr_hwnd:
                self._remember_window(hwnd)
            profile = None if search else self._profile_of(hwnd)
            areas, ignored, origin = [list(DEFAULT_AREA)], [], "none"
            if profile:
                areas, ignored, origin = profile["areas"], profile["ignored"], "saved"
            else:
                found = find_subtitle_area(self._read_screen(shot).lines, shot.width, shot.height)
                if found:
                    w, h = shot.width, shot.height
                    areas, origin = [[found[0] / w, found[1] / h, found[2] / w, found[3] / h]], "found"
            self._ocr_preview = (hwnd, shot)
            uri = "data:image/jpeg;base64," + base64.b64encode(shot.to_jpeg(80, 1280)).decode("ascii")
            return {"ok": True, "image": uri, "areas": areas, "ignored": ignored, "origin": origin,
                    "text": self.ocr_area_text(areas[0], ignored)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def ocr_area_text(self, area: List[float], ignored: Optional[List[List[float]]] = None) -> str:
        """Önizleme görüntüsünde bu alandan okunan yazı: alan ayarlanırken doğru yerin seçildiği görülür."""
        from ocr import area_pixels, clean_area
        from screen_watch import blank_out
        cleaned = clean_area(area)
        if not self._ocr_preview or not cleaned:
            return ""
        shot = self._ocr_preview[1]
        x, y, w, h = area_pixels(cleaned, shot.width, shot.height)
        holes = [area_pixels(a, shot.width, shot.height) for a in map(clean_area, ignored or []) if a]
        try:
            part = blank_out(shot.crop(x, y, x + w, y + h), [(shot.left + i, shot.top + j, k, m) for i, j, k, m in holes])
            return self._read_screen(part).text
        except Exception as exc:
            self._log(f"Alan önizlemesi okunamadı: {exc}")
            return ""

    def ocr_area_watch(self, chosen: Optional[Dict[str, Any]] = None) -> bool:
        """Önizlemede ayarlanan alanları ({"areas", "ignored"}) bu oyunun profiline yazar ve izlemeyi başlatır; verilmezse
        vazgeçilir."""
        preview, self._ocr_preview = self._ocr_preview, None      # büyük görüntü bellekte kalmasın
        if not preview or not isinstance(chosen, dict):
            return False
        exe, title = self._window_names(preview[0])
        profile = next(iter(ocr_profiles.clean([{**chosen, "exe": exe, "title": title,
                                                 "place": self._settings.get("ocr_place")}])), None)
        if not profile:
            return False
        ocr_profiles.remember(self._settings, exe, title, profile["areas"], profile["ignored"], profile["place"])
        self._save_settings()
        return self._start_profile(preview[0], profile)

    def ocr_cancel(self) -> None:
        if self._ocr_win:
            self._ocr_win["select"].hide()
        self._ocr_selecting = False
        self._restore_main()

    def ocr_selected(self, fx0: float, fy0: float, fx1: float, fy1: float) -> None:
        self._ocr_win["select"].hide()
        self._ocr_win["select"].evaluate_js("OCRSEL.reset()")
        self._ocr_selecting = False
        shot = self._ocr_shot
        if shot is None:
            return
        x0, y0 = max(0, int(fx0 * shot.width)), max(0, int(fy0 * shot.height))
        x1, y1 = min(shot.width, int(fx1 * shot.width)), min(shot.height, int(fy1 * shot.height))
        rect = (shot.left + x0, shot.top + y0, x1 - x0, y1 - y0)
        self._ocr_last = ([rect], [])
        if self._ocr_mode == "pin":
            self._ocr_start_pin([rect])
        else:
            threading.Thread(target=self._ocr_once, args=(shot.crop(x0, y0, x1, y1), rect), daemon=True).start()

    def _ocr_translate(self, text: str) -> Tuple[bool, str, int, bool]:
        model, target, source = self._ocr_model(), self._settings["target"], self._settings["source"]
        key = (model, target, text)
        if key in self._ocr_cache:
            self._ocr_cache.move_to_end(key)
            self._remember_ocr(text, self._ocr_cache[key])
            return True, self._ocr_cache[key], 0, True
        if model in TURKISH_ONLY_MODELS and target != "tr":
            return False, f"{MODEL_LABELS[model]} yalnızca Türkçeye çevirebilir.", 0, False
        ok, result, latency = prov.translate_single_text(text, model, target_lang=target, source_lang=source,
                                                         nsfw_mode=bool(self._settings["nsfw"]), log=self._log,
                                                         max_tokens=1024, local_model=self._local_model_id(ocr=True))
        if ok:
            self._ocr_cache[key] = result
            while len(self._ocr_cache) > 400:
                self._ocr_cache.popitem(last=False)
            self._remember_ocr(text, result)
        return ok, result, latency, False

    def _remember_ocr(self, text: str, result: str) -> None:
        """Canlı altyazı hızla geçerse kaçırılan satır geri okunabilsin: son 50 ekran çevirisi (aynısı art arda yazılmaz)."""
        if self._ocr_history and self._ocr_history[-1]["src"] == text:
            return
        item = {"src": text, "tr": result, "time": time.time()}
        self._ocr_history.append(item)
        self._safely(lambda: self._ui.emit("ocr_history", item))

    def ocr_history(self) -> List[Dict[str, Any]]:
        return list(reversed(self._ocr_history))

    def ocr_history_clear(self) -> bool:
        self._ocr_history.clear()
        return True

    def _ocr_once(self, crop, rect: Tuple[int, int, int, int]) -> None:
        label = MODEL_LABELS.get(self._ocr_model(), self._ocr_model()).replace(" (çevrimdışı)", "").replace(" (yerel LLM)", "")
        try:
            result = self._read_screen(crop)
        except Exception as exc:
            self._ocr_popup(rect, {"state": "error", "error": f"OCR hatası: {exc}", "engine": label})
            return
        text = result.text
        advice = self._reader_advice()
        if not text:
            self._ocr_popup(rect, {"state": "empty", "engine": label, "meta": f"OCR {result.ms:.0f} ms", "advice": advice})
            return
        self._ocr_popup(rect, {"state": "loading", "original": text, "engine": label, "meta": f"OCR {result.ms:.0f} ms · çevriliyor…"})
        ok, translated, latency, cached = self._ocr_translate(text)
        meta = f"OCR {result.ms:.0f} ms · çeviri {'önbellekten' if cached else f'{latency} ms'}"
        self._ocr_popup(rect, {"state": "ok" if ok else "error", "original": text, "translation": translated if ok else "",
                               "error": "" if ok else translated, "engine": label, "meta": meta, "advice": advice,
                               "lang": self._settings["target"], "speak": bool(self._settings.get("ocr_speak"))})
        self._log(f"OCR: {text[:80]!r} → {translated[:80]!r}")

    def _ocr_popup(self, rect: Tuple[int, int, int, int], payload: Dict[str, Any]) -> None:
        win = self._ocr_win["popup"]
        first = self._ocr_anchor.get("popup") != rect
        self._ocr_anchor["popup"] = rect
        win.evaluate_js(f"OCRPOP.show({json.dumps(payload, ensure_ascii=False)})")
        if first:
            self._place("popup", 460, 150)
            win.show()

    def _place(self, which: str, width: int, height: int) -> None:
        """Pencereyi seçilen alanın altına (sığmazsa üstüne) yerleştirir; ekran dışına taşırmaz."""
        from ocr import place_window
        rect = self._ocr_anchor.get(which)
        if not rect:
            return
        left, top, mon = self._to_logical(rect[0] + 1, rect[1] + 1)
        rh = self._logical(rect[3], mon)
        mx, my, mw, mh = mon["x"], mon["y"], mon["w"], mon["h"]
        y = top + rh + 10
        if y + height > my + mh - 8:
            y = max(my + 8, top - height - 10)
        x = min(max(mx + 8, left), max(mx + 8, mx + mw - width - 8))
        place_window(self._ocr_win[which], x, y, width, height)

    def ocr_resize(self, which: str, height: int) -> None:
        if which not in self._ocr_win:
            return
        width = self._ocr_anchor.get(f"{which}_width", 460)
        self._ocr_anchor[f"{which}_height"] = int(min(max(height, 70), 640))
        self._place(which, width, self._ocr_anchor[f"{which}_height"])

    def ocr_hide(self, which: str = "popup") -> None:
        if which in self._ocr_win:
            self._ocr_win[which].hide()
            self._ocr_anchor.pop(which, None)
        self._restore_main()

    # ── Canlı izleme ─────────────────────────────────────────────────────────
    def ocr_pin_last(self) -> None:
        self.ocr_hide("popup")
        if self._ocr_last[0]:
            self._ocr_start_pin(*self._ocr_last)

    def _pin_update(self, **payload: Any) -> None:
        self._ocr_win["pin"].evaluate_js(f"OCRPIN.update({json.dumps(payload, ensure_ascii=False)})")

    def _open_overlay(self, hwnd: Optional[int]) -> bool:
        """Çeviri yazının üstüne çizilebiliyor mu: hedef dilin yazısı çizilebilmeli, katman ekrandan geri okunmamalı
        (oyun penceresi kendi görüntüsünden okunuyorsa zaten okunmaz)."""
        import overlay
        if not overlay.can_draw(self._settings["target"]):
            return False
        if self._overlay is None:
            self._overlay = overlay.Overlay(on_error=lambda message: self._log(f"Çeviri katmanı: {message}"))
        return bool(hwnd or self._overlay.private)

    def _ocr_start_pin(self, areas: List[Rect], ignored: Optional[List[Rect]] = None, hwnd: Optional[int] = None) -> None:
        from screen_watch import AreaWatcher
        profile, self._pin_profile = self._pin_profile, None
        self.ocr_pin_stop(silent=True)
        self._pin_profile = profile
        self._ocr_last = (list(areas), list(ignored or []))
        hwnd = hwnd or self._ocr_target(areas[0])
        self._pin_place = "over" if self._settings.get("ocr_place") == "over" and self._open_overlay(hwnd) else "below"
        self._pin_texts.clear()
        self._pin_pending.clear()
        self._anchor_pin(areas)
        self._pin_update(lang=self._settings["target"], speak=bool(self._settings.get("ocr_speak")),
                         items=[], state="live", meta="")
        self._place("pin", self._ocr_anchor["pin_width"], 96)
        if self._pin_place == "below":
            self._ocr_win["pin"].show()
        self._pin_watcher = watcher = AreaWatcher(
            areas, self._read_screen, lambda event, index: self._pin_event(watcher, event, index), ignored or [],
            interval=int(self._settings.get("ocr_interval", 350)) / 1000, hwnd=hwnd)
        watcher.start()
        key, (width, height) = self._settings["pin_hotkey"], areas[0][2:]
        with_window = self._pin_place == "below"
        if len(areas) == 1:
            text = (f"{width}×{height} piksellik alan izleniyor. Kapatmak için {key} veya penceredeki ✕." if with_window
                    else f"{width}×{height} piksellik alan izleniyor. Kapatmak için {key}.")
        else:
            text = (f"{len(areas)} alan izleniyor. Kapatmak için {key} veya penceredeki ✕." if with_window
                    else f"{len(areas)} alan izleniyor. Kapatmak için {key}.")
        self._notify("Canlı ekran çevirisi açık", text, "info", "scan")
        self._ui.emit("ocr", self.ocr_status())

    def _anchor_pin(self, areas: List[Rect]) -> None:
        """Çeviri penceresi bütün alanları kaplayan dikdörtgene göre yerleşir."""
        x0, y0 = min(r[0] for r in areas), min(r[1] for r in areas)
        x1, y1 = max(r[0] + r[2] for r in areas), max(r[1] + r[3] for r in areas)
        self._ocr_anchor["pin"] = (x0, y0, x1 - x0, y1 - y0)
        self._ocr_anchor["pin_width"] = min(900, max(340, self._logical(x1 - x0, self._monitor_at(x0 + 1, y0 + 1))))

    def _pin_event(self, watcher: Any, event: str, index: int) -> None:
        """İzleyicinin olayları (screen_watch.AreaWatcher); kapatılmış bir izleyiciden geç gelen olay yok sayılır."""
        if watcher is not self._pin_watcher:
            return
        if event == "ready":
            self._pin_translate(index, watcher.areas[index].settler.sent)
        elif event in ("changed", "empty"):               # eski çeviri yeni yazının üstünde kalmasın
            with self._pin_lock:
                self._pin_pending.pop(index, None)
            if self._overlay and self._pin_place == "over":
                self._overlay.hide(index)
        elif event in ("back", "visible"):
            self._draw_overlay(index if event == "back" else None)
        elif event == "hidden":
            if self._overlay:
                self._overlay.hide()
        elif event == "moved":
            rects = [a.rect for a in watcher.areas]
            self._ocr_last = (rects, list(watcher.ignored))
            self._anchor_pin(rects)
            self._place("pin", self._ocr_anchor["pin_width"], self._ocr_anchor.get("pin_height", 96))
            self._draw_overlay()
        elif event == "gone":
            self.ocr_pin_stop(silent=True)
            self._notify("Canlı ekran çevirisi kapatıldı", "Oyun penceresi kapandı.", "info", "scan")
        elif event.startswith("error"):
            self._pin_update(state="error", meta=event[6:80])

    def _draw_overlay(self, index: Optional[int] = None) -> None:
        """Son çizimleri (ya da yalnızca bir alanınkini) alanın şimdiki yerinde gösterir."""
        watcher = self._pin_watcher
        if not (self._overlay and watcher and watcher.visible and self._pin_place == "over"):
            return
        for key, (image, dx, dy) in list(self._overlay_drawn.items()):
            if index in (None, key) and watcher.areas[key].settler.shown:
                x, y, _w, _h = watcher.areas[key].rect
                self._overlay.show(key, image, x + dx, y + dy)

    def _pin_translate(self, index: int, text: str) -> None:
        """Bitmiş yazıyı sıraya koyar. Çeviri ayrı iş parçacığındadır (izleme durmaz); aynı alanda yenisi gelirse eskisi
        hiç gönderilmez."""
        with self._pin_lock:
            self._pin_pending[index] = text
            if self._pin_busy:
                return
            self._pin_busy = True
        threading.Thread(target=self._pin_worker, daemon=True, name="ocr-translate").start()

    def _pin_worker(self) -> None:
        while True:
            with self._pin_lock:
                watcher = self._pin_watcher
                if not self._pin_pending or not watcher:
                    self._pin_busy = False
                    return
                index, text = self._pin_pending.popitem(last=False)
            try:
                self._pin_show(watcher, index, text)
            except Exception as exc:
                self._log(f"Canlı çeviri gösterilemedi: {exc}")

    def _pin_show(self, watcher: Any, index: int, text: str) -> None:
        area = watcher.areas[index]
        shot, result = area.shot, area.result
        self._pin_update(state="busy")
        ok, translated, latency, cached = self._ocr_translate(text)
        if watcher is not self._pin_watcher:              # çeviri sürerken kapatıldı
            return
        if not ok:
            self._pin_update(state="error", meta="", items=self._pin_items(), notice=translated)
            if self._pin_place == "over":                 # pencere gizli: hata başka türlü görünmez
                self._ocr_win["pin"].show()
            return
        self._pin_texts[index] = translated
        self._pin_update(state="live", items=self._pin_items(), say=translated,
                         meta=f"OCR {result.ms:.0f} ms · {'önbellek' if cached else f'{latency} ms'}")
        if self._pin_place == "over" and self._overlay:
            import overlay
            drawn = overlay.compose(shot, result, translated, self._settings["target"])
            if drawn:
                self._ocr_win["pin"].hide()               # önceki hatayı göstermek için açılmış olabilir
            if drawn and area.settler.sent == text:
                self._overlay_drawn[index] = drawn
                self._draw_overlay(index)

    def _pin_items(self) -> List[str]:
        return [self._pin_texts[i] for i in sorted(self._pin_texts)]

    def ocr_pin_toggle(self) -> None:
        if self._pin_watcher:
            self._pin_watcher.paused = not self._pin_watcher.paused
            self._pin_update(state="paused" if self._pin_watcher.paused else "live")

    def ocr_pin_stop(self, silent: bool = False) -> None:
        if self._pin_watcher:
            self._pin_watcher.stop()
            self._pin_watcher = None
            if not silent:
                self._notify("Canlı ekran çevirisi kapatıldı", "", "info", "scan")
        if self._overlay:
            self._overlay.close()
            self._overlay = None
        self._overlay_drawn.clear()
        self._pin_profile = None
        if self._ocr_win:
            self._ocr_win["pin"].hide()
        self._ocr_anchor.pop("pin", None)
        self._ui.emit("ocr", self.ocr_status())

    def _screen_settings_changed(self, patch: Dict[str, Any]) -> None:
        """Ekran çevirisi ayarları değişti: aralık hemen uygulanır; yer, okuyucu ya da dil değişirse izleme aynı alanlarla
        yeniden başlar. Çevirinin yeri izlenen oyunun profiline de yazılır."""
        watcher, profile = self._pin_watcher, self._pin_profile
        if "ocr_place" in patch and profile:
            for p in self._settings.get("ocr_profiles") or []:
                if (p["exe"], p["title"]) == profile:
                    p["place"] = self._settings["ocr_place"]
            self._save_settings()
        if watcher and set(patch) & {"ocr_place", "ocr_reader", "source"}:
            areas, ignored, hwnd = [a.rect for a in watcher.areas], list(watcher.ignored), watcher.hwnd
            self._ocr_start_pin(areas, ignored, hwnd)
        elif watcher and "ocr_interval" in patch:
            watcher.interval = max(0.15, int(self._settings["ocr_interval"]) / 1000)
        if set(patch) & {"ocr_reader", "source"}:
            self._ui.emit("ocr", self.ocr_status())
