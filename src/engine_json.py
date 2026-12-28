"""
Capri — Genel JSON dil dosyası çevirici
=======================================
Motordan bağımsız: herhangi bir oyunun JSON biçimli dil dosyasını seçilen dile çevirir (uygulamadaki JSON aracı ve komut
satırı). Düz ve iç içe sözlükler, listeler desteklenir.

Hangi değerin metin olduğuna alan adına ("id", "icon" değil; "text", "title" evet), değerin kendisine
(text_discovery.sentence_score) ve kardeşlerine bakılarak karar verilir: kod adları ve dosya yolları çevrilmez.

  python engine_json.py --input ui_en.json --output ui_tr.json
  python engine_json.py --input klasor/ --output cikti/ --model nllb --target de
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Iterable

# engine_common bu dosyayla aynı klasörde olmalı
try:
    from engine_common import (
        Glossary,
        LogFn,
        OllamaTranslationEngine,
        ProgressTracker,
        TranslationCache,
        TranslationEngine,
        cache_file_for,
        get_model_info,
    )
    ENGINE_COMMON_AVAILABLE = True
except ImportError:
    ENGINE_COMMON_AVAILABLE = False

import languages
import text_discovery
from fileio import atomic_write_text
from menu_terms import menu_terms
from paths import APP_DIR
DATA_DIR = APP_DIR / "portable_cache"

# JSON dosyalarındaki oyun kontrol kodları (VNE3, TyranoBuilder, Wolf RPG vb.)
PROTECTED_JSON = re.compile(
    r"("
    r"\{[A-Za-z_][\w.]*\}|\{\d+(?:[,:][^{}\n]*)?\}"    # {PlayerName}, {0}, {0:0.0}
    r"|\[/?[A-Za-z_]\w*(?:=[^\]\n]*)?\]"   # [name], [i], [/i], [color=#fff] (aradaki metin çevrilir)
    r"|%[A-Za-z_][A-Za-z0-9_]*%"         # %month%, %day%
    r"|%[sd]"                             # printf %s %d
    r"|<[^>]{1,40}>"                      # <html_tag>
    r"|\\n|\\t|\\r"                       # kaçış karakterleri
    r"|\\\\n"                             # çift kaçış
    r")",
    re.IGNORECASE,
)


# ═══════════════════════════════════════════════════════════════════════════════
# JSON yapı analizi
# ═══════════════════════════════════════════════════════════════════════════════

_KEY_PART = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|[^\W\d_A-Za-z]+")
# Alan adının son sözcüğü: metin taşımayan ve taşıyan alanlar ("iconPath" → path, "itemName" → name)
_CODE_KEYS = frozenset("""id ids uid guid uuid key type kind class path file filename folder src source url href link icon image img
sprite texture atlas audio sound sfx voice music bgm font color colour shader script func function method event trigger flag
condition tag tags version lang language locale animation anim scene prefab asset next goto target ref parent layer
slot format mode state status hash""".split())
_TEXT_KEYS = frozenset("""text name title label desc description message msg dialogue dialog line content caption subtitle tooltip hint
button option choice question answer body header summary note help""".split())
_PLAIN_WORD = re.compile(r"[^\W\d_]+(?:['’-][^\W\d_]+)*[.!?…:]*")


def _leaves(obj: Any, path: str = "", key: str = ""):
    """(yer, alan adı, üst yer, metin): nesnedeki bütün metin değerleri. Liste öğesinin alan adı listeninkidir."""
    items = obj.items() if isinstance(obj, dict) else enumerate(obj) if isinstance(obj, list) else ()
    for name, value in items:
        place = f"{path}[{name}]" if isinstance(obj, list) else f"{path}.{name}" if path else str(name)
        field = key if isinstance(obj, list) else str(name)
        if isinstance(value, str):
            yield place, field, path, value
        else:
            yield from _leaves(value, place, field)


def field_kind(key: str) -> str:
    parts = [p.lower() for p in _KEY_PART.findall(key)]
    last = parts[-1] if parts else ""
    return "code" if last in _CODE_KEYS else "text" if last in _TEXT_KEYS else ""


def _score(text: str, lang: str) -> float:
    """sentence_score; Japonca / Çince / Korece dosyada tek harfli etiketler ve İngilizce menü yazıları da sayılır."""
    score = text_discovery.sentence_score(text, lang, PROTECTED_JSON)
    if lang in text_discovery.CJK_LANGS and score < text_discovery.LABEL:
        score = max(text_discovery.sentence_score(text, "en", PROTECTED_JSON),
                    text_discovery.LABEL if text_discovery._CJK.fullmatch(text.strip()) else 0)
    return score


def collect_strings(obj: Any, lang: str = "en") -> list[tuple[str, str]]:
    """Çevrilecek (yer, metin) çiftleri. lang: dosyanın dili (json_source_sample + languages.spoken)."""
    return select_strings(_leaves(obj), lang)


def select_strings(values: Iterable[tuple[str, str, str, str]], lang: str = "en") -> list[tuple[str, str]]:
    """(yer, alan adı, üst yer, metin) değerlerinden çevrilecekler: (yer, metin)."""
    leaves = [(place, key, parent, text, _score(text, lang)) for place, key, parent, text in values if text.strip()]
    owners: dict[str, set[str]] = {}            # alan adı → geçtiği nesneler: birden çoksa kayıt alanıdır ("rarity")
    totals: dict[str, list[int]] = {}           # nesne → [değer, metin, metin ya da tek düz sözcük]
    for _place, key, parent, text, score in leaves:
        owners.setdefault(key, set()).add(parent)
        if field_kind(key) != "code":
            entry = totals.setdefault(parent, [0, 0, 0])
            entry[0] += 1
            entry[1] += score >= text_discovery.LABEL
            entry[2] += score >= text_discovery.LABEL or _plain_word(text)
    found = []
    for place, key, parent, text, score in leaves:
        kind = field_kind(key)
        if kind == "code":
            wanted = score >= text_discovery.TEXT and len(text.split()) >= 3        # "event": "You found a sword."
        elif score >= text_discovery.LABEL:
            wanted = True
        else:       # "play", "START": tek başına kod adından ayrılmaz; metin alanındaysa ya da dil tablosundaysa çevrilir
            count, texts, plain = totals[parent]
            wanted = _plain_word(text) and (kind == "text" or (len(owners[key]) == 1 and texts > 0 and plain * 2 >= count))
        if wanted:
            found.append((place, text))
    return found


def _plain_word(text: str) -> bool:
    text = text.strip()
    return len(text) > 1 and bool(_PLAIN_WORD.fullmatch(text)) and not re.search(r"[a-z][A-Z]", text)


def json_source_sample(obj: Any) -> list[str]:
    """Dosyanın dilini tanımak için metin olabilecek değerler (kod adları dilin payını düşürmesin)."""
    return [text for _place, key, _parent, text in _leaves(obj)
            if field_kind(key) != "code" and (" " in text.strip() or not text.isascii())]


def json_cache_suffix(model: str, target_lang: str) -> str:
    """Çeviri belleğinin adı: her hedef dilin belleği ayrıdır (Türkçe eski adıyla kalır)."""
    return f"_json_{model}" + ("" if target_lang == "tr" else f"_{target_lang}")


def apply_translations(obj: Any, translations: dict[str, str], only: set[str] | None = None, path: str = "") -> Any:
    """Çevirileri JSON nesnesine uygular; yapı ve türler aynen kalır. only: çevrilecek yerler (collect_strings): aynı
    sözcük bir kod alanında da geçiyorsa ("id": "Attack") ona dokunulmaz."""
    if isinstance(obj, dict):
        pairs = [(key, f"{path}.{key}" if path else str(key), value) for key, value in obj.items()]
    elif isinstance(obj, list):
        pairs = [(i, f"{path}[{i}]", value) for i, value in enumerate(obj)]
    else:
        return obj
    done = {key: (translations.get(value, value) if only is None or place in only else value) if isinstance(value, str)
            else apply_translations(value, translations, only, place) for key, place, value in pairs}
    return done if isinstance(obj, dict) else list(done.values())


# ═══════════════════════════════════════════════════════════════════════════════
# Ana çeviri pipeline
# ═══════════════════════════════════════════════════════════════════════════════

def translate_json_file(
    input_path: Path,
    output_path: Path,
    model_kind: str = "opus",
    ollama_model: str = "translategemma:4b",
    glossary_path: Path | None = None,
    nsfw: bool = False,
    log: LogFn = print,
    progress_cb=None,
    target_lang: str = "tr",
    source_lang: str = "auto",
) -> dict:
    """
    Tek bir JSON dosyasını çevir.

    Döndürür:
        { "total": int, "translated": int, "skipped": int, "output": Path }
    """
    log(f"Okunuyor: {input_path.name} ({input_path.stat().st_size // 1024} KB)")
    raw = input_path.read_text(encoding="utf-8")
    data = json.loads(raw)

    # Çevrilecek stringleri topla
    source_lang = languages.spoken(source_lang, json_source_sample(data), target_lang)
    pairs = collect_strings(data, source_lang)
    unique_sources = sorted({text for _, text in pairs if text.strip()})
    log(f"Çevrilecek benzersiz metin: {len(unique_sources)}")

    if not unique_sources:
        log("Çevrilecek metin bulunamadı, dosya kopyalanıyor.")
        atomic_write_text(output_path, raw)
        return {"total": 0, "translated": 0, "skipped": 0, "output": output_path}

    # Cache
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    cache_key = input_path.resolve()
    cache_path = cache_file_for(cache_key, DATA_DIR, suffix=json_cache_suffix(model_kind, target_lang))
    cache = TranslationCache(cache_path)
    cache.load()

    # Sözlük
    glossary = Glossary.from_file(glossary_path, menu_terms(target_lang))
    if nsfw and target_lang == "tr":
        nsfw_path = APP_DIR / "data" / "glossary_nsfw.json"
        if nsfw_path.exists():
            nsfw_entries = json.loads(nsfw_path.read_text(encoding="utf-8"))
            nsfw_entries.pop("_aciklama", None)
            glossary.entries.update(nsfw_entries)
            log(f"NSFW sözlük yüklendi: {len(nsfw_entries)} terim")

    # Çeviri motoru oluştur
    tracker = ProgressTracker()
    tracker.start(len(unique_sources))

    if model_kind == "ollama":
        engine = OllamaTranslationEngine(
            model_name=ollama_model,
            cache=cache,
            glossary=glossary,
            protected_pattern=PROTECTED_JSON,
            log=log,
            source_lang=source_lang,
            target_lang=target_lang,
        )
        translations = engine.translate_batch(
            unique_sources,
            progress=progress_cb,
            tracker=tracker,
        )
    else:
        model_info = get_model_info(model_kind, APP_DIR)
        engine = TranslationEngine(
            model_dir=model_info.directory,
            model_kind=model_kind,
            cache=cache,
            glossary=glossary,
            protected_pattern=PROTECTED_JSON,
            log=log,
            source_lang=source_lang,
            target_lang=target_lang,
        )
        translations = engine.translate_batch(
            unique_sources,
            progress=progress_cb,
            tracker=tracker,
        )
        engine.unload_model()

    log(f"Çeviri tamamlandı: {len(translations)} metin")

    # Çevirileri JSON yapısına uygula
    translated_data = apply_translations(data, translations, {place for place, _ in pairs})

    # Dosyayı kaydet — orijinal biçimlendirmeye mümkün olduğunca yakın
    atomic_write_text(output_path, json.dumps(translated_data, ensure_ascii=False, indent="\t"))
    log(f"Kaydedildi: {output_path}")

    translated_count = sum(1 for s in unique_sources if s in translations and translations[s] != s)
    return {
        "total": len(unique_sources),
        "translated": translated_count,
        "skipped": len(unique_sources) - translated_count,
        "output": output_path,
        "eta_summary": tracker.summary(),
    }


def translate_json_folder(
    input_dir: Path,
    output_dir: Path,
    pattern: str = "*.json",
    model_kind: str = "opus",
    ollama_model: str = "translategemma:4b",
    glossary_path: Path | None = None,
    nsfw: bool = False,
    log: LogFn = print,
    target_lang: str = "tr",
    source_lang: str = "auto",
) -> list[dict]:
    """
    Bir klasördeki tüm eşleşen JSON dosyalarını çevir.
    Klasör yapısı korunur.
    """
    input_dir = input_dir.resolve()
    output_dir = output_dir.resolve()
    files = sorted(input_dir.rglob(pattern))
    log(f"Bulundu: {len(files)} JSON dosyası")
    results = []
    for i, f in enumerate(files, 1):
        relative = f.relative_to(input_dir)
        out = output_dir / relative
        log(f"\n[{i}/{len(files)}] {relative}")
        try:
            result = translate_json_file(
                f, out, model_kind=model_kind, ollama_model=ollama_model,
                glossary_path=glossary_path, nsfw=nsfw, log=log,
                target_lang=target_lang, source_lang=source_lang,
            )
            results.append(result)
        except Exception as e:
            log(f"HATA: {f.name} — {e}")
            results.append({"error": str(e), "file": str(f)})
    return results


# ═══════════════════════════════════════════════════════════════════════════════
# Komut satırı arayüzü
# ═══════════════════════════════════════════════════════════════════════════════

def main():
    parser = argparse.ArgumentParser(
        description="Herhangi bir oyunun JSON dil dosyasını seçilen dile çevir (varsayılan Türkçe).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Örnekler:
  # Tek dosya
  python engine_json.py --input ui_strings_en.json --output ui_strings_tr.json

  # Tüm bölüm dosyaları (klasör)
  python engine_json.py --input data/ --output data_tr/ --pattern "*_strings.json"

  # NLLB modeli + NSFW sözlük
  python engine_json.py --input ch18_strings.json --output ch18_strings_tr.json --model nllb --nsfw

  # Ollama
  python engine_json.py --input ch18_strings.json --output ch18_strings_tr.json --model ollama --ollama-model translategemma:4b
        """,
    )
    parser.add_argument("--input", "-i", required=True, help="Giriş JSON dosyası veya klasörü")
    parser.add_argument("--output", "-o", required=True, help="Çıkış JSON dosyası veya klasörü")
    parser.add_argument("--model", "-m", default="opus", choices=["opus", "nllb", "ollama"],
                        help="Çeviri modeli (varsayılan: opus)")
    parser.add_argument("--ollama-model", default="translategemma:4b",
                        help="Ollama model adı (varsayılan: translategemma:4b)")
    parser.add_argument("--glossary", "-g", help="Ek sözlük dosyası (.json)")
    parser.add_argument("--nsfw", action="store_true",
                        help="Yetişkin içerik sözlüğünü de kullan (glossary_nsfw.json)")
    parser.add_argument("--target", "-t", default="tr", help="Hedef dil kodu (varsayılan: tr)")
    parser.add_argument("--source", "-s", default="auto", help="Kaynak dil kodu (varsayılan: metinden algılanır)")
    parser.add_argument("--pattern", default="*.json",
                        help="Klasör modunda dosya kalıbı (varsayılan: *.json)")

    args = parser.parse_args()

    if not ENGINE_COMMON_AVAILABLE:
        print("HATA: engine_common.py bulunamadı. engine_json.py ile aynı klasörde olmalı.")
        sys.exit(1)

    input_path = Path(args.input)
    output_path = Path(args.output)
    glossary_path = Path(args.glossary) if args.glossary else None

    if args.model == "opus" and args.target != "tr":
        parser.error("OPUS-MT yalnızca İngilizceden Türkçeye çevirir; başka hedef dil için --model nllb ya da ollama kullan.")

    start = time.time()

    if input_path.is_dir():
        results = translate_json_folder(
            input_path, output_path,
            pattern=args.pattern,
            model_kind=args.model,
            ollama_model=args.ollama_model,
            glossary_path=glossary_path,
            nsfw=args.nsfw,
            target_lang=args.target,
            source_lang=args.source,
        )
        total = sum(r.get("total", 0) for r in results)
        translated = sum(r.get("translated", 0) for r in results)
        print(f"\n✓ Tamamlandı: {len(results)} dosya | {translated}/{total} metin çevrildi | {time.time()-start:.0f}s")
    else:
        result = translate_json_file(
            input_path, output_path,
            model_kind=args.model,
            ollama_model=args.ollama_model,
            glossary_path=glossary_path,
            nsfw=args.nsfw,
            target_lang=args.target,
            source_lang=args.source,
        )
        print(f"\n✓ Tamamlandı: {result['translated']}/{result['total']} metin | {time.time()-start:.0f}s")
        if "eta_summary" in result:
            print(result["eta_summary"])


if __name__ == "__main__":
    main()
