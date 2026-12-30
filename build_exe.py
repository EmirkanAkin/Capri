"""
Capri — Taşınabilir (portable) Windows sürümü derleme betiği
============================================================
Kullanım:
    python build_exe.py                          # dist/Capri klasörünü üretir
    python build_exe.py --zip                    # + GitHub sürümüne eklenecek Capri-win64.zip
    python build_exe.py --zip --out D:/Surumler --repo kullanici/Capri
    python build_exe.py --check-tag v1.0.1       # etiket APP_VERSION ile aynı mı (GitHub Actions)
    python build_exe.py --notes notlar.md        # sürüm açıklaması (uygulamadaki kısa liste)
    python build_exe.py --lock                   # requirements-lock.txt'yi bu makinede kurulu sürümlerden yeniler
    python build_exe.py --audit                  # kilit dosyasındaki kütüphanelerin bilinen açığı var mı (osv.dev)

Aynı kaynak hep aynı kütüphanelerle derlenir: sürümler ve dosya özetleri requirements-lock.txt'dedir, kurulu bir
kütüphane ondan farklıysa derleme durur (pip install --require-hashes -r requirements-lock.txt).

Kod imzalama: CAPRI_SIGN_PFX (.pfx yolu) ve CAPRI_SIGN_PASSWORD tanımlıysa Capri.exe imzalanır (signtool gerekir).

Çıktı kurulum gerektirmez: klasörü istediğin yere kopyalayıp Capri.exe'yi çalıştırırsın. Ayarlar,
önbellekler, modeller ve yerel model ortamı exe'nin yanında tutulur. PyTorch/Transformers pakete
girmez (≈3 GB); yerel model istendiğinde uygulama içinden kurulur (gpu_runtime.py).

Güncelleme kaynağı: --repo verilmezse git'in "origin" adresinden (github.com/kullanici/depo) okunur ve
exe'ye gömülür; kullanıcılar uygulamada yalnızca "Güncellemeleri kontrol et"e basar.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from importlib import metadata
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
SRC = APP_DIR / "src"
DIST = APP_DIR / "dist"
NAME = "Capri"
sys.path.insert(0, str(SRC))
# Yerel model ortamı uygulama içinden kurulur; pakete girmez
EXCLUDES = ["torch", "torchvision", "torchaudio", "transformers", "tokenizers", "safetensors", "sentencepiece", "ctranslate2",
            "sacremoses", "huggingface_hub", "accelerate", "sympy", "networkx", "jinja2", "mpmath",
            "matplotlib", "scipy", "pandas", "cv2", "tkinter", "IPython", "pytest", "numpy.testing"]
HIDDEN = ["webview", "webview.platforms.edgechromium", "webview.platforms.winforms", "clr", "UnityPy", "pylocres",
          "mss", "rpycdec", "numpy", "requests", "zstandard", "zstandard.backend_c",
          # İsteğe bağlı indirilen Unity bileşen okuyucusu (tools/typetree) dışarıdan bunlarla yüklenir
          "unity_typed", "unity_naninovel", "ctypes", "ctypes.wintypes", "platform", "dataclasses", "UnityPy.helpers.TypeTreeNode"]
DATA = ["web", "assets", "data"]
LOCK = APP_DIR / "requirements-lock.txt"
TIMESTAMP_URL = "http://timestamp.digicert.com"


def version() -> str:
    return re.search(r'APP_VERSION = "([^"]+)"', (SRC / "app_modern.py").read_text(encoding="utf-8")).group(1)


def _package(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def locked_versions() -> dict:
    """requirements-lock.txt'deki {paket: sürüm}."""
    return {_package(name): ver for name, ver in re.findall(r"^([\w.-]+)==(\S+)", LOCK.read_text(encoding="utf-8"), re.M)}


# Capri'yi etkilemeyen açıklar ve nedenleri: {kimlik: neden}
NOT_AFFECTED = {"GHSA-rr9w-vmjp-9cg9": "Pillow ImageMath: Capri kullanmıyor"}


def known_holes() -> list:
    """Kilit dosyasındaki sürümlerin osv.dev'deki açıkları: ["paket sürüm: kimlik özet"]."""
    import urllib.request

    def ask(path: str, body: object = None) -> dict:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"https://api.osv.dev/v1/{path}", data, {"Content-Type": "application/json", "User-Agent": "Capri"})
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)

    locked = list(locked_versions().items())
    answer = ask("querybatch", {"queries": [{"package": {"name": name, "ecosystem": "PyPI"}, "version": ver} for name, ver in locked]})
    if len(answer.get("results") or []) != len(locked):
        raise RuntimeError("osv.dev beklenen yanıtı vermedi")
    found = {}
    for (name, ver), result in zip(locked, answer["results"]):
        for item in result.get("vulns") or []:
            hole = ask(f"vulns/{item['id']}")
            same = {item["id"], *(hole.get("aliases") or [])}             # aynı açık birkaç kimlikle kayıtlıdır
            if not same & set(NOT_AFFECTED) and "withdrawn" not in hole:
                found.setdefault((name, min(same)), f"{name} {ver}: {item['id']} {hole.get('summary') or ''}".strip())
    return list(found.values())


