"""Arada kaynak dilde satır kalmasın: aynen kalan satırlar, hazır menü sözlüğü, yerel modelin yanıt denetimi, JSON
aracı, kaynak dil algılama."""
import inspect
import json

import pytest

import renpy_text
import gemini_translate
import app_modern
import engine_common
import engine_json
import engine_renpy
import engine_texts
import engine_unity
import engine_unreal
import languages
import menu_terms
import providers
import translation_check
import translation_plan
import unchanged
from test_app import make_bridge, make_rpgmaker_game, run_sync

MEMORY = {"Susan, come to the kitchen.": "Susan, mutfağa gel.", "The kitchen is dirty.": "Mutfak kirli.",
          "I saw Susan in the hallway.": "Susan'ı koridorda gördüm.", "Turn right at the hallway.": "Koridordan sağa dön.",
          "Susan's radio is broken.": "Susan'ın radyosu bozuk."}


# ── Karar ────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("line, level", [
    ("Kitchen", unchanged.ORDINARY), ("Right!", unchanged.ORDINARY), ("Several hours later…", unchanged.ORDINARY),
    ("Susan", unchanged.FINE), ("Susan?!", unchanged.FINE), ("{i}Susan…{/i}", unchanged.FINE),
    ("Hmm…", unchanged.FINE), ("AAAAaargh!!", unchanged.FINE), ("menu_background", unchanged.FINE), ("vpgrid", unchanged.FINE),
    ("https://example.com/shop", unchanged.FINE), ("[name]", unchanged.FINE), ("HP", unchanged.FINE),
    ("Hem de benimle, üstelik...", unchanged.FINE), ("Merhaba, nasılsın?", unchanged.FINE),
    ("Walkthrough", unchanged.UNSURE), ("Bergman", unchanged.UNSURE)])
def test_game_translations_tell_names_from_ordinary_words(line, level):
    assert unchanged.Judge(MEMORY).level(line) == level


def test_words_seen_in_lowercase_are_ordinary_before_any_translation_exists():
    lines = ["Elena", "Workshop", "Elena went to the workshop."]
    judge = unchanged.Judge({}, "tr", lines)
    assert judge.level("Workshop") == unchanged.ORDINARY and judge.level("Elena") == unchanged.UNSURE


def test_lines_in_a_third_language_are_not_accepted_as_translated():
    assert translation_check.stale("Привет, как дела?", "Привет, как дела?")
    assert not translation_check.stale("Привет, как дела?", "Привет, как дела?", "ru")
    assert not translation_check.stale("(・ω・)", "(・ω・)") and not translation_check.stale("Σ(°Д°)", "Σ(°Д°)")


def test_outdated_lines_are_asked_once_more_and_then_remembered(tmp_path):
    path = tmp_path / "c.json"
    cache = {**MEMORY, "Kitchen": "Kitchen", "Bergman": "Bergman", "Susan": "Susan"}
    assert unchanged.outdated(cache, cache, path) == {"Kitchen", "Bergman"}
    assert unchanged.outdated(cache, cache, path, model="opus") == {"Kitchen"}, "küçük model adı da çevirirdi"
    assert unchanged.outdated(cache, cache, path, keep={"Kitchen"}) == {"Bergman"}
    unchanged.remember(["Kitchen", "Bergman"], cache, path, failed={"Kitchen"})
    assert unchanged.outdated(cache, cache, path) == {"Kitchen"}, "yanıt alınamayan satır yeniden istenir"
    assert [p.name for p in tmp_path.glob("*.json")] == [], "bellek sayılan bir dosya eklenmez"


def test_english_target_keeps_lines_that_are_already_english():
    assert unchanged.Judge({}, "en").level("What do you want?") == unchanged.FINE
    assert unchanged.Judge({}, "en").level("Several hours later…") == unchanged.UNSURE, "en çok bir kez sorulur"


# ── Çeviri yolları ───────────────────────────────────────────────────────────
def _renpy_tl(tmp_path, lines):
    tl = tmp_path / "tl"
    tl.mkdir()
    (tl / "s.rpy").write_text("translate turkish strings:\n\n" + "".join(
        f'    old "{src}"\n    new "{new}"\n\n' for src, new in lines), encoding="utf-8")
    return tl


