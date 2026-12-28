"""
Capri — Yama paylaşımı ve hata raporu
=====================================
`PatchSharing`, CapriBridge'in parçası: çeviriyi .capripatch dosyası ya da tek başına çalışan yama olarak dışa aktarma,
yama içe aktarma, sorun bildirirken eklenecek tanılama dosyası.
"""
from __future__ import annotations

import json
import re
import time
import zipfile
from pathlib import Path
from typing import List, Optional, Tuple

import project_store
import secrets_store
from backup_system import list_game_backups
from engine_catalog import ENGINE_LABELS, MODEL_LABELS
from languages import renpy_language_name
from paths import FROZEN
from project_store import read_json, thousands

PATCH_SUFFIX = ".capripatch"


class PatchSharing:
    # ── Yama paylaşımı ───────────────────────────────────────────────────────
    def export_patch(self) -> Optional[str]:
        import webview
        game = self._require_game() if self._game else None
        if not game:
            self._toast("Önce bir proje aç.", "warn")
            return None
        cache_path = self._cache_path()
        cache = read_json(cache_path, {})
        if not cache:
            self._notify("Dışa aktarılacak çeviri yok", f"{MODEL_LABELS[self._settings['model']]} önbelleği boş.", "warn", "alert")
            return None
        safe = re.sub(r"[^\w\- ]+", "", game["title"]).strip() or "oyun"
        result = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=f"{safe}_{self._settings['target']}{PATCH_SUFFIX}",
                                                 file_types=("Capri yaması (*.capripatch)",)) if self._window else None
        if not result:
            return None
        target = Path(result if isinstance(result, str) else result[0])
        manifest = {"app": "Capri", "version": self._app_version, "title": game["title"], "engine": game["type"],
                    "model": self._settings["model"], "target": self._settings["target"], "lines": len(cache),
                    "created": time.strftime("%Y-%m-%d %H:%M")}
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            archive.writestr("translations.json", json.dumps(cache, ensure_ascii=False))
        self._notify("Yama dışa aktarıldı", f"{thousands(len(cache))} satır · {target.name}", "ok", "archive",
                     {"label": "Klasörü aç", "path": str(target.parent)})
        return str(target)


    def save_diagnostics(self) -> Optional[str]:
        """Hata bildirimi için tanı paketi (zip): günlüğün sonu, ayarlar (gizli alanlar çıkarılmış), sürüm/sistem bilgisi
        ve açık projenin analiz özeti. API anahtarları zaten ayarlarda değil, Windows Kimlik Bilgisi Yöneticisi'ndedir."""
        import webview
        result = self._window.create_file_dialog(webview.FileDialog.SAVE,
                                                 save_filename=f"capri-tani-{time.strftime('%Y%m%d-%H%M')}.zip",
                                                 file_types=("Zip (*.zip)",)) if self._window else None
        if not result:
            return None
        target = Path(result if isinstance(result, str) else result[0])
        self._write_diagnostics(target)
        self._notify("Tanı paketi kaydedildi", "Hata bildirirken bu dosyayı ekle. API anahtarları içermez.", "ok", "archive",
                     {"label": "Klasörü aç", "path": str(target.parent)})
        return str(target)

    def _write_diagnostics(self, target: Path) -> Path:
        import platform
        secret = re.compile(r"key|token|secret|password", re.IGNORECASE)
        settings = {k: ("<gizli>" if secret.search(k) else v) for k, v in self._settings.items()}
        info = [f"Capri {self._app_version}", f"Windows: {platform.platform()}", f"Python: {platform.python_version()}",
                f"Exe: {'evet' if FROZEN else 'hayır (kaynak kod)'}",
                f"Ekran kartı: {(self._gpu or {}).get('name', '?')} {(self._gpu or {}).get('detail', '')}",
                f"Proje sayısı: {len(self._library.list())}"]
        game = self._game
        if game:
            analysis = game.get("analysis") or {}
            info += ["", f"Açık proje motoru: {game.get('type')}", f"Satır: {analysis.get('lines')}",
                     *[f"Not: {n}" for n in analysis.get("notes", [])[:20]],
                     *[f"Öneri: {a.get('text')}" for a in analysis.get("advice", [])[:10]],
                     *[f"Oyun içi hata: {e['file']}:{e['line']} {e['message']}" for e in analysis.get("runtime_errors", [])[:10]]]
            check = game.get("compile_check")
            if check:
                info += [f"Derleme denetimi: çalıştı={check.get('ran')} temiz={check.get('ok')} "
                         f"geri alınan={check.get('reverted')} kalan hata={len(check.get('errors') or [])}"]
            entry = self._library.get(game["root"]) or {}
            info += [f"Durum: {entry.get('status')} · son işlem: {entry.get('last_action')}",
                     f"Oyunda kutu görünen harfler: {entry.get('runtime_missing') or '-'}"]
        log_file = project_store.DATA_DIR / "capri.log"
        log_tail = b""
        if log_file.exists():
            with open(log_file, "rb") as handle:
                handle.seek(max(0, log_file.stat().st_size - 2_000_000))
                log_tail = handle.read()
        home = str(Path.home())
        for variant in {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}:   # kullanıcı adı pakete girmesin
            log_tail = log_tail.replace(variant.encode("utf-8"), b"%USERPROFILE%")
        log_tail = secrets_store.redact(log_tail.decode("utf-8", "replace")).encode("utf-8")
        settings = json.loads(json.dumps(settings, ensure_ascii=False).replace(json.dumps(home)[1:-1], "%USERPROFILE%"))
        target.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("bilgi.txt", "\n".join(str(line) for line in info))
            archive.writestr("ayarlar.json", json.dumps(settings, ensure_ascii=False, indent=2))
            archive.writestr("capri.log", log_tail)
        return target

    def export_standalone_patch(self) -> Optional[str]:
        """Capri kurulu olmayanların da tek tıkla uygulayıp geri alabileceği yama (zip): çevirinin değiştirdiği ve
        eklediği dosyalar + uygulama / geri alma betikleri."""
        import webview
        import standalone_patch
        if not self._game:
            self._toast("Önce bir proje aç.", "warn")
            return None
        root = Path(self._game["root"])
        entries = self._standalone_entries(root)
        if not entries:
            self._notify("Paylaşılacak çeviri yok",
                         "Yama, çevirinin oyunda değiştirdiği dosyalardan oluşur; önce oyunu çevir.", "warn", "alert")
            return None
        name = standalone_patch.folder_name(self._game["title"])
        result = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=f"{name}.zip",
                                                 file_types=("Zip arşivi (*.zip)",)) if self._window else None
        if not result:
            return None
        target = standalone_patch.build(root, entries, Path(result if isinstance(result, str) else result[0]),
                                        self._game["title"], self._app_version, self._log)
        if target:
            self._notify("Capri'siz yama hazır", f"{thousands(len(entries))} dosya · {target.name}", "ok", "archive",
                         {"label": "Klasörü aç", "path": str(target.parent)})
        return str(target) if target else None

    def _standalone_entries(self, root: Path) -> List[Tuple[str, str]]:
        import standalone_patch
        if self._game.get("type") == "renpy":
            from engine_renpy import analyze_game
            info = analyze_game(root, lambda _m: None, language=renpy_language_name(self._settings["target"]))
            originals: List[str] = []
            backups = sorted((root / "_turkish_backups").glob("turkish_backup_*.zip"))
            if backups:                                     # en eski yedek: çeviriden önce oyunda olan dosyalar
                try:
                    with zipfile.ZipFile(backups[0]) as z:
                        originals = [n.replace("\\", "/") for n in z.namelist()]
                except (OSError, zipfile.BadZipFile):
                    originals = []
            files = [p for p in info.tl_dir.rglob("*") if p.is_file()] if info.tl_dir.exists() else []
            support = info.support_file
            files += [p for p in (support, support.with_suffix(".rpyc")) if p.is_file()]
            return standalone_patch.from_paths(root, files, originals)
        backups = [b.path for b in reversed(list_game_backups(root))]
        return standalone_patch.from_backups(root, backups)

    def import_patch(self) -> bool:
        import webview
        if not self._game:
            self._toast("Önce yamanın ait olduğu oyunu aç.", "warn")
            return False
        result = self._window.create_file_dialog(webview.FileDialog.OPEN,
                                                 file_types=("Capri yaması (*.capripatch;*.omnipatch;*.zip)",)) if self._window else None
        if not result:
            return False
        return self._apply_patch_file(Path(result[0]))

    def _apply_patch_file(self, path: Path) -> bool:
        """
        Yama dosyasındaki çevirileri açık oyunun önbelleğine ekler (oyuna yazmak için çeviri başlatılır).
        Yama başkasından gelmiş olabilir: her satır motorun etiket kuralıyla kaynağa göre denetlenir; yeni etiket, kod,
        bağlantı ya da fazladan satır sonu ekleyen satırlar alınmaz (bkz. patch_safety).
        """
        import patch_safety
        try:
            manifest, translations = patch_safety.read_patch(path)
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            self._notify("Yama okunamadı", "Dosya geçerli bir Capri yaması değil.", "error", "alert")
            return False
        if manifest.get("engine") != self._game["type"]:
            self._notify("Yama bu oyuna uymuyor",
                         f"Yama {ENGINE_LABELS.get(manifest.get('engine'), '?')} için, açık oyun {ENGINE_LABELS[self._game['type']]}.",
                         "error", "alert")
            return False
        safe, rejected = patch_safety.filter_translations(translations, self._game["type"])
        cache_path = self._cache_path()
        self._commit_edits(cache_path, read_json(cache_path, {}), safe, "Yama içe aktarma", done=())
        title = str(manifest.get("title", ""))[:120]
        self._notify("Yama içe aktarıldı",
                     f"{thousands(len(safe))} satır ({title}). 'Çeviriyi başlat' ile oyuna uygula — "
                     "bu satırlar için API harcanmaz.", "ok", "archive")
        if rejected:
            self._notify(f"{thousands(rejected)} satır alınmadı",
                         "Bu satırlar kaynakta olmayan etiket, kod ya da bağlantı ekliyordu; alınmadı.", "warn", "shield")
        self._ui.emit("stats", self.get_stats())
        return True