def installed_versions() -> dict:
    return {_package(d.metadata["Name"]): d.version for d in metadata.distributions() if d.metadata["Name"]}


def check_environment() -> None:
    """Kurulu kütüphaneler kilit dosyasından farklıysa durur: aynı kaynaktan hep aynı paket çıksın."""
    have = installed_versions()
    wrong = [f"{name} {have.get(name, 'yok')} (olması gereken {ver})" for name, ver in locked_versions().items() if have.get(name) != ver]
    if wrong:
        sys.exit("Kütüphaneler requirements-lock.txt ile aynı değil:\n  " + "\n  ".join(wrong)
                 + "\nKur: pip install --require-hashes -r requirements-lock.txt")


def write_lock() -> None:
    """Doğrudan ve dolaylı bütün kütüphaneler, kesin sürüm ve dosya özetiyle. Dolaylı olanlarda bu makinede kurulu
    (testlerin geçtiği) sürüm alınır; pip hiçbir şey kurmaz, yalnızca çözer."""
    with tempfile.TemporaryDirectory(prefix="capri_lock_") as temp:
        limits, report = Path(temp) / "limits.txt", Path(temp) / "report.json"
        limits.write_text("".join(f"{name}=={ver}\n" for name, ver in installed_versions().items() if "+" not in ver), encoding="utf-8")
        subprocess.run([sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed", "--quiet", "--report", str(report),
                        "-r", str(APP_DIR / "requirements-dev.txt"), "-c", str(limits)], check=True)
        items = json.loads(report.read_text(encoding="utf-8"))["install"]
    rows = sorted((_package(i["metadata"]["name"]), i["metadata"]["version"], i["download_info"]["archive_info"]["hashes"]["sha256"])
                  for i in items)
    LOCK.write_text("# -*- coding: utf-8 -*-\n# python build_exe.py --lock ile üretilir, elle düzenlenmez. Windows 64 bit, Python 3.11.\n"
                    "# pip install --require-hashes -r requirements-lock.txt\n"
                    + "".join(f"{name}=={ver} --hash=sha256:{digest}\n" for name, ver, digest in rows), encoding="utf-8", newline="\n")
    print(f"{LOCK.name}: {len(rows)} paket")


def commit_time() -> str:
    """Derlenen kaynağın tarihi: exe'ye derleme anı yerine bu yazılır, aynı kaynak hep aynı dosyayı üretir."""
    done = subprocess.run(["git", "log", "-1", "--format=%ct"], cwd=str(APP_DIR), capture_output=True, text=True)
    return done.stdout.strip() if done.returncode == 0 and done.stdout.strip() else "1700000000"


def version_resource(ver: str) -> str:
    """Capri.exe'nin Özellikler → Ayrıntılar bilgisi (PyInstaller sürüm dosyası)."""
    numbers = tuple(int(n) for n in (ver.split(".") + ["0"] * 4)[:4])
    texts = {"CompanyName": "EmirkanAkin", "FileDescription": "Capri", "FileVersion": ver, "InternalName": NAME,
             "LegalCopyright": "MIT", "OriginalFilename": f"{NAME}.exe", "ProductName": NAME, "ProductVersion": ver}
    rows = ", ".join(f"StringStruct({key!r}, {value!r})" for key, value in texts.items())
    return (f"VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0x0, OS=0x40004, "
            "fileType=0x1, subtype=0x0, date=(0, 0)),\n"
            f"  kids=[StringFileInfo([StringTable('040904B0', [{rows}])]),\n"
            "        VarFileInfo([VarStruct('Translation', [1033, 1200])])])\n")


README = f"""Capri — taşınabilir sürüm

Kurulum gerekmez: Capri.exe'yi çalıştır. Klasörü istediğin yere taşıyabilirsin.
Ayarlar, sözlükler, önbellekler ve modeller bu klasörde (data, portable_cache, model, runtime) tutulur.
Yerel modeller (OPUS-MT, NLLB) ilk kullanımda uygulama içinden indirilir.
Güncellemeler: üst çubuktaki indirme simgesi → Güncellemeleri kontrol et.
Gerekli: Windows 10/11 64 bit ve Microsoft Edge WebView2 (Windows 11'de yüklü gelir).

KALDIRMA
1. Oyunları eski hâline döndürmek istiyorsan önce Capri'nin Yedekler sayfasından geri yükle. Yedekler oyunların
   kendi klasöründedir (_capri_backups); çeviri kalsın istiyorsan bu adımı atla.
2. API anahtarı kaydettiysen Çeviri motorları sayfasından sil. Anahtarlar bu klasörde değil, Windows'un Kimlik Bilgisi
   Yöneticisi'ndedir (oradan da silinebilir: "{NAME}" ile başlayan kayıtlar).
3. Capri'yi kapat ve bu klasörü sil. Capri kayıt defterine program kaydı yazmaz, Windows ile açılmaz.
"""


def find_signtool() -> str:
    tool = shutil.which("signtool")
    if tool:
        return tool
    kits = sorted(Path(r"C:\Program Files (x86)\Windows Kits\10\bin").glob("*/x64/signtool.exe"))
    if kits:
        return str(kits[-1])
    raise RuntimeError("signtool bulunamadı (Windows SDK ile gelir).")


