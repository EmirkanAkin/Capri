"""
Capri — Bulut modelleri tablosu
===============================
Sağlayıcıların model adları, kapanış tarihleri, fiyatları ve kabul ettikleri ayarlar yalnızca burada durur. Bir
sağlayıcı model kapattığında ya da fiyat değiştirdiğinde yalnızca bu dosya güncellenir.

* `current` kapanmış bir model adını yerine geçenle değiştirir; kayıtlı eski ad çeviriyi durdurmaz.
* `closing_note` kapanışa az kala gösterilecek uyarıyı verir.
* `price` maliyet tahmini içindir (progress.estimate_cost).
* `openai_options` / `claude_options` modele uygun istek ayarlarını verir.

Kaynak: sağlayıcıların kapanış ve fiyat sayfaları, son bakış 2026-12-27.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Dict, Optional, Tuple

# Model seçilmemişse kullanılan model
DEFAULTS = {"openai": "gpt-6-luna", "anthropic": "claude-haiku-5-5", "deepseek": "deepseek-flash"}
WARN_DAYS = 30

# Sağlayıcı → {model: (kapanış günü, yerine geçen)}. Yerine geçen, sağlayıcının önerisidir; öneri eskisinden pahalıysa
# aynı ailenin daha ucuz modeli seçilir (kullanıcı farkında olmadan daha çok ödemesin). Gemini'de ucuz aileden yalnızca
# 3.5-flash-lite açık kalıyor: ücretli anahtarda biraz pahalıdır, ücretsiz kotası sürer.
CLOSING: Dict[str, Dict[str, Tuple[date, str]]] = {
    "openai": {
        "gpt-4.1-nano": (date(2026, 10, 23), "gpt-6-luna"),
        "gpt-5": (date(2026, 12, 11), "gpt-6.1-terra"),
        "gpt-5-mini": (date(2026, 12, 11), "gpt-6-luna"),
        "gpt-5-nano": (date(2026, 12, 11), "gpt-6-luna"),
        "gpt-4o": (date(2027, 1, 14), "gpt-6-luna"),
        "gpt-4o-mini": (date(2027, 1, 14), "gpt-6-luna"),
        "gpt-4.1": (date(2027, 1, 14), "gpt-6-luna"),
        "gpt-4.1-mini": (date(2027, 1, 14), "gpt-6-luna"),
    },
    "anthropic": {
        "claude-3-sonnet": (date(2025, 7, 21), "claude-sonnet-5-6"),
        "claude-3-5-sonnet": (date(2025, 10, 28), "claude-sonnet-5-6"),
        "claude-3-opus": (date(2026, 1, 5), "claude-opus-5-6"),
        "claude-3-7-sonnet": (date(2026, 2, 19), "claude-sonnet-5-6"),
        "claude-3-5-haiku": (date(2026, 2, 19), "claude-haiku-5-5"),
        "claude-3-haiku": (date(2026, 4, 20), "claude-haiku-5-5"),
        "claude-opus-4": (date(2026, 6, 15), "claude-opus-5-6"),
        "claude-opus-4-0": (date(2026, 6, 15), "claude-opus-5-6"),
        "claude-sonnet-4": (date(2026, 6, 15), "claude-sonnet-5-6"),
        "claude-sonnet-4-0": (date(2026, 6, 15), "claude-sonnet-5-6"),
        "claude-opus-4-1": (date(2026, 8, 5), "claude-opus-5-6"),
        "claude-sonnet-4-5": (date(2026, 11, 30), "claude-sonnet-5-6"),
        "claude-opus-4-5": (date(2027, 1, 22), "claude-opus-5-6"),
    },
    "deepseek": {
        "deepseek-chat": (date(2026, 7, 24), "deepseek-flash"),
        "deepseek-reasoner": (date(2026, 7, 24), "deepseek-flash"),
        "deepseek-v4-flash": (date(2026, 9, 10), "deepseek-flash"),
    },
    "gemini": {
        "gemini-3.1-flash-lite": (date(2027, 5, 7), "gemini-3.5-flash-lite"),
    },
}

# Sağlayıcı → {model: (giriş, çıkış)}, USD / 1M token. DeepSeek'te yoğun saat fiyatı (diğer saatlerde yarısı);
# Gemini'de ücretli katman (ücretsiz kotada 0) ve 1 Ocak 2027'den sonraki fiyat.
PRICES: Dict[str, Dict[str, Tuple[float, float]]] = {
    "openai": {
        "gpt-6-luna": (0.10, 0.50), "gpt-6.1-terra": (1.00, 5.00), "gpt-6-sol": (2.00, 10.00),
        "gpt-6.1-sol": (2.00, 10.00), "gpt-6.2-sol": (2.00, 10.00), "gpt-6-astra": (10.00, 50.00),
        "gpt-6.2-astra": (8.00, 40.00), "gpt-6.3-astra": (8.00, 40.00),
        "gpt-5.6-luna": (0.20, 1.20), "gpt-5.6-terra": (2.00, 12.00), "gpt-5.6-sol": (5.00, 30.00),
        "gpt-5.5": (5.00, 30.00), "gpt-5.4": (2.50, 15.00), "gpt-5.4-mini": (0.75, 4.50), "gpt-5.4-nano": (0.20, 1.25),
        "gpt-5.2": (1.75, 14.00), "gpt-5.1": (1.25, 10.00),
        "gpt-4o": (2.50, 10.00), "gpt-4o-mini": (0.15, 0.60), "gpt-4.1": (2.00, 8.00), "gpt-4.1-mini": (0.40, 1.60),
    },
    "anthropic": {
        "claude-haiku-5-5": (0.10, 0.50), "claude-haiku-4-5": (1.00, 5.00),
        "claude-sonnet-5-6": (2.00, 10.00), "claude-sonnet-5-5": (2.00, 10.00), "claude-sonnet-5": (2.00, 10.00),
        "claude-sonnet-4-6": (3.00, 15.00), "claude-sonnet-4-5": (3.00, 15.00),
        "claude-opus-5-6": (4.00, 20.00), "claude-opus-5-5": (4.00, 20.00), "claude-opus-5": (5.00, 25.00),
        "claude-opus-4-8": (5.00, 25.00), "claude-opus-4-7": (5.00, 25.00), "claude-opus-4-6": (5.00, 25.00),
        "claude-opus-4-5": (5.00, 25.00),
        "claude-fable-5-2": (8.00, 40.00), "claude-fable-5-1": (10.00, 50.00), "claude-fable-5": (10.00, 50.00),
    },
    "deepseek": {"deepseek-flash": (0.30, 1.20), "deepseek-v4-pro": (1.32, 3.96)},
    "gemini": {
        "gemini-2.5-flash-lite": (0.10, 0.40), "gemini-3.1-flash-lite": (0.25, 1.50),
        "gemini-3.5-flash-lite": (0.30, 2.50), "gemini-flash-lite-latest": (0.30, 2.50),
        "gemini-3-flash-preview": (0.50, 3.00), "gemini-3.6-flash": (1.50, 7.50), "gemini-3.8-flash": (1.50, 7.50),
        "gemini-3.1-pro-preview": (2.00, 12.00), "gemini-4-hydrogen": (1.50, 7.50), "gemini-helium": (1.50, 7.50),
        "gemini-4-neon": (3.00, 15.00), "gemini-4-carbon": (4.00, 20.00),
    },
}
FREE_TIER = ("gemini",)            # ücretsiz kotası olan sağlayıcılar: maliyet "ücretli anahtarda" diye yazılır

_DATED = re.compile(r"-(?:20\d{6}|20\d\d-\d\d-\d\d|latest)$")


def base_name(provider: str, model: str) -> str:
    """Tarih eki atılmış ad (gpt-4o-mini-2024-07-18 → gpt-4o-mini). Gemini'nin "-latest" adları ayrı modeldir."""
    name = (model or "").strip().lower()
    return name if provider == "gemini" else _DATED.sub("", name)


