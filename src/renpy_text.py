"""
Capri — Çeviri satırlarının ortak araçları
==========================================
Ren'Py betik satırındaki tırnaklı metin (oku / yaz), korunacak etiket ve yer tutucular, önbelleğin diske yazılması.
Ren'Py motoru, Gemini çevirisi, kalite editörü ve derleme denetimi kullanır.
"""
from __future__ import annotations

import ast
import collections
import json
import re
from pathlib import Path
from typing import Callable

from fileio import atomic_write_text


LogFn = Callable[[str], None]
ProgressFn = Callable[[int, int], None]

QUOTED_ANY = re.compile(r'("(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')')
PROTECTED = re.compile(
    r"(\{[^{}\r\n]*\}|\[[\w\.\!]+\[[\w\.\!]+\][^\[\]\r\n]*\]|\[[^\[\]\r\n]+\]|"
    r"%\([^)]+\)[#0 +\-]?\d*(?:\.\d+)?[a-zA-Z]|%%|%[sdif]|"
    r"https?://[^\s]+|\\[nrt]|\r\n|\r|\n)"
)
MASK = re.compile(r"XPH(\d{3})X")


def decode_literal(value: str) -> str:
    return ast.literal_eval(value)


def encode_literal(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def source_from_line(line: str) -> str | None:
    stripped = line.rstrip("\r\n")
    if stripped.lstrip().startswith("#"):
        position = stripped.index("#")
        stripped = stripped[:position] + stripped[position + 1 :]
    matches = list(QUOTED_ANY.finditer(stripped))
    if not matches:
        return None
    try:
        return decode_literal(matches[-1].group(1))
    except (SyntaxError, ValueError):
        return None


def last_literal_match(line: str):
    matches = list(QUOTED_ANY.finditer(line))
    return matches[-1] if matches else None


def can_skip_between_source_and_target(line: str) -> bool:
    stripped = line.strip()
    return (
        not stripped
        or stripped == "nvl clear"
        or stripped.startswith("nvl clear ")
        or stripped in {"window hide", "window show"}
        or stripped.startswith(("with ", "pause "))
    )


def find_source_before(lines: list[str], index: int) -> str | None:
    previous = index - 1
    while previous >= 0 and can_skip_between_source_and_target(lines[previous]):
        previous -= 1
    return source_from_line(lines[previous]) if previous >= 0 else None


def mask_text(text: str):
    values = []

    def replace(match):
        values.append(match.group(0))
        return f"XPH{len(values) - 1:03d}X"

    return PROTECTED.sub(replace, text), values


def unmask_text(text: str, values: list[str]) -> str | None:
    found = [int(value) for value in MASK.findall(text)]
    if sorted(found) != list(range(len(values))) or len(found) != len(values):
        return None
    for index, value in enumerate(values):
        text = text.replace(f"XPH{index:03d}X", value)
    return text


_RAW_BREAKS = ("\r\n", "\r", "\n")


def protected_content_valid(source: str, target: str, ignore_breaks: bool = False) -> bool:
    """Etiketler, yer tutucular ve satır sonları aynen korunmuş mu. ignore_breaks: çıplak satır sonları sayılmaz
    (satırları yeniden kaydırılan kısaltma düzeltmeleri)."""
    if not isinstance(source, str):
        source = str(source) if source is not None else ""
    if not isinstance(target, str):
        target = str(target) if target is not None else ""

    def tokens(text: str) -> collections.Counter:
        return collections.Counter(t for t in PROTECTED.findall(text) if not (ignore_breaks and t in _RAW_BREAKS))

    return tokens(source) == tokens(target) and not re.search(r"XPH\d", target, flags=re.IGNORECASE)


CACHE_FLUSH_INTERVAL = 5.0  # saniye; önbellek en fazla bu aralıkla diske yazılır


def _write_cache_file(cache: dict[str, str], cache_path: Path, skip: set[str] | None = None) -> None:
    """Önbelleği atomik olarak (geçici dosya + replace) diske yazar."""
    data = {k: v for k, v in cache.items() if k not in skip} if skip else cache
    atomic_write_text(cache_path, json.dumps(data, ensure_ascii=False))
