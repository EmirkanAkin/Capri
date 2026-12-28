"""
Capri — Bilgisayardaki oyunları bulma
=====================================
`LibraryScan`, CapriBridge'in parçası: Steam, GOG ve kullanıcının seçtiği klasörlerde desteklenen oyunları arama.
"""
from __future__ import annotations

import threading
import traceback
from typing import Any, Dict, Optional

import project_store
from engine_catalog import ENGINE_LABELS
from library import ProjectLibrary
from project_store import thousands, write_json
from game_detect import detect_any_game_type, game_files_stamp, game_root_of, game_title_of, quick_line_count


class LibraryScan:
    # ── Oyun tarama ──────────────────────────────────────────────────────────
    def _scan_payload(self) -> Dict[str, Any]:
        dismissed = {ProjectLibrary.key(p) for p in self._settings.get("scan_dismissed", [])}
        found = [g for g in self._scan_found if ProjectLibrary.key(g["path"]) not in dismissed
                 and not self._library.get(g["path"])]
        for game in found:
            game["engine_label"] = ENGINE_LABELS.get(game["engine"], game["engine"])
        return {"running": self._scan_running, "found": found, "folders": self._settings.get("scan_folders", []),
                "on_start": bool(self._settings.get("scan_on_start"))}

    @staticmethod
    def _scan_line_count(game: Dict[str, Any], before: Optional[Dict[str, Any]]) -> None:
        """Önerinin yaklaşık satır sayısı. Oyunun ana dosyaları önceki taramadan beri değişmediyse (parmak izi aynı)
        oyun yeniden çözümlenmez, önceki sayı kullanılır."""
        stamp = game_files_stamp(game["path"], game["engine"]) or ""
        if stamp and before and before.get("stamp") == stamp and before.get("engine") == game["engine"] \
                and "lines" in before:
            game.update(lines=before["lines"], stamp=stamp)
            return
        game.update(lines=quick_line_count(game), stamp=stamp)

    def scan_games(self, manual: bool = True) -> bool:
        """Bilgisayardaki oyunları arka planda arar (salt okunur); bulunanlar öneri olarak listelenir."""
        if self._scan_running:
            return False
        self._scan_running = True
        self._ui.emit("scan", self._scan_payload())

        def work():
            import game_scanner
            earlier = {ProjectLibrary.key(g["path"]): g for g in self._scan_found if isinstance(g, dict) and g.get("path")}
            previous = set(earlier)
            try:
                parents, direct = game_scanner.scan_sources(self._settings.get("scan_folders", []))
                known = [p["path"] for p in self._library.list()]
                self._scan_found = game_scanner.scan(detect_any_game_type, game_root_of, game_title_of, parents, direct, known)
                for game in self._scan_found:
                    self._safely(lambda: self._scan_line_count(game, earlier.get(ProjectLibrary.key(game["path"]))))
                write_json(project_store.DATA_DIR / "scan.json", self._scan_found, indent=None)
            except Exception:
                self._safely(lambda: self._log(traceback.format_exc()))
            finally:
                self._scan_running = False
            payload = self._scan_payload()
            self._ui.emit("scan", payload)
            new = [g for g in payload["found"] if ProjectLibrary.key(g["path"]) not in previous]
            self._log(f"Oyun taraması: {len(payload['found'])} oyun bulundu, {len(new)} yeni.")
            if new:
                self._notify(f"{thousands(len(new))} yeni oyun bulundu", "Kütüphane sayfasından tek tıkla ekleyebilirsin.", "info", "search",
                             {"label": "Göster", "page": "library"})
            elif manual and not payload["found"]:
                self._toast("Yeni oyun bulunamadı. Oyunların başka bir yerdeyse klasör ekleyebilirsin.", "info")

        threading.Thread(target=work, daemon=True, name="oyun-tarama").start()
        return True

    def scan_add(self, path: str) -> Optional[Dict[str, Any]]:
        game = next((g for g in self._scan_found if ProjectLibrary.key(g["path"]) == ProjectLibrary.key(path)), None)
        if not game:
            return None
        item = self._library.upsert(game["path"], title=game["title"], engine=game["engine"], status="new")
        self._load_art_async(item)
        self._emit_stats()
        self._ui.emit("scan", self._scan_payload())
        return self._project_payload(item)

    def scan_dismiss(self, path: str) -> Dict[str, Any]:
        """Öneriyi gizler; sonraki taramalarda da gösterilmez."""
        self.update_settings({"scan_dismissed": [*self._settings.get("scan_dismissed", []), path]})
        return self._scan_payload()

    def scan_pick_folder(self) -> Optional[Dict[str, Any]]:
        import webview
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER) if self._window else None
        if not result:
            return None
        folders = [*self._settings.get("scan_folders", [])]
        if result[0] not in folders:
            self.update_settings({"scan_folders": [*folders, result[0]]})
        self.scan_games(True)
        return self._scan_payload()

    def scan_remove_folder(self, folder: str) -> Dict[str, Any]:
        self.update_settings({"scan_folders": [f for f in self._settings.get("scan_folders", []) if f != folder]})
        return self._scan_payload()
