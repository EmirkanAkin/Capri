"""
Capri — Yarı fiyatlı (toplu) istek
==================================
Gemini, OpenAI ve Claude, hemen yanıt beklemeyen isteklere yarı fiyat uygular: satırlar tek seferde gönderilir, yanıt
çoğunlukla bir saat içinde, en geç 24 saatte gelir. Capri bu sürede kapatılabilir.

Akış: çeviri başlar, motor satırları çıkarır ve modele gidecek yere gelince `run` çağrılır.
- Kullanıcı yarı fiyatı seçtiyse (translation_plan.Plan.half_price) istek gönderilir, iş dosyası önbelleğin yanına
  yazılır ve `Waiting` ile çalışma durur; oyuna henüz bir şey yazılmaz.
- İş dosyası varsa (sonraki çeviride) durum sorulur: bitmediyse yine `Waiting`; bittiyse yanıtlar denetlenip önbelleğe
  yazılır, yalnızca gelmeyen ya da denetimden geçmeyen satırlar normal yoldan istenir ve oyun yazılır.

İstek gövdeleri normal çeviriyle aynıdır (providers.*_payload). API anahtarı iş dosyasına yazılmaz, yalnızca özeti.
Fiyat ve biçim kaynağı: sağlayıcıların toplu istek (Batch API) belgeleri, son bakış 2026-12-28.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests

import batch_request
import cloud_models
import cloud_request
import translation_check
import translation_plan
from engine_common import TranslationCancelled
from fileio import atomic_write_text

PROVIDERS = ("gemini", "openai", "anthropic")
DISCOUNT = 0.5
CHUNK = 40                          # istek başına satır (normal çeviriyle aynı)
PART_BYTES = 15_000_000             # tek işte gönderilen en çok veri (Gemini'de sınır 20 MB)
GIVE_UP = 3 * 86400                 # sağlayıcılar işi en geç 24-48 saatte kapatır; bundan eski "sürüyor" iş sayılmaz
REST_FREE = 40                      # bu kadar eksik satır sorulmadan normal yoldan tamamlanır

GEMINI = "https://generativelanguage.googleapis.com/v1beta/"
OPENAI = "https://api.openai.com/v1/"
ANTHROPIC = "https://api.anthropic.com/v1/messages/batches"

Answers = Dict[str, str]                                    # istek numarası → modelin ham metni
State = Tuple[bool, int]                                    # (bitti mi, biten istek sayısı)


class Waiting(TranslationCancelled):
    """İstek gönderildi ya da sürüyor; çeviri yanıt gelince tamamlanacak."""

    def __init__(self, sent: bool, done: int, total: int, lines: int, path: Path):
        super().__init__()
        self.sent, self.done, self.total, self.lines, self.path = sent, done, total, lines, path


def job_path(cache_path: Path) -> Path:
    return Path(cache_path).with_suffix(".batch")


def load(cache_path: Path) -> Optional[Dict[str, Any]]:
    try:
        job = json.loads(job_path(cache_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return job if isinstance(job, dict) and job.get("parts") and isinstance(job.get("lines"), list) else None


def _print_of(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _keys(provider: str, cfg: Any) -> List[str]:
    keys = {"gemini": cfg.gemini_keys, "openai": [cfg.openai_key], "anthropic": [cfg.anthropic_key]}[provider]
    return [k for k in keys or [] if k]


# ── Sağlayıcılar ─────────────────────────────────────────────────────────────
# Her biri: submit(anahtar, model, [(numara, gövde)]) → iş kimliği · state → State · answers → Answers · cancel
def _call(label: str, method: str, url: str, headers: Dict[str, str], **options: Any) -> requests.Response:
    resp = requests.request(method, url, headers=headers, timeout=options.pop("timeout", 60), **options)
    cloud_request.check(resp, label)
    return resp


def _json_lines(resp: requests.Response) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in resp.content.decode("utf-8").splitlines() if line.strip()]


class _Gemini:
    @staticmethod
    def submit(key: str, model: str, bodies: List[Tuple[str, Dict[str, Any]]]) -> str:
        rows = [{"request": body, "metadata": {"key": number}} for number, body in bodies]
        resp = _call("Gemini", "POST", f"{GEMINI}models/{model}:batchGenerateContent", {"x-goog-api-key": key}, timeout=300,
                     json={"batch": {"display_name": "capri", "input_config": {"requests": {"requests": rows}}}})
        return resp.json()["name"]

    @staticmethod
    def _get(key: str, job: str) -> Dict[str, Any]:
        return _call("Gemini", "GET", GEMINI + job, {"x-goog-api-key": key}, timeout=300).json()

    @classmethod
    def state(cls, key: str, job: str) -> State:
        data = cls._get(key, job)
        meta = data.get("metadata") or {}
        name = str(meta.get("state") or data.get("state") or "").rsplit("STATE_", 1)[-1]
        stats = meta.get("batchStats") or {}
        done = int(stats.get("successfulRequestCount") or 0) + int(stats.get("failedRequestCount") or 0)
        return bool(data.get("done")) or name in ("SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED"), done

    @classmethod
    def answers(cls, key: str, job: str) -> Answers:
        rows = (cls._get(key, job).get("response") or {}).get("inlinedResponses") or []
        if isinstance(rows, dict):
            rows = rows.get("inlinedResponses") or []
        out = {}
        for row in rows:
            candidates = (row.get("response") or {}).get("candidates") or [{}]
            parts = (candidates[0].get("content") or {}).get("parts") or []
            out[str((row.get("metadata") or {}).get("key"))] = "".join(
                p.get("text") or "" for p in parts if not p.get("thought"))
        return out

    @staticmethod
    def cancel(key: str, job: str) -> None:
        _call("Gemini", "POST", f"{GEMINI}{job}:cancel", {"x-goog-api-key": key})


class _OpenAI:
    @staticmethod
    def _headers(key: str) -> Dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    @classmethod
    def submit(cls, key: str, model: str, bodies: List[Tuple[str, Dict[str, Any]]]) -> str:
        lines = "\n".join(json.dumps({"custom_id": number, "method": "POST", "url": "/v1/chat/completions", "body": body},
                                     ensure_ascii=False) for number, body in bodies)
        file = _call("OpenAI", "POST", OPENAI + "files", cls._headers(key), data={"purpose": "batch"}, timeout=300,
                     files={"file": ("capri.jsonl", lines.encode("utf-8"), "application/jsonl")}).json()["id"]
        return _call("OpenAI", "POST", OPENAI + "batches", cls._headers(key), json={
            "input_file_id": file, "endpoint": "/v1/chat/completions", "completion_window": "24h"}).json()["id"]

    @classmethod
    def _get(cls, key: str, job: str) -> Dict[str, Any]:
        return _call("OpenAI", "GET", f"{OPENAI}batches/{job}", cls._headers(key)).json()

    @classmethod
    def state(cls, key: str, job: str) -> State:
        data = cls._get(key, job)
        counts = data.get("request_counts") or {}
        return data.get("status") in ("completed", "failed", "expired", "cancelled"), \
            int(counts.get("completed") or 0) + int(counts.get("failed") or 0)

    @classmethod
    def answers(cls, key: str, job: str) -> Answers:
        file = cls._get(key, job).get("output_file_id")
        if not file:                                        # hiçbir istek tamamlanmadı
            return {}
        out = {}
        for row in _json_lines(_call("OpenAI", "GET", f"{OPENAI}files/{file}/content", cls._headers(key), timeout=300)):
            choices = ((row.get("response") or {}).get("body") or {}).get("choices") or [{}]
            out[row["custom_id"]] = (choices[0].get("message") or {}).get("content") or ""
        return out

    @classmethod
    def cancel(cls, key: str, job: str) -> None:
        _call("OpenAI", "POST", f"{OPENAI}batches/{job}/cancel", cls._headers(key))


class _Claude:
    @staticmethod
    def _headers(key: str) -> Dict[str, str]:
        from providers import claude_headers
        return claude_headers(key)

    @classmethod
    def submit(cls, key: str, model: str, bodies: List[Tuple[str, Dict[str, Any]]]) -> str:
        return _call("Claude", "POST", ANTHROPIC, cls._headers(key), timeout=300, json={
            "requests": [{"custom_id": number, "params": body} for number, body in bodies]}).json()["id"]

    @classmethod
    def state(cls, key: str, job: str) -> State:
        data = _call("Claude", "GET", f"{ANTHROPIC}/{job}", cls._headers(key)).json()
        counts = data.get("request_counts") or {}
        return data.get("processing_status") == "ended", sum(int(v or 0) for k, v in counts.items() if k != "processing")

    @classmethod
    def answers(cls, key: str, job: str) -> Answers:
        out = {}
        for row in _json_lines(_call("Claude", "GET", f"{ANTHROPIC}/{job}/results", cls._headers(key), timeout=300)):
            message = (row.get("result") or {}).get("message") or {}
            out[row["custom_id"]] = "".join(p.get("text", "") for p in message.get("content") or [] if p.get("type") == "text")
        return out

    @classmethod
    def cancel(cls, key: str, job: str) -> None:
        _call("Claude", "POST", f"{ANTHROPIC}/{job}/cancel", cls._headers(key))


_API = {"gemini": _Gemini, "openai": _OpenAI, "anthropic": _Claude}


# ── İş ───────────────────────────────────────────────────────────────────────
def _submit(provider: str, cfg: Any, lines: List[str], cache_path: Path, body: Callable[[List[str], str], Dict[str, Any]],
            log: Callable[[str], None]) -> Dict[str, Any]:
    from providers import selected_model
    model = selected_model(cfg, provider)
    key = _keys(provider, cfg)[0]
    parts: List[List[Tuple[str, Dict[str, Any]]]] = [[]]
    size = 0
    for number, start in enumerate(range(0, len(lines), CHUNK)):
        request = body(lines[start:start + CHUNK], model)
        weight = len(json.dumps(request, ensure_ascii=False).encode("utf-8"))
        if parts[-1] and size + weight > PART_BYTES:
            parts.append([])
            size = 0
        parts[-1].append((f"b{number}", request))
        size += weight
    job: Dict[str, Any] = {"provider": provider, "model": model, "key": _print_of(key), "created": time.time(),
                           "lines": lines, "parts": []}
    for part in parts:
        try:
            part_id = _API[provider].submit(key, model, part)
        except (cloud_request.CloudError, requests.RequestException) as error:
            if not job["parts"]:
                if provider == "gemini" and getattr(error, "status", None) in (400, 403, 429):   # ücretsiz anahtar
                    from user_errors import UserError
                    log(f"Gemini yarı fiyatlı isteği reddetti: {error}")
                    raise UserError("Gemini yarı fiyatlı isteği kabul etmedi. Bu istek yalnızca faturalandırması açık "
                                    "(ücretli) Gemini anahtarıyla çalışır; ücretsiz anahtarla normal çeviriyi kullan.") from error
                raise
            log(f"Yarı fiyatlı isteğin kalanı gönderilemedi, normal yoldan çevrilecek: {error}")
            break
        job["parts"].append({"id": part_id, "requests": len(part)})
        atomic_write_text(job_path(cache_path), json.dumps(job, ensure_ascii=False))      # gönderilen iş kaybolmasın
    return job


def _key_for(job: Dict[str, Any], cfg: Any) -> str:
    key = next((k for k in _keys(job["provider"], cfg) if _print_of(k) == job["key"]), "")
    if not key:
        from user_errors import UserError
        raise UserError("Yarı fiyatlı isteği gönderen API anahtarı artık kayıtlı değil. Sonucu almak için o anahtarı yeniden "
                        "ekle ya da isteği iptal et.")
    return key


def progress(cache_path: Path, cfg: Any) -> Optional[State]:
    """İşin durumu (bitti mi, biten istek); iş yoksa None."""
    job = load(cache_path)
    if job is None:
        return None
    key, done, finished = _key_for(job, cfg), 0, True
    for part in job["parts"]:
        try:
            ended, count = _API[job["provider"]].state(key, part["id"])
        except cloud_request.CloudError as error:
            if error.status != 404:                         # 404: sağlayıcı işi silmiş; satırlar normal yoldan istenir
                raise
            ended, count = True, 0
        finished, done = finished and ended, done + count
    return finished or time.time() - job["created"] > GIVE_UP, done


def cancel(cache_path: Path, cfg: Any) -> None:
    """İşi sağlayıcıda durdurur ve unutur. Sağlayıcı o ana kadar tamamladığı satırları ücretlendirir."""
    from user_errors import UserError
    job = load(cache_path)
    try:
        key = _key_for(job, cfg) if job else ""
    except UserError:                                       # anahtar silinmiş: sağlayıcıda durdurulamaz, burada unutulur
        key = ""
    for part in job["parts"] if job and key else ():
        try:
            _API[job["provider"]].cancel(key, part["id"])
        except cloud_request.CloudError as error:
            if error.kind == "wait" or error.kind == "key":
                raise                                       # durdurulamadı: iş kaydı kalsın
    forget(cache_path)


def forget(cache_path: Path) -> None:
    job_path(cache_path).unlink(missing_ok=True)


def _collect(job: Dict[str, Any], cfg: Any, target_lang: str, valid: Callable[[str, str], bool]) -> Dict[str, str]:
    """Denetimden geçen çeviriler."""
    key, raw = _key_for(job, cfg), {}
    for part in job["parts"]:
        try:
            raw.update(_API[job["provider"]].answers(key, part["id"]))
        except cloud_request.CloudError as error:
            if error.status not in (404, 410):              # sonucun saklama süresi dolmuş
                raise
    good: Dict[str, str] = {}
    vocabulary = translation_check.Vocabulary((), target_lang)
    for number, start in enumerate(range(0, len(job["lines"]), CHUNK)):
        chunk = job["lines"][start:start + CHUNK]
        for source, target in zip(chunk, batch_request.answers(raw.get(f"b{number}") or "", len(chunk)) or []):
            if target and valid(source, target) and not translation_check.problem(source, target, target_lang):
                good[source] = target
                vocabulary.add(target)
    return {s: t for s, t in good.items() if not translation_check.garbled(s, t, vocabulary, target_lang)}


def run(provider: str, missing: List[str], cache: Dict[str, str], cache_path: Path, cfg: Any,
        body: Callable[[List[str], str], Dict[str, Any]], valid: Callable[[str, str], bool], target_lang: str = "tr",
        log: Callable[[str], None] = print) -> List[str]:
    """Normal yoldan istenecek satırlar. İstek gönderildiyse ya da sürüyorsa Waiting.
    body(satırlar, model): o paketin istek gövdesi; valid(kaynak, çeviri): etiketler korunmuş mu."""
    plan = translation_plan.current()
    if provider not in PROVIDERS or not missing:
        return missing
    job = load(cache_path)
    if job is None:
        if not plan.half_price:
            return missing
        job = _submit(provider, cfg, list(missing), cache_path, body, log)
        raise Waiting(True, 0, sum(p["requests"] for p in job["parts"]), len(job["lines"]), Path(cache_path))
    total = sum(p["requests"] for p in job["parts"])
    finished, done = progress(cache_path, cfg) or (True, 0)
    if not finished:
        raise Waiting(False, done, total, len(job["lines"]), Path(cache_path))
    good = _collect(job, cfg, target_lang, valid)
    cache.update(good)
    atomic_write_text(Path(cache_path), json.dumps(dict(cache), ensure_ascii=False))
    forget(cache_path)
    rest = [s for s in missing if s not in good]
    log(f"Yarı fiyatlı istek tamamlandı: {len(good)} satır geldi, {len(rest)} satır normal yoldan istenecek.")
    if len(rest) > REST_FREE and plan.accept_rest is not None and not plan.accept_rest(len(rest)):
        raise TranslationCancelled()
    return rest


def saved(provider: str, model: str, usd: float) -> Optional[float]:
    """Yarı fiyatlı isteğin tutarı; sağlayıcı ya da model desteklemiyorsa None."""
    return usd * DISCOUNT if provider in PROVIDERS and cloud_models.price(provider, model) else None


__all__ = ["DISCOUNT", "PROVIDERS", "Waiting", "cancel", "forget", "job_path", "load", "progress", "run", "saved"]
