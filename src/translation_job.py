"""
Capri — Çeviri işi
==================
`TranslationJob`, CapriBridge'in parçası: "Çeviriyi başlat"tan sonuca giden yol — ön denetimler, yarıda kalan işi
sürdürme, satırları motora gönderme (önbellek, sözlük, onay) ve özgün dosyalara dönme. Dosyaya yazma adımları
engine_steps.py'dedir.
"""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import cloud_providers
import gpu_runtime
import packed_text
import providers as prov
import text_discovery
import text_fit
import translation_check
import translation_plan
import unchanged
import untranslated
from backup_system import (FILES_IN_USE, capri_changed, changed_only_between, list_game_backups, restore_game_backup,
                           restore_written, written_state)
from engine_catalog import CLOUD_MODELS, IN_PLACE_ENGINES, MODEL_LABELS, TURKISH_ONLY_MODELS
from engine_common import Glossary, interjection_only, localize_interjection, TranslationCache
from game_detect import FILE_PICK_ENGINES, detect_any_game_type, file_lines, game_files_stamp, rpgm_files
from game_terms import term_inconsistencies
from library import ProjectLibrary
from progress import format_duration
from project_store import approved_lines, read_json, review_path_for, thousands, write_json
from user_errors import PROVIDERS_ACTION, UserError

HYBRID_ENGINES = ("opus", "nllb", "local", "ollama")   # karma motorda kısa satırlar için seçilebilen yerel motorlar
WRITE_WINDOW = 1800.0      # yarıda kesilen yazmada Capri'nin dosyaları bu süre (sn) içinde yazılmış olmalı
COST_CONFIRM_USD = 3.0     # ücretli API'de bu tutarın üstündeki çeviriler başlamadan onay ister


