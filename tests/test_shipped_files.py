"""Hazır sözlüklerin güncellenmesi, sabit araç sürümleri ve anahtarların arayüzden / günlükten uzak tutulması."""
import hashlib
import io
import json
from pathlib import Path

import pytest

import cloud_providers
import download
import pinned_tools
import secrets_store
import shipped_glossaries as sg
from test_app import make_bridge

ROOT = Path(__file__).resolve().parent.parent


# ── Hazır sözlükler ──────────────────────────────────────────────────────────
def write(folder, data, name="glossary.json"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def read(folder, name="glossary.json"):
    return json.loads((folder / name).read_text(encoding="utf-8"))


@pytest.fixture
def place(tmp_path):
    shipped, mine, record = tmp_path / "paket", tmp_path / "data", tmp_path / "cache" / sg.RECORD
    return shipped, mine, lambda: sg.update(shipped, mine, record)


def test_untouched_glossary_follows_the_new_release(place):
    shipped, mine, update = place
    write(shipped, {"Save": "Kaydet", "Load": "Yukle", "Old": "Eski"})
    update()
    write(shipped, {"Save": "Kaydet", "Load": "Yükle", "New": "Yeni"})
    update()
    assert read(mine) == {"Save": "Kaydet", "Load": "Yükle", "New": "Yeni"}


def test_users_changes_survive_and_new_lines_arrive(place):
    shipped, mine, update = place
    write(shipped, {"Save": "Kaydet", "Load": "Yukle", "Quit": "Çık", "Old": "Eski", "Gone": "Giden"})
    update()
    write(mine, {"Save": "Sakla", "Load": "Yukle", "Old": "Benim", "Gone": "Giden", "Mana": "Mana"})     # Quit silindi
    write(shipped, {"Save": "Kaydet!", "Load": "Yükle", "Quit": "Çıkış", "New": "Yeni"})
    update()
    assert read(mine) == {"Save": "Sakla", "Load": "Yükle", "Old": "Benim", "Mana": "Mana", "New": "Yeni"}
    before = (mine / "glossary.json").stat().st_mtime_ns
    update()
    assert (mine / "glossary.json").stat().st_mtime_ns == before, "değişiklik yoksa dosya yazılmamalı"


def test_nested_rules_are_merged_one_by_one(place):
    shipped, mine, update = place
    write(shipped, {"tr_post": {"a": "1", "b": "2"}}, "terms.json")
    update()
    write(mine, {"tr_post": {"a": "benim", "b": "2"}}, "terms.json")
    write(shipped, {"tr_post": {"a": "1", "b": "düzeltildi", "c": "3"}}, "terms.json")
    update()
    assert read(mine, "terms.json") == {"tr_post": {"a": "benim", "b": "düzeltildi", "c": "3"}}


def test_install_from_before_the_record_existed(place, monkeypatch):
    shipped, mine, update = place
    first = {"Save": "Kaydet", "Load": "Yukle"}
    monkeypatch.setitem(sg.FIRST_RELEASE, "glossary.json", sg.digest(first))
    write(shipped, {"Save": "Kaydet", "Load": "Yükle"})
    write(mine, first)                                            # dokunulmamış eski kopya
    update()
    assert read(mine)["Load"] == "Yükle"


def test_edited_old_install_only_gains_lines(place):
    shipped, mine, update = place
    write(shipped, {"Save": "Kaydet", "New": "Yeni"})
    write(mine, {"Save": "Sakla"})
    update()
    assert read(mine) == {"Save": "Sakla", "New": "Yeni"}


def test_broken_user_file_is_left_alone(place):
    shipped, mine, update = place
    write(shipped, {"Save": "Kaydet"})
    mine.mkdir()
    (mine / "glossary.json").write_text("{bozuk", encoding="utf-8")
    update()
    assert (mine / "glossary.json").read_text(encoding="utf-8") == "{bozuk"


def test_first_release_digests_are_real():
    """Sözlükler 1.1.2'den sonra değişirse bu özetler eski kalmalı; şimdilik paketteki dosyalar o hâlde."""
    assert set(sg.FIRST_RELEASE) == set(sg.NAMES)
    assert all((ROOT / "data" / name).is_file() and len(sg.FIRST_RELEASE[name]) == 64 for name in sg.NAMES)


# ── Sabit araç sürümleri ─────────────────────────────────────────────────────
def test_tool_is_verified_before_it_is_kept(tmp_path, monkeypatch):
    good = b"arac"
    tool = pinned_tools.Tool("repak", "v1", "https://ornek.invalid/repak.zip", len(good), hashlib.sha256(good).hexdigest())
    served = []
    monkeypatch.setattr(download, "open_url", lambda url, timeout=60: served.append(url) or io.BytesIO(content))
    content = b"kotu"                                              # aynı boyut, başka içerik
    with pytest.raises(RuntimeError, match="doğrulanamadı"):
        pinned_tools.fetch(tool, tmp_path, log=lambda _m: None)
    assert not list(tmp_path.iterdir()), "doğrulanmayan dosya diskte kalmamalı"
    content = good
    assert pinned_tools.fetch(tool, tmp_path, log=lambda _m: None).read_bytes() == good
    pinned_tools.fetch(tool, tmp_path, log=lambda _m: None)
    assert len(served) == 2, "doğrulanmış kopya yeniden indirilmez"


def test_every_tool_is_pinned():
    tools = [pinned_tools.REPAK, pinned_tools.RETOC, *pinned_tools.BEPINEX.values(), *pinned_tools.XUNITY.values()]
    for tool in tools:
        assert tool.version in tool.url and "latest" not in tool.url and tool.size > 100_000 and len(tool.sha256) == 64
    assert len({tool.sha256 for tool in tools}) == len(tools)


# ── Anahtarlar ───────────────────────────────────────────────────────────────
KEYS = ["AIzaSyA-birinci-anahtar-1111", "AIzaSyA-ikinci-anahtar-2222"]


def test_interface_never_receives_a_key(tmp_path, monkeypatch):
    import app_modern
    from providers import ProviderConfig
    saved = []
    cfg = ProviderConfig(gemini_keys=list(KEYS), openai_key="sk-cok-gizli-bir-anahtar")
    cloud_providers.extra(cfg, "deepseek")["key"] = "sk-deepseek-gizli-anahtar"
    monkeypatch.setattr(app_modern.prov, "load_provider_config", lambda: cfg)
    monkeypatch.setattr(app_modern.prov, "save_provider_config", saved.append)
    bridge = make_bridge(tmp_path, monkeypatch)
    fields = bridge.get_state()["providers"]
    text = json.dumps(fields, ensure_ascii=False)
    assert not any(key in text for key in [*KEYS, cfg.openai_key, "sk-deepseek-gizli-anahtar"])
    assert fields["gemini_keys"][0].endswith("1111") and fields["anthropic_key"] == ""

    # Hiçbir alana dokunmadan kaydetmek anahtarları değiştirmez
    bridge.save_providers({"gemini_keys": "\n".join(fields["gemini_keys"]), "openai_key": fields["openai_key"],
                           "deepseek_key": fields["deepseek_key"]})
    assert cfg.gemini_keys == KEYS and cfg.openai_key == "sk-cok-gizli-bir-anahtar"
    assert cloud_providers.key_of(cfg, "deepseek") == "sk-deepseek-gizli-anahtar"

    # Birini silip yenisini eklemek ve bir alanı boşaltmak
    result = bridge.save_providers({"gemini_keys": f"{fields['gemini_keys'][1]}\nyeni-anahtar", "openai_key": ""})
    assert cfg.gemini_keys == [KEYS[1], "yeni-anahtar"] and cfg.openai_key == ""
    assert "yeni-anahtar" not in json.dumps(result, ensure_ascii=False)

    tried = []
    monkeypatch.setattr(app_modern.prov, "test_gemini_connection", lambda key, model="auto": tried.append(key) or (True, 1, "ok"))
    bridge.test_provider("gemini", fields["gemini_keys"][1])
    assert tried == [KEYS[1]], "maskeli alan kayıtlı anahtarla denenir"


def test_damaged_mask_keeps_the_key_and_pasted_key_wins():
    key, new = "sk-cok-gizli-bir-anahtar", "sk-yepyeni-uzun-bir-anahtar"
    masked = secrets_store.mask(key)
    assert secrets_store.unmask(masked[1:], [key]) == key and secrets_store.unmask(masked[:-1], [key]) == key
    assert secrets_store.unmask(masked + new, [key]) == new and secrets_store.unmask(new + masked, [key]) == new
    assert secrets_store.unmask(new, [key]) == new and secrets_store.unmask("", [key]) == ""


def test_keys_are_removed_from_errors_and_log():
    text = ("HTTPSConnectionPool(host='ornek', port=443): Max retries exceeded with url: /v2?key=AIzaSyGizli123&q=1 "
            "Authorization: Bearer abcdefgh12345 sk-proj-abcdefghijklmnop DeepL-Auth-Key 1234-5678-90ab:fx")
    clean = secrets_store.redact(text)
    assert not any(s in clean for s in ("AIzaSyGizli123", "abcdefgh12345", "sk-proj", "1234-5678"))
    assert "&q=1" in clean and "Max retries" in clean
    plain = "Çeviri bitti: 120 satır, anahtar kelime: key = değer"
    assert secrets_store.redact(plain) == plain


def test_google_key_travels_in_the_header(monkeypatch):
    import cloud_providers
    from providers import ProviderConfig
    cfg = ProviderConfig()
    cloud_providers.extra(cfg, "google_translate")["key"] = "AIza-gizli"
    sent = {}

    def post(url, **kwargs):
        sent.update(kwargs, url=url)
        raise RuntimeError("bağlantı yok")

    monkeypatch.setattr(cloud_providers.requests, "post", post)
    with pytest.raises(RuntimeError):
        cloud_providers.mt_batch(cfg, "google_translate", ["Hi"], "tr", "en", None)
    assert "params" not in sent and "AIza" not in sent["url"] and sent["headers"]["x-goog-api-key"] == "AIza-gizli"
