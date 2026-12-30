"""
Bulut modelleri tablosu ve ortak istek kuralları: kapanan modelin yenilenmesi, modele uygun ayarlar, hata türleri,
"şu kadar bekle" yanıtı ve beklemekle düzelmeyen hatada çevirinin durması. Ağ yerine yerel sahte sunucu kullanılır.
"""
import json
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import gemini_translate
import app_modern
import cloud_models as cm
import cloud_providers as cp
import cloud_request as cr
import providers
import secrets_store
import translation_check
import user_errors
from engine_common import TranslationCancelled
from progress import estimate_cost
from test_app import make_bridge

TODAY = date(2026, 12, 27)


# ── Model tablosu ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("provider, model, today, expected", [
    ("openai", "gpt-4o-mini", TODAY, "gpt-4o-mini"),                        # henüz açık: kullanıcının seçimi kalır
    ("openai", "gpt-4o-mini", date(2027, 1, 14), "gpt-6-luna"),
    ("openai", "gpt-4o-mini-2024-07-18", date(2027, 1, 14), "gpt-6-luna"),  # tarih ekli ad
    ("openai", "", TODAY, "gpt-6-luna"),
    ("openai", "ozel-model", TODAY, "ozel-model"),
    ("anthropic", "claude-3-5-haiku-latest", TODAY, "claude-haiku-5-5"),
    ("anthropic", "claude-3-5-haiku-20241022", TODAY, "claude-haiku-5-5"),
    ("anthropic", "claude-haiku-4-5", TODAY, "claude-haiku-4-5"),
    ("deepseek", "deepseek-chat", TODAY, "deepseek-flash"),
    ("gemini", "gemini-3.1-flash-lite", date(2027, 5, 6), "gemini-3.1-flash-lite"),
    ("gemini", "gemini-3.1-flash-lite", date(2027, 5, 7), "gemini-3.5-flash-lite"),
    ("mistral", "", TODAY, ""),
])
def test_closed_models_are_renewed(provider, model, today, expected):
    assert cm.current(provider, model, today) == expected


def test_replacements_are_open_priced_and_not_dearer():
    for provider, models in cm.CLOSING.items():
        for old, (_day, new) in models.items():
            if not new:
                continue
            assert new not in models and cm.price(provider, new), f"{old} → {new}"
            before, after = cm.price(provider, old), cm.price(provider, new)
            assert provider == "gemini" or not before or (after[0] <= before[0] and after[1] <= before[1]), \
                f"{new}, {old} modelinden pahalı"          # Gemini'de "lite" ailesinin açık tek modeli kalıyor (ücretsiz kotası var)
    assert all(cm.price(p, m) and m not in cm.CLOSING.get(p, {}) for p, m in cm.DEFAULTS.items())