def _closing(provider: str, model: str) -> Optional[Tuple[date, str]]:
    return CLOSING.get(provider, {}).get(base_name(provider, model))


def current(provider: str, model: str, today: Optional[date] = None) -> str:
    """Kullanılacak model: boşsa varsayılan, kapanmışsa yerine geçen, yoksa kullanıcının yazdığı."""
    name = (model or "").strip() or DEFAULTS.get(provider, "")
    closing = _closing(provider, name)
    if closing and (today or date.today()) >= closing[0]:
        return closing[1]
    return name


def closed(provider: str, model: str, today: Optional[date] = None) -> bool:
    closing = _closing(provider, model)
    return bool(closing) and (today or date.today()) >= closing[0]


def closing_note(provider: str, model: str, saved: str = "", today: Optional[date] = None) -> str:
    """Seçili model için uyarı: kayıtlı ad (saved) kapandığı için değiştirildiyse ya da model yakında kapanacaksa."""
    today = today or date.today()
    if saved and saved != model and _closing(provider, saved):
        return f"{saved} kapatıldı; yerine {model} kullanılıyor."
    closing = _closing(provider, model)
    if not closing or (closing[0] - today).days > WARN_DAYS:
        return ""
    return f"{model} şu tarihte kapanıyor: {closing[0]:%d.%m.%Y}. O günden sonra {closing[1]} kullanılacak."


