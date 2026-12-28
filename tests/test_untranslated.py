"""Çevrilemeyen içeriğin listesi ve resimlerdeki yazılar."""
import io
from types import SimpleNamespace

import pytest
from PIL import Image

import image_text
import untranslated


@pytest.fixture(autouse=True)
def clean():
    untranslated.begin()
    yield
    untranslated.begin()


def test_notes_are_unique_ordered_and_cleared():
    untranslated.note(untranslated.FORMAT, "a\\b.psb")
    untranslated.note(untranslated.FORMAT, "c.scn")
    untranslated.note(untranslated.FORMAT, "a/b.psb")
    assert untranslated.noted() == {"format": ["a/b.psb", "c.scn"]}
    untranslated.begin()
    assert untranslated.noted() == {}


def test_survey_knows_files_by_signature(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "BepInEx").mkdir()
    (tmp_path / "data" / "story.db").write_bytes(b"SQLite format 3\0" + bytes(100))
    (tmp_path / "BepInEx" / "x.db").write_bytes(b"SQLite format 3\0" + bytes(100))
    (tmp_path / "data" / "table.xlsx").write_bytes(b"PK" + bytes(100))
    (tmp_path / "data" / "notes.txt").write_bytes(b"plain text" * 20)
    assert untranslated.survey(tmp_path) == ["data/story.db", "data/table.xlsx"]


def test_rows_and_gap_replacement():
    images = image_text.ImageTexts(12, [("img/title.png", "PRESS START")])
    rows = untranslated.rows({"encrypted": ["a.gde"], "format": [f"f{i}.bin" for i in range(60)]}, images)
    assert [r["kind"] for r in rows] == ["encrypted", "format", "images"]
    assert rows[1]["count"] == 60 and len(rows[1]["files"]) == untranslated.MAX_LISTED
    assert rows[2]["files"] == ["img/title.png: PRESS START"] and "12 resmin 1 tanesinde" in rows[2]["text"]
    left = [SimpleNamespace(where="level3", count=25, samples=["Hello there."])]
    more = untranslated.with_gap(rows, 25, left)
    assert more[0]["kind"] == "gap" and more[0]["files"] == ["level3 (25)"]
    assert untranslated.with_gap(more, 3, left) == rows, "birkaç cümle kalmışsa satır kalkar"
    assert untranslated.rows({}, image_text.ImageTexts(9, [])) == []


def _image(path, size=(200, 80)):
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (90, 90, 90)).save(path, "PNG")


def test_image_survey_looks_at_likely_pictures_and_ignores_noise(tmp_path):
    _image(tmp_path / "img" / "title.png")
    _image(tmp_path / "img" / "scene.png", (300, 90))
    _image(tmp_path / "img" / "tiny.png", (20, 10))
    _image(tmp_path / "img" / "characters" / "hero.png")
    # RPG Maker'ın karıştırdığı resim: 16 bayt başlık + ilk 16 baytı karışık PNG
    _image(tmp_path / "plain.png", (240, 80))
    plain = (tmp_path / "plain.png").read_bytes()
    (tmp_path / "plain.png").unlink()
    (tmp_path / "img" / "menu.rpgmvp").write_bytes(b"RPGMV" + bytes(11) + bytes(16) + plain[16:])
    first = Image.open(io.BytesIO(plain)).convert("RGBA").tobytes()

    def read(image, lang):                                   # birkaç resim aynı anda okunur: sıraya değil resme bakılır
        return "Press any key to start" if image.tobytes() == first else "|l' .-"
    found = image_text.survey(tmp_path, "en", read=read)
    assert found.checked == 3 and len(found.found) == 1
    assert found.found[0] == ("img/menu.rpgmvp", "Press any key to start"), "adı yazı söyleyen resimlere önce bakılır"


def test_image_survey_without_ocr_says_nothing(tmp_path):
    _image(tmp_path / "title.png")

    def broken(image, lang):
        raise RuntimeError("dil paketi yok")
    assert image_text.survey(tmp_path, "en", read=broken) == image_text.ImageTexts()
