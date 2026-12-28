"""Editör: satır denetimleri, türüne göre süzme ve düzeltme, onaylı satırlar, komşu satırlar."""
import json

import pytest

import gemini_translate
import app_modern
import line_checks as lc
import project_store
import unchanged
from project_store import approved_path_for, lines_path_for, review_path_for, write_json
from test_app import make_bridge, make_rpgmaker_game, run_sync


@pytest.mark.parametrize("src, tr, expected", [
    ("You need 50 gold.", "50 altın gerekiyor.", False),
    ("You need 50 gold.", "30 altın gerekiyor.", True),
    ("It costs 9600 dollars.", "Çok pahalı.", True),
    ("Two apples and 2 pears", "İki elma, iki armut", False),            # küçük sayı yazıyla yazılabilir
    ("Thirty minutes a day", "Günde 30 dakika", False),
    ("Day 20, 11:11PM", "20. Gün, 23:11", False),                        # saat biçimi değişebilir
    ("Raises speed by 25%.", "Hızı %25 artırır.", False),
    ("10,000 people", "10.000 kişi", False),
    ("クリティカル率が２０％上がる", "Kritik oranı %20 artar", False),
    ("{size=30}Hi{/size}", "{size=24}Selam{/size}", False),              # etiketin içi etiket denetimindedir
])
def test_number_check(src, tr, expected):
    assert lc.number_differs(src, tr) is expected


@pytest.mark.parametrize("src, tr, expected", [
    ("Do you know where he is?", "Onunla konuşacaktım.", True),
    ("I will come back tomorrow.", "Yarın geri", True),
    ("I wonder if he is happy.", "Mutlu mu acaba?", False),
    ("I wonder why?", "Merak ediyorum.", False),
    ("What?!", "Ne!", False),
    ("It is late.", "Geç oldu!", False),
    ("Cont.", "Devam", False),
    ("Come here!{w}", "Buraya gel!{w}", False),
])
def test_sentence_ending_check(src, tr, expected):
    assert lc.ending_differs(src, tr) is expected


def test_length_check_ignores_short_and_cjk_lines():
    assert lc.too_long("I don't know.", "Bilmiyorum ama sen oraya gidip onunla konuşabilir ve öğrenebilirsin bence.")
    assert not lc.too_long("On", "Açık") and not lc.too_long("準備はいいか", "Hazır mısın, yola çıkıyoruz, acele et artık, gidelim hadi!")
    assert lc.kinds("Hello 50", "Hello 50") == [] and lc.kinds("Hello", "") == []


@pytest.fixture
def editor(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch, model="gemini")
    bridge._select_game(str(make_rpgmaker_game(tmp_path / "game")))
    lines = {"You need 50 gold.": "30 altın gerekiyor.", "Are you there?": "Buradasın.", "Hello there.": "Merhaba.",
             "Welcome to the inn, traveler.": "Hana hoş geldin, yolcu."}
    write_json(bridge._cache_path(), lines)
    write_json(lines_path_for(bridge._game["root"], "rpgmaker"),
               {"order": ["Hello there.", "You need 50 gold.", "Welcome to the inn, traveler.", "Are you there?"],
                "speakers": {"Are you there?": "Guard"}, "places": {}})
    return bridge


def test_editor_filters_by_kind_and_shows_neighbours_in_game_order(editor):
    everything = editor.editor_load("gemini")
    assert [x["src"] for x in everything["items"]][:2] == ["Hello there.", "You need 50 gold."], "oyundaki sıra"
    row = everything["items"][1]
    assert row["before"] == {"src": "Hello there.", "tr": "Merhaba."} and row["after"]["tr"] == "Hana hoş geldin, yolcu."
    assert everything["items"][3]["who"] == "Guard" and everything["items"][3]["after"] == ""
    review = editor.editor_load("gemini", only_review=True)
    assert review["total"] == 2 == editor.editor_counts("gemini")["review"]
    assert {k["id"]: k["count"] for k in review["kinds"]} == {"number": 1, "ending": 1}
    only = editor.editor_load("gemini", only_review=True, kind="number")
    assert [x["src"] for x in only["items"]] == ["You need 50 gold."] and only["items"][0]["why"] == ["Sayı farklı"]
    assert len(only["kinds"]) == 2, "süzülse de öbür türlerin sayısı görünür"


