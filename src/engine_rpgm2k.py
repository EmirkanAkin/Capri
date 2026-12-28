"""
Capri — RPG Maker 2000 / 2003 oyunları
======================================
Veritabanı (RPG_RT.ldb: adlar, açıklamalar, menü ve savaş yazıları, ortak olaylar) ve haritalar (Map####.lmu: konuşmalar,
seçenekler) çevrilir. Biçim ve yeniden kurma: lcf_formats.

Bu motorun iki sınırı vardır:

* Mesaj penceresi kaydırma yapmaz: satır en çok 50 harf (yüz resmi varken 38), pencere 4 satırdır. Çeviri buna göre
  bölünür, sığmayan mesaj ikinci bir pencereye taşar.
* Metin Unicode değildir. Batı dillerindeki oyunlara hedef dilin Windows kod sayfasıyla yazılır (Türkçe: 1254); EasyRPG
  Player da doğru okusun diye RPG_RT.ini'ye kod sayfası eklenir. Japonca oyunlarda dosya adları da aynı kodlamadadır;
  kod sayfası değişirse resimler bulunamaz, bu yüzden harfler sadeleştirilir (ğ → g, ş → s).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple, Union

import lcf_formats as lcf
import text_fit
import translation_plan
import untranslated
from engine_rpgmaker import _speaker_parts
from fileio import atomic_write

LogFn = Callable[[str], None]
# \c[1] \n[3] \v[12] \s[5] \! \. \| \^ \> \< \$ \_ · $A (oyunun simge yazı tipi) · %S %O %V %U (savaş iletilerinin yerleri)
PROTECTED_RPGM2K = re.compile(r"\\[A-Za-z]\[(?:\\[Vv]\[\d+\]|[^\]\r\n]{0,8})\]|\\[!.|^><$_\\]|\$[A-Za-z](?![A-Za-z])|%[SOVU](?![A-Za-z])")
RPGM2K_EXTRA_INSTRUCTION = ("\\c[1], \\n[1], \\v[12], \\!, \\. gibi ters bölülü kodları, $A gibi simgeleri ve %S, %O, %V, %U yer "
                            "tutucularını aynen koru; %S işi yapanın, %O karşı tarafın adıdır.")
LINE, FACE_LINE, ROWS = 50, 38, 4        # mesaj penceresi: satırdaki yarım genişlik harf, yüz resimliyken, satır sayısı
CODE_PAGES = {"tr": "cp1254", "az": "cp1254", "ru": "cp1251", "uk": "cp1251", "bg": "cp1251", "pl": "cp1250", "cs": "cp1250",
              "sk": "cp1250", "hu": "cp1250", "ro": "cp1250", "hr": "cp1250", "sl": "cp1250", "el": "cp1253",
              "vi": "cp1258", "ja": "cp932", "ko": "cp949", "zh": "cp936", "zh-CN": "cp936", "zh-TW": "cp950"}
_ASIAN = ("cp932", "cp949", "cp936", "cp950")
_CONTEXTS = {"actor": "actor_name", "title": "actor_title", "command": "ui", "class": "class_name", "skill": "skill_name",
             "item": "item_name", "enemy": "enemy_name", "attribute": "ui", "state": "state_name", "term": "ui",
             "description": "description", "message": "battle"}
_SAME_LINE = re.compile(r"^([ \t]*)([^\W\d_](?:[^\W\d_]|[ .'’\-・]){0,23}?)([:：][ \t]+)(\S.*)$", re.DOTALL)


_SHOWN = (lcf.SHOW_MESSAGE, lcf.MESSAGE_LINE, lcf.CHOICE, lcf.HERO_NAME, lcf.HERO_TITLE, lcf.CONDITION)     # metin taşıyanlar


@dataclass
class Rpgm2kText:
    file: str
    original: str
    context: str
    speaker: str = ""


@dataclass
class Rpgm2kGameInfo:
    root: Path
    files: List[str]                       # oyun köküne göre: RPG_RT.ldb, Map0001.lmu …
    encrypted: bool = False                # veritabanı tanınmıyor (oyuna özel koruma)
    encoding: str = ""                     # okununca belirlenir
    foreign_letters: bool = False          # metinlerin kayda değer bölümü İngiliz alfabesinin dışında
    label: str = "RPG Maker 2000 / 2003"
    unused: Tuple[str, ...] = ()           # oyunda hiç görünmeyen kanallar: çevrilmez, baytlarına dokunulmaz
    names: Set[str] = field(default_factory=set)      # satır içinde "Ad: …" diye geçen konuşmacılar
    overlong: Dict[str, int] = field(default_factory=dict)    # pencereye sığmayan tek satırlık yerler: kaynak → en çok harf


def detect_rpgm2k(selected: Union[str, Path]) -> Optional[Rpgm2kGameInfo]:
    root = Path(selected)
    database = root / "RPG_RT.ldb"
    if not database.is_file():
        return None
    maps = sorted(p.name for p in root.glob("Map*.lmu"))
    with open(database, "rb") as handle:
        known = lcf.header(handle.read(16)) == lcf.DATABASE
    return Rpgm2kGameInfo(root, ["RPG_RT.ldb", *maps], not known)


def game_title(info: Rpgm2kGameInfo) -> str:
    """RPG_RT.ini'deki oyun adı."""
    try:
        raw = (info.root / "RPG_RT.ini").read_bytes()
    except OSError:
        return ""
    m = re.search(rb"^\s*GameTitle\s*=\s*(.+?)\s*$", raw, re.M)
    if not m:
        return ""
    return _decode(m.group(1), _ini_encoding(info.root) or guess_encoding([m.group(1)]))


