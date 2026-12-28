"""
Capri — Bulut istekleri
=======================
OpenAI, Claude, DeepL ve ek sağlayıcıların ortak istek kuralları:

* `post` modelin reddettiği isteğe bağlı ayarı (sıcaklık, düşünme düzeyi, JSON kipi…) değiştirip ya da çıkarıp yeniden
  dener; işe yarayan biçim oturum boyunca hatırlanır, her pakette iki istek gitmez.
* `check` hatayı sınıflandırır: beklemekle düzelmeyen hata (anahtar, bakiye, kota, kapanmış model) çeviriyi durdurur,
  geçici hata sağlayıcının istediği süre kadar bekletir.
"""
from __future__ import annotations

import re
import time
from email.utils import parsedate_to_datetime
from typing import Any, Dict, Optional, Tuple

import requests

LONG_WAIT = 120.0          # sn: sağlayıcı bundan uzun bekletiyorsa saatlik / günlük kota dolmuştur
STOP_KINDS = ("key", "billing", "quota", "model")


class CloudError(RuntimeError):
    """kind: key, billing, quota, model (çeviri durur) · wait (geçici) · blocked (içerik kuralı) · other."""

    def __init__(self, message: str, kind: str = "other", status: int = 0, retry_after: Optional[float] = None):
        super().__init__(message)
        self.kind, self.status, self.retry_after = kind, status, retry_after

    @property
    def stop(self) -> bool:
        return self.kind in STOP_KINDS


_BILLING = ("insufficient_quota", "credit_balance_exhausted", "spend_limit", "usage_limit_exceeded", "insufficient balance",
            "insufficient credit", "credit balance is too low", "exceeded your current quota", "out of call volume quota",
            "dailylimitexceeded")
_BLOCKED = ("content_filter", "content policy", "content exists risk", "data_inspection_failed", "moderation", "flagged",
            "usage guidelines", "content violat")
_BAD_KEY = ("api key not valid", "invalid api key", "invalid_api_key", "incorrect api key", "api_key_invalid")
_NO_MODEL = ("model_not_found", "model not exist", "unknown model", "invalid model", "not a valid model")


def retry_after(headers: Any) -> Optional[float]:
    """Sağlayıcının istediği bekleme (sn): Retry-After-Ms, Retry-After (saniye ya da tarih)."""
    headers = headers or {}
    try:
        if headers.get("Retry-After-Ms"):
            return max(0.0, float(headers.get("Retry-After-Ms")) / 1000)
        value = headers.get("Retry-After")
        if not value:
            return None
        if re.fullmatch(r"\s*\d+(?:\.\d+)?\s*", value):
            return float(value)
        return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return None


def classify(status: int, body: str, wait: Optional[float] = None) -> str:
    low = (body or "").lower()

    def has(words: Tuple[str, ...]) -> bool:
        return any(w in low for w in words)

    if status in (402, 456) or (status in (400, 403, 429) and has(_BILLING)):      # 456: DeepL aylık kotası
        return "billing"
    if status in (400, 403) and has(_BLOCKED):
        return "blocked"
    if status in (401, 403) or (status == 400 and has(_BAD_KEY)):
        return "key"
    if status == 404 or (status == 400 and has(_NO_MODEL)):
        return "model"
    if status in (408, 429) or status >= 500:
        return "quota" if status == 429 and (wait or 0) > LONG_WAIT else "wait"
    return "other"


def check(resp: Any, label: str) -> None:
    """Başarısız yanıtı CloudError'a çevirir (200'de bir şey yapmaz)."""
    if resp.status_code == 200:
        return
    wait = retry_after(getattr(resp, "headers", None))
    raise CloudError(f"{label} HTTP {resp.status_code}: {resp.text[:160]}", classify(resp.status_code, resp.text, wait),
                     resp.status_code, wait)


# ── Modele göre ayar uyarlama ────────────────────────────────────────────────
# (adres, model) → {ayar: "drop" | yeni ad ya da değer}
_LEARNED: Dict[Tuple[str, str], Dict[str, str]] = {}


def _apply(payload: Dict[str, Any], changes: Dict[str, str]) -> Dict[str, Any]:
    out = dict(payload)
    for name, change in changes.items():
        if name not in out:
            continue
        value = out.pop(name)
        if change == "max_completion_tokens" or change == "max_tokens":
            out[change] = value
        elif change != "drop":
            out[name] = change
    return out


def _change(payload: Dict[str, Any], body: str) -> Optional[Tuple[str, str]]:
    """Hata metninin sözünü ettiği isteğe bağlı ayar ve ne yapılacağı."""
    low = (body or "").lower()
    if "max_tokens" in payload and "max_completion_tokens" in low:
        return "max_tokens", "max_completion_tokens"
    if "max_completion_tokens" in payload and "max_completion_tokens" in low:
        return "max_completion_tokens", "max_tokens"
    if "reasoning_effort" in payload and ("reasoning_effort" in low or "reasoning.effort" in low):
        return "reasoning_effort", "low" if payload["reasoning_effort"] == "none" else "drop"
    if "output_config" in payload and ("output_config" in low or "effort" in low):
        return "output_config", "drop"
    if "temperature" in payload and "temperature" in low:
        return "temperature", "drop"
    if "thinking" in payload and "thinking" in low:
        return "thinking", "drop"
    if "response_format" in payload:                 # JSON kipini tanımayan sunucular nedenini her zaman yazmaz
        return "response_format", "drop"
    return None


def post(url: str, headers: Dict[str, str], payload: Dict[str, Any], timeout: float) -> Any:
    """İsteği gönderir; 400 / 422 yanıtı bir ayar yüzündense ayarı uyarlayıp yeniden dener (en çok 4 kez)."""
    key = (url, str(payload.get("model") or ""))
    changes = dict(_LEARNED.get(key, {}))
    for _ in range(5):
        body = _apply(payload, changes)
        resp = requests.post(url, headers=headers, json=body, timeout=timeout)
        if resp.status_code == 200 and changes:
            _LEARNED[key] = changes
        if resp.status_code not in (400, 422) or classify(resp.status_code, resp.text) != "other":
            return resp
        change = _change(body, resp.text)
        if change is None:
            return resp
        name, action = change
        changes[name] = "drop" if action in changes else action      # iki sınır adı da reddedildiyse sınırsız
    return resp


__all__ = ["CloudError", "LONG_WAIT", "check", "classify", "post", "retry_after"]
