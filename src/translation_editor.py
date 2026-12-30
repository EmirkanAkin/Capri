"""
Capri — Çeviri editörü (köprünün parçası)
=========================================
Satırları listeleme ve arama, elle düzenleme ve geri alma, incelenmelileri düzelttirme, bul ve değiştir, tutarsızlıklar,
tablo (CSV) ve çeviri belleği (TMX) alışverişi. Buradaki sınıf app_modern.CapriBridge'e katılır; düzenlemeyi oyun
dosyalarına yazan editor_apply köprüde kalır.
"""
from __future__ import annotations

import re
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import cloud_providers
import gpu_runtime
import providers as prov
import swallowed
import text_discovery
import text_fit
import unchanged
from batch_request import BatchContext
from engine_catalog import CLOUD_MODELS, MODEL_LABELS
from engine_common import TranslationCache, TranslationCancelled
from game_terms import term_rules
from languages import search_key
from line_checks import KINDS, LineReview
from project_store import (approved_lines, approved_path_for, lines_path_for, mtime_ns, project_glossary_path, read_json,
                           review_path_for, thousands, undo_path_for, write_json)
from user_errors import UserError

HAND_EDIT = "Elle düzenleme"
UNDO_STEPS = 20            # Editörde geri alınabilecek kayıtlı değişiklik sayısı (proje × motor başına)
UNDO_LINES = 100_000       # geri alma geçmişinde en çok bu kadar satır tutulur
REVIEW_FIX_LIMIT = 400     # "İncelenmelileri düzelt" bir seferde en çok bu kadar satır gönderir


