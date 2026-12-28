"""
Capri — RPG Maker 2000 / 2003 veri dosyaları (LCF)
==================================================
RPG_RT.ldb (veritabanı) ve Map####.lmu (haritalar) aynı yapıdadır: başlık dizesi, ardından numaralı alanlar
(numara, uzunluk, içerik; hepsi 7'şer bitlik BER sayısı), 0 numarasıyla biter. Alanın içeriği dize, kayıt dizisi ya da
olay komutu listesi olabilir.

Dosya tek geçişte okunup yeniden kurulur (``rewrite``): ziyaretçiye her dize ve her komut listesi gösterilir, değiştirmediği
her şey ham baytlarıyla kopyalanır, değişen yerin üstündeki uzunluklar yenilenir. Okumak da aynı yoldur; bu yüzden hiçbir
şey değişmeyince çıktının girdiyle bayt bayt aynı olması dosyanın doğru anlaşıldığının kanıtıdır.

Yapı: EasyRPG / liblcf'in belgelediği alan numaraları (kod alınmadı).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple, Union

DATABASE, MAP = "LcfDataBase", "LcfMapUnit"

SHOW_MESSAGE, MESSAGE_LINE = 10110, 20110
FACE, CHOICES, CHOICE, NUMBER_INPUT = 10130, 10140, 20140, 10150
HERO_NAME, HERO_TITLE, CONDITION = 10610, 10620, 12010


class LcfError(ValueError):
    pass


# ── Alan tabloları ───────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Text:
    """Dize alanı; kanal, metnin oyunda nerede göründüğünü söyler."""
    channel: str


@dataclass(frozen=True)
class Records:
    """Kayıt dizisi: sayı, sonra her kayıt için numara ve alanlar."""
    fields: Dict[int, object] = field(hash=False)


@dataclass(frozen=True)
class Commands:
    """Olay komutları; bayt uzunlukları ayrıca size_field numaralı alanda durur."""
    size_field: int


_TERM = {number: Text("term") for number in range(0x01, 0xA0) if number not in (0x7F, 0x80, 0x81, 0x82)}
_TERM.update({number: Text("abbr") for number in (0x7F, 0x80, 0x81, 0x82)})      # EX, Lv, HP, MP: iki harflik yer
_FILE = Text("file")
DATABASE_FIELDS = {
    0x0B: Records({0x01: Text("actor"), 0x02: Text("title"), 0x03: _FILE, 0x0F: _FILE, 0x43: Text("command")}),
    0x0C: Records({0x01: Text("skill"), 0x02: Text("description"), 0x03: Text("message"), 0x04: Text("message")}),
    0x0D: Records({0x01: Text("item"), 0x02: Text("description")}),
    0x0E: Records({0x01: Text("enemy"), 0x02: _FILE}),
    0x0F: Records({0x0B: Records({0x0C: Commands(0x0B)})}),
    0x11: Records({0x01: Text("attribute")}),
    0x12: Records({0x01: Text("state"), **{number: Text("message") for number in range(0x33, 0x38)}}),
    0x15: _TERM,
    0x16: {0x0A: Text("version"), **{number: _FILE for number in (0x0B, 0x0C, 0x0D, 0x11, 0x12, 0x13, 0x14)}},
    0x19: Records({0x16: Commands(0x15)}),
    0x1D: {0x0A: Records({0x01: Text("command")})},
    0x1E: Records({0x01: Text("class")}),
}
MAP_FIELDS = {0x20: _FILE, 0x51: Records({0x05: Records({0x15: _FILE, 0x34: Commands(0x33)})})}
FIELDS = {DATABASE: DATABASE_FIELDS, MAP: MAP_FIELDS}


@dataclass
class Command:
    code: int
    indent: int
    text: bytes
    params: bytes = b"\0"          # sayı + parametreler, ham
    raw: Optional[bytes] = None    # okunduğu gibi; değişen komutta None

    def data(self) -> bytes:
        return self.raw if self.raw is not None else \
            ber(self.code) + ber(self.indent) + ber(len(self.text)) + self.text + self.params


OnText = Callable[[str, bytes], Optional[bytes]]                      # (kanal, dize) → yeni dize ya da None
OnCommands = Callable[[List[Command]], Optional[List[Command]]]       # komutlar → yeni liste ya da None


# ── BER ──────────────────────────────────────────────────────────────────────
def ber(value: int) -> bytes:
    out = [value & 0x7F]
    value >>= 7
    while value:
        out.append(value & 0x7F | 0x80)
        value >>= 7
    return bytes(reversed(out))


def _read(data: bytes, pos: int) -> Tuple[int, int]:
    value = 0
    for _ in range(6):
        if pos >= len(data):
            raise LcfError("dosya beklenmedik yerde bitiyor")
        byte = data[pos]
        pos += 1
        value = value << 7 | byte & 0x7F
        if byte < 0x80:
            return value, pos
    raise LcfError("sayı okunamadı")


# ── Okuma / yazma ────────────────────────────────────────────────────────────
def header(data: bytes) -> str:
    """"LcfDataBase" / "LcfMapUnit"; LCF dosyası değilse boş."""
    try:
        size, pos = _read(data, 0)
        name = data[pos:pos + size].decode("ascii")
        return name if name.startswith("Lcf") and len(name) == size else ""
    except (LcfError, UnicodeDecodeError):
        return ""


def is_2003(database: bytes) -> bool:
    """Veritabanı RPG Maker 2003'ün mü (sürüm alanı yalnızca onda vardır)."""
    found: List[bytes] = []
    rewrite(database, lambda channel, raw: found.append(raw) if channel == "version" else None, lambda commands: None)
    return any(_read(raw, 0)[0] >= 2003 for raw in found)