def test_renpy_asks_single_words_and_reopens_old_ones(tmp_path, monkeypatch):
    tl = _renpy_tl(tmp_path, [("Kitchen", "Kitchen"), ("Susan", "Susan"), ("Library", ""), ("Yes", "Evet")])
    path, sent = tmp_path / "c.json", []
    path.write_text(json.dumps({**MEMORY, "Kitchen": "Kitchen", "Susan": "Susan"}), encoding="utf-8")

    def fake(missing, cache, **_kw):
        sent.append(list(missing))
        cache.update({"Kitchen": "Mutfak", "Library": "Library"})

    monkeypatch.setattr(gemini_translate, "translate_with_gemini", fake)
    monkeypatch.setattr(gemini_translate, "load_gemini_api_key", lambda: "k")
    run = lambda: engine_renpy.translate_templates(tl, tmp_path, path, model_kind="gemini", log=lambda s: None)   # noqa: E731
    run()
    out = (tl / "s.rpy").read_text(encoding="utf-8")
    assert sent == [["Kitchen", "Library"]] and 'new "Mutfak"' in out and 'new "Library"\n' in out
    path.write_text(json.dumps({**MEMORY, "Kitchen": "Mutfak", "Library": "Library"}), encoding="utf-8")
    run()
    assert len(sent) == 1, "ikinci kez aynen gelen satır bir daha sorulmaz"


def test_renpy_reopens_lines_whose_old_translation_drifted_to_another_language(tmp_path):
    tl = _renpy_tl(tmp_path, [("Good night.", "おやすみ。"), ("Good morning.", "Günaydın."), ("Sleep well.", "おやすみ。")])
    cache = {"Good night.": "おやすみ。", "Good morning.": "Günaydın.", "Sleep well.": "İyi uykular."}
    entries, _ = engine_renpy.collect_empty_entries(tl, cache, unchanged.outdated(cache, cache))
    assert [source for _p, _i, source in entries] == ["Good night."], "elle değiştirilmiş satıra dokunulmaz"


def test_small_models_translate_words_but_keep_names(tmp_path, monkeypatch):
    tl = _renpy_tl(tmp_path, [("Workshop", ""), ("Elena", ""), ("Elena went to the workshop.", "")])
    sent = []
    monkeypatch.setattr(engine_renpy, "translate_with_transformers",
                        lambda missing, cache, **_kw: (sent.extend(missing), cache.update({m: "Çeviri" for m in missing})))
    engine_renpy.translate_templates(tl, tmp_path, tmp_path / "c.json", model_kind="opus", log=lambda s: None)
    assert sorted(sent) == ["Elena went to the workshop.", "Workshop"]
    assert 'new "Elena"\n' in (tl / "s.rpy").read_text(encoding="utf-8")


def test_cloud_models_get_unchanged_ordinary_lines_once_more_at_the_end(tmp_path, monkeypatch):
    asked = []

    def fake(provider, items, system, cfg):
        asked.append((list(items), "çevrilmeden geri geldi" in system))
        return [s if len(asked) == 1 else {"Several hours later": "Birkaç saat sonra"}.get(s, s) for s in items]

    monkeypatch.setattr(providers, "_llm_batch", fake)
    cache, failed = dict(MEMORY), set()
    providers.translate_with_cloud("openai", ["Several hours later", "Susan", "The Hallway"], cache, tmp_path / "c.json",
                                   providers.ProviderConfig(openai_key="k"), log=lambda s: None, failed_out=failed)
    assert asked == [(["Several hours later", "Susan", "The Hallway"], False), (["Several hours later", "The Hallway"], True)]
    assert cache["Several hours later"] == "Birkaç saat sonra" and cache["The Hallway"] == "The Hallway"
    assert not failed, "ikinci kez aynen gelen satır çevrilemedi sayılmaz"


