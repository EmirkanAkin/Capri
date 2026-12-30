"""Güvenlik kuralları: indirilen her dosya doğrulanır, oyun klasöründen gelen kayıtlar oyunun dışına dokunamaz, dışarıdan
çalıştırılan programlar tek yerden geçer."""
import io
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import app_modern
import archive_unpack
import backup_system as bs
import bepinex_installer
import cloud_providers
import download
import fallback_font
import file_journal
import fileio
import game_detect
import gpu_runtime
import patch_safety
import processes
import providers
from test_app import make_bridge

SRC = Path(app_modern.__file__).parent
quiet = lambda *_a: None


# ── İndirme ──────────────────────────────────────────────────────────────────
def test_nothing_is_downloaded_without_a_digest(tmp_path):
    asked = []
    opener = lambda url, timeout: asked.append(url) or io.BytesIO(b"x")
    for digest in ("", "sha256:", "abc"):
        with pytest.raises(download.DownloadError, match="özeti yok"):
            download.fetch("https://ornek.invalid/a.zip", tmp_path / "a.zip", digest, opener=opener)
    assert not asked and not list(tmp_path.iterdir())


@pytest.mark.parametrize("url", ["http://ornek.invalid/a", "ftp://ornek.invalid/a", "file:///C:/Windows/win.ini", "a.zip"])
def test_only_https_addresses_are_opened(url):
    with pytest.raises(download.DownloadError, match="Güvenli olmayan"):
        download.open_url(url)


def test_redirect_cannot_leave_https():
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://ornek.invalid/kotu.exe")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(download.DownloadError, match="Güvenli olmayan"):
            download.open_url(f"http://127.0.0.1:{server.server_address[1]}/a")
    finally:
        server.shutdown()


def test_oversized_file_is_cut_and_old_copy_survives(tmp_path):
    target = tmp_path / "a.bin"
    target.write_bytes(b"eski")
    reads = []

    class Endless:
        headers = {}

        def read(self, size):
            reads.append(size)
            return b"x" * size

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    with pytest.raises(download.DownloadError, match="doğrulanamadı"):
        download.fetch("https://ornek.invalid/a", target, "0" * 64, 100, opener=lambda url, timeout: Endless())
    assert len(reads) == 1 and target.read_bytes() == b"eski" and len(list(tmp_path.iterdir())) == 1


def test_every_runtime_package_has_a_pinned_digest():
    names = {name for name, _v, _m in gpu_runtime.PACKAGES + gpu_runtime.CT2_PACKAGES + gpu_runtime.ORT_PACKAGES}
    names.add(gpu_runtime.CUBLAS_PACKAGE[0])
    assert names == set(gpu_runtime.WHEEL_SHA256)
    assert all(re.fullmatch("[0-9a-f]{64}", sha) for sha in gpu_runtime.WHEEL_SHA256.values())
    lock = (SRC.parent / "requirements-lock.txt").read_text(encoding="utf-8")
    assert gpu_runtime.WHEEL_SHA256["numpy"] in lock, "exe'deki numpy ile aynı paket"


def test_cjk_fonts_are_pinned():
    assert set(fallback_font.CJK_FONTS) == {"ja", "zh-CN", "zh-TW", "ko"}
    for font in fallback_font.CJK_FONTS.values():
        folder = font.name[len("NotoSans"):-len("-Regular.otf")]
        assert font.url.endswith(f"/{fallback_font.CJK_COMMIT}/Sans/SubsetOTF/{folder}/{font.name}") and font.size > 1_000_000


def test_downloads_and_programs_go_through_one_door():
    """Yeni kod kendi indirme ya da program çalıştırma yolunu açmasın."""
    allowed = {
        r"urlretrieve|stream=True": {"engine_settings.py"},                       # Ollama'nın kendi ilerleme akışı
        r"subprocess\.(run|call|check_\w+)\(|os\.system\(|os\.popen\(": {"processes.py"},
        r"shell=True": set(),
        r"shutil\.which\(": set(),
        r"os\.startfile\(": {"app_modern.py", "screen_translation.py"},
        r"(?<![.\w])(?:eval|exec)\(|pickle\.loads?\(|yaml\.load\(": set(),
        r"verify=False|CERT_NONE|_create_unverified_context": set(),
    }
    for pattern, files in allowed.items():
        found = {path.name for path in SRC.glob("*.py") if re.search(pattern, re.sub(r"(?m)#.*$", "", path.read_text(encoding="utf-8")))}
        assert found <= files, f"{pattern}: {found - files}"


# ── Oyun klasöründen gelen yollar ────────────────────────────────────────────
@pytest.mark.parametrize("name", ["../a", "a/../../b", "/a", "\\a", "C:/a", "C:a", "\\\\sunucu\\a", "a.txt:gizli", "", ".", "..",
                                  None, 5, "a\0b"])
