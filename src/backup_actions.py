"""
Capri — Yedekler sayfası
========================
`BackupActions`, CapriBridge'in parçası: oyunun yedeklerini listeleme ve orijinale dönme.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List

from backup_system import FILES_IN_USE, list_game_backups, restore_game_backup
from project_store import read_json, thousands
from user_errors import UserError


class BackupActions:
    # ── Yedekler ─────────────────────────────────────────────────────────────
    def list_backups(self) -> List[Dict[str, Any]]:
        if not self._game:
            return []
        import rgss_archive
        import wolf_archive
        root = Path(self._game["root"])
        if not self._busy:                 # yazma sürerken dosyalar zaten değişir: güncelleme sanılmasın
            self._game_updated(self._game)
        changed_at = (self._library.get(root) or {}).get("files_changed_at") or 0
        items = []
        if rgss_archive.is_unpacked(root):
            manifest = read_json(root / rgss_archive.MANIFEST, {})
            archive = root / rgss_archive.BACKUP_DIR / manifest.get("archive", "")
            items.append({"path": str(archive.parent), "engine": "Şifreli arşiv", "archive": manifest.get("archive", ""),
                          "date": time.strftime("%d.%m.%Y %H:%M", time.localtime((root / rgss_archive.MANIFEST).stat().st_mtime)),
                          "files": len(manifest.get("extracted", [])), "size": archive.stat().st_size if archive.exists() else 0,
                          "zip": False})
        if wolf_archive.is_unpacked(root):
            manifest = read_json(root / wolf_archive.MANIFEST, {})
            kept = [root / wolf_archive.BACKUP_DIR / rel for rel in manifest.get("archives", [])]
            items.append({"path": str(root / wolf_archive.BACKUP_DIR), "engine": "Şifreli arşiv",
                          "archive": ", ".join(Path(rel).name for rel in manifest.get("archives", [])),
                          "date": time.strftime("%d.%m.%Y %H:%M", time.localtime((root / wolf_archive.MANIFEST).stat().st_mtime)),
                          "files": len(manifest.get("extracted", [])),
                          "size": sum(p.stat().st_size for p in kept if p.exists()), "zip": False})
        return items + [
            {
                "path": str(b.path), "engine": b.engine, "date": b.date_str,
                "files": b.file_count, "size": b.size_bytes, "zip": b.is_zip, "old": self._old_version(b, changed_at),
            }
            for b in list_game_backups(root)
        ]

    def restore_archive(self) -> bool:
        def task():
            import rgss_archive
            game = self._require_game()
            if not self._ask("Şifreli arşivi geri koy",
                             "Açılan dosyalar silinip orijinal arşiv geri konacak. Devam edilsin mi?"):
                return
            import wolf_archive
            root = Path(game["root"])
            removed = 0
            if wolf_archive.is_unpacked(root):
                removed += wolf_archive.restore(root, log=self._log)
            if rgss_archive.is_unpacked(root):
                removed += rgss_archive.restore(root, log=self._log)
            game.update(info=None, texts=None, analysis=None)
            self._library.upsert(game["root"], status="restored", last_action="Orijinal arşiv geri konuldu", last_action_at=time.time())
            self._emit_project(game["root"])
            self._notify("Arşiv geri konuldu", f"{game['title']} · {thousands(removed)} açılmış dosya kaldırıldı", "ok", "undo")
            self._ui.emit("backups", self.list_backups())

        return self._run_task("Arşivi geri koyma", task)

    def restore_backup(self, path: str = "") -> bool:
        def task():
            game = self._require_game()
            backups = list_game_backups(Path(game["root"]))
            if not backups:
                raise UserError("Bu oyun için kayıtlı yedek bulunamadı.")
            chosen = next((b for b in backups if str(b.path) == path), None) if path else backups[0]
            if not chosen:
                raise UserError("Seçilen yedek bulunamadı.")
            updated = self._game_updated(game)                   # eski sürümün yedeği yeni sürümü bozmasın
            old = self._old_version(chosen, (self._library.get(game["root"]) or {}).get("files_changed_at") or 0)
            updated = updated and not path                       # listeden seçilen yedek olduğu gibi yüklenir
            if not self._ask("Yedeği geri yükle",
                             "Oyun son çeviriden sonra güncellenmiş. Yalnızca içinde çeviri kalan dosyalar orijinaline "
                             "dönecek; güncellemenin getirdiği dosyalara dokunulmayacak. Devam edilsin mi?" if updated else
                             "Bu yedek oyunun güncellenmeden önceki sürümünden. Geri yüklersen eski dosyalar yenilerin "
                             "üzerine yazılır ve oyun bozulabilir. Yine de devam edilsin mi?" if old else
                             f"{chosen.date_str} tarihli yedek ({chosen.file_count} dosya) oyun klasörüne geri "
                             "yüklenecek. Devam edilsin mi?"):
                return
            if updated:
                ok, count, msg = True, self._keep_update(game, self._library.get(game["root"]) or {}), ""
            else:
                ok, count, msg = restore_game_backup(chosen, Path(game["root"]), log=self._log)
            if not ok:
                raise (UserError if msg == FILES_IN_USE or msg.startswith("Yedek doğrulanamadı") else RuntimeError)(msg)
            game["texts"] = None
            game["analysis"] = None
            self._library.upsert(game["root"], status="restored", last_action="Orijinal dosyalara dönüldü", last_action_at=time.time())
            self._emit_project(game["root"])
            self._status(f"Yedek geri yüklendi: {count} dosya.", "ok")
            self._notify("Yedek geri yüklendi", f"{game['title']} · {count} dosya orijinal hâline döndü", "ok", "undo")
            self._ui.emit("backups", self.list_backups())

        return self._run_task("Geri yükleme", task)
