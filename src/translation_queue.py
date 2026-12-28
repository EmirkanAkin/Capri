"""
Capri — Toplu çeviri
====================
`TranslationQueue`, CapriBridge'in parçası: kitaplıktan seçilen oyunları sırayla çevirme.
"""
from __future__ import annotations

import time
import traceback
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from engine_common import TranslationCancelled
from half_price import Waiting
from library import ProjectLibrary
from progress import LiveEta
from project_store import thousands
from user_errors import describe_error, UserError


class TranslationQueue:
    def queue_state(self) -> Dict[str, Any]:
        with self._queue_lock:
            return {"items": [dict(item) for item in self._queue], "running": self._queue_running}

    def _queue_update(self, item: Dict[str, Any], **fields: Any) -> None:
        with self._queue_lock:
            item.update(fields)
        self._emit_queue()

    def _next_waiting(self) -> Optional[Dict[str, Any]]:
        """Sıradaki bekleyen oyun: her turda güncel listeden seçilir (çıkarılan oyun seçilmez, eklenen seçilir)."""
        with self._queue_lock:
            return next((i for i in self._queue if i["state"] == "waiting"), None)

    def _emit_queue(self) -> None:
        self._ui.emit("queue", self.queue_state())

    def queue_add(self, paths: List[str]) -> Dict[str, Any]:
        """Kütüphanedeki oyunları sıraya ekler (aynı oyun iki kez eklenmez)."""
        with self._queue_lock:
            queued = {ProjectLibrary.key(item["path"]) for item in self._queue}
            for path in paths or []:
                item = self._library.get(path)
                if not item or ProjectLibrary.key(item["path"]) in queued:
                    continue
                queued.add(ProjectLibrary.key(item["path"]))
                self._queue.append({"path": item["path"], "title": item.get("title") or Path(item["path"]).name,
                                    "state": "waiting", "note": ""})
        self._emit_queue()
        return self.queue_state()

    def queue_remove(self, path: str) -> Dict[str, Any]:
        key = ProjectLibrary.key(path)
        with self._queue_lock:
            self._queue[:] = [i for i in self._queue if ProjectLibrary.key(i["path"]) != key or i["state"] == "running"]
        self._emit_queue()
        return self.queue_state()

    def queue_clear(self) -> Dict[str, Any]:
        """Bitmiş ve bekleyen satırları temizler (çevrilmekte olan kalır)."""
        with self._queue_lock:
            self._queue[:] = [i for i in self._queue if i["state"] == "running"]
        self._emit_queue()
        return self.queue_state()

    def queue_start(self) -> bool:
        """Sıradaki oyunları teker teker çevirir. Bir oyunda hata olursa not düşülüp sonrakine geçilir; "Durdur"
        bütün sırayı durdurur (çevrilen satırlar kaybolmaz, kalan oyunlar sırada bekler)."""
        if self._next_waiting() is None:
            self._toast("Sırada bekleyen oyun yok.", "warn")
            return False

        def task():
            self._queue_running = True
            done = failed = skipped = 0
            try:
                while not self._cancel.is_set():
                    item = self._next_waiting()
                    if item is None:
                        break
                    outcome, note = self._queue_one(item)
                    self._queue_update(item, state=outcome, note=note)
                    done += outcome == "done"
                    failed += outcome == "failed"
                    skipped += outcome == "skipped"
                    if outcome == "waiting":          # kullanıcı durdurdu
                        raise TranslationCancelled()
            finally:
                self._queue_running = False
                self._emit_queue()
            parts = [f"{thousands(done)} oyun çevrildi"] + ([f"{thousands(failed)} hata"] if failed else []) + \
                    ([f"{thousands(skipped)} atlandı"] if skipped else [])
            self._status("Toplu çeviri bitti", "ok" if not failed else "warn")
            self._notify("Toplu çeviri bitti", " · ".join(parts), "ok" if not failed else "warn", "check",
                         {"label": "Kütüphane", "page": "library"})
            self._safely(lambda: self._attention("done", "Toplu çeviri bitti", " · ".join(parts)))

        return self._run_task("Toplu çeviri", task)

    def _queue_one(self, item: Dict[str, Any]) -> Tuple[str, str]:
        """Sıradaki bir oyunu açar, analiz eder ve çevirir: (durum, not)."""
        path = item["path"]
        if not Path(path).is_dir():
            return "failed", "Oyun klasörü bulunamadı"
        current = self._library.get(path) or {}
        if current.get("status") == "translated":
            return "skipped", "Zaten çevrilmiş"
        self._queue_update(item, state="running", note="")
        self._queue_last_ask = ""
        self._eta, self._eta_prior, self._translating = LiveEta(), None, False
        self._ui.clear_progress()
        try:
            self._select_game(path)
            self._emit_project(self._game["root"])
            self._ui.emit("analyzing", {"active": True, "path": self._game["root"]})
            try:
                analysis = self._analyze_now(self._game)
            finally:
                self._ui.emit("analyzing", {"active": False, "path": self._game["root"]})
            self._ui.emit("analysis", analysis)
            self._translate_game()
        except Waiting as wait:
            self._half_waiting(wait)
            return "skipped", "Yarı fiyatlı isteğin yanıtı bekleniyor"
        except TranslationCancelled:
            if self._cancel.is_set():
                if self._translating and self._game:
                    self._library.upsert(self._game["root"], status="paused", last_action="Çeviri durduruldu",
                                         last_action_at=time.time())
                    self._emit_project(self._game["root"])
                return "waiting", "Durduruldu"
            asked = self._queue_last_ask
            return "skipped", f"Onay verilmedi: {asked}" if asked else "Onay verilmedi"
        except UserError as exc:
            self._log(f"Toplu çeviri: {item['title']} — {exc}")
            self._library.upsert(path, status="error", last_action="Çeviri başarısız", last_action_at=time.time())
            return "failed", str(exc)
        except Exception as exc:
            self._safely(lambda: self._log(traceback.format_exc()))
            self._library.upsert(path, status="error", last_action="Çeviri başarısız", last_action_at=time.time())
            return "failed", describe_error(exc).get("title") or str(exc)
        finally:
            self._translating = False
            self._safely(lambda: self._emit_project(path))
        after = self._library.get(path) or {}
        if after.get("status") == "translated":
            return "done", ""
        if after.get("unwritten"):
            return "failed", f"{thousands(len(after['unwritten']))} dosya yazılamadı"
        if after.get("last_action") == "BepInEx kuruldu":
            return "skipped", "BepInEx kuruldu; oyunu bir kez açıp kapattıktan sonra yeniden çevir"
        return "skipped", "Yazılacak satır yok"
