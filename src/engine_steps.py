"""
Capri — Motorların yazma adımları
=================================
`EngineSteps`, CapriBridge'in parçası: Ren'Py, Unity, Unreal ve RPG Maker'da yedek alıp çeviriyi oyuna yazma; editörde
düzeltilen satırları yeniden uygulama. Öbür motorlar file_engines.py'dedir.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import download
import packed_text
import project_store
import providers as prov
import swallowed
import text_fit
import translation_check
import translation_plan
from backup_system import add_to_backup, create_game_backup
from batch_request import places_of
from characters import renpy_character_map
from engine_catalog import MODEL_LABELS
from engine_common import TranslationCache, TranslationCancelled
from fileio import atomic_write_text
from game_detect import _rel_name, game_files_stamp
from languages import language_names, renpy_language_name
from project_store import read_json, thousands
from user_errors import UserError


class EngineSteps:
    def _cjk_font(self, target: str, info: Any) -> Optional[Path]:
        """Çince/Japonca/Korece: oyunun fontu desteklemiyorsa izin alıp açık kaynak Noto Sans indirir."""
        from engine_renpy import scan_game_fonts
        from fallback_font import CJK_FONTS
        font = CJK_FONTS.get(target)
        if not font or not any(f.get("missing_chars") for f in scan_game_fonts(info)):
            return None
        target_file = project_store.DATA_DIR / "fonts" / font.name
        if download.verified(target_file, font.sha256, font.size):
            return target_file
        if not self._ask("Yazı tipi indirilecek", "Oyunun fontlarında bu dilin harfleri yok. Açık kaynak Noto Sans fontu (~5-8 MB, SIL OFL) GitHub'dan indirilip "
                                                   "eklensin mi?"):
            return None
        self._stage("write", "Yazı tipi indiriliyor")
        return download.fetch(font.url, target_file, font.sha256, font.size, label=font.name)

    def _language_list(self, unique: Iterable[str], source: str) -> Dict[str, str]:
        """Oyunun dil seçim listesindeki adlar (languages.language_names): kaynak dilin adı hedef dilin adı
        olur, diğer dillerin kendi adları kalır. Modele gitmezler."""
        names = language_names(unique, source, self._settings["target"])
        renamed = {src: t for src, t in names.items() if src != t}
        if renamed:
            self._log("Dil seçim listesi: " + ", ".join(f"{src.strip()} → {t.strip()}" for src, t in renamed.items())
                      + " (çeviri bu seçeneğin yerine yazılıyor)")
        return names

    def _repair_suffixes(self, cache: "TranslationCache", texts: Dict[str, str]) -> Dict[str, str]:
        """Türkçe ek uyumu bozukluklarını kurala göre düzeltir ("utaniyorum" → "utanıyorum", "boşalacak misin" →
        "boşalacak mısın"); düzeltilenler önbelleğe de yazılır. {kaynak: düzeltilmiş çeviri}."""
        repaired = {}
        for src, text in texts.items():
            fixed = translation_check.repair_suffixes(text) if isinstance(text, str) else text
            if fixed != text:
                repaired[src] = fixed
        if repaired:
            cache.update({src: t for src, t in repaired.items() if cache.get(src) is not None})
            cache.save()
            self._log(f"Ek uyumu bozuk {thousands(len(repaired))} çeviri kurala göre düzeltildi (ör. utaniyorum → utanıyorum).")
        return repaired

    def _translate_renpy(self, game: Dict[str, Any], failed: set) -> int:
        from engine_renpy import (analyze_game, augment_ui_string_templates, backup_translation, enable_turkish, fill_pending,
                                  generate_templates, language_reference, overlay_english_dialogue_sources, qa_translation,
                                  repair_safe_issues, repair_say_prefixes, restore_orphaned_translation_bytecode, scene_info,
                                  translate_templates)
        from renpy_prepare import guarded_translation
        s, cfg = self._settings, prov.load_provider_config()
        info = analyze_game(game["root"], self._log, language=renpy_language_name(s["target"]))
        if self._want_backup(game):
            self._stage("backup", "Mevcut çeviri dosyaları yedekleniyor")
            backup_translation(info, self._log)
        self._stage("prepare", "Oyunun metinleri hazırlanıyor")
        with guarded_translation(info.root, info.tl_dir, self._log):
            tl_dir = generate_templates(info, self._log)
            restore_orphaned_translation_bytecode(info.game_dir, self._log)
            augment_ui_string_templates(info, tl_dir, self._log)
            if s["target"] != "en":
                with language_reference(info.game_dir, "english", self._log) as english:   # RPA içindeyse geçici çıkarılır
                    if english is not None:
                        overlay_english_dialogue_sources(tl_dir, english, False, self._log)
            fill_pending(tl_dir)
        if game.get("only_files"):
            self._exclude_unchosen_scripts(info, tl_dir, set(game["only_files"]))
        order, speakers, places = scene_info(tl_dir, renpy_character_map(info.game_dir))
        self._safely(lambda: self._offer_previous(game, order))
        brief = translation_plan.current().brief
        brief.speakers, brief.places = speakers, places
        brief.set_order(order)
        self._stage("translate", f"{MODEL_LABELS[s['model']]} çeviriyor")
        written = translate_templates(
            tl_dir=tl_dir,
            model_dir=prov.offline_model_dir(s["model"]),
            cache_path=self._cache_path(),
            glossary_path=self._glossary_path(),
            log=self._log,
            progress=self._progress,
            model_kind=s["model"],
            ollama_model=self._llm_model(cfg),
            ollama_host=cfg.ollama_host,
            failed_out=failed,
            extra_instruction=self._extra_instruction(),
            target_lang=s["target"],
            source_of=self._checked_source,
        )
        self._learn_speed(game)
        if s.get("quality_pass"):
            self._stage("translate", "Kalite editörü sorunlu satırları düzeltiyor")
            self._run_quality(tl_dir)
        self._stage("write", "Çeviri oyuna uygulanıyor")
        enable_turkish(info, True, self._log, fallback_font=self._cjk_font(s["target"], info))
        repair_say_prefixes(tl_dir, self._log)
        repair_safe_issues(tl_dir, self._log)
        qa = qa_translation(tl_dir)
        self._log(f"QA: {qa['checked']} hedef · etiket hatası {qa['token_errors']} · boş {qa['empty_errors']} · "
                  f"artık {qa['artifacts']}")
        if s.get("renpy_compile_check", True):
            from renpy_compile import compile_check
            self._stage("write", "Oyunun Ren'Py'siyle derleme denetimi")
            check = compile_check(info, tl_dir, self._log)
            game["compile_check"] = check
            if check["reverted"]:
                self._notify(f"{check['reverted']} satır orijinal bırakıldı",
                             "Bu çeviri satırları oyunun Ren'Py'sinde derleme hatası verdi; oyun bozulmasın diye orijinal "
                             "metin kullanıldı. Editörde turuncu görünürler.", "warn", "edit",
                             {"label": "Editörde aç", "page": "editor"})
            if check["errors"]:
                self._notify("Derleme uyarısı", f"{len(check['errors'])} çeviri satırında Ren'Py derleme hatası kaldı; "
                             "ayrıntı Teknik günlükte.", "warn", "alert")
        return written

    def _translate_unity(self, game: Dict[str, Any], failed: set) -> int:
        from engine_unity import detect_unity_game, extract_texts_unity, translate_texts_unity, write_translations_unity
        from unity_bepinex import generate_bepinex_autotranslator_config, is_bepinex_installed, sync_cache_to_bepinex
        s, cfg = self._settings, prov.load_provider_config()
        info = game["info"] or detect_unity_game(game["root"])
        game["info"] = info
        self._stage("prepare", "Oyunun metinleri hazırlanıyor")
        texts = game["texts"] if game["texts"] is not None else extract_texts_unity(info, self._log)
        texts, pack = self._with_xunity_pack(info, texts)
        if pack:
            self._log(f"Hazır çeviri paketi (XUnity, {pack.lang}): {thousands(len(pack.values))} metin bu paketten çevrilecek")
        # Dosyalardaki sıra korunur: komşu satırlar modele bağlam olarak gider
        unique = list(dict.fromkeys([*(t.original for t in texts if t.original.strip()), *(pack.values if pack else ())]))
        # XUnity'nin oyunda görüp çeviremediği metinler (Passthrough kaydı): dosyalardan çıkarılamayanlar da çevrilir
        known = set(unique)
        seen = self._unity_seen_untranslated(info, texts, pack) if is_bepinex_installed(info.root) else []
        seen, numbered = self._unity_number_templates(seen)
        if seen:
            self._log(f"Oyunda görülüp çevrilmemiş {thousands(len(seen))} metin de çevriliyor (XUnity kaydı)")
            unique += [s for s in dict.fromkeys(seen) if s not in known]
        if game.get("only_files"):
            from engine_unity import text_group
            chosen = set(game["only_files"])
            inside = {t.original for t in texts if text_group(t) in chosen}
            translation_plan.current().exclude = set(unique) - inside
            self._log(f"Dosya seçimi: {thousands(len(chosen))} dosya çevrilecek; {thousands(len(set(unique) - inside))} satır sonraya kaldı.")
        # İzin çeviriden önce istenir: "hayır" denirse boşuna API harcanmaz
        use_bridge = False
        # Utage gibi senaryosu dosyada açık oyunlar IL2CPP olsa da köprüye ihtiyaç duymaz
        scenario_in_files = any(t.format_type in ("utage", "typed", "loc_file", "loc_bundle") for t in texts)
        import unity_typed
        # Yerinde yazılamayan paketlerdeki metinler (ikili Addressables kataloğu, çok büyük paket): oyunda XUnity ile
        runtime = {t.source_file for t in unity_typed.runtime_only(info, texts)}
        runtime_count = sum(1 for t in texts if t.format_type == "typed" and t.source_file in runtime
                            and not unity_typed.is_joined(t))
        if not pack and (not texts or runtime or (info.runtime == "IL2CPP" and not scenario_in_files)):
            import bepinex_installer
            installed = is_bepinex_installed(info.root)
            use_bridge = self._ask("BepInEx köprüsü", (
                (f"Bu oyunun {thousands(runtime_count)} metni, yerinde güvenle değiştirilemeyen bir paketin içinde "
                 "(Addressables, ikili katalog ya da çok büyük paket). Bu metinleri oyunda göstermek için "
                 + ("XUnity.AutoTranslator dosyaları yazılsın mı?" if installed else
                    "BepInEx ve XUnity.AutoTranslator GitHub'dan indirilip kurulsun mu? Tek tıkla geri alınabilir.")
                 + "\n\nHayır dersen bu metinler İngilizce kalır.") if runtime else
                ("Bu oyunun metinlerinin bir kısmı dosyalarda açık değil (IL2CPP / paketli).\n\n"
                 "Çeviriyi oyunda göstermek için XUnity.AutoTranslator dosyaları yazılsın mı?" if installed else
                 "Bu oyunun metinlerinin bir kısmı dosyalarda açık değil (IL2CPP / paketli).\n\n"
                 "Çeviriyi oyunda göstermek için BepInEx ve XUnity.AutoTranslator GitHub'dan indirilip kurulsun mu? "
                 "Tek tıkla geri alınabilir.") if texts else
                ("Bu oyunun metinleri dosyalarda açık değil (IL2CPP / paketli).\n\n"
                 "Çeviriyi oyunda göstermek için XUnity.AutoTranslator dosyaları yazılsın mı?\n\n"
                 "Hayır dersen bu oyun çevrilemez." if installed else
                 "Bu oyunun metinleri dosyalarda açık değil (IL2CPP / paketli).\n\n"
                 "Çeviriyi oyunda göstermek için BepInEx ve XUnity.AutoTranslator GitHub'dan indirilip kurulsun mu? "
                 "Tek tıkla geri alınabilir.\n\nHayır dersen bu oyun çevrilemez.")))
            if not use_bridge and not texts:
                raise UserError("Metinler dosyalarda açık değil; BepInEx olmadan çevrilemez. İstersen çeviriyi yeniden başlatıp izin ver.")
            if runtime and not use_bridge:
                self._log(f"Uyarı: {thousands(runtime_count)} metin yerinde yazılamayan pakette; XUnity olmadan İngilizce kalır.")
        if seen and not use_bridge:      # XUnity zaten kurulu ve oyunda çevrilmemiş metin görmüş: dosyası güncellenir
            use_bridge = True
        # Değişkenle birleşen satır taslakları ("{0}... yardım eder misin?") yalnızca XUnity'ye yazılır
        templates = unity_typed.joined_templates(texts)
        if templates and not use_bridge:
            texts = [t for t in texts if not unity_typed.is_joined(t)]
            unique = [u for u in unique if u not in templates or u in (pack.values if pack else ())]
        if self._want_backup(game) or game.get("restored_from"):
            from engine_unity import localization_outputs
            files = {info.root / t.source_file for t in texts if t.format_type in ("tsv_file", "loose")}
            if info.resources_assets_path and any(t.source_file == "resources.assets" for t in texts):
                files.add(info.resources_assets_path)
            files |= {info.data_dir / t.source_file for t in texts if t.format_type in ("utage", "tsv_col", "i2", "typed")
                      and t.source_file not in runtime}      # yazılmayacak paket yedeklenmez
            files |= set(unity_typed.backup_files(info, texts))
            loc_backup, loc_created = localization_outputs(info, texts, s["target"])
            files |= set(loc_backup)
            if pack:
                import unity_xunity
                pack_backup, pack_created = unity_xunity.outputs(pack, s["target"])
                files |= set(pack_backup)
                loc_created = list(loc_created) + pack_created
            if game.get("restored_from"):     # orijinal yedekte olmayan, bu sürümde değişecek dosyalar eklenir
                add_to_backup(game["restored_from"], info.root, sorted(files), self._log, loc_created)
            elif files or loc_created:
                self._stage("backup", "Orijinal dosyalar yedekleniyor")
                create_game_backup(info.root, "unity", sorted(files), log=self._log, created=loc_created)
        self._stage("translate", f"{MODEL_LABELS[s['model']]} çeviriyor")
        source = self._checked_source(unique)
        names = self._language_list(unique, source)
        translations = translate_texts_unity(
            unique_sources=[u for u in unique if u not in names],
            cache_path=self._cache_path(),
            target_lang=s["target"], source_lang=source,
            glossary=self._glossary("glossary.json", source),
            log=self._log, progress=self._progress, tracker=None,
            model_kind=s["model"],
            model_dir=prov.offline_model_dir(s["model"]),
            ollama_model=self._llm_model(cfg), ollama_host=cfg.ollama_host, failed_out=failed,
            extra_instruction=self._extra_instruction(),
        )
        self._learn_speed(game)
        if s.get("quality_pass") and texts:
            translations.update(self._quality_edits(unique, translations))
        if names:       # dil listesindeki adlar: çeviri belleğindeki eski karşılık ("İngilizce") da değişir
            translations.update(names)
            cache = TranslationCache(self._cache_path())
            cache.load()
            cache.update(names)
            cache.save()
        self._begin_write(game)
        info.runtime_missing = set((self._library.get(game["root"]) or {}).get("runtime_missing") or "")
        written = write_translations_unity(info, translations, texts, self._log, target_lang=s["target"]) if texts else 0
        if pack:
            written += self._write_xunity_pack(info, pack, translations)
        game["texts"] = None  # Varlıklar değişti; bir sonraki analizde yeniden okunur
        game["analysis"] = None

        if use_bridge:
            if not is_bepinex_installed(info.root):
                self._status("BepInEx ve XUnity.AutoTranslator kuruluyor…")
                bepinex_installer.install(info.root, runtime=info.runtime, log=self._log)
            from engine_unity import runtime_translations
            runtime_names = runtime_translations(info, s["target"])     # kodun çalışırken ürettiği gün / ay adları
            if runtime_names:
                self._log(f"Oyun kodunun çalışırken ürettiği {thousands(len(runtime_names))} gün / ay adı XUnity'ye eklendi")
            written += sync_cache_to_bepinex(info.root, {**runtime_names, **translations}, target_lang=s["target"],
                                             log=self._log, templates=templates, numbered=numbered)
            generate_bepinex_autotranslator_config(info.root, target_lang=s["target"], source_lang=source, log=self._log)
            if not written:
                game["result_note"] = "BepInEx kuruldu. Oyunu açınca metinler yakalanır; çevrilecek satırlar oyunu oynadıkça oluşur."
        return written

    def _translate_unreal(self, game: Dict[str, Any], failed: set) -> int:
        from engine_unreal import detect_unreal_game, extract_texts_unreal, write_translations_unreal
        s = self._settings
        info = game["info"] or detect_unreal_game(game["root"])
        if not info.locres_files and info.pak_files:
            return self._translate_unreal_pak(game, info, failed)
        self._stage("prepare", "Oyunun metinleri hazırlanıyor")
        texts = game["texts"] if game["texts"] is not None else extract_texts_unreal(
            info, source_lang_code=self._lang_pair()[0], log=self._log)
        if not texts:
            raise UserError("Bu oyunda çevrilebilir .locres metni bulunamadı.")
        if self._want_backup(game):
            self._stage("backup", "Orijinal dosyalar yedekleniyor")
            create_game_backup(info.root, "unreal", info.locres_files, log=self._log)
        unique = list(dict.fromkeys(t.original for t in texts if t.original.strip()))
        self._stage("translate", f"{MODEL_LABELS[s['model']]} çeviriyor")
        translations = self._unreal_translate(unique, failed)
        self._learn_speed(game)
        self._stage("write", "Çeviri oyuna yazılıyor")
        return write_translations_unreal(info, translations, texts, target_lang_code=s["target"], log=self._log)

    def _unreal_translate(self, unique: List[str], failed: set) -> Dict[str, str]:
        from engine_unreal import translate_texts_unreal
        s, cfg, source = self._settings, prov.load_provider_config(), self._checked_source(unique)
        return translate_texts_unreal(
            unique_sources=unique, cache_path=self._cache_path(), target_lang=s["target"],
            source_lang=source, glossary=self._glossary("glossary.json", source), log=self._log,
            progress=self._progress, tracker=None,
            model_kind=s["model"], model_dir=prov.offline_model_dir(s["model"]),
            ollama_model=self._llm_model(cfg), ollama_host=cfg.ollama_host, failed_out=failed,
            extra_instruction=self._extra_instruction(),
        )

    def _translate_unreal_pak(self, game: Dict[str, Any], info: Any, failed: set) -> int:
        """Metinleri .pak içinde olan oyunlar: repak ile çıkar → çevir → Paks/~mods yama paketi."""
        import dataclasses
        import unreal_pak
        from engine_unreal import write_translations_unreal
        if not unreal_pak.repak_path():
            if not self._ask("Ek araç kurulacak",
                             "Metinler .pak paketlerinde. Açmak için açık kaynak repak aracı (github.com/trumank/repak, ~2 MB) indirilsin "
                             "mi? Oyun dosyalarına dokunulmaz; çeviri ayrı bir yama paketi olur."):
                raise TranslationCancelled()
            self._stage("prepare", "repak aracı indiriliyor")
            unreal_pak.install_repak(log=self._log)
            self._notify("repak kuruldu", "Unreal paketleri artık açılabiliyor.", "ok", "download")
        self._stage("prepare", "Metinler .pak paketlerinden çıkarılıyor")
        try:
            texts, staging = self._unreal_pak_texts(game, info)
            if not texts and info.has_iostore and not unreal_pak.retoc_path():
                if not self._ask("Ek araç kurulacak",
                                 "Metinler .pak içinde yok; oyun IoStore (.utoc) kullanıyor. Okumak için açık kaynak retoc aracı "
                                 "(github.com/trumank/retoc, ~3 MB) indirilsin mi? Oyun dosyalarına dokunulmaz."):
                    raise TranslationCancelled()
                self._stage("prepare", "retoc aracı indiriliyor")
                unreal_pak.install_retoc(log=self._log)
                self._notify("retoc kuruldu", "IoStore kapsayıcıları artık okunabiliyor.", "ok", "download")
                self._stage("prepare", "Metinler IoStore kapsayıcılarından çıkarılıyor")
                texts, staging = self._unreal_pak_texts(game, info)
        except unreal_pak.NeedsAesKey:
            raise UserError("Paketler AES ile şifreli. Anahtarı Sözlük → Bu oyun sekmesindeki 'AES anahtarı' alanına girip tekrar dene.")
        except unreal_pak.UnsupportedContainer:
            raise UserError("Bu oyunun paket biçimi çok yeni; açık kaynak araçlar henüz okuyamıyor. Bu oyunda ekran çevirisini (OCR) kullanabilirsin.")
        if not texts:
            raise UserError(self.NO_LOCRES_NOTE)
        unique = list(dict.fromkeys(t.original for t in texts if t.original.strip()))
        self._stage("translate", f"{MODEL_LABELS[self._settings['model']]} çeviriyor")
        translations = self._unreal_translate(unique, failed)
        self._learn_speed(game)
        self._stage("write", "Yama paketi oluşturuluyor")
        files = sorted({t.locres_path for t in texts})
        written = write_translations_unreal(dataclasses.replace(info, locres_files=files), translations, texts,
                                            target_lang_code=self._settings["target"], create_lang_folder=False,
                                            log=self._log)
        if written:
            first = next(iter(game.get("pak_found") or {}), None) or next(iter(unreal_pak.game_paks(info.paks_dir)), None)
            try:
                version = unreal_pak.pak_info(first, self._project_glossary()["aes_key"]).get("version", "V11") if first else "V11"
            except Exception:
                swallowed.note("Paket sürümü")
                version = "V11"
            pak = unreal_pak.pack_mod(staging, info.paks_dir, self._settings["target"], version, log=self._log)
            unreal_pak.write_manifest(Path(info.root), pak, [p.relative_to(staging).as_posix() for p in files])
            self._notify("Yama paketi eklendi", f"{pak.name} · Paks/~mods klasörüne yazıldı. Kaldırmak için bu dosyayı "
                         "silmen yeterli.", "ok", "archive")
        game["texts"] = None
        game["analysis"] = None
        return written

    def _translate_rpgmaker(self, game: Dict[str, Any], failed: set) -> int:
        from engine_rpgmaker import (PROTECTED_RPGM, RGSS_EXT, RPGM_EXTRA_INSTRUCTION, detect_rpgmaker_game,
                                     join_speaker, speaker_sources, split_speaker, write_translations_mv_mz,
                                     write_translations_vxace)
        info = game["info"] or detect_rpgmaker_game(game["root"])
        rgss = info.engine_type in RGSS_EXT
        if rgss and self._rgss_archive(info):
            info = self._rgss_unpack(game, info)
            game["texts"] = None
        if rgss and not self._rgss_loose(info):
            raise UserError(f"{info.version_label}: çevrilecek veri dosyası bulunamadı.")
        files, created = self._rpgm_backup_files(info)
        if self._want_backup(game):
            self._stage("backup", "Orijinal dosyalar yedekleniyor")
            create_game_backup(info.root, "rpgmaker", files, log=self._log, created=created)
        elif game.get("restored_from"):         # orijinal yedekte olmayan, bu sürümde değişecek dosyalar eklenir
            add_to_backup(game["restored_from"], info.root, files, self._log, created)
        self._stage("prepare", "Oyunun metinleri hazırlanıyor")
        texts = game["texts"] if game["texts"] is not None else self._rpgm_extract(info)
        self._safely(lambda: self._save_fit(game, text_fit.rpgm_limits(texts, info.data_dir, info.engine_type)))
        unique = list(dict.fromkeys(t.original for t in texts if t.original.strip()))
        sources = speaker_sources(unique)   # \name[勇者] satırları: ad ve gövde ayrı çevrilir
        if game.get("only_files"):
            chosen = set(game["only_files"])
            inside = {t.original for t in texts if _rel_name(t.file_path, info.data_dir) in chosen}
            outside = set(unique) - inside
            translation_plan.current().exclude = set(speaker_sources(sorted(outside))) - set(speaker_sources(sorted(inside)))
            self._log(f"Dosya seçimi: {thousands(len(chosen))} dosya çevrilecek; {thousands(len(outside))} satır sonraya kaldı.")
        self._stage("translate", f"{MODEL_LABELS[self._settings['model']]} çeviriyor")
        extra = "\n\n".join(x for x in (self._extra_instruction(), RPGM_EXTRA_INSTRUCTION) if x)
        self._adopt_old_forms(unique)
        speakers: Dict[str, str] = {}
        for t in texts:
            if t.context == "dialogue" and t.speaker.strip():
                speakers.setdefault(t.original, t.speaker.strip())
            name, body = split_speaker(t.original)
            if name and body.strip():
                speakers.setdefault(body, name)
        source = self._checked_source(sources)
        translations = self._translate_strings(sources, self._cache_path(), PROTECTED_RPGM,
                                               self._glossary("glossary_rpgm.json", source), "RPG Maker Game", failed,
                                               extra=extra, engine_tags=PROTECTED_RPGM, speakers=speakers,
                                               source_lang=source, places=places_of(texts))
        self._learn_speed(game)
        if self._settings.get("quality_pass"):
            translations.update(self._quality_edits(sources, translations))
        translations = join_speaker(unique, translations)
        self._begin_write(game)
        game["texts"] = None
        game["analysis"] = None
        if rgss:
            return write_translations_vxace(info.data_dir, translations, self._log, engine_type=info.engine_type)
        written = write_translations_mv_mz(info.data_dir, translations, self._log, language=self._settings["target"])
        self._rpgm_font_fix(info)
        if info.engine_type in ("mv", "mz"):
            import rpgm_coverage
            self._safely(lambda: self._report_coverage(
                *rpgm_coverage.coverage(info.data_dir, ignore=self._written(translations))))
        return written

    def _rpgm_backup_files(self, info: Any) -> Tuple[List[Path], List[Path]]:
        """(yedeklenecek dosyalar, Capri'nin ekleyeceği dosyalar): veri, plugins.js, sahne metinli eklentiler, yedek font."""
        from engine_rpgmaker import RGSS_EXT, plugins_file
        rgss = info.engine_type in RGSS_EXT
        files = sorted(info.data_dir.glob(f"*{RGSS_EXT[info.engine_type]}" if rgss else "*.json"))
        created: List[Path] = []
        if not rgss:
            from rpgm_scripts import script_files
            files += [plugins_file(info.data_dir)] if plugins_file(info.data_dir).is_file() else []
            files += script_files(info.data_dir)
            font = self._rpgm_font_status(info)
            if font and font["missing"] and not font["fixed"]:     # yedek font eklenecek: geri alınabilsin
                import rpgm_fonts
                extra, created = rpgm_fonts.backup_paths(info)
                files += [p for p in extra if p.is_file() and p not in files]
        return files, created

    def _rpgm_font_fix(self, info: Any) -> None:
        """Fontta olmayan harfler için yedek font; indirilemezse çeviri yine de yazılmış olur (uyarı verilir)."""
        import fallback_font
        import rpgm_fonts
        font = self._rpgm_font_status(info)
        if not (font and font["missing"] and not font["fixed"]):
            return
        try:
            rpgm_fonts.apply_fix(info, self._log, chars=fallback_font.target_chars(self._settings["target"]))
        except Exception as error:   # noqa: BLE001 — çeviri yazıldı; font yalnızca görünüm
            self._log(f"⚠ Yedek font eklenemedi ({error}); eksik harfler oyunda boş görünebilir.")

    def editor_apply(self, model: str) -> bool:
        """Önbellekteki (düzenlenmiş) çevirileri oyun dosyalarına yeniden yazar — API harcamaz."""
        def task():
            game = self._require_game()
            cache: Dict[str, str] = read_json(self._cache_path(model), {})
            if not cache:
                raise UserError("Bu model için önbellekte çeviri yok.")
            if self._game_updated(game):
                raise UserError("Oyun son çeviriden sonra güncellenmiş; eski dosyalar geri gelmesin diye düzenlemeler uygulanmadı. 'Çeviriyi başlat' ile yeni sürüme yaz (önbellekteki satırlar ücretsiz).")
            self._library.upsert(game["root"], touch=False, write_started=time.time())
            translation_plan.begin()
            try:
                written = getattr(self, f"_apply_{game['type']}")(game, packed_text.writable(cache))
            finally:
                unwritten = translation_plan.end().unwritten
            if unwritten and not written:
                raise UserError(f"{thousands(len(unwritten))} dosyanın hiçbiri yazılamadı. Oyun açıksa kapat ve tekrar dene; çeviriler "
                                "hazır, yeniden ödenmez.")
            status = (self._library.get(game["root"]) or {}).get("status")
            if status == "translated":
                self._library.upsert(game["root"], files_stamp=game_files_stamp(game["root"], game["type"]) or "",
                                     resume_stamp=self._resume_stamp(game), written_at=time.time())
            elif status == "paused":
                self._library.upsert(game["root"], resume_stamp=self._resume_stamp(game), written_at=time.time())
            game["texts"] = None
            game["analysis"] = None
            self._status(f"Düzenlemeler uygulandı: {thousands(written)} satır.", "ok")
            self._notify("Düzenlemeler oyuna uygulandı", f"{game['title']} · {thousands(written)} satır güncellendi", "ok", "check")
            self._report_unwritten(unwritten)

        return self._run_task("Uygulama", task)

    def _apply_renpy(self, game: Dict[str, Any], cache: Dict[str, str]) -> int:
        from engine_renpy import PENDING_MARK, analyze_game
        from renpy_text import decode_literal, encode_literal, find_source_before, last_literal_match
        info = analyze_game(game["root"], self._log, language=renpy_language_name(self._settings["target"]))
        tl_dir = info.tl_dir
        if not tl_dir.is_dir():
            raise UserError("Oyunda bu dilin çeviri klasörü yok; önce çeviriyi başlatın.")
        changed = 0
        for path in sorted(tl_dir.rglob("*.rpy")):
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                lines = handle.readlines()
            file_changed = False
            for index, raw in enumerate(lines):
                if raw.lstrip().startswith(("#", "old ")):
                    continue
                ending = "\r\n" if raw.endswith("\r\n") else "\n" if raw.endswith("\n") else ""
                body = raw[: -len(ending)] if ending else raw
                pending = body.rstrip().endswith(PENDING_MARK.strip())   # çevrilemeyip kaynağıyla yazılmış satır
                if pending:
                    body = body.rstrip()[: -len(PENDING_MARK.strip())].rstrip()
                match = last_literal_match(body)
                if not match:
                    continue
                try:
                    current = decode_literal(match.group(1))
                except (SyntaxError, ValueError):
                    continue
                source = find_source_before(lines, index)
                wanted = cache.get(source) if source is not None else None
                if wanted and (wanted != current or (pending and wanted != source)):   # elle düzeltme işareti kaldırır
                    lines[index] = body[: match.start()] + encode_literal(wanted) + body[match.end():] + ending
                    changed += 1
                    file_changed = True
            if file_changed:
                atomic_write_text(path, "".join(lines))
        if changed and self._settings.get("renpy_compile_check", True):
            from renpy_compile import compile_check
            self._stage("write", "Oyunun Ren'Py'siyle derleme denetimi")
            check = compile_check(info, tl_dir, self._log)
            if check["errors"]:
                self._notify("Derleme uyarısı", f"{len(check['errors'])} çeviri satırında Ren'Py derleme hatası kaldı; "
                             "ayrıntı Teknik günlükte.", "warn", "alert")
        return changed

    def _apply_unity(self, game: Dict[str, Any], cache: Dict[str, str]) -> int:
        from engine_unity import detect_unity_game, extract_texts_unity, write_translations_unity
        self._restore_originals(game)
        info = detect_unity_game(game["root"])
        texts, pack = self._with_xunity_pack(info, extract_texts_unity(info, self._log))
        info.runtime_missing = set((self._library.get(game["root"]) or {}).get("runtime_missing") or "")
        written = write_translations_unity(info, cache, texts, self._log, target_lang=self._settings["target"])
        return written + (self._write_xunity_pack(info, pack, cache) if pack else 0)

    def _write_xunity_pack(self, info: Any, pack: Any, translations: Dict[str, str]) -> int:
        """Türkçe çeviri paketini yazar, XUnity'yi hedef dile geçirir; oyunun fontunda hedef dilin harfleri yoksa
        XUnity'nin yedek fontunu açar (paketteki metin oyun içinde XUnity'nin fontuyla çizilir)."""
        import unity_xunity
        from unity_bepinex import font_fallback_configured, set_font_fallback
        target = self._settings["target"]
        written = unity_xunity.write_pack(pack, translations, target, self._log)
        if not info.font_turkish_support and not font_fallback_configured(Path(info.root)):
            self._safely(lambda: set_font_fallback(Path(info.root), target, log=self._log))
        return written

    def _offer_unity_reader(self, game: Dict[str, Any], info: Any, texts: List[Any]):
        """Bileşen okuyucusu gerekli ama kurulu değil: bir kez izin istenir, indirilip metinler yeniden okunur."""
        import unity_typed
        from engine_unity import detect_unity_game, extract_texts_unity
        if not self._ask("Unity bileşen okuyucusu", (
                "Bu oyunun metinleri Unity bileşenlerinde (PlayMaker, Naninovel, UI Text). Okumak için bileşen okuyucusu "
                f"({unity_typed.READER_SIZE_MB} MB, PyPI: TypeTreeGeneratorAPI {unity_typed.READER_VERSION}, SHA-256 "
                "doğrulamalı) bir kez indirilsin mi? Hayır dersen BepInEx ile çevrilebilir.")):
            game["reader_declined"] = True
            return texts, info
        self._status("Unity bileşen okuyucusu indiriliyor…")
        try:
            unity_typed.install_reader(log=self._log)
        except Exception as exc:
            self._log(f"Bileşen okuyucusu indirilemedi: {exc}")
            self._toast("Unity bileşen okuyucusu indirilemedi; çeviri BepInEx ile yapılabilir.", "warn")
            game["reader_declined"] = True
            return texts, info
        info = detect_unity_game(game["root"])
        game["info"] = info
        return extract_texts_unity(info, log=self._log), info

    def _apply_rpgmaker(self, game: Dict[str, Any], cache: Dict[str, str]) -> int:
        from engine_rpgmaker import (RGSS_EXT, detect_rpgmaker_game, join_speaker, note_translations, write_translations_mv_mz,
                                     write_translations_vxace)
        backup = self._restore_originals(game)
        info = detect_rpgmaker_game(game["root"])
        files, created = self._rpgm_backup_files(info)
        add_to_backup(backup, info.root, files, self._log, created)
        originals = list(dict.fromkeys(t.original for t in self._rpgm_extract(info)))
        cache = {**cache, **note_translations(originals, cache)}
        translations = {**cache, **join_speaker(originals, cache)}   # konuşmacı adı ve satır ayrı kayıtlı
        if info.engine_type in RGSS_EXT:
            return write_translations_vxace(info.data_dir, translations, self._log, engine_type=info.engine_type)
        written = write_translations_mv_mz(info.data_dir, translations, self._log, language=self._settings["target"])
        self._rpgm_font_fix(info)
        return written

    def _apply_unreal(self, game: Dict[str, Any], cache: Dict[str, str]) -> int:
        from engine_unreal import detect_unreal_game, extract_texts_unreal, write_translations_unreal
        info = detect_unreal_game(game["root"])
        texts = extract_texts_unreal(info, source_lang_code=self._lang_pair()[0], log=self._log)
        return write_translations_unreal(info, cache, texts, target_lang_code=self._settings["target"], log=self._log)
