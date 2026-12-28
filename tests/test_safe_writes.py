"""Yazma sırası ve yazılamayan dosyalar: kesinti ya da kilitli dosya oyunu bozmaz, kullanıcı ne olduğunu görür."""
import contextlib
import ctypes
import json
import os
import stat
import subprocess
from types import SimpleNamespace

import pytest

import app_modern
import engine_godot
import ocr
import providers
import translation_plan
import unity_bepinex
import unity_localization
import unity_typed
import unity_xunity
import unreal_pak
from power_cut import Cut, disk
from test_app import make_bridge, make_rpgmaker_game, run_sync
from test_discovery_rules import _game


def quiet(_message):
    pass


# ── Unity Localization: önce katalog, sonra paket ────────────────────────────
def test_catalog_is_written_before_the_bundles(tmp_path, monkeypatch):
    info, bundle, _container, _item = _game(tmp_path, "catalog.json")
    catalog = info.streaming_assets_dir / "aa" / "catalog.json"
    tree = {"m_TableData": [{"m_Id": 7, "m_Localized": "Hello there."}]}

    class Obj:
        path_id = 1

        def save_typetree(self, _tree, nodes=None):
            pass

        def read_typetree(self):
            return {"m_TableData": [{"m_Id": 7, "m_Localized": "Merhaba."}]}

    env = SimpleNamespace(objects=[Obj()], file=SimpleNamespace(save=lambda **_k: b"yeni paket"))
    monkeypatch.setattr("UnityPy.load", lambda _data: env)
    monkeypatch.setattr(unity_typed, "read_exact", lambda _obj: ("node", tree))
    entry = unity_localization.BundleEntry(bundle, 1, 0, 7, "Hello there.", "en")
    order = []

    def write(path, data):
        crc_off = unity_localization.zero_crcs(catalog.read_text(encoding="utf-8"), [bundle.stem])[0]
        order.append((path.name, crc_off == catalog.read_text(encoding="utf-8")))
        path.write_bytes(data)
    assert unity_localization.write_bundles(info, {"Hello there.": "Merhaba."}, [entry], quiet, replace_file=write) == 1
    assert order == [(bundle.name, True)], "paket yazılırken katalogdaki CRC denetimi çoktan kapalı olmalı"


# ── Tek dosyalık yazmalar: yarım dosya kalmaz ────────────────────────────────
def _never_half(path, work):
    """work her adımda kesilir; path her seferinde ya eski ya yeni içeriğini bütünüyle taşır."""
    old = path.read_bytes() if path.exists() else None
    with disk() as count:
        work()
    new = path.read_bytes()
    assert new != old
    for step in range(1, count.steps + 1):
        path.write_bytes(old) if old is not None else path.unlink(missing_ok=True)
        with pytest.raises(Cut), disk(step):
            work()
        now = path.read_bytes() if path.exists() else None
        assert now in (old, new), f"{step}. adımda yarım kaldı"


def test_xunity_files_are_never_left_half_written(tmp_path):
    text = tmp_path / "BepInEx" / "Translation" / "tr" / "Text"
    text.mkdir(parents=True)
    config = tmp_path / "BepInEx" / "config" / "AutoTranslatorConfig.ini"
    config.parent.mkdir()
    config.write_text("[General]\nLanguage=en\n\n[Behaviour]\nMaxCharactersPerTranslation=200\n", encoding="utf-8")
    _never_half(config, lambda: unity_xunity.set_language(tmp_path, "tr"))
    _never_half(config, lambda: unity_bepinex.set_font_fallback(tmp_path, target_lang="tr", log=quiet))
    source = tmp_path / "kaynak.txt"
    source.write_text("Hello=Hello\nStart=Start\n", encoding="utf-8")
    pack = SimpleNamespace(root=tmp_path, files=[source])
    unity_xunity.set_language(tmp_path, "tr")
    _never_half(text / "kaynak.txt", lambda: unity_xunity.write_pack(pack, {"Hello": "Merhaba"}, "tr", quiet))


def test_godot_override_is_never_left_half_written():
    import inspect
    source = inspect.getsource(engine_godot)
    assert ".write_text(" not in source, "oyun klasörüne yazılan dosyalar atomic_write_text ile yazılır"


