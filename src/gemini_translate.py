"""
Capri — Gemini ile toplu çeviri
===============================
Bütün motorların kullandığı Gemini yolu: model ve anahtar sırası, kota ve hız sınırı, koşut istekler, yanıtın
denetlenip gerekirse yeniden istenmesi. NOTICE ve CANCEL'ı uygulama ayarlar.
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

import batch_request
import swallowed
import translation_check
import translation_plan
import unchanged
from engine_common import TranslationCancelled
from renpy_text import CACHE_FLUSH_INTERVAL, LogFn, ProgressFn, _write_cache_file, protected_content_valid


def load_gemini_api_keys() -> list[str]:
    try:  # Güvenli depo (Windows Kimlik Bilgisi Yöneticisi) + ayar dosyası
        from providers import load_provider_config
        keys = [k for k in load_provider_config().gemini_keys if k.strip()]
        if keys:
            return keys
    except Exception:
        swallowed.note("Gemini anahtarlarını okuma")
    candidates = [
        Path("gemini_api_key.txt"),
        __import__("paths").APP_DIR / "gemini_api_key.txt",
    ]
    for p in candidates:
        if p.exists():
            try:
                raw = p.read_text(encoding="utf-8").strip()
                keys = [k.strip() for k in raw.replace(",", "\n").splitlines() if k.strip() and not k.strip().startswith("#")]
                if keys:
                    return keys
            except OSError:
                continue
    return []

def load_gemini_api_key() -> str:
    keys = load_gemini_api_keys()
    return keys[0] if keys else ""


def translate_with_gemini(
    missing: list[str],
    cache: dict[str, str],
    cache_path: Path,
    api_key: str,
    log: LogFn = print,
    progress: ProgressFn | None = None,
    target_lang: str = "tr",
    source_lang: str = "en",
    game_engine: str = "Ren'Py Visual Novel",
    failed_out: set[str] | None = None,
    max_workers: int | None = None,
    extra_instruction: str = "",
    protected: "re.Pattern | None" = None,
) -> int:
    """protected: oyun motorunun etiket kuralı. Verilmezse Ren'Py kuralı kullanılır (köşeli parantez = değişken);
    RPG Maker / Unity gibi motorlarda köşeli parantez sıradan metindir, kendi kurallarıyla denetlenmeleri gerekir.
    Her pakette o pakete düşen terimler, karakterler ve komşu satırlar talimata eklenir (translation_plan.brief)."""
    if not missing:
        return 0
    if protected is None:
        tags_ok = protected_content_valid
    else:
        from engine_common import protected_content_valid as _engine_tags_ok
        tags_ok = lambda source, target: _engine_tags_ok(source, target, protected)  # noqa: E731

    log(f"Yapay Zeka (Gemini Flash) ile {len(missing)} benzersiz satır çevriliyor... [Hedef: {target_lang}]")

    from languages import build_system_instruction
    system_instruction = build_system_instruction(target_lang, source_lang, game_engine)
    if extra_instruction:
        system_instruction += "\n\n" + extra_instruction
    brief = translation_plan.current().brief

    import half_price
    from providers import gemini_payload, load_provider_config
    missing = half_price.run("gemini", missing, cache, cache_path, load_provider_config(), lambda items, model: gemini_payload(
        model, system_instruction + brief.note(items, target_lang), batch_request.ask(items)), tags_ok, target_lang, log)
    if not missing:
        return 0

    api_keys = load_gemini_api_keys() or ([api_key] if api_key else [])
    # API'den geçerli yanıt alınamayan satırlar: bellekte kaynak metinle
    # doldurulur ama diske yazılmaz, böylece sonraki çalıştırmada tekrar denenir.
    failed: set[str] = failed_out if failed_out is not None else set()
    try:
        from providers import gemini_model_order
        preferred = load_provider_config().gemini_model
        model_order = fast_gemini_models(gemini_model_order(preferred, api_keys[0] if api_keys else ""), preferred)
    except Exception:
        swallowed.note("Gemini model sırası")
        preferred, model_order = "auto", fast_gemini_models([], "auto")
    log(f"Gemini modelleri: {', '.join(model_order)}")
    if preferred not in ("", "auto") and model_order and model_order[0] != preferred:
        log(f"Not: seçili model ({preferred}) Türkçe çeviride bozuk kelime ürettiği ya da sık hatalı yanıt verdiği "
            f"için önce {model_order[0]} kullanılıyor. Çeviri motorları sayfasında 'Otomatik' önerilir.")
    _logged_exhausted: set[str] = set()   # "kota doldu" her model için bir kez yazılır (iş parçacığı başına değil)
    dead_keys: set[int] = set()            # 401/403 veren anahtarlar: bu çeviride bir daha kullanılmaz (tüm işçiler)
    _logged_notes: set[str] = set()
    rechecked = [0]                        # denetimden geçemeyip başka modelle yeniden çevrilen satır
    repaired = [0, 0]                      # bozulmuş sözcük: [yeniden istenen, düzelen]
    reason_of: dict[str, str] = {}         # çevrilemeyen satır → neden (translation_check.failure_summary)
    again_note = [""]                      # aynen dönen satırlar yeniden istenirken talimata eklenen not
    vocabulary = translation_check.Vocabulary((v for v in cache.values() if isinstance(v, str)), target_lang)

    def _log_once(key: str, text: str) -> None:
        if key not in _logged_notes:
            _logged_notes.add(key)
            log(text)

    def _error_reason(body: str) -> str:
        try:
            err = json.loads(body)["error"]
            return f"{err.get('status', '')}: {err.get('message', '')}"[:140]
        except Exception:        # yanıt JSON değil: olduğu gibi gösterilir
            return body[:140]

    def _make_worker(start_key: int):
        """Her iş parçacığı kendi anahtarı, model sırası ve kota durumuyla çalışır."""
        # Model öncelik listesi (SADECE 0.7s - 1.3s arası roket gibi çalışanlar)
        all_models = list(model_order)  # her iş parçacığının kendi sırası (çalışan model öne alınır)
        active_key_idx = [start_key % max(1, len(api_keys))]
        # Sadece GERÇEK 24 saatlik günlük kotası dolan modeller
        quota_exhausted: set[str] = set()
        tried_keys: set[int] = set()
        # Geçici hata (dakikalık 15-RPM hız sınırı veya 503) — 15 sn sonra tekrar açılır
        temp_failed: dict[str, float] = {}
        last_failure = [""]                 # son geçersiz yanıtın nedeni (içerik filtresi / bozuk yanıt / bağlantı)

        def _usable_key() -> None:
            """Bu işçinin anahtarı reddedildiyse çalışan bir sonrakine geç; hiçbiri kalmadıysa çeviri durur."""
            alive = [i for i in range(len(api_keys)) if i not in dead_keys]
            if not alive:
                raise GeminiKeyRejected("Gemini API anahtarlarının hiçbiri kabul edilmedi (PERMISSION_DENIED / HTTP 403). "
                                        "Çeviri motorları sayfasından anahtarları kontrol et.")
            if active_key_idx[0] in dead_keys:
                active_key_idx[0] = alive[start_key % len(alive)]
                quota_exhausted.clear()
                temp_failed.clear()

        def _get_candidates(skip: frozenset = frozenset()) -> list[str]:
            """Kullanılabilir modeller; sık sorunlu çeviri döndüren model sona. skip: bu partide sorunlu yanıt veren
            model (başka model yoksa o da denenir)."""
            now = time.monotonic()
            usable = [
                m for m in all_models
                if m not in quota_exhausted
                and (m not in temp_failed or now - temp_failed[m] > TEMP_FAIL_SECONDS)
            ]
            return translation_check.rank([m for m in usable if m not in skip] or usable)

        no_thinking_config: set[str] = set()

        def _body(items: list[str], model_name: str) -> bytes:
            note = again_note[0] + brief.note(items, target_lang)
            return json.dumps(gemini_payload(model_name, system_instruction + note, batch_request.ask(items),
                                             thinking=model_name not in no_thinking_config)).encode("utf-8")

        def _call_gemini_api(items: list[str], skip: frozenset = frozenset()) -> tuple[list[str], str] | None:
            """(çeviriler, yanıt veren model) ya da None."""
            if not items:
                return [], ""

            bad_answers = 0
            attempt = 0
            while attempt < 4:
                attempt += 1
                _usable_key()
                candidates = _get_candidates(skip)
                if not candidates:
                    # Tüm modeller geçici hız sınırında (RPM): 5 sn ya da Google'ın istediği süre beklenir
                    opens = [t + TEMP_FAIL_SECONDS - time.monotonic() for m, t in temp_failed.items()
                             if m not in quota_exhausted and t > time.monotonic()]
                    waiting = opens and len(opens) == len([m for m in all_models if m not in quota_exhausted])
                    for _ in range(max(5, math.ceil(min(opens)) if waiting else 0)):
                        _check_cancel()
                        time.sleep(1)
                    candidates = _get_candidates(skip)
                    if not candidates:
                        # Hâlâ yoksa temp_failed temizle ve devam et
                        temp_failed.clear()
                        candidates = [m for m in all_models if m not in quota_exhausted]
                        if not candidates:
                            tried_keys.add(active_key_idx[0])
                            left = [i for i in range(len(api_keys)) if i not in tried_keys and i not in dead_keys]
                            if left:
                                active_key_idx[0] = left[0]
                                quota_exhausted.clear()
                                temp_failed.clear()
                                log(f"Bilgi: günlük kota doldu, {active_key_idx[0] + 1}. API anahtarına geçildi.")
                                candidates = list(all_models)
                            else:
                                raise GeminiQuotaExhausted("Gemini günlük kotası (RESOURCE_EXHAUSTED) tüm anahtarlarda doldu.")

                switched = False
                for model_name in candidates:
                    _check_cancel()
                    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
                    req = urllib.request.Request(
                        url,
                        data=_body(items, model_name),
                        headers={
                            "Content-Type": "application/json",
                            "x-goog-api-key": api_keys[active_key_idx[0]],
                        },
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=GEMINI_TIMEOUT) as resp:
                            res_data = json.loads(resp.read().decode("utf-8"))
                        translated = gemini_answer(res_data, len(items))
                        if translated is not None:
                            # Sıra kaliteye göredir: yanıt veren yedek model öne alınmaz (geçici hatadaki model 15 sn
                            # sonra yeniden denenir); hız sınırı yüzünden kalitesi düşük modele kalıcı geçilmez.
                            return translated, model_name
                        # Yanıt geldi ama kullanılamıyor: içerik filtresine takılan satırı başka model de
                        # çevirmez. Parti ikiye bölünür, sorunlu satır ayrışır (eskiden 21 model × 4 tur denenirdi).
                        bad_answers += 1
                        blocked = gemini_blocked(res_data)
                        if blocked or bad_answers >= 2:
                            last_failure[0] = translation_check.BLOCKED if blocked else translation_check.BAD_ANSWER
                            return None
                        continue
                    except urllib.error.HTTPError as e:
                        body = ""
                        try:
                            body = e.read().decode("utf-8", errors="replace")
                        except Exception:
                            swallowed.note("Gemini hata yanıtı")
                    
                        is_daily_limit, server_wait = gemini_limit(body)
                        if e.code in (401, 403) or "api_key_invalid" in body.lower():
                            # Anahtar reddedildi (ör. projede ücretsiz katman kapandı): model değiştirmek işe yaramaz.
                            # Eskiden her model × 4 tur denenip parti satır satır bölünüyordu (40 satır ≈ 8,5 dk boşa).
                            dead_keys.add(active_key_idx[0])
                            _log_once(f"key{active_key_idx[0]}", f"Uyarı: {active_key_idx[0] + 1}. Gemini API anahtarı reddedildi "
                                      f"(HTTP {e.code} {_error_reason(body)}). Bu çeviride diğer anahtarlarla devam ediliyor.")
                            _usable_key()
                            switched = True
                            break
                        if is_daily_limit:
                            quota_exhausted.add(model_name)
                            if model_name not in _logged_exhausted:
                                log(f"Bilgi: {model_name} günlük kotası doldu (24 saatlik limit). Diğer modele geçiliyor.")
                                _logged_exhausted.add(model_name)
                            continue
                        elif e.code == 429:
                            # Dakikalık hız sınırı: modeli kalıcı öldürme, kısa nefes aldır
                            # (15 sn'lik olağan aradan uzun bekleme istendiyse model o süre dolunca açılır)
                            temp_failed[model_name] = time.monotonic() + max(0.0, server_wait - TEMP_FAIL_SECONDS)
                            _log_once(f"429{model_name}", f"Bilgi: {model_name} dakikalık hız sınırına takıldı; kısa bekleyip devam ediyor.")
                            _notice("Gemini hız sınırına takıldı; birkaç saniye bekleyip devam ediyor.")
                            time.sleep(3)
                            continue
                        elif e.code in (503, 502, 500):
                            temp_failed[model_name] = time.monotonic()
                            time.sleep(2)
                            continue
                        elif e.code == 400 and "thinking" in body.lower() and model_name not in no_thinking_config:
                            no_thinking_config.add(model_name)   # bu model düşünme ayarını tanımıyor: ayarsız tekrar dene
                            candidates.insert(candidates.index(model_name) + 1, model_name)
                            continue
                        elif e.code in (400, 404):
                            # Model yok ya da bu isteği desteklemiyor → bu çalıştırmada bir daha deneme
                            quota_exhausted.add(model_name)
                            if e.code == 404:
                                from providers import note_gemini_removed
                                note_gemini_removed(model_name)
                            _log_once(f"{e.code}{model_name}", f"Uyarı: {model_name} kullanılamıyor (HTTP {e.code} {_error_reason(body)}).")
                            continue
                        else:
                            _log_once(f"{e.code}{model_name}", f"Uyarı: {model_name} HTTP {e.code} {_error_reason(body)}")
                            continue
                    except Exception as error:
                        late = "timed out" in str(error).lower()
                        if isinstance(error, urllib.error.URLError) and not late:
                            # İnternet yok: başka model de yanıt veremez. Kısa bekleyip yeniden denenir
                            _log_once("offline", f"Uyarı: Gemini'ye bağlanılamadı: {error.reason}")
                            for _ in range(5 if attempt < 4 else 0):
                                _check_cancel()
                                time.sleep(1)
                            break
                        temp_failed[model_name] = time.monotonic()
                        if late:
                            _log_once(f"timeout{model_name}", f"Uyarı: {model_name} {GEMINI_TIMEOUT} sn içinde yanıt vermedi; başka modelle deneniyor.")
                            _notice("Gemini geç yanıt veriyor; başka bir modelle deneniyor.")
                        else:
                            _log_once(f"err{model_name}", f"Uyarı: {model_name} isteği başarısız: {error}")
                        continue
                if switched:
                    attempt -= 1          # anahtar değişimi deneme hakkı yemez
            last_failure[0] = translation_check.NETWORK
            return None

        def _second_opinion(items: list[str], first_model: str) -> dict[str, str]:
            """Denetimden geçemeyen satırlar başka bir modelle bir kez daha çevrilir; yine geçemeyen satır kaynak
            metinle kalır, önbelleğe yazılmaz (sonraki çeviride yeniden denenir)."""
            rechecked[0] += len(items)
            answer = _call_gemini_api(items, skip=frozenset({first_model}))
            out: dict[str, str] = {}
            if answer is not None:
                translation_check.record(answer[1], len(items),
                                         sum(bool(translation_check.problem(s, t, target_lang))
                                             for s, t in zip(items, answer[0])))
            for i, src in enumerate(items):
                tr = answer[0][i] if answer is not None else ""
                if tr and tags_ok(src, tr) and translation_check.acceptable_retry(src, tr, target_lang):
                    out[src] = tr
                else:
                    out[src] = src
                    failed.add(src)
                    reason_of[src] = (translation_check.CHECK if tr and tags_ok(src, tr) else translation_check.TAGS
                                      if tr else last_failure[0] or translation_check.BAD_ANSWER)
            return out

        def _repair_garbled(results: dict[str, str], first_model: str) -> None:
            """Bozulmuş sözcüklü satırlar ("yutiyor", "kötü mi", "Kerina") başka modelle bir kez daha çevrilir; daha
            az bozuk olan çeviri alınır. Satır hiçbir zaman kaynakta bırakılmaz."""
            odd = [s for s, t in results.items() if s not in failed and t != s
                   and translation_check.garbled(s, t, vocabulary, target_lang)]
            if odd:
                repaired[0] += len(odd)
                answer = _call_gemini_api(odd, skip=frozenset({first_model}))
                for i, src in enumerate(odd):
                    second = answer[0][i] if answer is not None else ""
                    if second and tags_ok(src, second):
                        best = translation_check.better_retry(src, results[src], second, vocabulary, target_lang)
                        repaired[1] += best != results[src]
                        results[src] = best
            for src, tr in results.items():
                if tr != src:
                    vocabulary.add(tr)

        def _translate_subchunk(items: list[str]) -> dict[str, str]:
            if not items:
                return {}
            try:
                answer = _call_gemini_api(items)
                if answer is not None:
                    translated, model_name = answer
                    results = {}
                    suspect: list[str] = []
                    for src, tr in zip(items, translated):
                        src_str = str(src) if src is not None else ""
                        tr_str = str(tr) if tr is not None else ""
                        if (not (tr_str and tags_ok(src_str, tr_str))
                                or translation_check.problem(src_str, tr_str, target_lang)):
                            suspect.append(src_str)       # boş, etiketi bozuk ya da başka dile kaymış: başka modelle
                        else:
                            results[src_str] = tr_str
                    translation_check.record(model_name, len(items), len(suspect))
                    if suspect:
                        results.update(_second_opinion(suspect, model_name))
                    _repair_garbled(results, model_name)
                    return results

                if len(items) > 1 and last_failure[0] == translation_check.NETWORK:
                    # Bağlantı / sunucu hatası: bölmek işe yaramaz, kesintide partiyi dakikalarca bekletirdi
                    # (40 satır → 79 istek). Satırlar sondaki küçük partili turda yeniden istenir.
                    failed.update(str(x) for x in items)
                    reason_of.update((str(x), translation_check.NETWORK) for x in items)
                    return {str(x): str(x) for x in items}
                if len(items) > 1:
                    mid = len(items) // 2
                    left = _translate_subchunk(items[:mid])
                    right = _translate_subchunk(items[mid:])
                    left.update(right)
                    return left
                else:
                    s0 = str(items[0]) if items[0] is not None else ""
                    failed.add(s0)
                    reason_of[s0] = last_failure[0] or translation_check.BAD_ANSWER
                    return {s0: s0}
            except (GeminiQuotaExhausted, GeminiKeyRejected, TranslationCancelled):
                raise
            except Exception as err:
                log(f"Uyarı: Parça çevirisinde hata ({err}), kaynak metin korundu.")
                failed.update(str(x) for x in items)
                reason_of.update((str(x), translation_check.NETWORK) for x in items)
                return {str(x): str(x) for x in items}

        return _translate_subchunk

    batch_size = GEMINI_BATCH
    done = 0
    total = len(missing)
    last_flush = time.monotonic()
    chunks = [missing[i : i + batch_size] for i in range(0, total, batch_size)]
    parallel = max(1, min(max_workers or (len(api_keys) or 1) * GEMINI_PER_KEY, 8))   # aynı anda en çok istek
    workers = min(parallel, len(chunks))
    if progress:
        progress(0, total)

    def _after_chunk(chunk: list[str], sub_results: dict[str, str]) -> None:
        nonlocal done, last_flush
        cache.update(sub_results)
        done += len(chunk)
        if done >= total or time.monotonic() - last_flush >= CACHE_FLUSH_INTERVAL:
            _write_cache_file(cache, cache_path, failed)
            last_flush = time.monotonic()
        log(f"Gemini Çevrildi: {done}/{total}")
        if progress:
            try:
                progress(done, total)
            except BaseException:
                _write_cache_file(cache, cache_path, failed)  # iptalde ilerleme kaybolmasın
                raise

    def _run_all(parts: list[list[str]], after: Callable[[list[str], dict[str, str]], None]) -> None:
        """Partileri çevirir: tek anahtarda sırayla; birden fazla anahtarda her işçi kendi anahtarı ve kota durumuyla
        çalışır, partileri ortak kuyruktan alır. Kota / anahtar hatası tüm işçileri durdurur ve çağırana iletilir."""
        count = max(1, min(parallel, len(parts)))
        if count == 1:
            translate_chunk = _make_worker(0)
            for number, chunk in enumerate(parts):
                after(chunk, translate_chunk(chunk))
                if number + 1 < len(parts):
                    time.sleep(0.8)
            return
        import queue
        import threading

        results: "queue.Queue[tuple[list[str], dict[str, str]] | None]" = queue.Queue()
        stop = threading.Event()
        errors: list[BaseException] = []
        todo: "queue.SimpleQueue[list[str]]" = queue.SimpleQueue()
        for chunk in parts:
            todo.put(chunk)

        def _worker(index: int) -> None:
            try:
                translate_chunk = _make_worker(index)
                while not stop.is_set():
                    try:
                        chunk = todo.get_nowait()   # ortak kuyruk: işi biten işçi yavaş kalanın payını da alır
                    except queue.Empty:
                        break
                    results.put((chunk, translate_chunk(chunk)))
                    time.sleep(0.8)
            except BaseException as error:   # kota doldu: tüm işçiler durur, hata çağırana iletilir
                errors.append(error)
                stop.set()
            finally:
                results.put(None)

        threads = [threading.Thread(target=_worker, args=(i,), daemon=True) for i in range(count)]
        for thread in threads:
            thread.start()
        finished = 0
        try:
            while finished < count:
                try:
                    item = results.get(timeout=0.25)
                except queue.Empty:
                    if CANCEL is not None and CANCEL.is_set():
                        _write_cache_file(cache, cache_path, failed)
                        _check_cancel()
                    continue
                if item is None:
                    finished += 1
                else:
                    after(*item)
        except BaseException:
            stop.set()
            raise
        if errors:
            raise errors[0]

    if workers > 1:
        log(f"Paralel mod: {workers} istek aynı anda ({len(api_keys)} API anahtarı).")
    try:
        _run_all(chunks, _after_chunk)
    except BaseException:
        _write_cache_file(cache, cache_path, failed)   # kota / iptal: çevrilen kısım kaybolmasın
        raise

    # İlk turda düşen satırlar (geçici ağ hatası, partiyi bozan tek satır) sonda küçük partilerle bir kez daha istenir.
    # Tek başına içerik filtresine takılan satır yine takılır: kotayı boşa harcamamak için yeniden istenmez.
    retry = [src for src in dict.fromkeys(missing)
             if src in failed and reason_of.get(src) != translation_check.BLOCKED][: translation_check.RETRY_LIMIT]
    stopped = False
    if retry:
        log(f"{len(retry)} satır ilk denemede çevrilemedi; küçük partilerle bir kez daha deneniyor…")
        _notice(f"Çevrilemeyen {len(retry)} satır bir kez daha deneniyor…")   # ilerleme %100'de: donmuş görünmesin
        failed.difference_update(retry)
        handled: set[str] = set()

        def _after_retry(chunk: list[str], sub_results: dict[str, str]) -> None:
            cache.update(sub_results)
            handled.update(chunk)

        try:
            _run_all([retry[i : i + translation_check.RETRY_BATCH]
                      for i in range(0, len(retry), translation_check.RETRY_BATCH)], _after_retry)
        except (GeminiQuotaExhausted, GeminiKeyRejected) as err:   # çevrilen kısım önbellekte; kalanlar sonraki çalıştırmada
            log(f"Yeniden deneme durdu ({err}).")
            stopped = True
        finally:
            failed.update(src for src in retry if src not in handled)
            _write_cache_file(cache, cache_path, failed)
        log(f"Yeniden deneme: {sum(1 for src in retry if src not in failed)}/{len(retry)} satır kurtarıldı.")

    again = [] if stopped else unchanged.untranslated(missing, cache, target_lang, failed)
    if again:
        log(f"{len(again)} satır çevrilmeden geri geldi; bir kez daha isteniyor…")
        _notice(f"Çevrilmeden gelen {len(again)} satır bir kez daha isteniyor…")
        again_note[0] = unchanged.retry_note(target_lang)
        try:
            _run_all([again[i : i + batch_size] for i in range(0, len(again), batch_size)],
                     lambda _chunk, sub_results: cache.update(sub_results))
        except (GeminiQuotaExhausted, GeminiKeyRejected) as err:
            log(f"Yeniden deneme durdu ({err}).")
        finally:
            failed.difference_update(again)       # ikinci yanıt alınamasa da ilki geçerliydi
            _write_cache_file(cache, cache_path, failed)
        log(f"Çevrilmeden gelen {len(again)} satırdan {sum(cache.get(s) != s for s in again)} tanesi çevrildi.")

    translation_check.keep_reasons(failed, reason_of)
    if rechecked[0]:
        log(f"Denetim: başka dile ya da alfabeye kayan {rechecked[0]} satır başka bir modelle yeniden çevrildi.")
    if repaired[0]:
        log(f"Denetim: bozulmuş sözcük içeren {repaired[0]} satır yeniden istendi, {repaired[1]} tanesi düzeldi.")
    if failed:
        log(
            f"Uyarı: {len(failed)} satır Gemini'den geçerli yanıt alınamadığı için kaynak metinle bırakıldı "
            f"({translation_check.failure_summary(reason_of, failed)}); önbelleğe yazılmadı, "
            "bir sonraki çalıştırmada yeniden denenecek."
        )
    return done


def fast_gemini_models(order: list[str], preferred: str = "auto") -> list[str]:
    """Çeviride denenecek hızlı (lite) modeller, çeviri kalitesine göre sıralı (providers.gemini_quality_rank):
    hız sınırına takılınca yavaş "pro" ya da "düşünen" modellere kaymak bir partiyi dakikalarca bekletiyordu.
    Kullanıcı ayarlardan bir model seçtiyse o model başta kalır; sık bozuk çeviri döndüren model sona alınır."""
    from providers import gemini_defaults, gemini_quality_rank, gemini_poor_translator
    lite = [name for name in list(order) + gemini_defaults() if name and "lite" in name.lower()]
    chosen = preferred and preferred != "auto" and not gemini_poor_translator(preferred)   # bozduğu ölçülen model başa geçmez
    picked = ([preferred] if chosen else []) + sorted(dict.fromkeys(lite + ([preferred] if preferred not in ("", "auto")
                                                                            else [])), key=gemini_quality_rank)
    return translation_check.rank(list(dict.fromkeys(picked)))[:GEMINI_FAST_MODELS]


def gemini_answer(res_data: dict, count: int) -> list[str] | None:
    """Yanıttaki çeviriler (gelmeyen satır ""); biçim bozuksa None."""
    try:
        parts = res_data["candidates"][0]["content"]["parts"]
        return batch_request.answers("".join(part.get("text") or "" for part in parts if not part.get("thought")), count)
    except (KeyError, IndexError, TypeError, AttributeError):
        return None


TEMP_FAIL_SECONDS = 15    # geçici hata veren model bu kadar sonra yeniden denenir
MAX_SERVER_WAIT = 60.0    # Google daha uzun beklemek isterse dakikalık sınır değildir


def gemini_limit(body: str) -> tuple[bool, float]:
    """HTTP 429 yanıtı: (günlük kota mı, Google'ın istediği bekleme sn). Günlük kota dolduysa ya da model bu anahtara
    hiç açık değilse ("limit: 0") beklemek işe yaramaz, sıradaki modele geçilir."""
    low = body.lower()
    found = re.search(r'"retrydelay"\s*:\s*"([\d.]+)s"', low) or re.search(r"retry in ([\d.]+)s", low)
    wait = float(found.group(1).rstrip(".") or 0) if found else 0.0
    daily = ("perday" in low or "per_day" in low or bool(re.search(r"limit: 0(?![\d.])", low))
             # kota adı yazmayan yanıt: ücretsiz katmanın günlük sınırı 20 istektir ("limit: 200" değil)
             or ("perminute" not in low and "per_minute" not in low
                 and (bool(re.search(r"limit: 20(?!\d)", low)) or wait > MAX_SERVER_WAIT)))
    return daily, min(wait, MAX_SERVER_WAIT)


def gemini_blocked(res_data: dict) -> bool:
    """İçerik filtresi yanıtı engellediyse True (aynı metni başka model de çevirmez)."""
    if (res_data.get("promptFeedback") or {}).get("blockReason"):
        return True
    candidates = res_data.get("candidates") or []
    return bool(candidates) and (candidates[0] or {}).get("finishReason") in {
        "SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"}


class GeminiQuotaExhausted(RuntimeError):
    """Tüm anahtarların tüm modelleri günlük kotada: devam etmenin anlamı yok, çeviri durdurulur."""


class GeminiKeyRejected(RuntimeError):
    """Hiçbir anahtar kabul edilmedi (401/403): beklemek düzeltmez, kullanıcı anahtarı değiştirmeli."""


# Uygulamanın ilerleme paneline kısa durum notu iletir (ör. "hız sınırı: kısa bekleme")
NOTICE: Callable[[str], None] | None = None
CANCEL: "threading.Event | None" = None   # uygulamanın "Durdur" bayrağı: Gemini istekleri arasında da bakılır


def _check_cancel() -> None:
    if CANCEL is not None and CANCEL.is_set():
        raise TranslationCancelled()
GEMINI_TIMEOUT = 60       # sn: hızlı modellerde 40 satırlık parti 2-10 sn sürer; 15 sn bazen bitmiş işi kesiyordu
GEMINI_FAST_MODELS = 4    # en fazla bu kadar hızlı model denenir (orijinal motor 3 model kullanıyordu)
GEMINI_BATCH = 40         # küçük parti: ilerleme sık güncellenir, tek hata az iş kaybettirir
GEMINI_PER_KEY = 2        # anahtar başına eşzamanlı istek (ücretsiz kotada dakikalık sınırın altında kalır)


def _notice(text: str) -> None:
    if NOTICE:
        try:
            NOTICE(text)
        except Exception:
            swallowed.note("Çeviri bildirimi")