class TranslationJob:
    def _overflow_after_translate(self, game: Dict[str, Any], cache: Optional[Dict[str, str]] = None) -> List[str]:
        """Çeviriden sonra: metin kutusundan taşabilecek satırlar (yalnızca RPG Maker MV/MZ ve Ren'Py)."""
        if game["type"] not in text_fit.WIDTH_FUNCS:
            return []
        try:
            if game["type"] == "renpy":
                self._fit_path(game).unlink(missing_ok=True)     # çeviri klasörü yeniden üretildi
                self._fit_missing.discard(ProjectLibrary.key(game["root"]))
            limits = self._fit_limits(game)
            found = text_fit.overflowing(read_json(self._cache_path(), {}) if cache is None else cache, limits,
                                         game["type"])
        except Exception as exc:
            self._log(f"Metin kutusu denetimi yapılamadı: {exc}")
            return []
        if found:
            self._log(f"Metin kutusu denetimi: {thousands(len(found))} satır kutuya sığmayabilir (tahmin).")
            self._notify(f"{thousands(len(found))} satır kutuya sığmayabilir",
                         "Çevirisi orijinalinden uzun olup metin kutusunu aşabilecek satırlar editörde turuncu görünür. "
                         "'İncelenmelileri düzelt' bunları yapay zekâyla kısaltır.", "warn", "edit",
                         {"label": "Editörde aç", "page": "editor"})
        return list(found)

    def _record_review(self, cache_path: Path, failed: set, terms: Optional[Dict[str, str]] = None,
                       forced: Any = (), cache: Optional[Dict[str, str]] = None) -> None:
        """Geçerli çeviri alınamayan, oyun terimini kaybeden ve derleme denetiminin orijinaline döndürdüğü (forced)
        satırları editörde incelenmek üzere kaydeder. cache: zaten okunmuş önbellek (verilmezse dosyadan okunur)."""
        path = review_path_for(cache_path)
        cache = read_json(cache_path, {}) if cache is None else cache
        current = set(read_json(path, [])) | set(failed)
        terms_lost = set(term_inconsistencies(cache, terms or {}))
        lost = terms_lost | set(forced or ())
        pending = sorted(s for s in current | lost if s not in cache or cache.get(s) == s or s in lost)
        if terms_lost:
            self._log(f"Terim denetimi: {thousands(len(terms_lost))} satırda oyun terimi (karakter/yer adı) çeviride yok.")
            self._notify(f"{thousands(len(terms_lost))} satırda terim kayıp",
                         "Oyuna özel bir ad ya da terim kaynakta var ama çeviride yok. Editörde turuncu görünürler.",
                         "warn", "edit", {"label": "Editörde aç", "page": "editor"})
        if pending:
            write_json(path, pending)
        elif path.exists():
            path.unlink()
        if failed:
            self._notify(f"{thousands(len(failed))} satır incelenmeli",
                         ("Bu satırlar çeviri sağlayıcısının içerik filtresine takıldı ve kaynak dilde kaldı. Yeniden "
                          "denemek işe yaramaz; editörde elle çevirebilir ya da başka bir sağlayıcı seçebilirsin.")
                         if translation_check.mostly_blocked(failed) else
                         "Bu satırlar çevrilemedi ve kaynak dilde kaldı. Editörde düzeltebilir ya da çeviriyi yeniden başlatabilirsin.",
                         "warn", "edit", {"label": "Editörde aç", "page": "editor"})

    def _check_model_ready(self, game_type: Optional[str]) -> None:
        s = self._settings
        model, target = s["model"], s["target"]
        if model in TURKISH_ONLY_MODELS and target != "tr":
            raise UserError(f"{MODEL_LABELS[model]} yalnızca İngilizce → Türkçe çeviri yapabilir.")
        cfg = prov.load_provider_config()
        if model == "gemini":
            from gemini_translate import load_gemini_api_key
            if not (cfg.gemini_keys or load_gemini_api_key()):
                raise UserError("Gemini API anahtarı yok. Çeviri motorları sayfasından ekleyin.")
        elif model in cloud_providers.ALL:
            if not cloud_providers.configured(cfg, model):
                raise UserError(f"{MODEL_LABELS[model]} için " + ("sunucu adresi" if model == "custom" else "API anahtarı")
                                + " yok. Çeviri motorları sayfasından ekleyin.")
        elif model in CLOUD_MODELS:
            if not getattr(cfg, f"{model}_key"):
                raise UserError(f"{MODEL_LABELS[model]} API anahtarı yok. Çeviri motorları sayfasından ekleyin.")
        elif model == "ollama":
            ok, _models, msg = prov.test_ollama_service(cfg.ollama_host)
            if not ok:
                raise UserError(msg)
        elif model == "local":
            import local_llm
            model_id = self._local_model_id()
            if local_llm.server_exe() is None or not local_llm.model_installed(model_id):
                raise UserError(f"{local_llm.BY_ID[model_id]['label']} indirilmemiş. Yerel Modeller sayfasından tek "
                                "tıkla indirebilirsin (Ollama gerekmez).")
        else:
            status = prov.get_offline_model_status(model)
            if not status["is_ready"]:
                raise UserError(
                    f"{MODEL_LABELS[model]} modeli eksik ({status['present_count']}/{status['total_files']} dosya). "
                    "Yerel Modeller sayfasından indirin."
                )
            if status.get("backend") == "torch" and not gpu_runtime.ready():
                raise UserError(f"{MODEL_LABELS[model]} için PyTorch kurulu değil; Yerel Modeller sayfasından tek tıkla kur.")
            if status.get("backend") == "ct2" and not gpu_runtime.ct2_ready():
                raise UserError(f"{MODEL_LABELS[model]} için çalışma ortamı (≈40 MB) kurulu değil; Yerel Modeller "
                                "sayfasından modeli yeniden indir, ortam da kurulur.")
            prov.release_offline_engines()  # Önizleme modelini VRAM'den boşalt

    def translate(self, trial: int = 0, only: Optional[List[str]] = None, half: bool = False) -> bool:
        """trial > 0: deneme çevirisi (yalnızca ilk `trial` yeni satır modele gider; kalanı sonraki çeviride).
        only: yalnızca bu dosyaların satırları çevrilir (translatable_files adları; kalanı sonraki çeviride).
        half: satırlar toplu ve yarı fiyatlı istekle gider (half_price); yanıt gelince yeniden çağrılır."""
        chosen = [str(x) for x in only] if only else None
        return self._run_task("Çeviri", lambda: self._translate_game(trial=max(0, int(trial or 0)), only=chosen, half=bool(half)))

    def translatable_files(self) -> List[Dict[str, Any]]:
        """Dosya seçerek çeviri için açık oyunun dosyaları: Ren'Py betikleri ({name, size}), RPG Maker veri dosyaları
        ve Unity varlıkları ({name, lines, label}: harita / sahne adıyla), diğer motorlarda {name, lines}."""
        game = self._game
        if not game or game.get("type") not in FILE_PICK_ENGINES:
            return []
        try:
            if game["type"] == "renpy":
                from engine_renpy import analyze_game, script_names
                return script_names(analyze_game(game["root"], lambda *_: None))
            if game["type"] == "rpgmaker":
                from engine_rpgmaker import detect_rpgmaker_game
                info = game.get("info") or detect_rpgmaker_game(game["root"])
                texts = game.get("texts") if game.get("texts") is not None else self._rpgm_extract(info)
                return rpgm_files(texts, Path(info.data_dir))
            if game["type"] == "unity":
                from engine_unity import detect_unity_game, extract_texts_unity, file_groups
                info = game.get("info") or detect_unity_game(game["root"])
                texts = game.get("texts")
                if texts is None:              # büyük oyunda uzun sürer: çeviri başlayınca yeniden okunmasın
                    texts = extract_texts_unity(info, self._log)
                    if self._game is game and not self._busy:
                        game.update(info=info, texts=texts)
                return file_groups(info, texts)
            texts = game.get("texts")
            return file_lines(texts if texts is not None else self._file_engine_texts(game))
        except Exception as exc:                # bozuk bir varlık listeyi değil, yalnızca seçimi engellesin
            self._log(f"Oyunun dosyaları okunamadı: {exc}")
            return []

    def _file_engine_texts(self, game: Dict[str, Any]) -> List[Any]:
        """WOLF / Godot / TyranoScript / KiriKiri metinleri (analiz önbellekten geldiyse bellekte metin yoktur)."""
        quiet = lambda *_: None
        if game["type"] == "wolf":
            import engine_wolf
            info = engine_wolf.detect_wolf(game["root"])
            return engine_wolf.extract_texts(info, log=quiet) if info is not None and not info.archived else []
        if game["type"] == "rpgm2k":
            import engine_rpgm2k
            info = engine_rpgm2k.detect_rpgm2k(game["root"])
            return engine_rpgm2k.extract_texts(info, log=quiet) if info is not None else []
        if game["type"] == "godot":
            import engine_godot
            info = engine_godot.detect_godot(game["root"])
            if info is None or info.encrypted:
                return []
            engine_godot.load_details(info)
            return engine_godot.extract_texts(info, log=quiet)
        from engine_kag import detect_kag_game, extract_texts
        info = detect_kag_game(game["root"])
        return extract_texts(info, log=quiet) if info is not None and not info.encrypted else []

    def _already_done(self) -> Optional[Callable[[str], bool]]:
        """Kısmen çevrilmiş oyunda zaten Türkçe olan satırları tanıyan işlev (yalnızca Türkçe hedefte)."""
        s = self._settings
        return text_discovery.already_turkish if s["target"] == "tr" and s["source"] not in ("tr", "az") else None

    def _short_translator(self) -> Optional[Callable[[List[str]], Dict[str, str]]]:
        """Karma motor: bulut motoru seçiliyken kısa satırlar için yerel motor. "auto" indirilmiş OPUS-MT'yi, yoksa
        NLLB'yi kullanır; ayarda dahili yerel model ya da Ollama da seçilebilir. Seçilen motor hazır değilse kısa
        satırlar da bulutla çevrilir (günlüğe yazılır)."""
        s = self._settings
        if not s.get("hybrid") or s["model"] in ("local", "ollama", "opus", "nllb"):
            return None
        from engine_common import TranslationEngine, make_llm_engine
        source = self._game_source()
        choice = s.get("hybrid_engine") or "auto"
        kinds = ("opus", "nllb") if choice not in HYBRID_ENGINES else (choice,)
        for kind in kinds:
            if kind in ("local", "ollama"):
                llm = self._hybrid_llm(kind)
                if not llm:
                    continue

                def run_llm(lines: List[str], kind: str = kind, llm: Tuple[str, str] = llm) -> Dict[str, str]:
                    engine = make_llm_engine(kind, llm[0], llm[1], None, None, self._log, s["target"], source)
                    return engine.translate_batch(lines)
                return run_llm
            if kind == "opus" and (s["target"] != "tr" or source != "en"):
                continue
            status = prov.get_offline_model_status(kind)
            runtime = gpu_runtime.ct2_ready() if status.get("backend") == "ct2" else gpu_runtime.ready()
            if not (status.get("is_ready") and runtime):
                continue

            def run(lines: List[str], kind: str = kind) -> Dict[str, str]:
                if source not in text_discovery.CJK_LANGS:       # Japonca satır İngilizce modele verilmez: ana motora kalır
                    lines = [x for x in lines if not translation_check.has_cjk(x)]
                if not lines:
                    return {}
                engine = TranslationEngine(model_dir=prov.offline_model_dir(kind), model_kind=kind, log=self._log,
                                           source_lang=source, target_lang=s["target"])
                try:
                    return engine.translate_batch(lines)
                finally:
                    engine.unload_model()
            return run
        if choice != "auto":
            self._log(f"Karma motor: {MODEL_LABELS.get(choice, choice)} hazır değil; kısa satırlar da "
                      f"{MODEL_LABELS.get(s['model'], s['model'])} ile çevriliyor.")
        return None

    def _hybrid_llm(self, kind: str) -> Optional[Tuple[str, str]]:
        """Karma motor için hazır yerel LLM: (model, sunucu adresi) ya da None."""
        try:
            if kind == "local":
                import local_llm
                model_id = self._local_model_id(ocr=True)          # kısa satırlarda hızlı tek satır modeli
                ready = local_llm.server_exe() is not None and local_llm.model_installed(model_id)
                return (model_id, "") if ready else None
            cfg = prov.load_provider_config()
            ok, _models, _msg = prov.test_ollama_service(cfg.ollama_host)
            return (cfg.ollama_model, cfg.ollama_host) if ok and cfg.ollama_model else None
        except Exception as exc:
            self._log(f"Karma motor: {kind} denetlenemedi ({exc}).")
            return None

    def _model_notes(self) -> Dict[str, str]:
        """Seçili modeli kapanan ya da yakında kapanacak sağlayıcılar: {sağlayıcı: uyarı}."""
        cfg = prov.load_provider_config()
        notes = {pid: prov.model_note(cfg, pid) for pid in ("gemini", *CLOUD_MODELS)}
        return {pid: note for pid, note in notes.items() if note}

    def _warn_model_closing(self, model: str) -> None:
        """Kullanılan model kapandıysa ya da kapanacaksa oturumda bir kez bildirir."""
        note = self._model_notes().get(model)
        if note and note not in self._shown_model_notes:
            self._shown_model_notes.add(note)
            self._log(note)
            self._notify("Model kapanıyor", note, "warn", "alert", PROVIDERS_ACTION)

    @staticmethod
    def _game_info(game: Dict[str, Any]) -> Any:
        """Motorun oyun bilgisi; baştan çeviride orijinaller geri konunca yeniden okunur."""
        if game.get("info") is None:
            game["info"] = detect_any_game_type(game["root"])[1]
        return game["info"]

    def _translate_game(self, trial: int = 0, only: Optional[List[str]] = None, half: bool = False) -> None:
        """Seçili oyunu çevirir (görev iş parçacığında; toplu çeviri de bunu kullanır)."""
        game = self._require_game()
        if self._recover_game(Path(game["root"]), game["type"]):       # açılışta kilitli olan dosyalar
            game.update(info=detect_any_game_type(game["root"])[1], texts=None)
        game["only_files"] = only if only and game["type"] in FILE_PICK_ENGINES else None
        self._wait_for_analysis()
        self._check_model_ready(game["type"])
        self._refuse_same_language(game)
        s = self._settings
        paid = self._half_ready_to_run(game)           # yanıtı beklenen yarı fiyatlı istek: ücreti ödendi, yeniden sorulmaz
        if game["type"] != "renpy":            # Ren'Py'de satırların kesin listesi çeviri şablonuyla gelir (_translate_renpy)
            self._safely(lambda: self._offer_previous(game))
        updated = self._game_updated(game)
        current = self._library.get(game["root"]) or {}
        game.update(skip_backup=False, restored_from=None)     # önceki çalışmanın yedeği bu çalışmaya taşınmaz
        analysis = game.get("analysis")
        plan = self._estimate(game) if analysis else None
        cost = (plan or {}).get("cost") or {}
        half = half and not paid
        if half and not self._confirm_half(plan or {}):
            return
        if not (trial or half or paid) and s["model"] in CLOUD_MODELS and (cost.get("usd") or 0) >= COST_CONFIRM_USD and not self._ask(
                "Ücretli çeviri",
                (f"Oyunun tamamı {MODEL_LABELS[s['model']]} hesabından yaklaşık {cost['usd']:.2f} $ tutar "
                 f"({thousands(plan['pending'])} satır); seçtiğin dosyalar bunun bir kısmı. Devam edilsin mi?") if game["only_files"]
                else (f"Bu çeviri {MODEL_LABELS[s['model']]} hesabından yaklaşık {cost['usd']:.2f} $ tutabilir "
                      f"({thousands(plan['pending'])} satır). Devam edilsin mi?")):
            return
        status = current.get("status")
        if status == "translated" or (status != "paused" and self._capri_changed(game)):
            if not self._prepare_retranslation(game):
                return
        elif status == "paused":
            self._prepare_resume(game, current)
        elif updated:
            self._keep_update(game, current)
        # Orijinaller geri yüklenemediyse (yedek kapalı, eski sürümde yapılmış deneme) oyundaki çeviriler kaynak sanılmasın
        outputs = [t for src, t in read_json(self._cache_path(), {}).items() if isinstance(t, str) and t != src] \
            if (status == "paused" or updated) and game["type"] in IN_PLACE_ENGINES and not game.get("restored_from") else ()
        # Parmak izi yazma bitince yeniden kaydedilir: yarıda kesilen yazma "oyun güncellendi" sanılmasın
        self._library.upsert(game["root"], status="translating", model=s["model"], target=s["target"], resume_stamp="",
                             write_started=0, unwritten=[], source_lang=self._game_source(game) if self._game_source(game) != s["target"] else None)
        self._translating = True
        self._emit_project(game["root"])
        self._log(f"Çeviri başladı: {game['title']} · {MODEL_LABELS[s['model']]} · {s['source']} → {s['target']}")
        self._safely(lambda: self._warn_model_closing(s["model"]))
        if plan:
            self._eta_prior = plan["seconds"] / plan["pending"] if plan["pending"] else None
        if game["type"] in IN_PLACE_ENGINES:
            self._safely(lambda: self._warn_if_running(game, before=True))
        started = time.monotonic()
        self._left_behind = None
        failed: set = translation_check.Failed()       # nedenleriyle (sonuç bildirimi nedene göre öneride bulunur)
        self._safely(lambda: self._auto_character_names(game))
        self._seed_memory(self._cache_path())          # başka oyunlarda çevrilmiş arayüz metinleri
        if s["target"] != "tr":
            self._safely(self._drop_turkish_leftovers)
        translation_plan.begin(limit=trial or None, short_translate=self._short_translator(), outputs=outputs,
                               done_already=self._already_done(), brief=self._brief(), half_price=half,
                               accept_rest=self._accept_rest)
        try:
            written = getattr(self, f"_translate_{game['type']}")(game, failed)
        finally:
            run_plan = translation_plan.end()
            self._safely(lambda: self._settle_half(game))
            self._safely(lambda: self._save_line_info(game, run_plan.brief))
        took = int(time.monotonic() - started)
        self._learn_speed(game)
        cache = read_json(self._cache_path(), {})          # bir kez okunur, üç denetim paylaşır
        cache = cache if isinstance(cache, dict) else {}
        overflow = self._overflow_after_translate(game, cache)
        self._record_review(self._cache_path(), failed, self._project_glossary().get("terms") or {},
                            set((game.get("compile_check") or {}).get("reverted_sources") or ()) | set(overflow), cache)
        self._safely(lambda: self._learn_memory(self._cache_path(), cache))
        if not self._own_coverage(game) and written:
            self._safely(lambda: self._report_coverage(*self._gaps(game, cache.keys(), self._written(cache))))
        note = game.pop("result_note", None)
        if note and not written:     # köprü kuruldu ama henüz yazılacak satır yok: "tamamlandı" denmez
            self._library.upsert(game["root"], status="analyzed", last_action="BepInEx kuruldu", last_action_at=time.time())
            self._translating = False
            self._emit_project(game["root"])
            self._notify("BepInEx hazır", note, "ok", "download")
            return
        unwritten = run_plan.unwritten
        if unwritten and not written:
            raise UserError(f"{thousands(len(unwritten))} dosyanın hiçbiri yazılamadı. Oyun açıksa kapat ve tekrar dene; çeviriler "
                            "hazır, yeniden ödenmez.")
        if not written and not failed and game["type"] != "renpy":
            raise UserError("Oyuna yazılacak satır bulunamadı; oyunda değişiklik yapılmadı. Ayrıntı Teknik günlükte.")
        if failed and not written:
            if translation_check.mostly_blocked(failed):
                raise UserError(f"{thousands(len(failed))} satırın hiçbiri çevrilemedi: çeviri sağlayıcısının içerik filtresi "
                                "metinleri engelledi. Başka bir sağlayıcı seçip tekrar dene.")
            raise UserError(f"{thousands(len(failed))} satırın hiçbiri çevrilemedi. API anahtarını ve kotanı kontrol edip "
                            "tekrar dene.")
        partial = bool(game.pop("only_files", None))
        if (trial or partial) and run_plan.skipped:
            # Deneme ya da seçilen dosyalar: oyuna yazıldı; kalanı "Kaldığı yerden devam et" ile (önbellek sayesinde
            # yeniden ödenmez)
            done = run_plan.sent
            label = "Deneme çevirisi" if trial else "Seçilen dosyalar çevrildi"
            self._library.upsert(game["root"], status="paused", paused_done=done, paused_total=done + run_plan.skipped,
                                 last_action=label, last_action_at=time.time(), unwritten=unwritten,
                                 resume_stamp=self._resume_stamp(game), written_at=time.time())
            self._translating = False
            self._emit_project(game["root"])
            message = f"{thousands(done)} satır çevrildi, {thousands(run_plan.skipped)} satır kaldı"
            self._status(message, "ok")
            self._notify("Deneme çevirisi oyuna yazıldı" if trial else "Seçilen dosyalar oyuna yazıldı",
                         f"{game['title']} · {message}. Oyunda bak; beğenirsen 'Kaldığı yerden devam et'.", "ok", "check")
            self._report_unwritten(unwritten)
            self._safely(lambda: self._warn_if_running(game))
            self._ui.emit("done", {"written": written, "failed": len(failed), "took": took})
            return
        if unwritten:       # çevirilerin hepsi bellekte: "Yeniden dene" yalnızca yazma adımını yapar
            self._library.upsert(game["root"], status="paused", paused_done=0, paused_total=0, unwritten=unwritten,
                                 last_action="Bazı dosyalar yazılamadı", last_action_at=time.time(),
                                 last_result={"written": written, "failed": len(failed), "took": took},
                                 resume_stamp=self._resume_stamp(game), written_at=time.time())
            self._translating = False
            self._emit_project(game["root"])
            self._status(f"{thousands(written)} satır yazıldı, {thousands(len(unwritten))} dosya yazılamadı", "warn")
            self._report_unwritten(unwritten)
            self._safely(lambda: self._attention("error", "Bazı dosyalar yazılamadı", game["title"]))
            self._ui.emit("done", {"written": written, "failed": len(failed), "took": took})
            return
        self._library.upsert(game["root"], status="translated", translated_at=time.time(), written=written,
                             last_action="Çeviri tamamlandı", last_action_at=time.time(),
                             last_result={"written": written, "failed": len(failed), "took": took},
                             files_stamp=game_files_stamp(game["root"], game["type"]) or "",
                             resume_stamp=self._resume_stamp(game), written_at=time.time())
        self._translating = False
        if analysis:    # oyun dosyaları artık çevrili: yeniden okunursa Türkçe metin "kaynak" sanılır
            if self._left_behind:
                analysis["untranslated"] = untranslated.with_gap(analysis.get("untranslated") or [], *self._left_behind)
            game["analysis"] = analysis
            self._save_analysis(game, analysis)
            self._emit_estimate(game)
        self._emit_project(game["root"])
        message = f"{thousands(written)} satır oyuna yazıldı · {format_duration(max(took, 1))}"
        self._status(message, "ok")
        self._notify("Çeviri tamamlandı", f"{game['title']} · {message}", "ok", "check")
        self._safely(lambda: self._warn_if_running(game))
        self._safely(lambda: self._attention("done", "Çeviri tamamlandı", f"{game['title']} · {message}"))
        self._ui.emit("done", {"written": written, "failed": len(failed), "took": took})
        self._emit_stats()

    def _report_unwritten(self, names: List[str]) -> None:
        if names:
            listed = ", ".join(names[:3])
            text = (f"{listed} ve {thousands(len(names) - 3)} dosya daha. Oyun açıksa kapat ve yeniden dene; çeviriler hazır, "
                    "yeniden ödenmez." if len(names) > 3 else
                    f"{listed}. Oyun açıksa kapat ve yeniden dene; çeviriler hazır, yeniden ödenmez.")
            self._notify(f"{thousands(len(names))} dosya yazılamadı", text, "warn", "alert",
                         {"label": "Projeye git", "page": "studio"})

    def _warn_if_running(self, game: Dict[str, Any], before: bool = False) -> None:
        """Oyun açıkken çevrildiyse: oyunlar (Ren'Py, RPG Maker, XUnity…) çeviriyi açılışta yükler. before: çeviri
        başlarken; açık oyunun dosyaları kilitliyse yazma adımı başarısız olur."""
        from game_scanner import running_under
        running = running_under(Path(game["root"]))
        if running and before:
            self._notify("Oyun açık", "Çeviri bitince oyunun dosyaları değişecek. O zamana kadar oyunu kapat.", "warn", "alert")
        elif running:
            self._notify("Oyun hâlâ açık", f"{running[0]} çalışıyor. Çeviriyi görmek için oyunu kapatıp yeniden aç.",
                         "warn", "alert")

    def _prepare_retranslation(self, game: Dict[str, Any]) -> bool:
        """Zaten çevrilmiş oyun baştan çevrilirken dosyaları değişen motorlarda önce orijinaller geri yüklenir."""
        in_place = game["type"] in IN_PLACE_ENGINES
        if not self._ask("Baştan çevir", "Oyun orijinaline döndürülüp baştan çevrilecek; önbellekteki satırlar ücretsiz. "
                         "Devam edilsin mi?" if in_place else
                         "Oyun baştan çevrilecek; önbellekteki satırlar ücretsiz. Devam edilsin mi?"):
            return False
        if in_place:
            self._stage("backup", "Orijinal dosyalar geri yükleniyor")
            game.update(info=None, texts=None, skip_backup=True, restored_from=self._restore_originals(game))
        return True

    def _begin_write(self, game: Dict[str, Any], label: str = "Çeviri oyuna yazılıyor") -> None:
        """Yazma adımı. Başlangıç zamanı kaydedilir: yarıda kesilirse (elektrik, çökme) oyunda kalan yarım dosyalar
        devam ederken tanınır ve önce orijinaller geri yüklenir (bkz. _prepare_resume)."""
        self._library.upsert(game["root"], touch=False, write_started=time.time())
        self._stage("write", label)

    def _prepare_resume(self, game: Dict[str, Any], current: Dict[str, Any]) -> None:
        """Deneme, dosya seçimi ya da yarıda kesilen çeviri sonrası devam. Dosyaları yerinde değişen motorlarda önce
        orijinaller geri yüklenir; yoksa oyuna yazılmış çeviriler yeniden "kaynak" sayılıp bir kez daha çevrilir."""
        backup = self._original_backup(game)
        root = Path(game["root"])
        if backup is None or not capri_changed(backup, root):
            return
        stamp, started = current.get("resume_stamp") or "", float(current.get("write_started") or 0)
        if not stamp:
            if not started or not changed_only_between(backup, root, started, started + WRITE_WINDOW):
                return
            self._log("Önceki çeviri oyuna yazılırken yarıda kesilmiş; orijinal dosyalardan yeniden yazılacak.")
        self._stage("backup", "Orijinal dosyalar geri yükleniyor")
        game.update(info=None, texts=None, skip_backup=True, restored_from=self._restore_originals(game))

    def _game_updated(self, game: Dict[str, Any]) -> bool:
        """Oyun, Capri son yazdıktan sonra değişmiş mi (mağaza güncellemesi)? Değiştiyse kütüphaneye işlenir: önceki
        yedekler artık "orijinal" sayılmaz. Yalnızca oyunun dosyaları yerinde değişen motorlarda."""
        if game["type"] not in IN_PLACE_ENGINES:
            return False
        current = self._library.get(game["root"]) or {}
        status, last = current.get("status"), current.get("last_action")
        if status == "translated":
            changed = bool(current.get("files_stamp")) and current["files_stamp"] != game_files_stamp(game["root"], game["type"])
            changed = changed or (bool(current.get("resume_stamp")) and current["resume_stamp"] != self._resume_stamp(game))
        elif status == "paused":
            changed = bool(current.get("resume_stamp")) and current["resume_stamp"] != self._resume_stamp(game)
        else:
            return status == "analyzed" and last == "Oyun güncellenmiş"       # analizde ya da açılışta fark edilmiş
        if changed:
            self._log("Oyun dosyaları son çeviriden sonra değişmiş: yeni sürüm kaynak olacak ve yeniden yedeklenecek.")
            self._library.upsert(game["root"], touch=False, status="analyzed", files_changed_at=time.time(),
                                 last_action="Oyun güncellenmiş", last_action_at=time.time())
        return changed

    def _keep_update(self, game: Dict[str, Any], current: Dict[str, Any]) -> int:
        """Güncellenen oyun yeniden çevrilmeden önce: güncellemenin dokunmadığı, içinde eski çeviri duran dosyalar
        orijinaline döner; yeni gelen dosyalar olduğu gibi kaynak olur. Döndürülen dosya sayısını verir."""
        count = 0
        backups = [b for b in list_game_backups(Path(game["root"])) if b.engine == game["type"]]
        if backups:
            count = restore_written(backups[0], Path(game["root"]), float(current.get("write_started") or 0),
                                    float(current.get("written_at") or 0), self._log)
        game.update(info=None, texts=None)
        return count

    def _resume_stamp(self, game: Dict[str, Any]) -> str:
        """Kısmi çeviriden sonra oyunda bırakılan dosyaların parmak izi (yerinde yazılmayan motorda ya da yedek yoksa boş)."""
        backup = self._original_backup(game) if game["type"] in IN_PLACE_ENGINES else None
        return written_state(backup, Path(game["root"])) if backup else ""

    def _capri_changed(self, game: Dict[str, Any]) -> bool:
        """Kütüphane bilmese de (ör. yeni kurulum) oyun dosyaları Capri'nin orijinal yedeğinden farklı mı."""
        if game["type"] not in IN_PLACE_ENGINES:
            return False
        backup = self._original_backup(game)
        try:
            return backup is not None and capri_changed(backup, Path(game["root"]))
        except (OSError, ValueError):
            return False

    def _want_backup(self, game: Dict[str, Any]) -> bool:
        return bool(self._settings["backup"]) and not game.get("skip_backup")

    def _translate_strings(self, unique: List[str], cache_path: Path, pattern: Any, glossary: Glossary,
                           game_engine: str, failed: set, extra: Optional[str] = None,
                           engine_tags: Any = None, speakers: Optional[Dict[str, str]] = None,
                           source_lang: Optional[str] = None, places: Optional[Dict[str, str]] = None) -> Dict[str, str]:
        """Motor bağımsız: benzersiz metinleri seçili sağlayıcıyla çevirir (önbellek + sözlük).
        engine_tags: bulut motorlarının etiket denetiminde kullanılacak motor kuralı (yoksa Ren'Py/genel kural).
        speakers: {kaynak: konuşan karakter}, places: {kaynak: oyundaki yeri} — paketin bağlamına yazılır.
        Metnin içinde saklanan JSON modele paketiyle gitmez (packed_text)."""
        return packed_text.translate(unique, lambda lines: self._translate_lines(
            lines, cache_path, pattern, glossary, game_engine, failed, extra, engine_tags, speakers, source_lang, places),
            cache_path, source_lang or "en")

    def _translate_lines(self, unique: List[str], cache_path: Path, pattern: Any, glossary: Glossary, game_engine: str,
                         failed: set, extra: Optional[str], engine_tags: Any, speakers: Optional[Dict[str, str]],
                         source_lang: Optional[str], places: Optional[Dict[str, str]]) -> Dict[str, str]:
        from engine_common import TranslationEngine, make_llm_engine
        from gemini_translate import load_gemini_api_key, translate_with_gemini
        s, cfg, model = self._settings, prov.load_provider_config(), self._settings["model"]
        cache = TranslationCache(cache_path)
        cache.load()
        translations: Dict[str, str] = {}
        source = source_lang or self._checked_source(unique)
        picker = self._language_list(unique, source)
        approved = approved_lines(cache_path, cache.data)       # Editör'de onaylanan satır sözlük ve kurallardan önce gelir
        for src in unique:
            hit = approved.get(src) or glossary.lookup(src)
            if hit is not None:
                translations[src] = hit
            elif src in picker:
                translations[src] = picker[src]
            elif interjection_only(src):      # "Oh...", "Hmm": modele gitmez; Türkçede sabit tablo (önbellekteki eski çeviri ezilir)
                translations[src] = localize_interjection(src, s["target"])
            elif not re.search(r"[^\W\d_]", src):   # harf yok (sayı/noktalama); Japonca/Çince satırlar çevrilir
                translations[src] = src
        # Sözlük ve ünlem karşılıkları da çeviri belleğine yazılır: ilerleme tahmini ve editör onları çevrilmiş sayar
        fixed = {src: t for src, t in translations.items() if re.search(r"[^\W\d_]", src) and cache.get(src) != t}
        if fixed:
            cache.update(fixed)
            cache.save()
        # Önbellekte kendisiyle kayıtlı Çince/Japonca/Korece satır: eskiden "harf yok" sayılıp çevrilmeden bırakılmıştı.
        # Başka dile / alfabeye kaymış, kaynak dilde kalmış ya da Türkçe ek uyumu bozuk ("yutiyor", "kötü mi") eski
        # çeviriler de yeniden çevrilir (translation_check).
        turkish = s["target"].startswith("tr")
        if turkish:         # kurala göre onarılabilen ek uyumu bozuklukları yeniden çevrilmeden düzeltilir
            self._repair_suffixes(cache, {src: cache.get(src) for src in unique if cache.get(src) and src not in approved})

        again = unchanged.outdated([src for src in unique if src not in translations], cache.data, cache_path, s["target"], model)
        missing = [src for src in unique if src not in translations
                   and (src not in cache or src in again
                        or (turkish and src not in approved and translation_check.suffix_errors(cache.get(src) or "")))]
        # Yalnızca eki bozuk olan eski çeviri, yenisi alınamazsa (filtre, bağlantı) kaybolmasın: İngilizceden iyidir
        usable = {src: cache.get(src) for src in missing
                  if cache.get(src) and not translation_check.stale(src, cache.get(src), s["target"])}
        redo = sum(1 for src in missing if src in cache)
        self._log(f"Benzersiz: {thousands(len(unique))} · Önbellekte: {thousands(len(unique) - len(missing))} · Çevrilecek: {thousands(len(missing))}"
                  + (f" (önbellekteki {thousands(redo)} bozuk çeviri yenilenecek)" if redo else ""))
        brief = translation_plan.current().brief
        brief.speakers.update(speakers or {})
        brief.places.update(places or {})
        missing = translation_plan.prepare(missing, unique, cache.data, cache_path, self._log)
        extra = self._extra_instruction() if extra is None else extra
        if missing:
            if model == "gemini":
                translate_with_gemini(missing, cache.data, cache_path, load_gemini_api_key(), log=self._log,
                                      progress=self._progress, target_lang=s["target"], source_lang=source,
                                      game_engine=game_engine, failed_out=failed, extra_instruction=extra,
                                      protected=engine_tags)
            elif model in CLOUD_MODELS:
                prov.translate_with_cloud(model, missing, cache.data, cache_path, cfg, log=self._log,
                                          progress=self._progress, target_lang=s["target"], source_lang=source,
                                          game_engine=game_engine, failed_out=failed, extra_instruction=extra,
                                          protected=engine_tags)
            else:
                if model in ("ollama", "local"):
                    engine = make_llm_engine(model, self._llm_model(cfg), cfg.ollama_host, cache, pattern, self._log,
                                             s["target"], source, glossary=glossary)
                else:
                    engine = TranslationEngine(
                        model_dir=prov.offline_model_dir(model),
                        model_kind=model, cache=cache, glossary=glossary, protected_pattern=pattern, log=self._log,
                        source_lang=source, target_lang=s["target"],
                    )
                try:
                    options = {"failed_out": failed} if model in ("ollama", "local") else {}
                    translations.update(engine.translate_batch(missing, progress=self._progress, **options))
                finally:
                    if hasattr(engine, "unload_model") and getattr(engine, "_model", None) is not None:
                        engine.unload_model()
            unchanged.remember(missing, cache.data, cache_path, failed)
        kept = {src: old for src, old in usable.items() if src in failed or cache.get(src) == src}
        if kept:
            cache.update(kept)
            cache.save()
            failed.difference_update(kept)
        for src in unique:
            if src not in translations and cache.get(src) is not None:
                translations[src] = cache.get(src)
        if turkish:
            translations.update(self._repair_suffixes(cache, {s: t for s, t in translations.items() if s not in approved}))
        return translations

    def _original_backup(self, game: Dict[str, Any]) -> Any:
        """Oyunun şimdiki sürümünün orijinal (en eski geçerli) yedeği; yoksa None."""
        backups = [b for b in list_game_backups(Path(game["root"])) if b.engine == game["type"]]
        changed_at = (self._library.get(game["root"]) or {}).get("files_changed_at") or 0
        if changed_at:     # oyun güncellendi: önceki yedekler eski sürümün dosyaları, geri yüklenirse oyunu bozar
            backups = [b for b in backups if not self._old_version(b, changed_at)]
        return backups[-1] if backups else None      # liste yeniden eskiye: en eski = orijinal

    @staticmethod
    def _old_version(backup: Any, changed_at: float) -> bool:
        """Yedek, oyunun son güncellemesinden önceki sürüme mi ait?"""
        return bool(changed_at) and (not backup.path.exists() or backup.path.stat().st_mtime < changed_at)

    def _restore_originals(self, game: Dict[str, Any]) -> Any:
        backup = self._original_backup(game)
        if backup is None:
            raise UserError("Orijinal yedek yok; düzenlemeler için 'Çeviriyi başlat'ı kullan (önbellekteki satırlar ücretsiz).")
        ok, _count, msg = restore_game_backup(backup, Path(game["root"]), log=self._log)
        if not ok:
            raise (UserError if msg == FILES_IN_USE or msg.startswith("Yedek doğrulanamadı") else RuntimeError)(msg)
        return backup