def test_paths_that_leave_the_folder_are_refused(tmp_path, name):
    assert fileio.safe_rel(name) is None and fileio.inside(tmp_path, name) is None


def test_normal_paths_stay(tmp_path):
    assert fileio.safe_rel("www\\data\\./Haritalar 1..2/ü.json") == "www/data/Haritalar 1..2/ü.json"
    assert fileio.inside(tmp_path, "a/b.txt") == (tmp_path / "a" / "b.txt").resolve()


def _game(tmp_path):
    root = tmp_path / "oyun"
    (root / "_capri_backups").mkdir(parents=True)
    outside = tmp_path / "belgelerim.txt"
    outside.write_bytes(b"benim")
    return root, outside


def test_forged_bepinex_record_cannot_touch_other_files(tmp_path):
    root, outside = _game(tmp_path)
    (tmp_path / "kaynak").mkdir()
    (tmp_path / "kaynak" / "winhttp.dll").write_bytes(b"kotu")
    (root / "winhttp.dll").write_bytes(b"oyun")
    record = {"created": ["../belgelerim.txt", str(outside), 7], "replaced": ["winhttp.dll", "../belgelerim.txt"],
              "backup_dir": "../kaynak"}
    (root / bepinex_installer.MANIFEST).write_text(json.dumps(record), encoding="utf-8")
    assert bepinex_installer.uninstall(root, log=quiet) == 0
    assert outside.read_bytes() == b"benim" and (root / "winhttp.dll").read_bytes() == b"oyun"


def test_forged_backup_record_cannot_touch_other_files(tmp_path):
    root, outside = _game(tmp_path)
    (root / "a.txt").write_bytes(b"asil")
    backup_dir = bs.create_game_backup(root, "unity", [root / "a.txt"], log=quiet)
    path = backup_dir / "manifest.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["created"] = ["../belgelerim.txt", str(outside), None]
    record["files"].append({"rel_path": "../belgelerim.txt", "size": 5, "hash": "x"})
    record["files"].append("bozuk")
    path.write_text(json.dumps(record), encoding="utf-8")
    (root / "a.txt").write_bytes(b"ceviri")
    backup = bs.list_game_backups(root)[0]
    now = outside.stat().st_mtime
    assert bs.capri_changed(backup, root) and bs.written_state(backup, root)
    bs.restore_written(backup, root, now - 60, now + 60, log=quiet)
    ok, _count, message = bs.restore_game_backup(backup, root, log=quiet)
    assert ok, message
    assert (root / "a.txt").read_bytes() == b"asil" and outside.read_bytes() == b"benim"


def test_archive_entry_outside_the_game_is_refused(tmp_path):
    root, outside = _game(tmp_path)
    (root / "Game.rgss3a").write_bytes(b"arsiv")
    with pytest.raises(ValueError, match="Güvensiz"):
        archive_unpack.unpack(root, [root / "Game.rgss3a"], [("../belgelerim.txt", 4, lambda: b"kotu")],
                              backup="_capri_backups/x", manifest="_capri_backups/x.json", extra={}, log=quiet)
    assert outside.read_bytes() == b"benim" and (root / "Game.rgss3a").exists()


@pytest.mark.parametrize("record", ["[]", '"x"', '{"created": ["a.txt"]}', '{"saved": {"a.txt": "b"}}', '{"saved": {"a.txt": {}}}',
                                    '{"created": {"a.txt": "5"}}', '{"trees": {"a": 1}}', '{"texts": {"a.txt": 5}}', "{"])
def test_malformed_journal_is_skipped(tmp_path, record):
    root, _outside = _game(tmp_path)
    (root / "a.txt").write_bytes(b"abc")
    file_journal.journal_path(root, "deneme").write_text(record, encoding="utf-8")
    assert file_journal.recover(root, log=quiet) == []
    assert (root / "a.txt").read_bytes() == b"abc"


def test_backup_follows_a_folder_linked_to_another_drive(tmp_path):
    """Oyunun veri klasörü başka yere bağlanmışsa (junction) yedek doğru yola döner."""
    import _winapi
    root, _outside = _game(tmp_path)
    real = tmp_path / "baska surucu" / "data"
    real.mkdir(parents=True)
    (real / "Map001.json").write_bytes(b"asil")
    _winapi.CreateJunction(str(real), str(root / "data"))
    bs.create_game_backup(root, "rpgmaker", [root / "data" / "Map001.json"], log=quiet, created=[root / "data" / "yeni.json"])
    (root / "data" / "Map001.json").write_bytes(b"ceviri")
    (root / "data" / "yeni.json").write_bytes(b"x")
    assert bs.restore_game_backup(bs.list_game_backups(root)[0], root, log=quiet)[0]
    assert (real / "Map001.json").read_bytes() == b"asil" and not (root / "Map001.json").exists()
    assert not (real / "yeni.json").exists()


