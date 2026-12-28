"""
RPG Maker 2000 / 2003: LCF dosyalarını okuma, yeniden kurma, pencereye göre satır düzeni ve kod sayfası.
Biçim EasyRPG'nin beş deneme oyunuyla (162 dosya) karşılaştırıldı; yazılan dosyaların EasyRPG Player'da açıldığı ve
Türkçe harflerin doğru göründüğü elle doğrulandı. Burada küçük bir oyun testin içinde üretilir.
"""
import pytest

import app_modern
import engine_rpgm2k as rm
import lcf_formats as lcf
import providers
import text_fit
import untranslated
from lcf_formats import ber
from test_app import fake_ollama, make_bridge, run_sync  # noqa: F401 — fake_ollama bir fixture


def chunk(number, data):
    return ber(number) + ber(len(data)) + data


def records(*items):
    return ber(len(items)) + b"".join(ber(i + 1) + b"".join(fields) + b"\0" for i, fields in enumerate(items))


def cmd(code, text=b"", *params, indent=0):
    return ber(code) + ber(indent) + ber(len(text)) + text + ber(len(params)) + b"".join(map(ber, params))


def page(size_field, commands):
    data = b"".join(commands) + cmd(0)
    return [chunk(size_field, ber(len(data))), chunk(size_field + 1, data)]


def lcf_file(name, *chunks):
    return ber(len(name)) + name.encode() + b"".join(chunks) + b"\0"


STORY = [cmd(10130, b"face1"), cmd(10110, b"Emma:"), cmd(20110, b"We should leave before"), cmd(20110, b"the guards come back."),
         cmd(10130), cmd(10110, b"Do you want to come with me?"), cmd(10140, b"Yes/No thanks", 0),
         cmd(20140, b"Yes", 0), cmd(10110, b"\\c[2]Great!\\c[0] Follow me then.", indent=1), cmd(20140, b"No thanks", 1),
         cmd(20141), cmd(12410, b"Do not translate this comment."), cmd(12010, b"Alex", 5, 1), cmd(10610, b"Hero", 1)]


def game(root, texts=lambda b: b, system=b"", file_name=b"chars", extra_map=b""):
    root.mkdir()
    database = lcf_file(
        "LcfDataBase",
        chunk(0x0B, records([chunk(1, texts(b"Alex")), chunk(2, texts(b"Soldier")), chunk(3, file_name), chunk(0x33, b"\x01\x02")],
                            [chunk(1, texts(b"Emma"))])),
        chunk(0x0C, records([chunk(1, texts(b"Fire Storm")), chunk(2, texts(b"Burns every enemy on the field.")),
                             chunk(3, texts(b"%S casts a spell!"))])),
        chunk(0x0F, records([chunk(1, b"Troop"), chunk(0x0B, records(page(0x0B, [cmd(10110, texts(b"The dragon roars!"))])))])),
        chunk(0x15, chunk(0x16, texts(b" took %V damage!")) + chunk(0x72, texts(b"New Game")) + chunk(0x80, b"Lv") + b"\0"),
        chunk(0x16, chunk(0x0A, system) + b"\0" if system else b"\0"))
    (root / "RPG_RT.ldb").write_bytes(database)
    (root / "RPG_RT.ini").write_bytes(b"[RPG_RT]\r\nGameTitle=Lost Tale\r\nFullPackageFlag=1\r\n")
    (root / "RPG_RT.exe").write_bytes(b"MZ")
    lines = [cmd(10110, extra_map)] if extra_map else []
    (root / "Map0001.lmu").write_bytes(lcf_file(
        "LcfMapUnit", chunk(1, b"\x01"), chunk(0x51, records([chunk(1, b"EV0001"), chunk(5, records(page(0x33, STORY + lines)))]))))
    return root


def commands_of(path):
    found = []
    lcf.rewrite(path.read_bytes(), lambda _c, _r: None, lambda commands: found.extend(commands))
    return [(c.code, c.text) for c in found if c.code]


def test_unchanged_files_are_rebuilt_byte_for_byte(tmp_path):
    root = game(tmp_path / "g")
    for name in ("RPG_RT.ldb", "Map0001.lmu"):
        data = (root / name).read_bytes()
        assert lcf.rewrite(data, lambda _c, raw: bytes(raw), list) == data


def test_reads_dialogue_choices_and_database(tmp_path):
    info = rm.detect_rpgm2k(game(tmp_path / "g"))
    found = [(t.context, t.original) for t in rm.extract_texts(info)]
    assert info.encoding == "cp1252" and rm.game_title(info) == "Lost Tale"
    assert ("name", "Emma") in found and ("dialogue", "We should leave before\nthe guards come back.") in found
    assert ("dialogue", "\\c[2]Great!\\c[0] Follow me then.") in found and ("choice", "No thanks") in found
    assert ("ui", "took %V damage!") in found and ("battle", "%S casts a spell!") in found
    originals = {t for _c, t in found}
    assert not {"Alex", "Lv", "chars", "face1", "EV0001", "Troop", "Do not translate this comment."} & originals, \
        "koşulda aranan ad, kısaltma, dosya ve olay adları alınmaz"
    assert next(t.speaker for t in rm.extract_texts(info) if t.original.startswith("We should")) == "Emma"


