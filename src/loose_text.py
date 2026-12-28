"""
Capri — oyun klasöründe açık duran metin dosyaları: JSON, CSV, XML, Ink
======================================================================
Motorun kendi biçimi olmayan, oyunun çalışırken okuduğu dosyalar (Unity StreamingAssets, Godot paketindeki tablolar).
Dosya yeniden üretilmez: çevrilecek her metnin dosyadaki yeri bulunur, yalnızca o karakterler değiştirilir. Boşluklar,
yorumlar, alan sırası, satır sonları ve kodlama aynen kalır; hiçbir metin değişmezse dosya bayt bayt aynıdır.

Neyin metin olduğu:
- Dosya birden çok dil taşıyorsa ("en" / "fr" sütunları, alanları ya da etiketleri) yalnızca kaynak dilinki alınır.
- JSON'da alan adına ve değere bakılır (engine_json.select_strings); adı dil dosyasına benzemeyen dosyalarda ayrıca o
  alanın dosya boyunca okunacak metin taşıması gerekir (text_discovery.decide_channels).
- CSV'de sütun, XML'de etiket / öznitelik birlikte değerlendirilir.
- Ink (inkVersion taşıyan JSON): yalnızca ekrana yazılan metinler ve seçenekler; etiketler ve karşılaştırılan sözcükler
  alınmaz.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Callable, Dict, Iterable, List, Optional, Pattern, Sequence, Set, Tuple

import text_discovery as td
from unity_typed import lang_code

SUFFIXES = (".json", ".csv", ".xml")
MAX_SIZE = 32 << 20
_LANGUAGE_FILE = re.compile(r"locali[sz]|i18n|translat|\blang(?:uage)?s?\b|strings?\b|dialog|texts?\b|subtitle|captions?\b",
                            re.I)


@dataclass
class Cell:
    """Dosyadaki bir metin: yeri, çözülmüş hâli ve yeni metni o yere uygun yazan işlev (kaçışlar, tırnaklar)."""
    key: str
    text: str
    start: int
    end: int
    encode: Callable[[str], str] = str


@dataclass
class LooseFile:
    kind: str                    # json | ink | csv | xml | başka okuyucuların türü
    text: str
    encoding: str
    cells: List[Cell] = field(default_factory=list)
    shape: Optional[Callable[[str], object]] = None    # dosyanın metin dışındaki yapısı: yazmadan sonra aynı kalmalı

    def write(self, translations: Dict[str, str]) -> Tuple[bytes, int]:
        """(yeni içerik, değişen metin). Yapı bozulacaksa ya da harfler dosyanın kodlamasına sığmıyorsa ValueError."""
        parts, last, count = [], 0, 0
        for cell in sorted(self.cells, key=lambda c: c.start):
            new = translations.get(cell.text)
            if not new or new == cell.text:
                continue
            parts += [self.text[last:cell.start], cell.encode(new)]
            last = cell.end
            count += 1
        text = "".join(parts) + self.text[last:]
        if count and self.shape and self.shape(text) != self.shape(self.text):
            raise ValueError("yazılan dosyanın yapısı değişiyor")
        return encode(text, self.encoding), count


# ── Kodlama ──────────────────────────────────────────────────────────────────
_BOMS = ((b"\xef\xbb\xbf", "utf-8"), (b"\xff\xfe", "utf-16-le"), (b"\xfe\xff", "utf-16-be"))


def decode(data: bytes) -> Optional[Tuple[str, str]]:
    """(metin, kodlama); dosya geri yazıldığında bayt bayt aynı olmayacaksa None. BOM metnin başında \\ufeff kalır."""
    encodings = [name for bom, name in _BOMS if data.startswith(bom)][:1] or ["utf-8", "cp932", "cp1252"]
    if td.DEFAULT_LANG not in td.CJK_LANGS and "cp932" in encodings:
        encodings.remove("cp932")
    for name in encodings:
        try:
            text = data.decode(name)
        except UnicodeDecodeError:
            continue
        if "\0" not in text and text.encode(name) == data:
            return text, name
    return None


def encode(text: str, encoding: str) -> bytes:
    return text.encode(encoding)              # sığmayan harf UnicodeEncodeError (bir ValueError) verir


def _is_language_file(name: str) -> bool:
    return bool(_LANGUAGE_FILE.search(name) or lang_code(PurePosixPath(name).stem))


def _accepted(items: Iterable[Tuple[object, str]], lang: str, protect: Optional[Pattern[str]], language_file: bool) -> Set[object]:
    """Çevrilecek kanallar. Adından dil dosyası olduğu belli olanda kısa etiketler ("New Game") yeter; ötekilerde
    kanalda en az bir cümle aranır."""
    stats = td.decide_channels(items, lang, protect)
    return {key for key, st in stats.items() if st.accepted or language_file and st.labels >= 0.5 * st.values}


# ── JSON ─────────────────────────────────────────────────────────────────────
_JSON_TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[{}\[\],:]|[^\s{}\[\],:"\ufeff]+', re.S)


@dataclass
class _Leaf:
    place: str
    field: str
    parent: str
    text: str
    start: int
    end: int
    chain: Tuple[str, ...]                    # üst nesnelerdeki yerler (dil süzgeci)


def _json_leaves(text: str) -> Tuple[List[_Leaf], Dict[str, List[str]]]:
    """Dosyadaki bütün dize değerleri (engine_json ile aynı yer adlarıyla) ve nesne → alan adları."""
    leaves: List[_Leaf] = []
    objects: Dict[str, List[str]] = {}
    stack: List[dict] = []

    def place_of(frame: dict) -> str:
        if frame["list"]:
            return f"{frame['path']}[{frame['index']}]"
        return f"{frame['path']}.{frame['key']}" if frame["path"] else frame["key"]

    for m in _JSON_TOKEN.finditer(text):
        token = m.group(0)
        frame = stack[-1] if stack else None
        if token in "{[":
            path = place_of(frame) if frame else ""
            name = "" if not frame else frame["field"] if frame["list"] else frame["key"]
            chain = (*frame["chain"], path) if frame else ()
            stack.append({"list": token == "[", "path": path, "index": 0, "key": "", "field": name, "value": False,
                          "chain": chain})
            if token == "{":
                objects.setdefault(path, [])
        elif token in "}]":
            stack.pop()
        elif token == ":":
            frame["value"] = True
        elif token == ",":
            frame["index"] += 1
            frame["value"] = False
        elif token[0] == '"' and frame:
            if not frame["list"] and not frame["value"]:
                frame["key"] = json.loads(token, strict=False)
                objects[frame["path"]].append(frame["key"])
                continue
            place = place_of(frame)
            leaves.append(_Leaf(place, frame["field"] if frame["list"] else frame["key"], frame["path"],
                                json.loads(token, strict=False), m.start() + 1, m.end() - 1, (*frame["chain"], place)))
    return leaves, objects


def _json_encoder(raw: str) -> Callable[[str], str]:
    ascii_only = bool(re.search(r"\\u[0-9a-fA-F]{4}", raw))
    return lambda new: json.dumps(new, ensure_ascii=ascii_only)[1:-1]


def _table_code(lang: str) -> str:
    """Uygulamanın dil kodu → lang_code'un verdiği kod (Çince iki yazıya ayrılır)."""
    return {"zh": "zh-hans", "zh-CN": "zh-hans", "zh-TW": "zh-hant"}.get(lang, lang)


