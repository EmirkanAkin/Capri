"""
Capri — OPUS-MT / NLLB çalışma ortamı
=====================================
Paketlenmiş exe bu kütüphaneleri içermez; gerektiğinde exe'nin yanındaki `runtime/site-packages` klasörüne
kurulur (pip gerekmez; PyPI'daki wheel dosyaları SHA-256 doğrulanıp doğrudan açılır):
- CTranslate2 + sentencepiece (~25 MB): yeni indirilen OPUS-MT / NLLB modelleri bununla işlemcide çalışır.
- NVIDIA cuBLAS (isteğe bağlı, ~550 MB indirme): aynı modeller ekran kartında çalışır.
- PyTorch + Transformers (~3 GB): yalnızca eski (PyTorch biçimli) kurulumlar için.
Kaynak koddan çalışırken kurulu kütüphaneler varsa hiçbir şey indirilmez.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import re
import shutil
import sys
import urllib.parse
import zipfile
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import download
import processes
from fileio import inside
from paths import APP_DIR

RUNTIME_DIR = APP_DIR / "runtime"
SITE_DIR = RUNTIME_DIR / "site-packages"
TORCH_INDEX = "https://download.pytorch.org/whl/torch/"
PYPI_JSON = "https://pypi.org/pypi/{name}/{version}/json"
PY_TAG = f"cp{sys.version_info.major}{sys.version_info.minor}"
# Test edilmiş sürümler (paket, sürüm, içe aktarma adı) — bağımlılıklar önce
PACKAGES: List[Tuple[str, str, str]] = [
    ("typing-extensions", "4.16.0", "typing_extensions"), ("filelock", "4.0.1", "filelock"),
    ("fsspec", "2026.9.0", "fsspec"), ("mpmath", "1.3.0", "mpmath"), ("sympy", "1.14.0", "sympy"),
    ("networkx", "3.6.1", "networkx"), ("markupsafe", "3.0.3", "markupsafe"), ("jinja2", "3.1.6", "jinja2"),
    ("numpy", "2.4.6", "numpy"), ("packaging", "26.3", "packaging"), ("pyyaml", "6.0.3", "yaml"),
    ("regex", "2026.9.10", "regex"), ("tqdm", "4.70.1", "tqdm"), ("colorama", "0.4.6", "colorama"),
    ("huggingface-hub", "0.36.2", "huggingface_hub"), ("tokenizers", "0.22.2", "tokenizers"),
    ("safetensors", "0.8.0", "safetensors"), ("sentencepiece", "0.2.2", "sentencepiece"),
    ("transformers", "4.57.6", "transformers"),
]
# OPUS-MT / NLLB'nin hafif çalışma ortamı: CTranslate2 (~23 MB) + sentencepiece; PyTorch gerekmez, işlemcide int8 hızlıdır
CT2_PACKAGES: List[Tuple[str, str, str]] = [
    ("numpy", "2.4.6", "numpy"), ("pyyaml", "6.0.3", "yaml"), ("sentencepiece", "0.2.2", "sentencepiece"),
    ("ctranslate2", "4.9.1", "ctranslate2"),
]
# Ekran çevirisinin isteğe bağlı ikinci okuyucusu (ocr_pp.py): ~16 MB, işlemcide çalışır
ORT_PACKAGES: List[Tuple[str, str, str]] = [("numpy", "2.4.6", "numpy"), ("onnxruntime", "1.32.0", "onnxruntime")]
# CTranslate2'nin ekran kartında çalışması için NVIDIA cuBLAS (resmî PyPI paketi). Paketten yalnızca gereken iki DLL
# açılır (~770 MB); NVIDIA kartı olmayanlar ve işlemcide yetinenler için hiç indirilmez.
CUBLAS_PACKAGE = ("nvidia-cublas-cu12", "12.9.2.10")
CUBLAS_DLLS = ("cublas64_12.dll", "cublasLt64_12.dll")
CUBLAS_DIR = SITE_DIR / "nvidia" / "cublas" / "bin"
CUBLAS_DOWNLOAD_MB = 553
# Yukarıdaki sürümlerin PyPI'daki Windows / Python 3.11 paketleri. PyPI başka bir dosya gösterse de yalnızca bunlar kurulur.
WHEEL_SHA256: Dict[str, str] = {
    "colorama": "4f1d9991f5acc0ca119f9d443620b77f9d6b33703e51011c16baf57afb285fc6",
    "ctranslate2": "29b882c2b3e30e1a93b06b551263d8e469770ae9d6b1d02d9d5c2a998b304873",
    "filelock": "481a321a27bef441e23c53371c6abc8d7d16e26b97090074ba44f7538a3fd55a",
    "fsspec": "8dd6e646e99ea382bd85f97a45e6b526a442d79423a7dc673f1e2756d05fcb5f",
    "huggingface-hub": "48f0c8eac16145dfce371e9d2d7772854a4f591bcb56c9cf548accf531d54270",
    "jinja2": "85ece4451f492d0c13c5dd7c13a64681a86afae63a5f347908daf103ce6d2f67",
    "markupsafe": "de8a88e63464af587c950061a5e6a67d3632e36df62b986892331d4620a35c01",
    "mpmath": "a0b2b9fe80bbcd81a6647ff13108738cfb482d481d826cc0e02f5b35e5c88d2c",
    "networkx": "d47fbf302e7d9cbbb9e2555a0d267983d2aa476bac30e90dfbe5669bd57f3762",
    "numpy": "1e254a00cdf42b1e4d5b3d68d33af63268d41340d8885df2ab6470f2e1500147",
    "nvidia-cublas-cu12": "623f43027d40d44ceadf0043f002bd25cf353e8f13ce90b9a87057019f560661",
    "onnxruntime": "d7e0c45cc5f456ad7805e6dd256a7662736cda9c2fd17becae194eb3c2f6df72",
    "packaging": "d7193f7c8e4e93f444fde0262bf90af30e16fa0ad0ad44cb553c87339b23cd1c",
    "pyyaml": "9f3bfb4965eb874431221a3ff3fdcddc7e74e3b07799e0e84ca4a0f867d449bf",
    "regex": "ce7c118cb102975f974585688357a717ffbf9dddd64ab0bb1bc93eb5b367cf95",
    "safetensors": "096ec1a98435df7beb08853bb5aa9081a84f23d0adc67ed1a0a10550f608373f",
    "sentencepiece": "70d4ca6f4d06df7f0ccab6fe4f49c8a712c8c8b6847b4f0af9a0e1dbb0e0337e",
    "sympy": "e091cc3e99d2141a0ba2847328f5479b05d94a6635cb96148ccb3f34671bd8f5",
    "tokenizers": "c9ea31edff2968b44a88f97d784c2f16dc0729b8b143ed004699ebca91f05c48",
    "tqdm": "c293e525e6fef9c20e8728fd4612df02a0aa31bb5fe91ecd93e123b1b7bffa73",
    "transformers": "4c9e9de11333ddfe5114bc872c9f370509198acf0b87a832a0ab9458e2bd0550",
    "typing-extensions": "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8",
}
LogFn = Callable[[str], None]
ProgressFn = Callable[[int, int], None]


def _add_dll_dir(path: Path) -> None:
    if path.is_dir() and hasattr(os, "add_dll_directory"):
        os.add_dll_directory(str(path))
        if str(path) not in os.environ.get("PATH", ""):     # CTranslate2 cuBLAS'ı PATH'ten de arar
            os.environ["PATH"] = str(path) + os.pathsep + os.environ.get("PATH", "")


def activate() -> None:
    """Kurulu ortamı içe aktarma yoluna ekler (uygulama açılışında, torch'tan önce çağrılır)."""
    if SITE_DIR.is_dir() and str(SITE_DIR) not in sys.path:
        sys.path.append(str(SITE_DIR))
        importlib.invalidate_caches()
        _add_dll_dir(SITE_DIR / "torch" / "lib")
    if cublas_ready():
        _add_dll_dir(CUBLAS_DIR)


def cublas_ready() -> bool:
    return all((CUBLAS_DIR / name).is_file() for name in CUBLAS_DLLS)


def install_cublas(log: LogFn = print, progress: Optional[ProgressFn] = None) -> None:
    """NVIDIA cuBLAS'ı PyPI'dan (SHA-256 doğrulamalı) indirip yalnızca gereken DLL'leri açar."""
    name, version = CUBLAS_PACKAGE
    target = _fetch_wheel(name, version, log, progress, f"NVIDIA cuBLAS {version}")
    CUBLAS_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target) as zf:
        for member in zf.infolist():
            base = member.filename.rsplit("/", 1)[-1]
            if base in CUBLAS_DLLS:
                with zf.open(member) as src, (CUBLAS_DIR / base).open("wb") as out:
                    shutil.copyfileobj(src, out)
    target.unlink(missing_ok=True)
    if not cublas_ready():
        raise RuntimeError("cuBLAS paketinde beklenen dosyalar yok; kurulmadı.")
    _add_dll_dir(CUBLAS_DIR)
    log("NVIDIA cuBLAS kuruldu: OPUS-MT ve NLLB artık ekran kartında çalışır.")