def test_writes_pages_choices_and_encoding(tmp_path):
    root = game(tmp_path / "g")
    info = rm.detect_rpgm2k(root)
    long = "Muhafızlar geri dönmeden önce buradan ayrılmalıyız, yoksa ikimizi de şu karanlık zindana kapatırlar ve bir daha " \
           "gün ışığı göremeyiz; çabuk ol, eşyalarını topla."
    new = {"We should leave before\nthe guards come back.": long, "Yes": "Evet", "No thanks": "Hayır, sağ ol",
           "took %V damage!": "%V hasar aldı!", "Alex": "Aleks", "Do you want to come with me?": "Benimle gelir misin?",
           "Burns every enemy on the field.": "Alandaki düşmanların hepsini aynı anda cayır cayır yakıp kül eder."}
    written, lossy = rm.write_translations(info, new, "tr", log=lambda m: None)
    assert (written, lossy) == (6, 0)
    commands = commands_of(root / "Map0001.lmu")
    shown = [(code, raw.decode("cp1254")) for code, raw in commands if code in (10110, 20110)]
    first = [i for i, (code, _t) in enumerate(shown) if code == 10110]
    assert shown[0] == (10110, "Emma:") and first[1] == 4, "dört satırlık pencere dolunca yeni mesaj açılır"
    assert " ".join(t for _c, t in shown[1:first[2]]) == long
    assert max(text_fit.rpgm2k_width(t) for _c, t in shown[:first[2]]) <= rm.FACE_LINE, "yüz resmi varken satır dardır"
    assert (10140, "Evet/Hayır, sağ ol".encode("cp1254")) in commands and (20140, "Hayır, sağ ol".encode("cp1254")) in commands
    assert (12410, b"Do not translate this comment.") in commands and (12010, b"Alex") in commands
    assert " %V hasar aldı!".encode("cp1254") in (root / "RPG_RT.ldb").read_bytes(), "baştaki boşluk kalır"
    assert b"Aleks" not in (root / "RPG_RT.ldb").read_bytes()
    assert info.overlong == {"Burns every enemy on the field.": 50}
    assert (root / "RPG_RT.ini").read_bytes().endswith(b"FullPackageFlag=1\r\n[EasyRPG]\r\nEncoding=1254\r\n")
    again = rm.detect_rpgm2k(root)
    assert "Benimle gelir misin?" in {t.original for t in rm.extract_texts(again)} and again.encoding == "cp1254"


def test_japanese_game_keeps_its_code_page(tmp_path):
    line = "この橋は壊れているので、泳いで渡るしかありません。"
    root = game(tmp_path / "g", texts=lambda b: "魔法の剣と盾".encode("cp932"), file_name="主人公".encode("cp932"),
                extra_map=line.encode("cp932"))
    info = rm.detect_rpgm2k(root)
    assert line in {t.original for t in rm.extract_texts(info)} and info.encoding == "cp932"
    assert rm.simplifies(info, "tr") and not rm.simplifies(info, "en")
    written, lossy = rm.write_translations(info, {line: "Köprü yıkılmış, yüzerek geçeceğiz."}, "tr", log=lambda m: None)
    assert (written, lossy) == (1, 1)
    assert (10110, b"Kopru yikilmis, yuzerek gececegiz.") in commands_of(root / "Map0001.lmu")
    assert "主人公".encode("cp932") in (root / "RPG_RT.ldb").read_bytes() and b"EasyRPG" not in (root / "RPG_RT.ini").read_bytes()


def test_2003_leftover_battle_messages_are_ignored(tmp_path):
    root = game(tmp_path / "g", system=ber(2003))
    info = rm.detect_rpgm2k(root)
    assert "%S casts a spell!" not in {t.original for t in rm.extract_texts(info)}


@pytest.mark.parametrize("text, code", [("Où est passé le vieux château ?", "cp1252"), ("Где находится старый замок?", "cp1251"),
                                        ("오래된 성은 어디에 있습니까?", "cp949"), ("古い城はどこにありますか？", "cp932")])
def test_code_page_is_guessed_from_bytes(text, code):
    assert rm.guess_encoding([text.encode(code)] * 3) == code


def test_locked_database_and_broken_map(tmp_path):
    root = game(tmp_path / "g")
    (root / "Map0002.lmu").write_bytes((root / "Map0001.lmu").read_bytes()[:-20])
    untranslated.begin()
    assert rm.extract_texts(rm.detect_rpgm2k(root), log=lambda m: None)
    assert untranslated.noted() == {"format": ["Map0002.lmu"]}
    (root / "RPG_RT.ldb").write_bytes(b"\x99" * 40)
    assert rm.detect_rpgm2k(root).encrypted
    untranslated.begin()


def test_bridge_translates_and_restores(tmp_path, monkeypatch, fake_ollama):
    root = game(tmp_path / "g")
    before = {p.name: p.read_bytes() for p in root.iterdir()}
    bridge = make_bridge(tmp_path, monkeypatch, model="ollama")
    monkeypatch.setattr(bridge, "_ask", lambda *a, **k: True)
    monkeypatch.setattr(app_modern.prov, "load_provider_config", lambda: providers.ProviderConfig(ollama_host=fake_ollama))
    item = bridge._select_game(str(root))
    assert item["engine"] == "rpgm2k" and item["title"] == "Lost Tale"
    run_sync(bridge, "analyze")
    assert bridge._game["analysis"]["lines"] > 8
    run_sync(bridge, "translate")
    assert (20140, b"TR(No thanks)") in commands_of(root / "Map0001.lmu")
    assert bridge._library.get(str(root))["status"] == "translated"
    run_sync(bridge, "translate")
    assert (20140, b"TR(No thanks)") in commands_of(root / "Map0001.lmu"), "ikinci çeviri çevrilmiş dosyayı kaynak sanmaz"
    bridge._restore_originals(bridge._game)
    assert {n: (root / n).read_bytes() for n in before} == before
