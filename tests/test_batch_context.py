"""Modele giden paket: numaralı satırlar, yanıtın eşlenmesi ve pakete eklenen bağlam."""
import json

import pytest

import batch_request as br
from batch_request import BatchContext


def test_request_numbers_the_lines_and_the_answer_is_matched_by_number():
    assert json.loads(br.ask(["Hi", "Bye"]).split("\n", 1)[1]) == {"1": "Hi", "2": "Bye"}
    assert br.answers('{"1": "Selam", "2": "Hoşça kal"}', 2) == ["Selam", "Hoşça kal"]
    assert br.answers('{"2": "Hoşça kal", "1": "Selam"}', 2) == ["Selam", "Hoşça kal"], "sıra değil numara geçerli"
    assert br.answers('{"1": "Selam", "3": "Üç"}', 3) == ["Selam", "", "Üç"], "atlanan satır öbürlerini kaydırmaz"


@pytest.mark.parametrize("raw, expected", [
    ('```json\n{"1": "a", "2": "b"}\n```', ["a", "b"]),
    ('Here you go: {"1": "a", "2": "b"} Enjoy!', ["a", "b"]),
    ('{"translations": {"1": "a", "2": "b"}}', ["a", "b"]),
    ('{"translations": ["a", "b"]}', ["a", "b"]),
    ('["a", "b"]', ["a", "b"]),
    ('["a"]', None),                              # sayısı tutmayan liste: hangi satırın eksik olduğu bilinemez
    ('{"1": "a", "2": "b yar', ["a", ""]),        # yarıda kesilen yanıttaki sağlam satır kullanılır
    ('{"1": a dedi.", "2": "b"}', ["a dedi.", "b"]),                 # model açılış tırnağını unutmuş
    ('{\n "1": Ona \\"dur\\" dedim.",\n "2": b"\n}', ['Ona "dur" dedim.', "b"]),
    ('{"1": null, "2": b"}', ["", "b"]),
    ('{"0": "a", "1": "b"}', None),               # sıfırdan numaralanmış: kaymış olur
    ("çeviremem", None), ("", None),
])
def test_answers_survive_wrapping_and_never_shift(raw, expected):
    assert br.answers(raw, 2) == expected


ORDER = ["The gate opens.", "Who are you?", "Elena, run!", "Moon Gate", "It is too late.", "Good night."]


def _brief(**extra):
    return BatchContext({"Moon Gate": "Ay Kapısı", "Dragon": "Ejderha"}, {"Elena": {"gender": "f", "note": "kraliçe"},
                        "Marcus": {"gender": "m", "note": ""}}, {"Who are you?": "Marcus"}, {"Moon Gate": "map"}, ORDER, **extra)


def test_note_has_only_what_this_batch_needs():
    note = _brief().note(["Who are you?", "Elena, run!", "Moon Gate"])
    assert "Moon Gate → Ay Kapısı" in note and "Dragon" not in note
    assert "Elena: kadın; kraliçe" in note and "Marcus: erkek" in note, "konuşan ve adı geçen karakterler"
    assert "1: Marcus" in note and "3: yer adı" in note
    assert '"The gate opens."' in note and '"It is too late."' in note, "paketten önceki ve sonraki satır"
    assert BatchContext().note(["Hello."]) == "" and _brief().note([]) == ""


def test_neighbours_carry_their_translation_and_batch_lines_are_not_repeated():
    note = _brief(known={"The gate opens.": "Kapı açılıyor."}).note(["Who are you?", "It is too late."])
    assert '"The gate opens." → "Kapı açılıyor."' in note
    assert "2. satırdan önce" in note, "paketin oyunda koptuğu yer"
    around = note.split("Oyunda çevresinde geçen satırlar")[1]
    assert "Who are you?" not in around


def test_note_language_and_optional_parts():
    english = _brief().note(["Who are you?"], "de")
    assert "Who says the line" in english and "male" in english and "Oyun" not in english
    plain = _brief().note(["Who are you?", "Moon Gate"], numbers=False, lines=False)
    assert "Ay Kapısı" in plain and "1: Marcus" not in plain and "The gate opens" not in plain


def test_context_stays_small_with_a_huge_glossary():
    terms = {f"Term{i:04d}": "Karşılık" * 5 for i in range(3000)}
    people = {f"Kişi{i:04d}": {"gender": "f", "note": "n" * 160} for i in range(500)}
    items = [" ".join([*terms, *people])[i:i + 400] for i in range(0, 40000, 400)]
    order = [x for item in items for x in (f"{'uzun ' * 60}{item[:20]}", item)]
    note = BatchContext(terms, people, {}, {}, order).note(items)
    assert 1000 < len(note) < br.TERM_CHARS + br.PEOPLE_CHARS + br.LINE_CHARS + 600


def test_terms_in_languages_without_spaces_are_found():
    assert "勇者 → Kahraman" in BatchContext({"勇者": "Kahraman"}).note(["伝説の勇者が来た"])


class _Text:
    def __init__(self, original, context):
        self.original, self.context = original, context


def test_places_are_dropped_when_the_same_text_appears_in_two_places():
    texts = [_Text("Sword", "items_name"), _Text("Fire", "skills_name"), _Text("Fire", "map_name"), _Text("Yes", "choice"),
             _Text("Odd", "bilinmeyen")]
    assert br.places_of(texts) == {"Sword": "item", "Yes": "choice"}
