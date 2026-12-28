"""Yarı fiyatlı (toplu) istek: gönderme, bekleme, sonucu alma, iptal. Sağlayıcılar yerel sahte sunucudur."""
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

import gemini_translate
import half_price
import providers
import translation_plan
from engine_common import TranslationCancelled
from half_price import Waiting
from user_errors import UserError

LINES = [f"Line number {n} is here." for n in range(95)]
CFG = SimpleNamespace(gemini_keys=["g-old", "g-key"], openai_key="o-key", anthropic_key="a-key", gemini_model="auto", openai_model="",
                      anthropic_model="")


def _texts(body):
    """İstek gövdesindeki numaralı satırlar (üç sağlayıcının gövdesinde de kullanıcı mesajının sonundadır)."""
    user = body["contents"][0]["parts"][0]["text"] if "contents" in body else body["messages"][-1]["content"]
    return json.loads(user[user.rindex("\n") + 1:])


class Fake:
    """Üç sağlayıcının toplu istek uçları."""

    def __init__(self):
        self.ready, self.refuse, self.drop = False, 0, set()
        self.jobs, self.files, self.seen, self.cancelled = {}, {}, [], []

    def answer(self, body):
        return json.dumps({k: "Çeviri: " + v for k, v in _texts(body).items() if v not in self.drop}, ensure_ascii=False)

    def handle(self, method, path, headers, raw):
        self.seen.append((method, path, headers))
        if self.refuse:
            return self.refuse, {"error": {"message": "FAILED_PRECONDITION: billing"}}
        if path.endswith(":batchGenerateContent"):
            rows = json.loads(raw)["batch"]["input_config"]["requests"]["requests"]
            self.jobs["batches/1"] = [(r["metadata"]["key"], r["request"]) for r in rows]
            return 200, {"name": "batches/1", "metadata": {"state": "JOB_STATE_PENDING"}}
        if path.endswith("batches/1"):
            if not self.ready:
                return 200, {"name": "batches/1", "metadata": {"state": "JOB_STATE_RUNNING", "batchStats": {"successfulRequestCount": "1"}}}
            rows = [{"metadata": {"key": k}, "response": {"candidates": [{"content": {"parts": [{"text": self.answer(b)}]}}]}}
                    for k, b in self.jobs["batches/1"]]
            return 200, {"done": True, "metadata": {"state": "JOB_STATE_SUCCEEDED"}, "response": {"inlinedResponses": {"inlinedResponses": rows}}}
        if path.endswith("cancel"):
            self.cancelled.append(path)
            return 200, {}
        if path == "/v1/files":
            self.files["in"] = re.search(rb"\r\n\r\n(\{.*?)\r\n--", raw, re.S).group(1).decode("utf-8")
            return 200, {"id": "file-in"}
        if path == "/v1/batches" and method == "POST":
            assert json.loads(raw) == {"input_file_id": "file-in", "endpoint": "/v1/chat/completions", "completion_window": "24h"}
            self.jobs["o"] = [json.loads(line) for line in self.files["in"].splitlines()]
            return 200, {"id": "o1", "status": "validating"}
        if path == "/v1/batches/o1":
            return 200, {"status": "completed" if self.ready else "in_progress", "output_file_id": "file-out" if self.ready else None,
                         "request_counts": {"total": 3, "completed": 3 if self.ready else 1, "failed": 0}}
        if path == "/v1/files/file-out/content":
            return 200, "\n".join(json.dumps({"custom_id": r["custom_id"], "response": {"status_code": 200, "body": {
                "choices": [{"message": {"content": self.answer(r["body"])}}]}}}, ensure_ascii=False) for r in reversed(self.jobs["o"]))
        if path == "/v1/messages/batches":
            self.jobs["a"] = json.loads(raw)["requests"]
            return 200, {"id": "a1", "processing_status": "in_progress"}
        if path == "/v1/messages/batches/a1":
            return 200, {"processing_status": "ended" if self.ready else "in_progress",
                         "request_counts": {"processing": 2, "succeeded": 1, "errored": 0}}
        if path == "/v1/messages/batches/a1/results":
            return 200, "\n".join(json.dumps({"custom_id": r["custom_id"], "result": {"type": "succeeded", "message": {
                "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": self.answer(r["params"])}]}}},
                ensure_ascii=False) for r in self.jobs["a"])
        return 404, {"error": path}


