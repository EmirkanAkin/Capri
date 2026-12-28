"""Yarıda kesilen iş: her yazma adımında elektrik kesilse de oyun yeniden açılınca ya eski ya yeni hâlindedir."""
import json
import shutil
import subprocess
import zipfile

import pytest

import bepinex_installer as bi
import engine_renpy as er
import file_journal
import fileio
import renpy_prepare
import rgss_archive
import wolf_archive
from pinned_tools import Tool
from power_cut import Cut, disk, tree
from test_app import make_bridge
from test_release import _encrypted_vxace_game
from test_ux import _write_rpa
from test_wolf_archive import _packed_game


def quiet(_message):
    pass


def recover(root):
    return file_journal.recover(root, {renpy_prepare.JOB: renpy_prepare.foreign}, quiet)


def survives_every_cut(tmp_path, game, work, again=None):
    """work'ü her adımda keser; kurtarma (o da bir kez kesilir) sonrası oyun ya eski ya yeni hâlinde olmalı."""
    before = tree(game)
    final = tmp_path / "bitmis"
    shutil.copytree(game, final)
    with disk() as count:
        work(final)
    after = tree(final)
    assert count.steps > 5 and after != before
    outcomes = {"eski": 0, "yeni": 0}
    for step in range(1, count.steps + 1):
        root = tmp_path / f"kesik{step}"
        shutil.copytree(game, root)
        with pytest.raises(Cut), disk(step):
            work(root)
        try:
            with disk(1 + step % 7):
                recover(root)
        except Cut:
            pass
        recover(root)
        now = tree(root)
        assert now in (before, after), f"{step}. adımda kesilince: " + ", ".join(
            sorted({k for k in {**now, **before} if now.get(k) != before.get(k)})[:8])
        outcomes["eski" if now == before else "yeni"] += 1
        if step % 6 == 0 and now == before:
            (again or work)(root)                              # kesintiden sonra iş baştan yapılabilir
            assert tree(root) == after
        shutil.rmtree(root)
    assert outcomes["eski"] > outcomes["yeni"]
    return after


def test_rgss_unpack_survives_power_cut_at_every_step(tmp_path):
    game = tmp_path / "oyun"
    _encrypted_vxace_game(game)
    (game / "Graphics" / "System").mkdir(parents=True)
    (game / "Graphics" / "System" / "Window.png").write_bytes(b"oyuncunun kendi dosyasi")
    survives_every_cut(tmp_path, game, lambda root: rgss_archive.unpack(root, log=quiet))


def test_wolf_unpack_survives_power_cut_at_every_step(tmp_path):
    game = _packed_game(tmp_path / "oyun", label="WOLF 3.14")
    survives_every_cut(tmp_path, game, lambda root: wolf_archive.unpack(root, log=quiet))


def test_archive_restore_can_be_repeated_after_a_cut(tmp_path):
    game = tmp_path / "oyun"
    _encrypted_vxace_game(game)
    (game / "Graphics" / "System").mkdir(parents=True)
    (game / "Graphics" / "System" / "Window.png").write_bytes(b"oyuncunun kendi dosyasi")
    before = tree(game)
    rgss_archive.unpack(game, log=quiet)
    with disk() as count:
        shutil.copytree(game, tmp_path / "say")
        copied = count.steps
        rgss_archive.restore(tmp_path / "say", log=quiet)
    assert tree(tmp_path / "say", ["_capri_backups"]) == before
    for step in range(1, count.steps - copied + 1):
        root = tmp_path / f"kesik{step}"
        shutil.copytree(game, root)
        with pytest.raises(Cut), disk(step):
            rgss_archive.restore(root, log=quiet)
        if rgss_archive.is_unpacked(root):
            rgss_archive.restore(root, log=quiet)
        assert tree(root, ["_capri_backups"]) == before, step


