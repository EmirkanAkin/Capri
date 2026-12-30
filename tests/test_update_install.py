"""Güncellemenin kurulması: dosya kilitliyse, elektrik kesilirse ya da Capri kapanırsa uygulama eski sürümüyle açılabilmeli."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import file_journal
import single_instance
import update_install as ui
from power_cut import Cut, disk, tree
from test_app import make_bridge

# _internal/kalan.dll ve _internal/eski/: yeni sürümün paketinde yok, güncellemeyle gitmeli
OLD = {"Capri.exe": b"eski-exe", "_internal/a.dll": b"eski-a", "_internal/z.dll": b"eski-z", "BENIOKU.txt": b"ayni",
       "_internal/kalan.dll": b"eski-k", "_internal/eski/c.dll": b"eski-c"}
NEW = {"Capri.exe": b"yeni-exe!", "_internal/a.dll": b"yeni-a!", "_internal/z.dll": b"yeni-z!", "BENIOKU.txt": b"ayni",
       "_internal/yeni/b.dll": b"yeni-b!"}
USER = {"portable_cache/settings.json": b"{}", "data/glossary.json": b"[]", "models_llm/m.gguf": b"model"}


def quiet(_message):
    pass


def _can_recover(root):
    """Geri almayı yalnızca yeni exe bilir: exe eskiyse eski sürümün bütün dosyaları yerinde olmalı. Yeni sürümün fazladan
    dosyası eskisini bozmaz (bu yüzden geri alırken en son silinir: exe yeniyken gerekli olabilir)."""
    now = _content(root)
    return now["Capri.exe"] == NEW["Capri.exe"] or all(now.get(rel) == data for rel, data in OLD.items())


def _write(root, files):
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    return root


def _content(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def app(tmp_path):
    return _write(tmp_path / "app", {**OLD, **USER})


@pytest.fixture
def staged(tmp_path):
    return _write(tmp_path / "staged", {**NEW, "portable_cache/settings.json": b"EZME", "data/glossary.json": b"EZME"})


@pytest.fixture
def no_wait(monkeypatch):
    monkeypatch.setattr(ui, "_retry", lambda action, seconds=15: action())


def _lock_when(monkeypatch, locked):
    """locked(kaynak, hedef) True ise o taşıma, dosya kilitliymiş gibi reddedilir."""
    real = os.replace

    def replace(src, dst):
        if locked(Path(src), Path(dst)):
            raise PermissionError("kilitli")
        return real(src, dst)

    monkeypatch.setattr(os, "replace", replace)


def test_update_replaces_files_and_keeps_user_data(app, staged):
    assert ui.install_staged(staged, app, quiet) == len(NEW)
    assert _content(app) == {**NEW, **USER}, "yeni dosyalar yerinde, kullanıcı verisi aynı, geçici dosya ve eski sürümden kalan yok"
    assert not (app / "_internal/eski").exists(), "boş kalan klasör de gider"


def test_only_the_package_folder_is_cleaned(app, staged):
    """Kullanıcının exe'nin yanına koyduğu dosya eski sürümden kalma sayılmaz; harf büyüklüğü farkı da."""
    _write(app, {"notlarim.txt": b"benim", "eklenti/x.dll": b"benim"})
    (app / "_internal/a.dll").rename(app / "_internal/A.DLL")
    ui.install_staged(staged, app, quiet)
    now = {rel.lower(): data for rel, data in _content(app).items()}
    assert now == {rel.lower(): data for rel, data in {**NEW, **USER, "notlarim.txt": b"benim", "eklenti/x.dll": b"benim"}.items()}


def test_package_without_that_folder_deletes_nothing(app, tmp_path):
    staged = _write(tmp_path / "tek", {"Capri.exe": b"yeni-exe!"})
    ui.install_staged(staged, app, quiet)
    assert _content(app) == {**OLD, **USER, "Capri.exe": b"yeni-exe!"}


def test_locked_leftover_does_not_stop_the_update(app, staged, monkeypatch, no_wait):
    said = []
    _lock_when(monkeypatch, lambda src, dst: src == app / "_internal/kalan.dll")
    ui.install_staged(staged, app, said.append)
    assert _content(app) == {**NEW, **USER, "_internal/kalan.dll": b"eski-k"}
    assert any("kalan.dll" in line for line in said)


@pytest.mark.parametrize("name", sorted(NEW))
def test_locked_new_file_leaves_the_old_version_whole(app, staged, monkeypatch, no_wait, name):
    """Antivirüs yeni dosyayı tutuyor: eskiden o dosya kayboluyor, bir sonraki açılış yedeğini de siliyordu."""
    before = tree(app)
    _lock_when(monkeypatch, lambda src, dst: src == app / ui._NEW / name)
    with pytest.raises(PermissionError):
        ui.install_staged(staged, app, quiet)
    assert tree(app) == before
    ui.cleanup(app)
    assert tree(app) == before


def test_locked_old_file_leaves_the_old_version_whole(app, staged, monkeypatch, no_wait):
    before = tree(app)
    _lock_when(monkeypatch, lambda src, dst: app / "_internal/z.dll" in (src, dst))
    with pytest.raises(PermissionError):
        ui.install_staged(staged, app, quiet)
    assert tree(app) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows'un paylaşım kilidi")