_LANG_FIELD = {"language", "lang", "locale", "languagecode", "localecode", "language_code", "culture"}


def _foreign_places(leaves: Sequence[_Leaf], objects: Dict[str, List[str]], source: str) -> Set[str]:
    """Kaynak dilin yanında duran öbür dillerin yerleri: {"en": …, "fr": …} ve {"language": "fr", …} nesneleri."""
    out: Set[str] = set()
    for path, keys in objects.items():
        codes = {key: lang_code(key) for key in keys}
        if source in codes.values() and len({c for c in codes.values() if c}) >= 2:
            out |= {f"{path}.{key}" if path else key for key, code in codes.items() if code and code != source}
    marked = {leaf.parent: lang_code(leaf.text) for leaf in leaves if leaf.field.lower() in _LANG_FIELD}
    if source in marked.values():
        out |= {path for path, code in marked.items() if code and code != source}
    return out


def _channel_of(place: str) -> str:
    return re.sub(r"\[\d+\]", "[]", place)


def _read_json(text: str, name: str, lang: str, protect: Optional[Pattern[str]]) -> Optional[LooseFile]:
    import engine_json
    try:
        parsed = json.loads(text.lstrip("\ufeff"), strict=False)
    except (ValueError, RecursionError):
        return None                           # yorumlu ya da bozuk JSON: yeri kesin bulunamaz
    if not isinstance(parsed, (dict, list)):
        return None
    leaves, objects = _json_leaves(text)
    if isinstance(parsed, dict) and "inkVersion" in parsed:
        places = ink_places(parsed)
        cells = []
        for leaf in leaves:
            core = leaf.text[1:].strip()
            if leaf.place in places and td.has_letters(core):
                raw = text[leaf.start:leaf.end]
                lead = len(raw) - len(raw[1:].lstrip())            # "^" ve baştaki boşluk yerinde kalır
                cells.append(Cell(leaf.place, core, leaf.start + lead, leaf.start + len(raw.rstrip()), _json_encoder(raw)))
        # Kaçışla başlayan / biten metinde (\n, \t) kırpılan yer kaymış olabilir: çözülmüş hâli tutmuyorsa alınmaz
        cells = [c for c in cells if json.loads(f'"{text[c.start:c.end]}"', strict=False) == c.text]
        return LooseFile("ink", text, "", cells, _json_shape)
    foreign = _foreign_places(leaves, objects, _table_code(lang))
    kept = [leaf for leaf in leaves if not (foreign and foreign.intersection((leaf.parent, *leaf.chain)))]
    wanted = set(engine_json.select_strings([(x.place, x.field, x.parent, x.text) for x in kept], lang))
    chosen = [leaf for leaf in kept if (leaf.place, leaf.text) in wanted]
    if not _is_language_file(name):
        # Adı bir dil dosyasını göstermiyor: ayar ve veri dosyalarındaki tek sözcükler metin sanılmasın
        channels = _accepted(((_channel_of(x.place), x.text) for x in kept), lang, protect, False)
        # Açıklaması metin olan kaydın adı da ekrana gelir: {"name": "Iron Sword", "desc": "A heavy blade…"}
        records = {_channel_of(x.parent) for x in kept if _channel_of(x.place) in channels}
        names = {key for keys in objects.values() for key in keys}
        codes = {x.text for x in leaves if engine_json.field_kind(x.field) == "code"}
        chosen = [x for x in chosen if x.text not in names and x.text not in codes
                  and (_channel_of(x.place) in channels or td.strong_sentence(x.text, lang, protect)
                       or _channel_of(x.parent) in records and engine_json.field_kind(x.field) == "text")]
    return LooseFile("json", text, "", [Cell(x.place, x.text, x.start, x.end, _json_encoder(text[x.start:x.end]))
                                       for x in chosen], _json_shape)


