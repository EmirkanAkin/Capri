"""Yeni sürüm başka klasördeyken eski çevirinin bulunması ve alınması; değişmeyen satır için istek gitmez."""
import json

import pytest

import gemini_translate
import previous_version as pv
import project_store
from project_store import approved_path_for, cache_path_for, project_glossary_path, read_json, write_json
from test_app import make_bridge, run_sync

OLD = [f"This is the old line number {i} of the story." for i in range(120)]
READY = {line: f"Bu, hikâyenin {i} numaralı eski satırı." for i, line in enumerate(OLD)}
NEW = OLD[:100] + [f"A brand new line {i} was added here." for i in range(30)]


def _game(root, lines):
    data = root / "www" / "data"
    data.mkdir(parents=True)
    (data / "System.json").write_text("{}", encoding="utf-8")
    page = [{"code": code, "parameters": params} for line in lines for code, params in ((101, ["", 0, 0, 2, ""]), (401, [line]))]
    (data / "Map001.json").write_text(json.dumps({"events": [None, {"pages": [{"list": page}]}]}), encoding="utf-8")
    (data / "MapInfos.json").write_text("[]", encoding="utf-8")
    return root


@pytest.fixture
def games(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch, model="gemini")
    old, new = _game(tmp_path / "Demo v1", OLD), _game(tmp_path / "Demo v2", NEW)
    bridge._select_game(str(old))
    path = cache_path_for(old, "rpgmaker", "gemini", "tr")
    write_json(path, READY)
    write_json(approved_path_for(path), {OLD[0]: READY[OLD[0]]})
    bridge.project_glossary_save([["Moon Gate", "Ay Kapısı"]], "siz", "Notlar", None, [{"name": "Elena", "gender": "f", "note": ""}])
    return bridge, old, new


def _fake_gemini(monkeypatch, sent):

    def fake(missing, cache, cache_path, key, **kw):
        sent.extend(missing)
        cache.update({m: f"TR {m}" for m in missing})
        write_json(cache_path, dict(cache))

    monkeypatch.setattr(gemini_translate, "translate_with_gemini", fake)
    monkeypatch.setattr(gemini_translate, "load_gemini_api_key", lambda: "k")


def test_analysis_offers_the_old_translation_and_only_new_lines_are_sent(games, monkeypatch):
    bridge, old, new = games
    bridge._select_game(str(new))
    run_sync(bridge, "analyze")
    advice = [a for a in bridge._game["analysis"]["advice"] if a.get("action") == "adopt-previous"]
    assert len(advice) == 1 and "100" in advice[0]["text"]
    bridge.project_glossary_save([], "sen")                # karakter taramasının yazdığı boş sözlük, eskisini ezmemeli
    run_sync(bridge, "adopt_previous")
    assert not [a for a in bridge._game["analysis"]["advice"] if a.get("action") == "adopt-previous"]
    assert bridge._game["analysis"]["estimate"]["pending"] == 30
    path = cache_path_for(new, "rpgmaker", "gemini", "tr")
    assert read_json(approved_path_for(path), {}) == {OLD[0]: READY[OLD[0]]}
    pg = read_json(project_glossary_path(new), {})
    assert pg["terms"] == {"Moon Gate": "Ay Kapısı"} and pg["address"] == "siz" and "Elena" in pg["people"]
    sent = []
    _fake_gemini(monkeypatch, sent)
    run_sync(bridge, "translate")
    assert sorted(sent) == sorted(NEW[100:]), "değişmeyen satırlar için istek gitmez"
    assert len(read_json(cache_path_for(old, "rpgmaker", "gemini", "tr"), {})) == 120, "eski sürümün belleği değişmez"


@pytest.mark.parametrize("answer, expected", [(True, 30), (False, 130)])
def test_starting_the_translation_asks_once(games, monkeypatch, answer, expected):
    bridge, _old, new = games
    bridge._select_game(str(new))
    run_sync(bridge, "analyze")
    asked, sent = [], []
    monkeypatch.setattr(bridge, "_ask", lambda title, text, timeout=300, default=False: asked.append((title, default)) or answer)
    _fake_gemini(monkeypatch, sent)
    run_sync(bridge, "translate")
    assert [a for a in asked if "Önceki sürüm" in a[0]] == [("Önceki sürümün çevirisi bulundu", True)]
    assert len(sent) == expected
    if not answer:
        assert bridge._find_previous(bridge._game) is None, "reddedilen sürüm yeniden önerilmez"


def test_queue_takes_the_old_translation_without_asking(games, monkeypatch):
    bridge, _old, new = games
    bridge._select_game(str(new))
    run_sync(bridge, "analyze")
    bridge._queue_running = True
    monkeypatch.setattr(bridge, "_ask", lambda *a, **k: pytest.fail("toplu çeviride sorulmaz"))
    assert bridge._offer_previous(bridge._game)


def test_other_games_languages_and_engines_are_not_offered(games):
    bridge, old, new = games
    find = lambda lines, engine="rpgmaker", target="tr": pv.find(lines, new, engine, target, bridge._library.list())   # noqa: E731
    assert find(NEW).title and find(NEW).best == "gemini"
    assert find(NEW, target="de") is None and find(NEW, engine="unity") is None
    assert find([f"Completely different sentence {i}." for i in range(200)]) is None
    assert find(OLD[:45]) is None, "az sayıda ortak satır yeterli değil"
    assert find(OLD[:60] + [f"Another game's own sentence {i}." for i in range(400)]) is not None, "eski sürümün yarısı içinde"
    menus = ["Save", "Load", "New Game", "Options"] * 40
    assert find(menus) is None, "menü metinleri oyunu tanıtmaz"


def test_missing_model_uses_the_fullest_memory_and_own_lines_win(games):
    _bridge, old, new = games
    own = cache_path_for(new, "rpgmaker", "openai", "tr")
    write_json(own, {OLD[1]: "Benim çevirim"})
    found = pv.find(NEW, new, "rpgmaker", "tr")
    assert pv.adopt(found, new, "rpgmaker", "tr", "openai") == 120
    cache = json.loads(own.read_text(encoding="utf-8"))
    assert cache[OLD[1]] == "Benim çevirim" and cache[OLD[2]] == READY[OLD[2]]
    assert project_store.cache_path_for(new, "rpgmaker", "gemini", "tr").exists()
