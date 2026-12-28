"""
Godot kaynakları (.tres, .res, .dtl) ve paketteki veri dosyaları. tests/data/godot4_data.pck Capri'nin kendi deneme
projesinden gerçek Godot 4.7.2 ile dışa aktarıldı; yamalı hâlini aynı motorun doğru okuduğu elle doğrulandı.
"""
import json
import shutil
import struct
from pathlib import Path

import pytest

import engine_godot as eg
import godot_formats as gf
import godot_resources as gres
import untranslated

PACK = Path(__file__).parent / "data" / "godot4_data.pck"

TRES = '''[gd_resource type="Resource" script_class="DialogueResource" load_steps=2 format=3]

[ext_resource type="Script" path="res://x.gd" id="1_a"]

[resource]
script = ExtResource("1_a")
lines = {
"2": {
&"character": "Nathan",
"tags": PackedStringArray("happy"),
"text": "Hello {{name}}, how are \\"you\\"?",
"translation_key": "Hello {{name}}, how are \\"you\\"?"
}
}
note = "Two
lines [b]here[/b]"
'''

DTL = '''[background arg="res://x.png" fade="1.0"]
join Emma (happy) center
Emma (sad): Hello there\\: friend.\\
\tHow are you?
"Old Man": Come here.
# comment
You enter the {place} room.
- Go left
\tset {x} = 2
\t\\leave me alone, please
- Go right | [if {x} > 1] [else="hide"]
\tjump other/
if {x} == 1:
\t[b]Bold[/b] words are here.
else:
\tdo Game.foo("a")
'''


def _res():
    pck = gf.read_pck(PACK)
    return pck.read(next(n for n in pck.entries if n.endswith("quest.res")))


def test_tres_strings_have_channels_and_exact_places():
    found = gres.read("a.tres", TRES.encode())
    assert [(t.channel, t.text) for t in found.texts] == [
        ("lines/character", "Nathan"), ("lines/tags", "happy"), ("lines/text", 'Hello {{name}}, how are "you"?'),
        ("lines/translation_key", 'Hello {{name}}, how are "you"?'), ("note", "Two\nlines [b]here[/b]")]
    assert found.write({}) == TRES.encode()
    out = found.write({2: 'Selam "{{name}}"', 4: "İki\nsatır"}).decode()
    assert '"text": "Selam \\"{{name}}\\"",' in out and 'note = "İki\nsatır"' in out
    assert [t.text for t in gres.read("a.tres", out.encode()).texts][2] == 'Selam "{{name}}"'


def test_dialogic_timeline_lines_choices_and_events():
    found = gres.read("a.dtl", DTL.encode())
    assert [(t.channel, t.text) for t in found.texts] == [
        ("text", "Hello there: friend.\nHow are you?"), ("text", "Come here."), ("text", "You enter the {place} room."),
        ("choice", "Go left"), ("text", "leave me alone, please"), ("choice", "Go right"),
        ("text", "[b]Bold[/b] words are here.")]
    assert found.write({}) == DTL.encode()
    out = found.write({0: "Merhaba: dostum.\nNasılsın?", 2: "- {place} odası", 4: "beni rahat bırak", 5: "Sağa | git"}).decode()
    assert "Emma (sad): Merhaba\\: dostum.\\\n\tNasılsın?\n" in out, "devam satırı kendi girintisini korur"
    assert "\n\\- {place} odası\n" in out, "olaya benzeyen konuşma ayrılır"
    assert "\n\t\\beni rahat bırak\n- Sağa / git | [if {x} > 1]" in out
    again = gres.read("a.dtl", out.encode())
    assert [t.channel for t in again.texts] == [t.channel for t in found.texts]


def test_binary_resource_roundtrip_and_longer_strings():
    data = _res()
    found = gres.read("quest.res", data)
    assert found.write({}) == data
    new = {i: "Çok daha uzun bir karşılık: " + t.text * 3 for i, t in enumerate(found.texts) if t.channel == "description"}
    assert len(new) == 2
    out = found.write(new)
    again = gres.read("quest.res", out)
    assert [t.text for t in again.texts] == [new.get(i, t.text) for i, t in enumerate(found.texts)]
    assert gf.resource_type(out) == "Resource"


def test_compressed_resource_is_read():
    import zstandard
    data, block = _res(), 4096
    chunks = [data[i:i + block] for i in range(0, len(data) // block * block + 1, block)]
    packed = [zstandard.ZstdCompressor().compress(c) for c in chunks]
    blob = b"RSCC" + struct.pack("<3I", 2, block, len(data)) + struct.pack(f"<{len(packed)}I", *map(len, packed)) \
        + b"".join(packed) + b"RSCC"
    assert gres.decompress(blob) == data
    assert [t.text for t in gres.read("a.res", blob).texts] == [t.text for t in gres.read("a.res", data).texts]


def test_broken_resource_is_an_error_not_a_crash():
    with pytest.raises(gf.GodotFormatError):
        gres.read("a.res", _res()[:200])


def _game(tmp_path, extra=None):
    root = tmp_path / "Demo"
    root.mkdir()
    if extra:
        demo = gf.read_pck(PACK)
        gf.write_pck(root / "Demo.pck", {**{n: demo.read(n) for n in demo.entries}, **extra}, demo.engine, version=demo.version)
    else:
        shutil.copy(PACK, root / "Demo.pck")
    (root / "Demo.exe").write_bytes(b"MZ" + bytes(100))
    return root


def test_patch_carries_translated_data_files(tmp_path):
    root = _game(tmp_path)
    info = eg.detect_godot(root)
    units = {u.original: u for u in eg.extract_texts(info, log=lambda m: None)}
    assert units["Find the old man near the river and talk to him."].kind == "res"
    assert units["Press the jump button twice to jump higher."].kind == "loose"
    assert units["Second Quest"].kind == "ui", "kısa ad kaynakta değil, ekrana gelirken çevrilir"
    assert not {"icon_quest_a", "tip_a", "dialogue"} & set(units), "kodlar metin sayılmaz"
    wanted = {"Find the old man near the river and talk to him.": "Nehrin kıyısındaki yaşlı adamı bul ve onunla konuş.",
              "Press the jump button twice to jump higher.": "Daha yükseğe zıplamak için iki kez zıpla.",
              "Go left": "Sola git", "Second Quest": "İkinci Görev"}
    assert eg.write_translations(info, wanted, log=lambda m: None) == 4
    patch = gf.read_pck(root / eg.PATCH_NAME)
    res = gres.read("quest.res", patch.read(next(n for n in patch.entries if n.endswith("quest.res"))))
    assert wanted["Find the old man near the river and talk to him."] in [t.text for t in res.texts]
    assert json.loads(patch.read("data.json"))["tips"][0] == {"id": "tip_a", "text": "Daha yükseğe zıplamak için iki kez zıpla."}
    assert "- Sola git\n- Go right" in patch.read("story.dtl").decode()
    assert json.loads(patch.read(eg.MESSAGES_PATH)) == {"Second Quest": "İkinci Görev"}


def test_unreadable_and_encrypted_files_are_listed(tmp_path):
    untranslated.begin()
    root = _game(tmp_path, {"data/broken.json": b"{\"a\": ", "secret.gde": b"GDEC" + bytes(60)})
    eg.extract_texts(eg.detect_godot(root), log=lambda m: None)
    assert untranslated.noted() == {"format": ["data/broken.json"], "encrypted": ["secret.gde"]}
    untranslated.begin()
