"""Unreal: motorun kendi (çoğu editör) metinleri oyun metni sayılmaz; oyunun dil dosyası yoksa bu açıkça söylenir."""
import app_modern
import engine_unreal as eu
import unreal_pak
from test_app import make_bridge, run_sync
from test_release import FakeRepak, _pak_game

ENGINE = "Engine/Content/Localization/Engine/en/Engine.locres"
PLUGIN = "Engine/Plugins/Online/OnlineSubsystem/Content/Localization/OnlineSubsystem/en/OnlineSubsystem.locres"
GAME = "MyGame/Content/Localization/Game/en/Game.locres"
GAME_PLUGIN = "MyGame/Plugins/Quest/Content/Localization/Quest/en/Quest.locres"


def _locres(tmp_path, namespaces):
    from pylocres import Entry, LocresFile, Namespace
    loc = LocresFile()
    for name, entries in namespaces.items():
        ns = Namespace(name)
        for key, text in entries.items():
            ns.add(Entry(key, text, text, is_hash=False))
        loc.add(ns)
    out = tmp_path / "tmp.locres"
    loc.write(str(out))
    return out.read_bytes()


def _engine_locres(tmp_path):
    return _locres(tmp_path, {"UnrealEd": {"a": "Asset Editor", "b": "Compile the blueprint"},
                              "InputKeys": {"SpaceBar": "Space Bar"}})


def test_engine_files_are_told_apart_from_the_games_own():
    assert eu.is_engine_locres(ENGINE) and eu.is_engine_locres(r"D:\Oyun\Engine\Content\Localization\Engine\en\Engine.locres")
    assert not eu.is_engine_locres(GAME) and not eu.is_engine_locres(GAME_PLUGIN)
    assert not eu.is_engine_locres("D:/Engine/MyGame/Content/Localization/Game/en/Game.locres")
    assert eu.game_locres([ENGINE, PLUGIN]) == [] and eu.game_locres([]) == []
    assert eu.game_locres([ENGINE, PLUGIN, GAME, GAME_PLUGIN]) == [ENGINE, GAME, GAME_PLUGIN]


def _bridge(tmp_path, monkeypatch, files, fake_ollama):
    import providers
    root = tmp_path / "UEGame"
    paks = _pak_game(root)
    fake = FakeRepak(files)
    monkeypatch.setattr(unreal_pak, "run", fake)
    monkeypatch.setattr(unreal_pak, "TOOLS_DIR", tmp_path / "tools")
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "repak.exe").write_bytes(b"MZ")
    bridge = make_bridge(tmp_path, monkeypatch, model="ollama")
    monkeypatch.setattr(app_modern.prov, "load_provider_config", lambda: providers.ProviderConfig(ollama_host=fake_ollama))
    bridge._select_game(str(root))
    return bridge, paks, fake


def test_game_with_only_engine_text_says_so_and_writes_nothing(tmp_path, monkeypatch, fake_ollama):
    bridge, paks, fake = _bridge(tmp_path, monkeypatch, {ENGINE: _engine_locres(tmp_path), PLUGIN: _engine_locres(tmp_path)},
                                 fake_ollama)
    run_sync(bridge, "analyze")
    analysis = bridge._game["analysis"]
    assert analysis["lines"] == 0, "editör metinleri oyunun metni değildir"
    assert [(a["tone"], a["text"]) for a in analysis["advice"]][:1] == [("warn", bridge.NO_LOCRES_NOTE)]
    run_sync(bridge, "translate")
    assert fake.packed is None and not (paks / "~mods").exists(), "boş yama paketi bırakılmaz"


def test_only_key_names_are_taken_from_the_engine_file(tmp_path, monkeypatch, fake_ollama):
    game = _locres(tmp_path, {"": {"k1": "Start Game"}})
    bridge, _paks, fake = _bridge(tmp_path, monkeypatch, {ENGINE: _engine_locres(tmp_path), PLUGIN: _engine_locres(tmp_path),
                                                         GAME: game}, fake_ollama)
    run_sync(bridge, "analyze")
    assert sorted(t.original for t in bridge._game["texts"]) == ["Space Bar", "Start Game"]
    run_sync(bridge, "translate")
    assert sorted(fake.packed) == [ENGINE, GAME]
    from pylocres import LocresFile
    staged = tmp_path / "staged.locres"
    staged.write_bytes(fake.packed[ENGINE])
    loc = LocresFile()
    loc.read(str(staged))
    texts = {e.key: e.translation for ns in loc for e in ns}
    assert texts["a"] == "Asset Editor" and texts["b"] == "Compile the blueprint", "editör metinlerine dokunulmaz"
    assert texts["SpaceBar"] != "Space Bar"
