"""
Capri — Oyuna özel sözlük
=========================
Köprünün sözlük bölümü (CapriBridge bunu miras alır): oyunun terimleri, karakter kartları, hitabı ve notları; karakter
adlarının taranması; hazır sözlüklerle birleştirme; modele giden oyun bilgisi.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

import term_proposals
import translation_plan
from batch_request import GENDERS, BatchContext
from characters import LATIN_TARGETS, looks_like_name, renpy_dialogue, scan_renpy_characters, scan_rpgmaker_characters
from engine_catalog import ENGINE_LABELS, KAG_ENGINES, MODEL_LABELS
from engine_common import Glossary
from languages import NON_LATIN, SUPPORTED_LANGUAGES
from menu_terms import drop_turkish
from paths import GLOSSARY_DIR
from project_store import lines_path_for, project_glossary_path, read_json, thousands, write_json
from providers import load_provider_config
from user_errors import UserError

GLOSSARY_FILES = {"general": "glossary.json", "rpgmaker": "glossary_rpgm.json", "nsfw": "glossary_nsfw.json"}
PROPOSE_LINES = 200         # bundan az satırı olan oyunda karakter ve terim tablosu önerilmez
NOTE_CHARS = 160            # karakter notu en çok bu kadar: her pakete yazılabilir


def clean_people(rows: Iterable[Mapping[str, Any]]) -> Dict[str, Dict[str, str]]:
    """[{name, gender, note}] → {ad: {"gender", "note"}}; bilgisi olmayan karakter yazılmaz."""
    out: Dict[str, Dict[str, str]] = {}
    for row in rows:
        name = " ".join(str(row.get("name") or "").split())
        gender = row.get("gender") if row.get("gender") in GENDERS else ""
        note = " ".join(str(row.get("note") or "").split())[:NOTE_CHARS]
        if name and (gender or note):
            out[name] = {"gender": gender, "note": note}
    return out


class ProjectGlossary:
    def _project_glossary(self) -> Dict[str, Any]:
        """Oyuna özel sözlük: terms {kaynak: karşılık}, people {ad: {"gender", "note"}}, proposals (onay bekleyen karakter
        ve terimler, bkz. term_proposals), hitap, notlar."""
        default = {"terms": {}, "people": {}, "proposals": {}, "address": "sen", "notes": "", "aes_key": "",
                   "names_scanned": False}
        if not self._game:
            return default
        data = read_json(project_glossary_path(Path(self._game["root"])), {})
        return {**default, **(data if isinstance(data, dict) else {})}

    def _brief(self) -> BatchContext:
        """Paketlere eklenecek oyun bilgisi: terimler ve karakter kartları (satır sırası ve konuşanlar motordan gelir)."""
        pg = self._project_glossary()
        return BatchContext(pg["terms"], pg["people"])

    def _save_line_info(self, game: Dict[str, Any], brief: BatchContext) -> None:
        """Çeviride öğrenilen satır sırası, konuşanlar ve yerler: Editör ve kalite editörü de bunları kullanır."""
        if brief.order:
            write_json(lines_path_for(Path(game["root"]), game["type"]),
                       {"order": brief.order, "speakers": brief.speakers, "places": brief.places}, indent=None)

    def _line_brief(self, game: Dict[str, Any], cache: Mapping[str, str]) -> BatchContext:
        """Bitmiş bir çevirinin bağlamı. Satır bilgisi kaydedilmemişse (eski sürümde çevrilmiş oyun) analizdeki sıra
        kullanılır; o da yoksa komşu satır yazılmaz."""
        pg, info = self._project_glossary(), read_json(lines_path_for(Path(game["root"]), game["type"]), {})
        return BatchContext(pg["terms"], pg["people"], info.get("speakers"), info.get("places"),
                            info.get("order") or game.get("uniques") or (), cache)

    def _run_brief(self, cache: Mapping[str, str]) -> BatchContext:
        """Kalite editörünün bağlamı: çeviri sürüyorsa o çalışmanınki, yoksa bitmiş çevirininki."""
        running = translation_plan.current().brief
        return running if running.order else self._line_brief(self._require_game(), cache)

    def _glossary_path(self) -> Optional[Path]:
        """Ren'Py için: genel (veya NSFW) sözlük + oyuna özel terimler birleştirilmiş dosya."""
        nsfw = GLOSSARY_DIR / "glossary_nsfw.json"
        base = nsfw if self._settings["nsfw"] and nsfw.exists() else GLOSSARY_DIR / "glossary.json"
        terms = self._project_glossary()["terms"]
        turkish = self._settings["target"] == "tr"   # hazır sözlükler Türkçedir; başka dilde yalnızca oyunun terimleri
        if turkish and (not terms or not self._game):
            return base
        if not self._game:
            return None
        merged = {k: v for k, v in read_json(base, {}).items() if not str(k).startswith("_")} if turkish else {}
        merged.update(terms)
        path = project_glossary_path(Path(self._game["root"])).with_suffix(".merged.json")
        write_json(path, merged)
        return path

    def _glossary(self, base_file: str, source: str = "en", project: bool = True) -> Glossary:
        """Hazır (İngilizce → Türkçe) sözlük + oyunun terimleri. Hazır sözlük yalnızca Türkçe hedefte kullanılır; Latin
        alfabeli başka bir kaynak dilde de kullanılmaz (aynı yazılan sözcüğün anlamı başka olabilir)."""
        glossary = Glossary()
        if self._settings["target"] == "tr" and (source == "en" or source in NON_LATIN):
            glossary = Glossary.from_file(GLOSSARY_DIR / base_file)
            if self._settings["nsfw"]:
                glossary.entries.update({str(k): str(v) for k, v in read_json(GLOSSARY_DIR / "glossary_nsfw.json", {}).items()
                                         if not str(k).startswith("_")})
        if project:
            glossary.entries.update(self._project_glossary()["terms"])
        return glossary

    def _drop_turkish_leftovers(self) -> None:
        """Eski sürümlerin başka hedef dildeki belleğe yazdığı Türkçe menü karşılıkları silinir, yeniden çevrilir."""
        path = self._cache_path()
        cache = read_json(path, {})
        tables = [read_json(GLOSSARY_DIR / name, {}) for name in GLOSSARY_FILES.values()]
        gone = drop_turkish(cache, self._settings["target"], tables) if cache else 0
        if gone:
            write_json(path, cache, indent=None)
            self._log(f"Bellekteki {thousands(gone)} Türkçe menü karşılığı silindi; hedef dilde yeniden çevrilecek.")

    def _extra_instruction(self) -> str:
        """Bütün paketlerde aynı kalan oyuna özel bilgi: notlar ve hitap. Terimler ve karakterler yalnızca geçtikleri
        pakete yazılır (_brief)."""
        pg = self._project_glossary()
        title = self._game["title"] if self._game else ""
        notes = pg["notes"].strip()
        if self._settings["target"] == "tr":
            lines = [f"Oyuna özel bilgiler — {title}:", *([f"- Bağlam: {notes}"] if notes else []),
                     "- Hitap: karakterler birbirine ve oyuncuya " +
                     ("'siz' diye (resmi) hitap etsin." if pg["address"] == "siz" else "'sen' diye (samimi) hitap etsin.")]
            return "\n".join(lines)
        return f"Game-specific information — {title}:\n- Context: {notes}" if notes else ""

    def project_glossary_load(self) -> Optional[Dict[str, Any]]:
        if not self._game:
            return None
        pg = self._project_glossary()
        return {"title": self._game["title"], "engine": self._game["type"], "rows": [[k, v] for k, v in pg["terms"].items()],
                "address": pg["address"], "notes": pg["notes"], "aes_key": pg["aes_key"],
                "people": [{"name": n, "gender": p.get("gender", ""), "note": p.get("note", "")} for n, p in pg["people"].items()],
                "proposals": pg["proposals"]}

    def project_glossary_save(self, rows: List[List[str]], address: str = "sen", notes: str = "",
                              aes_key: Optional[str] = None, people: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
        game = self._require_game()
        pg = self._project_glossary()
        terms = {str(a).strip(): str(b).strip() for a, b in (r for r in rows if len(r) == 2) if str(a).strip() and str(b).strip()}
        pg.update(terms=terms, address="siz" if address == "siz" else "sen", notes=notes or "")
        if aes_key is not None:
            pg["aes_key"] = re.sub(r"\s+", "", aes_key)
        if people is not None:
            pg["people"] = clean_people(people)
        write_json(project_glossary_path(Path(game["root"])), pg)
        return {"ok": True, "count": len(terms)}

    @staticmethod
    def _character_names(game: Dict[str, Any]) -> Optional[List[str]]:
        """Oyunun karakter adları (motor desteklemiyorsa None)."""
        info = game["info"]
        if game["type"] == "renpy":
            return scan_renpy_characters(Path(info.game_dir))
        if game["type"] == "rpgmaker":
            return scan_rpgmaker_characters(Path(info.data_dir))
        if game["type"] in KAG_ENGINES:
            from engine_kag import character_names
            return character_names(info, lambda s: None)
        return None

    def _auto_character_names(self, game: Dict[str, Any]) -> List[str]:
        """İlk çeviriden önce oyunun karakter adlarını bir kez tarayıp proje sözlüğüne "olduğu gibi kalsın" diye ekler.
        Yalnızca özel ada benzeyenler alınır ("Mom", "Guard", "???" gibi çevrilmesi gerekenler alınmaz) ve yalnızca
        Latin alfabeli hedef dillerde yapılır (Rusça/Japonca'da adlar o alfabeye aktarılmalı)."""
        if not self._settings.get("auto_names", True) or self._settings["target"] not in LATIN_TARGETS:
            return []
        pg = self._project_glossary()
        if pg.get("names_scanned"):
            return []
        try:
            self._game_info(game)
            names = self._character_names(game)
        except Exception as exc:
            self._log(f"Karakter adları taranamadı: {exc}")
            return []
        if names is None:
            return []
        added = [n for n in names if looks_like_name(n) and n not in pg["terms"]][:200]
        pg["terms"].update({n: n for n in added})
        pg["names_scanned"] = True
        write_json(project_glossary_path(Path(game["root"])), pg)
        if added:
            shown = ", ".join(added[:6]) + ("…" if len(added) > 6 else "")
            self._log(f"Karakter adları oyuna özel sözlüğe eklendi: {', '.join(added)}")
            self._notify(f"{thousands(len(added))} karakter adı korunacak", f"{shown}. Oyuna özel sözlükten değiştirebilirsin.",
                         "info", "book", {"label": "Sözlük", "page": "glossary"})
        return added

    def project_scan_characters(self) -> Dict[str, Any]:
        """Karakter adlarını oyundan tarar ve proje sözlüğüne (adı aynen koruyacak şekilde) ekler."""
        game = self._require_game()
        names = self._character_names(game)
        if names is None:
            return {"ok": False, "msg": f"{ENGINE_LABELS[game['type']]} için karakter taraması desteklenmiyor.", "added": 0}
        pg = self._project_glossary()
        added = [n for n in names if n not in pg["terms"]]
        pg["terms"].update({n: n for n in added})
        write_json(project_glossary_path(Path(game["root"])), pg)
        return {"ok": True, "found": len(names), "added": len(added), "names": names[:50]}

    # ── Karakter ve terim önerisi (term_proposals) ───────────────────────────
    def _story(self, game: Dict[str, Any]) -> Tuple[List[str], Dict[str, str]]:
        """(satırlar, konuşanlar): önceki çeviride kaydedilen bilgi, yoksa analizde okunan metinler ya da betikler."""
        info = read_json(lines_path_for(Path(game["root"]), game["type"]), {})
        if info.get("order"):
            return info["order"], info.get("speakers") or {}
        if game["type"] == "renpy":
            lines, speakers = renpy_dialogue(Path(self._game_info(game).game_dir))
            return lines or game.get("sample") or [], speakers
        texts = game.get("texts") or []
        speakers = {t.original: t.speaker.strip() for t in texts if str(getattr(t, "speaker", "") or "").strip()}
        return game.get("uniques") or list(dict.fromkeys(t.original for t in texts)), speakers

    def project_propose(self) -> bool:
        """Karakterleri ve sık geçen adları seçili sohbet modeline sorar; öneriler sözlükte onay bekler."""
        def task():
            game = self._require_game()
            self._wait_for_analysis()
            provider, cfg = self._quality_provider(), load_provider_config()
            self._status("Oyunun karakterleri ve sık geçen adları toplanıyor…")
            lines, speakers = self._story(game)
            pg = self._project_glossary()
            known = [*pg["people"], *(k for k, v in pg["terms"].items() if k != v)]
            asked = term_proposals.candidates(lines, speakers, self._character_names(game) or (), known)
            if not asked["people"] and not asked["terms"]:
                raise UserError("Bu oyunda önerilecek yeni karakter ya da terim bulunamadı.")
            self._status(f"Karşılıklar öneriliyor ({MODEL_LABELS[provider]})…")
            target = SUPPORTED_LANGUAGES.get(self._settings["target"])
            raw = self._completer(provider, cfg)(term_proposals.prompt(target.name_en if target else self._settings["target"]),
                                                 json.dumps(asked, ensure_ascii=False))
            found = term_proposals.read_answer(raw, asked)
            if not found or not (found["people"] or found["terms"]):
                raise UserError("Modelin yanıtı okunamadı; öneri hazırlanamadı. Tekrar dene ya da başka bir sohbet modeli seç.")
            pg = self._project_glossary()              # istek sürerken kaydedilen değişiklik ezilmesin
            pg["proposals"] = found
            write_json(project_glossary_path(Path(game["root"])), pg)
            self._refresh_proposal_advice(game)
            self._ui.emit("proposals", {"path": game["root"]})
            self._notify("Karakter ve terim önerisi hazır",
                         f"{thousands(len(found['people']))} karakter, {thousands(len(found['terms']))} terim. Onaylamadan çeviriye "
                         "girmez.", "ok", "book", {"label": "Gözden geçir", "page": "glossary"})

        return self._run_task("Karakter ve terim önerisi", task)

    def project_proposals_accept(self, people: List[Dict[str, str]], terms: List[Dict[str, str]]) -> Dict[str, Any]:
        """Kullanıcının seçtiği (ve düzelttiği) önerileri sözlüğe alır; kalanlar silinir."""
        game = self._require_game()
        pg = self._project_glossary()
        rows = [(str(r.get("name") or r.get("term") or "").strip(), str(r.get("target") or "").strip()) for r in [*people, *terms]]
        rows = [(a, b) for a, b in rows if a and b]
        pg["terms"].update(rows)
        pg["people"].update(clean_people(people))
        pg["proposals"] = {"done": True}               # yeniden önerilmez; düğmeyle yine istenebilir
        write_json(project_glossary_path(Path(game["root"])), pg)
        self._refresh_proposal_advice(game)
        return {"ok": True, "count": len(rows)}

    def _refresh_proposal_advice(self, game: Dict[str, Any]) -> None:
        if game.get("analysis"):
            self._proposal_advice(game, game["analysis"])
            self._ui.emit("analysis", game["analysis"])

    def _proposal_advice(self, game: Dict[str, Any], analysis: Dict[str, Any]) -> None:
        """Çeviriden önce: hazır öneri varsa gözden geçirmeye, yoksa (sohbet modeli hazırsa) hazırlatmaya yönlendirir."""
        analysis["advice"] = [a for a in analysis.get("advice") or [] if a.get("kind") != "proposals"]
        pg = self._project_glossary()
        waiting = sum(len(pg["proposals"].get(part) or ()) for part in ("people", "terms"))
        if waiting:
            analysis["advice"].append({
                "tone": "info", "kind": "proposals", "action": "open-proposals", "action_label": "Gözden geçir",
                "text": f"{thousands(waiting)} karakter ve terim önerisi onayını bekliyor. Onayladıkların çeviride hep aynı "
                        "karşılıkla kullanılır."})
        elif not pg["people"] and not pg["proposals"] and ((analysis.get("stats") or {}).get("unique") or 0) >= PROPOSE_LINES \
                and self._chat_ready():
            analysis["advice"].append({
                "tone": "info", "kind": "proposals", "action": "propose-terms", "action_label": "Öneri hazırla",
                "text": "Çeviriden önce karakter ve terim tablosu hazırlanabilir: cinsiyet, hitap ve yer adları baştan belli "
                        "olur, çeviri tutarlı çıkar. Seçili modele tek istek gider."})

    def _chat_ready(self) -> bool:
        """Seçili motor sohbet modeli mi ve kullanıma hazır mı (öneri ve kalite editörü için)."""
        try:
            provider = self._quality_provider()
        except UserError:
            return False
        return provider in self._ready_engines()
