"""
Capri — Yarı fiyatlı istek köprüsü
==================================
`HalfPriceJobs`, CapriBridge'in parçası: yarı fiyatlı isteğin (half_price) onayı, projedeki "yanıt bekleniyor" durumu,
uygulama açıkken arka planda denetlenmesi ve iptali. Projenin kütüphane kaydında `half_price` alanı tutulur:
{cache, engine, lines, done, total, at, ready}; iş yoksa boştur.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict

import half_price
import providers as prov
from engine_catalog import MODEL_LABELS
from progress import money
from project_store import thousands
from user_errors import UserError

CHECK_EVERY = 600.0          # sn: uygulama açıkken bekleyen işler bu arayla sorulur


class HalfPriceJobs:
    def _half_job(self, game: Dict[str, Any]) -> Dict[str, Any]:
        return (self._library.get(game["root"]) or {}).get("half_price") or {}

    def _half_ready_to_run(self, game: Dict[str, Any]) -> bool:
        """Bu motorun bekleyen yarı fiyatlı işi var mı. Başka motorun işi bekliyorsa çeviri başlamaz: aynı satırlar iki kez
        ödenirdi."""
        job = self._half_job(game)
        if job and half_price.load(Path(job["cache"])) is None:         # iş dosyası silinmiş
            self._library.upsert(game["root"], touch=False, half_price={})
            return False
        if job and Path(job["cache"]) != Path(self._cache_path()):
            raise UserError(f"Bu oyunun {job['engine']} ile gönderilmiş yarı fiyatlı isteği var. Önce o motoru ve dili seçip sonucu al "
                            "ya da isteği iptal et; yoksa aynı satırlar iki kez ödenir.")
        return bool(job)

    def _confirm_half(self, plan: Dict[str, Any]) -> bool:
        """Fiyatı gösterip onay ister."""
        model = self._settings["model"]
        cost = (plan or {}).get("cost") or {}
        if cost.get("half_usd") is None:
            raise UserError("Seçili motor ya da model yarı fiyatlı isteği desteklemiyor. Gemini, OpenAI ya da Claude seç.")
        return self._ask(
            "Yarı fiyatına çeviri",
            f"{thousands(plan['pending'])} satır tek seferde {MODEL_LABELS[model]} hesabına gönderilir. Normal fiyatı {money(cost['usd'])}, "
            f"böyle {money(cost['half_usd'])}. Yanıt çoğunlukla bir saat içinde, en geç 24 saatte gelir; bu sürede Capri'yi "
            "kapatabilirsin. Oyun, yanıt gelince yazılır."
            + (" Gemini'de yalnızca faturalandırması açık anahtarla çalışır; ücretsiz anahtarla normal çeviriyi kullan."
               if model == "gemini" else "") + " Gönderilsin mi?")

    def _accept_rest(self, count: int) -> bool:
        return self._ask("Eksik satırlar", f"Yarı fiyatlı istekte {thousands(count)} satırın yanıtı gelmedi ya da denetimden "
                         "geçmedi. Şimdi normal fiyatla çevrilsin mi? Hayır dersen gelen satırlar saklanır.")

    def _half_waiting(self, wait: half_price.Waiting) -> None:
        """İstek gönderildi ya da daha bitmedi: proje "yanıt bekleniyor" durumuna geçer."""
        game = self._game
        before = self._half_job(game)
        engine = MODEL_LABELS.get(self._settings["model"], self._settings["model"])
        self._library.upsert(game["root"], status="paused", paused_done=0, paused_total=0, last_action="Yarı fiyatlı istek gönderildi",
                             last_action_at=time.time(), half_price={
                                 "cache": str(wait.path), "engine": engine, "lines": wait.lines, "done": wait.done,
                                 "total": wait.total, "at": before.get("at") or time.time(), "ready": False})
        self._emit_project(game["root"])
        if wait.sent:
            self._status("Yarı fiyatlı istek gönderildi", "ok")
            self._notify("Yarı fiyatlı istek gönderildi", f"{thousands(wait.lines)} satır {engine} hesabında sırada. Capri açıksa yanıt "
                         "gelince haber verir; kapatırsan sonra açıp 'Sonucu al' de.", "ok", "check")
        else:
            self._status("Yanıt henüz hazır değil", "warn")
            self._toast(f"Yanıt henüz hazır değil: {wait.done} / {wait.total} paket bitti.", "info")

    def _settle_half(self, game: Dict[str, Any]) -> None:
        """İş alındıysa projedeki bekleme durumu kalkar."""
        job = self._half_job(game)
        if job and half_price.load(Path(job["cache"])) is None:
            self._library.upsert(game["root"], touch=False, half_price={})

    def cancel_half_price(self) -> bool:
        """Bekleyen yarı fiyatlı isteği sağlayıcıda durdurur."""
        game = self._require_game()

        def work() -> None:
            job = self._half_job(game)
            if job:
                half_price.cancel(Path(job["cache"]), prov.load_provider_config())
                self._library.upsert(game["root"], half_price={}, status="analyzed", last_action="Yarı fiyatlı istek iptal edildi",
                                     last_action_at=time.time())
                self._emit_project(game["root"])
                self._notify("Yarı fiyatlı istek iptal edildi", "Sağlayıcı o ana kadar tamamladığı satırları ücretlendirebilir.",
                             "warn", "x")
        return self._run_task("İstek iptali", work)

    def _check_half_jobs(self) -> None:
        """Bekleyen işleri bir kez sorar; bitenleri bildirir."""
        for item in self._library.list():
            job = item.get("half_price") or {}
            if not job or job.get("ready"):
                continue
            try:
                state = half_price.progress(Path(job["cache"]), prov.load_provider_config())
            except Exception as error:                      # bağlantı yok, anahtar değişmiş: sonraki turda yine sorulur
                self._log(f"Yarı fiyatlı istek denetlenemedi: {error}")
                continue
            if state is None:
                job = {}
            else:
                job = {**job, "ready": state[0], "done": state[1]}
            self._library.upsert(item["path"], touch=False, half_price=job)
            self._emit_project(item["path"])
            if job.get("ready"):
                self._notify("Yarı fiyatlı çeviri hazır", f"{item.get('title') or Path(item['path']).name}: oyunu açıp 'Sonucu al' de; "
                             "çeviriler oyuna yazılır.", "ok", "check")

    def _watch_half_jobs(self) -> None:
        time.sleep(5)
        while True:
            self._safely(self._check_half_jobs)
            time.sleep(CHECK_EVERY)


__all__ = ["HalfPriceJobs"]