def test_half_unpack_left_by_an_older_version_is_not_backed_up_as_the_original(tmp_path):
    game = tmp_path / "oyun"
    files = dict(_encrypted_vxace_game(game))
    (game / "Graphics" / "System").mkdir(parents=True)
    picture = "Graphics/System/Window.png"
    before = tree(game)
    kept = game / rgss_archive.BACKUP_DIR / "replaced" / picture       # eski sürüm: özgünü kenarda, kayıt yok
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"oyuncunun kendi dosyasi")
    (game / picture).write_bytes(files[picture][:4])                    # yarım yazılmış
    half = next(name for name in files if name.startswith("Data/"))
    (game / "Data").mkdir()
    (game / half).write_bytes(files[half][:10])
    manifest = rgss_archive.unpack(game, log=quiet)
    assert manifest["replaced"] == [picture] and all((game / n).read_bytes() == d for n, d in files.items())
    rgss_archive.restore(game, log=quiet)
    assert (game / picture).read_bytes() == b"oyuncunun kendi dosyasi"
    (game / picture).unlink()
    assert tree(game, ["_capri_backups"]) == before


# ── BepInEx ──────────────────────────────────────────────────────────────────
def _packages(tmp_path, monkeypatch, version):
    zips = {}
    for key, files in {"bepinex": {"winhttp.dll": f"yukleyici {version}", "doorstop_config.ini": version,
                                   "BepInEx/core/BepInEx.dll": f"cekirdek {version}"},
                       "xunity": {"BepInEx/plugins/XUnity.dll": f"eklenti {version}",
                                  f"BepInEx/plugins/{version}.txt": "yalniz bu surumde"}}.items():
        zips[key] = tmp_path / f"{key}_{version}.zip"
        with zipfile.ZipFile(zips[key], "w") as zf:
            for name, text in files.items():
                zf.writestr(name, text)
    monkeypatch.setattr(bi, "choose_assets", lambda runtime, arch: {k: Tool(k, version, k, 0, "") for k in zips})
    monkeypatch.setattr(bi.pinned_tools, "fetch", lambda tool, folder, log: zips[tool.label])
    monkeypatch.setattr(bi.time, "strftime", lambda _format: "20270101_000000")


def _unity_game(root):
    (root / "Game_Data" / "Managed").mkdir(parents=True)
    (root / "winhttp.dll").write_bytes(b"oyunun kendi dosyasi")
    return root


def test_bepinex_install_survives_power_cut_at_every_step(tmp_path, monkeypatch):
    game = _unity_game(tmp_path / "oyun")
    _packages(tmp_path, monkeypatch, "v1")
    survives_every_cut(tmp_path, game, lambda root: bi.install(root, log=quiet))


def test_bepinex_reinstall_keeps_the_games_own_files(tmp_path, monkeypatch):
    game = _unity_game(tmp_path / "oyun")
    before = tree(game)
    _packages(tmp_path, monkeypatch, "v1")
    bi.install(game, log=quiet)
    _packages(tmp_path, monkeypatch, "v2")
    survives_every_cut(tmp_path, game, lambda root: bi.install(root, log=quiet))
    manifest = bi.install(game, log=quiet)
    assert manifest["replaced"] == ["winhttp.dll"], "Capri'nin kendi dosyası oyunun özgün dosyası sayılmaz"
    assert (game / "winhttp.dll").read_text() == "yukleyici v2"
    bi.uninstall(game, log=quiet)
    assert tree(game, ["_capri_backups"]) == before


# ── Ren'Py ───────────────────────────────────────────────────────────────────
OLD_TL = 'translate Turkish a_1:\n\n    # e "Hello there."\n    e "Merhaba."\n'


def _renpy_game(root, translated=True):
    game = root / "game"
    game.mkdir(parents=True)
    (root / "Oyun.exe").write_bytes(b"MZ")
    _write_rpa(game / "scripts.rpa", {"script.rpy": b'label start:\n    e "Hello there."\n    e "Good night."\n',
                                      "ekran/menu.rpy": b"screen x:\n    pass\n", "script.rpyc": b"derlenmis"})
    _write_rpa(game / "mixed.rpa", {"dlc.rpy": b'label dlc:\n    e "Extra."\n', "bg.png": b"PNG" * 50})
    _write_rpa(game / "images.rpa", {"title.png": b"PNG"})
    (game / "dlc.rpyc").write_bytes(b"oyunla gelen derlenmis betik")
    (game / "cache").mkdir()
    (game / "cache" / "bytecode.rpyb").write_bytes(b"onbellek")
    if translated:
        (game / "tl" / "Turkish").mkdir(parents=True)
        (game / "tl" / "Turkish" / "script.rpy").write_text(OLD_TL, encoding="utf-8")
    return root


