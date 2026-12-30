"""
Capri — Oyunun analizi
======================
`GameAnalysis`, CapriBridge'in parçası: kaç satır var, ne kadarı çevrilmiş, ne kadar sürer ve ne tutar; çevrilemeyen
içerik ve gözden kaçan metin (kapsam) denetimi. Sonuç oyunun parmak iziyle saklanır, dosyalar değişmediyse yeniden okunmaz.
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import cloud_providers
import project_store
import providers as prov
import swallowed
import text_discovery
import text_fit
import translation_plan
import unchanged
import untranslated
from engine_catalog import KAG_ENGINES, MODEL_LABELS, TURKISH_ONLY_MODELS
from engine_common import cache_file_for, TranslationCancelled
from game_detect import _detect_here, estimate_renpy_text, game_files_stamp
from half_price import saved as half_price_of
from languages import SUPPORTED_LANGUAGES, language_code, renpy_language_name, spoken
from progress import estimate, estimate_cost
from project_store import cache_path_for, project_glossary_path, read_json, thousands, write_json
from user_errors import describe_error, UserError

ANALYSIS_VERSION = 10    # analiz biçimi değişince eski kayıtlar yok sayılır (10: çevrilemeyenler listesi)
LEARN_MIN_LINES, LEARN_MIN_SECONDS = 20, 5.0
UNITY_LOCALIZATION_NOTE = ("Oyun, Unity'nin Localization paketini kullanıyor; dize tabloları dosyadan çevrilir. Veri "
                           "dosyası tablolarında Türkçe oyunun dil listesine eklenir; paketli tablolarda oyunda English'i "
                           "seçince Türkçe görünür.")
OUTDATED_NOTE = ("Oyun dosyaları çeviriden sonra değişmiş (oyun güncellenmiş olabilir); çeviri kaybolmuş ya da yeni satırlar "
                 "eklenmiş olabilir. Yeniden uygularken önbellekteki satırlar ücretsizdir, yalnızca yeni satırlar çevrilir.")


class GameAnalysis:
    def analyze(self, force: bool = False) -> bool:
        """
        Arka planda çalışır ve işlem kilidi tutmaz: analiz sürerken başka projeye geçilebilir (eski sonuç yok sayılır).
        Değişmemiş oyunun sonucu diskten anında gelir; "Yeniden analiz" (force) bunu atlar.
        """
        game = self._game
        if not game:
            self._toast("Önce bir oyun klasörü seçin.", "warn")
            return False
        if game.get("analysis") and not force:
            self._ui.emit("analysis", game["analysis"])
            return True
        if self._busy:
            self._toast("Devam eden işlem bitmeden analiz yapılamaz.", "warn")
            return False

        def work():
            try:
                analysis = self._analyze_now(game, force)
                if self._game is game:
                    self._ui.emit("analysis", analysis)
                    self._emit_project(game["root"])
            except Exception as exc:
                detail = describe_error(exc)
                self._safely(lambda: self._log(traceback.format_exc()))
                if self._game is game:
                    self._safely(lambda: self._ui.emit("task_error", {"label": "Analiz", **detail}))
            finally:
                if self._game is game:
                    self._ui.emit("analyzing", {"active": False, "path": game["root"]})
                if self._analysis_thread is threading.current_thread():
                    self._analysis_thread = None

        self._ui.emit("analyzing", {"active": True, "path": game["root"]})
        self._analysis_thread = threading.Thread(target=work, daemon=True, name="Analiz")
        self._analysis_thread.start()
        return True

    def _analyze_now(self, game: Dict[str, Any], force: bool = False) -> Dict[str, Any]:
        """Analizi bu iş parçacığında yapar (değişmemiş oyunun sonucu diskten gelir) ve kütüphaneyi günceller."""
        analysis = None if force else self._load_analysis(game)
        if analysis is None:
            text_discovery.set_source_language(self._settings["source"])
            untranslated.begin()
            analysis = getattr(self, f"_analyze_{game['type']}")(game)
            self._prepare_analysis(game, analysis)
            if analysis["source_lang"] != text_discovery.DEFAULT_LANG and game["type"] != "renpy":
                # Oyun başka dilde: metin bulma kuralları o dile göre bir kez daha çalışır
                text_discovery.set_source_language(analysis["source_lang"])
                untranslated.begin()
                analysis = getattr(self, f"_analyze_{game['type']}")(game)
                self._prepare_analysis(game, analysis)
            self._safely(lambda: self._list_untranslated(game, analysis))
            self._save_analysis(game, analysis)
        game["analysis"] = analysis
        text_discovery.set_source_language(analysis.get("source_lang") or self._settings["source"])
        current = self._library.get(game["root"]) or {}
        stamp = current.get("files_stamp")
        if current.get("status") == "translated" and stamp and stamp != game_files_stamp(game["root"], game["type"]):
            # Oyun güncellendi: çeviri kaybolmuş olabilir; eski yedekler artık "orijinal" sayılmaz
            self._library.upsert(game["root"], touch=False, status="analyzed", files_changed_at=time.time(),
                                 last_action="Oyun güncellenmiş", last_action_at=time.time())
            self._log("Oyun dosyaları çeviriden sonra değişmiş: çeviri yeniden uygulanmalı.")
            current = self._library.get(game["root"]) or {}
        analysis["advice"] = [a for a in (analysis.get("advice") or []) if a.get("action") != "reapply"]
        if current.get("last_action") == "Oyun güncellenmiş" and current.get("status") != "translated":
            analysis["advice"].insert(0, {"tone": "warn", "text": OUTDATED_NOTE, "action": "reapply",
                                          "action_label": "Çeviriyi yeniden uygula"})
        self._check_runtime_errors(game, analysis, current)
        self._safely(lambda: self._previous_advice(game, analysis))
        self._safely(lambda: self._proposal_advice(game, analysis))
        if game["type"] == "unity":
            self._safely(lambda: self._unity_seen_advice(game, analysis))
        stats = analysis.get("stats") or {}
        self._library.upsert(game["root"], touch=False, lines=analysis.get("lines"), unique=stats.get("unique"),
                             status=None if current.get("status") in ("translated", "paused", "error") else "analyzed")
        analysis["estimate"] = self._estimate(game)
        return analysis

    def _wait_for_analysis(self) -> None:
        """Çeviri, aynı dosyaları okuyan analizin bitmesini bekler."""
        thread = self._analysis_thread
        if thread is not None and hasattr(thread, "join"):
            thread.join()

    def _analysis_file(self, game: Dict[str, Any]) -> Path:
        return project_store.DATA_DIR / "analysis" / (cache_file_for(Path(game["root"]), project_store.DATA_DIR).stem + ".json")

    def _fingerprint(self, game: Dict[str, Any]) -> List[Any]:
        """Analizi etkileyen dosyaların boyut + tarihi: değişmişse sonuç yeniden hesaplanır."""
        if game.get("info") is None:   # baştan çeviride orijinaller geri yüklenince sıfırlanır
            game["info"] = _detect_here(Path(game["root"]))[1]
        info, paths = game["info"], []
        kind = game["type"]
        if kind == "unity":
            paths = [info.resources_assets_path, Path(info.root) / "BepInEx", info.streaming_assets_dir]
            if info.streaming_assets_dir:
                from engine_unity import loose_files
                paths += loose_files(info)
            try:   # Utage/I2 tabloları sharedassets/level dosyalarında, bileşen metinleri data.unity3d'de olabilir
                import unity_typed
                from engine_unity import _table_asset_files
                paths += list(_table_asset_files(info)) + unity_typed.containers(info) + [unity_typed.reader_dir()]
            except Exception:
                swallowed.note("Çevrilecek Unity dosyalarını sayma")
        elif kind == "unreal":
            import unreal_pak
            paths = [*info.pak_files, *info.locres_files, unreal_pak.repak_path()]
        elif kind == "rpgmaker":
            paths = [*Path(info.data_dir).glob("*"), info.archive_path]
        elif kind == "renpy":
            paths = [*Path(info.game_dir).glob("*")]
        elif kind in KAG_ENGINES:
            from engine_kag import files_stamp_paths
            paths = files_stamp_paths(Path(game["root"]))
        elif kind == "godot":
            from engine_godot import files_stamp_paths
            paths = files_stamp_paths(Path(game["root"]))
        elif kind == "wolf":
            from engine_wolf import files_stamp_paths
            paths = files_stamp_paths(Path(game["root"]))
        elif kind == "rpgm2k":
            from engine_rpgm2k import files_stamp_paths
            paths = files_stamp_paths(Path(game["root"]))
        stamp = []
        for path in paths:
            try:
                st = Path(path).stat()
                stamp.append([Path(path).name, st.st_size, st.st_mtime_ns])
            except (OSError, TypeError):
                pass
        target = self._settings["target"] if kind == "renpy" else ""   # Ren'Py analizi hedef dilin fontuna bakar
        return [ANALYSIS_VERSION, self._settings["source"], target, self._project_glossary()["aes_key"], sorted(stamp)]

    def _load_analysis(self, game: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        stored = read_json(self._analysis_file(game), None)
        if not isinstance(stored, dict) or stored.get("fingerprint") != json.loads(json.dumps(self._fingerprint(game))):
            return None
        game["uniques"], game["sample"] = stored.get("uniques"), stored.get("sample")
        self._log(f"Analiz önbellekten geldi: {game['title']}")
        return stored["analysis"]

    def _save_analysis(self, game: Dict[str, Any], analysis: Dict[str, Any]) -> None:
        data = {k: v for k, v in analysis.items() if k != "estimate"}
        self._safely(lambda: write_json(self._analysis_file(game), {
            "fingerprint": self._fingerprint(game), "analysis": data, "uniques": game.get("uniques"),
            "sample": game.get("sample")}, indent=None))

    def _prepare_analysis(self, game: Dict[str, Any], analysis: Dict[str, Any]) -> None:
        """Metin istatistikleri: kelime/karakter sayısı süre tahmininin temelidir."""
        analysis["path"] = game["root"]
        texts = game.get("texts")
        if texts is not None:
            uniques = list(dict.fromkeys(t.original for t in texts if t.original.strip()))
            if game["type"] == "rpgmaker":   # çeviriyle aynı birimler: konuşmacı adı ve satır ayrı
                from engine_rpgmaker import speaker_sources
                uniques = speaker_sources(uniques)
            game["uniques"] = uniques
            analysis["stats"] = {"unique": len(uniques), "chars": sum(len(u) for u in uniques),
                                 "words": sum(len(u.split()) for u in uniques), "exact": True}
        else:
            game["uniques"] = None
            analysis["stats"] = analysis.get("stats") or {}
        game["sample"] = analysis["stats"].pop("sample", None)       # Ren'Py: kesin liste yok, betiklerden örnek satırlar
        sample = game["sample"] or game["uniques"] or []
        analysis["source_lang"] = found = spoken(self._settings["source"], sample, self._settings["target"],
                                                 analysis.get("source_lang") or "en")
        if found == self._settings["target"] and self._earlier_source(game):
            analysis["source_lang"] = found = self._earlier_source(game)
        elif found == self._settings["target"]:
            analysis["advice"] = [*(analysis.get("advice") or []), {"tone": "warn", "text": self._same_language(found)}]
        if found != self._settings["source"]:
            name = SUPPORTED_LANGUAGES[found].name_native if found in SUPPORTED_LANGUAGES else found
            analysis["notes"] = [*(analysis.get("notes") or []), f"Kaynak dil: {name} (otomatik algılandı)"]

    def _workers(self, model: str) -> int:
        """Aynı anda giden istek sayısı (süre tahmini ve ölçülen hızın işçi başına kaydı için)."""
        if model in cloud_providers.TRANSLATE_IDS:
            return prov.cloud_parallel(model)        # bulut: partiler paralel gider (providers.translate_with_cloud)
        if model != "gemini":
            return 1
        keys = prov.load_provider_config().gemini_keys or []
        return max(1, min(len(keys), 4))

    def _estimate(self, game: Dict[str, Any]) -> Dict[str, Any]:
        """Seçili motor ve önbelleğe göre çevrilecek satır ve süre (önceki çevirilerde ölçülen hız varsa onunla)."""
        analysis = game.get("analysis") or {}
        stats = analysis.get("stats") or {}
        model, target = self._settings["model"], self._settings["target"]
        total = stats.get("unique") or 0
        if not total:
            return {"lines": 0, "cached": 0, "pending": 0, "chars": 0, "seconds": 0, "text": "", "basis": "prior",
                    "model": MODEL_LABELS.get(model, model), "exact": False}
        cache = read_json(cache_path_for(Path(game["root"]), game["type"], model, target), {})
        done = self._already_done() or (lambda text: False)
        uniques = game.get("uniques")
        if uniques:
            # harfsiz satır çevrilmez; önbellekte kaynak dilde kalmış satırlar yeniden isteneceği için sayılır
            again = self._outdated(game, cache, uniques)
            pending = [u for u in uniques if re.search(r"[^\W\d_]", u) and (u in again or (u not in cache and not done(u)))]
            cached, chars = len(uniques) - len(pending), sum(len(u) for u in pending)
        else:   # Ren'Py: kesin liste yok, ortalamadan kestirilir
            cached = min(len(cache) - len(self._outdated(game, cache, cache)), total)
            chars = int(stats.get("chars", 0) * (total - cached) / total)
        workers = self._workers(model)
        gpu = bool(self._gpu and self._gpu.get("cuda"))
        result = estimate(model, chars, workers, gpu, self._speeds)
        cfg = prov.load_provider_config()
        cost = estimate_cost(model, prov.selected_model(cfg, model), chars)
        if cost:
            cost["half_usd"] = half_price_of(model, prov.selected_model(cfg, model), cost["usd"])
        return {**result, "cost": cost, "lines": total, "cached": cached, "pending": total - cached, "chars": chars, "workers": workers,
                "model": MODEL_LABELS.get(model, model), "exact": bool(stats.get("exact"))}

    def _outdated(self, game: Dict[str, Any], cache: Dict[str, str], lines: Any) -> set:
        """Bellekte duran ama yeniden istenecek satırlar (unchanged.outdated); bellek dosyası değişmedikçe yeniden
        hesaplanmaz (ayar ekranı her değişiklikte tahmin ister)."""
        model, target = self._settings["model"], self._settings["target"]
        path = cache_path_for(Path(game["root"]), game["type"], model, target)
        key = (str(path), project_store.mtime_ns(path), project_store.mtime_ns(path.with_suffix(".asked")),
               len(cache), len(lines))
        if self._outdated_held[0] != key:
            keep = read_json(project_glossary_path(Path(game["root"])), {}).get("terms") or {}
            self._outdated_held = (key, unchanged.outdated(lines, cache, path, target, model, keep=keep))
        return self._outdated_held[1]

    def _emit_estimate(self, game: Dict[str, Any]) -> None:
        if game.get("analysis"):
            game["analysis"]["estimate"] = self._estimate(game)
            if self._game is game:
                self._ui.emit("estimate", game["analysis"]["estimate"])

    def font_preview(self, path: str) -> Optional[Dict[str, Any]]:
        """Hedef dilin örnek satırı oyunun fontuyla (ve Noto Sans indirilmişse eksik harfleri yedekten alarak) çizilir.
        Yalnızca açık oyunun klasöründeki font dosyaları."""
        import fallback_font
        import font_preview
        if not self._game or not path:
            return None
        font = Path(path)
        try:
            font.resolve().relative_to(Path(self._game["root"]).resolve())
            stat = font.stat()
        except (ValueError, OSError):
            return None
        if font.suffix.lower() not in font_preview.FONT_SUFFIXES or stat.st_size > font_preview.MAX_FONT:
            return None
        target = self._settings["target"]
        key = (str(font), stat.st_mtime_ns, target)
        if self._font_prev and self._font_prev[0] == key:
            return self._font_prev[1]
        text = font_preview.sample_text(target)
        out: Dict[str, Any] = {"name": font.name, "text": text, "image": font_preview.render(font, text)}
        noto = project_store.DATA_DIR / "fonts" / "NotoSans-Regular.ttf"
        if out["image"] and noto.is_file() and target in fallback_font.SUPPORTED_TARGETS:
            out["fallback"] = font_preview.render(font, text, noto)
        self._font_prev = (key, out)
        return out

    def _learn_speed(self, game: Dict[str, Any]) -> None:
        """Gerçek çeviri hızını kaydeder: bir sonraki tahmin bu bilgisayar ve hesaba göre olur."""
        lines, seconds = self._eta.worked()
        if lines < LEARN_MIN_LINES or seconds < LEARN_MIN_SECONDS:
            return
        stats = (game.get("analysis") or {}).get("stats") or {}
        per_line = stats.get("chars", 0) / stats["unique"] if stats.get("unique") else 45
        model = self._settings["model"]
        self._speeds.record(model, lines * per_line, seconds, self._workers(model))

    def _analyze_renpy(self, game: Dict[str, Any]) -> Dict[str, Any]:
        from engine_renpy import analyze_game, scan_game_fonts
        from languages import NO_FONT_FALLBACK, SUPPORTED_LANGUAGES
        target = self._settings["target"]
        native = SUPPORTED_LANGUAGES[target].name_native if target in SUPPORTED_LANGUAGES else target
        info = analyze_game(game["root"], self._log, language=renpy_language_name(target))
        game["info"] = info
        for name in info.unreadable:
            untranslated.note(untranslated.FORMAT, name)
        fonts = scan_game_fonts(info)
        bad_fonts = [f for f in fonts if f.get("missing_chars")]
        game["texts"] = None
        stats = estimate_renpy_text(Path(info.game_dir), target)
        scripts = info.loose_rpy + info.packed_rpy
        compiled = info.loose_rpyc + info.packed_rpyc
        notes = [
            f"{scripts} .rpy / {compiled} .rpyc betik dosyası, {len(info.archives)} RPA arşivi",
            f"Mevcut çeviri dosyası: {info.existing_tl_files}",
            f"Font: {len(fonts) - len(bad_fonts)} uyumlu, {len(bad_fonts)} eksik harfli"
            + (" (otomatik font yaması uygulanacak)" if bad_fonts else ""),
        ]
        for note in notes:
            self._log(note)
        return {
            "engine": "renpy", "lines": None, "unique": None, "files": scripts or compiled,
            "notes": notes, "sample": "", "stats": stats,
            "engine_detail": "Ren'Py",
            "font_file": ((bad_fonts or fonts)[0].get("path") if fonts else None),
            "font": {"ok": not bad_fonts, "text": "Uyumlu" if not bad_fonts
                     else ("Font gerekli" if target in NO_FONT_FALLBACK else "Otomatik düzeltilecek")},
            "advice": ([{"tone": "warn", "text": f"Oyunun fontlarında {native} karakterleri yok; uygun bir font "
                                                 "eklemezsen metinler görünmeyebilir."} if target in NO_FONT_FALLBACK else
                        {"tone": "info", "text": f"{len(bad_fonts)} fontta {native} harfleri eksik. Capri çeviride otomatik font yaması uygular."}]
                       if bad_fonts else [])
                      + ([{"tone": "info", "text": f"Oyunda daha önce yapılmış {native} çeviri dosyaları var; mevcut çalışmanın üzerine devam edilir."}]
                         if info.existing_tl_files else []),
            "summary": f"{scripts or compiled} betik dosyası bulundu.",
            "meta": f"{scripts or compiled} betik dosyası",
        }

    def _analyze_unity(self, game: Dict[str, Any]) -> Dict[str, Any]:
        from engine_unity import detect_unity_game, extract_texts_unity
        info = game["info"] or detect_unity_game(game["root"])
        game["info"] = info
        texts = extract_texts_unity(info, log=self._log)
        if info.typed_reader_missing and not game.get("reader_declined"):
            texts, info = self._offer_unity_reader(game, info, texts)
        texts, pack = self._with_xunity_pack(info, texts)
        if self._settings["target"] == "en":            # font denetimi Türkçe harfler içindir
            info.font_turkish_support, info.missing_font_chars = True, []
        game["texts"] = texts
        unique = len({t.original for t in texts if t.original.strip()}) + (len(pack.values) if pack else 0)
        notes = [
            f"{info.game_title} · Unity {info.runtime}",
            f"Lokalizasyon varlığı: {len(info.localization_text_assets)}",
            "Font: Türkçe karakter uyumlu" if info.font_turkish_support
            else f"Font: eksik karakterler {''.join(info.missing_font_chars)}",
            f"Çevrilebilir metin: {thousands(len(texts) + (len(pack.pairs) if pack else 0))} satır ({thousands(unique)} benzersiz)",
        ]
        if pack:
            notes.append(f"Oyunda hazır çeviri paketi (XUnity, {pack.lang}): {thousands(len(pack.values))} metin. "
                         "Türkçe bu paketten yapılır, XUnity Türkçeye geçirilir.")
        import bepinex_installer
        utage = sum(1 for t in texts if t.format_type == "utage")
        typed = info.typed_counts
        localized = sum(1 for t in texts if t.format_type in ("loc_file", "loc_bundle"))
        needed = (not texts and not pack) or (info.runtime == "IL2CPP" and not utage and not typed and not localized
                                                and not pack)
        installed = bepinex_installer.is_installed(info.root)
        if utage:
            notes.append(f"Utage senaryosu açık: {thousands(utage)} satır. BepInEx gerekmez; oyunda English'i seç.")
        naninovel = typed.get("naninovel", 0) + typed.get("naninovel_ui", 0)
        if naninovel:
            notes.append(f"Naninovel senaryosu açık: {thousands(typed.get('naninovel', 0))} satır, "
                         f"{thousands(typed.get('naninovel_ui', 0))} arayüz metni. BepInEx gerekmez; oyunda English'i seç.")
        elif typed:
            notes.append(f"Bileşenlerde açık metin: {thousands(typed.get('fsm', 0))} PlayMaker, {thousands(typed.get('ui', 0))} arayüz, "
                         f"{thousands(typed.get('xml', 0))} tablo satırı. BepInEx gerekmez; oyunda English'i seç.")
        # IL2CPP: metin derlenmiş kodda/tipsiz veride. Mono: veri açık ama Capri'nin okuyamadığı bir yapıda (PlayMaker,
        # Adventure Creator, tek paket data.unity3d…). İkisinde de oyunda görünen metni BepInEx + XUnity yakalar.
        bundled = (Path(info.data_dir) / "data.unity3d").is_file() if getattr(info, "data_dir", None) else False
        from engine_unity import localization_tables
        loc_tables = localization_tables(info)
        if loc_tables:
            notes.append(f"Unity Localization: {thousands(len(loc_tables))} dize tablosu dosyası, {thousands(localized)} metin.")
        if needed:
            notes.append(("Tüm veri tek pakette (data.unity3d)" if bundled and info.runtime != "IL2CPP"
                          else "Metinler dosyada açık değil")
                         + ": çeviri BepInEx + XUnity.AutoTranslator ile yapılır"
                         + (" (kurulu)." if installed else " — tek tıkla kurulur."))
        for note in notes:
            self._log(note)
        return {
            "engine": "unity", "lines": len(texts), "unique": unique, "notes": notes,
            "engine_detail": f"Unity · {info.runtime}",
            "font": {"ok": info.font_turkish_support,
                     "text": "Uyumlu" if info.font_turkish_support else "Eksik: " + " ".join(info.missing_font_chars[:8])},
            "advice": ([{"tone": "info", "text": (
                            ("Metinler dosyalarda açık değil; çeviri oyun içinde BepInEx ile gösterilir (BepInEx kurulu)."
                             if installed else
                             "Metinler dosyalarda açık değil; çeviri oyun içinde BepInEx ile gösterilir (kurulumda iznin istenir).")
                            if info.runtime == "IL2CPP" else
                            ("Bu oyunun metinleri dosyadan çevrilemiyor. Çeviri, oyun içinde BepInEx + XUnity.AutoTranslator "
                             "ile yapılır (BepInEx kurulu)." if installed else
                             "Bu oyunun metinleri dosyadan çevrilemiyor. Çeviri, oyun içinde BepInEx + XUnity.AutoTranslator "
                             "ile yapılır; kurulum için iznin istenir."))}]
                       if needed else [])
                      + ([{"tone": "info", "text": "Utage senaryosu: oyunda dil olarak English'i seçince Türkçe görünür."}] if utage else [])
                      + ([{"tone": "info", "text": "Metinler oyunun bileşenlerinden okundu. Oyunda dil olarak English'i seçince Türkçe görünür."}] if typed and not naninovel else [])
                      + ([{"tone": "info", "text": "Naninovel oyunu: oyunda dil olarak English'i seçince Türkçe görünür."}] if naninovel else [])
                      + ([{"tone": "info", "text": UNITY_LOCALIZATION_NOTE}] if loc_tables else [])
                      + (self._font_advice(info) if not info.font_turkish_support else []),
            "bepinex": {"needed": needed, "installed": installed,
                        "managed": bepinex_installer.manifest_file(Path(info.root)) is not None},
            "sample": texts[0].original if texts else (pack.values[0] if pack else ""),
            "summary": f"{thousands(len(texts) + (len(pack.pairs) if pack else 0))} satır ({thousands(unique)} benzersiz) bulundu.",
            "meta": f"{thousands(unique)} satır",
        }

    def _unity_seen_advice(self, game: Dict[str, Any], analysis: Dict[str, Any]) -> None:
        """XUnity'nin oyunda görüp çeviremediği metinler oyun oynandıkça artar: analiz diskten gelse de her açılışta
        yeniden sayılır. Çeviri belleğinde karşılığı olan (ör. aynen bırakılan "Ultra") ve dil adı sayılmaz."""
        import unity_xunity
        from unity_bepinex import is_bepinex_installed
        analysis["advice"] = [a for a in analysis.get("advice") or [] if a.get("kind") != "seen"]
        root = Path(getattr(game.get("info"), "root", None) or game["root"])
        if not is_bepinex_installed(root):
            return
        try:
            # analiz arka planda sürerken başka projeye geçilmiş olabilir: yol analiz edilen oyundan
            path = cache_path_for(Path(game["root"]), game["type"], self._settings["model"], self._settings["target"])
            cache = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
        seen = [t for t in unity_xunity.seen_untranslated(root, self._settings["target"]) if not language_code(t)]
        numbered = unity_xunity.number_templates(seen)          # çeviride olduğu gibi: kalıp başına bir metin
        members = {text for group in numbered.values() for text in group}
        seen = [t for t in [t for t in seen if t not in members] + list(numbered) if t not in cache]
        if seen:
            analysis["advice"].append({
                "tone": "info", "kind": "seen", "action": "translate", "action_label": "Çevir",
                "text": f"Oyunu oynarken görülen {thousands(len(seen))} metin henüz çevrilmedi. "
                        "Çevir'e bir kez daha basınca bunlar da çevrilir."})

    def _unity_number_templates(self, seen: List[str]) -> Tuple[List[str], Dict[str, List[str]]]:
        """Sayısı değişen görülmüş metinler kalıba indirilir ("Gold: 1234", "Gold: 1250" → "Gold: {0}"): kalıp bir kez
        çevrilir, oyunda her sayıyla eşleşir. (çevrilecek metinler, {kalıp: üyeler})"""
        import unity_xunity
        numbered = unity_xunity.number_templates(seen)
        if not numbered:
            return seen, {}
        members = {text for group in numbered.values() for text in group}
        self._log(f"Sayısı değişen {thousands(len(members))} metin {thousands(len(numbered))} kalıba indirildi (XUnity düzenli ifadesi)")
        return [text for text in seen if text not in members] + sorted(numbered), numbered

    def _unity_seen_untranslated(self, info: Any, texts: List[Any], pack: Any) -> List[str]:
        """XUnity'nin oyunda görüp çeviremediği (Passthrough kaydı), dosyalardan çıkarılan metinler dışındaki metinler.
        Dil adları kendi kuralıyla çevrildiği için sayılmaz."""
        import unity_xunity
        known = {t.original for t in texts} | set(pack.values if pack else ())
        return [t for t in unity_xunity.seen_untranslated(info.root, self._settings["target"])
                if t not in known and not language_code(t)]

    def _with_xunity_pack(self, info: Any, texts: List[Any]) -> Tuple[List[Any], Any]:
        """Oyunun gösterdiği dil XUnity çeviri paketinden geliyorsa (ör. hayran İngilizcesi) paket ve paketin
        karşılığını verdiği metinler dışındaki metinler. Paketteki satırlar oyun dosyasında ayrıca çevrilmez."""
        import unity_xunity
        pack = unity_xunity.find_pack(info.root, self._lang_pair()[0], self._settings["target"])
        if pack:
            texts = [t for t in texts if t.original.strip() not in pack.pairs]
        return texts, pack

    NO_LOCRES_NOTE = ("Bu oyunda kaynak dilde Unreal dil dosyası (.locres) yok; metinler büyük olasılıkla oyunun kendi "
                      "varlıklarına gömülü. Capri onlara yazamıyor; bu oyunda ekran çevirisini (OCR) kullanabilirsin.")

    def _analyze_unreal(self, game: Dict[str, Any]) -> Dict[str, Any]:
        from engine_unreal import detect_unreal_game, extract_texts_unreal
        info = game["info"] or detect_unreal_game(game["root"])
        game["info"] = info
        texts = extract_texts_unreal(info, source_lang_code=self._lang_pair()[0], log=self._log)
        pak_note = ""
        if not texts and info.pak_files:
            import unreal_pak
            if unreal_pak.repak_path():
                try:
                    texts, _staging = self._unreal_pak_texts(game, info)
                    pak_note = "Metinler .pak içinden okundu; çeviri Paks/~mods altına yama paketi olarak yazılır."
                except unreal_pak.NeedsAesKey:
                    pak_note = ("Paketler AES ile şifreli. Oyunun AES anahtarını Sözlük → Bu oyun sekmesine girip "
                                "yeniden analiz et.")
                except unreal_pak.UnsupportedContainer:
                    pak_note = ("Bu oyunun paket biçimi çok yeni; açık kaynak araçlar henüz okuyamıyor. Bu oyunda ekran çevirisini (OCR) kullanabilirsin.")
            else:
                pak_note = ("Metinler .pak paketlerinde; çeviri başlarken repak aracı (~2 MB) için izin istenir.")
            if not texts and not pak_note.startswith(("Paketler", "Metinler .pak paketlerinde", "Bu oyunun paket")):
                pak_note = "Metinler .pak içinde yok; oyun IoStore kullanıyorsa retoc aracı (~3 MB) için izin istenir." \
                    if info.has_iostore and not unreal_pak.retoc_path() else self.NO_LOCRES_NOTE
        game["texts"] = texts
        unique = len({t.original for t in texts if t.original.strip()})
        notes = [
            f"Unreal {info.engine_version} · Proje: {info.game_project_name}",
            f"PAK: {len(info.pak_files)} · IoStore: {'var (.utoc/.ucas)' if info.has_iostore else 'yok'}",
            f".locres dosyası: {len(info.locres_files)}",
            f"Çevrilebilir metin: {thousands(len(texts))} satır ({thousands(unique)} benzersiz)",
        ]
        if pak_note:
            notes.append(pak_note)
        elif not texts:
            notes.append("Açıkta .locres bulunamadı.")
        for note in notes:
            self._log(note)
        return {
            "engine": "unreal", "lines": len(texts), "unique": unique, "notes": notes,
            "engine_detail": f"Unreal {info.engine_version}",
            "advice": [{"tone": "warn" if "AES" in pak_note or "OCR" in pak_note else "info", "text": pak_note}] if pak_note
                      else ([] if texts else [{"tone": "warn", "text": "Bu oyunda çevrilecek metin bulunamadı."}]),
            "sample": texts[0].original if texts else "",
            "summary": f"{thousands(len(texts))} satır ({thousands(unique)} benzersiz) bulundu.",
            "meta": f"{thousands(unique)} satır",
        }

    @staticmethod
    def _rgss_loose(info: Any) -> bool:
        from engine_rpgmaker import RGSS_EXT
        return info.engine_type in RGSS_EXT and any(Path(info.data_dir).glob(f"*{RGSS_EXT[info.engine_type]}"))

    @staticmethod
    def _rgss_archive(info: Any) -> Optional[Path]:
        """Şifreli RGSS arşivi (varsa). Oyun arşivi klasördeki dosyalara tercih ettiği için önce açılmalıdır."""
        from engine_rpgmaker import RGSS_EXT
        if info.engine_type not in RGSS_EXT:
            return None
        import rgss_archive
        return rgss_archive.find_archive(Path(info.root))

    def _rpgm_extract(self, info: Any) -> list:
        from engine_rpgmaker import extract_texts_mv_mz, extract_texts_vxace
        if info.engine_type in ("mv", "mz"):
            return extract_texts_mv_mz(info.data_dir, log=self._log)
        archive = self._rgss_archive(info)
        if archive:  # analiz: yalnızca Data/ girdileri geçici klasöre açılır, oyuna dokunulmaz
            import rgss_archive
            preview = project_store.DATA_DIR / "rgss_preview"
            shutil.rmtree(preview, ignore_errors=True)
            rgss_archive.extract_data(archive, preview)
            try:
                return extract_texts_vxace(preview, log=self._log, engine_type=info.engine_type)
            finally:
                shutil.rmtree(preview, ignore_errors=True)
        if self._rgss_loose(info):
            return extract_texts_vxace(info.data_dir, log=self._log, engine_type=info.engine_type)
        return []

    def _rgss_unpack(self, game: Dict[str, Any], info: Any) -> Any:
        """Şifreli arşivi kullanıcıya sorarak oyun klasörüne açar; yeni oyun bilgisini döndürür."""
        import rgss_archive
        from engine_rpgmaker import detect_rpgmaker_game
        archive = self._rgss_archive(info)
        size_mb = max(1, archive.stat().st_size // (1 << 20))
        if not self._ask("Şifreli arşiv açılacak",
                         f"{info.version_label} oyununun dosyaları şifreli {archive.name} arşivinde. Capri arşivi oyun "
                         f"klasörüne açacak (~{size_mb} MB) ve orijinalini yedekleyecek; Yedekler'den geri alınabilir. "
                         "Devam edilsin mi?"):
            raise TranslationCancelled()
        self._stage("prepare", f"{archive.name} arşivi açılıyor")
        self._progress_unit = "dosya"
        rgss_archive.unpack(Path(info.root), log=self._log, progress=self._progress)
        self._progress_unit = "satır"
        self._notify("Arşiv açıldı", f"{archive.name} oyun klasörüne çıkarıldı; orijinali yedeklendi.", "ok", "archive")
        info = detect_rpgmaker_game(game["root"])
        game["info"] = info
        return info

    def _analyze_rpgmaker(self, game: Dict[str, Any]) -> Dict[str, Any]:
        import rpgm_fonts
        from engine_rpgmaker import detect_rpgmaker_game
        info = game["info"] or detect_rpgmaker_game(game["root"])
        game["info"] = info
        texts = self._rpgm_extract(info)
        game["texts"] = texts
        self._safely(lambda: self._save_fit(game, text_fit.rpgm_limits(texts, info.data_dir, info.engine_type)))
        unique = len({t.original for t in texts if t.original.strip()})
        notes = [
            f"{info.version_label} · {info.map_count} harita · {len(info.json_files)} JSON",
            f"Çevrilebilir metin: {thousands(len(texts))} satır ({thousands(unique)} benzersiz)",
        ]
        in_plugins = sum(1 for t in texts if Path(t.file_path).suffix == ".js" and Path(t.file_path).name != "plugins.js")
        if in_plugins:
            notes.append(f"Eklenti dosyalarında {thousands(in_plugins)} metin bulundu (sahneler, açıklamalar)")
        archive = self._rgss_archive(info)
        if archive:
            notes.append(f"Veriler şifreli {archive.name} arşivinde; çeviri başlarken açılır (iznin istenir), "
                         "orijinali yedeklenir.")
        font = self._rpgm_font_status(info)
        for note in notes:
            self._log(note)
        font_advice = []
        if font and font["missing"] and not font["fixed"]:
            font_advice = [{"tone": "warn", "text": f"Oyunun fontunda {' '.join(font['missing'])} yok; çeviri yazılırken "
                            "yalnızca bu harfler için açık lisanslı bir yedek font (Noto Sans) eklenir, oyunun kendi "
                            "fontu aynen kalır. Yedekler'den geri alınabilir."}]
        return {
            "engine": "rpgmaker", "lines": len(texts), "unique": unique, "notes": notes,
            "engine_detail": info.version_label,
            "font_file": (str(rpgm_fonts.fonts_dir(info) / font["font"]) if font and font.get("font") else None),
            "font": ({"ok": not font["missing"] or font["fixed"],
                      "text": "Uyumlu" if not font["missing"] else ("Yedek fontla" if font["fixed"]
                                                                     else "Eksik: " + " ".join(font["missing"][:8]))}
                     if font and not font["unknown"] else None),
            "advice": ([{"tone": "info", "text": f"Veriler şifreli {archive.name} arşivinde; çeviri başlarken açılır, "
                                                 "orijinali yedeklenir."}] if archive else []) + font_advice,
            "sample": texts[0].original if texts else "",
            "summary": f"{thousands(len(texts))} satır ({thousands(unique)} benzersiz) bulundu.",
            "meta": f"{thousands(unique)} satır",
        }

    def _game_source(self, game: Optional[Dict[str, Any]] = None) -> str:
        """Analizde algılanan kaynak dil; analiz yoksa ayardaki (otomatikse İngilizce)."""
        analysis = (game or self._game or {}).get("analysis") or {}
        return analysis.get("source_lang") or self._lang_pair()[0]

    def _earlier_source(self, game: Optional[Dict[str, Any]]) -> str:
        """Capri bu oyunu daha önce çevirdiyse o zamanki kaynak dil: dosyalarda artık çeviri de var, metinden tanınamaz."""
        known = ((self._library.get(game["root"]) if game else None) or {}).get("source_lang") or ""
        return known if known != self._settings["target"] else ""

    def _checked_source(self, unique: List[str], default: str = "en", game: Optional[Dict[str, Any]] = None) -> str:
        """Oyunun kaynak dili; yalnızca İngilizceden çeviren motor seçiliyse ve oyun başka dildeyse durur."""
        source = spoken(self._settings["source"], unique, self._settings["target"], default)
        if self._settings["model"] in TURKISH_ONLY_MODELS and source != "en":
            raise UserError(f"{MODEL_LABELS[self._settings['model']]} yalnızca İngilizceden çevirir; bu oyunun dili "
                            f"{source}. Gemini, OpenAI, Claude ya da NLLB seç.")
        if source == self._settings["target"]:
            source = self._earlier_source(game or (self._game if self._translating else None))
            if not source:
                raise UserError(self._same_language(self._settings["target"]))
        return source

    @staticmethod
    def _same_language(code: str) -> str:
        name = SUPPORTED_LANGUAGES[code].name_native if code in SUPPORTED_LANGUAGES else code
        return (f"Oyunun metinleri zaten hedef dilde görünüyor ({name}). Başka bir hedef dil seç; "
                "oyun aslında başka dildeyse kaynak dili elle seç.")

    def _refuse_same_language(self, game: Dict[str, Any]) -> None:
        """Oyuna dokunmadan önce: kaynak ile hedef aynıysa ya da Ren'Py oyununun kendi İngilizcesi varsa durur."""
        target, sample = self._settings["target"], game.get("sample") or game.get("uniques")
        if sample:
            self._checked_source(sample, (game.get("analysis") or {}).get("source_lang") or "en", game)
        if game["type"] == "renpy" and target == "en":
            from engine_renpy import analyze_game, own_english
            if not self._cache_path().is_file() and \
                    own_english(analyze_game(game["root"], self._log, language=renpy_language_name(target))):
                raise UserError("Oyunun kendi İngilizce çevirisi var: oyunun dil ayarından English'i seç. Capri onun üzerine yazmaz.")

    def _exclude_unchosen_scripts(self, info: Any, tl_dir: Path, chosen: set) -> None:
        """Dosya seçerek çeviri: seçilmeyen betiklerin şablonlarındaki satırlar bu çalışmada modele gitmez."""
        from engine_renpy import collect_empty_entries, script_names, sources_outside
        cache = read_json(self._cache_path(), {})
        entries, _unparsed = collect_empty_entries(tl_dir, cache if isinstance(cache, dict) else {})
        known = {x["name"] for x in script_names(info)}
        outside = sources_outside(entries, tl_dir, chosen & known, known)
        translation_plan.current().exclude = outside
        self._log(f"Dosya seçimi: {thousands(len(chosen & known))} / {thousands(len(known))} betik dosyası çevrilecek.")

    def _unreal_pak_texts(self, game: Dict[str, Any], info: Any) -> Tuple[list, Path]:
        """Paketlerdeki kaynak dil .locres dosyalarını önbelleğe çıkarır ve metinleri okur."""
        import dataclasses
        import unreal_pak
        from engine_unreal import extract_texts_unreal
        key = self._project_glossary()["aes_key"]
        source = self._lang_pair()[0]
        found = unreal_pak.find_localization(unreal_pak.game_paks(info.paks_dir), source, key, self._log)
        base = cache_file_for(Path(game["root"]), project_store.DATA_DIR)   # portable_cache/cache/<kimlik>.json
        staging = base.parent.parent / "unreal" / base.stem
        files = unreal_pak.extract(found, staging, key) if found else []
        if not found and info.has_iostore and unreal_pak.retoc_path():
            files = unreal_pak.extract_iostore(unreal_pak.find_iostore_localization(info.paks_dir, source, key, self._log),
                                               staging, key)
        self._log(f".pak içinden {len(files)} .locres dosyası çıkarıldı.")
        texts = extract_texts_unreal(dataclasses.replace(info, locres_files=files), source_lang_code=self._lang_pair()[0],
                                     log=self._log)
        game["pak_found"] = found
        return texts, staging

    def _adopt_old_forms(self, texts: List[str]) -> None:
        """Koşullu seçenekler ("if(s[12])Metin") eskiden koşuluyla, eklenti yazıları tırnaklı JSON'uyla birlikte kayıtlıydı;
        düzgün çevrilmiş olanlar yeniden istenmesin diye yalın hâlleriyle de önbelleğe yazılır."""
        from engine_rpgmaker import condition_translations, note_translations
        path = self._cache_path()
        cache = read_json(path, {})
        found = {**condition_translations(texts, cache), **note_translations(texts, cache)} if isinstance(cache, dict) and cache else {}
        if found:
            write_json(path, {**cache, **found}, indent=None)

    @staticmethod
    def _own_coverage(game: Dict[str, Any]) -> bool:
        """Motorun kendi (daha keskin) kapsam denetimi var mı: RPG Maker MV / MZ ve WOLF."""
        info = game.get("info")
        return game["type"] == "wolf" or (game["type"] == "rpgmaker" and getattr(info, "engine_type", "") in ("mv", "mz"))

    def _gaps(self, game: Dict[str, Any], originals: Iterable[str], ignore: Optional[Callable[[str], bool]] = None):
        import coverage_scan
        return coverage_scan.gaps(Path(game["root"]), originals, ignore=ignore)

    def _written(self, translations: Dict[str, str]) -> Callable[[str], bool]:
        """Kapsam denetiminde sayılmayacak dizgiler: Capri'nin yazdığı çeviriler."""
        import coverage_scan
        return coverage_scan.written(translations, self._settings["target"])

    def _list_untranslated(self, game: Dict[str, Any], analysis: Dict[str, Any]) -> None:
        """Analizde: Capri'nin çeviremeyeceği içerik (şifreli / okunamayan dosyalar, resimlerdeki yazılar, çeviriye
        alınmayan yerdeki cümleler). Stüdyo bunları "Çevrilemeyenler" altında gösterir."""
        import image_text
        notes = untranslated.noted()
        root = Path(game["root"])
        notes[untranslated.FORMAT] = list(dict.fromkeys((notes.get(untranslated.FORMAT) or []) + untranslated.survey(root)))
        images = image_text.survey(root, analysis.get("source_lang") or "")
        if images.checked:
            self._log(f"Resimlerdeki yazılar: {thousands(images.checked)} resme bakıldı, "
                      f"{thousands(len(images.found))} tanesinde yazı var")
        rows = untranslated.rows(notes, images)
        texts = game.get("texts")
        if texts and not self._own_coverage(game):
            originals = [t.original for t in texts]
            if game["type"] == "unity":
                import unity_xunity
                pack = unity_xunity.find_pack(root, self._lang_pair()[0], self._settings["target"])
                originals += pack.values if pack else []
            total, leftovers = self._gaps(game, originals)
            if total:
                self._log(f"Gözden kaçan metin: çeviriye alınmayan {thousands(total)} cümle")
                self._log_places(leftovers)
            rows = untranslated.with_gap(rows, total, leftovers)
        analysis["untranslated"] = rows

    def _log_places(self, leftovers: List[Any]) -> None:
        for item in leftovers[:8]:
            self._log(f"  {item.where}: {thousands(item.count)} · ör. {' | '.join(s[:60] for s in item.samples)}")

    def _report_coverage(self, total: int, leftovers: List[Any]) -> None:
        """Kapsam denetimi: çeviri yazıldıktan sonra oyunda kaynak dilde kalan cümleler. Az sayıda kalan (isim, sistem
        metni) olağandır; çoksa nerede kaldıkları bildirilir ki gözden kaçan metin fark edilsin."""
        self._left_behind = (total, leftovers)
        if not total:
            self._log("Kapsam denetimi: oyunda kaynak dilde cümle kalmadı.")
            return
        self._log(f"Kapsam denetimi: kaynak dilde kalan {thousands(total)} cümle")
        self._log_places(leftovers)
        if total >= 20:
            top = ", ".join(f"{item.where} ({thousands(item.count)})" for item in leftovers[:3])
            self._notify(f"{thousands(total)} cümle kaynak dilde kaldı",
                         f"En çok: {top}. Ayrıntılar teknik günlükte.", "warn", "alert")

    def _rpgm_font_status(self, info: Any) -> Optional[Dict[str, Any]]:
        """MV / MZ oyununun fontunda hedef dilin harfleri var mı (Noto Sans'ın kapsadığı dillerde)."""
        import fallback_font
        import rpgm_fonts
        target = self._settings["target"]
        if info.engine_type not in ("mv", "mz") or target not in fallback_font.SUPPORTED_TARGETS:
            return None
        try:
            return rpgm_fonts.status(info, fallback_font.target_chars(target))
        except Exception:   # noqa: BLE001 — font denetimi analizi engellemesin
            traceback.print_exc()
            return None

    def _font_advice(self, info: Any) -> List[Dict[str, str]]:
        """Oyunun fontunda Türkçe harf yoksa: yedek font kuruluysa bilgi, değilse "Türkçe harfleri ekle" düğmesi."""
        from unity_bepinex import fallback_font, font_fallback_configured
        font = fallback_font(self._settings["target"])
        if font_fallback_configured(Path(info.root)):
            return [{"tone": "info", "text": f"Oyunun fontunda olmayan harfler BepInEx ile {font} fontundan çizilir."}]
        chars = " ".join(info.missing_font_chars)
        return [{"tone": "warn", "action": "font-fallback", "action_label": "Türkçe harfleri ekle",
                 "text": (f"Oyunun fontunda {chars} yok; şimdilik en yakın harfle yazılır (ğ→g, ş→s, ı→i). "
                          if info.tmp_glyphs else "Oyunun fontunda bazı Türkçe harfler yok. ")
                         + f"\"Türkçe harfleri ekle\" BepInEx ile {font} yedek fontunu kurar; harfler doğru görünür."}]