def _json_shape(text: str) -> object:
    json.loads(text.lstrip("\ufeff"), strict=False)
    leaves, objects = _json_leaves(text)
    return [leaf.place for leaf in leaves], objects


def ink_places(story: dict) -> Set[str]:
    """Ink öyküsünde ekrana yazılan metinlerin yerleri. Akışta doğrudan duran "^…" metindir; değer yığınındaki
    ("ev" … "/ev") dize yalnızca hemen ardından seçenek ({"*": …}) geliyorsa metindir, değilse karşılaştırmadır.
    "#" … "/#" arası etikettir."""
    out: Set[str] = set()
    pending = [(story.get("root"), "root")]
    while pending:
        node, path = pending.pop()
        if isinstance(node, dict):
            pending += [(value, f"{path}.{key}") for key, value in node.items() if isinstance(value, (dict, list))]
            continue
        if not isinstance(node, list):
            continue
        evaluating = tag = False
        held: List[str] = []
        for index, item in enumerate(node):
            place = f"{path}[{index}]"
            if isinstance(item, (dict, list)):
                pending.append((item, place))
            elif item == "ev":
                evaluating, held = True, []
            elif item == "/ev":
                follows = node[index + 1] if index + 1 < len(node) else None
                if isinstance(follows, dict) and "*" in follows:
                    out.update(held)
                evaluating, held = False, []
            elif item == "#":
                tag = True
            elif item == "/#":
                tag = False
            elif isinstance(item, str) and item.startswith("^") and not tag:
                held.append(place) if evaluating else out.add(place)
    return out


