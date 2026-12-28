"""
Capri — Kalite editörü
======================
Çevrilmiş satırlardan sorunlu görünenleri bir sohbet modeline düzelttirir; öneri denetimden geçmezse alınmaz.
Ren'Py çeviri dosyaları (quality_edit_with_llm) ve diğer motorların önbelleği (quality_edit_pairs) için.
"""
from __future__ import annotations

import collections
import difflib
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Collection

import text_discovery
import translation_check
from batch_request import BatchContext
from engine_common import TranslationCancelled, interjection_only
from fileio import atomic_write_text
from menu_terms import menu_terms
from renpy_text import (PROTECTED, LogFn, ProgressFn, _write_cache_file, decode_literal, encode_literal,
                        last_literal_match, protected_content_valid)


@dataclass
class QualityEntry:
    path: Path
    index: int
    source: str
    draft: str
    speaker: str
    previous: list[str]
    following: str


def collect_quality_entries(tl_dir: Path) -> list[QualityEntry]:
    entries = []
    for path in sorted(tl_dir.rglob("*.rpy")):
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        raw_entries = []
        for index, line in enumerate(lines):
            if line.lstrip().startswith(("#", "old ", "translate ")):
                continue
            target_match = last_literal_match(line.rstrip("\r\n"))
            if not target_match:
                continue
            previous = index - 1
            while previous >= 0 and not lines[previous].strip():
                previous -= 1
            if previous < 0 or not lines[previous].lstrip().startswith("#"):
                continue
            statement = lines[previous].lstrip()[1:].lstrip().rstrip("\r\n")
            source_match = last_literal_match(statement)
            if not source_match:
                continue
            try:
                source = decode_literal(source_match.group(1))
                draft = decode_literal(target_match.group(1))
            except (SyntaxError, ValueError):
                continue
            prefix = statement[: source_match.start()].strip()
            speaker = prefix.split()[0] if prefix else "Anlatıcı"
            raw_entries.append((index, source, draft, speaker))

        for position, (index, source, draft, speaker) in enumerate(raw_entries):
            if not source or not draft or not re.search(r"[^\W\d_]", source):
                continue
            previous_text = [
                value[1] for value in raw_entries[max(0, position - 3):position]
            ]
            following = (
                raw_entries[position + 1][1]
                if position + 1 < len(raw_entries)
                else ""
            )
            entries.append(
                QualityEntry(
                    path=path,
                    index=index,
                    source=source,
                    draft=draft,
                    speaker=speaker,
                    previous=previous_text,
                    following=following,
                )
            )
    return entries


