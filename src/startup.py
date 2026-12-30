"""
Capri — Açılış işleri ve güncelleme
===================================
`Startup`, CapriBridge'in parçası: pencere hazır olunca yapılanlar (kısayollar, motorları önceden yükleme, tarama,
güncellenen oyunları fark etme) ve uygulamanın kendi güncellemesi (updater).
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import swallowed
from paths import APP_DIR, FROZEN, ICON_FILE
from project_store import thousands
from user_errors import UserError
from game_detect import game_files_stamp


class Startup:
    # ── Güncelleme ───────────────────────────────────────────────────────────
    def _update_repo(self) -> str:
        import updater
        return (self._settings.get("update_repo") or "").strip() or updater.default_repo()

    def check_update(self, manual: bool = False) -> Dict[str, Any]:
        """Son sürümü kontrol eder. manual=False: açılıştaki sessiz kontrol (yalnızca yeni sürüm varsa bildirir)."""
        import updater
        repo = self._update_repo()
        if not repo:
            info: Dict[str, Any] = {"available": False, "error": "Bu derlemede güncelleme kaynağı tanımlı değil."}
        else:
            try:
                info = updater.check(self._app_version, repo)
            except Exception as exc:
                info = {"available": False, "error": f"Sunucuya ulaşılamadı ({type(exc).__name__})."}
        info.update(current=self._app_version, can_apply=FROZEN and bool(info.get("asset")))
        self._update_info = info
        self._ui.emit("update", info)
        if info.get("available") and not manual:
            self._notify(f"Yeni sürüm hazır: {info['latest']}", "Değişiklikleri görmek ve tek tıkla kurmak için Güncelle'ye bas.",
                         "info", "download", {"label": "Güncelle", "update": True})
        return info

    def apply_update(self) -> bool:
        """Güncelleme penceresinden çağrılır: indir (ilerlemeli) → kapat → dosyaları değiştir → yeniden aç."""
        def task():
            try:
                install()
            except Exception:
                self._ui.emit("update_progress", None)   # pencere kilitli kalmasın
                raise

        def install():
            import subprocess
            import updater
            info = getattr(self, "_update_info", None) or self.check_update(manual=True)
            if not info.get("available") or not info.get("asset"):
                raise UserError("Kurulacak bir güncelleme yok.")
            if not FROZEN:
                raise UserError("Kaynak koddan çalışıyorsun; güncellemek için 'git pull' kullan.")
            self._status(f"Capri {info['latest']} indiriliyor…")
            sent = [0]

            def report(done: int, total: int) -> None:   # en fazla MB başına bir olay
                if done - sent[0] >= 1 << 20 or done == total:
                    sent[0] = done
                    self._ui.emit("update_progress", {"done": done, "total": total})

            staged = updater.stage(info["asset"], info["latest"], log=self._log, progress=report,
                                   expected_size=int(info.get("asset_size") or 0), digest=info.get("asset_digest", ""))
            helper = staged / Path(sys.executable).name
            if not helper.exists():
                raise UserError("İndirilen paket eksik; güncelleme uygulanmadı. Daha sonra tekrar dene.")
            self._ui.emit("update_progress", {"installing": True})
            # Yeni sürümün kendi exe'si dosyaları değiştirir: konsol penceresi açılmaz, hata olursa geri alınır
            subprocess.Popen([str(helper), "--apply-update", "--pid", str(os.getpid()), "--target", str(APP_DIR),
                              "--from", self._app_version, "--to", str(info["latest"])], cwd=str(staged), close_fds=True,
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            time.sleep(1.5)
            self.win_close()
            threading.Timer(5.0, lambda: os._exit(0)).start()   # açık kalan bir iş parçacığı kapanışı geciktirmesin

        return self._run_task("Güncelleme", task)

    def _on_start(self) -> None:
        """Pencereler açıldıktan sonra: OCR pencerelerini hazırla, kısayolları kaydet."""
        from ocr import set_window_icon
        try:
            set_window_icon("Capri", ICON_FILE)
        except Exception as exc:
            self._log(f"Uygulama simgesi ayarlanamadı: {exc}")
        if self._ocr_wanted():
            self._ocr_ready()
        try:
            self._setup_hotkeys()
        except Exception as exc:
            self._log(f"Kısayollar kaydedilemedi: {exc}")
        try:
            self._bind_drop()
        except Exception as exc:
            self._log(f"Sürükle-bırak etkinleştirilemedi: {exc}")
        if self._settings.get("update_check") and self._update_repo():
            threading.Thread(target=self.check_update, daemon=True).start()
        threading.Thread(target=self._preload_engines, daemon=True, name="preload").start()
        threading.Thread(target=self._scan_on_start, daemon=True, name="scan-start").start()
        threading.Thread(target=self._watch_half_jobs, daemon=True, name="half-price").start()
        self._report_update_result()

    def _report_update_result(self) -> None:
        """Güncelleme yardımcısının bıraktığı sonucu bildirir; artıkları temizler."""
        import update_install
        result = update_install.take_result()
        if not result:
            return
        if result.get("ok"):
            self._notify(f"Capri {result.get('to', self._app_version)} sürümüne güncellendi",
                         "Yenilikleri görmek için güncelleme penceresini aç.", "ok", "download", {"label": "Yenilikler", "update": True})
        elif result.get("interrupted"):
            self._notify("Güncelleme yarıda kalmıştı", "Güncelleme bitmeden Capri ya da bilgisayar kapanmış. Önceki sürüm geri "
                         "yüklendi; güncellemeyi yeniden başlatabilirsin.", "warn", "undo")
        elif result.get("stuck"):
            self._notify("Güncelleme geri alınamadı", "Capri'nin bazı dosyaları kullanımda. Bilgisayarı yeniden başlatıp "
                         "Capri'yi aç; geri alma o zaman tamamlanır.", "error", "alert", {"label": "Teknik günlük", "page": "log"})
            self._log(f"Güncelleme geri alınamadı: {result.get('error')}")
        else:
            self._notify("Güncelleme uygulanamadı", f"Önceki sürüm olduğu gibi duruyor. Ayrıntı: {result.get('error', '')}",
                         "error", "alert", {"label": "Teknik günlük", "page": "log"})
            self._log(f"Güncelleme hatası: {result.get('error')}")

    @staticmethod
    def _preload_engines() -> None:
        """İlk oyun açılışı beklemesin: ağır motor modülleri arayüz açıldıktan sonra arka planda yüklenir."""
        time.sleep(1.5)
        for module in ("engine_unity", "engine_renpy", "engine_unreal", "engine_rpgmaker", "engine_kag", "engine_godot",
                       "engine_wolf", "engine_rpgm2k"):
            try:
                __import__(module)
            except Exception:
                swallowed.note("Motoru önden yükleme", module)

    def _scan_on_start(self) -> None:
        time.sleep(3.0)    # açılış bitsin, arayüz yanıt versin
        self._safely(self._check_library_updates)
        if self._settings.get("scan_on_start") and not self._busy:
            self.scan_games(False)

    def _check_library_updates(self) -> List[str]:
        """Çevrilmiş oyunlardan dosyaları çeviriden sonra değişenler (ör. Steam güncellemesi): tek bildirimle haber
        verilir, durumları düzeltilir; böylece eski yedekler yeni dosyaların üzerine "orijinal" diye geri yüklenmez."""
        changed = []
        for item in self._library.list():
            path, stamp = item.get("path"), item.get("files_stamp")
            if item.get("status") != "translated" or not stamp or not path or not Path(path).is_dir():
                continue
            current = game_files_stamp(path, str(item.get("engine") or ""))
            if current and current != stamp:
                self._library.upsert(path, touch=False, status="analyzed", files_changed_at=time.time(),
                                     last_action="Oyun güncellenmiş", last_action_at=time.time())
                self._emit_project(path)
                changed.append(str(item.get("title") or Path(path).name))
        if changed:
            names = ", ".join(changed[:3]) + ("…" if len(changed) > 3 else "")
            self._log(f"Çeviriden sonra dosyaları değişen oyunlar: {', '.join(changed)}")
            self._notify(f"{thousands(len(changed))} oyun güncellenmiş",
                         f"{names}: oyunu açıp 'Çeviriyi yeniden uygula'ya bas (önbellekteki satırlar ücretsiz, "
                         "yalnızca yeni satırlar çevrilir).", "warn", "alert",
                         {"label": "Kütüphane", "page": "library"})
        return changed
