"""Oyunun hata kaydı: yalnızca Capri'nin değiştirdiği dosyalarla ilgili ya da dosyanın bozulduğunu söyleyen satırlar."""
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import engine_godot as eg
import runtime_log
from test_app import make_bridge, run_sync

PACK = Path(__file__).parent / "data" / "godot4_data.pck"

# Bilerek bozulmuş bir yamayla gerçek Godot 4.7.2'nin yazdığı kayıttan
GODOT = '''Godot Engine v4.7.2.stable.official - https://godotengine.org

ERROR: Method/function failed. Returning: ERR_FILE_CORRUPT
   at: parse_variant (core/io/resource_format_binary.cpp:610)
ERROR: Failed loading resource: res://.godot/exported/133200997/export-903894e0efa16d00ee77cf8ef9622fcf-quest.res.
   at: _load (core/io/resource_loader.cpp:317)
SCRIPT ERROR: Invalid access to property or key 'title' on a base object of type 'null instance'.
   at: _ready (res://main.gd:4)
ERROR: BUG: Unreferenced static string to 0: servers
   at: unref (core/string/string_name.cpp:118)
'''


def test_godot_errors_name_a_patched_file(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    log = tmp_path / "roaming" / "Godot" / "app_userdata" / "CapriData" / "logs" / "godot.log"
    log.parent.mkdir(parents=True)
    log.write_text(GODOT, encoding="utf-8")
    info = SimpleNamespace(settings={"application/config/name": "CapriData"})
    found = runtime_log.errors("godot", info, tmp_path, 0, ["export-903894e0efa16d00ee77cf8ef9622fcf-quest.res"])
    assert [e.message for e in found] == [
        "Failed loading resource: res://.godot/exported/133200997/export-903894e0efa16d00ee77cf8ef9622fcf-quest.res."]
    assert runtime_log.errors("godot", info, tmp_path, 0, ["other.res"]) == [], "oyunun kendi hataları bildirilmez"
    assert runtime_log.errors("godot", info, tmp_path, os.path.getmtime(log) + 1, ["quest.res"]) == [], "çeviriden önceki kayıt"


def test_unity_reports_damaged_files_only(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    data = tmp_path / "Game_Data"
    data.mkdir()
    (data / "app.info").write_text("Studio\nTale", encoding="utf-8")
    log = tmp_path / "AppData" / "LocalLow" / "Studio" / "Tale" / "Player.log"
    log.parent.mkdir(parents=True)
    log.write_text("NullReferenceException: Object reference not set to an instance of an object\n"
                   "CRC Mismatch. Provided 1a, calculated 2b from data. Will not load AssetBundle 'texts.bundle'\n"
                   "CRC Mismatch. Provided 1a, calculated 2b from data. Will not load AssetBundle 'texts.bundle'\n", encoding="utf-8")
    found = runtime_log.errors("unity", SimpleNamespace(data_dir=data), tmp_path, 0)
    assert [(e.file, e.count) for e in found] == [("Player.log", 2)] and found[0].message.startswith("CRC Mismatch")


def test_unreal_and_kirikiri_logs(tmp_path):
    logs = tmp_path / "Tale" / "Saved" / "Logs"
    logs.mkdir(parents=True)
    (logs / "Tale.log").write_text("LogTexture: Error: missing mip\nLogPakFile: Error: Failed to mount zzz_Capri_TR_P.pak\n", encoding="utf-8")
    info = SimpleNamespace(root=tmp_path)
    assert [e.message for e in runtime_log.errors("unreal", info, tmp_path, 0)] == ["LogPakFile: Error: Failed to mount zzz_Capri_TR_P.pak"]
    (tmp_path / "krkr.console.log").write_bytes("\ufeffエラー: scene01.ks の 12 行目\nエラー: 画像がない\n".encode("utf-16-le"))
    assert [e.message for e in runtime_log.errors("kirikiri", info, tmp_path, 0, ["scene01.ks"])] == ["エラー: scene01.ks の 12 行目"]


def test_crash_file_is_reported_for_any_engine(tmp_path, monkeypatch):
    game = tmp_path / "Game"
    game.mkdir()
    shutil.copy(PACK, game / "Demo.pck")
    (game / "Demo.exe").write_bytes(b"MZ" + bytes(100))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    bridge = make_bridge(tmp_path, monkeypatch)
    bridge._select_game(str(game))
    eg.write_translations(eg.detect_godot(game), {"Go left": "Sola git"}, log=lambda m: None)
    bridge._library.upsert(str(game), status="translated", translated_at=1.0)
    (game / "error.log").write_text("start\nFatal exception in story.dtl\n", encoding="utf-8")
    run_sync(bridge, "analyze")
    advice = bridge._game["analysis"]["advice"]
    assert [a["kind"] for a in advice if "kind" in a] == ["game-log"] and "Fatal exception in story.dtl" in advice[0]["text"]
    assert "story.dtl" in eg.patched_names(game)
    (game / "error.log").unlink()
    again = bridge._analyze_now(bridge._game)
    assert not [a for a in again["advice"] if a.get("kind") == "game-log"], "kayıt gidince öneri de gider"
