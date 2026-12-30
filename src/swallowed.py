"""
Capri — Atlanan hataların izi
=============================
Bazı adımlar düşse de iş sürmelidir (kapak resmi, sahne adı, bozuk tek dosya). Böyle bir hata yakalanınca buraya bildirilir
ve teknik günlüğe bir satır düşer; "neden boş çıktı" sorusu günlükten yanıtlanır. Aynı yerdeki aynı hata bir kez yazılır.

    except Exception:
        swallowed.note("Kapak resmi")            # sonra return / continue

Beklenen durum (ör. isteğe bağlı kütüphanenin kurulu olmaması) hata değildir: orada `except` satırına nedeni yazılır.
test_code_check bu ikisinden biri olmayan genel `except` bırakmaz.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Callable, Optional

sink: Optional[Callable[[str], None]] = None      # Capri açılırken teknik günlüğe bağlanır
LIMIT = 500                                       # bir oturumda yazılacak en çok farklı hata
_seen: set = set()
_lock = threading.Lock()


def note(where: str, detail: object = "") -> None:
    """`except` içinden çağrılır. where: ne yapılıyordu; detail: hangi dosya / ad (yinelenme denetimine girmez)."""
    kind, error, trace = sys.exc_info()
    if kind is None or sink is None:
        return
    while trace is not None and trace.tb_next is not None:
        trace = trace.tb_next
    place = f"{Path(trace.tb_frame.f_code.co_filename).name}:{trace.tb_lineno}" if trace else ""
    key = (where, kind, place)
    with _lock:
        if key in _seen or len(_seen) >= LIMIT:
            return
        _seen.add(key)
    text = " ".join(str(error).split())[:200]
    try:
        sink(f"Atlandı: {where}{f' ({detail})' if detail else ''}: {kind.__name__}: {text} [{place}]")
    except Exception:       # günlüğe yazılamaması işi durdurmamalı
        pass


__all__ = ["note"]