def files_stamp_paths(root: Path) -> List[Path]:
    return [Path(root) / "RPG_RT.ldb", *sorted(Path(root).glob("Map*.lmu"))]


def files_to_backup(info: Rpgm2kGameInfo) -> List[Path]:
    ini = info.root / "RPG_RT.ini"
    return [info.root / name for name in info.files] + ([ini] if ini.is_file() else [])


# ── Kodlama ──────────────────────────────────────────────────────────────────
def _ini_encoding(root: Path) -> str:
    try:
        text = (root / "RPG_RT.ini").read_bytes().decode("latin-1")
    except OSError:
        return ""
    m = re.search(r"^\s*Encoding\s*=\s*(\d+)\s*$", text, re.M | re.I)
    name = f"cp{m.group(1)}" if m else ""
    try:
        "".encode(name or "ascii")
    except LookupError:
        return ""
    return name


def guess_encoding(blobs: Iterable[bytes]) -> str:
    """Metinlerin kod sayfası. Dosyada yazmaz: Japonca, Korece, Çince ve Kiril metnin baytları birbirine benzemez."""
    blobs = list(blobs)
    foreign = [b for b in blobs if not b.isascii()]
    data = b"\n".join(foreign)
    high = [i for i, x in enumerate(data) if x >= 0x80]
    if not high:
        return "cp1252"
    near = sum(1 for i in high if data[i - 1:i] >= b"\x80" or data[i + 1:i + 2] >= b"\x80") / len(high)

    def reads(name: str) -> str:
        try:
            return data.decode(name)
        except UnicodeDecodeError:
            return ""

    japanese = reads("cp932")
    if japanese and sum("\u3040" <= ch <= "\u30ff" for ch in japanese) >= 0.15 * sum(ch > "\x7f" for ch in japanese):
        return "cp932"
    if near < 0.6 or len(foreign) < 0.05 * len(blobs):      # aksanlı harfler seyrektir ve tek tek durur: Batı Avrupa
        return "cp1252"
    korean = reads("cp949")
    if korean and sum("\uac00" <= ch <= "\ud7a3" for ch in korean) >= 0.7 * sum(ch > "\x7f" for ch in korean) \
            and sum(0xB0 <= data[i] <= 0xC8 for i in high) >= 0.35 * len(high):
        return "cp949"
    if sum(data[i] >= 0xC0 or data[i] in (0xA8, 0xB8) for i in high) >= 0.9 * len(high):
        return "cp1251"
    if japanese:
        return "cp932"
    return "cp936" if reads("cp936") else "cp1252"


