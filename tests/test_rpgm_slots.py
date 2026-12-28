"""RPG Maker MV / MZ: okuma ve yazma aynı metin yerlerini kullanır; eklenti parametre türleri (select / combo / struct /
@command) okunur; eski sürümlerin metin olmayan yerlere yazdığı çeviriler geri alınır."""
import json
from pathlib import Path

import rpgm_plugin_meta as pm
from engine_rpgmaker import extract_texts_mv_mz, note_translations, write_translations_mv_mz

PLUGIN = """/*:
 * @param triggerButton
 * @text Button name
 * @type combo[]
 * @option 右クリック
 * @option shift
 *
 * @param mode
 * @type select
 * @option Fade in
 * @value fade
 * @option None
 * @value none
 *
 * @param helpText
 * @type multiline_string
 *
 * @param windowLabel
 * @type string
 *
 * @param entries
 * @type struct<Entry>[]
 *
 * @command ShowNote
 * @arg kind
 * @type select
 * @option Warning
 * @arg body
 * @type multiline_string
 */
/*~struct~Entry:
 * @param title
 * @type string
 * @param icon
 * @type icon
 */
(function () {
  const p = PluginManager.parameters('Hide');
  const kind = 'Open the gate';
  if (p.windowLabel === 'Status mode') { return; }
  switch (p.triggerButton) { case '右クリック': break; }
})();
"""


def _game(tmp_path: Path, params: dict) -> Path:
    root = tmp_path / "game"
    (root / "js" / "plugins").mkdir(parents=True)
    (root / "data").mkdir()
    (root / "js" / "plugins" / "Hide.js").write_text(PLUGIN, encoding="utf-8")
    entry = {"name": "Hide", "status": True, "description": "", "parameters": params}
    (root / "js" / "plugins.js").write_text("var $plugins =\n[\n" + json.dumps(entry, ensure_ascii=False) + "\n];\n",
                                            encoding="utf-8")
    cmd = lambda code, params, indent=0: {"code": code, "indent": indent, "parameters": params}  # noqa: E731
    events = [None, {"id": 1, "name": "Emma", "note": "", "pages": [{"list": [
        cmd(101, ["", 0, 0, 2, "Emma"]), cmd(401, ["Good morning, master."]),
        cmd(357, ["Hide", "ShowNote", "", {"kind": "Warning", "body": "The bridge is closed tonight."}]),
        cmd(320, [1, "Hero"]), cmd(0, [])]}]}]
    (root / "data" / "Map001.json").write_text(json.dumps({"displayName": "Old Mansion", "events": events}),
                                               encoding="utf-8")
    (root / "data" / "MapInfos.json").write_text(json.dumps([None, {"id": 1, "name": "Mansion"}]), encoding="utf-8")
    (root / "data" / "Npc.json").write_text(json.dumps([None, {"id": 1, "name": "Emma"}]), encoding="utf-8")
    (root / "data" / "Actors.json").write_text(json.dumps([None, {"id": 1, "name": "Hero", "note": "<x>"}]),
                                               encoding="utf-8")
    return root / "data"


PARAMS = {"triggerButton": '["右クリック","shift"]', "mode": "fade", "helpText": "Press the button to hide the window.",
          "windowLabel": "Status mode",
          "entries": json.dumps([json.dumps({"title": "Main quest", "icon": "12"})])}


def test_plugin_header_types_are_parsed():
    meta = pm.parse(PLUGIN)
    assert meta.params["triggerButton"].type == "combo[]" and "右クリック" in meta.params["triggerButton"].options
    assert meta.params["mode"].options == {"Fade in", "fade", "None", "none"}
    assert meta.params["entries"].element().struct == "Entry"
    assert meta.structs["Entry"]["icon"].base == "icon"
    assert meta.commands["ShowNote"]["kind"].base == "select"


def test_only_text_locations_are_read(tmp_path):
    data = _game(tmp_path, PARAMS)
    found = {t.original for t in extract_texts_mv_mz(data, log=lambda m: None)}
    assert {"Good morning, master.", "Old Mansion", "Emma", "Hero", "The bridge is closed tonight.",
            "Press the button to hide the window.", "Main quest"} <= found
    assert not found & {"右クリック", "shift", "fade", "Warning", "Status mode", "Mansion", "12"}, \
        "seçenek, kodda karşılaştırılan değer, editör adı ve simge kimliği metin değildir"