def test_gemini_order_moves_on_by_itself_when_the_best_model_closes(monkeypatch):
    monkeypatch.setattr(providers, "gemini_models", lambda key="": ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite"])
    monkeypatch.setattr(providers, "_GEMINI_LAST_GOOD", [])
    monkeypatch.setattr(providers, "gemini_removed", lambda: {})
    auto = providers.ProviderConfig()
    assert providers.selected_model(auto, "gemini") == providers.gemini_model_order()[0] == "gemini-3.1-flash-lite"
    monkeypatch.setattr(cm, "closed", lambda provider, model, today=None: model == "gemini-3.1-flash-lite")
    assert providers.selected_model(auto, "gemini") == "gemini-3.5-flash-lite"
    order = gemini_translate.fast_gemini_models(providers.gemini_model_order())
    assert "gemini-3.1-flash-lite" not in order and order[0] == "gemini-3.5-flash-lite", "kapanan modele istek gitmez"


def test_closing_note_appears_only_near_the_end():
    assert cm.closing_note("openai", "gpt-4o-mini", today=date(2026, 12, 1)) == ""
    assert "14.01.2027" in cm.closing_note("openai", "gpt-4o-mini", today=TODAY)
    assert cm.closing_note("openai", "gpt-6-luna", today=TODAY) == ""
    assert cm.closing_note("deepseek", "deepseek-flash", "deepseek-chat", TODAY) == \
        "deepseek-chat kapatıldı; yerine deepseek-flash kullanılıyor."


def test_each_model_gets_only_the_settings_it_accepts():
    assert cm.openai_options("gpt-4o-mini", 50) == {"temperature": 0.2, "max_tokens": 50}
    assert cm.openai_options("gpt-6-luna", 50) == {"reasoning_effort": "none", "max_completion_tokens": 50}
    assert cm.openai_options("gpt-6.1-terra") == {"reasoning_effort": "low"}
    assert cm.claude_options("claude-haiku-4-5") == cm.claude_options("claude-sonnet-4-6") == {"temperature": 0.2}
    for model in ("claude-haiku-5-5", "claude-opus-4-7", "claude-sonnet-5", "yeni-model"):
        assert cm.claude_options(model) == {"output_config": {"effort": "low"}}


def test_saved_closed_model_is_renewed_without_touching_the_file(tmp_path, monkeypatch):
    path = tmp_path / "providers.json"
    text = json.dumps({"active_provider": "deepseek", "anthropic_model": "claude-3-5-haiku-20241022",
                       "extra": {"deepseek": {"model": "deepseek-chat"}}})
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(providers, "CONFIG_FILE", path)
    monkeypatch.setattr(providers, "GEMINI_LEGACY_FILE", tmp_path / "yok.txt")
    monkeypatch.setattr(secrets_store, "PREFIX", "CapriTest/")          # kullanıcının gerçek anahtarları okunmaz
    cfg = providers.load_provider_config()
    assert cfg.anthropic_model == "claude-haiku-5-5" and providers.selected_model(cfg, "deepseek") == "deepseek-flash"
    assert providers.model_note(cfg, "anthropic") == "claude-3-5-haiku-20241022 kapatıldı; yerine claude-haiku-5-5 kullanılıyor."
    assert "deepseek-chat" in providers.model_note(cfg, "deepseek") and providers.model_note(cfg, "gemini") == ""
    assert json.loads(path.read_text(encoding="utf-8"))["extra"]["deepseek"]["model"] == "deepseek-chat"


def test_cost_covers_deepseek_and_says_gemini_can_be_free():
    assert estimate_cost("deepseek", "deepseek-flash", 1_000_000)["usd"] == pytest.approx(0.75, abs=0.02)
    assert estimate_cost("gemini", "gemini-2.5-flash-lite", 1_000_000)["text"].startswith("ücretsiz kotada 0 $, ücretli anahtarda yaklaşık 0,")
    assert estimate_cost("mistral", "bilinmeyen", 1_000_000) is None and estimate_cost("local", "", 1_000_000) is None


# ── Sahte sunucu ─────────────────────────────────────────────────────────────
class _Server(BaseHTTPRequestHandler):
    reply = None            # (istek gövdesi) → (durum, gövde[, başlıklar])
    bodies = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).bodies.append(body)
        status, answer, *headers = type(self).reply(body)
        data = json.dumps(answer).encode()
        self.send_response(status)
        for name, value in (headers[0] if headers else {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def server(monkeypatch):
    # her testin kendi sınıfı: önceki testin geciken isteği bu testin listesine düşmesin
    handler = type("Handler", (_Server,), {"bodies": []})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_port}"
    monkeypatch.setattr(providers, "OPENAI_URL", f"{url}/openai")
    monkeypatch.setattr(providers, "ANTHROPIC_URL", f"{url}/claude")
    monkeypatch.setitem(cp.CHAT_PROVIDERS["deepseek"], "base", f"{url}/deepseek")
    monkeypatch.setattr(cr, "_LEARNED", {})
    yield handler
    httpd.shutdown()


def config():
    cfg = providers.ProviderConfig(openai_key="k", anthropic_key="k")
    cfg.extra = {"deepseek": {"key": "k"}}
    return cfg


def translated(body):
    """Sağlayıcının biçiminde "TR …" yanıtı."""
    user = body["messages"][-1]["content"]
    items = list(json.loads(user.split("(JSON):\n", 1)[1]).values())
    text = json.dumps({"translations": [f"TR {x}" for x in items]})
    if "system" in body:                # Claude: yanıt düşünme bölümüyle başlar
        return 200, {"stop_reason": "end_turn", "content": [{"type": "thinking", "thinking": ""}, {"type": "text", "text": text}]}
    return 200, {"choices": [{"message": {"content": text}}]}


def lines(count):
    return [f"Line number {i} of the story" for i in range(count)]


def run(provider, missing, tmp_path, **kwargs):
    cache, failed = {}, translation_check.Failed()
    providers.translate_with_cloud(provider, missing, cache, tmp_path / "cache.json", config(), log=lambda s: None,
                                   failed_out=failed, **kwargs)
    return cache, failed


@pytest.mark.parametrize("provider, model", [("openai", "gpt-6-luna"), ("anthropic", "claude-haiku-5-5"), ("deepseek", "deepseek-flash")])
def test_default_models_translate(server, tmp_path, provider, model):
    server.reply = translated
    cache, failed = run(provider, lines(90), tmp_path)
    assert not failed and cache["Line number 7 of the story"] == "TR Line number 7 of the story"
    assert {b["model"] for b in server.bodies} == {model} and len(server.bodies) == 3
    if provider != "deepseek":
        assert all("temperature" not in b for b in server.bodies), "yeni modeller sıcaklık ayarını reddeder"


def test_rejected_setting_is_adapted_once_and_remembered(server, tmp_path):
    def reply(body):
        for name in ("reasoning_effort", "response_format"):
            if name in body and body.get(name) != "low":
                return 400, {"error": {"message": f"Unsupported value: '{name}'"}}
        return translated(body)
    server.reply = reply
    cache, failed = run("openai", lines(20), tmp_path)
    assert not failed and [("response_format" in b, b.get("reasoning_effort")) for b in server.bodies] == \
        [(True, "none"), (True, "low"), (False, "low")]
    run("openai", lines(20), tmp_path)
    assert len(server.bodies) == 4, "öğrenilen biçim sonraki pakette ilk istekte kullanılır"


STOPPERS = [
    (401, {"error": {"message": "Incorrect API key provided"}}, "key", "API anahtarı kabul edilmedi"),
    (429, {"error": {"code": "credit_balance_exhausted", "type": "insufficient_quota"}}, "billing", "Hesap bakiyesi ya da harcama sınırı doldu"),
    (402, {"error": {"message": "Insufficient Balance"}}, "billing", "Hesap bakiyesi ya da harcama sınırı doldu"),
    (404, {"error": {"code": "model_not_found"}}, "model", "Seçili model bulunamadı"),
    (400, {"error": {"message": "Model Not Exist"}}, "model", "Seçili model bulunamadı"),
]


@pytest.mark.parametrize("status, body, kind, title", STOPPERS)
def test_hopeless_error_stops_with_only_the_requests_in_flight(server, tmp_path, status, body, kind, title):
    server.reply = lambda _: (time.sleep(0.05), (status, body))[1]
    with pytest.raises(cr.CloudError) as raised:
        run("openai", lines(4000), tmp_path)
    assert raised.value.kind == kind and len(server.bodies) <= 3, f"{len(server.bodies)} istek gitti"
    info = user_errors.describe_error(raised.value)
    assert info["title"] == title and info["action"]["page"] == "providers"


def test_translations_before_the_error_are_kept(server, tmp_path):
    def reply(body):
        return translated(body) if len(server.bodies) <= 4 else (402, {"error": {"message": "Insufficient Balance"}})
    server.reply = reply
    with pytest.raises(cr.CloudError):
        run("deepseek", lines(800), tmp_path)
    saved = json.loads((tmp_path / "cache.json").read_text(encoding="utf-8"))
    assert len(saved) >= 40 and all(v == f"TR {k}" for k, v in saved.items())


def test_provider_wait_time_is_respected(server, tmp_path):
    seen = []

    def reply(body):
        seen.append(time.monotonic())
        return (429, {"error": {"message": "slow down"}}, {"Retry-After": "3"}) if len(seen) == 1 else translated(body)
    server.reply = reply
    cache, failed = run("openai", lines(10), tmp_path)
    assert not failed and len(seen) == 2 and seen[1] - seen[0] >= 2.9


def test_stop_button_works_during_a_long_wait(server, tmp_path):
    server.reply = lambda _: (429, {"error": {"message": "slow down"}}, {"Retry-After": "100"})
    began = time.monotonic()

    def progress(done, total):
        raise TranslationCancelled()
    with pytest.raises(TranslationCancelled):
        run("openai", lines(200), tmp_path, progress=progress)
    assert time.monotonic() - began < 8


def test_blocked_line_is_isolated_and_not_asked_again(server, tmp_path):
    def reply(body):
        if "forbidden" in body["messages"][-1]["content"]:
            return 200, {"stop_reason": "refusal", "content": []}
        return translated(body)
    server.reply = reply
    cache, failed = run("anthropic", [*lines(7), "The forbidden line is here"], tmp_path)
    assert set(failed) == {"The forbidden line is here"} and len([v for v in cache.values() if v.startswith("TR ")]) == 7
    alone = [b for b in server.bodies if "Line number" not in b["messages"][-1]["content"]]
    assert len(alone) == 1, "tek başına kalan satır bir kez sorulur"


@pytest.mark.parametrize("headers, expected", [
    ({"Retry-After": "7"}, 7), ({"Retry-After-Ms": "1500"}, 1.5), ({}, None), ({"Retry-After": "yarın"}, None),
    ({"Retry-After": "Sat, 01 Jan 2000 00:00:00 GMT"}, 0)])
def test_retry_after_formats(headers, expected):
    assert cr.retry_after(headers) == expected


def test_long_wait_counts_as_quota():
    assert cr.classify(429, "slow", 30) == "wait" and cr.classify(429, "slow", 3600) == "quota"
    assert cr.classify(503, "") == "wait" and cr.classify(456, "Quota exceeded") == "billing"
    assert cr.classify(400, "Content Exists Risk") == "blocked" and cr.classify(400, "bad field") == "other"


# ── Gemini sınırları ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("body, daily, wait", [
    ('{"message": "Quota exceeded, limit: 20, model: x"}', True, 0),
    ('{"message": "Quota exceeded, limit: 200, model: x"}', False, 0),       # eskiden "limit: 20" sanılıyordu
    ('{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "retryDelay": "20s"}', True, 20),
    ('{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel", "message": "limit: 20", "retryDelay": "34.5s"}', False, 34.5),
    ('{"message": "limit: 0, model: x. Please retry in 12.5s."}', True, 12.5),
    ('{"message": "Please retry in 9000s."}', True, 60),
    ("", False, 0),
])
def test_gemini_daily_and_minute_limits(body, daily, wait):
    assert gemini_translate.gemini_limit(body) == (daily, wait)


# ── Arayüz köprüsü ───────────────────────────────────────────────────────────
def test_closing_model_is_announced_once(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch, model="deepseek")
    cfg = config()
    cfg.replaced["deepseek"] = "deepseek-chat"
    monkeypatch.setattr(app_modern.prov, "load_provider_config", lambda: cfg)
    shown = []
    monkeypatch.setattr(bridge, "_notify", lambda title, text, *rest: shown.append((title, text)))
    for _ in range(2):
        bridge._warn_model_closing("deepseek")
        bridge._warn_model_closing("openai")
    assert shown == [("Model kapanıyor", "deepseek-chat kapatıldı; yerine deepseek-flash kullanılıyor.")]
    state = bridge.get_state()
    assert set(state["model_notes"]) == {"deepseek"} and state["default_models"]["openai"] == "gpt-6-luna"
