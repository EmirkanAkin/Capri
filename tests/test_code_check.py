"""Otomatik kod denetimi: Python (pyflakes) ve arayüz betikleri (node --check); sürümlerin sabitliği."""
import ast
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
# Testlerde başka dosyadan alınan fixture'lar "kullanılmıyor" görünür; pyflakes onları tanımaz
FIXTURE_NOISE = ("UnusedImport", "RedefinedWhileUnused")


def _messages(path):
    pytest.importorskip("pyflakes")
    from pyflakes import checker
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    found = checker.Checker(ast.parse(source, str(path)), filename=str(path)).messages
    return [f"{path.name}:{m.lineno} {m.message % m.message_args}" for m in found
            if "# noqa" not in lines[m.lineno - 1]
            and not (path.parent.name == "tests" and type(m).__name__ in FIXTURE_NOISE)]


def test_python_sources_have_no_unused_or_undefined_names():
    files = [*(ROOT / "src").rglob("*.py"), *(ROOT / "tests").glob("*.py"), *(ROOT / "bench").glob("*.py"),
             ROOT / "build_exe.py", ROOT / "Capri.pyw"]
    assert len(files) > 100
    assert [line for path in files for line in _messages(path)] == []


def test_interface_scripts_parse():
    node = shutil.which("node")
    if not node:
        pytest.skip("node kurulu değil")
    scripts = sorted((ROOT / "web").rglob("*.js"))
    assert scripts
    for path in scripts:
        done = subprocess.run([node, "--check", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
        assert done.returncode == 0, done.stderr


def _direct(name):
    text = (ROOT / name).read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.startswith(("#", "-r"))]


def test_every_library_is_pinned_with_its_hash():
    import build_exe
    locked = build_exe.locked_versions()
    for name in ("requirements-core.txt", "requirements-dev.txt"):
        for line in _direct(name):
            package, version = line.split("==")
            assert locked[build_exe._package(package)] == version, f"{line}: python build_exe.py --lock"
    rows = [line for line in build_exe.LOCK.read_text(encoding="utf-8").splitlines() if not line.startswith("#")]
    assert len(rows) == len(locked) and all(re.search(r" --hash=sha256:[0-9a-f]{64}$", line) for line in rows)
    for path in ROOT.glob("requirements*.txt"):       # pip, Türkçe Windows'ta satırı görmezse dosyayı cp1254 sanıyor
        assert path.read_text(encoding="utf-8").startswith("# -*- coding: utf-8 -*-"), path.name


def test_libraries_with_known_holes_do_not_come_back():
    """Güvenlik açığı kapanan ilk sürümler (osv.dev); kilit dosyası bunların altına inemez."""
    import build_exe
    from updater import parse_version
    locked = build_exe.locked_versions()
    for name, first_safe in {"pillow": "13.0.0", "certifi": "2026.10.19", "setuptools": "84.1.0"}.items():
        assert parse_version(locked[name]) >= parse_version(first_safe), name


def test_local_model_versions_match_what_the_app_installs():
    import gpu_runtime
    wanted = {name: version for name, version, _module in gpu_runtime.PACKAGES}
    pinned = dict(line.split("==") for line in _direct("requirements.txt") if "==" in line)
    assert pinned["transformers"] == wanted["transformers"] and pinned["sentencepiece"] == wanted["sentencepiece"]
    assert pinned["huggingface_hub"] == wanted["huggingface-hub"]
    assert "numpy==" + wanted["numpy"] in _direct("requirements-core.txt")


def _allowed(handler, lines):
    """Geniş `except`: ya iz bırakır (swallowed.note, traceback, hatayı kullanma, yeniden verme) ya da nedeni yazılıdır."""
    names = {n.id for n in ast.walk(handler.type) if isinstance(n, ast.Name)} if handler.type else {"Exception"}
    if not names & {"Exception", "BaseException"} or "#" in lines[handler.lineno - 1] or "#" in lines[handler.lineno]:
        return True
    body = ast.unparse(ast.Module(handler.body, []))
    return bool(re.search(r"swallowed\.note|traceback\.", body) or (handler.name and re.search(rf"\b{handler.name}\b", body))
                or any(isinstance(n, ast.Raise) for n in ast.walk(handler)))


def test_broad_excepts_leave_a_trace():
    """"Neden boş çıktı" sorusu günlükten yanıtlanabilsin (bkz. swallowed.py)."""
    silent = []
    for path in (ROOT / "src").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        silent += [f"{path.name}:{node.lineno}" for node in ast.walk(ast.parse(text))
                   if isinstance(node, ast.ExceptHandler) and not _allowed(node, lines)]
    assert silent == []
    for code, good in (("try:\n    a()\nexcept Exception:\n    pass\n", False), ("try:\n    a()\nexcept Exception:   # neden\n    pass\n", True),
                       ("try:\n    a()\nexcept:\n    b = 1\n", False), ("try:\n    a()\nexcept OSError:\n    pass\n", True),
                       ("try:\n    a()\nexcept Exception as e:\n    log(e)\n", True), ("try:\n    a()\nexcept Exception as e:\n    pass\n", False)):
        assert _allowed(ast.parse(code).body[0].handlers[0], code.splitlines()) is good, code


def test_workflows_use_fixed_tools():
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        text = path.read_text(encoding="utf-8")
        used = re.findall(r"uses: (\S+)", text)
        assert used and all(re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", item) for item in used), path.name
        installs = re.findall(r"pip install (.+)", text)
        assert all(line.startswith("--require-hashes -r requirements-lock.txt") for line in installs), path.name
        assert installs or path.name == "audit.yml"
        assert text.count("persist-credentials: false") == text.count("actions/checkout@") and "cache:" not in text.replace("pip önbelleği", "") \
            or path.name == "test.yml", path.name
        for command in re.findall(r"^\s*(?:- )?run: (?!\|)(.+)", text, re.M):
            assert "${{" not in command, f"{path.name}: dışarıdan gelen metin komuta gömülmez, ortam değişkeniyle verilir"


def test_only_the_job_that_installs_nothing_can_write_to_the_repository():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    jobs = dict(re.findall(r"^  (test|build|publish):\n(.*?)(?=^  \w|\Z)", text.split("\njobs:\n")[1], re.M | re.S))
    assert set(jobs) == {"test", "build", "publish"} and "\npermissions: {}\n" in text
    for name in ("test", "build"):
        assert re.findall(r": write", jobs[name]) == [] and "contents: read" in jobs[name], name
    assert "contents: write" in jobs["publish"] and "attest-build-provenance@" in jobs["publish"]
    assert "pip " not in jobs["publish"] and "checkout@" not in jobs["publish"] and "secrets." not in jobs["publish"]
    assert "secrets." not in jobs["test"], "imza yalnızca derlemede"


def test_audit_reports_known_holes_once(monkeypatch):
    import io
    import json
    import urllib.request

    import build_exe
    holes = {"GHSA-a": {"aliases": ["CVE-1"], "summary": "Taşma"}, "PYSEC-1": {"aliases": ["GHSA-a", "CVE-1"]},
             "GHSA-b": {"aliases": ["CVE-2"]}, "GHSA-c": {"aliases": [], "withdrawn": "2026-01-01"}}

    def answer(request, timeout):
        if request.full_url.endswith("/querybatch"):
            asked = json.loads(request.data)["queries"]
            assert asked[0] == {"package": {"name": "demo", "ecosystem": "PyPI"}, "version": "1.0"}
            return io.BytesIO(json.dumps({"results": [{"vulns": [{"id": i} for i in holes]}, {}]}).encode())
        return io.BytesIO(json.dumps(holes[request.full_url.rsplit("/", 1)[1]]).encode())
    monkeypatch.setattr(urllib.request, "urlopen", answer)
    monkeypatch.setattr(build_exe, "locked_versions", lambda: {"demo": "1.0", "temiz": "2.0"})
    monkeypatch.setattr(build_exe, "NOT_AFFECTED", {"CVE-2": "kullanılmıyor"})
    assert build_exe.known_holes() == ["demo 1.0: GHSA-a Taşma"]


def test_build_stops_when_a_library_differs(monkeypatch):
    import build_exe
    have = dict(build_exe.locked_versions())
    monkeypatch.setattr(build_exe, "installed_versions", lambda: have)
    build_exe.check_environment()
    have["pillow"] = "0.0.1"
    with pytest.raises(SystemExit, match="pillow 0.0.1"):
        build_exe.check_environment()


def test_exe_carries_name_and_version():
    pytest.importorskip("PyInstaller")
    import build_exe
    from PyInstaller.utils.win32 import versioninfo
    info = eval(build_exe.version_resource("1.2.3"), vars(versioninfo))      # noqa: S307 — kendi ürettiğimiz metin
    text = str(info)
    assert "Capri.exe" in text and "'ProductVersion', '1.2.3'" in text and info.ffi.fileVersionMS == (1 << 16 | 2)
    assert "KALDIRMA" in build_exe.README and "Kimlik Bilgisi" in build_exe.README


def test_css_braces_match():
    """Fazladan bir "}" yüzünden tarayıcı sonraki kuralı sessizce atıyordu."""
    for path in (ROOT / "web").glob("*.css"):
        text = re.sub(r"/\*.*?\*/|\"[^\"\n]*\"|'[^'\n]*'", lambda m: "\n" * m.group().count("\n"), path.read_text(encoding="utf-8"), flags=re.S)
        depth = 0
        for number, line in enumerate(text.split("\n"), 1):
            for char in line:
                depth += {"{": 1, "}": -1}.get(char, 0)
                assert depth >= 0, f"{path.name}:{number}: fazladan }}"
        assert depth == 0, f"{path.name}: kapanmamış {{"
