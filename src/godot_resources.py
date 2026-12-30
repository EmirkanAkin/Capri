"""
Capri — Godot kaynak dosyalarındaki ve diyalog eklentilerindeki metinler
========================================================================
Oyunun kendi veri kaynakları (eşya, görev, diyalog) üç biçimde dışa aktarılır; üçünde de metnin yeri bulunur ve yalnızca
o yer değiştirilir (dosyanın geri kalanı bayt bayt aynıdır):

* ``.tres``  — metin kaynağı. Dialogue Manager'ın içe aktardığı diyaloglar da budur (.godot/imported/*.tres).
* ``.res``   — aynı kaynağın ikili hâli (dışa aktarırken metin kaynakları buna çevrilir). Dizenin boyu değişince alt
  kaynakların konum tablosu kaydırılır. Sıkıştırılmış olanlar (RSCC) açılıp sıkıştırmasız yazılır; Godot ikisini de okur.
* ``.dtl``   — Dialogic 2 zaman çizelgesi: her satır bir olay; konuşma satırları ve "- seçenek" satırları metindir.

Yalnızca oyunun kendi betikli kaynakları (türü "Resource") okunur; ağ, malzeme, animasyon gibi motor kaynaklarına bakılmaz.
Hangi alanın metin olduğuna motor karar verir (engine_godot): burada her dize, alan adıyla (kanal) birlikte döner.
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional

import godot_formats as gf
import loose_text
from fileio import MAX_UNPACKED, inflate

MAX_RESOURCE = 24 << 20
_SKIP_PROPS = re.compile(r"^(resource_name|resource_path|resource_local_to_scene|script|metadata/.*|raw_text|uid)$")


@dataclass
class Text:
    """Kaynaktaki bir dize: kanal (özellik adı / sözlük anahtarı), değeri ve yeri."""
    channel: str
    text: str
    start: int
    end: int


@dataclass
class ResourceTexts:
    data: object                       # .tres / .dtl: metin (str); .res: bayt
    texts: List[Text] = field(default_factory=list)
    write: Callable[[Dict[int, str]], bytes] = lambda new: b""      # {texts içindeki sıra: yeni metin} → dosya


# ── .tres ────────────────────────────────────────────────────────────────────
_TRES_TOKEN = re.compile(r'(?P<str>[&^]?"(?:[^"\\]|\\.)*")|(?P<open>[{\[(])|(?P<close>[}\])])|(?P<colon>:)|(?P<comma>,)'
                         r'|(?P<head>^\[(?:gd_resource|ext_resource|sub_resource|resource|node|connection|editable)\b[^\n]*\]\s*?$)'
                         r"|(?P<prop>^[A-Za-z_][\w/]*(?=\s*=))", re.S | re.M)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}


def unescape(raw: str) -> str:
    def one(m: "re.Match[str]") -> str:
        code = m.group(1)
        return chr(int(code[1:], 16)) if len(code) > 1 else _ESCAPES.get(code, code)
    return re.sub(r"\\(u[0-9a-fA-F]{4}|U[0-9a-fA-F]{6}|.)", one, raw, flags=re.S)


def _escape(new: str, raw: str) -> str:
    out = new.replace("\\", "\\\\").replace('"', '\\"')
    return out.replace("\n", "\\n") if "\n" not in raw else out


def tres_texts(source: str) -> List[Text]:
    """Metin kaynağındaki dizeler. Kanal: özellik adı; sözlük içindeyse "özellik/anahtar" (iç içe sözlükte en içteki)."""
    out: List[Text] = []
    prop, keys = "", []                # keys: açık her ayracın geçerli anahtarı (dizide üstündeki geçerlidir)
    pending: Optional[Text] = None     # sözlükte anahtar mı değer mi, ardından gelen ":" belirler

    def flush() -> None:
        nonlocal pending
        if pending is not None:
            out.append(pending)
            pending = None

    for m in _TRES_TOKEN.finditer(source):
        kind = m.lastgroup
        if kind == "str":
            flush()
            raw = m.group(0)
            if raw[0] == '"':
                key = next((k for k in reversed(keys) if k), "")
                pending = Text(f"{prop}/{key}" if key else prop, unescape(raw[1:-1]), m.start() + 1, m.end() - 1)
            else:                       # &"ad" (StringName) ve ^"yol" ekrana gelmez ama sözlük anahtarı olabilir
                pending = Text("", unescape(raw[2:-1]), -1, -1)
        elif kind == "colon":
            if pending is not None and keys:
                keys[-1] = pending.text
                pending = None
        else:
            flush()
            if kind == "open":
                keys.append("")
            elif kind == "close" and keys:
                keys.pop()
            elif kind in ("prop", "head") and not keys:
                prop = m.group(0) if kind == "prop" else ""
    flush()
    return [t for t in out if t.start >= 0 and t.channel and not _SKIP_PROPS.match(t.channel.split("/")[0])]


def read_tres(data: bytes) -> Optional[ResourceTexts]:
    decoded = loose_text.decode(data)
    if decoded is None or not decoded[0].lstrip("\ufeff").startswith("[gd_resource"):
        return None
    source, encoding = decoded
    texts = tres_texts(source)

    def write(new: Dict[int, str]) -> bytes:
        parts, last = [], 0
        for index in sorted(new, key=lambda i: texts[i].start):
            t = texts[index]
            parts += [source[last:t.start], _escape(new[index], source[t.start:t.end])]
            last = t.end
        return ("".join(parts) + source[last:]).encode(encoding)

    return ResourceTexts(source, texts, write)


# ── .res ─────────────────────────────────────────────────────────────────────
def decompress(data: bytes) -> bytes:
    """RSCC (FileAccessCompressed): "RSCC", kip, blok boyu, toplam boy, blok boyları, bloklar, "RSCC"."""
    mode, block, total = struct.unpack_from("<3I", data, 4)
    if not block or total > MAX_UNPACKED:
        raise gf.GodotFormatError("sıkıştırılmış kaynağın boyu geçersiz")
    count = total // block + 1
    sizes = struct.unpack_from(f"<{count}I", data, 16)
    pos, out = 16 + 4 * count, bytearray()
    for index, size in enumerate(sizes):
        want = total % block if index == count - 1 else block
        out += _inflate(mode, data[pos:pos + size], want) if want else b""
        pos += size
    if len(out) != total:
        raise gf.GodotFormatError("sıkıştırılmış kaynağın boyu tutmuyor")
    return bytes(out)


def _inflate(mode: int, chunk: bytes, want: int) -> bytes:
    if mode == 2:
        import zstandard
        return zstandard.ZstdDecompressor().decompress(chunk, max_output_size=want)
    if mode in (1, 3):
        return inflate(chunk, want, 15 if mode == 1 else 31)
    raise gf.GodotFormatError(f"kaynak sıkıştırması desteklenmiyor ({mode})")


def read_res(data: bytes) -> Optional[ResourceTexts]:
    """İkili kaynaktaki dizeler; motorun kendi türündeki kaynaklarda None."""
    if data[:4] == b"RSCC":
        data = decompress(data)
    if gf.resource_type(data) != "Resource":
        return None
    layout = gf.resource_layout(data)
    texts = [Text(channel, value, start, end) for channel, value, start, end in layout.strings
             if channel and not _SKIP_PROPS.match(channel.split("/")[0])]

    def write(new: Dict[int, str]) -> bytes:
        return gf.replace_strings(data, layout, {(texts[i].start, texts[i].end): value for i, value in new.items()})

    return ResourceTexts(data, texts, write)


# ── Dialogic 2 (.dtl) ────────────────────────────────────────────────────────
# Metin olmayan olaylar: [kısa kod], koşullar, değişkenler, etiketler, sahneye giriş / çıkış, yorumlar. Dialogic böyle
# başlayan bir konuşmayı "\" ile yazar, yani işaretsiz satır gerçekten olaydır.
_EVENT = re.compile(r"^(?:\[[a-z_]+(?:\s[^\]]*)?\]\s*$|#|(?:if|elif|match)\b.*:\s*$|else\s*:|(?:do|set|label|jump|join|leave|"
                    r"update)\s|return\s*$|<Empty Text Event>)")
_SPEAKER = re.compile(r'^\s*(?:"[^"\n]*"|[^"\s:\\][^:\n\\(]*?|[^\s:\\"]+)?\s*(?:\([^)\n]*\))?\s*(?<!\\):\s*')
_CHOICE = re.compile(r"^-\s*(.*?)\s*(?:\|.*|\[(?:if|else|alt_text)\b.*)?$")


def dtl_texts(source: str) -> List[Text]:
    out: List[Text] = []
    lines = source.split("\n")
    pos, i = 0, 0
    while i < len(lines):
        start, line = pos, lines[i]
        pos += len(line) + 1
        i += 1
        body = line.rstrip("\r")
        indent = len(body) - len(body.lstrip())
        stripped = body.strip()
        if not stripped or _EVENT.match(stripped):
            continue
        if stripped.startswith("-"):
            m = _CHOICE.match(body[indent:])
            if m and m.group(1):
                out.append(Text("choice", unescape_dtl(m.group(1)), start + indent + m.start(1), start + indent + m.end(1)))
            continue
        begin = start + indent
        end = start + len(body.rstrip())
        while body.endswith("\\") and i < len(lines):       # "\" ile biten satır aynı konuşmanın devamıdır
            body = lines[i].rstrip("\r")
            end = pos + len(body.rstrip())
            pos += len(lines[i]) + 1
            i += 1
        raw = source[begin:end]
        speaker = _SPEAKER.match(raw)
        if speaker:
            begin += speaker.end()
        elif raw.startswith("\\"):
            begin += 1
        if begin < end:
            out.append(Text("text", unescape_dtl(source[begin:end]), begin, end))
    return out


def unescape_dtl(raw: str) -> str:
    return re.sub(r"\\\r?\n[ \t]*", "\n", raw).replace("\\:", ":")


def read_dtl(data: bytes) -> Optional[ResourceTexts]:
    decoded = loose_text.decode(data)
    if decoded is None:
        return None
    source, encoding = decoded
    texts = dtl_texts(source)

    def write(new: Dict[int, str]) -> bytes:
        parts, last = [], 0
        for index in sorted(new, key=lambda i: texts[i].start):
            t = texts[index]
            line_start = source.rfind("\n", 0, t.start) + 1
            follow = re.search(r"\\\r?\n([ \t]*)", source[t.start:t.end])      # devam satırının kendi girintisi
            indent = follow.group(1) if follow else re.match(r"[ \t]*", source[line_start:]).group(0)
            value = re.sub(r"\n+", "\n", new[index].strip())
            if t.channel == "choice":
                value = value.replace("\n", " ").replace("|", "/")
            else:
                value = value.replace(":", "\\:")
                alone = source[line_start:t.start].strip() in ("", "\\")
                if alone and source[t.start - 1:t.start] != "\\" and (_EVENT.match(value) or value[:1] in "-["):
                    value = "\\" + value        # çeviri bir olaya benziyor: Dialogic'in kendi işaretiyle ayrılır
                value = value.replace("\n", "\\\n" + indent)
            parts += [source[last:t.start], value]
            last = t.end
        return ("".join(parts) + source[last:]).encode(encoding)

    return ResourceTexts(source, texts, write)


def read(path: str, data: bytes) -> Optional[ResourceTexts]:
    """Kaynaktaki dizeler; bu tür bir kaynak değilse None. Bozuk dosyada GodotFormatError."""
    if len(data) > MAX_RESOURCE:
        return None
    lower = path.lower()
    try:
        if lower.endswith(".dtl"):
            return read_dtl(data)
        if data[:4] in (b"RSRC", b"RSCC"):
            return read_res(data)
        return read_tres(data) if lower.endswith(".tres") else None
    except (struct.error, IndexError, UnicodeDecodeError) as error:
        raise gf.GodotFormatError(f"kaynak bozuk: {error}") from error


__all__ = ["Text", "ResourceTexts", "read", "tres_texts", "dtl_texts", "decompress"]