def rewrite(data: bytes, on_text: OnText, on_commands: OnCommands) -> bytes:
    fields = FIELDS.get(header(data))
    if fields is None:
        raise LcfError("RPG Maker 2000 / 2003 dosyası değil")
    start = _read(data, 0)[1] + len(header(data))
    body, end = _fields(data, start, fields, on_text, on_commands, True)
    return data[:start] + body + data[end:]


def _fields(data: bytes, pos: int, known: Dict[int, object], on_text: OnText, on_commands: OnCommands,
            top: bool = False) -> Tuple[bytes, int]:
    """0 numarasına kadar bütün alanlar: (yeni baytlar, bittiği yer)."""
    parts: List[bytes] = []
    places: Dict[int, int] = {}             # alan numarası → parts içindeki sırası
    while True:
        if top and pos >= len(data):
            return b"".join(parts), pos     # dosyanın sonunda 0 olmayabilir
        begin = pos
        number, pos = _read(data, pos)
        if not number:
            parts.append(data[begin:pos])
            return b"".join(parts), pos
        size, start = _read(data, pos)
        pos = start + size
        if pos > len(data):
            raise LcfError("alan dosyanın dışına taşıyor")
        rule = known.get(number)
        places[number] = len(parts)
        parts.append(data[begin:pos])
        if rule is None or not size:
            continue
        body = data[start:pos]
        new = _value(body, rule, on_text, on_commands)
        if new == body:
            continue
        parts[-1] = ber(number) + ber(len(new)) + new
        if isinstance(rule, Commands):
            if rule.size_field not in places:
                raise LcfError("komut listesinin uzunluk alanı yok")
            length = ber(len(new))
            parts[places[rule.size_field]] = ber(rule.size_field) + ber(len(length)) + length


def _value(body: bytes, rule: Union[Text, Records, Commands, dict], on_text: OnText, on_commands: OnCommands) -> bytes:
    if isinstance(rule, Text):
        new = on_text(rule.channel, body)
        return body if new is None else new
    if isinstance(rule, Commands):
        commands = _commands(body)
        new_list = on_commands(commands)
        return body if new_list is None else b"".join(c.data() for c in new_list)
    if isinstance(rule, Records):
        count, pos = _read(body, 0)
        parts = [body[:pos]]
        for _ in range(count):
            begin = pos
            _number, pos = _read(body, pos)
            parts.append(body[begin:pos])
            new, pos = _fields(body, pos, rule.fields, on_text, on_commands)
            parts.append(new)
        return b"".join(parts) + body[pos:]
    new, pos = _fields(body, 0, rule, on_text, on_commands, True)
    return new + body[pos:]


def _commands(body: bytes) -> List[Command]:
    out, pos = [], 0
    while pos < len(body):
        begin = pos
        code, pos = _read(body, pos)
        indent, pos = _read(body, pos)
        size, pos = _read(body, pos)
        text = body[pos:pos + size]
        pos += size
        params = pos
        count, pos = _read(body, pos)
        for _ in range(count):
            _value_, pos = _read(body, pos)
        out.append(Command(code, indent, text, body[params:pos], body[begin:pos]))
    if pos != len(body) or b"".join(c.data() for c in out) != body:
        raise LcfError("olay komutları okunamadı")
    return out


__all__ = ["rewrite", "header", "is_2003", "Command", "LcfError", "DATABASE", "MAP", "ber"]