def test_failed_second_question_keeps_the_first_answer(tmp_path, monkeypatch):
    calls = []

    def fake(provider, items, system, cfg):
        calls.append(items)
        if len(calls) > 1:
            raise RuntimeError("anahtar reddedildi")
        return list(items)

    monkeypatch.setattr(providers, "_llm_batch", fake)
    cache, failed = {}, set()
    providers.translate_with_cloud("openai", ["Several hours later"], cache, tmp_path / "c.json",
                                   providers.ProviderConfig(openai_key="k"), log=lambda s: None, failed_out=failed)
    assert cache == {"Several hours later": "Several hours later"} and not failed


def test_hybrid_engine_leaves_untouched_short_lines_to_the_main_engine():
    translation_plan.begin(short_translate=lambda lines: {"Kitchen": "Kitchen", "Door": "Kapı"})
    try:
        cache = {}
        assert translation_plan.prepare(["Kitchen", "Door"], None, cache, None, lambda s: None) == ["Kitchen"]
        assert cache == {"Door": "Kapı"}
    finally:
        translation_plan.end()


# ── Hazır menü sözlüğü ───────────────────────────────────────────────────────
TURKISH_VALUES = {t for table in (menu_terms.COMMON, *menu_terms.EXTRA.values()) for s, t in table.items() if s != t}


@pytest.mark.parametrize("path", ["renpy", "unity", "unreal", "rpgmaker", "json"])
def test_german_translation_contains_no_turkish_word(tmp_path, monkeypatch, path):
    words = sorted({s for table in (menu_terms.COMMON, *menu_terms.EXTRA.values()) for s in table if s.isascii() and s.isalpha()})

    def fake(missing, cache, *args, **_kw):
        cache.update({m: f"DE {m}" for m in missing})

    monkeypatch.setattr(gemini_translate, "translate_with_gemini", fake)
    monkeypatch.setattr(gemini_translate, "load_gemini_api_key", lambda: "k")
    cache_path = tmp_path / "c.json"
    if path == "renpy":
        tl = _renpy_tl(tmp_path, [(w, "") for w in words])
        engine_renpy.translate_templates(tl, tmp_path, cache_path, model_kind="gemini", target_lang="de", log=lambda s: None)
        out = {line.split('"')[1] for line in (tl / "s.rpy").read_text(encoding="utf-8").splitlines() if "new " in line}
    elif path in ("unity", "unreal"):
        run = engine_unity.translate_texts_unity if path == "unity" else engine_unreal.translate_texts_unreal
        out = set(run(words, cache_path, target_lang="de", log=lambda s: None).values())
    else:
        bridge = make_bridge(tmp_path, monkeypatch, model="gemini", target="de", source="en")
        name = "glossary_rpgm.json" if path == "rpgmaker" else "glossary.json"
        assert not bridge._glossary(name).entries, "hazır Türkçe sözlükler başka hedefte boştur"
        out = set(bridge._translate_strings(words, cache_path, None, bridge._glossary(name), "game", set()).values())
    assert len(out) == len(words) and not out & TURKISH_VALUES


def test_old_turkish_leftovers_are_removed_from_a_german_memory(tmp_path, monkeypatch):
    make_rpgmaker_game(tmp_path / "game")
    bridge = make_bridge(tmp_path, monkeypatch, model="gemini", target="de")
    bridge._select_game(str(tmp_path / "game"))
    path = bridge._cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"Save": "Kaydet", "Load": "Laden", "Ultra": "Ultra"}), encoding="utf-8")
    bridge._drop_turkish_leftovers()
    assert json.loads(path.read_text(encoding="utf-8")) == {"Load": "Laden", "Ultra": "Ultra"}


def test_english_glossary_is_not_used_for_another_latin_source(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch, target="tr")
    assert bridge._glossary("glossary.json", "en").lookup("Save") and bridge._glossary("glossary.json", "ja").lookup("Save")
    assert not bridge._glossary("glossary.json", "es").entries


# ── Benzer satır yalnızca öneri ──────────────────────────────────────────────
def test_a_similar_line_is_never_written_by_itself(tmp_path):
    cache = engine_common.TranslationCache(tmp_path / "c.json", {"Let's go right, now!": "Hadi sağa gidelim!"})
    engine = engine_common.TranslationEngine(tmp_path, cache=cache, log=lambda s: None)
    engine._model = object()
    engine._tokenizer = type("T", (), {"encode": lambda self, text, add_special_tokens=True: text.split()})()
    engine._run_batch = lambda texts, beams=2: ["Hadi sola gidelim!" for _ in texts]
    assert engine.translate_batch(["Let's go left, now!"]) == {"Let's go left, now!": "Hadi sola gidelim!"}