def test_fixing_one_kind_sends_only_those_lines(editor, monkeypatch):
    sent = []

    def complete(provider, system, user, cfg):
        sent.extend(json.loads(user))
        return json.dumps([{"id": p["id"], "tr": "50 altın gerekiyor."} for p in json.loads(user)])

    monkeypatch.setattr(app_modern.prov, "llm_complete", complete)
    monkeypatch.setattr(editor, "_quality_provider", lambda: "openai")
    run_sync(editor, "editor_fix_review", "gemini", None, "number")
    assert [p["en"] for p in sent] == ["You need 50 gold."] and "number differs" in sent[0]["issue"]
    assert sent[0]["context"] == ["Hello there."], "önceki satır oyundaki sıradan gelir"
    assert editor.editor_counts("gemini")["review"] == 1


def test_approved_line_is_not_flagged_until_its_translation_changes(editor):
    src, path = "You need 50 gold.", editor._cache_path()
    write_json(review_path_for(path), [src])
    assert editor.editor_approve("gemini", [src, "yok böyle bir satır"]) == {"ok": True, "approved": 1}
    assert not review_path_for(path).exists()
    row = next(x for x in editor.editor_load("gemini")["items"] if x["src"] == src)
    assert row["approved"] and not row["flag"] and editor.editor_counts("gemini")["review"] == 1
    editor.editor_save("gemini", {src: "40 altın gerekiyor."}, "Bul ve değiştir")
    row = next(x for x in editor.editor_load("gemini")["items"] if x["src"] == src)
    assert not row["approved"] and row["flag"], "toplu değişiklik onayı düşürür"
    editor.editor_undo("gemini")
    assert editor.editor_load("gemini")["approved"] == 1, "geri alınca onaylanan çeviri döner"
    editor.editor_approve("gemini", [src], False)
    assert editor.editor_load("gemini")["approved"] == 0


def test_hand_edit_counts_as_approval(editor):
    editor.editor_save("gemini", {"Are you there?": "Bekçi sustu."})
    row = next(x for x in editor.editor_load("gemini")["items"] if x["src"] == "Are you there?")
    assert row["approved"] and not row["flag"]


def test_approved_lines_are_never_asked_again(tmp_path):
    path = tmp_path / "cache" / "abc_gemini.json"
    cache = {"Kitchen": "Kitchen", "Bedroom": "Bedroom"}
    assert unchanged.outdated(cache, cache, path) == {"Kitchen", "Bedroom"}
    write_json(approved_path_for(path), {"Kitchen": "Kitchen"})
    assert unchanged.outdated(cache, cache, path) == {"Bedroom"}


def test_translation_keeps_an_approved_line_over_the_glossary(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch, model="gemini")
    bridge._select_game(str(make_rpgmaker_game(tmp_path / "game")))
    path = bridge._cache_path()
    mine = {"Save": "Kaydediver", "Hmm...": "Himm işte..."}
    write_json(path, mine)
    write_json(approved_path_for(path), mine)
    out = bridge._translate_strings(list(mine), path, None, bridge._glossary("glossary.json"), "game", set())
    assert out == mine and json.loads(path.read_text(encoding="utf-8")) == mine


def test_quality_editor_skips_approved_lines(editor, monkeypatch):
    seen = []
    monkeypatch.setattr(app_modern.prov, "llm_complete",
                        lambda provider, system, user, cfg: seen.extend(p["en"] for p in json.loads(user)) or "[]")
    monkeypatch.setattr(editor, "_quality_provider", lambda: "openai")
    drafts = {"The door is still closed.": "The door is still closed.", "We should leave now.": "We should leave now."}
    write_json(editor._cache_path(), drafts)
    editor.editor_approve("gemini", ["We should leave now."])
    editor._quality_edits(list(drafts), drafts)
    assert set(seen) == {"The door is still closed."}


def test_line_info_is_saved_after_translation(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch, model="gemini")
    root = make_rpgmaker_game(tmp_path / "game")
    bridge._select_game(str(root))

    def fake(missing, cache, cache_path, key, **kw):
        cache.update({m: f"TR {m}" for m in missing})
        write_json(cache_path, dict(cache))

    monkeypatch.setattr(gemini_translate, "translate_with_gemini", fake)
    monkeypatch.setattr(gemini_translate, "load_gemini_api_key", lambda: "k")
    run_sync(bridge, "translate")
    info = project_store.read_json(lines_path_for(root, "rpgmaker"), {})
    line = "Welcome to our village, traveler.\nThe king is waiting for you."
    assert line in info["order"] and info["speakers"][line] == "Guard"