def test_file_held_open_by_another_program_stops_the_update_safely(app, staged, no_wait):
    before = tree(app)
    with open(app / "_internal/z.dll", "rb"):             # gerçek kilit: silinemez, taşınamaz, adı değişmez
        with pytest.raises(PermissionError):
            ui.install_staged(staged, app, quiet)
        assert file_journal.pending(app, ui.JOB) is None
        assert {k: v for k, v in _content(app).items() if not k.startswith(file_journal.BACKUPS)} == {**OLD, **USER}
    ui.roll_back(app, quiet)
    assert tree(app) == before


def test_disk_without_hard_links_keeps_copies(app, staged, monkeypatch, no_wait):
    def refuse(*_args):
        raise OSError("bu disk desteklemiyor")
    monkeypatch.setattr(os, "link", refuse)
    before = tree(app)
    with monkeypatch.context() as patch:
        _lock_when(patch, lambda src, dst: src == app / ui._NEW / "_internal/z.dll")
        with pytest.raises(PermissionError):
            ui.install_staged(staged, app, quiet)
    assert tree(app) == before
    ui.install_staged(staged, app, quiet)
    assert _content(app) == {**NEW, **USER}


@pytest.mark.parametrize("links", [True, False])
def test_power_cut_at_every_step_leaves_one_whole_version(tmp_path, app, staged, monkeypatch, links):
    if not links:
        monkeypatch.setattr(os, "link", lambda *_a: (_ for _ in ()).throw(OSError("bu disk desteklemiyor")))
    before = tree(app)
    done = tmp_path / "bitmis"
    shutil.copytree(app, done)
    with disk() as count:
        ui.install_staged(staged, done, quiet)
    after = tree(done)
    seen = set()
    for step in range(1, count.steps + 1):
        root = tmp_path / f"k{step}"
        shutil.copytree(app, root)
        with pytest.raises(Cut), disk(step):
            ui.install_staged(staged, root, quiet)
        assert _can_recover(root), f"{step}: Capri açılamaz ya da geri alamaz"
        try:
            with disk(1 + step % 9):
                ui.roll_back(root, quiet)
        except Cut:
            assert _can_recover(root), f"{step}: geri alma da kesilince Capri açılamaz"
        ui.roll_back(root, quiet)
        now = tree(root)
        assert now in (before, after), f"{step}. adımda kesilince karışık sürüm kaldı"
        seen.add(now == after)
        if step % 5 == 0:
            ui.install_staged(staged, root, quiet)
            assert tree(root) == after, "kesintiden sonra güncelleme baştan yapılabilir"
        shutil.rmtree(root)
    assert seen == {True, False}


def _cut_in_the_middle(app, staged):
    """Capri.exe yeni, öteki dosyaların bir bölümü eski kalmış kurulum."""
    trial = app.with_name("dene")
    for step in range(1, 500):
        shutil.copytree(app, trial)
        with pytest.raises(Cut), disk(step):
            ui.install_staged(staged, trial, quiet)
        mixed = (trial / "Capri.exe").read_bytes() == NEW["Capri.exe"] and (trial / "_internal/z.dll").read_bytes() == OLD["_internal/z.dll"]
        if mixed:
            shutil.rmtree(app)
            trial.rename(app)
            return
        shutil.rmtree(trial)
    raise AssertionError("karışık an bulunamadı")


@pytest.fixture
def launched(monkeypatch):
    started = []
    monkeypatch.setattr(ui, "_launch", started.append)
    yield started
    single_instance.release()


def test_next_start_undoes_a_half_update_and_restarts(app, staged, launched):
    before = tree(app)
    _cut_in_the_middle(app, staged)
    assert ui.resume(app) is True
    assert [p.parent for p in launched] == [app]
    assert ui.take_result(app) == {"ok": False, "interrupted": True}
    (app / "portable_cache" / "instance.json").unlink()
    assert tree(app) == before
    assert ui.resume(app) is False and len(launched) == 1, "ikinci açılış olağan sürer"


def test_start_during_an_update_steps_aside(app, staged, launched, monkeypatch):
    _cut_in_the_middle(app, staged)
    middle = tree(app)
    monkeypatch.setattr(single_instance, "acquire", lambda *_a: False)
    assert ui.resume(app) is True and not launched
    assert tree(app) == middle, "süren kuruluma dokunulmaz"


def test_undo_that_stays_locked_is_reported_and_tried_again(app, staged, launched, monkeypatch, no_wait):
    before = tree(app)
    _cut_in_the_middle(app, staged)
    with monkeypatch.context() as patch:
        _lock_when(patch, lambda src, dst: app / "Capri.exe" in (src, dst))
        assert ui.resume(app) is False and not launched, "yeniden başlatma döngüsüne girmez"
    result = ui.take_result(app)
    assert result["stuck"] and "PermissionError" in result["error"]
    assert ui.resume(app) is True
    ui.take_result(app)
    (app / "portable_cache" / "instance.json").unlink()
    assert tree(app) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows'un çalışan program kilidi")
