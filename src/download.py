"""
Capri — İnternetten dosya indirme
=================================
Capri'nin çalıştırdığı ya da oyuna koyduğu her dosya (güncelleme paketi, araçlar, kitaplıklar, modeller, yazı tipleri)
buradan iner. Kurallar tek yerdedir:

- SHA-256 özeti zorunludur; özeti bilinmeyen dosya hiç indirilmez.
- Bağlantı yalnızca https'tir, yönlendirme de https dışına çıkamaz (bu bilgisayardaki test sunucusu hariç).
- Dosya önce `.part` adıyla yazılır; boyutu ve özeti tutarsa diske işlenip (fsync) yerine konur, tutmazsa silinir.
- Beklenenden büyük gelen dosya bitmesi beklenmeden kesilir.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import ssl
import threading
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from user_errors import UserError

ProgressFn = Callable[[int, int], None]      # (inen bayt, toplam bayt)
HEADERS = {"User-Agent": "Capri"}
CHUNK = 1 << 20
MAX_BYTES = 8 << 30                          # boyutu bilinmeyen dosyada üst sınır
_LOOPBACK = ("127.0.0.1", "localhost", "::1")
_lock = threading.Lock()
_opener: Optional[urllib.request.OpenerDirector] = None


class DownloadError(UserError, RuntimeError):
    """İndirilen dosya eksik, bozuk ya da güvenilmez; hiçbir dosyanın yerine konmadı."""


class DownloadCancelled(Exception):
    """Kullanıcı indirmeyi durdurdu."""


def check_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in _LOOPBACK):
        raise DownloadError(f"Güvenli olmayan indirme adresi: {url}")


class _HttpsRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _tls() -> ssl.SSLContext:
    """Windows'un sertifikaları (kurum ve antivirüs kökleri dahil) ile certifi'ninkiler birlikte."""
    context = ssl.create_default_context()
    with contextlib.suppress(ImportError, OSError, ssl.SSLError):
        import certifi
        context.load_verify_locations(certifi.where())
    return context


def open_url(url: str, timeout: float = 60) -> Any:
    global _opener
    check_url(url)
    with _lock:
        if _opener is None:
            _opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_tls()), _HttpsRedirects())
    return _opener.open(urllib.request.Request(url, headers=HEADERS), timeout=timeout)


def read(url: str, limit: int = 32 << 20, timeout: float = 30) -> bytes:
    """Küçük bir belgeyi (paket listesi gibi) belleğe okur. İçeriğine güvenilmez: oradan seçilen dosya da doğrulanır."""
    with open_url(url, timeout) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise DownloadError(f"Beklenenden büyük yanıt: {url}")
    return data


def file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def verified(path: Path, sha256: str, size: int = 0) -> bool:
    """Dosya yerinde ve beklenen dosyanın ta kendisi mi?"""
    path = Path(path)
    if not path.is_file() or (size and path.stat().st_size != size):
        return False
    return file_sha256(path) == sha256.lower()


def _dots(number: int) -> str:
    return f"{number:,}".replace(",", ".")


def fetch(url: str, target: Path, sha256: str, size: int = 0, *, label: str = "", progress: Optional[ProgressFn] = None,
          cancel: Optional[threading.Event] = None, opener: Optional[Callable[..., Any]] = None) -> Path:
    """url'yi indirir, doğrular ve target'a koyar. size bilinmiyorsa 0 verilir. opener(url, timeout): testler için."""
    target = Path(target)
    label = label or target.name
    want = sha256.strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", want):
        raise DownloadError(f"{label} için SHA-256 özeti yok; güvenlik nedeniyle indirilmedi.")
    check_url(url)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    hasher, done = hashlib.sha256(), 0
    try:
        with (opener or open_url)(url, timeout=60) as response, open(part, "wb") as out:
            total = size or int((getattr(response, "headers", None) or {}).get("Content-Length") or 0)
            while True:
                if cancel is not None and cancel.is_set():
                    raise DownloadCancelled()
                chunk = response.read(CHUNK)
                if not chunk:
                    break
                done += len(chunk)
                if done > (total or MAX_BYTES):
                    break
                out.write(chunk)
                hasher.update(chunk)
                if progress:
                    progress(done, total or done)
            out.flush()
            os.fsync(out.fileno())
        if total and done < total:
            raise DownloadError(f"İndirme yarım kaldı ({_dots(done)} / {_dots(total)} bayt). İnternet bağlantını kontrol "
                                "edip tekrar dene.")
        if done > (total or MAX_BYTES) or hasher.hexdigest() != want:
            raise DownloadError(f"{label} doğrulanamadı (eksik ya da bozuk indi); kurulmadı. Tekrar dene.")
        os.replace(part, target)
    finally:
        part.unlink(missing_ok=True)
    return target


__all__ = ["DownloadError", "DownloadCancelled", "check_url", "fetch", "file_sha256", "open_url", "read", "verified"]
