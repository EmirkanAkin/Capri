"""
Capri — Dosya çevirici
======================
`JsonTranslator`, CapriBridge'in parçası: "Metin ve dosya" sayfasındaki JSON ve altyazı (SRT, VTT, ASS) çevirisi.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

import project_store
import translation_plan
from engine_common import cache_file_for
from fileio import atomic_write_text
from project_store import read_json, thousands
from user_errors import UserError


class JsonTranslator:
    # ── JSON çevirici ────────────────────────────────────────────────────────
    def json_pick(self, mode: str = "file") -> Optional[str]:
        import webview
        if not self._window:
            return None
        if mode == "folder":
            result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        else:
            result = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=(
                "JSON ve altyazı (*.json;*.srt;*.vtt;*.ass;*.ssa)", "JSON dosyası (*.json)",
                "Altyazı (*.srt;*.vtt;*.ass;*.ssa)"))
        return result[0] if result else None

    def json_translate(self, input_path: str, output_path: str = "") -> bool:
        def task():
            import subtitles
            from engine_json import PROTECTED_JSON, apply_translations, collect_strings, json_cache_suffix, json_source_sample
            src = Path(input_path)
            if not src.exists():
                raise UserError("Giriş dosyası/klasörü bulunamadı.")
            self._check_model_ready(None)
            target_lang = self._settings["target"]
            if src.is_dir():
                files = sorted(src.rglob("*.json"))
                subs = [f for f in subtitles.find_files(src) if not subtitles.is_output(f, target_lang)]
            else:
                is_sub = src.suffix.lower() in subtitles.SUBTITLE_EXTS
                files, subs = ([], [src]) if is_sub else ([src], [])
            if not files and not subs:
                raise UserError("Bu klasörde .json ya da altyazı (.srt, .vtt, .ass) dosyası yok.")
            if subs:
                self._translate_subtitles(src, subs, Path(output_path) if output_path else None)
            if not files:
                return
            out_root = Path(output_path) if output_path and (src.is_dir() or not subs) else (
                src.with_name(f"{src.name}_{target_lang}" if src.is_dir() else f"{src.stem}_{target_lang}{src.suffix}"))
            failed: set = set()
            total = 0
            for file in files:
                data = read_json(file, None)
                if data is None:
                    self._log(f"Atlandı (geçersiz JSON): {file.name}")
                    continue
                source = self._checked_source(json_source_sample(data))
                found = collect_strings(data, source)
                unique = list(dict.fromkeys(text for _, text in found))
                self._status(f"{file.name}: {thousands(len(unique))} metin çevriliyor…")
                cache_path = cache_file_for(file.resolve(), project_store.DATA_DIR,
                                            suffix=json_cache_suffix(self._settings["model"], target_lang))
                translation_plan.begin()
                translations = self._translate_strings(unique, cache_path, PROTECTED_JSON,
                                                       self._glossary("glossary.json", source, project=False), "video game",
                                                       failed, extra="", engine_tags=PROTECTED_JSON, source_lang=source)
                target = out_root / file.relative_to(src) if src.is_dir() else out_root
                atomic_write_text(target, json.dumps(apply_translations(data, translations, {place for place, _ in found}),
                                                      ensure_ascii=False, indent="\t"))
                total += len(unique)
            self._status(f"JSON çevirisi tamamlandı: {thousands(total)} metin → {out_root}", "ok")
            self._notify("JSON çevirisi tamamlandı", f"{len(files)} dosya · {thousands(total)} metin", "ok", "check",
                         {"label": "Klasörü aç", "path": str(out_root if out_root.is_dir() else out_root.parent)})
            if failed:
                self._notify(f"{thousands(len(failed))} metin çevrilemedi", "Kaynak metinle bırakıldı; tekrar çalıştırınca yeniden denenir.",
                             "warn", "alert")

        return self._run_task("JSON çevirisi", task)

    def _translate_subtitles(self, src: Path, files: List[Path], output: Optional[Path]) -> None:
        """Altyazı dosyalarını çevirir; her biri "ad.<dil>.uzantı" olarak (klasör seçildiyse çıkış klasörüne,
        tek dosya seçildiyse verilen çıkış yoluna) yazılır. Orijinallere dokunulmaz."""
        import subtitles
        target_lang = self._settings["target"]
        failed: set = set()
        written: List[Path] = []
        total = 0
        for index, file in enumerate(files, 1):
            try:
                sub = subtitles.load(file)
            except (OSError, ValueError) as exc:
                self._log(f"Atlandı (okunamadı): {file.name}: {exc}")
                continue
            unique = list(dict.fromkeys(subtitles.texts(sub)))
            if not unique:
                self._log(f"Atlandı (çevrilecek metin yok): {file.name}")
                continue
            self._status(f"{file.name}: {thousands(len(unique))} altyazı satırı çevriliyor ({index}/{len(files)})…")
            cache_path = cache_file_for(file.resolve(), project_store.DATA_DIR,
                                        suffix=f"_sub_{self._settings['model']}_{target_lang}")
            source = self._checked_source(unique)
            translation_plan.begin(brief=self._brief())
            translations = self._translate_strings(unique, cache_path, subtitles.PROTECTED_SUB,
                                                   self._glossary("glossary.json", source),
                                                   "film / video game subtitles", failed, extra="",
                                                   engine_tags=subtitles.PROTECTED_SUB, source_lang=source)
            name = subtitles.output_path(file, target_lang)
            if output and src.is_dir():
                target = output / name.relative_to(src)
            elif output and len(files) == 1:
                target = output if output.suffix else output / name.name
            else:
                target = name
            written.append(subtitles.save(sub, translations, target))
            total += len(unique)
        if not written:
            raise UserError("Çevrilebilecek altyazı satırı bulunamadı.")
        folder = written[0].parent
        self._status(f"Altyazı çevirisi tamamlandı: {thousands(len(written))} dosya · {thousands(total)} satır", "ok")
        self._notify("Altyazı çevirisi tamamlandı", f"{thousands(len(written))} dosya · {thousands(total)} satır → {written[0].name}"
                     + ("…" if len(written) > 1 else ""), "ok", "check", {"label": "Klasörü aç", "path": str(folder)})
        if failed:
            self._notify(f"{thousands(len(failed))} altyazı satırı çevrilemedi",
                         "Orijinal hâliyle bırakıldı; tekrar çalıştırınca yeniden denenir.", "warn", "alert")
