"""
Capri — Hataları kullanıcının anlayacağı dile çevirme
=====================================================
`describe_error` bir istisnayı {title, hint, detail, action} sözlüğüne çevirir: ne oldu, ne yapmalı,
teknik ayrıntı ve varsa ilgili sayfaya giden düğme. Teknik metin yalnızca "Ayrıntılar" altında görünür.
"""
from __future__ import annotations

import errno
import socket
import urllib.error
from typing import Any, Dict, Optional

AI_MODULES = {"torch", "transformers", "tokenizers", "safetensors", "sentencepiece", "sacremoses", "huggingface_hub"}
PROVIDERS_ACTION = {"label": "Çeviri motorlarına git", "page": "providers"}
MODELS_ACTION = {"label": "Yerel modellere git", "page": "models"}


class UserError(Exception):
    """Kullanıcıya olduğu gibi gösterilecek, beklenen hata."""


def _result(title: str, hint: str, detail: str, action: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    return {"title": title, "hint": hint, "detail": detail, "action": action}


# Bulut hatasının türü (cloud_request.CloudError.kind) → başlık, öneri
CLOUD_ERRORS = {
    "billing": ("Hesap bakiyesi ya da harcama sınırı doldu",
                "Sağlayıcının sitesinden bakiyeni ve harcama sınırını kontrol et ya da başka bir motor seç; çeviriler kaybolmadı."),
    "quota": ("API kotası doldu",
              "Kullanım sınırı doldu. Biraz bekleyip devam et ya da başka bir anahtar ekle; çeviriler kaybolmadı."),
    "model": ("Seçili model bulunamadı",
              "Model kapatılmış ya da adı yanlış yazılmış olabilir. Çeviri motorları sayfasında Model alanını boşaltırsan "
              "önerilen model kullanılır."),
    "key": ("API anahtarı kabul edilmedi",
            "Anahtar yanlış, süresi dolmuş ya da yetkisiz olabilir. Çeviri motorları sayfasından kontrol et."),
}


def describe_error(exc: BaseException) -> Dict[str, Any]:
    detail = f"{type(exc).__name__}: {exc}"
    text = str(exc).lower()

    known = CLOUD_ERRORS.get(getattr(exc, "kind", None) or "")
    if known:
        return _result(*known, detail, PROVIDERS_ACTION)
    if isinstance(exc, MemoryError) or "out of memory" in text:
        return _result("Bellek yetmedi",
                       "Diğer uygulamaları kapatıp tekrar dene. Sürerse bulut motoruna geç; yapılan çeviriler kaybolmadı.",
                       detail, MODELS_ACTION)
    if isinstance(exc, ImportError):
        module = (getattr(exc, "name", "") or "").split(".")[0]
        if module in AI_MODULES:
            return _result("PyTorch eksik",
                           "OPUS-MT ve NLLB için gereken PyTorch kurulu değil. Yerel Modeller sayfasından tek tıkla kurabilirsin.",
                           detail, MODELS_ACTION)
        return _result("Uygulamanın bir parçası eksik",
                       "Capri paketleme hatası. Son sürümü aynı klasöre aç; ayarların korunur.", detail, {"label": "Güncellemeleri kontrol et", "update": True})
    if any(k in text for k in ("resource_exhausted", "quota", "rate limit", "too many requests", " 429")):
        return _result(*CLOUD_ERRORS["quota"], detail, PROVIDERS_ACTION)
    if any(k in text for k in ("api key", "api_key", "permission_denied", "unauthorized", "invalid_api", " 401", " 403")):
        return _result(*CLOUD_ERRORS["key"], detail, PROVIDERS_ACTION)
    if isinstance(exc, PermissionError):
        return _result("Oyun dosyalarına yazılamadı",
                       "Oyun açıksa kapat. Program Files altındaysa Capri'yi yönetici olarak çalıştır.", detail)
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return _result("Diskte yer kalmadı", "Biraz yer açıp kaldığın yerden devam et.", detail)
    if isinstance(exc, FileNotFoundError):
        return _result("Dosya bulunamadı",
                       "Oyun klasörü taşınmış ya da silinmiş olabilir. Oyun dosyalarını doğrulayıp yeniden dene.", detail)
    if isinstance(exc, (TimeoutError, socket.timeout)) or "timed out" in text or "timeout" in text:
        return _result("Sunucu yanıt vermedi", "Bağlantın yavaş ya da sağlayıcı yoğun olabilir. Biraz sonra tekrar dene.", detail)
    if isinstance(exc, (ConnectionError, urllib.error.URLError)) or any(
            k in text for k in ("connection", "name resolution", "getaddrinfo", "ssl")):
        return _result("İnternet bağlantısı kurulamadı",
                       "Bağlantını kontrol edip kaldığın yerden devam et. Yapılan çeviriler kaybolmadı.", detail)
    return _result("Beklenmeyen bir hata oluştu",
                   "Yapılan çeviriler kaybolmadı. Tekrar dene; sürerse aşağıdaki ayrıntıyı bize ilet.", detail)
