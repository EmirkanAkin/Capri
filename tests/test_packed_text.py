"""Metnin içinde saklanan JSON (tırnaklı, liste, nesne): hiçbir motorda modele paketiyle gitmez, bozulmuşu yazılmaz."""
import json

import pytest

import engine_unity
import engine_unreal
import gemini_translate
import packed_text as pt
import patch_safety
import project_store
import translation_check
from engine_rpgmaker import PROTECTED_RPGM
from test_app import make_bridge

LINE = "Go back to the <b>old</b> room,\nplease."
QUOTED = json.dumps(LINE)
LIST = json.dumps(["Open the gate slowly.", "Wait for me here."])
OBJECT = json.dumps({"text": "Take the silver key.", "icon": "key_01", "count": 2, "next": QUOTED}, separators=(",", ":"))
PLAIN = ['"Hello there, friend."', "[name] is waiting for you.", "{0} coins were found.", "[]", "{}", "A normal sentence."]
TR = {LINE: 'Şu "eski" <b>oda</b>ya\ndön.\\', "Open the gate slowly.": 'Kapıyı "yavaşça" aç.',
      "Wait for me here.": "Beni burada\nbekle.", "Take the silver key.": "Gümüş anahtarı al."}


def _gemini(sent):
    def fake(missing, cache, cache_path, *_a, **_k):
        sent.extend(missing)
        cache.update({s: TR.get(s, "Çevrildi.") for s in missing})
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    return fake


def _check(result, sent):
    assert not any(pt.parse(s) is not None for s in sent) and set(TR) <= set(sent)
    assert json.loads(result[QUOTED]) == TR[LINE]
    assert json.loads(result[LIST]) == [TR["Open the gate slowly."], TR["Wait for me here."]]
    done = json.loads(result[OBJECT])
    assert done["text"] == TR["Take the silver key."] and (done["icon"], done["count"]) == ("key_01", 2)
    assert json.loads(done["next"]) == TR[LINE]


def test_only_real_packages_are_recognised():
    assert [pt.parse(s) for s in PLAIN] == [None] * len(PLAIN)
    assert pt.parse(QUOTED) == LINE and pt.parse(f"  {LIST} ") == json.loads(LIST)


@pytest.mark.parametrize("engine", ["common", "unity", "unreal"])
def test_every_engine_sends_the_text_and_keeps_the_package(tmp_path, monkeypatch, engine):
    sent = []
    monkeypatch.setattr(gemini_translate, "translate_with_gemini", _gemini(sent))
    monkeypatch.setattr(gemini_translate, "load_gemini_api_key", lambda *a, **k: "deneme")
    sources, path = [QUOTED, LIST, OBJECT, "A normal sentence."], tmp_path / "bellek.json"
    if engine == "common":
        bridge = make_bridge(tmp_path, monkeypatch, model="gemini")
        result = bridge._translate_strings(sources, path, PROTECTED_RPGM, bridge._glossary("glossary.json"), "Game", set(), extra="",
                                           source_lang="en")
    else:
        call = engine_unity.translate_texts_unity if engine == "unity" else engine_unreal.translate_texts_unreal
        result = call(sources, path, source_lang="en", log=lambda s: None)
    _check(result, sent)
    assert result["A normal sentence."] == "Çevrildi."
    saved = project_store.read_json(path, {})
    assert saved[QUOTED] == result[QUOTED], "ilerleme ve yeniden yazma paketi de çevrilmiş görür"


def test_style_of_the_package_is_kept():
    compact, spaced = '{"text":"Take the silver key."}', '{"text": "Take the silver key."}'
    assert pt.rebuild(compact, TR) == '{"text":"Gümüş anahtarı al."}' and pt.rebuild(spaced, TR) == '{"text": "Gümüş anahtarı al."}'
    escaped = r'"Take the silver key.\u2026"'
    assert pt.rebuild(escaped, {"Take the silver key.…": "Gümüş…"}) == r'"G\u00fcm\u00fc\u015f\u2026"'
    assert pt.rebuild(OBJECT, {}) == OBJECT


def test_broken_package_is_refused_on_every_path():
    bad = QUOTED.replace("\\n", "\n").replace("Go back", "Geri dön")
    assert translation_check.problem(QUOTED, bad) == translation_check.PACKAGE and translation_check.stale(QUOTED, bad)
    assert translation_check.problem(LIST, '["Kapıyı aç."]') and translation_check.problem(OBJECT, '{"metin":"Al."}')
    assert not translation_check.problem('"Hello there."', "“Merhaba.”"), "düz tırnaklı konuşma paket değildir"
    assert pt.writable({QUOTED: bad, "Hi": "Selam"}) == {"Hi": "Selam"}
    assert not patch_safety.safe_entry(LIST, '["Kapıyı aç." "Bekle."]', patch_safety.engine_pattern("unity"))