def test_write_touches_only_read_locations(tmp_path):
    data = _game(tmp_path, PARAMS)
    tr = {"Emma": "Emma'cık", "Good morning, master.": "Günaydın efendim.", "Mansion": "Konak",
          "Old Mansion": "Eski Konak", "Warning": "Uyarı", "The bridge is closed tonight.": "Köprü bu gece kapalı.",
          "右クリック": "Sağ Tık", "Status mode": "Durum modu", "Main quest": "Ana görev"}
    write_translations_mv_mz(data, tr, log=lambda m: None)
    game = json.loads((data / "Map001.json").read_text(encoding="utf-8"))
    assert game["events"][1]["name"] == "Emma", "olay adı eklentilerin anahtarıdır"
    page = game["events"][1]["pages"][0]["list"]
    assert page[0]["parameters"][4] == "Emma'cık" and page[1]["parameters"][0] == "Günaydın efendim."
    assert page[2]["parameters"][3] == {"kind": "Warning", "body": "Köprü bu gece kapalı."}
    assert game["displayName"] == "Eski Konak"
    assert json.loads((data / "MapInfos.json").read_text(encoding="utf-8"))[1]["name"] == "Mansion"
    assert json.loads((data / "Npc.json").read_text(encoding="utf-8"))[1]["name"] == "Emma"
    plugins = (data.parent / "js" / "plugins.js").read_text(encoding="utf-8")
    assert "右クリック" in plugins and "Sağ Tık" not in plugins and "Durum modu" not in plugins
    assert "Ana görev" in plugins


def test_earlier_wrong_writes_are_reverted(tmp_path):
    broken = dict(PARAMS, triggerButton='["Sağ Tık","shift"]')
    data = _game(tmp_path, broken)
    npc = data / "Npc.json"
    npc.write_text(json.dumps([None, {"id": 1, "name": "Emma'cık"}]), encoding="utf-8")
    game = json.loads((data / "Map001.json").read_text(encoding="utf-8"))
    game["events"][1]["name"] = "Emma'cık"
    (data / "Map001.json").write_text(json.dumps(game), encoding="utf-8")
    write_translations_mv_mz(data, {"右クリック": "Sağ Tık", "Emma": "Emma'cık"}, log=lambda m: None)
    assert json.loads(npc.read_text(encoding="utf-8"))[1]["name"] == "Emma"
    game = json.loads((data / "Map001.json").read_text(encoding="utf-8"))
    assert game["events"][1]["name"] == "Emma"
    assert game["events"][1]["pages"][0]["list"][0]["parameters"][4] == "Emma'cık", "ad kutusu metindir"
    assert '["右クリック","shift"]' in (data.parent / "js" / "plugins.js").read_text(encoding="utf-8").replace('\\"', '"')


def test_long_translation_gets_extra_message_page(tmp_path):
    data = _game(tmp_path, PARAMS)
    game = json.loads((data / "Map001.json").read_text(encoding="utf-8"))
    page = game["events"][1]["pages"][0]["list"]
    lines = [f"Line {i} is short enough for the window." for i in range(40)]
    page[1:2] = [{"code": 401, "indent": 0, "parameters": [ln]} for ln in lines[:3]]
    game["events"][1]["pages"].append({"list": [{"code": 401, "indent": 0, "parameters": [ln]} for ln in lines]})
    (data / "Map001.json").write_text(json.dumps(game), encoding="utf-8")
    long = "Bu satırın çevirisi pencereye sığmayacak kadar uzun ve bölünmesi gerekiyor."
    write_translations_mv_mz(data, {lines[0]: long, lines[1]: long}, log=lambda m: None)
    page = json.loads((data / "Map001.json").read_text(encoding="utf-8"))["events"][1]["pages"][0]["list"]
    codes = [c["code"] for c in page]
    assert codes.count(101) == 2, "dört satırı aşan mesaj yeni bir sayfayla sürer"
    assert page[codes.index(101, 1)]["parameters"][:4] == page[0]["parameters"][:4], "yeni sayfa aynı yüz ve konumla"
    texts = [c["parameters"][0] for c in page if c["code"] == 401]
    assert " ".join(texts[:-1]).split()[:5] == long.split()[:5] and texts[-1] == lines[2]
    import text_fit
    assert all(text_fit.rpgm_width(t) <= max(text_fit.rpgm_width(x) for x in lines) for t in texts)


WINDOWS = """/*:
 * @command Show
 * @arg text:json
 * @type note
 * @arg caption
 * @type multiline_string
 * @arg style:struct
 * @type struct<Style>
 * @arg onOpen:func
 * @type note
 */
/*~struct~Style:
 * @param Help Text:json
 * @type note
 */
"""