def _has(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def missing() -> List[str]:
    return [name for name, _v, module in PACKAGES if not _has(module)] + ([] if _has("torch") else ["torch"])


def ready() -> bool:
    return not missing()


def ct2_missing() -> List[str]:
    return [name for name, _v, module in CT2_PACKAGES if not _has(module)]


def ct2_ready() -> bool:
    return not ct2_missing()


def ort_ready() -> bool:
    return all(_has(module) for _name, _v, module in ORT_PACKAGES)


def _nvidia_smi(*args: str) -> str:
    """Sürücünün kendi aracı; yalnızca sürücünün kurulduğu yerlerden çalıştırılır (PATH'e güvenilmez)."""
    places = (processes.system_tool("nvidia-smi.exe"),
              Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "NVIDIA Corporation" / "NVSMI" / "nvidia-smi.exe")
    exe = next((p for p in places if p.is_file()), None)
    return processes.run([exe, *args], timeout=10).stdout if exe else ""


def driver_cuda() -> Optional[Tuple[int, int]]:
    """NVIDIA sürücüsünün desteklediği en yüksek CUDA sürümü; NVIDIA kart yoksa None."""
    try:
        out = _nvidia_smi()
    except (OSError, processes.SubprocessError):
        return None
    match = re.search(r"CUDA (?:UMD )?Version:\s*(\d+)\.(\d+)", out)
    return (int(match.group(1)), int(match.group(2))) if match else None


def nvidia_info() -> Optional[Dict[str, str]]:
    """Kart adı ve belleği (torch yüklemeden, ~50 ms); NVIDIA kart yoksa None."""
    try:
        out = _nvidia_smi("--query-gpu=name,memory.total", "--format=csv,noheader,nounits")
        name, memory = out.splitlines()[0].rsplit(",", 1)
        return {"name": name.replace("NVIDIA ", "").replace("GeForce ", "").strip(),
                "memory": f"{round(int(memory.strip()) / 1024)} GB"}
    except (OSError, processes.SubprocessError, ValueError, IndexError):
        return None


def _version_key(text: str) -> Tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", text))


def pick_torch_wheel(index_html: str, cuda: Optional[Tuple[int, int]]) -> Dict[str, str]:
    """Sürücüye uyan en yeni kararlı torch sürümünü seçer (CUDA yoksa CPU sürümü)."""
    pattern = re.compile(rf'href="([^"]*/(torch-(\d+\.\d+\.\d+)(?:\+|%2B)(cpu|cu\d+)-{PY_TAG}-{PY_TAG}-win_amd64\.whl))([^"]*)"')
    best = None
    for url, name, version, variant, fragment in pattern.findall(index_html):
        if variant == "cpu":
            if cuda:
                continue
        else:
            if not cuda:
                continue
            code = int(variant[2:])
            need = (code // 10, code % 10)
            if need > cuda:
                continue
        key = (_version_key(version), variant != "cpu" and int(variant[2:]))
        if best is None or key > best[0]:
            digest = re.search(r"sha256=([0-9a-fA-F]{64})", fragment)
            if digest:                             # özeti yazmayan paket doğrulanamaz: sıradaki sürüme bakılır
                best = (key, url, name.replace("%2B", "+"), version, variant, digest.group(1).lower())
    if not best:
        raise RuntimeError("Bu sisteme uygun PyTorch sürümü bulunamadı.")
    _key, url, name, version, variant, sha256 = best
    if url.startswith("/"):
        url = "https://download.pytorch.org" + url
    elif not url.startswith("http"):
        url = TORCH_INDEX + url
    host = urllib.parse.urlsplit(url).hostname or ""
    if not host.endswith(".pytorch.org"):
        raise RuntimeError(f"PyTorch listesi beklenmeyen bir adres gösteriyor: {host}")
    return {"url": url.split("#")[0], "name": name, "version": version, "variant": variant, "sha256": sha256}


def pick_pypi_wheel(files: List[Dict[str, object]]) -> Optional[Dict[str, object]]:
    ok = []
    for f in files:
        name = str(f.get("filename", ""))
        if not name.endswith(".whl"):
            continue
        if name.endswith("-none-any.whl") or (("-" + PY_TAG + "-") in name and name.endswith("win_amd64.whl")) \
                or ("-abi3-" in name and name.endswith("win_amd64.whl")):
            ok.append(f)
    ok.sort(key=lambda f: str(f["filename"]).endswith("-none-any.whl"))  # derlenmiş sürüm önce
    return ok[0] if ok else None


def in_mb(progress: Optional[ProgressFn]) -> Optional[ProgressFn]:
    """Arayüz indirmeyi MB olarak gösterir."""
    return (lambda done, total: progress(done >> 20, max(1, total >> 20))) if progress else None


def _fetch_wheel(name: str, version: str, log: LogFn, progress: Optional[ProgressFn] = None, label: str = "") -> Path:
    """Paketi PyPI'dan indirir. Python 3.11'de (paketlenmiş exe) özet Capri'de yazılıdır; başka Python sürümünde o
    sürümün paketi seçilir ve PyPI'nın verdiği özetle doğrulanır."""
    label = label or f"{name} {version}"
    files = json.loads(download.read(PYPI_JSON.format(name=name, version=version))).get("urls", [])
    digest_of = lambda f: str((f.get("digests") or {}).get("sha256") or "").lower()
    pin = WHEEL_SHA256.get(name)
    wheel = next((f for f in files if pin and digest_of(f) == pin), None)
    if wheel is None and (PY_TAG != "cp311" or not pin):
        wheel = pick_pypi_wheel(files)
    if wheel is None:
        raise RuntimeError(f"{name} {version} için Windows paketi bulunamadı.")
    target = RUNTIME_DIR / "downloads" / Path(str(wheel["filename"])).name
    if not download.verified(target, digest_of(wheel)):          # önceki denemeden kalan sağlam dosya yeniden inmez
        download.fetch(str(wheel["url"]), target, digest_of(wheel), int(wheel.get("size") or 0), label=label,
                       progress=in_mb(progress))
        log(f"{label} indirildi ({target.stat().st_size >> 20} MB).")
    return target


def _install_wheel(wheel: Path) -> None:
    """Wheel'i site-packages'a açar (.data/purelib|platlib içeriği köke taşınır)."""
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel) as zf:
        for member in zf.infolist():
            name = member.filename
            parts = name.split("/")
            if len(parts) > 2 and parts[0].endswith(".data"):
                if parts[1] not in ("purelib", "platlib"):
                    continue
                name = "/".join(parts[2:])
            target = inside(SITE_DIR, name)
            if not target or member.is_dir():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, target.open("wb") as out:
                shutil.copyfileobj(src, out)


def estimate_mb(cuda: Optional[Tuple[int, int]]) -> int:
    return 2900 if cuda else 260


def _install_packages(packages: List[Tuple[str, str, str]], log: LogFn, progress: Optional[ProgressFn] = None) -> None:
    """Eksik paketleri PyPI'dan (SHA-256 doğrulamalı) indirip site-packages'a açar."""
    todo = [p for p in packages if not _has(p[2])]
    for index, (name, version, _module) in enumerate(todo, 1):
        target = _fetch_wheel(name, version, log)
        _install_wheel(target)
        target.unlink(missing_ok=True)
        if progress:
            progress(index, len(todo))


def _install_set(packages: List[Tuple[str, str, str]], log: LogFn, progress: Optional[ProgressFn]) -> None:
    _install_packages(packages, log, progress)
    shutil.rmtree(RUNTIME_DIR / "downloads", ignore_errors=True)
    activate()
    importlib.invalidate_caches()


def install_ct2(log: LogFn = print, progress: Optional[ProgressFn] = None) -> None:
    """OPUS-MT / NLLB için hafif ortamı (CTranslate2 + sentencepiece, ~40 MB) kurar."""
    _install_set(CT2_PACKAGES, log, progress)


def install_ort(log: LogFn = print, progress: Optional[ProgressFn] = None) -> None:
    """PP-OCR için ONNX Runtime'ı (~16 MB) kurar."""
    _install_set(ORT_PACKAGES, log, progress)


def partial_download() -> int:
    """Yarım kalmış PyTorch indirmesinin inen baytı; yoksa 0."""
    return sum(part.stat().st_size for part in (RUNTIME_DIR / "downloads").glob("torch-*.part"))


def remove_partial_download() -> None:
    for part in (RUNTIME_DIR / "downloads").glob("torch-*.part"):
        part.unlink(missing_ok=True)


def install(log: LogFn = print, progress: Optional[ProgressFn] = None) -> Dict[str, str]:
    """Eksik paketleri kurar; seçilen torch sürüm bilgisini döndürür."""
    downloads = RUNTIME_DIR / "downloads"
    result: Dict[str, str] = {}
    _install_packages(PACKAGES, log)
    if not _has("torch"):
        cuda = driver_cuda()
        log("NVIDIA ekran kartı: " + (f"CUDA {cuda[0]}.{cuda[1]} destekli sürücü" if cuda else "bulunamadı (CPU sürümü kurulacak)"))
        torch = pick_torch_wheel(download.read(TORCH_INDEX, timeout=60).decode("utf-8", "replace"), cuda)
        log(f"PyTorch {torch['version']} ({torch['variant']}) indiriliyor…")
        target = downloads / torch["name"]
        for old in downloads.glob("torch-*"):          # başka sürümün yarım kalan indirmesi (3 GB'a kadar) artık sürdürülemez
            if old not in (target, download.part_path(target)):
                old.unlink(missing_ok=True)
        if not download.verified(target, torch["sha256"]):
            download.fetch(torch["url"], target, torch["sha256"], label=f"PyTorch {torch['version']}", progress=in_mb(progress),
                           resume=True)
        log("PyTorch kuruluyor (dosyalar açılıyor)…")
        _install_wheel(target)
        target.unlink(missing_ok=True)
        result = torch
    shutil.rmtree(downloads, ignore_errors=True)
    activate()
    importlib.invalidate_caches()
    return result