def test_editor_offers_the_similar_line_as_a_suggestion(tmp_path, monkeypatch):
    make_rpgmaker_game(tmp_path / "game")
    bridge = make_bridge(tmp_path, monkeypatch, model="gemini")
    bridge._select_game(str(tmp_path / "game"))
    path = bridge._cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"Let's go left, now!": "Sola!", "Let's go right, now!": "Sağa!"}), encoding="utf-8")
    monkeypatch.setattr(bridge, "_ready_engines", lambda: ["gemini"])
    monkeypatch.setattr(bridge, "translate_text", lambda *a: {"ok": True, "text": "x", "latency": 1, "model": "Gemini"})
    rows = bridge.editor_compare("Let's go left, now!", 3, "gemini")
    assert rows[1] == {"id": "similar", "ok": True, "model": "Benzer satır", "text": "Sağa!", "hint": "Let's go right, now!",
                       "latency": 0}
    assert len(bridge.editor_compare("Nothing like the others at all", 3, "gemini")) == 1


# ── Yerel modeller ───────────────────────────────────────────────────────────
def _chat_engine(monkeypatch, answers, single=lambda text: "", target="tr", **kw):
    """answers: toplu isteğe verilecek ham yanıtlar; single: tek satırlık isteğin yanıtı."""
    sent = []

    def post(host, path, payload, timeout=600):
        sent.append(payload["messages"])
        return {"message": {"content": answers.pop(0)}}

    monkeypatch.setattr(engine_common, "_ollama_post", post)
    monkeypatch.setattr(engine_common, "ollama_translate_one", lambda host, model, text, *a, **k: single(text))
    return engine_common.OllamaTranslationEngine("some-chat:7b", log=lambda s: None, target_lang=target, **kw), sent


def test_a_skipped_line_does_not_shift_the_following_ones(monkeypatch):
    engine, _sent = _chat_engine(monkeypatch, ['{"1": "Bir.", "3": "Üç."}'], {"Two.": "İki."}.get)
    assert engine.translate_batch(["One.", "Two.", "Three."]) == {"One.": "Bir.", "Two.": "İki.", "Three.": "Üç."}


def test_numbered_answer_survives_extra_text_and_a_cut_off_end():
    assert engine_common.numbered_answer('Here you go: {"1": "Bir \\"iki\\"", "2": "Üç"} done') == {1: 'Bir "iki"', 2: "Üç"}
    assert engine_common.numbered_answer('{"1": "Bir", "2": "yarıda kal') == {1: "Bir"}
    assert engine_common.numbered_answer('["Bir"]') == {}


def test_lines_the_local_model_cannot_translate_are_reported(monkeypatch, tmp_path):
    failed, cache = set(), engine_common.TranslationCache(tmp_path / "c.json", {})
    english = "What do you want from me?"
    engine, _sent = _chat_engine(monkeypatch, [json.dumps({"1": english, "2": "Merhaba {b}!"})], lambda text: text, cache=cache,
                                 protected_pattern=renpy_text.PROTECTED)
    out = engine.translate_batch([english, "Hello {i}!"], failed_out=failed)
    assert english in failed and english not in cache, "kaynak dilde dönen satır çevrilmiş sayılmaz"
    assert "{b}" not in out["Hello {i}!"], "uydurma etiket oyuna yazılmaz"


def test_local_prompt_names_the_target_language(monkeypatch):
    engine, sent = _chat_engine(monkeypatch, ['{"1": "Hallo."}'], target="de")
    assert engine.translate_batch(["Hello."]) == {"Hello.": "Hallo."}
    text = " ".join(m["content"] for m in sent[0])
    assert "German" in text and "Türkçe" not in text and "Turkish" not in text