def _decode(raw: bytes, encoding: str) -> str:
    return raw.decode(encoding, errors="replace")


_FALLBACK = str.maketrans({"ı": "i", "İ": "I", "—": "-", "–": "-", "’": "'", "‘": "'", "“": '"', "”": '"', "…": "..."})


def _encode(text: str, encoding: str) -> Tuple[bytes, bool]:
    """(bayt, harf sadeleşti mi): kod sayfasında olmayan harfin yerine en yakını yazılır."""
    try:
        return text.encode(encoding), False
    except UnicodeEncodeError:
        out = bytearray()
        for ch in text:
            try:
                out += ch.encode(encoding)
            except UnicodeEncodeError:
                plain = unicodedata.normalize("NFKD", ch.translate(_FALLBACK))
                out += "".join(c for c in plain if not unicodedata.combining(c)).encode(encoding, errors="replace")
        return bytes(out), True


def output_encoding(info: Rpgm2kGameInfo, target: str, file_names: Iterable[bytes]) -> str:
    """Çevirinin yazılacağı kod sayfası. Oyunun dosya adları başka okunacaksa oyununki korunur."""
    encoding, wanted = info.encoding, CODE_PAGES.get(target, "cp1252")
    if simplifies(info, target) or wanted == encoding:
        return encoding
    for raw in file_names:
        if _decode(raw, wanted) != _decode(raw, encoding):
            return encoding
    return wanted


def simplifies(info: Rpgm2kGameInfo, target: str) -> bool:
    """Hedef dilin harfleri bu oyunun dosyalarına sığmayacak mı (Japonca oyunda ğ, ş yazılamaz)."""
    return info.encoding in _ASIAN and info.foreign_letters and CODE_PAGES.get(target, "cp1252") not in (info.encoding, "") and target != "en"


# ── Okuma ────────────────────────────────────────────────────────────────────
@dataclass
class Message:
    """Komut listesindeki bir mesaj: başladığı ve bittiği komut, ham satırları, pencerenin genişliği."""
    start: int
    end: int
    lines: List[bytes]
    width: int
    tail: int = 0              # mesajla aynı pencerede açılan seçenek ya da sayı satırı


def messages(commands: List[lcf.Command]) -> List[Message]:
    out, i, width = [], 0, LINE
    while i < len(commands):
        command = commands[i]
        i += 1
        if command.code == lcf.FACE:
            width = FACE_LINE if command.text else LINE
        if command.code != lcf.SHOW_MESSAGE:
            continue
        start, lines = i - 1, [command.text]
        while i < len(commands) and commands[i].code == lcf.MESSAGE_LINE:
            lines.append(commands[i].text)
            i += 1
        tail = 0
        if i < len(commands) and commands[i].code == lcf.CHOICES:
            tail = len(_options(commands, i))
        elif i < len(commands) and commands[i].code == lcf.NUMBER_INPUT:
            tail = 1
        out.append(Message(start, i, lines, width, tail if len(lines) + tail <= ROWS else 0))
    return out


def _options(commands: List[lcf.Command], at: int) -> List[int]:
    """Seçenek komutunun (at) seçenekleri: aynı girintideki 20140 komutlarının sırası."""
    out = []
    for i in range(at + 1, len(commands)):
        command = commands[i]
        if command.indent < commands[at].indent:
            break
        if command.indent == commands[at].indent:
            if command.code == lcf.CHOICE:
                if command.text:
                    out.append(i)
            elif command.code == lcf.CHOICES or command.code == lcf.CHOICE + 1:        # sonraki / bitiş
                break
    return out


def _has_letters(text: str) -> bool:
    return bool(re.search(r"[^\W\d_]", PROTECTED_RPGM2K.sub("", text)))