@pytest.fixture
def renpy_run(monkeypatch):
    """Oyunun `translate` komutu: betikleri derler, şablona boş satır ekler, önbellek yazar."""
    def run(command, cwd=None, **_kw):
        game = cwd / "game"
        assert (game / "script.rpy").exists() and (game / "ekran" / "menu.rpy").exists(), "betikler açılmış olmalı"
        for path in [p for p in game.rglob("*.rpy") if "tl" not in p.parts]:
            path.with_suffix(".rpyc").write_bytes(b"komutun derledigi")
        (game / "cache").mkdir(exist_ok=True)
        (game / "cache" / "yeni.rpyb").write_bytes(b"gecici")
        tl = game / "tl" / "Turkish"
        tl.mkdir(parents=True, exist_ok=True)
        old = (tl / "script.rpy").read_text(encoding="utf-8") if (tl / "script.rpy").exists() else ""
        (tl / "script.rpy").write_text(
            old + '\ntranslate Turkish a_2:\n\n    # e "Good night."\n    e ""\n', encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")
    monkeypatch.setattr(er.processes.subprocess, "run", run)


def _prepare(root):
    info = er.analyze_game(root, quiet)
    with renpy_prepare.guarded_translation(info.root, info.tl_dir, quiet):
        er.generate_templates(info, quiet)
        er.fill_pending(info.tl_dir)


@pytest.mark.parametrize("translated", [True, False])
def test_renpy_preparation_survives_power_cut_at_every_step(tmp_path, renpy_run, translated):
    game = _renpy_game(tmp_path / "oyun", translated)
    before = tree(game)
    after = survives_every_cut(tmp_path, game, _prepare)
    changed = {k for k in {**before, **after} if before.get(k) != after.get(k)}
    assert changed <= {"game/tl", "game/tl/Turkish", "game/tl/Turkish/script.rpy"}, "yalnızca çeviri klasörü değişir"


def test_renpy_empty_lines_carry_the_source_until_translated(tmp_path, renpy_run):
    game = _renpy_game(tmp_path / "oyun")
    _prepare(game)
    text = (game / "game" / "tl" / "Turkish" / "script.rpy").read_text(encoding="utf-8")
    assert 'e "Good night."' + er.PENDING_MARK in text and 'e "Merhaba."\n' in text and 'e ""' not in text
    assert [source for _p, _i, source in er.collect_empty_entries(game / "game" / "tl")[0]] == ["Good night."]


def test_renpy_failure_puts_everything_back(tmp_path, monkeypatch):
    game = _renpy_game(tmp_path / "oyun")
    before = tree(game)

    def run(command, cwd=None, **_kw):
        (cwd / "game" / "tl" / "Turkish" / "script.rpy").write_text("bozuk", encoding="utf-8")
        return subprocess.CompletedProcess(command, 1, "", "hata")
    monkeypatch.setattr(er.processes.subprocess, "run", run)
    with pytest.raises(RuntimeError):
        _prepare(game)
    assert tree(game) == before


def test_game_update_after_the_cut_is_not_overwritten(tmp_path, renpy_run):
    """Kesintiden sonra mağaza arşivi yenilediyse yeni dosyaya dokunulmaz, eskisi silinmeden kenara konur."""
    for step in range(1, 400):
        root = _renpy_game(tmp_path / f"oyun{step}")
        try:
            with disk(step):
                _prepare(root)
        except Cut:
            pass
        kept = root / "game" / "scripts.rpa.renptr_backup"
        if kept.exists():
            break
    old = kept.read_bytes()
    _write_rpa(root / "game" / "scripts.rpa", {"script.rpy": b'label start:\n    e "New version."\n'})
    new = (root / "game" / "scripts.rpa").read_bytes()
    recover(root)
    assert (root / "game" / "scripts.rpa").read_bytes() == new and not kept.exists()
    aside = list((root / file_journal.KEPT_ASIDE).rglob("scripts.rpa"))
    assert [p.read_bytes() for p in aside] == [old]


def test_leftovers_of_older_versions_are_repaired_when_the_game_opens(tmp_path, monkeypatch):
    game = _renpy_game(tmp_path / "oyun")
    before = tree(game)
    folder = game / "game"
    info = er.analyze_game(game, quiet)
    scripts = next(a for a in info.archives if a.path.name == "scripts.rpa")
    for name in ("script.rpy", "ekran/menu.rpy"):                      # eski sürümün bıraktığı hâl
        er.extract_entry(scripts.path, scripts.entries[name], folder / name)
    (folder / "script.rpyc").write_bytes(b"komutun derledigi")
    (folder / "mod.rpy").write_bytes(b"# oyuncunun kendi modu\n")
    (folder / "scripts.rpa").rename(folder / "scripts.rpa.renptr_backup")
    (folder / "cache").rename(folder / "cache.renptr_backup")
    (folder / "cache").mkdir()
    bridge = make_bridge(tmp_path, monkeypatch)
    said = []
    monkeypatch.setattr(bridge, "_notify", lambda title, *a, **k: said.append(title))
    bridge._select_game(str(game))
    assert "Yarıda kalan iş geri alındı" in said
    assert (folder / "mod.rpy").read_bytes() == b"# oyuncunun kendi modu\n"
    (folder / "mod.rpy").unlink()
    now = tree(game, ["_capri_backups"])
    assert {k: v for k, v in now.items() if k != "game/ekran"} == before
    assert len(list((game / file_journal.KEPT_ASIDE).rglob("*.rpy*"))) == 3, "betikler silinmez, kenara konur"
    said.clear()
    bridge._select_game(str(game))
    assert not said


def test_locked_file_keeps_the_record_and_tells_the_user(tmp_path, monkeypatch):
    game = _renpy_game(tmp_path / "oyun")
    (game / "_capri_backups").mkdir()
    record = file_journal.journal_path(game, "deneme")
    record.write_text(json.dumps({"created": {"game/yarim.rpy": 10}, "saved": {}}), encoding="utf-8")
    (game / "game" / "yarim.rpy").write_bytes(b"x")
    bridge = make_bridge(tmp_path, monkeypatch)
    said = []
    monkeypatch.setattr(bridge, "_notify", lambda title, *a, **k: said.append(title))
    with open(game / "game" / "yarim.rpy", "rb"):                       # oyun dosyayı açık tutuyor
        bridge._select_game(str(game))
    assert said == ["Yarıda kalan iş geri alınamadı"] and record.exists()
    said.clear()
    bridge._select_game(str(game))
    assert said == ["Yarıda kalan iş geri alındı"] and not record.exists() and not (game / "game" / "yarim.rpy").exists()


def test_running_work_is_not_undone_by_opening_the_game_again(tmp_path):
    root = tmp_path / "oyun"
    root.mkdir()
    with file_journal.guarded(root, "deneme", created={"a.txt": 3}, saved={}, log=quiet):
        (root / "a.txt").write_bytes(b"abc")
        assert file_journal.recover(root, log=quiet) == [] and (root / "a.txt").exists()
    assert (root / "a.txt").read_bytes() == b"abc" and not (root / "_capri_backups").exists()


def test_paths_outside_the_game_are_never_touched(tmp_path):
    root = tmp_path / "oyun"
    (root / "_capri_backups").mkdir(parents=True)
    outside = tmp_path / "baska.txt"
    outside.write_bytes(b"x")
    file_journal.journal_path(root, "deneme").write_text(json.dumps(
        {"created": {"../baska.txt": None}, "saved": {"../baska.txt": {"to": "yok", "size": None}},
         "trees": [".."], "texts": {"../baska.txt": None}}), encoding="utf-8")
    file_journal.recover(root, log=quiet)
    assert outside.read_bytes() == b"x" and fileio.inside(root, "../baska.txt") is None
