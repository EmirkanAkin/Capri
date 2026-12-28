"""
Capri — Oyunu başlatma ve onarma
================================
`GameLaunch`, CapriBridge'in parçası: oyunu Capri'den açma, oyunun hata günlüğünü okuyup onarma, Unity eklentisi
(BepInEx) ve yedek font kurma.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, Optional

from languages import renpy_language_name
from project_store import read_json, thousands
from user_errors import UserError


class GameLaunch:
    def _game_executable(self, game: Dict[str, Any]) -> Optional[Path]:
        info, root = game.get("info"), Path(game["root"])
        for attr in ("executable", "exe_path"):
            path = getattr(info, attr, None)
            if path and Path(path).is_file():
                return Path(path)
        skip = ("unins", "crash", "unitycrash", "notification_helper", "updater", "setup", "vc_redist", "dxsetup")
        candidates = [p for p in root.glob("*.exe") if not p.name.lower().startswith(skip)]
        preferred = [p for p in candidates if p.stem.lower() in ("game", "nw")] or candidates
        return sorted(preferred, key=lambda p: -p.stat().st_size)[0] if preferred else None

    def _check_runtime_errors(self, game: Dict[str, Any], analysis: Dict[str, Any], current: Dict[str, Any]) -> None:
        """Çeviriden sonra oyunun kaydettiği hatalar öneri olarak gösterilir. Ren'Py'de (traceback.txt) hatayı veren çeviri
        satırı bellidir ve tek tıkla düzeltilir; diğer motorlarda kaydın kendisi bildirilir (runtime_log)."""
        analysis.pop("runtime_errors", None)
        analysis["advice"] = [a for a in (analysis.get("advice") or []) if a.get("kind") != "game-log"]
        if current.get("status") != "translated":
            return
        if game["type"] != "renpy":
            if game["type"] == "unity":
                self._check_unity_glyphs(game, analysis, current)
            self._safely(lambda: self._check_game_log(game, analysis, current))
            return
        from renpy_compile import runtime_translation_errors
        since = max(float(current.get("translated_at") or 0), float(current.get("runtime_fixed_at") or 0))
        errors = runtime_translation_errors(Path(game["root"]), renpy_language_name(self._settings["target"]), since)
        analysis["advice"] = [a for a in (analysis.get("advice") or []) if a.get("action") != "fix-runtime"]
        if not errors:
            return
        analysis["runtime_errors"] = errors
        first = errors[0]
        self._log(f"Oyun çeviri satırı yüzünden hata verdi: {first['file']}:{first['line']} {first['message']}")
        analysis["advice"].insert(0, {
            "tone": "warn", "action": "fix-runtime", "action_label": "Hatalı satırları düzelt",
            "text": f"Oyun bir çeviri satırı yüzünden hata verdi ({Path(first['file']).name}:{first['line']}). "
                    "Düzeltince bu satırlar orijinal metne döner ve editörde turuncu görünür."})

    def _check_game_log(self, game: Dict[str, Any], analysis: Dict[str, Any], current: Dict[str, Any]) -> None:
        import runtime_log
        backup = self._original_backup(game)
        names = {p.name for p in backup.path.rglob("*") if p.is_file()} if backup else set()
        if game["type"] == "godot":
            import engine_godot
            names |= engine_godot.patched_names(Path(game["root"]))
        elif game["type"] == "unreal":
            names |= {p.name for p in Path(game["root"]).rglob("*Capri*.pak")}
        found = runtime_log.errors(game["type"], game.get("info"), Path(game["root"]), float(current.get("translated_at") or 0), names)
        if not found:
            return
        for error in found[:10]:
            self._log(f"Oyunun hata kaydı ({error.file}): {error.message}" + (f" · {thousands(error.count)} kez" if error.count > 1 else ""))
        analysis["advice"].insert(0, {"tone": "warn", "kind": "game-log", "text": (
            f"Oyun çeviriden sonra bir hata kaydetti ({found[0].file}): {found[0].message}. Çeviriyle ilgili olabilir; oyunda sorun "
            "varsa orijinal dosyalara dönüp aynı yeri dene.")})

    def _check_unity_glyphs(self, game: Dict[str, Any], analysis: Dict[str, Any], current: Dict[str, Any]) -> None:
        """Unity: oyun çalışırken fontta bulunamayan harfler (Player.log) → öneri; bir sonraki yazımda en yakın harf."""
        from engine_unity import detect_unity_game, runtime_missing_glyphs
        info = game.get("info") or detect_unity_game(game["root"])
        if info is None:
            return
        missing = runtime_missing_glyphs(info, float(current.get("translated_at") or 0))
        # Yalnızca bizim çevirilerimizde geçen harfler: oyunun kendi yazıları (ör. dil listesindeki Arapça/Hintçe adlar)
        # da kayda düşer, onlar çeviriyle ilgili değildir
        used = set("".join(str(v) for v in read_json(self._cache_path(), {}).values()))
        missing = {font: [c for c in chars if c in used] for font, chars in missing.items()}
        missing = {font: chars for font, chars in missing.items() if chars}
        chars = sorted({c for values in missing.values() for c in values})
        if not chars:
            return
        known = set(current.get("runtime_missing") or "")
        self._library.upsert(game["root"], touch=False, runtime_missing="".join(sorted(known | set(chars))))
        fonts = ", ".join(sorted(missing)[:3])
        self._log(f"Oyun kaydı: fontta bulunamayan harfler {' '.join(chars)} ({fonts})")
        analysis["advice"] = [{"tone": "warn", "text":
                               f"Oyunda şu harfler fontta bulunamadı ve kutu olarak görünüyor: {' '.join(chars)} ({fonts}). "
                               "'Baştan çevir' bu harfleri en yakın harfle yazar (ğ→g, ş→s)."}] + [
            a for a in (analysis.get("advice") or []) if not str(a.get("text", "")).startswith("Oyunda şu harfler fontta")]

    def repair_runtime_errors(self) -> bool:
        """Oyunu çökerten çeviri satırlarını orijinaline döndürür; oyunun hata kayıtlarına dokunmaz."""
        def task():
            from renpy_compile import revert_translation_line
            game = self._require_game()
            errors = (game.get("analysis") or {}).get("runtime_errors") or []
            sources, fixed = [], 0
            for error in errors:
                reverted = revert_translation_line(Path(game["root"]) / error["file"], int(error["line"]))
                if reverted:
                    fixed += 1
                    if isinstance(reverted, str):
                        sources.append(reverted)
                    self._log(f"Düzeltildi: {error['file']}:{error['line']} → orijinal metin")
            self._library.upsert(game["root"], touch=False, runtime_fixed_at=time.time())
            self._record_review(self._cache_path(), set(), None, sources)
            if game.get("analysis"):
                game["analysis"]["advice"] = [a for a in game["analysis"].get("advice", []) if a.get("action") != "fix-runtime"]
                game["analysis"].pop("runtime_errors", None)
                self._ui.emit("analysis", game["analysis"])
            self._notify("Hatalı satırlar düzeltildi", f"{thousands(fixed)} satır orijinal metne döndü; oyunu yeniden deneyebilirsin.",
                         "ok", "check")

        return self._run_task("Düzeltme", task)

    def play_game(self) -> bool:
        """Oyunu Capri'den açar: çeviriyi hemen oyunda görmek için."""
        import subprocess
        game = self._game
        if not game:
            return False
        exe = self._game_executable(game)
        if not exe:
            self._toast("Oyunun çalıştırılabilir dosyası bulunamadı; oyun klasöründen açabilirsin.", "warn")
            return False
        subprocess.Popen([str(exe)], cwd=str(exe.parent), close_fds=True,
                         creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
        self._log(f"Oyun başlatıldı: {exe}")
        return True

    def install_font_fallback(self) -> bool:
        """Unity oyununa TextMeshPro yedek fontu: BepInEx + XUnity (gerekirse onayla kurulur) ve yedek font ayarı."""
        def task():
            import bepinex_installer
            from unity_bepinex import fallback_font, set_font_fallback
            game = self._require_game()
            if game["type"] != "unity":
                raise UserError("Yedek font yalnızca Unity oyunları içindir.")
            target, font = self._settings["target"], fallback_font(self._settings["target"])
            if not bepinex_installer.is_installed(game["root"]):
                if not self._ask("Türkçe harfleri ekle",
                                 f"Oyunun fontunda bazı harfler yok. BepInEx ve XUnity.AutoTranslator GitHub'dan indirilip "
                                 f"oyuna kurulacak; eksik harfler Windows'un {font} fontundan çizilecek. Tek tıkla "
                                 "kaldırılabilir."):
                    return
                bepinex_installer.install(game["root"], log=self._log)
            set_font_fallback(Path(game["root"]), target_lang=target, log=self._log)
            game["analysis"] = None
            self._notify("Türkçe harfler eklendi", f"Eksik harfler {font} fontundan gelecek. Çeviriyi oyuna yeniden "
                         "uygula; harfler artık en yakın harfe çevrilmeden yazılır.", "ok", "type")

        return self._run_task("Yedek font", task)

    def install_bepinex(self) -> bool:
        def task():
            import bepinex_installer
            game = self._require_game()
            if game["type"] != "unity":
                raise UserError("BepInEx yalnızca Unity oyunları içindir.")
            if bepinex_installer.is_installed(game["root"]):
                raise UserError("BepInEx bu oyunda zaten kurulu.")
            if not self._ask("BepInEx kurulumu", "BepInEx ve XUnity.AutoTranslator GitHub'dan indirilip oyuna kurulacak. Tek tıkla kaldırılabilir."):
                return
            manifest = bepinex_installer.install(game["root"], log=self._log)
            from unity_bepinex import generate_bepinex_autotranslator_config
            generate_bepinex_autotranslator_config(Path(game["root"]), target_lang=self._settings["target"],
                                                   source_lang=self._settings["source"], log=self._log)
            game["analysis"] = None
            self._notify("BepInEx kuruldu", f"BepInEx {manifest['versions']['bepinex']} + XUnity.AutoTranslator "
                         f"{manifest['versions']['xunity']} · {manifest['runtime']} {manifest['arch']}", "ok", "download")

        return self._run_task("BepInEx kurulumu", task)

    def uninstall_bepinex(self) -> bool:
        def task():
            import bepinex_installer
            game = self._require_game()
            if not self._ask("BepInEx'i kaldır", "Capri'nin kurduğu BepInEx dosyaları silinecek, değişen dosyalar geri yüklenecek."):
                return
            removed = bepinex_installer.uninstall(game["root"], log=self._log)
            game["analysis"] = None
            self._notify("BepInEx kaldırıldı", f"{thousands(removed)} dosya silindi; oyun klasörü kurulum öncesi hâline döndü.",
                         "ok", "undo")

        return self._run_task("BepInEx kaldırma", task)