def test_unreal_pak_appears_only_when_it_is_complete(tmp_path, monkeypatch):
    seen = []

    def run(args, *_a, **_k):
        target = args[2]
        seen.append(target)
        open(target, "wb").write(b"yari")
        if len(seen) == 1:
            raise RuntimeError("repak durdu")
    monkeypatch.setattr(unreal_pak, "run", run)
    with pytest.raises(RuntimeError):
        unreal_pak.pack_mod(tmp_path, tmp_path, "tr", log=quiet)
    assert not seen[0].endswith(".pak") and not list((tmp_path / "~mods").iterdir()), "yarım paket oyuna görünmez"
    target = unreal_pak.pack_mod(tmp_path, tmp_path, "tr", log=quiet)
    assert [p.name for p in (tmp_path / "~mods").iterdir()] == [target.name]


# ── Yazılamayan dosyalar ─────────────────────────────────────────────────────
@contextlib.contextmanager
def _in_use(*paths):
    """Dosyaları çalışan bir oyun gibi açık tutar: okunur ama yazılamaz ve yerine başkası konamaz."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handles = [kernel.CreateFileW(ctypes.c_wchar_p(str(p)), 0x80000000, 1, None, 3, 0, None) for p in paths]
    assert all(h not in (None, ctypes.c_void_p(-1).value) for h in handles)
    try:
        yield
    finally:
        for handle in handles:
            kernel.CloseHandle(handle)


def _two_maps(root):
    make_rpgmaker_game(root)
    events = [None, {"pages": [{"list": [{"code": 401, "parameters": ["The forest is quiet tonight."]},
                                         {"code": 0, "parameters": []}]}]}]
    (root / "www" / "data" / "Map002.json").write_text(json.dumps({"events": events}), encoding="utf-8")
    return root


def test_unwritten_files_are_reported_and_retry_writes_only_them(tmp_path, monkeypatch, fake_ollama):
    root = _two_maps(tmp_path / "g")
    locked = root / "www" / "data" / "Map002.json"
    bridge = make_bridge(tmp_path, monkeypatch, model="ollama")
    monkeypatch.setattr(app_modern.prov, "load_provider_config", lambda: providers.ProviderConfig(ollama_host=fake_ollama))
    said = []
    monkeypatch.setattr(bridge, "_notify", lambda title, text="", *a, **k: said.append((title, text)))
    bridge._select_game(str(root))
    with _in_use(locked):
        run_sync(bridge, "translate")
    entry = bridge._library.get(bridge._game["root"])
    assert entry["status"] == "paused" and entry["unwritten"] == ["Map002.json"]
    assert ("1 dosya yazılamadı" in dict(said)) and "Map002.json" in dict(said)["1 dosya yazılamadı"]
    assert "Çeviri tamamlandı" not in dict(said), "eksik yazılan oyun tamamlandı sayılmaz"
    assert "TR(" in (root / "www" / "data" / "Map001.json").read_text(encoding="utf-8"), "diğer dosyalar yazılır"
    assert "TR(" not in locked.read_text(encoding="utf-8")
    monkeypatch.setattr(app_modern.prov, "load_provider_config",
                        lambda: providers.ProviderConfig(ollama_host="http://127.0.0.1:9"))       # model kapalı
    monkeypatch.setattr(bridge, "_check_model_ready", lambda kind: None)
    run_sync(bridge, "translate")
    entry = bridge._library.get(bridge._game["root"])
    assert entry["status"] == "translated" and entry["unwritten"] == []
    assert "TR(" in locked.read_text(encoding="utf-8"), "yeniden denemede çeviriler bellekten yazılır"


def test_nothing_written_is_an_error_not_a_success(tmp_path, monkeypatch, fake_ollama):
    root = _two_maps(tmp_path / "g")
    bridge = make_bridge(tmp_path, monkeypatch, model="ollama")
    monkeypatch.setattr(app_modern.prov, "load_provider_config", lambda: providers.ProviderConfig(ollama_host=fake_ollama))
    bridge._select_game(str(root))
    files = list((root / "www" / "data").glob("*.json"))
    with _in_use(*files):
        run_sync(bridge, "translate")
    entry = bridge._library.get(bridge._game["root"])
    assert entry["status"] == "error" and "yazılamadı" in json.dumps(entry["last_error"], ensure_ascii=False)
    assert translation_plan.current().unwritten == [], "liste sonraki işe taşınmaz"


def test_read_only_game_files_are_translated_and_restored(tmp_path, monkeypatch, fake_ollama):
    """Eski oyunların dosyaları çoğu zaman salt okunurdur; çeviri de geri yükleme de bunda takılmaz."""
    root = _two_maps(tmp_path / "g")
    files = sorted((root / "www" / "data").glob("*.json"))
    before = [p.read_bytes() for p in files]
    for path in files:
        os.chmod(path, stat.S_IREAD)
    bridge = make_bridge(tmp_path, monkeypatch, model="ollama")
    monkeypatch.setattr(app_modern.prov, "load_provider_config", lambda: providers.ProviderConfig(ollama_host=fake_ollama))
    bridge._select_game(str(root))
    run_sync(bridge, "translate")
    assert bridge._library.get(bridge._game["root"])["status"] == "translated"
    assert [p.read_bytes() for p in files] != before
    bridge._restore_originals(bridge._game)
    assert [p.read_bytes() for p in files] == before
    assert not any(os.stat(p).st_mode & stat.S_IWRITE for p in files if p.name == "Map002.json"), "işaret de geri gelir"
    for path in root.rglob("*"):
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)


# ── Kısayollar ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name", ["Oyun", "Rock'n Roll", "Çığlık Ülkesi ŞĞİ", "ゲーム 物語", "a $x `b` & (c)"])
def test_shortcut_targets_with_any_name_are_resolved(tmp_path, monkeypatch, name):
    game = tmp_path / name
    game.mkdir()
    (game / "Game.exe").write_bytes(b"MZ")
    link = tmp_path / f"{name} - Kısayol.lnk"
    # Kısayol önce düz adla oluşturulur (WScript.Shell her harfi yazamaz), hedefi Unicode bilen nesneyle verilir
    script = ("$w = (New-Object -ComObject WScript.Shell).CreateShortcut($env:T_TMP); $w.TargetPath = $env:WINDIR; $w.Save(); "
              "$l = (New-Object -ComObject Shell.Application).NameSpace([IO.Path]::GetDirectoryName($env:T_TMP))"
              ".ParseName([IO.Path]::GetFileName($env:T_TMP)).GetLink; $l.Path = $env:T_GAME; $l.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", script], check=True, creationflags=0x08000000,
                   env={**os.environ, "T_TMP": str(tmp_path / "k.lnk"), "T_GAME": str(game / "Game.exe")})
    (tmp_path / "k.lnk").rename(link)
    resolved = app_modern._resolve_shortcut(str(link))
    assert resolved and os.path.samefile(resolved, game / "Game.exe")


# ── OCR dil paketi ───────────────────────────────────────────────────────────
def test_missing_ocr_pack_levels():
    assert ocr.missing_pack("en", ["tr", "en-US"]) == "" and ocr.missing_pack("auto", ["tr"]) == ""
    assert ocr.missing_pack("en", ["tr"]) == "weak", "Latin alfabesi başka paketle de okunur"
    assert ocr.missing_pack("uk", ["ru"]) == "weak" and ocr.missing_pack("ru", ["tr"]) == "unreadable"
    assert [ocr.missing_pack(lang, ["tr", "en-GB"]) for lang in ("ja", "ko", "zh-CN", "ar")] == ["unreadable"] * 4
    assert ocr.pack_for("zh-CN", ["zh-Hant-TW", "zh-Hans-CN"]) == "zh-Hans-CN"
    assert ocr.pack_for("zh-TW", ["zh-Hans-CN", "zh-Hant-TW"]) == "zh-Hant-TW"


def test_starting_screen_translation_without_the_pack_warns_once(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch)
    monkeypatch.setattr(ocr.OCR, "languages", lambda: ["tr"])
    monkeypatch.setattr(ocr.OCR, "available", lambda: (True, "tr"))
    monkeypatch.setattr(ocr, "capture", lambda *a: (_ for _ in ()).throw(RuntimeError("test")))
    monkeypatch.setattr(bridge, "_monitor_at", lambda x, y: {"phys": dict(left=0, top=0, width=1, height=1)})
    said = []
    monkeypatch.setattr(bridge, "_notify", lambda title, *a, **k: said.append(title))
    bridge._ocr_win = {"popup": SimpleNamespace(hide=lambda: None)}
    bridge._settings["source"] = "ja"
    assert bridge.ocr_status()["missing_pack"] == {"level": "unreadable", "language": "日本語", "pp": True}
    bridge.ocr_start()
    bridge.ocr_start()
    assert said.count("日本語 yazıları okunamayacak") == 1
    bridge._settings["source"] = "en"
    assert bridge.ocr_status()["missing_pack"]["level"] == "weak"
    said.clear()
    bridge.ocr_start()
    assert not [t for t in said if "okunamayacak" in t], "okunabilen dilde araya girilmez, yalnızca sayfada yazar"