# ── CSV ──────────────────────────────────────────────────────────────────────
def csv_rows(text: str, delimiter: str) -> List[List[Tuple[int, int, bool]]]:
    """Satırlar: hücrelerin (başlangıç, bitiş, tırnaklı mı) yerleri; tırnaklı hücrede tırnaklar yerin dışındadır."""
    plain = re.compile(rf"[^{re.escape(delimiter)}\r\n]*")
    quoted = re.compile(r'"((?:[^"]|"")*)"')
    rows, row = [], []
    pos, end = (1 if text.startswith("\ufeff") else 0), len(text)
    while pos <= end:
        m = quoted.match(text, pos)
        if m and (m.end() == end or text[m.end()] in delimiter + "\r\n"):
            row.append((m.start(1), m.end(1), True))
            pos = m.end()
        else:
            m = plain.match(text, pos)
            row.append((m.start(), m.end(), False))
            pos = m.end()
        if pos < end and text[pos] == delimiter:
            pos += 1
            continue
        rows.append(row)
        row = []
        if pos >= end:
            break
        pos += 2 if text.startswith("\r\n", pos) else 1
        if pos >= end:
            break
    return rows


def _delimiter(text: str) -> str:
    """Satırların çoğunda aynı sayıda geçen ayraç; yoksa boş (CSV tablosu değil)."""
    best, columns = "", 1
    for mark in ",;|":
        counts = [len(row) for row in csv_rows(text[:20000], mark)[:40]]
        counts = counts[:-1] if len(counts) > 2 and len(text) > 20000 else counts
        if len(counts) >= 2 and counts[0] > columns and sum(c == counts[0] for c in counts) >= 0.8 * len(counts):
            best, columns = mark, counts[0]
    return best


def _read_csv(text: str, name: str, lang: str, protect: Optional[Pattern[str]]) -> Optional[LooseFile]:
    mark = _delimiter(text)
    if not mark:
        return None
    rows = csv_rows(text, mark)
    value = lambda cell: text[cell[0]:cell[1]].replace('""', '"') if cell[2] else text[cell[0]:cell[1]]
    header = [value(c).strip() for c in rows[0]]
    codes = [lang_code(h) for h in header]
    chosen: List[Tuple[int, int]] = []
    code = _table_code(lang)
    if code in codes and (len({c for c in codes if c}) >= 2 or any(h.lower() in ("key", "id", "keys") for h in header)):
        column = codes.index(code)
        chosen = [(r, column) for r in range(1, len(rows)) if len(rows[r]) > column and td.has_letters(value(rows[r][column]))]
    else:
        body = [(r, c, value(cell)) for r, row in enumerate(rows) for c, cell in enumerate(row) if r]
        accepted = _accepted(((c, v) for _r, c, v in body), lang, protect, _is_language_file(name))
        chosen = [(r, c) for r, c, v in body if c in accepted and td.translatable(v, lang, protect)]
        titled = any(td.sentence_score(h, lang, protect) >= td.TEXT for h in header)          # başlıksız tablo
        chosen += [(0, c) for c in accepted if titled and c < len(header) and td.translatable(header[c], lang, protect)]
    # Hiç tırnaklı hücre yoksa oyun satırı büyük olasılıkla ayraçtan bölerek okuyordur: tırnak eklemek de, ayraç
    # koymak da sütunları kaydırır; çevirideki ayraçlar atılır
    quoting = any(cell[2] for row in rows for cell in row)

    def encoder(cell: Tuple[int, int, bool]) -> Callable[[str], str]:
        if cell[2]:
            return lambda new: new.replace('"', '""')
        if quoting:
            return lambda new: '"' + new.replace('"', '""') + '"' if re.search(rf'[{re.escape(mark)}"\r\n]', new) else new
        return lambda new: re.sub(r"\s+", " ", new.replace(mark, "")).strip()

    cells = [Cell(f"{r}:{c}", value(rows[r][c]), rows[r][c][0], rows[r][c][1], encoder(rows[r][c])) for r, c in chosen]
    return LooseFile("csv", text, "", cells, lambda new: [len(row) for row in csv_rows(new, mark)])


