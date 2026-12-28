"""Hedef dil İngilizce: Japonca, Rusça… oyunlar İngilizceye çevrilir; zaten İngilizce olan oyuna dokunulmaz."""
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading

import pytest

import app_modern
import languages
import providers
import test_resume
from test_app import make_bridge, run_sync

GAMES = test_resume.GAMES


@pytest.fixture
def english_ollama():
    """Her satıra gerçek İngilizce bir cümle döndüren yerel model (etiketler korunur)."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self._send({"models": [{"name": "qwen2.5:7b"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            ask, _gap, rest = body["messages"][-1]["content"].partition("\n\n")
            if len(body["messages"]) == 1:                     # TranslateGemma biçimi: tek mesaj, satırlar düz metin
                answer = "\n".join(_english(line) for line in rest.lstrip("\n").split("\n"))
            else:
                answer = json.dumps({k: _english(v) for k, v in json.loads(rest).items()}, ensure_ascii=False)
            self._send({"message": {"content": answer}})

        def _send(self, data):
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", seen
    server.shutdown()


def _english(text):
    tags = "".join(re.findall(r"\\[A-Za-z]+\[[^\]]*\]|\[[^\]]*\]|\{[^}]*\}|<[^>]*>|%\d", text))
    return f"This is what we have to do now{tags}"


def _bridge(tmp_path, monkeypatch, host, **settings):
    bridge = make_bridge(tmp_path, monkeypatch, model="ollama", target="en", **settings)
    monkeypatch.setattr(bridge, "_ask", lambda *a, **k: True)
    monkeypatch.setattr(app_modern.prov, "load_provider_config", lambda: providers.ProviderConfig(ollama_host=host))
    return bridge


def _japanese(root):
    test_resume._kirikiri(root)


@pytest.mark.parametrize("engine", list(GAMES))
def test_every_engine_translates_into_english(tmp_path, monkeypatch, english_ollama, engine):
    """Kaynak elle seçilir: örnek oyunların çoğunun metni İngilizcedir; burada motorun yazdığı denenir."""
    host, seen = english_ollama
    root = tmp_path / "Game"
    GAMES[engine](root)
    before = test_resume._files(root)
    bridge = _bridge(tmp_path, monkeypatch, host, source="ja")
    bridge._select_game(str(root))
    run_sync(bridge, "analyze")
    run_sync(bridge, "translate")
    assert bridge._library.get(str(root))["status"] == "translated", bridge._ui.events[-5:]
    assert test_resume._files(root) != before
    asked = " ".join(m["content"] for m in seen[-1]["messages"])
    assert "English" in asked and "Japanese" in asked


def test_japanese_game_is_recognised_and_can_be_translated_again(tmp_path, monkeypatch, english_ollama):
    host, _seen = english_ollama
    root = tmp_path / "Game"
    _japanese(root)
    bridge = _bridge(tmp_path, monkeypatch, host, backup=False)
    bridge._select_game(str(root))
    run_sync(bridge, "analyze")
    assert bridge._game["analysis"]["source_lang"] == "ja"
    run_sync(bridge, "translate")
    assert bridge._library.get(str(root))["source_lang"] == "ja"
    bridge._game = None
    bridge._select_game(str(root))
    run_sync(bridge, "analyze")
    assert bridge._game["analysis"]["source_lang"] == "ja", "dosyalarda artık İngilizce çeviri var; kaynak dil hatırlanır"
    run_sync(bridge, "translate")
    assert bridge._library.get(str(root))["status"] == "translated"


@pytest.mark.parametrize("engine", ["mv", "tyrano", "renpy"])
def test_english_game_is_left_alone(tmp_path, monkeypatch, english_ollama, engine):
    host, seen = english_ollama
    root = tmp_path / "Game"
    if engine == "renpy":
        (root / "game").mkdir(parents=True)
        (root / "Game.exe").write_bytes(b"MZ")
        (root / "game" / "script.rpy").write_text("label start:\n" + "".join(
            f'    "You have to go there and find what the {n} of them left for you."\n' for n in ("first", "second", "third")),
            encoding="utf-8")
    elif engine == "tyrano":
        (root / "data" / "scenario").mkdir(parents=True)
        (root / "Game.exe").write_bytes(b"MZ")
        (root / "tyrano").mkdir()
        (root / "data" / "scenario" / "first.ks").write_text(
            "*start\nYou have to go there and find what they left for you.[p]\nIt is all here, and we know that.[p]\n", encoding="utf-8")
    else:
        GAMES[engine](root)
    before = test_resume._files(root)
    bridge = _bridge(tmp_path, monkeypatch, host)
    bridge._select_game(str(root))
    run_sync(bridge, "analyze")
    assert bridge._game["analysis"]["source_lang"] == "en"
    assert any("zaten hedef dilde" in a["text"] for a in bridge._game["analysis"]["advice"])
    run_sync(bridge, "translate")
    assert test_resume._files(root) == before and not seen
    assert "zaten hedef dilde" in json.dumps(bridge._ui.events, ensure_ascii=False)


def test_renpy_games_own_english_is_never_overwritten(tmp_path, monkeypatch, english_ollama):
    from engine_renpy import analyze_game, enable_turkish, own_english
    host, seen = english_ollama
    root = tmp_path / "Game"
    (root / "game" / "tl" / "english").mkdir(parents=True)
    (root / "Game.exe").write_bytes(b"MZ")
    (root / "game" / "script.rpy").write_text(
        "label start:\n" + "".join(f'    "Привет, как твои дела сегодня, друг номер {n}?"\n' for n in range(5)), encoding="utf-8")
    (root / "game" / "tl" / "english" / "script.rpy").write_text(
        'translate english start_1:\n    # "Привет"\n    "Hello there, and how are you?"\n', encoding="utf-8")
    before = test_resume._files(root)
    bridge = _bridge(tmp_path, monkeypatch, host)
    bridge._select_game(str(root))
    run_sync(bridge, "analyze")
    assert bridge._game["analysis"]["source_lang"] == "ru", "İngilizceye çevirirken kaynak oyunun asıl dilidir"
    run_sync(bridge, "translate")
    assert "kendi İngilizce çevirisi var" in json.dumps(bridge._ui.events, ensure_ascii=False)
    assert test_resume._files(root) == before and not seen
    # Capri'nin kendi tl/English klasörü oyunun İngilizcesi sayılmaz
    info = analyze_game(root, lambda s: None, language="English")
    assert own_english(info)
    enable_turkish(info, True, lambda s: None)
    assert not own_english(info)
    assert 'Language(None)' in info.support_file.read_text(encoding="utf-8"), "diğer düğme oyunun asıl dilini açar"


def test_language_detection_with_english_as_target():
    english = ["You have to go there and find what they left for you.", "It is all here, and we know that."] * 4
    assert languages.spoken("en", english, "en", "ja") == "en", "motorun varsayılan dili sanılmaz"
    assert languages.spoken("auto", ["こんにちは。", "ありがとう"], "en") == "ja"
    assert "en" in dict((c, l) for l, c in languages.get_all_target_languages())


def test_choosing_english_as_target_frees_the_source(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch)
    assert bridge.update_settings({"target": "en"})["source"] == "auto"
    assert bridge.update_settings({"target": "de"})["source"] == "auto"