def test_block_with_tags_on_the_wrong_line_is_redone_line_by_line(monkeypatch):
    calls = []

    def fake(host, model, text, *a, **k):
        calls.append(text)
        return "Merhaba XPH001X\nGüle güle XPH000X" if "\n" in text else f"T:{text}"

    monkeypatch.setattr(engine_common, "ollama_translate_one", fake)
    engine = engine_common.OllamaTranslationEngine("translategemma:4b", log=lambda s: None)
    assert engine._api_batch(["Hello XPH000X", "Bye XPH001X"]) == ["T:Hello XPH000X", "T:Bye XPH001X"]


# ── JSON aracı ───────────────────────────────────────────────────────────────
DATA = {"id": "Attack", "icon": "ui/menu-bg", "name": "Attack", "text": "[i]Hello[/i] there, my friend.", "kind": "dialog_01",
        "event": "You have found a very old sword.", "menu": {"a": "play", "b": "START", "c": "Load the last game."},
        "codes": {"x": "enemy_01", "y": "isOpen"}, "lines": ["Come here!", "Where are we going?"], "n": 3}


def test_json_tool_translates_text_and_leaves_code_names():
    found = engine_json.collect_strings(DATA)
    assert {text for _p, text in found} == {"Attack", DATA["text"], DATA["event"], "play", "START", "Load the last game.",
                                            "Come here!", "Where are we going?"}
    out = engine_json.apply_translations(DATA, {text: text.upper() + "!" for _p, text in found}, {p for p, _t in found})
    assert out["id"] == "Attack" and out["name"] == "ATTACK!" and out["menu"]["a"] == "PLAY!" and out["lines"][0] == "COME HERE!!"
    assert out["codes"] == DATA["codes"] and out["n"] == 3


def test_json_record_fields_are_not_mistaken_for_words():
    items = {"items": [{"name": "Sword", "rarity": "common"}, {"name": "Bow", "rarity": "rare"}]}
    assert {t for _p, t in engine_json.collect_strings(items)} == {"Sword", "Bow"}


def test_json_tool_reads_other_alphabets():
    russian = {"title": "Новая игра", "text": "Привет! Как твои дела сегодня?"}
    assert languages.spoken("auto", engine_json.json_source_sample(russian)) == "ru"
    assert len(engine_json.collect_strings(russian, "ru")) == 2
    japanese = {"title": "剣", "text": "こんにちは、元気ですか？", "menu": "Start", "id": "sword_01"}
    assert {t for _p, t in engine_json.collect_strings(japanese, "ja")} == {"剣", "こんにちは、元気ですか？", "Start"}


def test_json_tags_are_kept_but_the_text_between_them_is_translated():
    masked, values = engine_common.mask_text("[i]Hello[/i] {0}", engine_json.PROTECTED_JSON)
    assert "Hello" in masked and values == ["[i]", "[/i]", "{0}"]
    masked, _values = engine_common.mask_text("Take <color=#f00>the sword</color>!", engine_unity.PROTECTED_UNITY)
    assert "the sword" in masked, "renkli sözcük de çevrilir"


def test_json_output_and_memory_are_separate_for_each_target(tmp_path, monkeypatch):
    monkeypatch.setattr(gemini_translate, "translate_with_gemini", lambda missing, cache, *a, **k: cache.update(
        {m: f"DE {m}" for m in missing}))
    monkeypatch.setattr(gemini_translate, "load_gemini_api_key", lambda: "k")
    bridge = make_bridge(tmp_path, monkeypatch, model="gemini", target="de")
    monkeypatch.setattr(bridge, "_check_model_ready", lambda kind: None)
    (tmp_path / "ui.json").write_text(json.dumps({"title": "Save the game"}), encoding="utf-8")
    run_sync(bridge, "json_translate", str(tmp_path / "ui.json"))
    assert json.loads((tmp_path / "ui_de.json").read_text(encoding="utf-8")) == {"title": "DE Save the game"}
    assert engine_json.json_cache_suffix("gemini", "tr") == "_json_gemini" != engine_json.json_cache_suffix("gemini", "de")