class TranslationEditor:
    """CapriBridge'in Çeviri Editörü yöntemleri."""

    def _init_translation_editor(self) -> None:
        self._editor_cache: Optional[Tuple[Tuple[str, int], Dict[str, str]]] = None
        self._incons: Optional[Tuple[Tuple[Any, ...], List[Dict[str, Any]]]] = None   # tutarsız gruplar
        self._editor_fold: Optional[Tuple[Dict[str, str], Dict[str, Tuple[str, str]]]] = None
        self._review_ctx: Optional[Tuple[Tuple[Any, ...], Any, LineReview]] = None   # editör: satırların inceleme bilgisi

    def editor_sources(self) -> List[Dict[str, Any]]:
        """Etkin proje için mevcut önbellekler (model başına)."""
        if not self._game:
            return []
        out = []
        for model in MODEL_LABELS:
            path = self._cache_path(model)
            if path.exists() or review_path_for(path).exists():
                out.append({"model": model, "label": MODEL_LABELS[model],
                            "count": len(read_json(path, {})), "review": len(read_json(review_path_for(path), []))})
        return out

    def _untranslated(self, text: str) -> bool:
        """Aynen kalmış satır çevrilmemiş mi sayılır: harfi var ve zaten Türkçe değil (kısmen çevrilmiş oyun)."""
        return bool(re.search(r"[A-Za-z]{3}", text)) and not (
            self._settings["target"] == "tr" and text_discovery.already_turkish(text))

    def _line_review(self, path: Path) -> LineReview:
        """Belleğin inceleme bilgisi (line_checks). Editör her aramada bunu ister: ilgili dosyalar değişmedikçe aynı nesne
        kullanılır; inceleme listesi ve onaylar değişince yalnızca onlar yeniden okunur."""
        game = self._game or {}
        root = Path(game["root"]) if game.get("root") else None
        fit = self._fit_path(game) if game.get("type") in text_fit.WIDTH_FUNCS else None
        lines = lines_path_for(root, game["type"]) if root else None
        key = (str(path), game.get("root"), game.get("type"), self._settings["target"], mtime_ns(fit), mtime_ns(lines),
               mtime_ns(project_glossary_path(root) if root else None))
        lists = (mtime_ns(review_path_for(path)), mtime_ns(approved_path_for(path)))
        held = self._review_ctx
        if not held or held[0] != key:
            limits: Dict[str, int] = {}
            if fit:
                try:
                    limits = self._fit_limits(game)
                except Exception:   # noqa: BLE001 — sınırlar okunamazsa yalnızca kutu denetimi yapılmaz
                    limits = {}
            terms = self._project_glossary()["terms"]
            held = (key, None, LineReview(terms, limits, game.get("type") or "", self._line_brief(game, {}) if root else
                                          BatchContext(), self._untranslated))
        if held[1] != lists:
            held[2].listed = set(read_json(review_path_for(path), []))
            held[2].approved = read_json(approved_path_for(path), {})
        self._review_ctx = (key, lists, held[2])
        return held[2]

    def _lists_changed(self) -> None:
        """İnceleme listesi ya da onaylar yazıldı: aynı anda iki yazımda dosya zamanı değişmeyebilir."""
        if self._review_ctx:
            self._review_ctx = (self._review_ctx[0], None, self._review_ctx[2])

    def editor_load(self, model: str, query: str = "", only_review: bool = False,
                    offset: int = 0, limit: int = 80, kind: str = "") -> Dict[str, Any]:
        """Editör satırları, oyundaki sırayla. only_review: yalnızca işaretli satırlar; kind: yalnızca bu türdeki sorun."""
        path = self._cache_path(model)
        cache = self._editor_data(path)
        review = self._line_review(path)
        q = search_key(query or "")
        folded = self._editor_folded(cache) if q else {}
        matches, counts = [], Counter()
        for src in review.ordered([*cache, *(r for r in review.listed if r not in cache)]):
            tr = cache.get(src, "")
            if q:
                low_src, low_tr = folded.get(src) or (search_key(src), "")
                if q not in low_src and q not in low_tr:
                    continue
            if only_review:         # denetimler yalnızca gerektiğinde yapılır
                found = review.kinds(src, tr)
                counts.update(found)
                if not found or (kind and kind not in found):
                    continue
            matches.append(src)
        step = self._undo_step(path)
        return {"total": len(matches), "items": [self._editor_row(src, cache, review) for src in matches[offset:offset + limit]],
                "offset": offset, "model": model, "label": MODEL_LABELS.get(model, model), "undo": (step or {}).get("label") or "",
                "kinds": [{"id": k, "label": KINDS[k], "count": counts[k]} for k in KINDS if counts[k]],
                "approved": sum(review.is_approved(src, tr) for src, tr in cache.items()) if review.approved else 0}

    def editor_counts(self, model: str) -> Dict[str, int]:
        """İncelenmesi gereken satır sayısı ("İncelenmeli" sekmesi). Bütün satırlar denetlendiği için ayrı istenir: editör
        bunu beklemeden açılır."""
        path = self._cache_path(model)
        cache, review = self._editor_data(path), self._line_review(path)
        return {"review": sum(bool(review.kinds(src, cache.get(src, ""))) for src in {*cache, *review.listed})}

    @staticmethod
    def _editor_row(src: str, cache: Dict[str, str], review: LineReview) -> Dict[str, Any]:
        """Bir satır: çevirisi, işaretlenme nedeni, onayı, söyleyeni ve oyunda önceki / sonraki satır."""
        tr = cache.get(src, "")
        found = review.kinds(src, tr)
        before, after = review.brief.neighbours(src)
        return {"src": src, "tr": tr, "flag": bool(found), "why": [review.label(src, kind) for kind in found],
                "approved": review.is_approved(src, tr), "who": review.brief.speakers.get(src, ""),
                "before": before and {"src": before, "tr": cache.get(before, "")},
                "after": after and {"src": after, "tr": cache.get(after, "")}}

    def editor_approve(self, model: str, sources: List[str], on: bool = True) -> Dict[str, Any]:
        """Satırları onaylar (ya da onayı kaldırır). Onaylı satır işaretlenmez, yeniden çevrilmez ve kalite editörüne
        gitmez; çevirisi değişirse onay düşer."""
        path = self._cache_path(model)
        cache = self._editor_data(path)
        if on:
            self._approve(path, {src: cache[src] for src in sources if cache.get(src)})
        else:
            self._approve(path, {}, drop=sources)
        return {"ok": True, "approved": len(approved_lines(path, cache))}

    def _approve(self, path: Path, lines: Dict[str, str], drop: Iterable[str] = ()) -> None:
        approved = read_json(approved_path_for(path), {})
        before = dict(approved)
        approved.update(lines)
        for src in drop:
            approved.pop(src, None)
        if approved != before:
            write_json(approved_path_for(path), approved, indent=None)
        if lines:
            self._drop_listed(path, set(lines))
        self._lists_changed()

    def _drop_listed(self, path: Path, gone: set) -> List[str]:
        """Satırları inceleme listesinden düşürür; listede olanlar döner."""
        review_file = review_path_for(path)
        review = read_json(review_file, [])
        dropped = [r for r in review if r in gone]
        if dropped:
            left = [r for r in review if r not in gone]
            if left:
                write_json(review_file, left)
            elif review_file.exists():
                review_file.unlink()
        return dropped

    def _editor_data(self, path: Path) -> Dict[str, str]:
        """Önbellek dosyası değişmedikçe bellekten gelir (büyük oyunlarda arama her tuşta dosya okumaz)."""
        try:
            stamp = (str(path), path.stat().st_mtime_ns)
        except OSError:
            return {}
        held = self._editor_cache
        if held and held[0] == stamp:
            return held[1]
        data = read_json(path, {})
        self._editor_cache = (stamp, data)
        self._editor_fold = None
        return data

    def _editor_folded(self, cache: Dict[str, str]) -> Dict[str, Tuple[str, str]]:
        """{kaynak: (kaynak, çeviri) küçük harfli} — arama her tuşta bütün satırları yeniden küçültmez. Önbellek
        dosyası değişince (_editor_data) sıfırlanır."""
        held = self._editor_fold
        if held is not None and held[0] is cache:
            return held[1]
        folded = {src: (search_key(src), search_key(str(tr))) for src, tr in cache.items()}
        self._editor_fold = (cache, folded)
        return folded

    def _ready_engines(self) -> List[str]:
        """Şu an kullanılabilen çeviri motorları (anahtarı girilmiş bulut motorları, indirilmiş yerel modeller); seçili
        motor başta. Ollama'nın açık olup olmadığı yavaş denetlendiği için yalnızca seçiliyse eklenir."""
        s, cfg = self._settings, prov.load_provider_config()
        out: List[str] = [s["model"]]
        if cfg.gemini_keys:
            out.append("gemini")
        out += [m for m in CLOUD_MODELS if getattr(cfg, f"{m}_key", "")]
        out += [m for m in cloud_providers.ALL if cloud_providers.configured(cfg, m)]
        try:
            import local_llm
            if local_llm.server_exe() is not None and any(local_llm.model_installed(m["id"]) for m in local_llm.CATALOG):
                out.append("local")
        except Exception:
            swallowed.note("Yerel model durumu")
        for kind in ("opus", "nllb"):
            if kind == "opus" and s["target"] != "tr":
                continue
            status = prov.get_offline_model_status(kind)
            runtime = gpu_runtime.ct2_ready() if status.get("backend") == "ct2" else gpu_runtime.ready()
            if status["is_ready"] and runtime:
                out.append(kind)
        return list(dict.fromkeys(out))

    def editor_compare(self, source: str, limit: int = 3, model: str = "") -> List[Dict[str, Any]]:
        """Bir satırı birkaç motorla aynı anda çevirir (Editör'de "Karşılaştır"): seçili motor + hazır diğerleri. model
        (editörde açık bellek) verilirse oyundaki en benzer satırın çevirisi de öneri olarak eklenir."""
        import concurrent.futures
        engines, memory = self._ready_engines()[:max(1, limit)], model
        results: Dict[str, Dict[str, Any]] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=len(engines)) as pool:
            futures = {pool.submit(self.translate_text, source, "", "", model): model for model in engines}
            for future, model in futures.items():
                try:
                    results[model] = future.result(timeout=120)
                except Exception as error:   # noqa: BLE001 — bir motorun hatası diğerlerini engellemesin
                    results[model] = {"ok": False, "text": str(error), "latency": 0, "model": MODEL_LABELS.get(model, model)}
        rows = [{"id": model, **results[model]} for model in engines]
        near = TranslationCache(Path(), self._editor_data(self._cache_path(memory))).nearest(source, 0.8, other=True) \
            if memory and self._game else None
        if near and near[1] != near[0]:
            rows.append({"id": "similar", "ok": True, "model": "Benzer satır", "text": near[1], "hint": near[0], "latency": 0})
        return rows

    def editor_save(self, model: str, changes: Dict[str, str], label: str = HAND_EDIT) -> Dict[str, Any]:
        path = self._cache_path(model)
        cache: Dict[str, str] = read_json(path, {})
        bad = [src for src, tr in changes.items() if tr and not prov.placeholders_valid(src, tr)]
        if bad:
            return {"ok": False, "msg": f"{len(bad)} satırda etiket/değişken eksik veya fazla: {bad[0][:60]}"}
        fixes = self._commit_edits(path, cache, {src: tr for src, tr in changes.items() if tr}, label, done=changes)
        self._safely(lambda: self._learn_fixes(fixes))
        if label == HAND_EDIT:                         # elle yazılan çeviri onaylı sayılır
            self._approve(path, fixes)
        return {"ok": True, "msg": f"{len(changes)} satır kaydedildi."}

    def _commit_edits(self, path: Path, cache: Dict[str, str], values: Dict[str, str], label: str,
                      done: Optional[Iterable[str]] = None) -> Dict[str, str]:
        """Editörden gelen değişiklikleri önbelleğe yazar ve geri alma geçmişine bir adım ekler. done: inceleme
        listesinden düşecek satırlar (verilmezse değişenler). Değişen satırlar döner."""
        changed = {src: tr for src, tr in values.items() if cache.get(src) != tr}
        dropped = self._drop_listed(path, set(changed if done is None else done))
        if changed:
            step = {"label": label, "time": int(time.time()),
                    "lines": {src: [cache.get(src), tr] for src, tr in changed.items()}, "review": dropped}
            cache.update(changed)
            write_json(path, cache, indent=None)
            unchanged.remember(changed, cache, path)       # elle aynen bırakılan satır yeniden çevrilmez
            undo_file = undo_path_for(path)
            history = read_json(undo_file, [])
            history = (history if isinstance(history, list) else [])[-(UNDO_STEPS - 1):] + [step]
            while len(history) > 1 and sum(len(h.get("lines") or ()) for h in history) > UNDO_LINES:
                history.pop(0)                   # büyük içe aktarmalar dosyayı şişirmesin: en eskiler düşer
            write_json(undo_file, history, indent=None)
        self._editor_cache = self._incons = None    # aynı anda iki yazımda dosya zamanı değişmeyebilir
        self._lists_changed()
        return changed

    def _undo_step(self, path: Path) -> Optional[Dict[str, Any]]:
        history = read_json(undo_path_for(path), [])
        return history[-1] if isinstance(history, list) and history and isinstance(history[-1], dict) else None

    def editor_undo(self, model: str) -> Dict[str, Any]:
        """Editörde kaydedilen son değişikliği (elle düzenleme, bul ve değiştir, eşleme, içe aktarma, düzeltme) geri
        alır. O adımdan sonra yeniden değişen satırlara (ör. yeni çeviri) dokunulmaz."""
        path = self._cache_path(model)
        undo_file = undo_path_for(path)
        history = read_json(undo_file, [])
        if not isinstance(history, list) or not history:
            return {"ok": False, "msg": "Geri alınacak değişiklik yok."}
        step = history.pop()
        cache: Dict[str, str] = read_json(path, {})
        restored = 0
        for src, pair in (step.get("lines") or {}).items():
            before, after = (list(pair) + [None, None])[:2]
            if cache.get(src) != after:
                continue                         # bu adımdan sonra yeniden değişmiş
            if before is None:
                cache.pop(src, None)
            else:
                cache[src] = before
            restored += 1
        if restored:
            write_json(path, cache, indent=None)
        if step.get("review"):
            review_file = review_path_for(path)
            review = read_json(review_file, [])
            write_json(review_file, review + [r for r in step["review"] if r not in set(review)])
        if history:
            write_json(undo_file, history, indent=None)
        elif undo_file.exists():
            undo_file.unlink()
        self._editor_cache = self._incons = None
        self._lists_changed()
        return {"ok": True, "msg": f"Geri alındı: {step.get('label') or ''} ({thousands(restored)} satır)"}

    def editor_fix_review(self, model: str, only: Optional[List[str]] = None, kind: str = "") -> bool:
        """İncelenmeli satırları (çevrilmemiş, etiketi bozuk, terimi kayıp, kutuya sığmayan) sorunlarıyla birlikte bir
        sohbet modeline düzelttirir. Düzeltmeler önbelleğe yazılır; oyuna uygulamak kullanıcının kararıdır. only
        verilirse yalnızca o satırlar (Tutarsız sekmesindeki bir terim grubu); kind verilirse yalnızca o türdeki sorun."""
        def task():
            from renpy_quality import quality_edit_pairs
            self._require_game()
            path = self._cache_path(model)
            cache: Dict[str, str] = read_json(path, {})
            review = self._line_review(path)
            found = {src: kinds for src in review.ordered([*cache, *(r for r in review.listed if r not in cache)])
                     if re.search(r"[^\W\d_]", src) and (kinds := review.kinds(src, cache.get(src, "")))}
            if kind:
                found = {src: [kind] for src, kinds in found.items() if kind in kinds}
            if only is not None:
                wanted = set(only)
                found = {src: issues for src, issues in found.items() if src in wanted}
            if not found:
                raise UserError("İncelenecek satır yok.")
            sources = list(found)[:REVIEW_FIX_LIMIT]
            limits, engine = review.limits, review.engine
            issues = {src: review.request(src, found[src]) for src in sources}
            provider = self._quality_provider()
            cfg = prov.load_provider_config()
            self._stage("translate", f"İncelenmeli satırlar düzeltiliyor ({MODEL_LABELS[provider]})")
            report: Dict[str, int] = {}
            edits: Dict[str, str] = {}
            stopped: Optional[TranslationCancelled] = None
            try:
                quality_edit_pairs(sources, cache, self._completer(provider, cfg),
                                   target_lang=self._settings["target"], log=self._log, progress=self._progress,
                                   extra_instruction=self._extra_instruction(), issues=issues,
                                   report=report, edits=edits, brief=self._line_brief(self._game, cache))
            except TranslationCancelled as error:      # durdurulsa da gelen düzeltmeler kaydedilir
                stopped = error
            accepted = {}
            for src, candidate in edits.items():
                if not prov.placeholders_valid(src, candidate):
                    continue
                if text_fit.too_long(src, candidate, limits.get(src), engine) and \
                        text_fit.WIDTH_FUNCS[engine](candidate) >= text_fit.WIDTH_FUNCS[engine](cache.get(src) or src):
                    continue                     # kısaltılması istenip kısalmayan öneri alınmaz
                accepted[src] = candidate
            if accepted:
                fixed = {s for s, t in accepted.items() if not review.problems(s, t)}
                self._commit_edits(path, read_json(path, {}), accepted, "İncelenmelileri düzelt", done=fixed)
            if stopped:
                raise stopped
            more = len(found) - len(sources)
            self._status(f"{thousands(len(accepted))} satır düzeltildi.", "ok")
            self._notify(f"{thousands(len(accepted))} / {thousands(len(sources))} satır düzeltildi",
                         ("Değişiklikleri editörde gözden geçirip 'Oyuna uygula'ya bas."
                          + (f" {thousands(more)} satır daha var; tekrar çalıştırabilirsin." if more > 0 else "")
                          + (f" · {thousands(report['unanswered'])} satıra modelden yanıt gelmedi (içerik filtresi ya da kota)"
                             if report.get("unanswered") else "")),
                         "ok" if accepted else "warn", "edit", {"label": "Editörde aç", "page": "editor"})

        return self._run_task("İncelenmelileri düzelt", task)

    # ── Bul ve değiştir, tutarlılık ──────────────────────────────────────────────
    def _lang_pair(self) -> Tuple[str, str]:
        s = self._settings
        return ("en" if s["source"] == "auto" else s["source"]), s["target"]

    def editor_replace(self, model: str, find: str, repl: str, case: bool = False, whole: bool = False,
                       apply: bool = False) -> Dict[str, Any]:
        """Bütün çevirilerde bul ve değiştir (etiketlerin içine dokunmaz). apply=False: önizleme."""
        import editor_tools
        cache = self._editor_data(self._cache_path(model))
        changes = editor_tools.find_replace(cache, find, repl, case=case, whole=whole)
        if apply:
            return {**(self.editor_save(model, changes, "Bul ve değiştir") if changes else
                       {"ok": True, "msg": "Değişiklik yok."}),
                    "count": len(changes)}
        return {"ok": True, "count": len(changes),
                "samples": [{"src": src, "old": cache[src], "new": new} for src, new in list(changes.items())[:40]]}

    def editor_inconsistent(self, model: str) -> List[Dict[str, Any]]:
        """Aynı sayılan satırların farklı çevrildiği gruplar (Editör'deki "Tutarsız" sekmesi). Önbellek dosyası
        değişmedikçe yeniden hesaplanmaz."""
        import editor_tools
        path = self._cache_path(model)
        cache = self._editor_data(path)
        terms = self._project_glossary().get("terms") or {}
        key = (str(path), mtime_ns(path), tuple(sorted((str(k), str(v)) for k, v in terms.items())))
        held = self._incons
        if held and held[0] == key:
            return held[1]
        groups = term_rules(terms).groups(cache) + editor_tools.inconsistent_groups(cache)
        self._incons = (key, groups)
        return groups

    def editor_unify(self, model: str, sources: List[str], chosen: str) -> Dict[str, Any]:
        """Gruptaki satırların hepsine seçilen çeviri (her satırın noktalama ve büyük harfine uydurularak)."""
        import editor_tools
        cache = read_json(self._cache_path(model), {})
        changes = editor_tools.unify(cache, sources, chosen)
        return self.editor_save(model, changes, "Hepsini eşle") if changes else {"ok": True, "msg": "Değişiklik yok."}

    # ── Tablo (CSV) ve çeviri belleği (TMX) ──────────────────────────────────────
    def editor_export_csv(self, model: str = "") -> Optional[str]:
        """Çevirileri tablo (CSV) olarak dışa aktarır: Excel / Google E-Tablolar'da düzeltilip geri alınabilir."""
        import webview
        import patch_safety
        if not self._game:
            self._toast("Önce bir proje aç.", "warn")
            return None
        model = model or self._settings["model"]
        path = self._cache_path(model)
        cache = read_json(path, {})
        if not cache:
            self._notify("Dışa aktarılacak çeviri yok", f"{MODEL_LABELS.get(model, model)} önbelleği boş.", "warn", "alert")
            return None
        safe = re.sub(r"[^\w\- ]+", "", self._game["title"]).strip() or "oyun"
        result = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=f"{safe}_{self._settings['target']}.csv",
                                                 file_types=("CSV tablosu (*.csv)",)) if self._window else None
        if not result:
            return None
        target = Path(result if isinstance(result, str) else result[0])
        target.write_text(patch_safety.csv_export(cache, read_json(review_path_for(path), [])), encoding="utf-8", newline="")
        self._notify("Tablo dışa aktarıldı", f"{thousands(len(cache))} satır · {target.name}", "ok", "archive",
                     {"label": "Klasörü aç", "path": str(target.parent)})
        return str(target)

    def editor_import_csv(self, model: str = "") -> bool:
        import webview
        if not self._game:
            self._toast("Önce bir proje aç.", "warn")
            return False
        result = self._window.create_file_dialog(webview.FileDialog.OPEN,
                                                 file_types=("CSV tablosu (*.csv;*.tsv;*.txt)",)) if self._window else None
        if not result:
            return False
        return self._apply_csv_file(Path(result[0]), model or self._settings["model"])

    def _apply_csv_file(self, path: Path, model: str) -> bool:
        """Tablodaki düzeltmeleri önbelleğe alır (oyuna yazmak için "Oyuna uygula"). Yalnızca bu oyunun satırları."""
        import patch_safety
        cache_path = self._cache_path(model)
        cache: Dict[str, str] = read_json(cache_path, {})
        review_file = review_path_for(cache_path)
        review = read_json(review_file, [])
        try:
            raw = path.read_bytes()
            if len(raw) > patch_safety.MAX_CSV:
                raise ValueError("dosya çok büyük")
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("cp1254", errors="replace")      # Excel'in "CSV" kaydı (Türkçe Windows)
            result = patch_safety.csv_import(text, cache, set(cache) | set(review), self._game["type"])
        except (OSError, ValueError) as error:
            self._notify("Tablo okunamadı", str(error), "error", "alert")
            return False
        changes = result["changes"]
        if changes:
            self._commit_edits(cache_path, cache, changes, "Tablo içe aktarma", done=changes)
        self._notify("Tablo içe aktarıldı",
                     f"{thousands(len(changes))} satır güncellendi · {thousands(result['unchanged'])} değişmedi · "
                     f"{thousands(result['unknown'])} bu oyunda yok. Oyuna yazmak için 'Oyuna uygula'.", "ok", "archive")
        if result["rejected"]:
            self._notify(f"{thousands(result['rejected'])} satır alınmadı",
                         "Bu satırlar kaynakta olmayan etiket, kod ya da bağlantı ekliyordu; alınmadı.", "warn", "shield")
        return True

    def editor_export_tmx(self, model: str = "") -> Optional[str]:
        """Çeviri belleğini TMX 1.4 olarak dışa aktarır (başka çeviri araçlarında kullanılabilir)."""
        import webview
        import editor_tools
        if not self._game:
            self._toast("Önce bir proje aç.", "warn")
            return None
        model = model or self._settings["model"]
        cache = read_json(self._cache_path(model), {})
        if not cache:
            self._notify("Dışa aktarılacak çeviri yok", f"{MODEL_LABELS.get(model, model)} önbelleği boş.", "warn", "alert")
            return None
        src_lang, tgt_lang = self._game_source(), self._settings["target"]
        safe = re.sub(r"[^\w\- ]+", "", self._game["title"]).strip() or "oyun"
        result = self._window.create_file_dialog(webview.FileDialog.SAVE, save_filename=f"{safe}_{tgt_lang}.tmx",
                                                 file_types=("Çeviri belleği (*.tmx)",)) if self._window else None
        if not result:
            return None
        target = Path(result if isinstance(result, str) else result[0])
        target.write_text(editor_tools.tmx_dump(cache, src_lang, tgt_lang, self._app_version), encoding="utf-8")
        self._notify("Çeviri belleği dışa aktarıldı", target.name, "ok", "archive",
                     {"label": "Klasörü aç", "path": str(target.parent)})
        return str(target)

    def editor_import_tmx(self, model: str = "") -> bool:
        """TMX'teki çevirileri önbelleğe alır: oyunda olan satırlar düzelir, henüz çevrilmeyenler çeviri sırasında
        hazır gelir. Etiketi bozan satırlar alınmaz."""
        import webview
        if not self._game:
            self._toast("Önce bir proje aç.", "warn")
            return False
        result = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=("Çeviri belleği (*.tmx;*.xml)",)) \
            if self._window else None
        return bool(result) and self._apply_tmx_file(Path(result[0]), model or self._settings["model"])

    def _apply_tmx_file(self, path: Path, model: str) -> bool:
        import editor_tools
        src_lang, tgt_lang = self._game_source(), self._settings["target"]
        try:
            raw = path.read_bytes()
            text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8-sig")
            pairs = editor_tools.tmx_load(text, src_lang, tgt_lang)
        except (OSError, ValueError, UnicodeDecodeError) as error:
            self._notify("TMX okunamadı", str(error), "error", "alert")
            return False
        cache = read_json(self._cache_path(model), {})
        good = {s: t for s, t in pairs.items() if prov.placeholders_valid(s, t) and cache.get(s) != t}
        if good:
            self.editor_save(model, good, "Çeviri belleği içe aktarma")
        self._notify("Çeviri belleği içe aktarıldı",
                     f"{thousands(len(good))} satır alındı · {thousands(len(pairs) - len(good))} aynı ya da etiketi uyuşmadığı için alınmadı.",
                     "ok" if good else "warn", "archive")
        return True
