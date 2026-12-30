"""Onay sorusunun ömrü: süre dolunca ya da "Durdur"a basılınca bekleme biter ve arayüzdeki pencere de kapanır."""
import threading
import time

import pytest

import app_modern
from engine_common import TranslationCancelled
from test_app import make_bridge


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch)
    bridge.events = []
    monkeypatch.setattr(bridge._ui, "emit", lambda name, data=None: bridge.events.append((name, data)))
    return bridge


def _of(bridge, name):
    return [data for event, data in bridge.events if event == name]


def _wait(condition):
    for _ in range(200):
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError("beklenen olmadı")


def test_unanswered_question_closes_its_window_and_says_so(bridge):
    assert bridge._ask("Yedeği geri yükle", "Devam edilsin mi?", timeout=0.01) is False
    assert _of(bridge, "confirm_close") == [{"id": _of(bridge, "confirm")[0]["id"]}]
    assert not bridge._confirms
    note = _of(bridge, "notify")[0]
    assert "Yedeği geri yükle" in note["text"] and "Vazgeç" in note["text"]


def test_default_yes_is_told_as_yes(bridge):
    assert bridge._ask("Önceki sürümün çevirisi bulundu", "Kullanılsın mı?", timeout=0.01, default=True) is True
    assert "Onayla" in _of(bridge, "notify")[0]["text"]


def test_queue_questions_do_not_fill_the_notification_center(bridge, monkeypatch):
    monkeypatch.setattr(app_modern, "QUEUE_ASK_TIMEOUT", 0.01)
    bridge._queue_running = True
    assert bridge._ask("Ek araç kurulacak", "?") is False
    assert _of(bridge, "confirm_close") and not _of(bridge, "notify"), "not zaten sıradaki oyunun yanında yazar"


@pytest.mark.parametrize("answer", [True, False])
def test_answer_is_used_and_window_closes(bridge, answer):
    got = []
    worker = threading.Thread(target=lambda: got.append(bridge._ask("Başlık", "Metin", timeout=10, default=not answer)))
    worker.start()
    _wait(lambda: _of(bridge, "confirm"))
    bridge.answer_confirm(_of(bridge, "confirm")[0]["id"], answer)
    worker.join(5)
    assert got == [answer] and _of(bridge, "confirm_close") and not _of(bridge, "notify")


def test_stop_ends_a_waiting_question(bridge):
    after = []

    def task():
        bridge._ask("Yedeği geri yükle", "Devam edilsin mi?", timeout=30)
        after.append("sürdü")

    assert bridge._run_task("Yedeği geri yükleme", task)
    _wait(lambda: _of(bridge, "confirm"))
    started = time.monotonic()
    assert bridge.cancel()
    _wait(lambda: not bridge._busy)
    assert time.monotonic() - started < 5, "Durdur 5 dakikalık beklemeyi keser"
    assert after == [] and _of(bridge, "confirm_close")
    note = _of(bridge, "notify")[-1]
    assert note["title"] == "Yedeği geri yükleme durduruldu"
    assert "çeviriler kaydedildi" not in note["text"], "çeviri sürmüyorken kaydedilen çeviriden söz edilmez"


def test_question_is_not_opened_after_stop(bridge):
    bridge._cancel.set()
    with pytest.raises(TranslationCancelled):
        bridge._ask("Başlık", "Metin", timeout=30)
    assert not _of(bridge, "confirm") and not bridge._confirms
