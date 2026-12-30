"""
Capri — Evrensel Oyun Çeviri Stüdyosu
==============================================
pywebview (Microsoft Edge WebView2) arayüzü ile Python çeviri motorları
arasındaki köprü. Arayüz dosyaları `web/` klasöründedir. Köprünün işleri konularına göre ayrı dosyalardadır (sınıfın
üst sınıfları); burada proje akışı, arayüz durumu ve pencere kalır.

Desteklenen motorlar: Ren'Py, Unity, Unreal Engine (.locres), RPG Maker MV/MZ ve JSON.
Çeviri sağlayıcıları: Gemini, OpenAI, Claude, DeepL, Ollama, OPUS-MT, NLLB-200.
"""
from __future__ import annotations

import ctypes
import getpass
import os
import re
import socket
import shutil
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import paths
paths.harden_stdio()        # öteki modüllerden önce: konsolsuz exe'de yazdırmak hata vermesin
if __name__ == "__main__" and paths.FROZEN and "--apply-update" not in sys.argv and sys.argv[1:2] != ["-m"]:
    import update_install
    if update_install.resume():     # yarıda kalmış güncelleme: öteki modüller karışık sürümden yüklenmeden geri alınır
        sys.exit(0)

import cloud_models
import gemini_translate
import gpu_runtime
import patch_safety
import project_store
import providers as prov
import swallowed
import text_discovery
from app_settings import DEFAULT_SETTINGS, load_settings, save_settings
from backup_actions import BackupActions
from download import DownloadCancelled
from engine_catalog import ENGINE_LABELS, FULL_TRANSLATION_MODELS, LOCAL_MODELS, MODEL_LABELS, TURKISH_ONLY_MODELS
from engine_common import TranslationCancelled
from engine_settings import EngineSettings
from engine_steps import EngineSteps
from file_engines import FileEngines
from game_analysis import GameAnalysis
from game_detect import _resolve_shortcut, detect_any_game_type, game_root_of, game_title_of, parse_glossary_file
from game_launch import GameLaunch
from half_price import Waiting
from half_price_jobs import HalfPriceJobs
from json_translator import JsonTranslator
from languages import get_all_source_languages, get_all_target_languages
from learned_memory import LearnedMemory
from library import ProjectLibrary, resolve_art
from library_scan import LibraryScan
from patch_sharing import PatchSharing
from paths import APP_DIR, GLOSSARY_DIR, ICON_FILE, RES_DIR, WEB_DIR, seed_user_files
from previous_version import PreviousVersion
from progress import LiveEta, SpeedStore, format_duration, format_rate
from project_glossary import GLOSSARY_FILES, ProjectGlossary
from project_store import cache_path_for, read_json, thousands, write_json
from renpy_quality_steps import QualitySteps
from screen_translation import OCR_TITLES, ScreenTranslation
from startup import Startup
from translation_editor import TranslationEditor
from translation_job import TranslationJob
from translation_queue import TranslationQueue
from ui_channel import UiChannel
from ui_language import UiLanguage
from user_errors import UserError, describe_error

APP_VERSION = "1.2.0"
SOUNDS_DIR = RES_DIR / "assets"
gpu_runtime.activate()  # exe sürümünde sonradan kurulan PyTorch ortamı
project_store.DATA_DIR.mkdir(parents=True, exist_ok=True)

# Güncelleme penceresinde ve GitHub sürüm notunda gösterilir; ayrıntılar CHANGELOG.md'de. Her sürümde yenilenmeli:
# WHATS_NEW_VERSION, APP_VERSION'la aynı değilse sürüm derlemesi durur (build_exe.py --check-tag).
WHATS_NEW_VERSION = "1.2.0"
WHATS_NEW = [
    "Claude, OpenAI ve DeepSeek yeni modellere geçti; kapanacak model önceden bildiriliyor",
    "Arada İngilizce kalan kısa satırlar ve tek sözcükler de çevriliyor",
    "Model konuşanı, karakterleri ve komşu satırları görüyor: çeviriler daha tutarlı",
    "Oyunun yeni sürümü başka klasörde olsa da eski çevirin kullanılıyor",
    "Oyunlar İngilizceye de çevrilebiliyor",
    "RPG Maker 2000 / 2003 desteği; Unity ve Godot'ta daha çok dosya çevriliyor",
    "Analiz, neyin neden çevrilemediğini de gösteriyor",
    "Ekran çevirisi akan yazıyı bekliyor ve çeviriyi yazının üstünde gösterebiliyor",
    "Yarı fiyatına toplu çeviri ve daha iyi yerel modeller (Hy-MT3)",
    "Hazırlık yarıda kesilirse oyun, Capri'de yeniden açılınca onarılıyor",
]
UI_PORT = 42001
QUEUE_ASK_TIMEOUT = 60      # toplu çeviride onay sorusu en çok bu kadar bekler


def mascot_frames() -> List[str]:
    """Maskotun ek kareleri (web/mascot/<poz>_blink.webp, <poz>_talk.webp): arayüz yalnızca bunları ister."""
    folder = WEB_DIR / "mascot"
    return sorted(p.stem for p in folder.glob("*.webp")
                  if p.stem.endswith(("_blink", "_talk")) and (folder / f"{p.stem.rsplit('_', 1)[0]}.webp").is_file())