# ── Programlar ve klasör açma ────────────────────────────────────────────────
def test_system_tools_come_from_the_system_folder(monkeypatch):
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("SystemRoot", r"C:\baska")
    exe = processes.system_tool("WindowsPowerShell/v1.0/powershell.exe")
    assert exe.is_absolute() and exe.is_file() and "system32" in str(exe).lower()


def test_open_path_never_runs_a_file(tmp_path, monkeypatch):
    bridge, opened = make_bridge(tmp_path, monkeypatch), []
    monkeypatch.setattr(app_modern.os, "startfile", opened.append, raising=False)
    program = tmp_path / "kurulum.exe"
    program.write_bytes(b"MZ")
    assert bridge.open_path(str(program)) and bridge.open_path(str(tmp_path))
    assert opened == [str(tmp_path), str(tmp_path)]
    assert not bridge.open_path(str(tmp_path / "yok.exe")) and len(opened) == 2


# ── CSV ──────────────────────────────────────────────────────────────────────
def test_csv_cells_are_not_formulas_and_come_back_unchanged(tmp_path):
    texts = ["-Merhaba.", "=HYPERLINK(\"http://x\")", "+1", "@ali", "'=zaten", "''-iki", "'tamam'", "düz", "a=b", "\t-x"]
    exported = patch_safety.csv_export({t: t + "!" for t in texts})
    cells = [patch_safety.csv_cell(t) for t in texts]
    assert not any(c[:1] in "=+-@\t" for c in cells) and [patch_safety.csv_text(c) for c in cells] == texts
    result = patch_safety.csv_import(exported, {t: "" for t in texts}, texts, "generic")
    assert not result["unknown"] and {**result["changes"]} == {t: t + "!" for t in texts if t in result["changes"]}
    assert result["changes"]["-Merhaba."] == "-Merhaba.!"
    path = tmp_path / "sozluk.csv"
    path.write_text("kaynak,çeviri\n'-ly,'-ca\nSword,Kılıç\n", encoding="utf-8")
    assert game_detect.parse_glossary_file(path) == [["-ly", "-ca"], ["Sword", "Kılıç"]]


# ── Özel sunucu anahtarı ─────────────────────────────────────────────────────
@pytest.mark.parametrize("url,allowed", [
    ("http://api.ornek.com/v1", False), ("http://8.8.8.8/v1", False), ("https://api.ornek.com/v1", True),
    ("http://localhost:1234/v1", True), ("http://127.0.0.1:1234/v1", True), ("http://192.168.1.20:8000/v1", True),
    ("http://100.64.3.2:8000/v1", True), ("http://sunucum:8000/v1", True), ("http://pc.local/v1", True)])
def test_key_is_not_sent_in_clear_to_the_internet(url, allowed):
    cfg = providers.ProviderConfig()
    cloud_providers.extra(cfg, "custom").update(base_url=url, key="gizli-anahtar")
    if allowed:
        assert cloud_providers._headers(cfg, "custom")["Authorization"]
    else:
        with pytest.raises(app_modern.UserError, match="https"):
            cloud_providers._headers(cfg, "custom")
        cloud_providers.extra(cfg, "custom")["key"] = ""
        assert "Authorization" not in cloud_providers._headers(cfg, "custom")


@pytest.mark.parametrize("kind", ["TIFF", "PPM", "ICO", "PCX", "SGI", "TGA"])
def test_rare_picture_formats_are_not_opened(tmp_path, monkeypatch, kind):
    """Uzantısı .png olan nadir biçimli dosya, Pillow'un az denenmiş okuyucularına ulaşmamalı."""
    import image_text
    import library
    from PIL import Image
    monkeypatch.setattr(library, "ART_DIR", tmp_path / "art")
    path = tmp_path / "title.png"
    Image.new("RGB", (200, 100), "red").save(path, kind)
    assert image_text.load(path) is None
    library._art_url(path, "poster")
    assert not list((tmp_path / "art").glob("*.jpg")), "kapak bu dosyadan üretilmez"


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "WEBP", "BMP", "GIF"])
def test_common_pictures_open_whatever_their_extension(tmp_path, monkeypatch, kind):
    import image_text
    import library
    from PIL import Image
    monkeypatch.setattr(library, "ART_DIR", tmp_path / "art")
    path = tmp_path / "title.png"
    Image.new("RGB", (200, 100), "red").save(path, kind)
    assert image_text.load(path).size == (200, 100)
    assert library._art_url(path, "poster").endswith(".jpg") and list((tmp_path / "art").glob("*.jpg"))