def test_running_program_file_can_be_replaced_and_restored(app, staged, launched):
    """Çalışan Capri.exe'nin üstüne yazılamaz; kurulum da geri alma da onu kenara çekerek tamamlanır."""
    exe = app / "Capri.exe"
    shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE", exe)
    original = exe.read_bytes()
    program = subprocess.Popen([str(exe), "-n", "60", "127.0.0.1"], stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        with pytest.raises(PermissionError):
            os.replace(staged / "BENIOKU.txt", exe)
        journal = file_journal.journal_path(app, ui.JOB)
        with file_journal.guarded(app, ui.JOB, created={}, saved={"Capri.exe": {"to": f"{ui._OLD}/Capri.exe", "size": None}}, log=quiet):
            ui._back_up(exe, app / ui._OLD / "Capri.exe")
            record = journal.read_bytes()
        assert exe.read_bytes() == original and not journal.exists()
        ui._back_up(exe, app / ui._OLD / "Capri.exe")
        journal.write_bytes(record)
        assert ui.resume(app) is True and exe.read_bytes() == original
        ui.install_staged(staged, app, quiet)
        assert exe.read_bytes() == NEW["Capri.exe"] and program.poll() is None
    finally:
        program.kill()
        program.wait()
    ui.roll_back(app, quiet)
    assert not (app / file_journal.BACKUPS).exists(), "kilit kalkınca artık kalmaz"


def test_helper_reports_failure_and_reopens_the_old_version(app, staged, launched, monkeypatch, no_wait):
    before = tree(app)
    monkeypatch.setattr(sys, "executable", str(staged / "Capri.exe"))
    _lock_when(monkeypatch, lambda src, dst: src == app / ui._NEW / "_internal/z.dll")
    args = ["Capri.exe", "--apply-update", "--target", str(app), "--from", "1.0", "--to", "2.0"]
    assert ui.run_helper(args) == 1
    result = ui.take_result(app)
    assert result["ok"] is False and result["to"] == "2.0" and "PermissionError" in result["error"]
    (app / "portable_cache" / "instance.json").unlink()
    assert launched == [app / "Capri.exe"] and tree(app) == before


def test_helper_does_not_touch_files_while_capri_is_open(app, staged, launched, monkeypatch):
    before = tree(app)
    monkeypatch.setattr(sys, "executable", str(staged / "Capri.exe"))
    monkeypatch.setattr(ui, "_lock", lambda *_a: False)
    assert ui.run_helper(["Capri.exe", "--apply-update", "--target", str(app)]) == 1
    assert "açık" in ui.take_result(app)["error"] and tree(app) == before


def test_result_is_reported_once_and_cleaned(tmp_path, monkeypatch):
    monkeypatch.setattr(ui, "STAGING_DIR", tmp_path / "portable_cache" / "update")
    _write(tmp_path, {"portable_cache/update/9.9.9/a": b"x", "x.dll": b"x", "x.dll.capri-old": b"x", "_internal/kayip.dll.capri-old": b"tek",
                      f"portable_cache/{ui.RESULT_FILE}": b'{"ok": true, "to": "9.9.9"}'})
    assert ui.take_result(tmp_path) == {"ok": True, "to": "9.9.9"}
    assert ui.take_result(tmp_path) is None
    assert _content(tmp_path) == {"x.dll": b"x", "_internal/kayip.dll": b"tek"}, "tek kopya silinmez, geri konur"


@pytest.mark.parametrize("result, title", [({"ok": True, "to": "9.9.9"}, "Capri 9.9.9 sürümüne güncellendi"),
                                           ({"ok": False, "interrupted": True}, "Güncelleme yarıda kalmıştı"),
                                           ({"ok": False, "stuck": True, "error": "x"}, "Güncelleme geri alınamadı"),
                                           ({"ok": False, "error": "x"}, "Güncelleme uygulanamadı")])
def test_user_is_told_what_happened(tmp_path, monkeypatch, result, title):
    bridge = make_bridge(tmp_path, monkeypatch)
    said = []
    monkeypatch.setattr(bridge, "_notify", lambda heading, *_a, **_k: said.append(heading))
    monkeypatch.setattr(ui, "take_result", lambda *_a: result)
    bridge._report_update_result()
    assert said == [title]


def test_half_update_is_undone_before_other_modules_load():
    """Karışık sürümde öteki modüller açılmayabilir: geri alma onlardan önce ve yalnızca standart kütüphaneyle çalışmalı."""
    src = Path(ui.__file__).parent
    text = (src / "app_modern.py").read_text(encoding="utf-8")
    assert text.index("update_install.resume()") < text.index("import cloud_models")
    code = ("import sys; before = set(sys.modules); sys.path.insert(0, sys.argv[1]); import update_install; "
            "print(*sorted(m for m in set(sys.modules) - before if 'site-packages' in (getattr(sys.modules[m], '__file__', '') or '')))")
    done = subprocess.run([sys.executable, "-c", code, str(src)], capture_output=True, text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert done.returncode == 0 and done.stdout.strip() == "", done.stdout + done.stderr