def _split_name(info: Rpgm2kGameInfo, text: str) -> Tuple[str, str, str, str]:
    """(önek, ad, ayraç, gövde): "Emma:" satırı ya da oyunda sık geçen "Emma: Merhaba"; ad yoksa ("", "", "", metin)."""
    parts = _speaker_parts(text)
    if parts:
        return parts
    m = _SAME_LINE.match(text)
    return m.groups() if m and m.group(2) in info.names else ("", "", "", text)


def _read(info: Rpgm2kGameInfo, log: LogFn) -> Dict[str, bytes]:
    """Okunabilen dosyalar; kod sayfası ve konuşmacı adları da burada belirlenir."""
    out: Dict[str, bytes] = {}
    blobs: List[bytes] = []
    lines: List[bytes] = []
    actors: List[bytes] = []

    info.unused = ("file", "version")
    try:
        # 2003 savaş iletilerini menü yazılarından kurar; beceri / durum iletilerinde düzenleyicinin Japonca artıkları durur
        if lcf.is_2003((info.root / info.files[0]).read_bytes()):
            info.unused += ("message",)
    except (OSError, lcf.LcfError):
        pass                               # aşağıda okunamayan dosya olarak bildirilir

    def on_text(channel: str, raw: bytes) -> None:
        if channel not in info.unused:
            blobs.append(raw)
        if channel == "actor":
            actors.append(raw)

    def on_commands(commands: List[lcf.Command]) -> None:
        blobs.extend(c.text for c in commands if c.code in (lcf.SHOW_MESSAGE, lcf.MESSAGE_LINE, lcf.CHOICE))
        lines.extend(c.text for c in commands if c.code == lcf.SHOW_MESSAGE)

    for name in info.files:
        try:
            data = (info.root / name).read_bytes()
            lcf.rewrite(data, on_text, on_commands)
        except (OSError, lcf.LcfError) as error:
            log(f"Dosya okunamadı (atlandı): {name}: {error}")
            untranslated.note(untranslated.FORMAT, name)
            continue
        out[name] = data
    info.encoding = _ini_encoding(info.root) or guess_encoding(blobs)
    info.foreign_letters = sum(not raw.isascii() for raw in blobs) >= 0.1 * max(1, len(blobs))
    counts: Dict[str, int] = {}
    for raw in lines:
        m = _SAME_LINE.match(_decode(raw, info.encoding))
        if m and len(m.group(2).split()) <= 3:
            counts[m.group(2)] = counts.get(m.group(2), 0) + 1
    known = {_decode(raw, info.encoding).strip() for raw in actors}
    info.names = {name for name, count in counts.items() if count >= 3 or name in known}
    return out


def _compared(files: Dict[str, bytes], encoding: str) -> Set[str]:
    """Oyunun koşullarda aradığı kahraman adları: bunlar değişirse koşul tutmaz."""
    found: Set[str] = set()

    def on_commands(commands: List[lcf.Command]) -> None:
        found.update(_decode(c.text, encoding).strip() for c in commands if c.code == lcf.CONDITION and c.text)

    for data in files.values():
        lcf.rewrite(data, lambda _c, _r: None, on_commands)
    return found


def _core(text: str) -> Tuple[int, int]:
    """Metnin boşluksuz bölümü: savaş iletilerinin başındaki boşluk (" took damage") yerinde kalır."""
    body = text.strip()
    start = text.find(body) if body else 0
    return start, start + len(body)