def free_ui_port(start: int = UI_PORT, tries: int = 50) -> int:
    """
    Arayüzü sunan yerel port. Sabit kalmalı (yerel veriler adrese bağlıdır), ama Windows aynı porta ikinci dinleyiciye
    izin verir: başka bir Capri açıksa yeni pencere onun eski arayüzünü yüklerdi. Dolu port sırası atlanır.
    """
    for port in range(start, start + tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", socket.SO_REUSEADDR), 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:                    # dinleyen var ya da Windows bu portu ayırmış
                continue
            return port
    return 0    # pywebview kendi seçsin


def refresh_web_cache(web_dir: Path, storage: Path, version: str) -> bool:
    """
    Arayüz sabit bir yerel adresten sunulur ve WebView2 dosyaları önbellekler: güncellemeden sonra yeni kod eski
    index.html ile açılabilirdi. Arayüz dosyaları değişince tarayıcı önbelleği temizlenir (yerel veriler korunur).
    """
    import hashlib
    digest = hashlib.sha1(version.encode("utf-8"))
    for path in sorted(web_dir.rglob("*")):
        if path.is_file():
            stat = path.stat()
            digest.update(f"{path.name}|{stat.st_size}|{stat.st_mtime_ns}".encode("utf-8"))
    stamp = storage / "web_version.txt"
    current = digest.hexdigest()
    try:
        if stamp.read_text(encoding="utf-8") == current:
            return False
    except OSError:
        pass
    for profile in storage.glob("**/Default"):
        for name in ("Cache", "Code Cache", "GPUCache"):
            shutil.rmtree(profile / name, ignore_errors=True)
    storage.mkdir(parents=True, exist_ok=True)
    stamp.write_text(current, encoding="utf-8")
    return True


# ═══════════════════════════════════════════════════════════════════════════════
# Arayüz olay kanalı
# ═══════════════════════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════════════════════
# JavaScript köprüsü
# ═══════════════════════════════════════════════════════════════════════════════

class CapriBridge(GameAnalysis, TranslationJob, EngineSteps, TranslationQueue, QualitySteps, GameLaunch, LearnedMemory,
                  UiLanguage, ScreenTranslation, TranslationEditor, ProjectGlossary, PreviousVersion, HalfPriceJobs,
                  FileEngines, JsonTranslator, PatchSharing, EngineSettings, LibraryScan, Startup, BackupActions):
    """
    `window.pywebview.api.<metot>()` ile çağrılır. pywebview, js_api nesnesinin
    herkese açık niteliklerini dışa aktardığı için iç durum `_` ile başlar.
    """

    _app_version = APP_VERSION

    def __init__(self):
        self._ui = UiChannel()
        self._ui.log_file = project_store.DATA_DIR / "capri.log"
        swallowed.sink = self._ui.log
        self._window = None
        self._library = ProjectLibrary()
        self._library.recover_interrupted()
        self._settings = load_settings()
        text_discovery.set_source_language(self._settings.get("source"))
        self._ui_dict: Dict[str, str] = {}      # arayüz dili sözlüğü (Windows bildirimleri de çevrilir)
        self._speeds = SpeedStore(project_store.DATA_DIR / "speeds_v2.json")   # v2: Gemini hızlandı, eski ölçümler geçersiz
        self._font_prev: Optional[Tuple[Tuple[str, int, str], Dict[str, Any]]] = None   # son font önizlemesi
        self._fit_missing: set = set()                 # çeviri klasörü olmayan Ren'Py oyunları (sınır hesaplanamaz)
        self._outdated_held: Tuple[Any, set] = (None, set())
        self._left_behind: Optional[Tuple[int, List[Any]]] = None    # son yazmadan sonra kaynak dilde kalan cümleler
        self._queue: List[Dict[str, Any]] = []      # toplu çeviri sırası (yerinde değişir, _queue_lock ile korunur)
        self._queue_lock = threading.Lock()
        self._queue_running = False
        self._queue_last_ask = ""
        self._analysis_thread: Optional[threading.Thread] = None
        self._scan_running = False
        self._scan_found: List[Dict[str, str]] = read_json(project_store.DATA_DIR / "scan.json", [])
        self._translating = False
        self._game: Optional[Dict[str, Any]] = None
        self._busy = False
        self._busy_lock = threading.Lock()
        self._cancel = threading.Event()
        self._eta = LiveEta()
        self._eta_prior: Optional[float] = None    # saniye/satır: ilk parti bitene kadarki tahmin
        from taskbar import TaskbarProgress
        from ocr import own_window
        self._taskbar = TaskbarProgress(lambda: own_window("Capri"))   # görev çubuğu simgesindeki ilerleme
        self._progress_unit = "satır"
        self._confirms: Dict[str, Tuple[threading.Event, List[bool]]] = {}
        self._art: Dict[str, Dict[str, Any]] = {}
        self._gpu: Optional[Dict[str, Any]] = None
        self._stats_cache: Dict[str, Tuple[float, int]] = {}
        self._shown_model_notes: set = set()       # bu oturumda bildirilen "model kapanıyor" uyarıları
        self._gpu_opt: Optional[Dict[str, Any]] = None
        self._gpu_lock = threading.Lock()
        self._init_screen_translation()
        self._init_translation_editor()

    def _save_settings(self) -> None:
        save_settings(self._settings)

    def set_window(self, window) -> None:
        self._window = window
        self._ui.window = window

    # ── İç yardımcılar ───────────────────────────────────────────────────────
    def _log(self, message: Any) -> None:
        self._ui.log(message)

    def _status(self, text: str, tone: str = "info") -> None:
        self._ui.emit("status", {"text": text, "tone": tone})

    def _toast(self, text: str, tone: str = "info") -> None:
        self._ui.emit("toast", {"text": text, "tone": tone})

    def _notify(self, title: str, text: str = "", tone: str = "info", icon: str = "bell",
                action: Optional[Dict[str, str]] = None) -> None:
        """Bildirim merkezine kalıcı, okunabilir bir kayıt ekler (ve kısa bildirim gösterir)."""
        self._log(f"{'✔' if tone == 'ok' else '⚠' if tone in ('warn', 'error') else '•'} {title}"
                  + (f" — {text}" if text else ""))
        self._ui.emit("notify", {
            "id": uuid.uuid4().hex[:10], "title": title, "text": text, "tone": tone,
            "icon": icon, "time": time.time(), "action": action,
            "project": self._game["title"] if self._game else "",
        })

    def _progress(self, done: int, total: int) -> None:
        if self._cancel.is_set():
            raise TranslationCancelled()
        if total <= 0:
            return
        if done <= 0 or self._eta.total != max(total, 1) or done < self._eta.done:
            self._eta.start(total)
        self._eta.update(done)
        self._taskbar.value(done, total)
        eta = self._eta.eta_seconds(self._eta_prior)
        self._ui.progress({
            "done": done,
            "total": total,
            "pct": round(min(100.0, done * 100.0 / total), 1),
            "eta": format_duration(eta),
            "eta_s": None if eta is None else round(eta, 1),
            "elapsed_s": round(self._eta.elapsed(), 1),
            "rate": format_rate(self._eta.rate(), self._progress_unit),
            "unit": self._progress_unit,
        })

    def _stage(self, key: str, label: str) -> None:
        """Çevirinin hangi adımda olduğunu arayüze bildirir (Yedek · Hazırlık · Çeviri · Yazma)."""
        self._ui.clear_progress()
        self._taskbar.busy()
        self._ui.emit("stage", {"key": key, "label": label})
        self._log(label)

    def _attention(self, sound: str = "done", title: str = "", text: str = "") -> None:
        """Çeviri bitti/başarısız: Capri'nin ince bildirim sesi; uygulama arka plandaysa görev çubuğu yanıp söner
        ve (ayarlarda açıksa) Windows bildirimi gösterilir."""
        from ocr import attention, balloon, play_sound
        if self._settings.get("sound", True):
            play_sound(SOUNDS_DIR / f"{sound}.wav")
        if title and self._settings.get("notify", True):
            import i18n
            lang = self._settings.get("ui_language") or "tr"
            balloon(i18n.translate_text(title, self._ui_dict, lang), i18n.translate_text(text, self._ui_dict, lang), ICON_FILE)
        attention("Capri")

    def _notice(self, text: str) -> None:
        """İlerleme panelinin altındaki kısa durum notu (ör. sağlayıcı hız sınırı)."""
        self._ui.emit("notice", {"text": text})

    def _ask(self, title: str, text: str, timeout: float = 300.0, default: bool = False) -> bool:
        """Arayüzde onay penceresi açar ve kullanıcının yanıtını bekler. Süre dolarsa default sayılır, pencere kapanır ve
        bildirim merkezine yazılır. Toplu çeviri sürerken (gözetimsiz çalışma) en çok QUEUE_ASK_TIMEOUT saniye beklenir ve
        soru oyunun notuna yazılır. "Durdur" beklemeyi hemen bitirir (TranslationCancelled)."""
        if self._queue_running:
            timeout = min(timeout, QUEUE_ASK_TIMEOUT)
            self._queue_last_ask = title
        cid = uuid.uuid4().hex
        event, answer = threading.Event(), [default]
        self._confirms[cid] = (event, answer)            # iptal denetiminden önce: araya giren cancel() bunu da uyandırır
        try:
            if self._cancel.is_set():
                raise TranslationCancelled("")           # iş daha başlamadı: "çeviriler kaydedildi" denmez
            self._ui.emit("confirm", {"id": cid, "title": title, "text": text})
            answered = event.wait(timeout)
        finally:
            self._confirms.pop(cid, None)
            self._ui.emit("confirm_close", {"id": cid})
        if self._cancel.is_set():
            raise TranslationCancelled("")
        if not answered and not self._queue_running:
            self._notify("Soru yanıtsız kaldı", f"{title}: süre dolduğu için Onayla sayıldı." if default else
                         f"{title}: süre dolduğu için Vazgeç sayıldı.", "warn", "alert")
        return answer[0]

    def _project_payload(self, item: Dict[str, Any]) -> Dict[str, Any]:
        data = dict(item)
        art = self._art.get(ProjectLibrary.key(item["path"]))
        if art:
            data["poster"], data["hero"] = art.get("poster"), art.get("hero")
        data["engine_label"] = ENGINE_LABELS.get(item.get("engine", ""), "Bilinmiyor")
        data["active"] = bool(self._game and ProjectLibrary.key(self._game["root"]) == ProjectLibrary.key(item["path"]))
        return data

    def _emit_project(self, path: str | Path) -> None:
        item = self._library.get(path)
        if item:
            self._ui.emit("project", self._project_payload(item))

    def _load_art_async(self, item: Dict[str, Any]) -> None:
        key = ProjectLibrary.key(item["path"])
        if key in self._art:
            return
        self._art[key] = {}

        def work():
            try:
                art = resolve_art(item["path"], item.get("engine", ""), item.get("title", ""), item.get("appid"))
            except Exception as exc:
                print(f"[Capri] Kapak görseli bulunamadı: {exc}")
                return
            self._art[key] = art
            fields: Dict[str, Any] = {"appid": art.get("appid")}
            if art.get("name") and not item.get("title_locked"):
                fields["title"] = art["name"]
                if self._game and ProjectLibrary.key(self._game["root"]) == key:
                    self._game["title"] = art["name"]
            self._library.upsert(item["path"], touch=False, **fields)   # kapak yüklemek "işlem" sayılmaz
            self._emit_project(item["path"])

        threading.Thread(target=work, daemon=True, name="art").start()

    def _emit_stats(self) -> None:
        threading.Thread(target=lambda: self._ui.emit("stats", self.get_stats()), daemon=True, name="stats").start()

    def _run_task(self, label: str, fn: Callable[[], None]) -> bool:
        with self._busy_lock:
            if self._busy:
                self._toast("Devam eden bir işlem var, lütfen bitmesini bekleyin.", "warn")
                return False
            self._busy = True
        self._cancel.clear()
        self._translating = False
        self._progress_unit = "satır"
        self._eta_prior = None
        self._eta = LiveEta()
        self._ui.clear_progress()
        gemini_translate.NOTICE = self._notice
        gemini_translate.CANCEL = self._cancel
        self._ui.emit("busy", {"busy": True, "label": label})
        self._taskbar.busy()

        def work():
            outcome = self._taskbar.clear
            try:
                fn()
            except Waiting as wait:
                self._half_waiting(wait)
            except (TranslationCancelled, DownloadCancelled) as stop:
                outcome = self._taskbar.paused
                kept = getattr(stop, "kept", None)       # yalnızca indirme sırasında durdurulduysa vardır (download.fetch)
                self._task_cancelled(label, *(stop.args if kept is None else (
                    "İnen bölüm duruyor; yeniden indirdiğinde kaldığı yerden sürer." if kept
                    else "Yarım kalan dosya silindi; istediğinde yeniden indirebilirsin.",)))
            except UserError as exc:
                outcome = self._taskbar.error
                self._task_failed(label, {"title": f"{label} yapılamadı", "hint": str(exc), "detail": "",
                                          "action": getattr(exc, "action", None)}, "warn")
            except Exception as exc:
                outcome = self._taskbar.error
                self._safely(lambda: self._log(traceback.format_exc()))
                self._task_failed(label, describe_error(exc), "error")
            finally:
                self._translating = False
                if gemini_translate.CANCEL is self._cancel:
                    gemini_translate.CANCEL = None        # durdurma bayrağı yalnız bu görev boyunca geçerli
                with self._busy_lock:
                    self._busy = False
                self._safely(outcome)
                self._ui.emit("busy", {"busy": False})

        threading.Thread(target=work, daemon=True, name=label).start()
        return True

    @staticmethod
    def _safely(fn: Callable[[], Any]) -> None:
        """Hata yolundaki adımlar birbirini engellememeli: biri düşse de diğerleri çalışır."""
        try:
            fn()
        except Exception:
            traceback.print_exc()

    def _task_cancelled(self, label: str,
                        detail: str = "Yapılan çeviriler kaydedildi; devam ettiğinde kaldığı yerden sürer.") -> None:
        game, done, total = self._game, self._eta.done, self._eta.total
        if self._translating and game:
            self._safely(lambda: self._library.upsert(
                game["root"], status="paused", last_action="Çeviri durduruldu", last_action_at=time.time(),
                paused_done=done, paused_total=total))
            self._safely(lambda: self._emit_project(game["root"]))
        self._safely(lambda: self._status("Durduruldu.", "warn"))
        self._safely(lambda: self._notify(f"{label} durduruldu", detail, "warn", "pause"))

    def _task_failed(self, label: str, info: Dict[str, Any], tone: str) -> None:
        """Hatayı açık bir biçimde bildirir; yalnızca başlamış bir çeviri projeyi 'hatalı' durumuna geçirir."""
        game = self._game
        if self._translating and game:
            self._safely(lambda: self._library.upsert(
                game["root"], status="error", last_error=info, last_action=info["title"], last_action_at=time.time()))
            self._safely(lambda: self._emit_project(game["root"]))
        self._safely(lambda: self._ui.emit("task_error", {"label": label, **info}))
        if self._translating:
            self._safely(lambda: self._attention("error", info["title"], info.get("hint", "")))
        self._safely(lambda: self._status(info["title"], tone))
        self._safely(lambda: self._notify(info["title"], info["hint"], tone, "alert", info.get("action")))

    def _recover_game(self, root: Path, game_type: str = "") -> bool:
        """Oyunda elektrik kesintisi ya da kapanma yüzünden yarıda kalmış işi geri alır; bir şey geri alındıysa True."""
        import file_journal
        import renpy_prepare
        root = Path(root)
        done = len(file_journal.recover(root, {renpy_prepare.JOB: renpy_prepare.foreign}, self._log))
        if game_type in ("renpy", "") and (root / "game").is_dir():
            done += renpy_prepare.repair_old(root, root / "game", self._log)
        if done:
            self._notify("Yarıda kalan iş geri alındı", "Önceki işlem bitmeden Capri ya da bilgisayar kapanmış. Oyunun "
                         "dosyaları işlemden önceki hâline döndü; kaldığın yerden devam edebilirsin.", "ok", "undo")
        return bool(done)

    def _select_game(self, chosen: str) -> Dict[str, Any]:
        game_type, info = detect_any_game_type(chosen)
        folder = Path(chosen) if Path(chosen).is_dir() else Path(chosen).parent
        start = game_root_of(game_type, info, Path(chosen)) if game_type else folder
        try:
            if self._recover_game(start, game_type or ""):
                game_type, info = detect_any_game_type(chosen)
        except OSError as error:
            self._log(f"Yarıda kalan iş geri alınamadı: {error}")
            self._notify("Yarıda kalan iş geri alınamadı", "Oyunun dosyaları kullanımda ya da yazmaya kapalı. Oyunu kapatıp "
                         "Capri'de yeniden aç; geri alma o zaman tamamlanır.", "warn", "alert")
        if not game_type:
            raise UserError("Seçilen klasörde desteklenen bir oyun bulunamadı (Ren'Py, Unity, Unreal, RPG Maker).")
        root = game_root_of(game_type, info, Path(chosen))
        existing = self._library.get(root) or {}
        title = existing.get("title") or game_title_of(game_type, info, root)
        self._game = {"root": str(root), "type": game_type, "info": info, "texts": None,
                      "analysis": None, "title": title}
        item = self._library.upsert(root, title=title, engine=game_type, status=existing.get("status") or "new")
        self._log(f"Proje açıldı: {title} · {ENGINE_LABELS[game_type]}")
        self._load_art_async(item)
        self._emit_stats()
        return self._project_payload(item)

    def _require_game(self) -> Dict[str, Any]:
        if not self._game:
            raise UserError("Önce bir oyun klasörü seçin.")
        return self._game

    def _cache_path(self, model: Optional[str] = None) -> Path:
        game = self._require_game()
        return cache_path_for(Path(game["root"]), game["type"], model or self._settings["model"], self._settings["target"])


    # ── Durum ────────────────────────────────────────────────────────────────
    def get_state(self) -> Dict[str, Any]:
        cfg = prov.load_provider_config()
        projects = self._library.list()
        for item in projects[:24]:
            self._load_art_async(item)
        if self._gpu is None:
            self._gpu = {"name": "Algılanıyor…", "detail": "", "cuda": False}
            threading.Thread(target=self._detect_gpu, daemon=True).start()
        self._emit_stats()
        try:
            user = getpass.getuser()
        except Exception:       # bazı kurulumlarda ad okunamaz: karşılama adsız yazılır
            user = ""
        return {
            "version": APP_VERSION,
            "user": user,
            "settings": self._settings,
            "gpu": self._gpu,
            "providers": self._provider_fields(cfg),
            "provider_catalog": self._provider_catalog(),
            "default_models": cloud_models.DEFAULTS,
            "model_notes": self._model_notes(),
            "models": {k: prov.get_offline_model_status(k) for k in ("opus", "nllb")},
            "whats_new": WHATS_NEW,
            "mascot_frames": mascot_frames(),
            "ui": self._ui_payload(),
            "scan": self._scan_payload(),
            "model_labels": MODEL_LABELS,
            "full_models": list(FULL_TRANSLATION_MODELS),
            "engine_labels": ENGINE_LABELS,
            "source_languages": [{"code": c, "label": l} for l, c in get_all_source_languages()],
            "target_languages": [{"code": c, "label": l} for l, c in get_all_target_languages()],
            "projects": [self._project_payload(p) for p in projects],
            "busy": self._busy,
            "gpu_opt": self._gpu_opt,
            "ocr": self.ocr_status(),
        }

    def get_stats(self) -> Dict[str, Any]:
        """Ana sayfa istatistikleri: proje sayısı, çevrilen proje, önbellekteki satır."""
        cache_dir = project_store.DATA_DIR / "cache"
        stats_file = project_store.DATA_DIR / "stats_cache.json"
        held = self._stats_cache or {k: tuple(v) for k, v in read_json(stats_file, {}).items()}
        fresh: Dict[str, Tuple[float, int]] = {}    # yenisi kurulur: aynı anda iki istek gelebilir, silinen dosyalar düşer
        lines, size = 0, 0
        for path in cache_dir.glob("*.json") if cache_dir.is_dir() else []:
            stat = path.stat()
            size += stat.st_size
            cached = held.get(path.name)
            if not cached or cached[0] != stat.st_mtime:
                data = read_json(path, {})
                cached = (stat.st_mtime, len(data) if isinstance(data, dict) else 0)
            fresh[path.name] = cached
            lines += cached[1]
        self._stats_cache = fresh
        if fresh != held:
            write_json(stats_file, fresh, indent=None)
        projects = self._library.list()
        return {
            "projects": len(projects),
            "translated": sum(1 for p in projects if p.get("status") == "translated"),
            "lines": lines,
            "cache_mb": round(size / 1048576, 1),
            "written": sum(int(p.get("written") or 0) for p in projects),
        }

    def _detect_gpu(self) -> None:
        card = gpu_runtime.nvidia_info()
        runtime = gpu_runtime.ready()
        if card:
            self._gpu = {"name": card["name"], "detail": card["memory"], "cuda": runtime,
                         "vram_gb": float(re.sub(r"[^\d.]", "", card["memory"]) or 0)}
        else:
            self._gpu = {"name": "Ekran kartı algılanmadı", "detail": "CPU", "cuda": False}
        self._gpu["runtime"] = runtime
        self._ui.emit("gpu", self._gpu)
        uses_local = self._ocr_model() in LOCAL_MODELS or self._settings["model"] in LOCAL_MODELS
        if self._gpu["cuda"] and self._settings.get("gpu_auto") and uses_local:
            self.optimize_gpu(preload=True, silent=True)

    # ── Arayüz dili ──────────────────────────────────────────────────────────


    def update_settings(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        hotkeys_changed = any(k in patch and patch[k] != self._settings.get(k) for k in ("ocr_hotkey", "pin_hotkey"))
        for key in DEFAULT_SETTINGS:
            if key in patch:
                self._settings[key] = patch[key]
        if "target" in patch and self._settings["source"] == self._settings["target"]:
            self._settings["source"] = "auto"          # hedef İngilizce yapıldı, kaynak hazır gelen İngilizcedeydi
            patch = {**patch, "source": "auto"}
        self._save_settings()
        if "source" in patch:
            text_discovery.set_source_language(self._settings.get("source"))
        if hotkeys_changed and self._hotkeys:
            self._setup_hotkeys()
        if {"ocr_interval", "ocr_place", "ocr_reader", "source"} & set(patch):
            self._screen_settings_changed(patch)
        if self._game and self._game.get("analysis") and {"model", "target", "source"} & set(patch):
            game = self._game
            threading.Thread(target=lambda: self._emit_estimate(game), daemon=True, name="estimate").start()
        return self._settings

    # ── Oyun / kütüphane ─────────────────────────────────────────────────────
    def pick_folder(self) -> Optional[Dict[str, Any]]:
        import webview
        if not self._window:
            return None
        if self._busy:
            self._toast("Devam eden işlem bitmeden yeni oyun eklenemez.", "warn")
            return None
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if not result:
            return None
        try:
            project = self._select_game(result[0])
        except UserError as exc:
            self._notify("Oyun bulunamadı", str(exc), "warn", "alert")
            return None
        self.analyze()
        return project

    def open_project(self, path: str) -> Optional[Dict[str, Any]]:
        if self._busy:
            self._toast("Devam eden işlem bitmeden proje değiştirilemez.", "warn")
            return None
        if self._game and ProjectLibrary.key(self._game["root"]) == ProjectLibrary.key(path):
            return self._project_payload(self._library.get(path))
        if not Path(path).is_dir():
            self._notify("Oyun klasörü bulunamadı", path, "error", "alert")
            return None
        try:
            project = self._select_game(path)
        except UserError as exc:
            self._notify("Proje açılamadı", str(exc), "warn", "alert")
            return None
        self.analyze()
        return project

    def open_dropped(self, path: str) -> Optional[Dict[str, Any]]:
        """Pencereye sürüklenip bırakılan klasör / .exe / kısayoldan oyunu açar."""
        target = Path(path)
        if target.suffix.lower() == ".lnk":
            target = Path(_resolve_shortcut(str(target)) or target)
        if target.is_file():
            target = target.parent
        if not target.is_dir():
            self._notify("Bırakılan öğe açılamadı", path, "warn", "alert")
            return None
        if self._busy:
            self._toast("Devam eden işlem bitmeden yeni oyun eklenemez.", "warn")
            return None
        try:
            project = self._select_game(str(target))
        except UserError as exc:
            self._notify("Oyun bulunamadı", str(exc), "warn", "alert")
            return None
        self.analyze()
        return project

    def _bind_drop(self) -> None:
        """Bırakılan dosyaların tam yolları: arayüz dosyaları WebView2'nin "FilesDropped" kanalıyla gönderir, pywebview
        yolları yalnızca bir bırakma dinleyicisi kayıtlıysa saklar. pywebview'in DOM olay dinleyicisi kullanılmaz: her
        dragover / drop olayını sayfa ağacıyla birlikte JSON'a çevirip gönderdiği için bırakma onlarca saniye sürüyordu."""
        from webview.dom import _dnd_state
        _dnd_state["num_listeners"] = max(1, _dnd_state.get("num_listeners", 0))

    def dropped_paths(self, names: List[str]) -> List[str]:
        """Arayüzün bıraktığı dosya adlarının tam yolları (FilesDropped kanalından, sırayla; her yol bir kez verilir)."""
        from webview.dom import _dnd_state
        stored, found = _dnd_state["paths"], []
        for name in names or []:
            for i, (base, full) in enumerate(stored):
                if base == name:
                    found.append(full)
                    del stored[i]
                    break
        stored.clear()          # eşlenmeyen eski yollar sonraki bırakmaya karışmasın
        return found

    def remove_project(self, path: str) -> bool:
        self._library.remove(path)
        if self._game and ProjectLibrary.key(self._game["root"]) == ProjectLibrary.key(path):
            self._game = None
        self._emit_stats()
        return True


    # ── Sözlük içe / dışa aktarma ──
    def glossary_export(self, kind: str, rows: List[List[str]]) -> Optional[str]:
        import csv
        import io
        import webview
        if not self._window:
            return None
        result = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=f"capri_sozluk_{kind}.json",
                                                 file_types=("JSON (*.json)", "CSV (*.csv)"))
        if not result:
            return None
        target = Path(result if isinstance(result, str) else result[0])
        pairs = [(str(a), str(b)) for a, b in (r for r in rows if len(r) == 2) if str(a).strip()]
        if target.suffix.lower() == ".csv":
            buffer = io.StringIO()
            csv.writer(buffer).writerows([("kaynak", "çeviri"), *([patch_safety.csv_cell(c) for c in pair] for pair in pairs)])
            target.write_text(buffer.getvalue(), encoding="utf-8-sig")
        else:
            write_json(target, dict(pairs))
        self._toast(f"{thousands(len(pairs))} terim dışa aktarıldı.", "ok")
        return str(target)

    def glossary_import(self) -> Optional[List[List[str]]]:
        """JSON (sözlük ya da [kaynak, çeviri] listesi) veya iki sütunlu CSV okur; kaydetmek kullanıcıya kalır."""
        import webview
        if not self._window:
            return None
        result = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=("Sözlük (*.json;*.csv)",))
        return parse_glossary_file(Path(result[0])) if result else None

    def open_url(self, url: str) -> bool:
        """Bağlantıyı varsayılan tarayıcıda açar (yalnızca http/https)."""
        import webbrowser
        if not re.match(r"^https?://", str(url or "")):
            return False
        return webbrowser.open(url)

    def open_path(self, path: str) -> bool:
        """Klasörü Gezgin'de açar; dosya verilirse çalıştırmaz, bulunduğu klasörü gösterir."""
        target = Path(path)
        folder = target if target.is_dir() else target.parent
        if not target.exists() or not folder.is_dir():
            return False
        os.startfile(str(folder))  # type: ignore[attr-defined]
        return True

    def answer_confirm(self, cid: str, value: bool) -> None:
        entry = self._confirms.get(cid)
        if entry:
            entry[1][0] = bool(value)
            entry[0].set()

    def cancel(self) -> bool:
        """Süren çeviriyi durdurur (Gemini'de bekleyen istek beklenmez; diğer motorlarda geçerli parti biter)."""
        if not self._busy:
            return False
        self._cancel.set()
        for event, _answer in list(self._confirms.values()):      # yanıt bekleyen soru varsa beklemesin
            event.set()
        self._status("Durduruluyor… (geçerli parti bitince)", "warn")
        return True


    # ── Sözlük editörü ───────────────────────────────────────────────────────
    def glossary_load(self, kind: str) -> List[List[str]]:
        data = read_json(GLOSSARY_DIR / GLOSSARY_FILES.get(kind, "glossary.json"), {})
        return [[str(k), str(v)] for k, v in data.items() if not str(k).startswith("_")]

    def glossary_save(self, kind: str, entries: List[List[str]]) -> Dict[str, Any]:
        path = GLOSSARY_DIR / GLOSSARY_FILES.get(kind, "glossary.json")
        meta = {k: v for k, v in read_json(path, {}).items() if str(k).startswith("_")}
        data = dict(meta)
        for pair in entries:
            if len(pair) == 2 and str(pair[0]).strip() and str(pair[1]).strip():
                data[str(pair[0]).strip()] = str(pair[1]).strip()
        write_json(path, data)
        return {"ok": True, "count": len(data) - len(meta)}

    # ── Canlı önizleme ───────────────────────────────────────────────────────
    def translate_text(self, text: str, source: str = "", target: str = "", model: str = "") -> Dict[str, Any]:
        """Uygulama içi metin çevirici (çok satırlı metin desteklenir)."""
        s = self._settings
        model, target, source = model or s["model"], target or s["target"], source or s["source"]
        label = MODEL_LABELS.get(model, model)
        if not (text or "").strip():
            return {"ok": False, "text": "", "latency": 0, "model": label}
        if model in TURKISH_ONLY_MODELS and target != "tr":
            return {"ok": False, "text": f"{label} yalnızca İngilizce → Türkçe çeviri yapabilir.", "latency": 0, "model": label}
        ok, result, latency = prov.translate_single_text(
            text=text, provider_id=model, target_lang=target, source_lang=source,
            nsfw_mode=bool(s["nsfw"]), log=self._log, max_tokens=4096, local_model=self._local_model_id(),
        )
        return {"ok": ok, "text": result, "latency": latency, "model": label}

    def preview(self, text: str) -> Dict[str, Any]:
        return self.translate_text(text)

    # ── Pencere ──────────────────────────────────────────────────────────────
    def win_minimize(self) -> None:
        if self._window:
            self._window.minimize()

    def win_maximize(self) -> None:
        if not self._window:
            return
        maximized = getattr(self._window, "_omni_max", False)
        (self._window.restore if maximized else self._window.maximize)()
        self._window._omni_max = not maximized

    def win_close(self) -> None:
        self._ui.window = None     # kapanırken yok edilmiş pencereye JavaScript gönderilmesin
        self.ocr_pin_stop(silent=True)
        try:
            import local_llm
            local_llm.SERVER.stop()   # dahili model sunucusu ekran kartı belleğini bırakır
        except Exception:
            swallowed.note("Yerel model sunucusunu kapatma")
        for win in list(self._ocr_win.values()):
            try:
                win.destroy()
            except Exception:        # pencere zaten kapanmış olabilir
                pass
        if self._window:
            try:
                self._window.destroy()
            except Exception:        # pencere zaten kapanmış olabilir
                pass


