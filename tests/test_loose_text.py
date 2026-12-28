"""Oyun klasöründe açık duran JSON / CSV / XML / Ink dosyaları: yalnızca metnin yeri değişir, dosyanın kalanı aynıdır."""
import json

import pytest

import loose_text as lt
from test_app import fake_ollama, run_sync  # noqa: F401 — fake_ollama bir fixture
from test_ux import _unity_bridge, _unity_game

QUESTS = '''{
  "version": "1.2.0",   "quests": [
    {"id": "quest_a", "name": "Old Bridge", "desc": "The bridge is out, so you will have to swim across.", "icon": "ui/bridge"},
    {"id": "quest_b", "name": "Lost Cat",   "desc": "Find the cat before the sun goes down.\\nIt likes fish.", "icon": "ui/cat"}
  ]
}
'''


def texts(name, source, encoding="utf-8", **kw):
    data = source.encode(encoding) if isinstance(source, str) else source
    found = lt.read(name, data, "en", **kw)
    assert found is not None, name
    assert found.write({}) == (data, 0), "değişmeden yazılan dosya bayt bayt aynıdır"
    return found


def test_json_keeps_layout_and_picks_only_readable_fields():
    found = texts("data/quests.json", QUESTS)
    got = [c.text for c in found.cells]
    assert got == ["Old Bridge", "The bridge is out, so you will have to swim across.", "Lost Cat",
                   "Find the cat before the sun goes down.\nIt likes fish."]
    data, count = found.write({"Lost Cat": 'Kayıp "Kedi"', got[3]: "Güneş batmadan kediyi bul.\nBalık sever."})
    assert count == 2
    out = data.decode("utf-8")
    assert '"name": "Kayıp \\"Kedi\\"",   "desc": "Güneş batmadan kediyi bul.\\nBalık sever."' in out
    assert out.startswith('{\n  "version": "1.2.0",   "quests": [') and json.loads(out)["quests"][1]["id"] == "quest_b"


def test_json_with_languages_side_by_side_takes_only_the_source():
    source = json.dumps({"MENU_START": {"en": "Start Game", "fr": "Commencer", "de": "Spiel starten"},
                         "MENU_QUIT": {"en": "Quit", "fr": "Quitter", "de": "Beenden"}})
    found = texts("localization.json", source)
    assert [c.text for c in found.cells] == ["Start Game", "Quit"]
    out = json.loads(found.write({"Quit": "Çık"})[0])
    assert out["MENU_QUIT"] == {"en": "Çık", "fr": "Quitter", "de": "Beenden"}


@pytest.mark.parametrize("encoding, bom", [("utf-8", "\ufeff"), ("utf-16-le", "\ufeff"), ("utf-8", "")])
def test_encoding_bom_and_escapes_are_kept(encoding, bom):
    source = bom + '{"text": "Caf\\u00e9 is open until the evening."}\r\n'
    found = texts("dialog.json", source, encoding)
    data, _n = found.write({found.cells[0].text: "Kafe akşama kadar açık."})
    assert data.decode(encoding) == bom + '{"text": "Kafe ak\\u015fama kadar a\\u00e7\\u0131k."}\r\n', "dosya kaçışlı yazıyordu"


def test_settings_file_without_text_gives_nothing():
    assert texts("config.json", '{"quality": "High", "resolution": "1920x1080", "path": "Assets/Data", "on": true}').cells == []


@pytest.mark.parametrize("broken", ['{"a": "b",}', '// not\n{"a": "b"}', '{"a": "b"'])
def test_unreadable_json_is_reported_not_guessed(broken):
    assert lt.read("strings.json", broken.encode()) is None


def test_csv_language_columns_quotes_and_line_ends():
    source = ('key,en,fr\r\nhello,"Hello, my friend.","Bonjour, mon ami."\r\nsay,"He said ""wait"".",x\r\nend,Quit,Quitter')
    found = texts("ui.csv", source)
    assert [c.text for c in found.cells] == ["Hello, my friend.", 'He said "wait".', "Quit"]
    data, _n = found.write({'He said "wait".': '"Bekle" dedi.', "Quit": "Çık, git"})
    assert data.decode() == ('key,en,fr\r\nhello,"Hello, my friend.","Bonjour, mon ami."\r\nsay,"""Bekle"" dedi.",x\r\n'
                             'end,"Çık, git",Quitter')


def test_csv_without_quotes_never_gains_a_column():
    source = "id;text\n1;The door is locked from the inside.\n2;You need a key to open this door.\n3;Nothing happened here.\n"
    found = texts("events.csv", source)
    assert [c.text for c in found.cells] == ["The door is locked from the inside.", "You need a key to open this door.",
                                             "Nothing happened here."]
    out = found.write({"Nothing happened here.": "Hiçbir şey; olmadı\nburada."})[0].decode()
    assert out.endswith("3;Hiçbir şey olmadı burada.\n"), "oyun satırı ayraçtan bölüyor olabilir"