def extract_texts(info: Rpgm2kGameInfo, log: LogFn = print) -> List[Rpgm2kText]:
    if info.encrypted:
        return []
    files = _read(info, log)
    blocked = _compared(files, info.encoding)
    out: List[Rpgm2kText] = []

    def add(name: str, text: str, context: str, speaker: str = "") -> None:
        start, end = _core(text)
        if start < end and _has_letters(text) and not (context == "actor_name" and text.strip() in blocked):
            out.append(Rpgm2kText(name, text[start:end], context, speaker))

    for name, data in files.items():
        def on_text(channel: str, raw: bytes) -> None:
            if channel in _CONTEXTS and channel not in info.unused:
                add(name, _decode(raw, info.encoding), _CONTEXTS[channel])

        def on_commands(commands: List[lcf.Command]) -> None:
            for message in messages(commands):
                text = "\n".join(_decode(raw, info.encoding).rstrip() for raw in message.lines).rstrip()
                _prefix, speaker, _mark, body = _split_name(info, text)
                if speaker:
                    add(name, speaker, "name")
                add(name, body, "dialogue", speaker)
            for command in commands:
                if command.code == lcf.CHOICE:
                    add(name, _decode(command.text, info.encoding), "choice")
                elif command.code in (lcf.HERO_NAME, lcf.HERO_TITLE):
                    add(name, _decode(command.text, info.encoding),
                        "actor_name" if command.code == lcf.HERO_NAME else "actor_title")

        lcf.rewrite(data, on_text, on_commands)
    return out


# ── Yazma ────────────────────────────────────────────────────────────────────
def _pages(message: Message, sources: List[str], target: str) -> List[List[str]]:
    pages = text_fit.layout_message(sources, target, message.width, ROWS, text_fit.rpgm2k_width)
    room = ROWS - message.tail
    if message.tail and len(pages[-1]) > room:             # seçenekler son satırların altında açılır
        last = pages.pop()
        pages += [last[:-room], last[-room:]] if room else [last]
    return pages


class _Writer:
    def __init__(self, info: Rpgm2kGameInfo, translations: Dict[str, str], encoding: str, fixed_names: Set[str]) -> None:
        self.info, self.translations, self.encoding = info, translations, encoding
        self.fixed_names = fixed_names             # oyunun koşulda aradığı kahraman adları
        self.written = self.lossy = 0

    def new_text(self, text: str, hero: bool = False) -> str:
        """Metnin yeni hâli; çevirisi yoksa kendisi. Kenar boşlukları korunur."""
        start, end = _core(text)
        if hero and text[start:end] in self.fixed_names:
            return text
        new = self.translations.get(text[start:end])
        return text[:start] + new + text[end:] if new else text

    def encode(self, text: str) -> bytes:
        raw, lost = _encode(text, self.encoding)
        self.lossy += lost
        return raw

    def on_text(self, channel: str, raw: bytes) -> Optional[bytes]:
        if channel in self.info.unused:
            return None
        text = _decode(raw, self.info.encoding)
        new = " ".join(self.new_text(text, channel == "actor").split("\n")) if channel in _CONTEXTS else text
        if new == text:
            return self.recoded(raw)
        self.written += 1
        if channel in ("description", "message") and text_fit.rpgm2k_width(new) > LINE >= text_fit.rpgm2k_width(text):
            self.info.overlong[text.strip()] = LINE
        return self.encode(new)

    def recoded(self, raw: bytes) -> Optional[bytes]:
        """Çevrilmeyen metin: kod sayfası değişiyorsa aynı harflerle yeniden yazılır (é iki sayfada başka bayttır)."""
        if self.encoding == self.info.encoding or raw.isascii():
            return None
        return _encode(_decode(raw, self.info.encoding), self.encoding)[0]

    def on_commands(self, commands: List[lcf.Command]) -> Optional[List[lcf.Command]]:
        fresh: Dict[int, List[lcf.Command]] = {}
        skip: Set[int] = set()
        for message in messages(commands):
            lines = [_decode(raw, self.info.encoding) for raw in message.lines]
            text = "\n".join(line.rstrip() for line in lines).rstrip()
            prefix, name, mark, body = _split_name(self.info, text)
            new = (prefix + (self.translations.get(name) or name) + mark if name else "") + self.new_text(body)
            if new == text:
                continue
            self.written += 1
            indent = commands[message.start].indent
            fresh[message.start] = [
                lcf.Command(lcf.MESSAGE_LINE if row else lcf.SHOW_MESSAGE, indent, self.encode(line))
                for page in _pages(message, lines, new) for row, line in enumerate(page)]
            skip.update(range(message.start, message.end))
        for i, command in enumerate(commands):
            if i in skip or not command.text:
                continue
            text = _decode(command.text, self.info.encoding)
            new = text
            if command.code in (lcf.CHOICE, lcf.HERO_NAME, lcf.HERO_TITLE):
                new = " ".join(self.new_text(text, command.code == lcf.HERO_NAME).split("\n"))
            elif command.code == lcf.CHOICES:              # düzenleyicinin özeti: seçenekler "/" ile
                options = [_decode(commands[k].text, self.info.encoding) for k in _options(commands, i)]
                if text == "/".join(options):
                    new = "/".join(self.new_text(option) for option in options)
            raw = self.encode(new) if new != text else \
                self.recoded(command.text) if command.code in _SHOWN else None
            if raw is not None:
                self.written += new != text and command.code != lcf.CHOICES
                fresh[i] = [lcf.Command(command.code, command.indent, raw, command.params)]
        if not fresh:
            return None
        out: List[lcf.Command] = []
        for i, command in enumerate(commands):
            out += fresh[i] if i in fresh else [] if i in skip else [command]
        return out


