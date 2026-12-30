"""
Capri — Arayüz olay kanalı
==========================
Python tarafındaki olayları (günlük, ilerleme, bildirim) toplayıp arayüze tek çağrıda iletir; teknik günlüğü dosyaya yazar.
"""
from __future__ import annotations

import json
import queue
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import secrets_store


class UiChannel:
    """
    Python → JavaScript olaylarını toplar ve tek çağrıda iletir. Boştayken uyur; olay gelince en geç 40 ms'de
    gönderir. Binlerce log satırı veya ilerleme güncellemesi arayüzü dondurmaz.
    """
    LOG_LIMIT = 1 << 20    # teknik günlük dosyası bu boyutu geçince bir öncekinin yerine taşınır

    def __init__(self):
        self.window = None
        self.log_file: Optional[Path] = None
        self._queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self._progress: Optional[Dict[str, Any]] = None
        self._lock = threading.Lock()
        self._wake = threading.Event()
        threading.Thread(target=self._loop, daemon=True, name="ui-channel").start()

    def emit(self, event: str, payload: Any = None) -> None:
        self._queue.put((event, payload))
        self._wake.set()

    def log(self, message: Any) -> None:
        text = secrets_store.redact(str(message))
        try:
            print(f"[Capri] {text}")
        except Exception:           # günlük yazmak hiçbir koşulda işi düşürmemeli
            pass
        self._queue.put(("log", text))
        self._wake.set()

    def progress(self, payload: Dict[str, Any]) -> None:
        with self._lock:
            self._progress = payload
        self._wake.set()

    def clear_progress(self) -> None:
        with self._lock:
            self._progress = None

    def _write_log_file(self, lines: List[str]) -> None:
        if not self.log_file or not lines:
            return
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            if self.log_file.exists() and self.log_file.stat().st_size > self.LOG_LIMIT:
                self.log_file.replace(self.log_file.with_suffix(".old.log"))
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            with self.log_file.open("a", encoding="utf-8", errors="replace") as handle:
                handle.writelines(f"{stamp} {line}\n" for line in lines)
        except OSError:
            pass

    def _loop(self) -> None:
        while True:
            self._wake.wait()
            time.sleep(0.04)   # aynı anda gelen olayları tek çağrıda topla
            self._wake.clear()
            events: List[Dict[str, Any]] = []
            logs: List[str] = []
            written: List[str] = []
            while True:
                try:
                    event, payload = self._queue.get_nowait()
                except queue.Empty:
                    break
                if event == "log":
                    logs.append(payload)
                    written.append(payload)
                    continue
                if logs:
                    events.append({"e": "log", "d": logs})
                    logs = []
                events.append({"e": event, "d": payload})
            if logs:
                events.append({"e": "log", "d": logs})
            self._write_log_file(written)
            with self._lock:
                if self._progress is not None:
                    events.append({"e": "progress", "d": self._progress})
                    self._progress = None
            if events and self.window is not None:
                script = f"window.OT && OT.receive({json.dumps(events, ensure_ascii=False)})"
                try:
                    runner = getattr(self.window, "run_js", None) or self.window.evaluate_js
                    runner(script)
                except Exception:       # pencere kapanıyor (günlüğe yazmak da buradan geçer)
                    pass