def price(provider: str, model: str) -> Optional[Tuple[float, float]]:
    """(giriş, çıkış) USD / 1M token; bilinmeyen modelde None."""
    return PRICES.get(provider, {}).get(base_name(provider, model))


# ── İstek ayarları ───────────────────────────────────────────────────────────
# Çeviride uzun düşünme gerekmez; yavaşlatır ve ücretlidir. "none" yalnızca kabul ettiği bilinen küçük modellere gider.
_NO_REASONING = {"gpt-6-luna", "gpt-5.6-luna", "gpt-5.4-mini", "gpt-5.4-nano"}


# Gemini 3 ve 4 kendiliğinden düşünür; çeviride en düşük düzey yeter (3.8 ve 4'te "minimal" yok). "lite" modeller zaten
# düşünmez. 3.6-flash "minimal"de paketin tamamını İngilizce geri verebildi (ölçüldü): o da "low".
_GEMINI_THINKS = re.compile(r"gemini-(?:3(?:\.\d+)?-(?:flash|pro)|4-|helium|flash-latest|pro-latest)")


def gemini_options(model: str) -> Dict[str, Any]:
    name = base_name("gemini", model)
    if "lite" in name:
        return {}
    if name.startswith("gemini-2.5-flash"):
        return {"thinkingConfig": {"thinkingBudget": 0}}
    return {"thinkingConfig": {"thinkingLevel": "low"}} if _GEMINI_THINKS.match(name) else {}


def openai_options(model: str, max_tokens: Optional[int] = None) -> Dict[str, Any]:
    """Eski sohbet modelleri sıcaklık ve max_tokens ister; düşünen modeller bunların yerine düşünme düzeyi alır."""
    name = base_name("openai", model)
    if name.startswith(("gpt-3", "gpt-4", "chatgpt")):
        options: Dict[str, Any] = {"temperature": 0.2}
        limit = "max_tokens"
    else:
        options = {"reasoning_effort": "none" if name in _NO_REASONING else "low"}
        limit = "max_completion_tokens"
    if max_tokens:
        options[limit] = max_tokens
    return options


def claude_options(model: str) -> Dict[str, Any]:
    """Claude 4.7 ve sonrası sıcaklık ayarını reddeder ve kendiliğinden düşünür: düşünme düzeyi düşük tutulur."""
    match = re.match(r"claude-(?:[a-z]+-)?(\d+)(?:-(\d+))?", base_name("anthropic", model))
    version = (int(match.group(1)), int(match.group(2) or 0)) if match else (99, 0)
    return {"temperature": 0.2} if version < (4, 7) else {"output_config": {"effort": "low"}}


__all__ = ["DEFAULTS", "CLOSING", "PRICES", "FREE_TIER", "WARN_DAYS", "closed", "current", "closing_note", "price", "base_name",
           "gemini_options", "openai_options", "claude_options"]