@pytest.fixture
def fake(monkeypatch):
    state = Fake()

    class Handler(BaseHTTPRequestHandler):
        def _go(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            code, data = state.handle(self.command, self.path, dict(self.headers), raw)
            out = (data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)
        do_GET = do_POST = _go

        def log_message(self, *_a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setattr(half_price, "GEMINI", base + "/v1beta/")
    monkeypatch.setattr(half_price, "OPENAI", base + "/v1/")
    monkeypatch.setattr(half_price, "ANTHROPIC", base + "/v1/messages/batches")
    yield state
    translation_plan.end()
    server.shutdown()
    server.server_close()


def _run(provider, cache, path, lines=LINES):
    payload = {"gemini": providers.gemini_payload, "openai": providers.openai_payload, "anthropic": providers.claude_payload}[provider]
    import batch_request
    return half_price.run(provider, lines, cache, path, CFG, lambda items, model: payload(model, "SYS", batch_request.ask(items)),
                          providers.placeholders_valid, "tr", lambda _m: None)


@pytest.mark.parametrize("provider", half_price.PROVIDERS)
def test_send_wait_collect(provider, fake, tmp_path):
    path, cache = tmp_path / f"game_{provider}.json", {}
    translation_plan.begin(half_price=True)
    with pytest.raises(Waiting) as sent:
        _run(provider, cache, path)
    assert sent.value.sent and (sent.value.lines, sent.value.total) == (95, 3), "95 satır, 40'arlık üç istek"
    assert not path.exists() and not cache, "yanıt gelmeden hiçbir şey yazılmaz"
    saved = half_price.job_path(path).read_text(encoding="utf-8")
    assert not any(key in saved for key in ("g-old", "g-key", "o-key", "a-key")), "anahtar iş dosyasına yazılmaz"

    translation_plan.begin()                                 # Capri kapatılıp açıldı: yalnızca iş dosyası kaldı
    with pytest.raises(Waiting) as waiting:
        _run(provider, cache, path)
    assert not waiting.value.sent and waiting.value.done == 1

    fake.ready, fake.drop = True, {LINES[50]}
    assert _run(provider, cache, path) == [LINES[50]], "yalnızca gelmeyen satır normal yoldan istenir"
    assert cache[LINES[0]] == "Çeviri: " + LINES[0] and cache[LINES[94]].endswith("94 is here.")
    assert json.loads(path.read_text(encoding="utf-8")) == cache and half_price.load(path) is None
    assert _run(provider, cache, path, ["New"]) == ["New"], "iş bitti: sonraki çeviri normaldir"


def test_plain_translation_never_sends_a_batch(fake, tmp_path):
    translation_plan.begin()
    assert _run("openai", {}, tmp_path / "g.json") == LINES and not fake.seen
    translation_plan.begin(half_price=True)
    assert half_price.run("deepl", LINES, {}, tmp_path / "g.json", CFG, None, None) == LINES, "desteklemeyen sağlayıcı"


def test_refused_batch_says_why_and_leaves_no_job(fake, tmp_path):
    fake.refuse = 400
    translation_plan.begin(half_price=True)
    with pytest.raises(UserError, match="faturalandırması açık"):
        _run("gemini", {}, tmp_path / "g.json")
    assert half_price.load(tmp_path / "g.json") is None


def test_missing_answers_are_not_bought_at_full_price_without_asking(fake, tmp_path):
    path, asked, cache = tmp_path / "g.json", [], {}
    translation_plan.begin(half_price=True)
    with pytest.raises(Waiting):
        _run("anthropic", cache, path)
    fake.ready, fake.drop = True, set(LINES[:60])
    translation_plan.begin(accept_rest=lambda n: asked.append(n) or False)
    with pytest.raises(TranslationCancelled):
        _run("anthropic", cache, path)
    assert asked == [60] and len(json.loads(path.read_text(encoding="utf-8"))) == 35, "gelen satırlar saklandı"
    assert half_price.load(path) is None


def test_broken_answers_are_left_to_the_normal_path(fake, tmp_path):
    path, cache = tmp_path / "g.json", {}
    lines = ["Hello {name}!", "It is a long quiet night tonight."]
    translation_plan.begin(half_price=True)
    with pytest.raises(Waiting):
        _run("gemini", cache, path, lines)
    fake.ready = True
    fake.answer = lambda body: json.dumps({"1": "Selam!", "2": "It is a long quiet night tonight."})
    assert _run("gemini", cache, path, lines) == lines and not cache, "etiketi eksik ve İngilizce kalan satır alınmaz"


def test_cancel_and_changed_key(fake, tmp_path):
    path = tmp_path / "g.json"
    translation_plan.begin(half_price=True)
    with pytest.raises(Waiting):
        _run("gemini", {}, path)
    swapped = SimpleNamespace(**{**vars(CFG), "gemini_keys": ["g-key", "g-old"]})
    assert half_price.progress(path, swapped) == (False, 1) and fake.seen[-1][2]["x-goog-api-key"] == "g-old", "işi gönderen anahtar"
    from user_errors import UserError
    with pytest.raises(UserError):
        half_price.progress(path, SimpleNamespace(**{**vars(CFG), "gemini_keys": ["other"]}))
    half_price.cancel(path, CFG)
    assert fake.cancelled == ["/v1beta/batches/1:cancel"] and half_price.load(path) is None


def test_gemini_translation_goes_through_the_job(fake, tmp_path, monkeypatch):
    """Uçtan uca: gerçek Gemini yolu isteği gönderir; sonuç gelince normal istek hiç gitmez."""
    import engine_renpy
    monkeypatch.setattr(providers, "load_provider_config", lambda: CFG)
    monkeypatch.setattr(gemini_translate, "load_gemini_api_keys", lambda: CFG.gemini_keys)
    path, cache = tmp_path / "g.json", {}
    translation_plan.begin(half_price=True)
    with pytest.raises(Waiting):
        gemini_translate.translate_with_gemini(LINES, cache, path, "g-old", log=lambda _m: None)
    fake.ready = True
    monkeypatch.setattr(gemini_translate.urllib.request, "urlopen", lambda *a, **k: pytest.fail("normal istek gitti"))
    translation_plan.begin()
    gemini_translate.translate_with_gemini(LINES, cache, path, "g-old", log=lambda _m: None)
    assert len(cache) == 95


# ── Uygulama ─────────────────────────────────────────────────────────────────
@pytest.fixture
def bridge(fake, tmp_path, monkeypatch):
    import app_modern
    from test_app import make_bridge, make_rpgmaker_game
    b = make_bridge(tmp_path, monkeypatch, model="openai")
    monkeypatch.setattr(app_modern.prov, "load_provider_config", lambda: providers.ProviderConfig(openai_key="o-key", anthropic_key="a-key"))
    monkeypatch.setattr(providers, "_openai_text", lambda *a, **k: pytest.fail("normal fiyatlı istek gitti"))
    b.asked = []
    monkeypatch.setattr(b, "_ask", lambda title, text, *a, **k: b.asked.append((title, text)) or True)
    b._select_game(str(make_rpgmaker_game(tmp_path / "game")))
    return b


def _map(tmp_path):
    return (tmp_path / "game" / "www" / "data" / "Map001.json").read_text(encoding="utf-8")


def test_app_sends_waits_and_writes_the_game_when_the_answer_is_there(bridge, fake, tmp_path, monkeypatch):
    from test_app import run_sync
    run_sync(bridge, "analyze")
    before, cost = _map(tmp_path), bridge._estimate(bridge._game)["cost"]
    assert cost["half_usd"] == pytest.approx(cost["usd"] / 2)
    run_sync(bridge, "translate", 0, None, True)
    assert bridge.asked[0][0] == "Yarı fiyatına çeviri" and "24 saatte" in bridge.asked[0][1], "önce fiyat gösterilir"
    item = bridge._library.get(bridge._game["root"])
    assert item["status"] == "paused" and item["half_price"]["lines"] > 0 and not item["half_price"]["ready"]
    assert _map(tmp_path) == before, "yanıt gelmeden oyuna dokunulmaz"

    bridge._check_half_jobs()
    assert not bridge._library.get(bridge._game["root"])["half_price"]["ready"]
    fake.ready = True
    told = []
    monkeypatch.setattr(bridge, "_notify", lambda title, *a, **k: told.append(title))
    bridge._check_half_jobs()
    bridge._check_half_jobs()
    assert told == ["Yarı fiyatlı çeviri hazır"], "bir kez haber verir"

    bridge.asked.clear()
    run_sync(bridge, "translate")
    item = bridge._library.get(bridge._game["root"])
    assert item["status"] == "translated" and not item["half_price"] and not bridge.asked, "ücreti ödendi: yeniden sorulmaz"
    assert "Çeviri: " in _map(tmp_path)


def test_other_engine_cannot_pay_twice_and_cancel_frees_the_game(bridge, fake):
    from test_app import run_sync
    run_sync(bridge, "analyze")
    run_sync(bridge, "translate", 0, None, True)
    bridge._settings["model"] = "anthropic"
    from user_errors import UserError
    with pytest.raises(UserError, match="iki kez"):
        bridge._half_ready_to_run(bridge._game)
    run_sync(bridge, "cancel_half_price")
    assert fake.cancelled == ["/v1/batches/o1/cancel"]
    assert not bridge._library.get(bridge._game["root"])["half_price"] and not bridge._half_ready_to_run(bridge._game)


def test_half_price_needs_approval_and_a_supported_engine(bridge, fake, monkeypatch):
    from test_app import run_sync
    run_sync(bridge, "analyze")
    monkeypatch.setattr(bridge, "_ask", lambda *a, **k: False)
    run_sync(bridge, "translate", 0, None, True)
    assert not fake.seen, "onaysız istek gitmez"
    from user_errors import UserError
    with pytest.raises(UserError, match="desteklemiyor"):
        bridge._confirm_half({"cost": None, "pending": 5})