def write_translations(info: Rpgm2kGameInfo, translations: Dict[str, str], target: str, log: LogFn = print) -> Tuple[int, int]:
    """(yazılan metin, harfi sadeleşen metin). Dosyalar özgün hâllerinden üretilir (yedek geri yüklendikten sonra)."""
    files = _read(info, log)
    names: List[bytes] = []
    for data in files.values():
        lcf.rewrite(data, lambda channel, raw: names.append(raw) if channel == "file" else None, lambda commands: None)
    encoding = output_encoding(info, target, names)
    writer = _Writer(info, translations, encoding, _compared(files, info.encoding))
    info.overlong.clear()
    written = 0
    for name, data in files.items():
        before = writer.written
        new = lcf.rewrite(data, writer.on_text, writer.on_commands)
        if writer.written == before and new == data:
            continue
        lcf.rewrite(new, lambda _c, _r: None, lambda _c: None)           # yazılan dosya yeniden okunabilmeli
        try:
            atomic_write(info.root / name, new)
        except OSError as error:
            translation_plan.not_written(info.root / name, error, log)
            continue
        written += writer.written - before
    if written and encoding != info.encoding:
        _set_ini_encoding(info.root, encoding, log)
    if written:
        log(f"RPG Maker 2000 / 2003: {written} metin yazıldı ({encoding})")
    return written, writer.lossy


def _set_ini_encoding(root: Path, encoding: str, log: LogFn) -> None:
    """EasyRPG Player kod sayfasını buradan okur; RPG_RT.exe bilmediği bölüme bakmaz."""
    path, number = root / "RPG_RT.ini", encoding[2:]
    try:
        text = path.read_bytes().decode("latin-1") if path.is_file() else ""
        if re.search(r"^\s*Encoding\s*=", text, re.M | re.I):
            new = re.sub(r"^(\s*Encoding\s*=\s*)\d*", rf"\g<1>{number}", text, count=1, flags=re.M | re.I)
        elif re.search(r"^\[EasyRPG\]", text, re.M | re.I):
            new = re.sub(r"^(\[EasyRPG\][^\r\n]*)", rf"\g<1>\r\nEncoding={number}", text, count=1, flags=re.M | re.I)
        else:
            new = text + ("" if not text or text.endswith("\n") else "\r\n") + f"[EasyRPG]\r\nEncoding={number}\r\n"
        if new != text:
            atomic_write(path, new.encode("latin-1"))
    except OSError as error:
        log(f"RPG_RT.ini güncellenemedi: {error}")


__all__ = ["Rpgm2kGameInfo", "Rpgm2kText", "detect_rpgm2k", "extract_texts", "write_translations", "files_to_backup",
           "files_stamp_paths", "PROTECTED_RPGM2K", "RPGM2K_EXTRA_INSTRUCTION"]