def quality_cache_key(entry: QualityEntry, tl_dir: Path) -> str:
    payload = {
        "file": entry.path.relative_to(tl_dir).as_posix(),
        "source": entry.source,
        "speaker": entry.speaker,
        "previous": entry.previous,
        "following": entry.following,
        "editor": 2,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def parse_editor_json(text: str) -> dict[int, str]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("[")
    end = text.rfind("]")
    payload = None
    if start >= 0 and end >= start:
        try:
            payload = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass
    if payload is None:
        # Recover complete objects from an otherwise truncated response.
        payload = []
        decoder = json.JSONDecoder()
        cursor = 0
        while cursor < len(text):
            object_start = text.find("{", cursor)
            if object_start < 0:
                break
            try:
                item, consumed = decoder.raw_decode(text[object_start:])
            except json.JSONDecodeError:
                cursor = object_start + 1
                continue
            if isinstance(item, dict):
                payload.append(item)
            cursor = object_start + consumed
    result = {}
    if not isinstance(payload, list):
        return result
    for item in payload:
        if not isinstance(item, dict):
            continue
        identifier = item.get("id")
        translated = item.get("tr")
        if isinstance(identifier, int) and isinstance(translated, str):
            result[identifier] = translated.strip()
    return result


def english_residue_ratio(text: str) -> float:
    """Metindeki belirgin İngilizce sözcüklerin oranı. Türkçede de sözcük olanlar ("her", "can", "his", "not") sayılmaz:
    "Her şeyi görüyorum" İngilizce kalıntı değildir."""
    plain = PROTECTED.sub(" ", text)
    words = re.findall(r"[A-Za-z]{2,}", plain.lower())
    if not words:
        return 0.0
    common = {
        "the", "and", "you", "your", "this", "that", "what", "with",
        "have", "are", "was", "were", "but", "for", "from",
        "she", "they", "them", "could", "would",
        "should", "there", "here", "about", "know", "want", "like",
        "really", "then", "when", "where", "why", "how", "only",
        "still", "because", "been", "will", "into",
    }
    return sum(word in common for word in words) / len(words)


def editor_candidate_valid(
    source: str,
    draft: str,
    candidate: str,
    speaker: str = "",
    following: str = "",
    *,
    rewrite_ok: bool = False,
) -> bool:
    """rewrite_ok: belirli bir sorun (ör. kutuya sığmama) için istenen düzeltme; taslaktan belirgin biçimde kısalması
    ya da değişmesi beklenir, benzerlik/uzunluk oranı denetimi atlanır."""
    if not candidate or not protected_content_valid(source, candidate, ignore_breaks=rewrite_ok):
        return False
    lowered = candidate.lower()
    refusal_markers = (
        "yardımcı olamam",
        "bu içeriği çeviremem",
        "bu talebi yerine getiremem",
        "i can't assist",
        "i cannot assist",
    )
    if any(marker in lowered for marker in refusal_markers):
        return False
    source_plain = PROTECTED.sub("", source).strip()
    draft_plain = PROTECTED.sub("", draft).strip()
    candidate_plain = PROTECTED.sub("", candidate).strip()
    draft_residue = english_residue_ratio(draft)
    candidate_residue = english_residue_ratio(candidate)
    needs_retranslation = (
        source_plain.casefold() == draft_plain.casefold()
        or draft_residue >= 0.15
    )
    if source_plain:
        ratio = len(candidate_plain) / max(1, len(source_plain))
        if ratio < 0.22 or (ratio > 3.2 and len(candidate_plain) > 30):      # kısaltma açılabilir: "SFX" → "Ses Efektleri"
            return False
    if draft_plain:
        draft_ratio = len(candidate_plain) / max(1, len(draft_plain))
        similarity = difflib.SequenceMatcher(
            None,
            draft_plain.casefold(),
            candidate_plain.casefold(),
        ).ratio()
        if not needs_retranslation and not rewrite_ok and (
            draft_ratio < 0.65 or draft_ratio > 1.40 or similarity < 0.78
        ):
            return False
    if needs_retranslation and candidate_plain.casefold() != draft_plain.casefold():
        # Kısa satırda ("Quit") taslakta da sayılan sözcük olmayabilir: yalnızca gerçekten İngilizce kalan öneri elenir
        if candidate_residue >= max(draft_residue * 0.6, 0.15):
            return False
    speaker_marker = speaker.strip()
    if (
        speaker_marker
        and speaker_marker.casefold() not in {"anlatıcı", "narrator"}
        and re.match(
            rf"^\s*(?:\*{re.escape(speaker_marker)}\*|"
            rf"{re.escape(speaker_marker)}\s*:)",
            candidate,
            flags=re.IGNORECASE,
        )
        and not re.match(
            rf"^\s*(?:\*{re.escape(speaker_marker)}\*|"
            rf"{re.escape(speaker_marker)}\s*:)",
            draft,
            flags=re.IGNORECASE,
        )
    ):
        return False
    following_plain = PROTECTED.sub("", following).strip()
    if (
        following_plain
        and len(following_plain) <= 24
        and following_plain.casefold() in candidate_plain.casefold()
        and following_plain.casefold() not in draft_plain.casefold()
        and following_plain.casefold() not in source_plain.casefold()
    ):
        return False
    if candidate_residue > draft_residue + 0.15:
        return False
    return True


# Baş harfleri büyük menü / eşya adlarında ("Save Game", "Healing Potion") çevrilmediğini gösteren sözcükler
_MENU_WORDS = menu_terms("tr", "renpy")
_LABEL_WORDS = frozenset(w for key in _MENU_WORDS for w in re.findall(r"[a-z]{3,}", key.lower())) | frozenset(
    "game over sure travel fast key item items potion healing sword shield armor ring bow staff attack defense magic skill "
    "level quest map shop buy sell equip empty slot you your are the and with not delete select".split())


def _left_untranslated(text: str) -> bool:
    """Taslağı kaynağın aynısı olan satır düzeltilmeli mi? Adlar ("Cestus"), inlemeler ("Hya, ah, mmm") ve zaten Türkçe
    satırlar aynen kalabilir; menü sözcükleri ve küçük harfli sözcük içeren satırlar çevrilmemiştir."""
    if text.strip() in _MENU_WORDS or translation_check.problem(text, text):
        return True
    if text_discovery.already_turkish(text) or (re.search(r"[ğışĞİŞ]", text) and not english_residue_ratio(text)):
        return False
    words = re.findall(r"[^\W\d_]+", re.sub(r"\\[A-Za-z]+(?:\[[^\]]*\]|<[^>]*>)?|_[A-Z]+_|-\w+", " ", text))
    if len(words) > 1 and any(w.lower() in _LABEL_WORDS for w in words):
        return True
    return any(w.islower() and len(w) > 2 and not interjection_only(w) and not re.search(r"(.)\1\1", w) for w in words)


def quality_entry_needs_edit(entry: QualityEntry) -> bool:
    source = PROTECTED.sub("", entry.source).strip()
    draft = PROTECTED.sub("", entry.draft).strip()
    if not source or not draft:
        return False
    if source.casefold() == draft.casefold():
        return _left_untranslated(source)
    if english_residue_ratio(entry.draft) >= 0.15 or translation_check.problem(entry.source, entry.draft):
        return True
    # Boy oranı yalnızca cümlelerde anlamlıdır: "On" → "Açık" ya da Japoncadan çeviri doğal olarak uzar
    if len(source) < 25 or translation_check.has_cjk(source):
        return False
    return not 0.5 <= len(draft) / len(source) <= 1.9


def write_quality_replacements(resolved: dict[tuple[Path, int], str]):
    by_file = collections.defaultdict(dict)
    for (path, index), value in resolved.items():
        by_file[path][index] = value
    for path, replacements in by_file.items():
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        changed_file = False
        for index, value in replacements.items():
            raw = lines[index]
            ending = "\r\n" if raw.endswith("\r\n") else "\n" if raw.endswith("\n") else ""
            body = raw[: -len(ending)] if ending else raw
            target = last_literal_match(body)
            if not target:
                continue
            replacement = (
                body[: target.start()]
                + encode_literal(value)
                + body[target.end():]
                + ending
            )
            if replacement != raw:
                lines[index] = replacement
                changed_file = True
        if changed_file:
            atomic_write_text(path, "".join(lines))


QUALITY_SYSTEM_TR = (
    "Sen deneyimli bir video oyunu / görsel roman yerelleştirme editörüsün. Her öğede İngilizce kaynak ('en'), "
    "Türkçe taslak çeviri ('tr'), konuşan karakter ('speaker') ve önceki satırlar ('context') var.\n"
    "Görevin taslağı düzeltmek: anlam hataları, çevrilmeden kalan İngilizce, doğal olmayan veya robotik ifadeler, "
    "karakterin konuşma tarzına ve önceki satırlara uymayan hitap.\n"
    "Kurallar: {i}, [mc], {color=...} gibi etiketleri ve değişkenleri harfi harfine koru. İyi olan taslağı "
    "gereksiz yere değiştirme. Konuşmacı adını cümleye ekleme. Sansür yapma. Öğede 'issue' alanı varsa tam olarak o "
    "sorunu düzelt (ör. karakter sınırı verilmişse anlamı koruyarak o sınıra sığacak kadar kısalt).\n"
    "YALNIZCA şu biçimde geçerli JSON dizi döndür: [{\"id\": 0, \"tr\": \"düzeltilmiş çeviri\"}, ...]"
)


def quality_system(target_lang: str = "tr") -> str:
    """Kalite editörü talimatı; Türkçe dışındaki dillerde İngilizce yazılır (model dili daha iyi izler)."""
    if target_lang == "tr":
        return QUALITY_SYSTEM_TR
    from languages import SUPPORTED_LANGUAGES
    language = SUPPORTED_LANGUAGES.get(target_lang)
    name = language.name_en if language else target_lang
    return (
        "You are an experienced video game localization editor. Each item has the English source ('en'), a draft "
        f"{name} translation ('tr'), the speaking character ('speaker') and previous lines ('context').\n"
        f"Fix the draft: meaning errors, untranslated English, unnatural or robotic {name}, and tone that does not fit the "
        "character or the previous lines.\n"
        "Rules: keep tags and variables such as {i}, [mc], {color=...}, \\C[1] exactly. Do not change a draft that is "
        "already good. Do not add the speaker's name to the sentence. Do not censor. If an item has an 'issue' field, fix "
        "exactly that problem (e.g. when a character limit is given, shorten it to fit while keeping the meaning).\n"
        'Return ONLY a valid JSON array in this form: [{"id": 0, "tr": "corrected translation"}, ...]'
    )


def _ask_again(waiting: list, ask: Callable[[list], list], batch_size: int, log: LogFn, tick: Callable[[], object]) -> int:
    """Yanıtı gelmeyen satırları küçük paketlerle bir kez daha ister (tek satır bütün paketi düşürebilir); yine yanıtsız
    kalanların sayısını döndürür."""
    if not waiting:
        return 0
    log(f"Kalite editörü: yanıt gelmeyen {len(waiting)} satır küçük paketlerle bir kez daha isteniyor.")
    small, silent, unanswered = max(1, batch_size // 4), 0, 0
    for start in range(0, len(waiting), small):
        chunk = waiting[start:start + small]
        left = ask(chunk) if silent < 3 else chunk        # üst üste üç yanıtsız paket: bağlantı / kota, zorlanmaz
        silent = silent + 1 if len(left) == len(chunk) else 0
        unanswered += len(left)
        tick()
    return unanswered


def quality_edit_pairs(
    sources: list[str],
    translations: dict[str, str],
    complete: Callable[[str, str], str],
    target_lang: str = "tr",
    log: LogFn = print,
    progress: ProgressFn | None = None,
    extra_instruction: str = "",
    batch_size: int = 20,
    issues: dict[str, str] | None = None,
    order: list[str] | None = None,
    report: dict[str, int] | None = None,
    settled: dict[str, str] | None = None,
    edits: dict[str, str] | None = None,
    brief: BatchContext | None = None,
) -> dict[str, str]:
    """
    Ren'Py dışındaki motorlar için kalite editörü: sorunlu taslaklar (çevrilmemiş, İngilizce kalıntılı, boyu tutarsız)
    oyundaki sıralarıyla, önceki iki satır bağlam olarak gönderilir. Yalnızca doğrulamadan geçen düzeltmeler döner.
    issues: {kaynak: sorun açıklaması} verilirse yalnızca bu satırlar, sorunlarıyla birlikte gönderilir (editördeki
    "incelenmeli" satırlar). order: bağlam için satırların oyundaki sırası (verilmezse sources). Yanıt gelmeyen satırlar
    (filtre, bağlantı, eksik yanıt) sonda küçük paketlerle bir kez daha istenir. report verilirse düzeltilmeyenlerin
    sayısı nedenine göre yazılır: unanswered, rejected (etiket / dil denetimi), unchanged.
    settled: {kaynak: modelin gördüğü son çeviri}; çevirisi o günden beri değişmeyen satır yeniden gönderilmez, yeni
    görülenler eklenir. edits: düzeltmeler geldikçe bu sözlüğe yazılır (iş durdurulursa gelenler kaybolmaz).
    brief: oyunun terimleri, karakterleri ve satır sırası; pakete düşen kısmı talimata eklenir.
    """
    settled = {} if settled is None else settled
    system = quality_system(target_lang) + (f"\n\n{extra_instruction}" if extra_instruction else "")
    order = order if order is not None else (brief.order if brief and brief.order else sources)
    position = {s: i for i, s in enumerate(order)}
    entries = []
    for index, source in enumerate(sources):
        draft = translations.get(source) or (source if issues and source in issues else None)
        if draft:
            at = position.get(source, index)
            entry = QualityEntry(Path("."), index, source, draft, "", order[max(0, at - 2):at], "")
            if (issues and source in issues) or (
                    not issues and settled.get(source) != draft and quality_entry_needs_edit(entry)):
                entries.append(entry)
    log(f"Kalite editörü: {len(sources)} satır · düzeltme adayı {len(entries)}")
    edits = {} if edits is None else edits
    counts = {"unanswered": 0, "rejected": 0, "unchanged": 0}

    def ask(chunk: list[QualityEntry]) -> list[QualityEntry]:
        """Bir paketi modele gönderir, geçerli önerileri edits'e ekler; yanıtı gelmeyen satırları döndürür."""
        payload = [{"id": n, "speaker": brief.speakers.get(e.source, "") if brief else "", "context": e.previous, "en": e.source, "tr": e.draft,
                    **({"issue": issues[e.source]} if issues and e.source in issues else {})} for n, e in enumerate(chunk)]
        try:
            note = brief.note([e.source for e in chunk], target_lang, lines=False, numbers=False) if brief else ""
            parsed = parse_editor_json(complete(system + note, json.dumps(payload, ensure_ascii=False)))
        except TranslationCancelled:
            raise
        except Exception as exc:
            log(f"Kalite editörü uyarısı: {exc}")
            parsed = {}
        for n, entry in enumerate(chunk):
            candidate = parsed.get(n)
            if not candidate:
                continue
            if "\r\n" in entry.draft:          # model satır sonunu "\n" yazar; oyunun biçimi korunur
                candidate = re.sub(r"\r?\n", "\r\n", candidate)
            if candidate == entry.draft:
                counts["unchanged"] += 1
            elif editor_candidate_valid(entry.source, entry.draft, candidate, "", "", rewrite_ok=bool(issues)) \
                    and not translation_check.problem(entry.source, candidate, target_lang):
                edits[entry.source] = candidate
            else:
                counts["rejected"] += 1
            settled[entry.source] = edits.get(entry.source, entry.draft)
        return [entry for n, entry in enumerate(chunk) if not parsed.get(n)]

    waiting: list[QualityEntry] = []
    for start in range(0, len(entries), batch_size):
        waiting += ask(entries[start:start + batch_size])
        if progress:
            progress(min(start + batch_size, len(entries)), len(entries))
    counts["unanswered"] = _ask_again(waiting, ask, batch_size, log, lambda: progress and progress(len(entries), len(entries)))
    log(f"Kalite editörü: {len(edits)} satır düzeltildi"
        + "".join(f" · {label} {counts[key]}" for key, label in (("unanswered", "yanıt gelmeyen"),
                                                                 ("rejected", "denetimden geçmeyen"),
                                                                 ("unchanged", "model değiştirmedi")) if counts[key]) + ".")
    if report is not None:
        report.update(counts)
    return edits


def quality_edit_with_llm(
    tl_dir: Path,
    cache_path: Path,
    complete: Callable[[str, str], str],
    log: LogFn = print,
    progress: ProgressFn | None = None,
    extra_instruction: str = "",
    batch_size: int = 20,
    only_flagged: bool = True,
    target_lang: str = "tr",
    brief: BatchContext | None = None,
    skip: Collection[str] = (),
) -> dict[str, int]:
    """
    Kalite editörü: Türkçe taslakları bağlamıyla (konuşmacı + önceki satırlar) bir sohbet modeline
    gönderip düzeltir. `complete(system, user) -> str` herhangi bir sağlayıcı olabilir. Öneriler
    `editor_candidate_valid` ile doğrulanır; etiketi bozan veya taslaktan aşırı sapan öneri uygulanmaz.
    skip: dokunulmayacak kaynaklar (Editör'de onaylanan satırlar).
    """
    entries = [e for e in collect_quality_entries(tl_dir) if e.source not in skip]
    candidates = [e for e in entries if quality_entry_needs_edit(e)] if only_flagged else entries
    quality_path = cache_path.with_name(cache_path.stem + "_quality.json")
    try:
        qcache: dict[str, str] = json.loads(quality_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        qcache = {}
    system = quality_system(target_lang) + (f"\n\n{extra_instruction}" if extra_instruction else "")
    resolved: dict[tuple[Path, int], str] = {}
    source_updates: dict[str, str] = {}
    pending = []
    for entry in candidates:
        key = quality_cache_key(entry, tl_dir)
        if key in qcache:
            value = qcache[key]
            if value != entry.draft and editor_candidate_valid(entry.source, entry.draft, value, entry.speaker, entry.following):
                resolved[(entry.path, entry.index)] = value
            continue
        pending.append((key, entry))
    log(f"Kalite editörü: {len(entries)} satır · düzeltme adayı {len(candidates)} · modele gidecek {len(pending)}")
    edited = rejected = 0

    def flush():
        atomic_write_text(quality_path, json.dumps(qcache, ensure_ascii=False))

    def ask(chunk: list) -> list:
        """Bir paketi modele gönderir, geçerli önerileri kaydeder; yanıtı gelmeyen satırları döndürür."""
        nonlocal edited, rejected
        payload = [{"id": n, "speaker": e.speaker, "context": e.previous[-2:], "en": e.source, "tr": e.draft}
                   for n, (_, e) in enumerate(chunk)]
        try:
            note = brief.note([e.source for _, e in chunk], target_lang, lines=False, numbers=False) if brief else ""
            parsed = parse_editor_json(complete(system + note, json.dumps(payload, ensure_ascii=False)))
        except TranslationCancelled:
            raise
        except Exception as exc:
            log(f"Kalite editörü uyarısı: {exc}")
            parsed = {}
        for n, (key, entry) in enumerate(chunk):
            candidate = parsed.get(n)
            if candidate and candidate != entry.draft and editor_candidate_valid(
                    entry.source, entry.draft, candidate, entry.speaker, entry.following):
                resolved[(entry.path, entry.index)] = candidate
                source_updates[entry.source] = candidate
                qcache[key] = candidate
                edited += 1
            elif candidate:
                qcache[key] = entry.draft
                rejected += candidate != entry.draft
        flush()
        return [item for n, item in enumerate(chunk) if not parsed.get(n)]

    waiting: list = []
    for start in range(0, len(pending), batch_size):
        waiting += ask(pending[start:start + batch_size])
        if progress:
            progress(min(start + batch_size, len(pending)), len(pending))
    unanswered = _ask_again(waiting, ask, batch_size, log, lambda: progress and progress(len(pending), len(pending)))
    write_quality_replacements(resolved)
    if source_updates and cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            cache.update(source_updates)
            _write_cache_file(cache, cache_path)
        except (OSError, ValueError):
            pass
    log(f"Kalite editörü: {edited} satır düzeltildi, {rejected} öneri doğrulamadan geçemedi, {len(resolved)} satır yazıldı"
        + (f", {unanswered} satıra yanıt gelmedi." if unanswered else "."))
    return {"checked": len(entries), "candidates": len(candidates), "edited": edited,
            "rejected": rejected, "applied": len(resolved)}