def sign(exe: Path) -> bool:
    """Sertifika tanımlıysa exe'yi imzalar; tanımlı değilse imzasız devam eder."""
    pfx = os.environ.get("CAPRI_SIGN_PFX")
    if not pfx:
        print("İmzalama atlandı (CAPRI_SIGN_PFX tanımlı değil).")
        return False
    subprocess.run([find_signtool(), "sign", "/fd", "SHA256", "/f", pfx, "/p", os.environ.get("CAPRI_SIGN_PASSWORD", ""),
                    "/tr", TIMESTAMP_URL, "/td", "SHA256", str(exe)], check=True)
    print(f"İmzalandı: {exe}")
    return True


def whats_new_version() -> str:
    tree = ast.parse((SRC / "app_modern.py").read_text(encoding="utf-8"))
    return next((ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                 and getattr(n.targets[0], "id", "") == "WHATS_NEW_VERSION"), "")


def release_notes() -> str:
    """Sürüm açıklaması: uygulamadaki kısa "Bu sürümde" listesi. Eski sürümler bu metni olduğu gibi gösterir, düz kalmalı."""
    tree = ast.parse((SRC / "app_modern.py").read_text(encoding="utf-8"))
    items = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "WHATS_NEW")
    return "".join(f"- {item}\n" for item in items)


def build(repo: str) -> Path:
    check_environment()
    build_dir = APP_DIR / "build"
    build_dir.mkdir(exist_ok=True)
    (build_dir / "version_info.txt").write_text(version_resource(version()), encoding="utf-8")
    (build_dir / "build_info.json").write_text(json.dumps({"repo": repo, "version": version()}), encoding="utf-8")
    args = [sys.executable, "-m", "PyInstaller", f"--name={NAME}", "--onedir", "--windowed", "--noconfirm", "--clean",
            f"--icon={APP_DIR / 'assets' / 'capri.ico'}", f"--version-file={build_dir / 'version_info.txt'}", f"--distpath={DIST}", f"--workpath={build_dir}",
            f"--specpath={build_dir}", f"--paths={SRC}", "--collect-submodules=winrt", "--collect-submodules=rpycdec", "--collect-all=UnityPy", "--collect-data=webview",
            "--copy-metadata=pywebview", f"--add-data={build_dir / 'build_info.json'};."]
    args += [f"--add-data={APP_DIR / item};{item}" for item in DATA]
    args += [f"--hidden-import={m}" for m in HIDDEN] + [f"--exclude-module={m}" for m in EXCLUDES]
    args.append(str(SRC / "app_modern.py"))
    print("PyInstaller çalışıyor…")
    subprocess.run(args, cwd=str(APP_DIR), check=True, env={**os.environ, "PYTHONHASHSEED": "1", "SOURCE_DATE_EPOCH": commit_time()})
    out = DIST / NAME
    sign(out / f"{NAME}.exe")
    (out / "BENIOKU.txt").write_text(README, encoding="utf-8")
    print(f"Derleme tamam: {out} · güncelleme kaynağı: {repo or 'YOK (--repo ile ver)'}")
    return out


def make_zip(folder: Path, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{NAME}-win64.zip"   # sabit ad: .../releases/latest/download/Capri-win64.zip
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(folder.rglob("*")):
            if path.is_file() and "__pycache__" not in path.parts:
                zf.write(path, Path(NAME) / path.relative_to(folder))
    print(f"Sürüm paketi: {target} ({target.stat().st_size >> 20} MB)")
    return target


if __name__ == "__main__":
    if "--check-tag" in sys.argv:
        tag = sys.argv[sys.argv.index("--check-tag") + 1]
        if tag.lstrip("v") != version():
            sys.exit(f"Etiket {tag} ile APP_VERSION {version()} farklı.")
        if whats_new_version() != version():
            sys.exit(f"WHATS_NEW ({whats_new_version() or 'sürümsüz'}) bu sürüm için yazılmamış: sürüm notu eski kalır. "
                     "app_modern.py'deki WHATS_NEW listesini ve WHATS_NEW_VERSION'ı güncelle.")
        sys.exit(0)
    if "--lock" in sys.argv:
        write_lock()
        sys.exit(0)
    if "--audit" in sys.argv:
        holes = known_holes()
        sys.exit("Bilinen açığı olan kütüphaneler:\n  " + "\n  ".join(holes) if holes else 0)
    if "--notes" in sys.argv:
        Path(sys.argv[sys.argv.index("--notes") + 1]).write_text(release_notes(), encoding="utf-8")
        sys.exit(0)
    import updater
    repo = sys.argv[sys.argv.index("--repo") + 1] if "--repo" in sys.argv else updater.repo_from_git(APP_DIR)
    folder = build(repo)
    if "--zip" in sys.argv:
        out = Path(sys.argv[sys.argv.index("--out") + 1]) if "--out" in sys.argv else DIST
        make_zip(folder, out)
    shutil.rmtree(APP_DIR / "build", ignore_errors=True)
