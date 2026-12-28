"""
Capri — Dosyalarına doğrudan yazılan motorlar
=============================================
`FileEngines`, CapriBridge'in parçası: TyranoScript, KiriKiri, Godot, RPG Maker 2000/2003 ve WOLF RPG oyunlarının
analizi, çevrilmesi ve önbelleğin oyuna yazılması. Biçimler engine_* modüllerindedir.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import project_store
import translation_plan
from backup_system import add_to_backup, create_game_backup
from batch_request import places_of
from engine_catalog import MODEL_LABELS
from engine_common import TranslationCancelled
from project_store import read_json, thousands
from user_errors import UserError
from game_detect import text_file


class FileEngines:
    # ── Dosya tabanlı motorlar: TyranoScript, KiriKiri, Godot, WOLF RPG ───────
    # Dördü aynı yolu izler: algıla → metinleri çıkar → (yedekle) → çevir → yaz. Motora özgü olan yalnızca algılama,
    # çıkarma, yazma, etiket deseni ve ek talimattır; ortak adımlar aşağıdaki iki yardımcıdadır.
    def _unreadable_analysis(self, game: Dict[str, Any], info: Any, note: str, summary: str) -> Dict[str, Any]:
        """Şifreli / okunamayan oyun: satır yok, uyarı var."""
        game["texts"] = []
        self._log(note)
        return {"engine": game["type"], "lines": 0, "unique": 0, "notes": [info.label, note], "engine_detail": info.label,
                "advice": [{"tone": "warn", "text": note}], "sample": "", "summary": summary, "meta": "şifreli"}

    def _file_engine_analysis(self, game: Dict[str, Any], info: Any, texts: List[Any], notes: List[str],
                              advice: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
        game["texts"] = texts
        unique = len({t.original for t in texts})
        for note in notes:
            self._log(note)
        return {"engine": game["type"], "lines": len(texts), "unique": unique, "notes": notes,
                "engine_detail": info.label, "advice": advice or [], "sample": texts[0].original if texts else "",
                "summary": f"{thousands(len(texts))} satır ({thousands(unique)} benzersiz) bulundu.", "meta": f"{thousands(unique)} satır"}

    def _translate_file_engine(self, game: Dict[str, Any], failed: set, texts: List[Any], *, root: Path,
                               backup: Callable[[], Tuple[List[Path], List[Path]]], pattern: Any, instruction: str,
                               game_engine: str, write: Callable[[Dict[str, str]], int],
                               speakers: Optional[Dict[str, str]] = None, default_lang: str = "en",
                               write_label: str = "Çeviri oyuna yazılıyor") -> int:
        """Ortak çeviri yolu. Kaynak dil metinden algılanır; OPUS-MT yalnızca İngilizceden çevirdiği için başka dilde
        durdurulur."""
        sources = list(dict.fromkeys(t.original for t in texts))
        if not sources:
            raise UserError("Oyuna yazılacak satır bulunamadı; oyunda değişiklik yapılmadı.")
        if game.get("only_files"):
            chosen = set(game["only_files"])
            inside = {t.original for t in texts if text_file(t) in chosen}
            translation_plan.current().exclude = set(sources) - inside
            self._log(f"Dosya seçimi: {thousands(len(chosen))} dosya çevrilecek; "
                      f"{thousands(len(set(sources) - inside))} satır sonraya kaldı.")
        source_lang = self._checked_source(sources, default_lang)
        if self._want_backup(game):
            self._stage("backup", "Orijinal dosyalar yedekleniyor")
            files, created = backup()
            create_game_backup(root, game["type"], files, log=self._log, created=created)
        elif game.get("restored_from"):         # orijinal yedekte olmayan, bu sürümde değişecek dosyalar eklenir
            files, created = backup()
            add_to_backup(game["restored_from"], root, files, self._log, created)
        self._stage("translate", f"{MODEL_LABELS[self._settings['model']]} çeviriyor")
        extra = "\n\n".join(x for x in (self._extra_instruction(), instruction) if x)
        translations = self._translate_strings(sources, self._cache_path(), pattern,
                                               self._glossary("glossary.json", source_lang), game_engine, failed,
                                               extra=extra, engine_tags=pattern, speakers=speakers,
                                               source_lang=source_lang, places=places_of(texts))
        self._learn_speed(game)
        if self._settings.get("quality_pass"):
            translations.update(self._quality_edits(sources, translations))
        self._begin_write(game, write_label)
        game["texts"] = None
        game["analysis"] = None
        return write(translations)

    # TyranoScript / KiriKiri
    def _analyze_kag(self, game: Dict[str, Any]) -> Dict[str, Any]:
        from engine_kag import detect_kag_game, extract_texts
        info = game["info"] or detect_kag_game(game["root"])
        game["info"] = info
        if info.encrypted:
            return self._unreadable_analysis(game, info, (
                "Oyunun arşivi (xp3) oyuna özel bir şifreyle korunuyor; senaryo okunamıyor. Bu oyun ekran "
                "çevirisiyle (OCR) çevrilebilir."), "Arşiv şifreli; metin okunamadı.")
        texts = extract_texts(info, log=self._log)
        unique = len({t.original for t in texts})
        choices = sum(1 for t in texts if t.context == "choice")
        notes = [info.label, f"{thousands(len(info.scenario))} senaryo dosyası",
                 f"Çevrilebilir metin: {thousands(len(texts))} satır ({thousands(unique)} benzersiz, {thousands(choices)} seçenek)"]
        return self._file_engine_analysis(game, info, texts, notes)

    _analyze_tyrano = _analyze_kirikiri = _analyze_kag

    def _translate_kag(self, game: Dict[str, Any], failed: set) -> int:
        from engine_kag import (KAG_EXTRA_INSTRUCTION, PROTECTED_KAG, detect_kag_game, extract_texts,
                                files_to_backup, write_translations)
        info = game["info"] or detect_kag_game(game["root"])
        if info is None:
            raise UserError("Oyunun senaryo dosyaları bulunamadı.")
        if info.encrypted:
            raise UserError("Oyunun arşivi şifreli; senaryo okunamıyor. Bu oyunu ekran çevirisiyle (OCR) çevirebilirsin.")
        texts = game["texts"] if game.get("texts") is not None else extract_texts(info, log=self._log)
        return self._translate_file_engine(
            game, failed, texts, root=info.root, backup=lambda: files_to_backup(info), pattern=PROTECTED_KAG,
            instruction=KAG_EXTRA_INSTRUCTION, game_engine="visual novel",
            speakers={t.original: t.speaker for t in texts if t.speaker},
            write=lambda translations: write_translations(info, translations, self._log))

    _translate_tyrano = _translate_kirikiri = _translate_kag

    def _apply_kag(self, game: Dict[str, Any], cache: Dict[str, str]) -> int:
        from engine_kag import detect_kag_game, write_translations
        self._restore_originals(game)
        return write_translations(detect_kag_game(game["root"]), cache, self._log)

    _apply_tyrano = _apply_kirikiri = _apply_kag

    # Godot
    def _analyze_godot(self, game: Dict[str, Any]) -> Dict[str, Any]:
        import engine_godot
        info = game["info"] or engine_godot.detect_godot(game["root"])
        game["info"] = info
        if info.encrypted:
            return self._unreadable_analysis(
                game, info, "Oyunun Godot paketi şifreli; metinler okunamıyor. Bu oyun ekran çevirisiyle (OCR) çevrilebilir.",
                "Paket şifreli; metin okunamadı.")
        texts = engine_godot.extract_texts(info, log=self._log)
        tables = sum(1 for t in texts if t.kind in ("ot", "msg"))
        data = sum(1 for t in texts if t.kind in ("res", "loose"))
        notes = [info.label,
                 f"Çeviri tablosu metni: {thousands(tables)} · sahnelerdeki arayüz yazısı: {thousands(len(texts) - tables - data)}"]
        if data:
            notes.append(f"Veri ve diyalog dosyalarındaki metin: {thousands(data)}")
        advice = [] if texts else [{"tone": "warn", "text": (
            "Bu oyunun metinleri çeviri tablolarında ya da sahnelerde değil, büyük olasılıkla betiklerin içinde. "
            "Ekran çevirisi (OCR) kullanılabilir.")}]
        return {**self._file_engine_analysis(game, info, texts, notes, advice),
                "source_lang": info.source_locale.split("_")[0]}

    def _translate_godot(self, game: Dict[str, Any], failed: set) -> int:
        import engine_godot
        info = game["info"] or engine_godot.detect_godot(game["root"])
        if info is None or info.encrypted:
            raise UserError("Oyunun Godot paketi okunamıyor (şifreli olabilir). Ekran çevirisini (OCR) kullanabilirsin.")
        engine_godot.load_details(info)
        texts = game["texts"] if game.get("texts") is not None else engine_godot.extract_texts(info, log=self._log)
        return self._translate_file_engine(
            game, failed, texts, root=info.root, backup=lambda: engine_godot.files_to_backup(info),
            pattern=engine_godot.PROTECTED_GODOT, instruction=engine_godot.GODOT_EXTRA_INSTRUCTION,
            game_engine="video game", default_lang=info.source_locale.split("_")[0] or "en",
            write_label="Çeviri yaması yazılıyor",
            write=lambda translations: engine_godot.write_translations(info, translations, self._log, units=texts,
                                                                       **self._godot_font_args()))

    def _apply_godot(self, game: Dict[str, Any], cache: Dict[str, str]) -> int:
        import engine_godot
        self._restore_originals(game)
        return engine_godot.write_translations(engine_godot.detect_godot(game["root"]), cache, self._log,
                                               **self._godot_font_args())

    def _godot_font_args(self) -> Dict[str, Any]:
        """Godot 3 yaması için yedek font: hedef dilin harfleri ve Noto Sans'ı (bir kez indirilir) veren işlev."""
        import fallback_font
        target = self._settings["target"]
        if target not in fallback_font.SUPPORTED_TARGETS:
            return {}
        return {"font_chars": fallback_font.target_chars(target),
                "fallback_font": lambda: fallback_font.noto_bytes(project_store.DATA_DIR / "fonts")}

    # RPG Maker 2000 / 2003
    RPGM2K_LETTERS_NOTE = ("Bu oyunun kodlaması hedef dilin bütün harflerini taşımıyor; ğ, ş, ı gibi harfler oyunda en yakın "
                           "harfle (g, s, i…) yazılır.")
    RPGM2K_LOCKED_NOTE = ("Oyunun veritabanı (RPG_RT.ldb) oyuna özel bir yolla korunuyor; metinler okunamıyor. Bu oyun ekran "
                          "çevirisiyle (OCR) çevrilebilir.")

    def _analyze_rpgm2k(self, game: Dict[str, Any]) -> Dict[str, Any]:
        import engine_rpgm2k
        info = game["info"] or engine_rpgm2k.detect_rpgm2k(game["root"])
        game["info"] = info
        if info.encrypted:
            return self._unreadable_analysis(game, info, self.RPGM2K_LOCKED_NOTE, "Veritabanı korunuyor; metin okunamadı.")
        texts = engine_rpgm2k.extract_texts(info, log=self._log)
        unique = len({t.original for t in texts})
        notes = [info.label, f"{thousands(len(info.files))} veri dosyası · {thousands(len(texts))} satır ({thousands(unique)} benzersiz)"]
        advice = [{"tone": "warn", "text": self.RPGM2K_LETTERS_NOTE}] \
            if engine_rpgm2k.simplifies(info, self._settings["target"]) else []
        return self._file_engine_analysis(game, info, texts, notes, advice)

    def _translate_rpgm2k(self, game: Dict[str, Any], failed: set) -> int:
        import engine_rpgm2k
        info = game["info"] or engine_rpgm2k.detect_rpgm2k(game["root"])
        if info is None or info.encrypted:
            raise UserError(self.RPGM2K_LOCKED_NOTE)
        texts = game["texts"] if game.get("texts") is not None else engine_rpgm2k.extract_texts(info, log=self._log)
        return self._translate_file_engine(
            game, failed, texts, root=info.root, backup=lambda: (engine_rpgm2k.files_to_backup(info), []),
            pattern=engine_rpgm2k.PROTECTED_RPGM2K, instruction=engine_rpgm2k.RPGM2K_EXTRA_INSTRUCTION, game_engine="RPG game",
            speakers={t.original: t.speaker for t in texts if t.speaker},
            write=lambda translations: self._write_rpgm2k(game, info, translations))

    def _write_rpgm2k(self, game: Dict[str, Any], info: Any, translations: Dict[str, str]) -> int:
        import engine_rpgm2k
        written, lossy = engine_rpgm2k.write_translations(info, translations, self._settings["target"], self._log)
        self._safely(lambda: self._save_fit(game, info.overlong))
        if lossy:
            self._notify(f"{thousands(lossy)} satırda harfler sadeleşti", self.RPGM2K_LETTERS_NOTE, "warn", "alert")
        return written

    def _apply_rpgm2k(self, game: Dict[str, Any], cache: Dict[str, str]) -> int:
        import engine_rpgm2k
        self._restore_originals(game)
        return self._write_rpgm2k(game, engine_rpgm2k.detect_rpgm2k(game["root"]), cache)

    # WOLF RPG
    WOLF_ARCHIVE_NOTE = ("Oyunun verileri WOLF Pro ile oyuna özel anahtarla şifrelenmiş; Capri bu arşivi açamıyor. "
                         "Bu oyun için ekran çevirisini (OCR) kullanabilirsin.")
    WOLF_PACKED_NOTE = ("Veriler şifreli .wolf arşivinde ({label}). Çeviri başlarken arşiv oyun klasörüne açılır, "
                        "orijinali yedeklenir; Yedekler'den tek tıkla geri konabilir.")
    WOLF_SJIS_NOTE = ("Bu oyun eski WOLF RPG sürümüyle (Shift-JIS) yapılmış: ğ, ş, ı, ç, ö, ü gibi harfler oyunda "
                      "gösterilemediği için en yakın harfle (g, s, i…) yazılır.")

    def _analyze_wolf(self, game: Dict[str, Any]) -> Dict[str, Any]:
        import engine_wolf
        info = game["info"] or engine_wolf.detect_wolf(game["root"])
        game["info"] = info
        if info.archived and not info.archive_supported:
            self._log(f"WOLF arşivi açılamadı: {info.archive_error}")
            return self._unreadable_analysis(game, info, self.WOLF_ARCHIVE_NOTE, "Veriler şifreli arşivde; metin okunamadı.")
        texts = engine_wolf.extract_texts(info, log=self._log)
        unique = len({t.original for t in texts})
        notes = [info.label, f"{thousands(len(info.files))} veri dosyası · {thousands(len(texts))} satır ({thousands(unique)} benzersiz)"]
        if info.archived:
            notes.append(self.WOLF_PACKED_NOTE.format(label=info.archive_label))
        if info.encrypted_files:
            notes.append(f"Şifreli dosyalar atlandı: {', '.join(info.encrypted_files[:5])}")
        for label, count in getattr(info, "extra_sources", {}).items():
            notes.append(f"Ek kaynak: {thousands(count)} metin ({label})")
        advice = [{"tone": "warn", "text": self.WOLF_SJIS_NOTE}] \
            if info.utf8 is False and self._settings["target"] not in ("ja", "en") else []
        return self._file_engine_analysis(game, info, texts, notes, advice)

    def _translate_wolf(self, game: Dict[str, Any], failed: set) -> int:
        import engine_wolf
        info = game["info"] or engine_wolf.detect_wolf(game["root"])
        if info is not None and info.archived:
            info = self._wolf_unpack(game, info)
        if info is None or info.archived:
            raise UserError(self.WOLF_ARCHIVE_NOTE)
        texts = game["texts"] if game.get("texts") is not None else engine_wolf.extract_texts(info, log=self._log)
        return self._translate_file_engine(
            game, failed, texts, root=info.root, backup=lambda: (engine_wolf.files_to_backup(info), []),
            pattern=engine_wolf.PROTECTED_WOLF, instruction=engine_wolf.WOLF_EXTRA_INSTRUCTION, game_engine="RPG game",
            write=lambda translations: self._write_wolf(game, info, translations))

    def _write_wolf(self, game: Dict[str, Any], info: Any, translations: Dict[str, str]) -> int:
        import engine_wolf
        try:                                     # çeviri belleği: oyunda yerinde duran eski çevirileri tanımak için
            memory = read_json(self._cache_path(), {})
        except Exception:
            memory = {}
        written, lossy = engine_wolf.write_translations(info, translations, self._log, memory=memory)
        # Kaydırılsa da pencereye sığmayanlar: çeviri sonrası kutu denetimi bunları editörde kısaltılmak üzere işaretler
        self._safely(lambda: self._save_fit(game, info.overlong))
        if lossy:
            self._notify(f"{thousands(lossy)} satırda harfler sadeleşti", self.WOLF_SJIS_NOTE, "warn", "alert")
        self._safely(lambda: self._report_coverage(*engine_wolf.coverage(engine_wolf.detect_wolf(info.root),
                                                                          lambda m: None, self._written({**memory, **translations}))))
        return written

    def _apply_wolf(self, game: Dict[str, Any], cache: Dict[str, str]) -> int:
        import engine_wolf
        info = engine_wolf.detect_wolf(game["root"])
        if info is not None and info.archived:
            info = self._wolf_unpack(game, info)
        backup = self._restore_originals(game)
        info = engine_wolf.detect_wolf(game["root"])
        add_to_backup(backup, info.root, engine_wolf.files_to_backup(info), self._log)
        return self._write_wolf(game, info, cache)

    def _wolf_unpack(self, game: Dict[str, Any], info: Any) -> Any:
        """Şifreli WOLF arşivini kullanıcıya sorarak oyun klasörüne açar; açık klasörlü oyun bilgisini döndürür."""
        import engine_wolf
        if not info.archive_supported:
            self._log(f"WOLF arşivi açılamadı: {info.archive_error}")
            raise UserError(self.WOLF_ARCHIVE_NOTE)
        size_mb = max(1, sum((Path(info.root) / a).stat().st_size for a in info.archives) // (1 << 20))
        names = ", ".join(Path(a).name for a in info.archives[:3]) + ("…" if len(info.archives) > 3 else "")
        if not self._ask("Şifreli arşiv açılacak",
                         f"Oyunun dosyaları şifreli {names} arşivinde ({info.archive_label}). Capri arşivi oyun "
                         f"klasörüne açacak (~{size_mb} MB) ve orijinalini yedekleyecek; Yedekler'den geri alınabilir. "
                         "Devam edilsin mi?"):
            raise TranslationCancelled()
        self._stage("prepare", "WOLF arşivi açılıyor")
        self._progress_unit = "dosya"
        try:
            info = engine_wolf.unpack_archives(info, log=self._log, progress=self._progress)
        finally:
            self._progress_unit = "satır"
        self._notify("Arşiv açıldı", f"{names} oyun klasörüne çıkarıldı; orijinali yedeklendi.", "ok", "archive")
        game["info"] = info
        return info
