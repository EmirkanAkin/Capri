"""Capri — Çeviri planı: bir çeviri çalışması boyunca bütün çeviri yollarının (genel yol, Ren'Py, Unity, Unreal)
modele göndermeden hemen önce uyguladığı ortak kurallar.

- Deneme: yalnızca ilk N yeni satır modele gider; kalanlar önbelleğe girmez, sonraki tam çeviride çevrilir.
- Dosya seçimi: seçilmeyen dosyalardaki satırlar (exclude) bu çalışmada modele gitmez; sonraki çeviride çevrilir.
- Zaten hedef dilde olan satırlar (kısmen çevrilmiş oyun) modele gitmez, olduğu gibi kalır.
- Karma motor: kısa arayüz satırları (menü, düğme, eşya adı) hazır yerel modelle çevrilir; diyaloglar seçili motorla.
- Bağlam: oyunun terimleri, karakterleri ve satır sırası (`brief`); her paketin talimatına yalnızca o pakete düşen
  kısmı yazılır (bkz. batch_request).

Uygulama çalışma başlarken begin(), bitince end() çağırır. Aynı anda tek çeviri çalıştığı için plan modül düzeyinde
tutulur (Gemini'nin paralel iş parçacıkları da aynı planı görür).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional

from batch_request import BatchContext

LogFn = Callable[[str], None]
SHORT_MAX_CHARS = 28
SHORT_MAX_WORDS = 3
_TAGGED = re.compile(r"[{}\[\]<>\\%]")
_SENTENCE = re.compile(r"[.!?…]\s*\S")


@dataclass
class Plan:
    limit: Optional[int] = None                                   # deneme: kalan yeni satır hakkı
    short_translate: Optional[Callable[[List[str]], Dict[str, str]]] = None
    brief: BatchContext = field(default_factory=BatchContext)     # terimler, karakterler, konuşanlar, satır sırası
    skipped: int = 0                                              # deneme sınırı ya da dosya seçimi yüzünden bekleyen satır
    sent: int = 0                                                 # modele gönderilen satır
    outputs: set = field(default_factory=set)                     # oyunda duran eski çeviriler (one_line): kaynak sayılmaz
    exclude: set = field(default_factory=set)                     # seçilmeyen dosyalardaki satırlar: bu çalışmada çevrilmez
    done_already: Optional[Callable[[str], bool]] = None          # satır zaten hedef dilde mi: olduğu gibi kalır, gönderilmez
    short_done: int = 0                                           # karma motorla çevrilen kısa satır
    half_price: bool = False                                      # satırlar toplu ve yarı fiyatlı istekle gitsin (half_price)
    accept_rest: Optional[Callable[[int], bool]] = None           # toplu istekte gelmeyen satırlar normal fiyatla istensin mi
    unwritten: List[str] = field(default_factory=list)            # çevirisi oyuna yazılamayan dosyalar


_plan = Plan()


def begin(limit: Optional[int] = None, short_translate: Optional[Callable[[List[str]], Dict[str, str]]] = None,
          exclude: Optional[set] = None, outputs: Optional[Iterable[str]] = None,
          done_already: Optional[Callable[[str], bool]] = None, brief: Optional[BatchContext] = None,
          half_price: bool = False, accept_rest: Optional[Callable[[int], bool]] = None) -> Plan:
    global _plan
    _plan = Plan(limit=limit, short_translate=short_translate, brief=brief or BatchContext(), done_already=done_already,
                 half_price=half_price, accept_rest=accept_rest,
                 exclude=set(exclude or ()), outputs={one_line(t) for t in outputs or ()})
    return _plan


def not_written(path: Path, error: Exception, log: LogFn = print) -> None:
    """Bir dosya yazılamadı (oyun açık, salt okunur…): diğer dosyalar yazılmayı sürdürür, sonuç ekranı bunu gösterir."""
    log(f"Yazılamadı: {Path(path).name} ({error})")
    if Path(path).name not in _plan.unwritten:
        _plan.unwritten.append(Path(path).name)


def one_line(text: str) -> str:
    """Satır kaydırması ve boşluk farkı yok sayılmış metin (oyuna yazılırken satırlar yeniden bölünebilir)."""
    return " ".join(text.split())


def end() -> Plan:
    global _plan
    done, _plan = _plan, Plan()
    return done


def current() -> Plan:
    return _plan


def is_short(text: str) -> bool:
    """Menü / düğme gibi kısa, etiketsiz, tek parça satır (cümle değil)."""
    t = text.strip()
    return 0 < len(t) <= SHORT_MAX_CHARS and len(t.split()) <= SHORT_MAX_WORDS \
        and not _TAGGED.search(t) and not _SENTENCE.search(t)


def _save(cache: dict, cache_path: Optional[Path]) -> None:
    if cache_path:
        from fileio import atomic_write_text
        atomic_write_text(Path(cache_path), json.dumps(dict(cache), ensure_ascii=False))


def prepare(missing: List[str], order: Optional[List[str]], cache: dict, cache_path: Optional[Path] = None,
            log: LogFn = print) -> List[str]:
    """Modele gidecek satırları döndürür: karma motor kısa satırları önbelleğe ekler, deneme sınırı kalanı keser.
    order: satırların oyundaki sırası (bağlam için)."""
    plan = _plan
    if order and len(order) > len(plan.brief.order):       # motor tam sırayı önceden vermiş olabilir (Ren'Py)
        plan.brief.set_order(order)
    plan.brief.known = cache
    if plan.outputs and missing:
        fresh = [s for s in missing if one_line(s) not in plan.outputs]
        if len(fresh) < len(missing):
            log(f"{len(missing) - len(fresh)} satır önceki çalışmada zaten çevrilmiş; yeniden gönderilmedi.")
            missing = fresh
    if plan.done_already and missing:
        ready = {s: s for s in missing if plan.done_already(s)}
        if ready:
            cache.update(ready)
            missing = [s for s in missing if s not in ready]
            log(f"{len(ready)} satır zaten hedef dilde; modele gönderilmedi.")
            _save(cache, cache_path)
    if plan.exclude and missing:
        kept = [s for s in missing if s not in plan.exclude]
        if len(kept) < len(missing):
            plan.skipped += len(missing) - len(kept)
            log(f"Dosya seçimi: seçilmeyen dosyalardaki {len(missing) - len(kept)} satır sonraki çeviriye kaldı.")
            missing = kept
    if plan.short_translate and missing:
        short = [s for s in missing if is_short(s)]
        got: Dict[str, str] = {}
        if short:
            try:
                got = {s: t for s, t in (plan.short_translate(short) or {}).items()
                       if isinstance(t, str) and t.strip() and t != s}             # aynen dönen satırı ana motor görsün
            except Exception as error:   # noqa: BLE001 — yerel model çalışmazsa satırlar ana motora gider
                log(f"Karma motor: yerel model çalışmadı ({error}); kısa satırlar ana motorla çevrilecek.")
        if got:
            cache.update(got)
            plan.short_done += len(got)
            missing = [s for s in missing if s not in got]
            log(f"Karma motor: {len(got)} kısa satır yerel modelle çevrildi.")
            _save(cache, cache_path)
    if plan.limit is not None:
        if len(missing) > plan.limit:
            plan.skipped += len(missing) - plan.limit
            log(f"Deneme çevirisi: {plan.limit} satır çevrilecek, {len(missing) - plan.limit} satır sonraki çeviriye kaldı.")
            missing = missing[:plan.limit]
        plan.limit -= len(missing)
    plan.sent += len(missing)
    return missing
