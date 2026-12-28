"""Çeviriden önce önerilen karakter ve terim tablosu: aday toplama, yanıtın denetimi, kullanıcı onayı."""
import json

import pytest

import project_store
import app_modern
import characters
import term_proposals as tp
from test_app import make_bridge, make_rpgmaker_game, run_sync

LINES = ["We must reach the Moonlight Order before dawn.", "Is the Moonlight Order real?", "I left the Moonlight Order long ago.",
         "Ask the captain, not Captain Holt.", "The captain is asleep.", "Even the captain knows Captain.", "Elena, she is here!",
         "On Friday we met.", "Every Friday.", "See you on Friday.", "I think I'm lost.", "Now I'm here.", "Well, I'm not."]


def test_recurring_names_skip_ordinary_words_and_dates():
    assert [term for term, _n, _line in tp.recurring(LINES)] == ["Moonlight Order"]
    assert [t for t, *_ in tp.recurring(["魔王アスタロトが来た", "アスタロトの城", "アスタロトよ"])] == ["アスタロト"]
    assert tp.recurring(LINES, ["Moonlight Order"]) == []


def test_candidates_show_who_says_what_and_skip_known_people():
    asked = tp.candidates(LINES, {LINES[0]: "Elena", LINES[1]: "Guard"}, ["Elena", "Nobody"], ["Guard"])
    assert [p["name"] for p in asked["people"]] == ["Elena"], "bilinen ve oyunda hiç geçmeyen karakter sorulmaz"
    assert asked["people"][0] == {"name": "Elena", "says": [LINES[0]], "about": ["Elena, she is here!"]}
    assert [t["term"] for t in asked["terms"]] == ["Moonlight Order"]


def test_answer_accepts_only_what_was_asked():
    asked = {"people": [{"name": "Elena"}], "terms": [{"term": "Moonlight Order"}]}
    raw = 'Tablo: ' + json.dumps({
        "people": [{"name": "Elena", "target": "Elena", "gender": "female", "note": "  kraliçe "}, {"name": "Uydurma", "target": "X"},
                   {"name": "Elena", "target": "İkinci"}, "bozuk"],
        "terms": [{"term": "Moonlight Order", "target": "Ay Işığı Tarikatı"}, {"term": "Dragon", "target": "Ejderha"}]}) + " son"
    assert tp.read_answer(raw, asked) == {
        "people": [{"name": "Elena", "target": "Elena", "note": "kraliçe", "gender": "f"}],
        "terms": [{"term": "Moonlight Order", "target": "Ay Işığı Tarikatı", "note": ""}]}
    assert tp.read_answer("üzgünüm", asked) is None and tp.read_answer("[1]", asked) is None
    assert tp.read_answer('{"people": null, "terms": "x"}', asked) == {"people": [], "terms": []}


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    b = make_bridge(tmp_path, monkeypatch, model="openai")
    b._select_game(str(make_rpgmaker_game(tmp_path / "game")))
    monkeypatch.setattr(b, "_quality_provider", lambda: "openai")
    monkeypatch.setattr(b, "_ready_engines", lambda: ["openai"])
    monkeypatch.setattr(b, "_story", lambda game: (LINES, {LINES[0]: "Elena"}))
    monkeypatch.setattr(b, "_character_names", lambda game: ["Elena"])
    return b


def test_proposals_wait_for_approval_and_then_reach_the_batches(bridge, monkeypatch):
    calls = []

    def complete(provider, system, user, cfg):
        calls.append(json.loads(user))
        return json.dumps({"people": [{"name": "Elena", "target": "Elena", "gender": "f", "note": "resmi konuşur"}],
                           "terms": [{"term": "Moonlight Order", "target": "Ay Işığı Tarikatı"}]})

    monkeypatch.setattr(app_modern.prov, "llm_complete", complete)
    run_sync(bridge, "analyze")
    bridge._game["analysis"]["stats"]["unique"] = 500
    bridge._refresh_proposal_advice(bridge._game)
    assert [a["action"] for a in bridge._game["analysis"]["advice"] if a.get("kind") == "proposals"] == ["propose-terms"]
    run_sync(bridge, "project_propose")
    assert len(calls) == 1, "tek istek"
    data = bridge.project_glossary_load()
    assert data["rows"] == [] and data["people"] == [], "onaylanmadan sözlüğe girmez"
    assert bridge._brief().note(LINES[:1]) == ""
    assert [a["action"] for a in bridge._game["analysis"]["advice"] if a.get("kind") == "proposals"] == ["open-proposals"]
    people = [{**data["proposals"]["people"][0], "note": "çok resmi"}]
    assert bridge.project_proposals_accept(people, data["proposals"]["terms"])["count"] == 2
    note = bridge._brief().note([LINES[0], "Elena waits."])
    assert "Moonlight Order → Ay Işığı Tarikatı" in note and "Elena: kadın; çok resmi" in note
    assert not [a for a in bridge._game["analysis"]["advice"] if a.get("kind") == "proposals"], "bir daha önerilmez"
    assert not any(bridge.project_glossary_load()["proposals"].get(k) for k in ("people", "terms"))


def test_saving_the_glossary_keeps_waiting_proposals_and_cleans_people(bridge):
    pg = bridge._project_glossary()
    pg["proposals"] = {"people": [], "terms": [{"term": "A", "target": "B", "note": ""}]}
    app_modern.write_json(project_store.project_glossary_path(bridge._game["root"]), pg)
    bridge.project_glossary_save([["Sword", "Kılıç"]], "sen", "", None,
                                 [{"name": " Elena ", "gender": "x", "note": "n" * 300}, {"name": "Boş"}, {"name": "", "gender": "f"}])
    pg = bridge._project_glossary()
    assert pg["proposals"]["terms"] and pg["people"] == {"Elena": {"gender": "", "note": "n" * 160}}
    bridge.project_glossary_save([["Sword", "Kılıç"]])
    assert "Elena" in bridge._project_glossary()["people"], "karakter gönderilmeyen kayıtta kartlar silinmez"


def test_unreadable_answer_changes_nothing(bridge, monkeypatch):
    monkeypatch.setattr(app_modern.prov, "llm_complete", lambda *a: "yapamam")
    run_sync(bridge, "project_propose")
    assert not bridge._project_glossary()["proposals"]


def test_renpy_dialogue_reads_speakers_from_scripts(tmp_path):
    (tmp_path / "script.rpy").write_text(
        'define e = Character("Elena")\ndefine p = Character("[name]")\nlabel start:\n    e happy "Hi \\"friend\\"."\n'
        '    p "Hello."\n    "Narration here."\n    $ x = "kod"\n', encoding="utf-8")
    lines, speakers = characters.renpy_dialogue(tmp_path)
    assert lines == ['Hi "friend".', "Hello.", "Narration here."] and speakers == {'Hi "friend".': "Elena"}
