"""
Capri — Çeviri modellerini aynı satırlarda karşılaştırma
========================================================
Model sırası ve önerileri bu ölçüme dayanır; sağlayıcı model kapatınca ya da yenisi çıkınca yeniden çalıştırılır.
Capri'nin kendi istemi ve denetimleri kullanılır; modelin İLK yanıtı ölçülür (uygulamadaki yeniden denemeler yok).

    python bench/compare_models.py --gemini gemini-3.1-flash-lite,gemini-3.5-flash-lite
    python bench/compare_models.py --gemini gemini-3.6-flash@minimal          (@ = düşünme düzeyi)
    python bench/compare_models.py --local hymt2-7b --languages               (kurulu yerel model, 14 dil)
    python bench/compare_models.py --gguf hymt:D:/m/yeni.gguf --llama D:/llama  (katalogda olmayan model)

Satırlar: game_lines.json (bu proje için yazılmış, etiketli oyun satırları; yanında beklenen kökün kuralı) ve WMT24++
İngilizce → Türkçe cümleleri (google/wmt24pp, Apache-2.0; çalışırken iner). Uydurma sözcük denetimi Türkçe altyazılardan
çıkarılmış sözcük listesiyle yapılır (hermitdave/FrequencyWords, çalışırken iner). İnen dosyalar ve sonuçlar --out
klasörüne yazılır; Capri'nin kendi verisine (portable_cache) hiçbir şey yazılmaz.

Ölçülenler: chrF++ (referansa yakınlık, yüksek iyi) · etiketi bozuk satır · beklenen kökü taşımayan satır (yanlış anlam)
· hiç gelmeyen satır · İngilizce kalan ya da içine başka metin karışan satır · sözlükte olmayan sözcük (bozuk sözcük adayı: gözle bakılmalı) · 1000 satır maliyeti · süre.
Gerekli ek paket: sacrebleu. Gemini anahtarı Capri'nin kayıtlı anahtarıdır, hiçbir yere yazılmaz; ücretsiz katmanın
günlük sınırı modele göre değişir (bir model yaklaşık 4 istek harcar).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

import batch_request  # noqa: E402
import cloud_models  # noqa: E402
import translation_check  # noqa: E402
from engine_common import mask_text, protected_content_valid, tidy_mask_spacing, unmask_text  # noqa: E402
from languages import build_system_instruction  # noqa: E402

WMT = "https://huggingface.co/datasets/google/wmt24pp/resolve/main/en-{}.jsonl"
LOCALES = {"tr_TR": "tr", "de_DE": "de", "fr_FR": "fr", "es_MX": "es", "it_IT": "it", "pt_BR": "pt-BR", "ru_RU": "ru",
           "pl_PL": "pl", "ja_JP": "ja", "zh_CN": "zh-CN", "ko_KR": "ko", "ar_SA": "ar", "uk_UA": "uk", "nl_NL": "nl"}
WORDS = "https://raw.githubusercontent.com/hermitdave/FrequencyWords/master/content/2018/tr/tr_full.txt"
BATCH = 32                      # Gemini isteği başına satır (uygulamadaki paket boyuna yakın)
TAGS = re.compile(r"(\{[^{}]*\}|\[\w+\]|<[^<>]+>|\\[A-Za-z]+\[\d+\]|%\d(?!\d))")
WORD = re.compile(r"[^\W\d_]+")
Ask = Callable[..., Tuple[List[str], Dict[str, float]]]


# ── Satırlar ─────────────────────────────────────────────────────────────────
def fetch(url: str, target: Path) -> Path:
    if not target.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Capri"}), timeout=60) as response:
            target.write_bytes(response.read())
    return target


def sentences(folder: Path) -> Dict[str, List[Tuple[str, str]]]:
    """{dil: [(İngilizce, referans)]}: edebî, haber, sosyal ve konuşma metinlerinden 15'er Türkçe, 4'er öbür dil cümlesi.
    Seçim sabittir; local_llm.CATALOG'daki puanlar da bu cümlelerle ölçüldü."""
    def rows(locale: str) -> Dict[int, Dict[str, Any]]:
        path = fetch(WMT.format(locale), folder / f"wmt_{locale}.jsonl")
        return {row["segment_id"]: row for row in map(json.loads, path.read_text("utf-8").splitlines())}

    pool: Dict[str, List[int]] = {}
    for number, row in rows("tr_TR").items():
        if not row["is_bad_source"] and "\n" not in row["source"] and 25 <= len(row["source"]) <= 320:
            pool.setdefault(row["domain"], []).append(number)
    picked = [pool[domain][::max(1, len(pool[domain]) // 15)][:15] for domain in ("literary", "news", "social", "speech")]
    out = {}
    for locale, lang in LOCALES.items():
        table = rows(locale)
        numbers = [n for part in picked for n in (part if lang == "tr" else part[::4][:4])]
        out[lang] = [(table[n]["source"], table[n]["target"]) for n in numbers if n in table]
    return out


def known_words(folder: Path) -> set:
    """Altyazılarda en az üç kez geçen sözcük biçimleri."""
    lines = fetch(WORDS, folder / "tr_words.txt").read_text("utf-8").splitlines()
    return {word for word, _, n in (line.partition(" ") for line in lines) if n.isdigit() and int(n) >= 3}


# ── Modeller ─────────────────────────────────────────────────────────────────
def gemini(name: str) -> Ask:
    """Uygulamadaki istekle aynı: aynı talimat, numaralı JSON, aynı ayarlar. Yeniden deneme yalnızca hız sınırında."""
    import requests
    from providers import load_provider_config
    model, _, level = name.partition("@")
    key = next(iter(load_provider_config().gemini_keys), "")
    if not key:
        raise SystemExit("Capri'de kayıtlı Gemini anahtarı yok.")
    config: Dict[str, Any] = {"temperature": 0.2, "responseMimeType": "application/json"}
    if level:
        config["thinkingConfig"] = {"thinkingLevel": level}
    safety = [{"category": f"HARM_CATEGORY_{c}", "threshold": "BLOCK_NONE"} for c in
              ("HARASSMENT", "HATE_SPEECH", "SEXUALLY_EXPLICIT", "DANGEROUS_CONTENT")]

    def ask(lines: List[str], lang: str = "tr") -> Tuple[List[str], Dict[str, float]]:
        out: List[str] = []
        system = build_system_instruction(lang, "en", "RPG")
        used: Dict[str, float] = {"in": 0, "out": 0, "think": 0, "requests": 0, "seconds": 0.0}
        for start in range(0, len(lines), BATCH):
            part = lines[start:start + BATCH]
            body = {"contents": [{"parts": [{"text": f"{system}\n\n{batch_request.ask(part)}"}]}],
                    "generationConfig": config, "safetySettings": safety}
            for attempt in range(4):
                began = time.time()
                answer = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                                       headers={"x-goog-api-key": key}, json=body, timeout=240)
                used["requests"] += 1
                if answer.status_code not in (429, 500, 503) or "PerDay" in answer.text:
                    break
                time.sleep(20 * (attempt + 1))
            if answer.status_code != 200:
                raise RuntimeError(f"HTTP {answer.status_code}: {answer.text[:300]}")
            used["seconds"] += time.time() - began
            data = answer.json()
            meta = data.get("usageMetadata", {})
            used["in"] += meta.get("promptTokenCount", 0)
            used["think"] += meta.get("thoughtsTokenCount", 0)
            used["out"] += meta.get("candidatesTokenCount", 0) + meta.get("thoughtsTokenCount", 0)
            parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text") or "" for p in parts if not p.get("thought"))
            out += batch_request.answers(text, len(part)) or [""] * len(part)
        return out, used
    return ask


def local(model_id: str) -> Ask:
    """Yerel model: uygulamadaki gibi etiketler maskelenir, satırlar modelin resmî istemiyle tek tek gider."""
    import local_llm

    def ask(lines: List[str], lang: str = "tr") -> Tuple[List[str], Dict[str, float]]:
        local_llm.translate_one(model_id, "Hello.", "en", lang, log=print)       # model belleğe yüklensin, süreye girmesin
        began, out = time.time(), []
        for line in lines:
            masked, values = mask_text(line, TAGS)
            answer = local_llm.translate_one(model_id, masked, "en", lang, log=lambda _m: None)
            restored = unmask_text(tidy_mask_spacing(masked, answer), values) if values else answer
            out.append(answer if restored is None else restored)                 # bozuk etiket ölçümde görünsün
        return out, {"seconds": time.time() - began}
    return ask


def add_gguf(spec: str) -> str:
    """aile:dosya → geçici katalog kaydı."""
    import local_llm
    family, _, file = spec.partition(":")
    path = Path(file).resolve()
    row = {"id": path.stem, "label": path.stem, "family": family, "file": str(path), "size": path.stat().st_size}
    local_llm.BY_ID[path.stem] = row                                             # models_dir() / tam yol = tam yol
    return path.stem


# ── Ölçü ─────────────────────────────────────────────────────────────────────
def chrf(pairs: List[Tuple[str, str]]) -> float:
    """[(çeviri, referans)] → chrF++."""
    from sacrebleu.metrics import CHRF
    return round(CHRF(word_order=2).corpus_score([t for t, _ in pairs], [[r for _, r in pairs]]).score, 2)


def language_average(ask: Ask, tests: Dict[str, List[Tuple[str, str]]], turkish: float) -> float:
    """14 dilin chrF++ ortalaması."""
    scores = [turkish]
    for lang, rows in tests.items():
        if lang != "tr":
            scores.append(chrf(list(zip(ask([s for s, _ in rows], lang)[0], [r for _, r in rows]))))
    return round(sum(scores) / len(scores), 1)


def measure(name: str, ask: Ask, game: List[Tuple[str, Optional[str]]], wmt: List[Tuple[str, str]], words: set,
            runs: int = 1) -> Dict[str, Any]:
    sources = [line for line, _ in game] + [line for line, _ in wmt]
    want = dict(game)
    pairs: List[Tuple[str, str]] = []
    used: Dict[str, float] = {}
    for _ in range(runs):
        answers, spent = ask(sources)
        pairs += zip(sources, answers)
        used = {k: used.get(k, 0) + v for k, v in spent.items()}
    reference = dict(wmt)
    judged = [(t, reference[s]) for s, t in pairs if s in reference]
    given_back = [p for p in pairs if p[1].strip()]
    lower = translation_check._lower
    odd = []
    for source, target in pairs:
        given = {lower(w) for w in WORD.findall(source)}
        for word in WORD.findall(TAGS.sub(" ", target)):
            low = lower(word)
            if len(low) > 3 and low not in words and low not in given and not any(low.startswith(g) for g in given if len(g) > 3):
                odd.append(word)
    result = {
        "model": name, "runs": runs, "lines": len(pairs), "used": used, "pairs": pairs,
        "chrf": chrf(judged),
        "missing": [s for s, t in pairs if not t.strip()],
        "tags": [p for p in given_back if not protected_content_valid(p[0], p[1], TAGS)],
        "meaning": [p for p in given_back if want.get(p[0]) and not re.search(want[p[0]], lower(p[1]))],
        "english": [p for p in given_back if translation_check.problem(*p)],
        "garbled": [(s, translation_check.garbled(s, t)) for s, t in pairs if translation_check.garbled(s, t)],
        "odd_words": odd,
    }
    price = cloud_models.price("gemini", name.partition("@")[0]) if "in" in used else None
    if price:
        result["usd_per_1000"] = round((used["in"] * price[0] + used["out"] * price[1]) / 1e6 / len(pairs) * 1000, 4)
    return result


def show(results: List[Dict[str, Any]]) -> None:
    print(f"\n(sayılar tur başına ortalama)\n{'model':30} tur chrF++  boş  etiket  anlam  ingilizce  bozuk  sözlük dışı  "
          "satır/sn  $/1000 satır  düşünme")
    for r in sorted(results, key=lambda r: -r["chrf"]):
        used, runs = r["used"], r["runs"]
        count = {k: len(r[k]) / runs for k in ("missing", "tags", "meaning", "english", "garbled", "odd_words")}
        print(f"{r['model'][:30]:30} {runs:3} {r['chrf']:6.2f} {count['missing']:4.1f} {count['tags']:7.1f} {count['meaning']:6.1f} "
              f"{count['english']:10.1f} {count['garbled']:6.1f} {count['odd_words']:12.1f} "
              f"{r['lines'] / max(used['seconds'], .1):9.1f} {r.get('usd_per_1000', 0):13.4f} {used.get('think', 0) / runs:8.0f}"
              + (f"   14 dil: {r['average']}" if "average" in r else ""))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--gemini", default="", help="virgülle ayrılmış model adları (ad@low = düşünme düzeyi)")
    parser.add_argument("--local", default="", help="virgülle ayrılmış katalog kimlikleri")
    parser.add_argument("--gguf", action="append", default=[], help="aile:dosya.gguf")
    parser.add_argument("--llama", type=Path, help="llama-server.exe klasörü (verilmezse Capri'de kurulu olan)")
    parser.add_argument("--languages", action="store_true", help="öbür 13 dilin ortalaması da (yerel model kataloğu için)")
    parser.add_argument("--runs", type=int, default=1, help="yanıt her seferinde değişir; en az 2 tur daha güvenilir")
    parser.add_argument("--out", type=Path, default=Path(tempfile.gettempdir()) / "capri_bench")
    args = parser.parse_args()

    game = [tuple(row) for row in json.loads((HERE / "game_lines.json").read_text("utf-8"))]
    tests, words = sentences(args.out), known_words(args.out)
    jobs = [(name, gemini) for name in args.gemini.split(",") if name]
    if args.local or args.gguf:
        import local_llm
        local_llm.SERVER.log_file = args.out / "llama-server.log"
        if args.llama:
            local_llm.server_exe = lambda _flavor=None: args.llama / "llama-server.exe"
        jobs += [(name, local) for name in args.local.split(",") if name] + [(add_gguf(spec), local) for spec in args.gguf]
    results = []
    for name, kind in jobs:
        try:
            ask = kind(name)
            result = measure(name, ask, game, tests["tr"], words, args.runs if kind is gemini else 1)
            if args.languages:
                result["average"] = language_average(ask, tests, result["chrf"])
        except Exception as error:                                               # biri kapalıysa öbürleri ölçülsün
            print(f"{name}: {error}")
            continue
        results.append(result)
        (args.out / (re.sub(r"[^\w.-]", "_", name) + ".json")).write_text(json.dumps(result, ensure_ascii=False, indent=1), "utf-8")
    if args.local or args.gguf:
        local_llm.SERVER.stop()
    show(results)


if __name__ == "__main__":
    main()