# ── XML ──────────────────────────────────────────────────────────────────────
_XML_TOKEN = re.compile(r"<!--.*?-->|<!\[CDATA\[(?P<cdata>.*?)\]\]>|<\?.*?\?>|<!(?:[^<>\[]|\[.*?\])*>"
                        r"|<(?P<tag>/?[\w:.\-]+)(?P<attrs>(?:\"[^\"]*\"|'[^']*'|[^<>\"'])*)>|[^<]+", re.S)
_XML_ATTR = re.compile(r"([\w:.\-]+)\s*=\s*(\"[^\"]*\"|'[^']*')")
_ENTITIES = {"amp": "&", "lt": "<", "gt": ">", "quot": '"', "apos": "'"}


def _xml_unescape(raw: str) -> str:
    def one(m: "re.Match[str]") -> str:
        name = m.group(1)
        if name.startswith("#"):
            return chr(int(name[2:], 16) if name[1] in "xX" else int(name[1:]))
        return _ENTITIES.get(name, m.group(0))
    return re.sub(r"&(#[xX][0-9a-fA-F]+|#\d+|\w+);", one, raw)


def _xml_encoder(quote: str = "") -> Callable[[str], str]:
    def run(new: str) -> str:
        new = new.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        if quote:
            new = new.replace(quote, "&quot;" if quote == '"' else "&apos;").replace("\n", "&#10;")
        return new
    return run


def _read_xml(text: str, name: str, lang: str, protect: Optional[Pattern[str]]) -> Optional[LooseFile]:
    import xml.etree.ElementTree as ET
    if "<!ENTITY" in text:
        return None
    try:
        ET.fromstring(re.sub(r"^\ufeff?<\?xml.*?\?>", "", text, count=1, flags=re.S).encode("utf-8"))
    except (ET.ParseError, ValueError, RecursionError):
        return None
    found: List[Tuple[Tuple[str, ...], Set[str], Cell]] = []          # (kanal, dilleri, yer)
    stack: List[Tuple[str, Set[str]]] = []
    counts: Dict[str, int] = {}

    def add(channel: Tuple[str, ...], langs: Set[str], start: int, end: int, quote: str = "", raw: bool = False) -> None:
        body = text[start:end]
        core = body.strip()
        if not core:
            return
        start += len(body) - len(body.lstrip())
        number = counts[channel] = counts.get(channel, 0) + 1
        value = core if raw else _xml_unescape(core)
        cell_encode = (lambda new: new.replace("]]>", "]] >")) if raw else _xml_encoder(quote)
        found.append((channel, langs, Cell(f"{'/'.join(channel)}#{number}", value, start, start + len(core), cell_encode)))

    for m in _XML_TOKEN.finditer(text):
        langs = stack[-1][1] if stack else set()
        path = tuple(tag for tag, _l in stack[-2:])
        if m.group("cdata") is not None:
            add(path, langs, m.start("cdata"), m.end("cdata"), raw=True)
        elif m.group("tag"):
            tag, attrs = m.group("tag"), m.group("attrs")
            if tag.startswith("/"):
                if stack:
                    stack.pop()
                continue
            values = {a.group(1): a.group(2)[1:-1] for a in _XML_ATTR.finditer(attrs)}
            own = {lang_code(v) for k, v in values.items() if k.lower().split(":")[-1] in _LANG_FIELD} | {lang_code(tag)}
            mine = langs | {code for code in own if code}
            for a in _XML_ATTR.finditer(attrs):
                code = lang_code(a.group(1))
                offset = m.start("attrs")
                add((tag, f"@{a.group(1)}"), mine | ({code} if code else set()), offset + a.start(2) + 1,
                    offset + a.end(2) - 1, a.group(2)[0])
            if not attrs.rstrip().endswith("/"):
                stack.append((tag, mine))
        elif not m.group(0).startswith("<"):
            add(path, langs, m.start(), m.end())
    every = set().union(*(langs for _c, langs, _x in found)) if found else set()
    source = _table_code(lang)
    if source in every and len(every) >= 2:
        found = [entry for entry in found if not entry[1] or source in entry[1]]
        sure = {id(cell) for _c, langs, cell in found if source in langs}
    else:
        sure = set()
    accepted = _accepted(((channel, cell.text) for channel, _l, cell in found), lang, protect, _is_language_file(name))
    cells = [cell for channel, _l, cell in found
             if channel in accepted and td.translatable(cell.text, lang, protect)
             or id(cell) in sure and channel[-1].lstrip("@").lower() not in _LANG_FIELD and td.has_letters(cell.text)
             and td.sentence_score(cell.text, lang, protect) >= 0.2]
    return LooseFile("xml", text, "", cells, _xml_shape)