def _windows(tmp_path: Path, args: list) -> Path:
    data = _game(tmp_path, {})
    for path in data.glob("*.json"):
        path.unlink()
    (data.parent / "js" / "plugins" / "Windows.js").write_text(WINDOWS, encoding="utf-8")
    entry = {"name": "Windows", "status": True, "description": "", "parameters": {}}
    (data.parent / "js" / "plugins.js").write_text("var $plugins =\n[\n" + json.dumps(entry) + "\n];\n", encoding="utf-8")
    commands = [{"code": 357, "indent": 0, "parameters": ["Windows", "Show", "", a]} for a in args]
    events = [None, {"id": 1, "name": "", "list": commands + [{"code": 657, "indent": 0, "parameters": ["Text = Hello there, friend."]}]}]
    (data / "CommonEvents.json").write_text(json.dumps(events, ensure_ascii=False), encoding="utf-8")
    return data


def _shown(data: Path) -> list:
    return [c["parameters"][3] for c in json.loads((data / "CommonEvents.json").read_text(encoding="utf-8"))[1]["list"] if c["code"] == 357]


def test_text_stored_as_quoted_json_stays_valid(tmp_path):
    """RPG Maker MZ `note` türü yazıyı tırnaklı JSON olarak saklar, eklenti JSON.parse ile okur. Yazı paketinden çıkarılıp
    çevrilir, aynı biçimde geri konur: modelin satır sonu, tırnağı ya da ters bölüsü oyunu "SyntaxError" ile durdurmaz."""
    line, help_text = "\\C[14]Let's go back to \\C[0]my room,\nplease.", 'The "old" key opens the gate.'
    data = _windows(tmp_path, [{"text:json": json.dumps(line), "caption": '"Welcome home" she said.',
                                "style:struct": json.dumps({"Help Text:json": json.dumps(help_text)}),
                                "onOpen:func": json.dumps("// Declare Constants\nconst id = arguments[0];\nreturn id;")}])
    before = _shown(data)[0]
    assert {t.original for t in extract_texts_mv_mz(data, log=lambda m: None)} == {line, help_text, '"Welcome home" she said.'}
    tr = {line: '\\C[14]Odama \\C[0]"hemen"\ndönelim.\t', help_text: 'Kapıyı "eski"\nanahtar açar.', '"Welcome home" she said.': '"Hoş geldin" dedi.'}
    write_translations_mv_mz(data, tr, log=lambda m: None)
    now = _shown(data)[0]
    assert json.loads(now["text:json"]) == tr[line] and now["caption"] == '"Hoş geldin" dedi.'
    assert json.loads(json.loads(now["style:struct"])["Help Text:json"]) == tr[help_text]
    assert now["onOpen:func"] == before["onOpen:func"]


def test_a_valid_json_value_never_becomes_invalid(tmp_path):
    data = _windows(tmp_path, [{"caption": '"Welcome home, my friend."'}])
    write_translations_mv_mz(data, {'"Welcome home, my friend."': '"Eve hoş\ngeldin."'}, log=lambda m: None)
    assert _shown(data)[0]["caption"] == '"Welcome home, my friend."'


def test_dialogue_that_mentions_code_words_is_still_dialogue(tmp_path):
    talk = ["Is this...\nokay?", "In return...\nyou can help me.", "Good morning!\nYou're the new\nvolunteer, right?",
            "Y-Yeah...", "Um... Emma-san?", "Doing something like this."]
    code = ["return this.value", "const a = new Window_Base(rect);", "$gameVariables.value(3)", "\\V[8]", "a == b ? 1 : 2"]
    data = _windows(tmp_path, [{"text:json": json.dumps(t)} for t in talk + code])
    assert {t.original for t in extract_texts_mv_mz(data, log=lambda m: None)} == set(talk)


def test_old_quoted_translations_are_reused(tmp_path):
    quoted = {t: json.dumps(t) for t in ("\\C[2]Go home.\nNow!", "\\C[2]Stay here.", "Wait for me.")}
    a, b, c = quoted
    cache = {quoted[a]: '"\\C[2]Eve git.\nHemen!"', quoted[b]: '"Burada kal."', quoted[c]: quoted[c]}
    assert note_translations(list(quoted), cache) == {a: "\\C[2]Eve git.\nHemen!"}, "kodu kaybolan ve çevrilmemiş olan alınmaz"


def test_coverage_reads_plugin_text_and_skips_the_editor_summary(tmp_path):
    import rpgm_coverage
    data = _windows(tmp_path, [{"text:json": json.dumps("The bridge is closed tonight.")}])
    assert rpgm_coverage.coverage(data)[0] == 1
    write_translations_mv_mz(data, {"The bridge is closed tonight.": "Köprü bu gece kapalı."}, log=lambda m: None)
    assert rpgm_coverage.coverage(data)[0] == 0