def test_xml_text_attributes_cdata_and_comments():
    source = ('<?xml version="1.0" encoding="utf-8"?>\n<!-- Do not touch this comment, please. -->\n<dialogs>\n'
              '  <line id="a1" speaker="emma">I can&apos;t see &lt;anything&gt; in here.</line>\n'
              '  <line id="a2" speaker="nathan"><![CDATA[Stay close & hold my hand.]]></line>\n'
              '  <hint text="Press the button to open the door." key="open"/>\n</dialogs>\n')
    found = texts("dialogs.xml", source)
    assert [c.text for c in found.cells] == ["I can't see <anything> in here.", "Stay close & hold my hand.",
                                             "Press the button to open the door."]
    out = found.write({"I can't see <anything> in here.": "Burada <hiçbir şey> göremiyorum & korkuyorum.",
                       "Press the button to open the door.": 'Kapıyı "aç" düğmesine bas.'})[0].decode()
    assert "Burada &lt;hiçbir şey&gt; göremiyorum &amp; korkuyorum.</line>" in out
    assert 'text="Kapıyı &quot;aç&quot; düğmesine bas." key="open"/>' in out and "Do not touch this comment" in out


def test_ink_story_takes_lines_and_choices_but_not_tags_or_compared_words():
    story = {"inkVersion": 21, "root": [[
        "^Hello there, traveller. ", "\n", "#", "^mood happy", "/#",
        "ev", "str", "^Ask about the road.", "/str", "/ev", {"*": "0.c-0", "flg": 20},
        "ev", {"VAR?": "name"}, "str", "^north", "/str", "==", "/ev", {"->": "0.b", "c": True},
        {"c-0": ["\n", "^The road is closed.", "\n", "end", None]}], "done", None], "listDefs": {}}
    found = texts("story.json", json.dumps(story))
    assert found.kind == "ink"
    assert [c.text for c in found.cells] == ["Hello there, traveller.", "Ask about the road.", "The road is closed."]
    out = json.loads(found.write({"Hello there, traveller.": "Merhaba yolcu."})[0])
    assert out["root"][0][0] == "^Merhaba yolcu. ", "başındaki işaret ve sondaki boşluk yerinde kalır"


def test_letters_the_file_encoding_cannot_hold_are_refused():
    found = texts("notes.xml", "<notes><t>The caf\xe9 is closed for the winter.</t></notes>".encode("cp1252"))
    assert found.encoding == "cp1252"
    with pytest.raises(ValueError):
        found.write({found.cells[0].text: "Kafe kış boyunca kapalı."})


def test_source_files_drops_other_languages_only():
    names = ["lang/en.json", "lang/fr.json", "lang/de.json", "items.json", "ui_en.csv", "ui_fr.csv", "it/only.xml"]
    assert lt.source_files(names, "en") == ["lang/en.json", "items.json", "ui_en.csv", "it/only.xml"]


def test_unity_streaming_assets_are_translated_backed_up_and_restored(tmp_path, monkeypatch, fake_ollama):
    game = tmp_path / "Game"
    tsv = _unity_game(game)
    base = tsv.parent
    files = {"quests.json": QUESTS.encode(), "lang/en.xml": b"<ui><t id='a'>Open the old gate.</t></ui>",
             "lang/fr.xml": b"<ui><t id='a'>Ouvrez la porte.</t></ui>", "broken.json": b"{,"}
    for name, data in files.items():
        (base / name).parent.mkdir(exist_ok=True)
        (base / name).write_bytes(data)
    before = {p: p.read_bytes() for p in base.rglob("*") if p.is_file()}
    bridge = _unity_bridge(tmp_path, monkeypatch, fake_ollama)
    monkeypatch.setattr(bridge, "_ask", lambda *a, **k: True)
    bridge._select_game(str(game))
    run_sync(bridge, "analyze")
    names = {f["name"].split("StreamingAssets/")[1]: f["lines"] for f in bridge.translatable_files()}
    assert names == {"quests.json": 4, "lang/en.xml": 1, "lang.tsv": 2}
    run_sync(bridge, "translate")
    quests = json.loads((base / "quests.json").read_bytes())["quests"]
    assert quests[0]["name"] == "TR(Old Bridge)" and quests[0]["id"] == "quest_a" and quests[0]["icon"] == "ui/bridge"
    assert b"<t id='a'>TR(Open the old gate.)</t>" in (base / "lang/en.xml").read_bytes()
    assert (base / "lang/fr.xml").read_bytes() == files["lang/fr.xml"]
    left = bridge._game["analysis"]["untranslated"]
    assert [r["files"] for r in left if r["kind"] == "format"] == [["Game_Data/StreamingAssets/broken.json"]]
    run_sync(bridge, "translate")
    assert b"TR(TR(" not in (base / "quests.json").read_bytes(), "ikinci çeviri çevrilmiş dosyayı kaynak sanmaz"
    bridge._restore_originals(bridge._game)
    assert {p: p.read_bytes() for p in base.rglob("*") if p.is_file()} == before