# ── Kaynak dil ───────────────────────────────────────────────────────────────
SAMPLES = {
    "en": ["What are you doing here?", "I don't know, but we have to go now.", "Is that your sister?", "Yes, she is with me."],
    "de": ["Was machst du hier?", "Ich weiß es nicht, aber wir müssen jetzt gehen.", "Ist das deine Schwester?", "Ja, sie ist mit mir hier."],
    "fr": ["Qu'est-ce que tu fais ici ?", "Je ne sais pas, mais nous devons partir.", "C'est ta sœur ?", "Oui, elle est avec moi."],
    "es": ["¿Qué estás haciendo aquí?", "No lo sé, pero tenemos que irnos ya.", "¿Es tu hermana?", "Sí, está conmigo en la casa."],
    "it": ["Che cosa fai qui?", "Non lo so, ma dobbiamo andare.", "È tua sorella?", "Sì, è con me e non sono solo."],
    "pt": ["O que você está fazendo aqui?", "Não sei, mas temos que ir agora.", "É sua irmã?", "Sim, ela está com você e eu."],
    "pl": ["Co ty tu robisz?", "Nie wiem, ale musimy już iść.", "Czy to jest twoja siostra?", "Tak, jest ze mną i to nie jest żart."],
    "ru": ["Что ты здесь делаешь?", "Я не знаю, но нам нужно идти."], "uk": ["Що ти тут робиш?", "Я не знаю, але нам її не знайти."],
    "ja": ["ここで何をしているの？", "わからない。"], "ko": ["여기서 뭐 해?", "몰라."], "zh-CN": ["你在这里做什么？", "我们走吧。"],
    "zh-TW": ["你在這裡做什麼？", "我們走吧。"]}


@pytest.mark.parametrize("code", sorted(SAMPLES))
def test_source_language_is_recognised(code):
    assert languages.identify(SAMPLES[code], "?") == code


def test_unclear_text_and_the_target_language_do_not_change_the_source():
    assert languages.identify(["Elena", "Marcus", "HP", "OK"], "en") == "en"
    half_done = SAMPLES["en"] + ["Bu bir deneme.", "Ne var ne yok?", "Ben de seni çok özledim ama gitmem gerek.", "Evet, bu da olur."] * 3
    assert languages.identify(half_done, "?", "tr") == "en", "yarısı Türkçe olan oyunun kaynağı Türkçe sanılmaz"
    assert languages.spoken("en", SAMPLES["fr"]) == "fr", "hazır gelen İngilizce ayarı algılamayı engellemez"
    assert languages.spoken("it", SAMPLES["en"]) == "it", "elle seçilen dil geçerlidir"


def test_detected_language_reaches_the_analysis_and_blocks_english_only_models(tmp_path, monkeypatch):
    make_rpgmaker_game(tmp_path / "game")
    path = tmp_path / "game" / "www" / "data" / "Map001.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    commands = data["events"][1]["pages"][0]["list"]
    commands[1:1] = [{"code": 401, "indent": 0, "parameters": [line]} for line in SAMPLES["de"] * 3]
    path.write_text(json.dumps(data), encoding="utf-8")
    bridge = make_bridge(tmp_path, monkeypatch, model="opus", source="auto")
    bridge._select_game(str(tmp_path / "game"))
    analysis = bridge._analyze_now(bridge._game)
    assert analysis["source_lang"] == "de" and "Kaynak dil: Deutsch (otomatik algılandı)" in analysis["notes"]
    assert bridge._game_source() == "de"
    with pytest.raises(app_modern.UserError):
        bridge._checked_source(SAMPLES["de"])


def test_every_translation_path_uses_the_shared_rules():
    for function in (engine_renpy.translate_templates, engine_texts.translate_texts,
                     app_modern.CapriBridge._translate_lines):
        code = inspect.getsource(function)
        assert "unchanged.outdated(" in code and "unchanged.remember(" in code, function.__name__
    for function in (engine_unity.translate_texts_unity, engine_unreal.translate_texts_unreal, app_modern.CapriBridge._translate_strings):
        assert "packed_text.translate(" in inspect.getsource(function), function.__name__
    for function in (engine_unity._translate_texts_unity, engine_unreal.translate_texts_unreal):
        assert "engine_texts.translate_texts(" in inspect.getsource(function), function.__name__