def create_ocr_windows(bridge: CapriBridge) -> Tuple[Dict[str, Any], Tuple[int, int], float]:
    """Ekran çevirisinin seçim, sonuç ve canlı çeviri pencereleri: gizli oluşturulur, kısayolla anında (≈10 ms) gösterilir."""
    import webview
    from ocr import monitor_rect
    screen = webview.screens[0]
    scale = monitor_rect(1)["width"] / max(1, screen.width)
    common = {"js_api": bridge, "frameless": True, "on_top": True, "hidden": True, "easy_drag": False}
    windows = {
        "select": webview.create_window(OCR_TITLES["select"], url=str(WEB_DIR / "ocr_select.html"), x=0, y=0,
                                        width=screen.width, height=screen.height, resizable=False,
                                        background_color="#000000", **common),
        "popup": webview.create_window(OCR_TITLES["popup"], url=str(WEB_DIR / "ocr_popup.html"), width=460, height=180,
                                       text_select=True, background_color="#1b1c1f", **common),
        "pin": webview.create_window(OCR_TITLES["pin"], url=str(WEB_DIR / "ocr_pin.html"), width=420, height=110,
                                     text_select=True, background_color="#1b1c1f", **common),
    }
    return windows, (screen.width, screen.height), scale


def main() -> None:
    import single_instance
    if not single_instance.acquire(APP_DIR, project_store.DATA_DIR):   # aynı Capri zaten açık: onu öne getir, ikinciyi açma
        single_instance.focus_existing(project_store.DATA_DIR)
        return
    html_file = WEB_DIR / "index.html"
    import webview
    if os.environ.get("CAPRI_DEBUG_PORT"):   # geliştirme: exe'nin arayüzünü dışarıdan test etmek için
        webview.settings["REMOTE_DEBUGGING_PORT"] = int(os.environ["CAPRI_DEBUG_PORT"])
    seed_user_files()
    refresh_web_cache(WEB_DIR, project_store.DATA_DIR / "webview", APP_VERSION)
    try:  # görev çubuğunda python yerine Capri simgesiyle ayrı grup
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Capri.GameTranslator")
    except Exception:
        swallowed.note("Görev çubuğu kimliği")

    bridge = CapriBridge()
    window = webview.create_window(
        title="Capri",
        url=str(html_file),
        js_api=bridge,
        width=1440,
        height=900,
        min_size=(1100, 700),
        frameless=True,
        easy_drag=False,
        text_select=True,
        background_color="#0c0d0f",
        hidden=bool(os.environ.get("CAPRI_HIDDEN")),   # yalnızca otomatik testler: pencere ekranda görünmez
    )
    bridge.set_window(window)

    bridge.set_ocr_factory(create_ocr_windows)
    window.events.closed += bridge.win_close
    webview.start(bridge._on_start, debug="--debug" in sys.argv, private_mode=False, http_port=free_ui_port() or None,
                  storage_path=str(project_store.DATA_DIR / "webview"))


if __name__ == "__main__":
    if "--apply-update" in sys.argv:          # güncelleme yardımcısı: pencere açmadan dosyaları değiştirir
        import update_install
        sys.exit(update_install.run_helper(sys.argv))
    if sys.argv[1:3] == ["-m", "rpycdec"]:   # exe'de sys.executable Capri.exe'dir: ikinci pencere açılmasın
        import runpy
        sys.argv = ["rpycdec", *sys.argv[3:]]
        runpy.run_module("rpycdec", run_name="__main__", alter_sys=True)
        sys.exit(0)
    main()