def _xml_shape(text: str) -> object:
    """Etiketler ve öznitelik adları, sırasıyla."""
    return [(m.group("tag"), tuple(a.group(1) for a in _XML_ATTR.finditer(m.group("attrs") or "")))
            for m in _XML_TOKEN.finditer(text) if m.group("tag")]


_READERS = {".json": _read_json, ".csv": _read_csv, ".xml": _read_xml}


def read(name: str, data: bytes, lang: str = "", protect: Optional[Pattern[str]] = None) -> Optional[LooseFile]:
    """Dosyadaki çevrilebilir metinler; biçim tanınmıyorsa ya da dosya bozuksa None (hiç metin yoksa boş liste)."""
    reader = _READERS.get(PurePosixPath(name.replace("\\", "/")).suffix.lower())
    if reader is None or len(data) > MAX_SIZE:
        return None
    decoded = decode(data)
    if decoded is None:
        return None
    result = reader(decoded[0], name.replace("\\", "/"), lang or td.DEFAULT_LANG, protect)
    if result:
        result.encoding = decoded[1]
    return result


def source_files(names: Iterable[str], lang: str = "") -> List[str]:
    """Dile göre ayrılmış dosyalardan (en.json / fr.json, en/ui.csv / fr/ui.csv) yalnızca kaynak dilinkiler; dile göre
    ayrılmamış dosyaların hepsi."""
    lang = _table_code(lang or td.DEFAULT_LANG)
    names = list(names)
    groups: Dict[str, Dict[str, Set[str]]] = {}
    for name in names:
        for template, code in _language_slots(name):
            groups.setdefault(template, {}).setdefault(code, set()).add(name)
    drop: Set[str] = set()
    for found in groups.values():
        if lang in found and len(found) >= 2:
            drop |= {name for code, members in found.items() if code != lang for name in members}
    return [name for name in names if name not in drop]


def _language_slots(name: str) -> List[Tuple[str, str]]:
    """Yolun dil belirten parçaları: ("ui/*.json", "en")."""
    parts = re.split(r"([/_\-. ])", name.replace("\\", "/"))
    out = []
    for i, part in enumerate(parts):
        for size in (3, 1):                                    # "zh-Hans", "en"
            piece = "".join(parts[i:i + size])
            code = lang_code(piece) if i % 2 == 0 and piece else None
            if code:
                out.append(("".join(parts[:i]) + "*" + "".join(parts[i + size:]), code))
                break
    return out


__all__ = ["Cell", "LooseFile", "read", "source_files", "decode", "ink_places", "SUFFIXES"]
