"""
Capri — Ren'Py oyunları
=======================
Oyunun `game/` klasöründeki .rpy / .rpyc / .rpa dosyalarından Ren'Py'nin kendi çeviri şablonları (tl/<dil>) üretilir,
çevrilir ve oyunun Ren'Py'siyle derlenip denetlenir. Türkçe font yaması, dil düğmesi, karakter adları, bağlam (konuşan
karakter), ünlem tablosu ve yerel OPUS-MT / NLLB yolu da buradadır.
"""
from __future__ import annotations

import ast
import collections
import hashlib
import json
import re
import shutil
import struct
import sys
import tempfile
import time
import zipfile
import zlib

from engine_common import interjection_only, localize_interjection
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence
from fileio import atomic_write_text, inflate
from menu_terms import menu_terms
from renpy_prepare import opened_scripts
from renpy_text import (CACHE_FLUSH_INTERVAL, PROTECTED, QUOTED_ANY, LogFn, ProgressFn, _write_cache_file, decode_literal,
                        encode_literal, find_source_before, last_literal_match, mask_text, protected_content_valid,
                        unmask_text)
from rpa_archive import ArchiveInfo, extract_entry, inspect_archive, read_rpa_index, safe_archive_member
import cloud_providers
import gemini_translate
import processes
import swallowed
import translation_plan
import unchanged

STAGE_DIRECTIONS = {
    "*Whimpering*": "*İnleyerek*",
    "*Whimpers*": "*İnler*",
    "*Whimper*": "*İnler*",
    "*Groaning*": "*İnleyerek*",
    "*Groans*": "*İnler*",
    "*Groan*": "*İnler*",
    "*Moaning*": "*İnleyerek*",
    "*Moan*": "*İnler*",
    "*Gasp!*": "*Nefesi kesilir!*",
    "*Gasp*": "*Nefesi kesilir*",
    "*Gasps*": "*Nefesi kesilir*",
    "*Sigh*": "*İç çeker*",
    "*Sighs*": "*İç çeker*",
    "*sigh*": "*İç çeker*",
    "*sighs*": "*İç çeker*",
    "*Yawn*": "*Esner*",
    "*Yawns*": "*Esner*",
    "*yawn*": "*Esner*",
    "*yawns*": "*Esner*",
    "*Chuckle*": "*Kıkırdar*",
    "*Chuckles*": "*Kıkırdar*",
    "*chuckle*": "*Kıkırdar*",
    "*chuckles*": "*Kıkırdar*",
    "*Giggle*": "*Kıkırdar*",
    "*Giggles*": "*Kıkırdar*",
    "*giggle*": "*Kıkırdar*",
    "*giggles*": "*Kıkırdar*",
    "*Laughs*": "*Güler*",
    "*Laugh*": "*Güler*",
    "*laughs*": "*Güler*",
    "*laugh*": "*Güler*",
    "*Smiles*": "*Gülümser*",
    "*Smile*": "*Gülümser*",
    "*smiles*": "*Gülümser*",
    "*smile*": "*Gülümser*",
    "*Grins*": "*Sırıtır*",
    "*Grin*": "*Sırıtır*",
    "*grins*": "*Sırıtır*",
    "*grin*": "*Sırıtır*",
    "*Winks*": "*Göz kırpar*",
    "*Wink*": "*Göz kırpar*",
    "*winks*": "*Göz kırpar*",
    "*wink*": "*Göz kırpar*",
    "*Nods*": "*Başını sallar*",
    "*Nod*": "*Başını sallar*",
    "*nods*": "*Başını sallar*",
    "*nod*": "*Başını sallar*",
    "*Panting*": "*Soluk soluğa*",
    "*panting*": "*Soluk soluğa*",
    "*Gulp*": "*Yutkunur*",
    "*Gulps*": "*Yutkunur*",
    "*gulp*": "*Yutkunur*",
    "*gulps*": "*Yutkunur*",
    "*Sniff*": "*Burnunu çeker*",
    "*Sniffs*": "*Burnunu çeker*",
    "*sniff*": "*Burnunu çeker*",
    "*sniffs*": "*Burnunu çeker*",
    "*Shiver*": "*Ürperir*",
    "*Shivers*": "*Ürperir*",
    "*shiver*": "*Ürperir*",
    "*shivers*": "*Ürperir*",
    "*Cry*": "*Ağlar*",
    "*Cries*": "*Ağlar*",
    "*cry*": "*Ağlar*",
    "*cries*": "*Ağlar*",
    "*Sobbing*": "*Hıçkırarak*",
    "*sobbing*": "*Hıçkırarak*",
    "*Sobs*": "*Hıçkırır*",
    "*sobs*": "*Hıçkırır*",
    "*Huff*": "*Nefesini verir*",
    "*huff*": "*Nefesini verir*",
}

UI_VISIBLE_CONTEXT = re.compile(
    r"(^|\s)(?:text|textbutton|label|tooltip|caption|title|message)\s+"
    r"|renpy\.notify\s*\(|notify\s*\(|_\s*\(",
    re.IGNORECASE,
)
UI_DATA_KEY = re.compile(
    r"""(?ix)
    ["'](?:title|name|text|label|description|desc|tooltip|message|notification|
          notify|task|quest|objective|hint|caption|content|summary)["']\s*:
    """
)
UI_TECHNICAL_WORDS = {
    "idle",
    "hover",
    "selected_idle",
    "selected_hover",
    "insensitive",
    "action",
    "xalign",
    "yalign",
    "xpos",
    "ypos",
    "xsize",
    "ysize",
    "style",
    "default",
    "true",
    "false",
    "none",
    "null",
}


@dataclass
class GameInfo:
    root: Path
    game_dir: Path
    executable: Path
    loose_rpy: int
    loose_rpyc: int
    archives: list[ArchiveInfo]
    packed_rpy: int
    packed_rpyc: int
    existing_tl_files: int
    language: str = "Turkish"      # Ren'Py dil klasörü: game/tl/<language>
    unreadable: Sequence[str] = ()     # açılamayan .rpa dosyaları (oyun klasörüne göre)

    @property
    def tl_dir(self) -> Path:
        return self.game_dir / "tl" / self.language

    @property
    def support_file(self) -> Path:
        name = "zz_turkish_autoload.rpy" if self.language == "Turkish" else f"zz_capri_{self.language.lower()}_autoload.rpy"
        return self.game_dir / name


def _is_support_script(name: str) -> bool:
    return name.lower().startswith(("zz_turkish_autoload.", "turkish_support.", "zz_capri_"))


def normalize_game_root(selected: str | Path) -> tuple[Path, Path]:
    path = Path(selected).expanduser().resolve()
    if path.is_file():
        path = path.parent
    # Some distributions name the actual game root "game" as well. Prefer a
    # child game directory when the selected folder also contains the launcher.
    if (path / "game").is_dir() and any(path.glob("*.exe")):
        root, game_dir = path, path / "game"
    elif path.name.lower() == "game" and path.is_dir():
        root, game_dir = path.parent, path
    elif (path / "game").is_dir():
        root, game_dir = path, path / "game"
    else:
        raise ValueError("Seçilen klasörde 'game' klasörü bulunamadı.")
    return root, game_dir


def find_executable(root: Path) -> Path:
    excluded = ("unins", "renpurge", "crash", "python", "updater")
    candidates = [
        path
        for path in root.glob("*.exe")
        if not path.name.lower().startswith(excluded)
    ]
    if not candidates:
        raise ValueError("Oyun ana klasöründe Ren'Py çalıştırılabilir dosyası bulunamadı.")
    with_py = [path for path in candidates if path.with_suffix(".py").exists()]
    return sorted(with_py or candidates, key=lambda p: (len(p.name), p.name.lower()))[0]


def analyze_game(selected: str | Path, log: LogFn = print, language: str = "Turkish") -> GameInfo:
    root, game_dir = normalize_game_root(selected)
    executable = find_executable(root)
    archives, unreadable = [], []
    for path in sorted(game_dir.glob("*.rpa")):
        info = inspect_archive(path)
        if not info:
            unreadable.append(path.relative_to(root).as_posix())
            log(f"Arşiv okunamadı (atlandı): {path.name}")
        else:
            archives.append(info)
            if info.rpy_count or info.rpyc_count:
                log(
                    f"Arşiv: {path.name} — {info.rpy_count} RPY, "
                    f"{info.rpyc_count} RPYC"
                )
    loose = [
        p for p in game_dir.rglob("*.rpy")
        if "tl" not in {part.lower() for part in p.relative_to(game_dir).parts}
        and not _is_support_script(p.name)
    ]
    loose_c = [
        p for p in game_dir.rglob("*.rpyc")
        if "tl" not in {part.lower() for part in p.relative_to(game_dir).parts}
        and not _is_support_script(p.name)
    ]
    tl_dir = game_dir / "tl" / language
    info = GameInfo(
        root=root,
        game_dir=game_dir,
        executable=executable,
        loose_rpy=len(loose),
        loose_rpyc=len(loose_c),
        archives=archives,
        packed_rpy=sum(a.rpy_count for a in archives),
        packed_rpyc=sum(a.rpyc_count for a in archives),
        existing_tl_files=len(list(tl_dir.rglob("*.rpy"))) if tl_dir.exists() else 0,
        language=language,
        unreadable=unreadable,
    )
    log(f"Oyun: {root}")
    log(f"Çalıştırıcı: {executable.name}")
    log(
        f"Açık kaynak: {info.loose_rpy} RPY | "
        f"Paketli kaynak: {info.packed_rpy} RPY"
    )
    return info


def packed_language_entries(game_dir: Path, language: str) -> list[tuple[Path, str, object]]:
    """RPA arşivlerindeki tl/<language>/ dosyaları (.rpy varsa onu, yoksa .rpyc'yi): (arşiv, iç yol, parçalar)."""
    wanted = language.casefold()
    found: dict[str, tuple[Path, str, object]] = {}
    for archive in sorted(game_dir.glob("*.rpa")):
        try:
            _version, index = read_rpa_index(archive)
        except Exception:
            swallowed.note("Arşiv dizini", archive.name)
            continue
        for raw_name, chunks in index.items():
            parts = raw_name.replace("\\", "/").split("/")
            if len(parts) < 3 or parts[0] != "tl" or parts[1].casefold() != wanted:
                continue
            relative = "/".join(parts[2:])
            stem, dot, suffix = relative.rpartition(".")
            if suffix not in ("rpy", "rpyc"):
                continue
            key = stem.casefold()
            if key in found and found[key][1].endswith(".rpy"):
                continue
            found[key] = (archive, raw_name, chunks)
    return list(found.values())


def english_language_name(game_dir: Path) -> str | None:
    """Oyunun hazır İngilizce çevirisinin Ren'Py dil adı ("english", "English"…): açık klasör ya da RPA içinde."""
    tl = game_dir / "tl"
    if tl.is_dir():
        for folder in tl.iterdir():
            if folder.is_dir() and folder.name.casefold() == "english" and any(folder.rglob("*.rpy*")):
                return folder.name
    for _archive, raw_name, _chunks in packed_language_entries(game_dir, "english"):
        return raw_name.replace("\\", "/").split("/")[1]
    return None


def own_english(info: GameInfo) -> bool:
    """Hedef İngilizceyken: tl/english oyunun kendi çevirisi mi? (Capri'ninki tl/English'tir, Windows'ta aynı klasör)"""
    return bool(packed_language_entries(info.game_dir, "english")) or \
        (english_language_name(info.game_dir) is not None and not info.support_file.exists())


@contextmanager
def language_reference(game_dir: Path, language: str = "english", log: LogFn = print):
    """Oyunun hazır bir dil çevirisinin (çoğunlukla İngilizce) okunabilir klasörü: açıksa kendisi, RPA içindeyse
    geçici bir klasöre çıkarılmış kopyası, hiç yoksa None. Oyun klasörüne hiçbir şey yazılmaz."""
    loose = game_dir / "tl" / language
    if loose.is_dir() and any(loose.rglob("*.rpy*")):
        yield loose
        return
    entries = packed_language_entries(game_dir, language)
    if not entries:
        yield None
        return
    with tempfile.TemporaryDirectory(prefix="capri_lang_") as temporary:
        output = Path(temporary)
        for archive, raw_name, chunks in entries:
            member = safe_archive_member(raw_name)
            extract_entry(archive, chunks, output.joinpath(*member.parts[2:]))
        log(f"Paketli {language} çevirisi kaynak olarak kullanılıyor ({len(entries)} dosya)")
        yield output


def backup_translation(info: GameInfo, log: LogFn = print) -> Path | None:
    tl_dir = info.tl_dir
    support = info.support_file
    if not tl_dir.exists() and not support.exists():
        return None
    backup_dir = info.root / "_turkish_backups"
    backup_dir.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target = backup_dir / f"turkish_backup_{stamp}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        if tl_dir.exists():
            for path in tl_dir.rglob("*"):
                if path.is_file():
                    archive.write(path, path.relative_to(info.root))
        if support.exists():
            archive.write(support, support.relative_to(info.root))
    log(f"Yedek oluşturuldu: {target}")
    return target


def generate_templates(info: GameInfo, log: LogFn = print):
    script_archives = [archive for archive in info.archives if archive.rpy_count]
    if not script_archives and not info.loose_rpy:
        if info.packed_rpyc or info.loose_rpyc:
            existing = info.tl_dir
            if existing.exists() and list(existing.rglob("*.rpy")):
                log("Mevcut derlenmiş-oyun Türkçe şablonları kullanılacak.")
                return existing
            return generate_compiled_templates(info, log)
        raise RuntimeError("Çevrilebilir Ren'Py betiği bulunamadı.")

    for archive in script_archives:
        log(f"Kaynaklar hazırlanıyor: {archive.path.name}")
    with opened_scripts(info.root, info.game_dir, script_archives, log):
        command = [
            str(info.executable),
            ".",
            "translate",
            info.language,
            "--empty",
        ]
        log("Ren'Py Türkçe şablonları üretiyor...")
        result = processes.run(
            command,
            cwd=info.root,
            timeout=900,
        )
        if result.stdout.strip():
            log(result.stdout.strip())
        if result.stderr.strip():
            log(result.stderr.strip())
        if result.returncode:
            raise RuntimeError(f"Ren'Py translate komutu başarısız: {result.returncode}")
        if info.tl_dir.exists():
            added = add_marked_strings(info.tl_dir, info.language,
                                       (p for p in info.game_dir.rglob("*.rpyc") if "tl" not in p.relative_to(info.game_dir).parts[:1]))
            if added:
                log(f"Ekranlardaki işaretsiz metinlerden {added} tanesi eklendi")

    tl_dir = info.tl_dir
    files = list(tl_dir.rglob("*.rpy")) if tl_dir.exists() else []
    if not files:
        raise RuntimeError("Ren'Py Türkçe çeviri şablonu üretmedi.")
    log(f"Şablon hazır: {len(files)} dosya")
    return tl_dir


def generate_compiled_templates(info: GameInfo, log: LogFn = print):
    """
    Extracts translation nodes directly from RPYC AST data. It does not
    decompile or replace the game's executable scripts.
    """
    try:
        import rpycdec  # noqa: F401
    except ImportError as error:
        raise RuntimeError(
            "Bu oyun yalnızca .rpyc içeriyor ve rpycdec destek paketi eksik "
            "(pip install -r requirements.txt)."
        ) from error

    tl_dir = info.tl_dir
    with tempfile.TemporaryDirectory(prefix="capri_compiled_") as temporary_name:
        temporary = Path(temporary_name)
        source_dir = temporary / "rpyc"
        output_dir = temporary / "output"
        source_dir.mkdir()
        output_dir.mkdir()
        extracted = 0

        for archive in info.archives:
            if not archive.rpyc_count:
                continue
            log(f"Derlenmiş betikler okunuyor: {archive.path.name}")
            for raw_name, chunks in archive.entries.items():
                name = raw_name.replace("\\", "/")
                if not name.endswith(".rpyc") or name.startswith("tl/"):
                    continue
                member = safe_archive_member(name)
                target = source_dir.joinpath(*member.parts)
                extract_entry(archive.path, chunks, target)
                extracted += 1

        for source in info.game_dir.rglob("*.rpyc"):
            relative = source.relative_to(info.game_dir)
            if "tl" in {part.lower() for part in relative.parts}:
                continue
            if source.name.lower() in {
                "zz_turkish_autoload.rpyc",
                "turkish_support.rpyc",
                f"zz_capri_{info.language.lower()}_autoload.rpyc",
            }:
                continue
            target = source_dir / relative
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                extracted += 1

        if not extracted:
            raise RuntimeError("Çıkarılabilecek RPYC betiği bulunamadı.")

        log(f"{extracted} RPYC içinden çeviri kimlikleri çıkarılıyor...")
        command = [
            sys.executable,
            "-m",
            "rpycdec",
            "extract-translate",
            str(source_dir),
            "--output",
            str(output_dir),
            "--language",
            info.language,
            "--empty",
        ]
        result = processes.run(
            command,
            timeout=900,
        )
        if result.returncode:
            tail = "\n".join((result.stdout + "\n" + result.stderr).splitlines()[-30:])
            raise RuntimeError(f"RPYC çeviri çıkarımı başarısız:\n{tail}")
        generated = output_dir / "tl" / info.language
        files = list(generated.rglob("*.rpy")) if generated.exists() else []
        if not files:
            raise RuntimeError("RPYC ayrıştırıcısı çeviri şablonu üretmedi.")
        tl_dir.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(generated, tl_dir, dirs_exist_ok=True)
        repair_say_prefixes(tl_dir, log)
        log(f"Derlenmiş oyun şablonu: {len(files)} dosya")
        added = add_marked_strings(tl_dir, info.language, source_dir.rglob("*.rpyc"))
        if added:
            log(f"Ekranlardaki metinlerden {added} tanesi şablonda yoktu; eklendi")

    # The RPYC extractor handles game dialogue and strings. Ren'Py itself can
    # still generate engine/common strings without source RPY files.
    result = processes.run(
        [
            str(info.executable),
            ".",
            "translate",
            info.language,
            "--empty",
            "--strings-only",
        ],
        cwd=info.root,
        timeout=900,
    )
    if result.returncode:
        log("Uyarı: Ren'Py ortak arayüz metinleri üretilemedi.")
    files = list(tl_dir.rglob("*.rpy"))
    log(f"Şablon hazır: {len(files)} dosya")
    return tl_dir


# Derlenmiş betikte çevrilebilir olarak işaretlenmiş metin: _("…") — ekran (screen) kodu kaynak metniyle saklanır
_MARKED = re.compile(rb'(?<![\w.])_\(\s*"((?:[^"\\\n]|\\.)*)"\s*\)')
_OLD = re.compile(r'^\s*old\s+"((?:[^"\\]|\\.)*)"', re.M)
MARKED_FILE = "capri_screen_strings.rpy"


# Pickle içindeki dizge: BINUNICODE (X + 4 bayt uzunluk) ya da SHORT_BINUNICODE (\x8c + 1 bayt); tırnakla başlayanlar
_PICKLED_QUOTED = re.compile(rb'(?:X(.{4})|\x8c(.))(?=["\'])', re.S)
_INNER_LITERAL = re.compile(r'(?<![\w.])(?:"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\')')


def _rpyc_body(data: bytes) -> bytes:
    """RPC2: yuva tablosu, 1. yuva zlib'li AST; eski biçim: doğrudan zlib."""
    body = b""
    try:
        if data.startswith(b"RENPY RPC2"):
            pos = 10
            while pos + 12 <= len(data):
                slot, start, length = struct.unpack("<III", data[pos:pos + 12])
                pos += 12
                if slot == 0:
                    break
                if slot == 1:
                    body = inflate(data[start:start + length])
                    break
        else:
            body = inflate(data)
    except (zlib.error, struct.error, ValueError):
        return b""
    return body


def _py_string(literal: str) -> str | None:
    try:
        value = ast.literal_eval(literal)
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return None
    return value if isinstance(value, str) else None


def _renpy_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def rpyc_screen_strings(data: bytes, lang: str | None = None) -> list[str]:
    """_() ile işaretlenmemiş ama ekranda gösterilen metinler (strings dosyasındaki yazılışıyla).

    Ren'Py, ekrandaki her Text'i gösterirken çeviri tablosundan geçirir; bu yüzden tabloya eklenen fazladan bir giriş
    oyunun mantığını değiştirmez, yalnızca o metin ekranda görünürse çevirir. İki kanal:
      - bütünü tek bir dizge olan ifade (text "…", textbutton "…", label "…", tooltip "…"): etiket eşiği,
        büyük harfle başlayan kısa etiketler ya da cümleler
      - kodun içindeki dizge (renpy.notify("…"), Character(…, what="…")): yalnızca cümle eşiği"""
    import text_discovery as td
    lang = lang or td.DEFAULT_LANG
    body = _rpyc_body(data)
    out: list[str] = []

    def take(value: str | None, threshold: float) -> None:
        if not value or not re.search(r"[^\W\d_]", value):
            return
        score = td.sentence_score(value, lang)
        label = score >= td.LABEL and value[:1].isupper() and len(value.split()) <= 4 and "_" not in value
        if score >= threshold or (threshold < td.TEXT and label):
            escaped = _renpy_escape(value)
            if escaped not in out:
                out.append(escaped)

    for m in _PICKLED_QUOTED.finditer(body):
        size = struct.unpack("<I", m.group(1))[0] if m.group(1) is not None else m.group(2)[0]
        raw = body[m.end():m.end() + size]
        if len(raw) != size or not 2 <= size <= 4000:
            continue
        try:
            source = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if source[0] == source[-1]:
            take(_py_string(source), td.LABEL)
    text = body.decode("utf-8", errors="ignore")
    for lit in _INNER_LITERAL.finditer(text):
        if not text[max(0, lit.start() - 2):lit.start()].endswith("_("):   # işaretliler: rpyc_marked_strings
            take(_py_string(lit.group(0)), td.TEXT)
    return out


def rpyc_marked_strings(data: bytes) -> list[str]:
    """Bir .rpyc içindeki _("…") metinleri (kaynaktaki yazılışıyla)."""
    body = _rpyc_body(data)
    out = []
    for raw in _MARKED.findall(body):
        text = raw.decode("utf-8", errors="ignore")
        if re.search(r"[^\W\d_]", text) and text not in out:
            out.append(text)
    return out


def add_marked_strings(tl_dir: Path, language: str, rpyc_files) -> int:
    """Şablonun atladığı ekran metinlerini — _() ile işaretli olanlar (yardım ekranları, label _(…)) ve işaretsiz
    gösterilenler (rpyc_screen_strings) — ayrı bir strings dosyasına ekler. Şablonda zaten olanlar yazılmaz: Ren'Py
    aynı metnin ikinci çevirisini hata sayar."""
    existing = set()
    for path in Path(tl_dir).rglob("*.rpy"):
        if path.name != MARKED_FILE:
            existing.update(_OLD.findall(path.read_text(encoding="utf-8-sig", errors="replace")))
    missing: list[str] = []
    for rpyc in rpyc_files:
        try:
            data = Path(rpyc).read_bytes()
        except OSError:
            continue
        found = rpyc_marked_strings(data) + rpyc_screen_strings(data)
        missing += [text for text in found if text not in existing and text not in missing]
    target = Path(tl_dir) / MARKED_FILE
    if not missing:
        target.unlink(missing_ok=True)
        return 0
    body = "".join(f'    old "{text}"\n    new ""\n\n' for text in missing)
    atomic_write_text(target, f"# Capri: derlenmiş ekranlardaki metinler\n\ntranslate {language} strings:\n\n{body}")
    return len(missing)


def repair_say_prefixes(tl_dir: Path, log: LogFn = print) -> dict[str, int]:
    """Kaynak yorumdaki say yapısını çeviri satırına birebir geri yükler."""
    checked = 0
    repaired = 0
    files_changed = 0

    for path in tl_dir.rglob("*.rpy"):
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        changed = False
        in_strings = False

        for index, line in enumerate(lines):
            stripped_line = line.strip()
            if stripped_line.startswith("translate ") and "strings:" in stripped_line:
                in_strings = True
                continue
            elif stripped_line.startswith("translate ") and ":" in stripped_line:
                in_strings = False

            if in_strings:
                continue

            if line.lstrip().startswith(("#", "old ", "new ", "translate ")):
                continue
            ending = (
                "\r\n"
                if line.endswith("\r\n")
                else "\n"
                if line.endswith("\n")
                else ""
            )
            body = line[: -len(ending)] if ending else line
            target_match = last_literal_match(body)
            if not target_match:
                continue

            previous = index - 1
            while previous >= 0 and not lines[previous].strip():
                previous -= 1
            if previous < 0:
                continue
            stripped = lines[previous].lstrip()
            if not stripped.startswith("#"):
                continue
            if stripped.startswith(("# renptr_", "# TODO", "# game/")) or "renptr_source" in stripped:
                continue
            statement = stripped[1:]
            if statement.startswith(" "):
                statement = statement[1:]
            statement = statement.rstrip("\r\n")
            source_match = last_literal_match(statement)
            if not source_match:
                continue

            prefix_candidate = statement[: source_match.start()].strip()
            if not prefix_candidate or prefix_candidate.startswith("renptr_"):
                continue

            checked += 1
            indentation = body[: len(body) - len(body.lstrip())]
            expected = (
                indentation
                + statement[: source_match.start()]
                + target_match.group(1)
                + body[target_match.end() :]
            )
            if body != expected:
                lines[index] = expected + ending
                repaired += 1
                changed = True

        if changed:
            atomic_write_text(path, "".join(lines))
            files_changed += 1

    log(
        "Say statement koruması: "
        f"{checked} satır kontrol, {repaired} onarım, "
        f"{files_changed} dosya"
    )
    return {
        "checked": checked,
        "repaired": repaired,
        "files_changed": files_changed,
    }


TRANSLATE_HEADER = re.compile(r"^\s*translate\s+\S+\s+([^:]+):")


def restore_orphaned_translation_bytecode(
    game_dir: Path,
    log: LogFn = print,
) -> int:
    tl_root = game_dir / "tl"
    if not tl_root.exists():
        return 0
    restored = 0
    for backup in tl_root.rglob("*.rpyc.bak"):
        target = Path(str(backup)[:-4])
        if target.exists():
            continue
        backup.replace(target)
        restored += 1
    if restored:
        log(f"Hazır dil paketleri geri yüklendi: {restored} RPYC")
    return restored


def _decompile_language_sources(language_dir: Path, output_dir: Path):
    copied = set()
    for source in language_dir.rglob("*.rpy"):
        relative = source.relative_to(language_dir)
        target = output_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.add(relative.as_posix().casefold())

    for compiled in language_dir.rglob("*.rpyc"):
        relative = compiled.relative_to(language_dir).with_suffix(".rpy")
        if relative.as_posix().casefold() in copied:
            continue
        destination = output_dir / relative.parent
        destination.mkdir(parents=True, exist_ok=True)
        result = processes.run(
            [
                sys.executable,
                "-m",
                "rpycdec",
                "decompile",
                str(compiled),
                "--output",
                str(destination),
            ],
            timeout=120,
        )
        if result.returncode:
            raise RuntimeError(
                f"İngilizce dil paketi okunamadı: {compiled.name}"
            )


def _translated_dialogue_map(source_dir: Path) -> dict[tuple[str, int], str]:
    mapped = {}
    for path in source_dir.rglob("*.rpy"):
        block = None
        ordinal = 0
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        for line in lines:
            header = TRANSLATE_HEADER.match(line)
            if header:
                block = header.group(1).strip()
                ordinal = 0
                continue
            if (
                not block
                or block == "strings"
                or line.lstrip().startswith(("#", "old ", "new "))
            ):
                continue
            match = last_literal_match(line.rstrip("\r\n"))
            if not match:
                continue
            try:
                mapped[(block, ordinal)] = decode_literal(match.group(1))
            except (SyntaxError, ValueError):
                pass
            ordinal += 1
    return mapped


def _translated_string_map(source_dir: Path) -> dict[str, str]:
    mapped = {}
    for path in source_dir.rglob("*.rpy"):
        block = None
        old = None
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        for line in lines:
            header = TRANSLATE_HEADER.match(line)
            if header:
                block = header.group(1).strip()
                old = None
                continue
            if block != "strings" or line.lstrip().startswith("#"):
                continue
            match = last_literal_match(line.rstrip("\r\n"))
            if not match:
                continue
            try:
                value = decode_literal(match.group(1))
            except (SyntaxError, ValueError):
                continue
            if line.lstrip().startswith("old "):
                old = value
            elif line.lstrip().startswith("new ") and old is not None:
                mapped[old] = value
                old = None
    return mapped


def overlay_english_dialogue_sources(
    tl_dir: Path,
    english_dir: Path,
    clear_targets: bool = False,
    log: LogFn = print,
    clear_dialogues: bool | None = None,
    clear_strings: bool | None = None,
) -> dict[str, int]:
    if not english_dir.exists():
        return {"matched": 0, "files": 0}
    if clear_dialogues is None:
        clear_dialogues = clear_targets
    if clear_strings is None:
        clear_strings = clear_targets
    with tempfile.TemporaryDirectory(prefix="capri_english_") as temporary:
        extracted = Path(temporary)
        _decompile_language_sources(english_dir, extracted)
        english = _translated_dialogue_map(extracted)
        english_strings = _translated_string_map(extracted)

    matched = 0
    string_matched = 0
    changed_files = 0
    for path in tl_dir.rglob("*.rpy"):
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        block = None
        ordinal = 0
        changed = False
        for index, line in enumerate(lines):
            header = TRANSLATE_HEADER.match(line)
            if header:
                block = header.group(1).strip()
                ordinal = 0
                continue
            if (
                not block
                or block == "strings"
                or line.lstrip().startswith(("#", "old ", "new "))
            ):
                continue
            target = last_literal_match(line.rstrip("\r\n"))
            if not target:
                continue
            source = english.get((block, ordinal))
            ordinal += 1
            previous = index - 1
            while previous >= 0 and not lines[previous].strip():
                previous -= 1
            if previous < 0 or not lines[previous].lstrip().startswith("#"):
                continue
            if source is None:
                continue

            source_line = lines[previous]
            source_ending = (
                "\r\n"
                if source_line.endswith("\r\n")
                else "\n"
                if source_line.endswith("\n")
                else ""
            )
            source_body = (
                source_line[: -len(source_ending)] if source_ending else source_line
            )
            source_match = last_literal_match(source_body)
            if source_match:
                replacement = (
                    source_body[: source_match.start()]
                    + encode_literal(source)
                    + source_body[source_match.end():]
                    + source_ending
                )
                if replacement != source_line:
                    lines[previous] = replacement
                    changed = True

            if clear_dialogues:
                target_line = lines[index]
                target_ending = (
                    "\r\n"
                    if target_line.endswith("\r\n")
                    else "\n"
                    if target_line.endswith("\n")
                    else ""
                )
                target_body = (
                    target_line[: -len(target_ending)]
                    if target_ending
                    else target_line
                )
                target_match = last_literal_match(target_body)
                if target_match:
                    lines[index] = (
                        target_body[: target_match.start()]
                        + '""'
                        + target_body[target_match.end():]
                        + target_ending
                    )
                    changed = True
            matched += 1

        index = 0
        while index < len(lines):
            line = lines[index]
            if not line.lstrip().startswith("old "):
                index += 1
                continue
            old_match = last_literal_match(line.rstrip("\r\n"))
            if not old_match:
                index += 1
                continue
            try:
                old_value = decode_literal(old_match.group(1))
            except (SyntaxError, ValueError):
                index += 1
                continue
            english_value = english_strings.get(old_value)
            if english_value is None:
                index += 1
                continue
            new_index = index + 1
            while new_index < len(lines) and (
                not lines[new_index].strip()
                or lines[new_index].lstrip().startswith("#")
            ):
                new_index += 1
            if (
                new_index >= len(lines)
                or not lines[new_index].lstrip().startswith("new ")
            ):
                index += 1
                continue
            indentation = line[: len(line) - len(line.lstrip())]
            marker = indentation + "# renptr_source " + encode_literal(english_value) + "\n"
            marker_index = new_index - 1
            if (
                marker_index >= 0
                and lines[marker_index].lstrip().startswith("# renptr_source ")
            ):
                if lines[marker_index] != marker:
                    lines[marker_index] = marker
                    changed = True
            else:
                lines.insert(new_index, marker)
                new_index += 1
                changed = True

            if clear_strings:
                new_line = lines[new_index]
                ending = (
                    "\r\n"
                    if new_line.endswith("\r\n")
                    else "\n"
                    if new_line.endswith("\n")
                    else ""
                )
                body = new_line[: -len(ending)] if ending else new_line
                match = last_literal_match(body)
                if match:
                    replacement = (
                        body[: match.start()] + '""' + body[match.end():] + ending
                    )
                    if replacement != new_line:
                        lines[new_index] = replacement
                        changed = True
            string_matched += 1
            index = new_index + 1

        if changed:
            atomic_write_text(path, "".join(lines))
            changed_files += 1

    if matched:
        log(
            f"İngilizce dil paketi kaynak olarak eşleştirildi: "
            f"{matched} diyalog + {string_matched} arayüz metni / "
            f"{changed_files} dosya"
        )
    return {
        "matched": matched,
        "strings": string_matched,
        "files": changed_files,
    }


def _existing_string_olds(tl_dir: Path) -> set[str]:
    values = set()
    for path in tl_dir.rglob("*.rpy"):
        block = None
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            for line in handle:
                header = TRANSLATE_HEADER.match(line)
                if header:
                    block = header.group(1).strip()
                    continue
                if block != "strings" or not line.lstrip().startswith("old "):
                    continue
                match = last_literal_match(line.rstrip("\r\n"))
                if not match:
                    continue
                try:
                    values.add(decode_literal(match.group(1)))
                except (SyntaxError, ValueError):
                    pass
    return values


def _looks_translatable_ui_text(value: str) -> bool:
    text = value.strip()
    if text != value or len(text) < 2 or len(text) > 240:
        return False
    visible_text = PROTECTED.sub("", text).strip()
    if not visible_text:
        return False
    if not re.search(r"[^\W\d_]", text):
        return False
    if re.fullmatch(r"[A-Za-z0-9_./\\:-]+", text) and (
        "/" in text
        or "\\" in text
        or re.search(r"\.[A-Za-z0-9_]", text)      # dosya.uzantı, gui.button; "A-Alright." / "Aaah..." değil
        or text.casefold() in UI_TECHNICAL_WORDS
    ):
        return False
    if re.search(
        r"\.(?:png|jpe?g|webp|gif|bmp|rpyc?|rpymc?|ogg|mp3|wav|webm|mp4|ttf|otf|json)$",
        text,
        flags=re.IGNORECASE,
    ):
        return False
    lowered = text.casefold()
    if lowered in UI_TECHNICAL_WORDS:
        return False
    if lowered.startswith(("gui/", "images/", "audio/", "music/", "sfx/")):
        return False
    if re.fullmatch(r"[a-z_][a-z0-9_]*", text) and len(text) > 18:
        return False
    return True


def _string_literal_is_dict_key(line: str, match: re.Match) -> bool:
    tail = line[match.end():]
    return bool(re.match(r"\s*:", tail))


# Argüman olarak verilen metin (call show_line(..., text="…")): yalnızca adı ekran metni olanlar alınır;
# look="smile", bg="room" gibi görünüm/resim kodları çeviriye gönderilmez
_KEYWORD_BEFORE = re.compile(r"\b(\w+)\s*=\s*$")
_DISPLAY_KEYWORD = re.compile(
    r"text|title|message|msg|caption|tooltip|prompt|label|dialog|line|desc|hint|string|what|header|button|name|notify",
    re.IGNORECASE)


def _keyword_is_not_display(line: str, match: re.Match) -> bool:
    keyword = _KEYWORD_BEFORE.search(line[:match.start()])
    return bool(keyword) and not _DISPLAY_KEYWORD.search(keyword.group(1))


def _ui_literals_from_line(line: str) -> list[str]:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return []
    visible_context = bool(UI_VISIBLE_CONTEXT.search(line) or UI_DATA_KEY.search(line))
    if not visible_context:
        return []
    values = []
    for match in QUOTED_ANY.finditer(line):
        if _string_literal_is_dict_key(line, match) or _keyword_is_not_display(line, match):
            continue
        try:
            value = decode_literal(match.group(1))
        except (SyntaxError, ValueError):
            continue
        if _looks_translatable_ui_text(value):
            values.append(value)
    return values


def _copy_source_scripts_for_ui_scan(info: GameInfo, output_dir: Path, log: LogFn):
    copied = 0
    compiled = 0

    for source in info.game_dir.rglob("*.rpy"):
        relative = source.relative_to(info.game_dir)
        if "tl" in {part.lower() for part in relative.parts}:
            continue
        target = output_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied += 1

    for archive in info.archives:
        for raw_name, chunks in archive.entries.items():
            name = raw_name.replace("\\", "/")
            if name.startswith("tl/"):
                continue
            if name.endswith(".rpy"):
                member = safe_archive_member(name)
                target = output_dir.joinpath(*member.parts)
                if not target.exists():
                    extract_entry(archive.path, chunks, target)
                    copied += 1
            elif name.endswith(".rpyc"):
                member = safe_archive_member(name)
                target = output_dir.joinpath(*member.parts)
                if not target.exists():
                    extract_entry(archive.path, chunks, target)
                    compiled += 1

    for source in info.game_dir.rglob("*.rpyc"):
        relative = source.relative_to(info.game_dir)
        if "tl" in {part.lower() for part in relative.parts}:
            continue
        if _is_support_script(source.name):
            continue
        target = output_dir / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            compiled += 1

    if compiled:
        for path in list(output_dir.rglob("*.rpyc")):
            if path.with_suffix(".rpy").exists():
                continue
            result = processes.run(
                [
                    sys.executable,
                    "-m",
                    "rpycdec",
                    "decompile",
                    str(path),
                    "--output",
                    str(path.parent),
                ],
                timeout=120,
            )
            if result.returncode:
                continue
    log(f"Gelişmiş UI taraması kaynakları: {copied} RPY + {compiled} RPYC")


UI_STRING_LIMIT = 200_000   # eskiden 6000'di: diyaloğu argümanla veren oyunlarda satırların üçte ikisi dışarıda kalıyordu


def augment_ui_string_templates(
    info: GameInfo,
    tl_dir: Path,
    log: LogFn = print,
    limit: int = UI_STRING_LIMIT,
) -> dict[str, int]:
    """Screen/phone/task gibi arayüz metinleri için ek translate strings üretir. Bazı oyunlar diyaloğun tamamını
    bir yardımcıya argüman olarak verir (call show_line(..., text="…")): bunlar da burada toplanır, bu yüzden
    sınır diyalog sayısının çok üstündedir ve aşılırsa sessizce kesilmez, günlüğe yazılır."""
    # "renptr" eski addır; oyunlardaki dosyalar bu adla yazıldığı için dosya adı ve satır işaretleri değiştirilmez
    target = tl_dir / "zz_renptr_ui_strings.rpy"
    target.unlink(missing_ok=True)
    existing = _existing_string_olds(tl_dir)
    found: collections.OrderedDict[str, str] = collections.OrderedDict()
    with tempfile.TemporaryDirectory(prefix="capri_ui_scan_") as temporary:
        source_root = Path(temporary)
        _copy_source_scripts_for_ui_scan(info, source_root, log)
        for path in sorted(source_root.rglob("*.rpy")):
            try:
                with path.open("r", encoding="utf-8-sig", newline="") as handle:
                    lines = handle.readlines()
            except UnicodeDecodeError:
                continue
            for line_no, line in enumerate(lines, 1):
                for value in _ui_literals_from_line(line):
                    if value in existing or value in found:
                        continue
                    relative = path.relative_to(source_root).as_posix()
                    found[value] = f"{relative}:{line_no}"
                    if len(found) >= limit:
                        break
                if len(found) >= limit:
                    break
            if len(found) >= limit:
                break

    if not found:
        log("Gelişmiş UI taraması: eklenecek yeni arayüz metni bulunamadı.")
        return {"added": 0, "scanned": len(existing)}

    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Capri - ek arayüz/telefon/görev metinleri.\n",
        "# Bu dosya otomatik üretilir; oyun koduna dokunmadan strings çevirisi sağlar.\n",
        f"translate {tl_dir.name} strings:\n",
        "\n",
    ]
    for value, location in found.items():
        lines.append(f"    # renptr_ui_source {location}\n")
        lines.append(f"    old {encode_literal(value)}\n")
        lines.append('    new ""\n')
        lines.append("\n")
    atomic_write_text(target, "".join(lines))
    log(f"Gelişmiş UI taraması: {len(found)} ek arayüz metni şablona eklendi.")
    if len(found) >= limit:
        log(f"UYARI: Arayüz metni sınırına ({limit}) ulaşıldı; kalan metinler bu çeviriye girmedi.")
    return {"added": len(found), "scanned": len(existing), "truncated": len(found) >= limit}


PENDING_MARK = "  # capri:bekliyor"   # deneme çevirisinde henüz çevrilmeyen satır (sonraki çeviride çevrilir)


_LETTER = re.compile(r"[^\W\d_]")


def collect_empty_entries(root: Path, translated: dict | None = None, retry: set[str] = frozenset()):
    """(dosya, satır no, kaynak) listesi: boş ya da "bekliyor" işaretli çeviri satırları. translated (çeviri belleği)
    verilirse kaynağıyla birebir aynı yazılmış, en az üç sözcüklü ve bellekte hiç olmayan satırlar da alınır: eski
    sürümler çevrilemeyen satırı işaretsiz yazardı, dolu göründüğü için bir daha hiç denenmezdi. Modelin bilerek
    aynen bıraktığı satır bellektedir, yeniden sorulmaz. retry: bellekteki çevirisi aynen kalmış ya da bozuk
    olduğu için yeniden istenecek satırlar (unchanged.outdated)."""
    rejected = {translated[source] for source in retry} if translated else set()
    entries = []
    unparsed = []
    for path in sorted(root.rglob("*.rpy")):
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        for index, line in enumerate(lines):
            if line.lstrip().startswith(("#", "old ")):
                continue
            body = line.rstrip("\r\n")
            pending = body.rstrip().endswith(PENDING_MARK.strip())
            if pending:
                body = body.rstrip()[: -len(PENDING_MARK.strip())].rstrip()
            target = last_literal_match(body)
            if not target:
                continue
            try:
                target_value = decode_literal(target.group(1))
            except (SyntaxError, ValueError):
                continue
            if target_value != "" and not pending:
                again = target_value in rejected
                if not again and (translated is None or target_value.count(" ") < 2 or target_value in translated):
                    continue
                source = find_source_before(lines, index)
                if not _LETTER.search(target_value) or not (
                        source == target_value or (again and source in retry and translated[source] == target_value)):
                    continue
            source = find_source_before(lines, index)
            if source is None:
                unparsed.append((path, index + 1))
            else:
                entries.append((path, index, source))
    return entries, unparsed


# Şablondaki kaynak satırlar: `# e "..."`, `# "Ad" "..."`, `# "..."` (diyalog) ve `old "..."` (menü / arayüz)
_LITERAL = r'("(?:[^"\\\n]|\\.)*")'
_TEMPLATE_LINE = re.compile(rf'^[ \t]+(?:#[ \t]*(?:([A-Za-z_]\w*)\b[^"\n]*?)?(?:{_LITERAL}[ \t]+)?|(old)[ \t]+){_LITERAL}', re.MULTILINE)


def script_lines(tl_dir: Path) -> list[tuple[str, str, bool]]:
    """Çeviri şablonundaki bütün kaynak satırlar, betik dosyası ve satır sırasıyla: (satır, konuşan, arayüz metni mi).
    Konuşan, karakter değişkeni ("e") ya da başında tırnakla betikte açık yazılmış addır ('"Elena')."""
    out: list[tuple[str, str, bool]] = []
    for path in sorted(tl_dir.rglob("*.rpy")):
        try:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for who, name, old, literal in _TEMPLATE_LINE.findall(text):
            if who in _NOT_SPEAKERS or literal == '""':
                continue
            try:
                out.append((decode_literal(literal), f'"{decode_literal(name)}' if name else who, bool(old)))
            except (SyntaxError, ValueError):
                continue
    return out


def fill_pending(root: Path) -> int:
    """Henüz çevrilmemiş boş satırlara kaynağını yazar ve bekliyor diye işaretler: çeviri yarıda kalsa da oyunda boş
    satır görünmez, sonraki çeviri de o satırları bulur (collect_empty_entries)."""
    by_file: dict[Path, list[tuple[int, str]]] = {}
    for path, index, source in collect_empty_entries(root)[0]:
        by_file.setdefault(path, []).append((index, source))
    filled = 0
    for path, entries in by_file.items():
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        changed = False
        for index, source in entries:
            body = lines[index].rstrip("\r\n")
            target = last_literal_match(body)
            if not target or body.rstrip().endswith(PENDING_MARK.strip()):
                continue
            ending = lines[index][len(body):]
            lines[index] = body[:target.start()] + encode_literal(source) + body[target.end():] + PENDING_MARK + ending
            changed = True
            filled += 1
        if changed:
            atomic_write_text(path, "".join(lines), durable=False)
    return filled


def script_names(info: GameInfo) -> list[dict]:
    """Oyunun betik dosyaları (açık ve RPA içindeki; çeviri ve Capri dosyaları hariç): {name, size}. name uzantısız,
    game klasörüne göre göreli yoldur; Ren'Py çeviri şablonunu aynı adla (tl/<dil>/<name>.rpy) üretir. Kaynağı
    (.rpy) varsa onun boyutu, yoksa derlenmiş (.rpyc) dosyanınki verilir."""
    found: dict[str, tuple[int, int]] = {}            # ad → (öncelik: rpy 0 / rpyc 1, boyut)

    def add(rel: str, size: int) -> None:
        rel = rel.replace("\\", "/").lstrip("/")
        if rel.lower().startswith(("tl/", "renpy/")) or _is_support_script(rel.rsplit("/", 1)[-1]):
            return
        stem, _dot, ext = rel.rpartition(".")
        rank = 0 if ext.lower() == "rpy" else 1
        if stem and (stem not in found or rank < found[stem][0]):
            found[stem] = (rank, size)

    for ext in ("*.rpy", "*.rpyc"):
        for path in info.game_dir.rglob(ext):
            try:
                add(path.relative_to(info.game_dir).as_posix(), path.stat().st_size)
            except (OSError, ValueError):
                continue
    for archive in info.archives:
        for name, chunks in archive.entries.items():
            if str(name).lower().endswith((".rpy", ".rpyc")):
                try:
                    size = sum(int(chunk[1]) for chunk in chunks)
                except (TypeError, ValueError, IndexError):
                    size = 0
                add(str(name), size)
    return [{"name": name, "size": size} for name, (_rank, size) in sorted(found.items(), key=lambda x: x[0].lower())]


def sources_outside(entries, tl_dir: Path, chosen: set[str], known: set[str]) -> set[str]:
    """Seçilmeyen betik dosyalarının şablonlarında kalan kaynak satırlar (seçilen bir dosyada da geçenler hariç).
    Oyunun betiklerine karşılık gelmeyen şablonlar (Ren'Py'nin ortak arayüz metinleri gibi) hep çevrilir."""
    outside, inside = set(), set()
    for path, _index, source in entries:
        try:
            name = Path(path).relative_to(tl_dir).with_suffix("").as_posix()
        except ValueError:
            name = ""
        (outside if name in known and name not in chosen else inside).add(source)
    return outside - inside


_NOT_SPEAKERS = {"old", "new", "voice", "extend", "nvl", "window", "show", "hide", "scene", "play", "stop", "queue",
                 "with", "pause", "call", "jump", "return", "if", "elif", "else", "python", "renpy", "translate"}


def scene_info(tl_dir: Path, character_names: dict[str, str] | None) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """(satırların oyundaki sırası, {satır: konuşan}, {satır: yer}) — modele giden bağlam ve Editör için. Adı değişken
    olan ("[povname]") karakterler ve anlatıcı yazılmaz; aynı satırı birkaç karakter söylüyorsa ilk konuşan alınır."""
    order: dict[str, None] = {}
    speakers: dict[str, str] = {}
    kinds: dict[str, set[str]] = {}
    for source, who, interface in script_lines(tl_dir):
        order.setdefault(source)
        kinds.setdefault(source, set()).add("menu" if interface else "text")
        name = who[1:] if who.startswith('"') else (character_names or {}).get(who, "")
        if name and not interface and not re.search(r"[\[{]", name) and len(name) <= 40:
            speakers.setdefault(source, name)
    return list(order), speakers, {src: next(iter(k)) for src, k in kinds.items() if len(k) == 1}



OUTER_TAG_START = re.compile(r"^(\s*(?:\{[^{}\r\n]+\})+)(.*)$", re.DOTALL)
OUTER_TAG_END = re.compile(
    r"^(.*?)((\s*\{(?:/[^{}\r\n]+|nw|fast|w(?:\=[^}]*)?|p(?:\=[^}]*)?)\})+\s*)$",
    re.DOTALL,
)


def extract_outer_tags(text: str) -> tuple[str, str, str]:
    leading = ""
    trailing = ""
    m_start = OUTER_TAG_START.match(text)
    if m_start:
        leading = m_start.group(1)
        text = m_start.group(2)
    m_end = OUTER_TAG_END.match(text)
    if m_end:
        trailing = m_end.group(2)
        text = m_end.group(1)
    return leading, text, trailing


def _case_preserving_replace(match: re.Match, target: str) -> str:
    word = match.group(0)
    if word.isupper():
        return target.upper()
    if word[0].isupper():
        return target.capitalize()
    return target.lower()


BUILTIN_EN_PRE_REPLACEMENTS = [
    (re.compile(r"\bpussy\b", re.I), lambda m: _case_preserving_replace(m, "vagina")),
    (re.compile(r"\bcunt\b", re.I), lambda m: _case_preserving_replace(m, "vagina")),
    (re.compile(r"\bcock\b", re.I), lambda m: _case_preserving_replace(m, "penis")),
    (re.compile(r"\bdick\b", re.I), lambda m: _case_preserving_replace(m, "penis")),
    (re.compile(r"\bcum\s+(aunt|mom|sister|mother|stepmom|babe|girl|lady|bro|brother)\b", re.I), r"cum, \1"),
    (re.compile(r"\bmy cum\b", re.I), lambda m: _case_preserving_replace(m, "my semen")),
    (re.compile(r"\bwith my cum\b", re.I), lambda m: _case_preserving_replace(m, "with my semen")),
    (re.compile(r"\b(?:I'm|I am)\s+gonna\s+cum\b", re.I), "I am going to ejaculate"),
    (re.compile(r"\b(?:I will|I'll)\s+cum\b", re.I), "I will ejaculate"),
    (re.compile(r"\bgoing to cum\b", re.I), "going to ejaculate"),
    (re.compile(r"\bto cum\b", re.I), "to ejaculate"),
    (re.compile(r"\bwant to cum\b", re.I), "want to ejaculate"),
    (re.compile(r"\bgonna cum\b", re.I), "going to ejaculate"),
]

BUILTIN_TR_POST_REPLACEMENTS = [
    (re.compile(r"\beskisiyor\b", re.I), lambda m: _case_preserving_replace(m, "eskimiyor")),
    (re.compile(r"\beskisiyecek\b", re.I), lambda m: _case_preserving_replace(m, "eskiyecek")),
    (re.compile(r"\beskisidi\b", re.I), lambda m: _case_preserving_replace(m, "eskidi")),
    (re.compile(r"\b(?:vagina|vajina)s[ıi]na\s+siktir\b", re.I), lambda m: _case_preserving_replace(m, "amını sik")),
    (re.compile(r"\b(?:vagina|vajina)s[ıi]n[ıi]\s+kullan\b", re.I), lambda m: _case_preserving_replace(m, "amını kullan")),
    (re.compile(r"\b(?:vaginine|vajinine)\s+de\b", re.I), lambda m: _case_preserving_replace(m, "amına da")),
    (re.compile(r"\b(?:vaginim|vajinim|vaginam|vajinam)de\b", re.I), lambda m: _case_preserving_replace(m, "amımda")),
    (re.compile(r"\b(?:vaginim|vajinim|vaginam|vajinam)[ıi]\b", re.I), lambda m: _case_preserving_replace(m, "amımı")),
    (re.compile(r"\b(?:vaginim|vajinim|vaginam|vajinam)e\b", re.I), lambda m: _case_preserving_replace(m, "amıma")),
    (re.compile(r"\b(?:vaginim|vajinim|vaginam|vajinam)\b", re.I), lambda m: _case_preserving_replace(m, "amım")),
    (re.compile(r"\b(?:vagina|vajina)s[ıi]na\b", re.I), lambda m: _case_preserving_replace(m, "amına")),
    (re.compile(r"\b(?:vagina|vajina)s[ıi]n[ıi]\b", re.I), lambda m: _case_preserving_replace(m, "amını")),
    (re.compile(r"\b(?:vagina|vajina)s[ıi]nda\b", re.I), lambda m: _case_preserving_replace(m, "amında")),
    (re.compile(r"\b(?:vaginine|vajinine)\b", re.I), lambda m: _case_preserving_replace(m, "amına")),
    (re.compile(r"\b(?:vagina|vajina)\b", re.I), lambda m: _case_preserving_replace(m, "am")),
    (re.compile(r"\bpenisimi\b", re.I), lambda m: _case_preserving_replace(m, "sikimi")),
    (re.compile(r"\bpenisime\b", re.I), lambda m: _case_preserving_replace(m, "sikime")),
    (re.compile(r"\bpenisinde\b", re.I), lambda m: _case_preserving_replace(m, "sikinde")),
    (re.compile(r"\bpenisini\b", re.I), lambda m: _case_preserving_replace(m, "sikini")),
    (re.compile(r"\bpenisine\b", re.I), lambda m: _case_preserving_replace(m, "sikine")),
    (re.compile(r"\bpenisim\b", re.I), lambda m: _case_preserving_replace(m, "sikim")),
    (re.compile(r"\bpenis\b", re.I), lambda m: _case_preserving_replace(m, "sik")),
    (re.compile(r"\bspermimle kapataca[gğ][ıi]m\b", re.I), lambda m: _case_preserving_replace(m, "dölümle kaplayacağım")),
    (re.compile(r"^I\s+şimdi\b", re.I), "Şimdi"),
    (re.compile(r"^I\s+(artık|hemen|biraz|daha|şurada|burada)\b", re.I), r"\1"),
]


def load_terms_rules(terms_path: Path | None = None) -> tuple[list, list]:
    en_pre = list(BUILTIN_EN_PRE_REPLACEMENTS)
    tr_post = list(BUILTIN_TR_POST_REPLACEMENTS)
    if terms_path is None:
        from paths import APP_DIR
        terms_path = APP_DIR / "data" / "terms.json"
    if terms_path.exists():
        try:
            data = json.loads(terms_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                custom_en = data.get("en_pre", {})
                if isinstance(custom_en, dict):
                    for k, v in custom_en.items():
                        en_pre.insert(0, (re.compile(rf"\b{re.escape(k)}\b", re.I), lambda m, t=v: _case_preserving_replace(m, t)))
                custom_tr = data.get("tr_post", {})
                if isinstance(custom_tr, dict):
                    for k, v in custom_tr.items():
                        tr_post.insert(0, (re.compile(rf"\b{re.escape(k)}\b", re.I), lambda m, t=v: _case_preserving_replace(m, t)))
        except (OSError, json.JSONDecodeError):
            pass
    return en_pre, tr_post


def preprocess_source_text(text: str, en_pre: list | None = None) -> str:
    rules = en_pre if en_pre is not None else BUILTIN_EN_PRE_REPLACEMENTS
    for pattern, repl in rules:
        text = pattern.sub(repl, text)
    return text


def postprocess_turkish_text(text: str, tr_post: list | None = None) -> str:
    rules = tr_post if tr_post is not None else BUILTIN_TR_POST_REPLACEMENTS
    for pattern, repl in rules:
        text = pattern.sub(repl, text)
    return text


def load_glossary(path: Path | None, target_lang: str = "tr") -> dict[str, str]:
    glossary = menu_terms(target_lang, "renpy")
    if path and path.exists():
        custom = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(custom, dict):
            raise ValueError("glossary.json bir JSON nesnesi olmalı.")
        glossary.update({str(key): str(value) for key, value in custom.items()})
    return glossary


def translate_with_transformers(
    missing: list[str],
    cache: dict[str, str],
    cache_path: Path,
    model_dir: Path,
    selected_model: str,
    log: LogFn = print,
    progress: ProgressFn | None = None,
    target_lang: str = "tr",
    source_lang: str = "en",
):
    # Model yükleme ve parti çevirisi ortak motordan: CTranslate2 (yeni indirmeler) ya da PyTorch (eski kurulumlar)
    from engine_common import TranslationEngine

    engine = TranslationEngine(model_dir, selected_model.casefold(), log=log, source_lang=source_lang,
                               target_lang=target_lang)
    engine.load_model()
    tokenizer = engine._tokenizer
    device = engine._device
    max_batch_size, token_budget = engine._max_batch, engine._token_budget

    en_pre, tr_post = load_terms_rules()
    masked = []
    lengths = []
    for source in missing:
        lead, inner, trail = extract_outer_tags(source)
        if inner and re.search(r"[^\W\d_]", inner):
            cleaned_inner = preprocess_source_text(inner, en_pre)
            prepared, values = mask_text(cleaned_inner)
        else:
            cleaned_inner = inner
            prepared, values = mask_text(inner)
        masked.append((source, prepared, values, lead, trail, cleaned_inner))
        lengths.append(len(tokenizer.encode(prepared, add_special_tokens=True)))
    order = sorted(range(len(masked)), key=lengths.__getitem__)

    def run_batch(values: list[str], beams: int = 2):
        return engine._run_batch(values, beams) if values else []

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    batches = []
    current = []
    current_max = 0
    for index in order:
        candidate_max = max(current_max, lengths[index])
        candidate_size = len(current) + 1
        if current and (
            candidate_size > max_batch_size
            or candidate_max * candidate_size > token_budget
        ):
            batches.append(current)
            current = []
            current_max = 0
        current.append(index)
        current_max = max(current_max, lengths[index])
    if current:
        batches.append(current)

    pending = collections.deque(batches)
    done = 0
    batch_number = 0
    last_flush = time.monotonic()
    while pending:
        indexes = pending.popleft()
        longest = max(lengths[index] for index in indexes)
        batch_beams = 1 if longest > 160 else 2
        log(
            f"Parti işleniyor: {done}/{len(order)} "
            f"(boyut {len(indexes)}, azami {longest} token)"
        )
        try:
            results = run_batch(
                [masked[index][1] for index in indexes],
                beams=batch_beams,
            )
        except RuntimeError as error:
            out_of_memory = "out of memory" in str(error).lower()
            if device == "cuda" and out_of_memory:
                if engine.backend == "torch":
                    import torch
                    torch.cuda.empty_cache()
                if len(indexes) > 1:
                    middle = len(indexes) // 2
                    pending.appendleft(indexes[middle:])
                    pending.appendleft(indexes[:middle])
                    log(
                        "GPU belleği doldu; parti otomatik olarak ikiye bölündü "
                        f"({len(indexes)} → {middle}+{len(indexes)-middle})."
                    )
                    continue
                log("Tek uzun metin düşük bellek modunda yeniden deneniyor.")
                results = run_batch([masked[indexes[0]][1]], beams=1)
            else:
                raise
        for index, result in zip(indexes, results):
            source, _, tokens, lead, trail, cleaned_inner = masked[index]
            restored = unmask_text(result, tokens)
            if restored is None:
                parts = PROTECTED.split(cleaned_inner)
                plain = [
                    part for part in parts
                    if part and not PROTECTED.fullmatch(part)
                ]
                if plain:
                    translated_plain = iter(run_batch(plain))
                    restored = "".join(
                        part
                        if PROTECTED.fullmatch(part)
                        else next(translated_plain)
                        for part in parts
                        if part
                    )
                else:
                    restored = cleaned_inner
            if restored is not None:
                if target_lang == "tr":
                    restored = postprocess_turkish_text(restored, tr_post)
                restored = f"{lead}{restored}{trail}"
            if not protected_content_valid(source, restored):
                parts = PROTECTED.split(source)
                plain = [
                    part for part in parts
                    if part and not PROTECTED.fullmatch(part)
                ]
                if plain:
                    translated_plain = iter(run_batch(plain, beams=1))
                    restored = "".join(
                        part
                        if PROTECTED.fullmatch(part)
                        else next(translated_plain)
                        for part in parts
                        if part
                    )
                else:
                    restored = source
            if not protected_content_valid(source, restored):
                restored = source
            if target_lang == "tr":         # tablo Türkçedir
                for old, new in STAGE_DIRECTIONS.items():
                    restored = restored.replace(old, new)
            if source and not restored:
                restored = source
            cache[source] = restored
        done += len(indexes)
        batch_number += 1
        if not pending or time.monotonic() - last_flush >= CACHE_FLUSH_INTERVAL:
            _write_cache_file(cache, cache_path)
            last_flush = time.monotonic()
        if progress:
            try:
                progress(done, len(order))
            except BaseException:
                _write_cache_file(cache, cache_path)  # iptalde ilerleme kaybolmasın
                raise
        log(
            f"Çevrildi: {done}/{len(order)} "
            f"(parti {batch_number}, boyut {len(indexes)}, azami {longest} token)"
        )
    engine.unload_model()


def translate_templates(
    tl_dir: Path,
    model_dir: Path,
    cache_path: Path,
    glossary_path: Path | None = None,
    log: LogFn = print,
    progress: ProgressFn | None = None,
    model_kind: str = "opus",
    ollama_model: str = "translategemma:4b",
    ollama_host: str = "http://127.0.0.1:11434",
    failed_out: set[str] | None = None,
    extra_instruction: str = "",
    target_lang: str = "tr",
    source_lang: str = "en",
    source_of: Callable[[list[str]], str] | None = None,
):
    """source_of: oyunun satırlarından kaynak dili bulan işlev (verilirse source_lang yerine kullanılır)."""
    cache = {}
    if cache_path.exists():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            swallowed.note("Kayıtlı çevirileri okuma", cache_path.name)
            cache = {}
    cache = cache if isinstance(cache, dict) else {}
    from project_store import approved_lines
    approved = approved_lines(cache_path, cache)         # Editör'de onaylanan satır sözlük ve kurallardan önce gelir
    glossary = load_glossary(glossary_path, target_lang)
    # Bellekte kaynak dilde kalmış, bozuk ya da hiç sorulmadan aynen bırakılmış ("Kitchen") satırlar yeniden çevrilir
    stale = unchanged.outdated(cache, cache, cache_path, target_lang, model_kind, keep=glossary)
    entries, unparsed = collect_empty_entries(tl_dir, cache, stale)
    failed: set[str] = failed_out if failed_out is not None else set()
    if unparsed:
        raise RuntimeError(f"{len(unparsed)} boş hedef ayrıştırılamadı.")
    if not entries:
        log("Yeni çevrilecek boş satır yok.")
        return 0

    stale &= {source for _, _, source in entries}
    for src in stale:
        del cache[src]
    if stale:
        log(f"Önbellekteki {len(stale)} bozuk ya da çevrilmemiş satır yeniden çevrilecek")
    cache.update(glossary)
    if target_lang == "tr":     # sahne yönergeleri tablosu Türkçedir
        cache.update(STAGE_DIRECTIONS)

    # Diyalog sırası korunur: aynı partide ardışık konuşmalar birlikte gider (model bağlamı görür)
    unique = list(dict.fromkeys(source for _, _, source in entries))
    # Tek sözcüklük satır ad mı ("Elena") sözcük mü ("Kitchen"): büyük modeller ayırt eder, küçükler adı da çevirir
    judge = unchanged.Judge(cache, target_lang, unique) if model_kind.casefold() in unchanged.SMALL_MODELS else None
    for source in unique:
        if not PROTECTED.sub("", source).strip():
            cache[source] = source
        elif interjection_only(source):     # "Oh...", "Hmm", "*Smnch*": modele gitmez, eski (yanlış) çeviri de ezilir
            cache[source] = localize_interjection(source, target_lang)
        elif not re.search(r"[^\W\d_]", source):
            cache[source] = source
        elif (judge and source not in cache and re.fullmatch(r"[A-Z][A-Za-zÀ-ž'’-]{1,24}", source)
              and judge.level(source) != unchanged.ORDINARY):
            cache[source] = source
    cache.update(approved)
    missing = [source for source in unique if source not in cache]
    log(
        f"Çeviri satırı: {len(entries)} | Benzersiz: {len(unique)} | "
        f"Model bekleyen: {len(missing)}"
    )
    if source_of:
        source_lang = source_of([*cache, *unique])
    missing = translation_plan.prepare(missing, unique, cache, cache_path, log)

    if missing:
        selected_model = model_kind.casefold()
        if selected_model == "gemini":
            api_key = gemini_translate.load_gemini_api_key()
            if not api_key:
                raise RuntimeError(
                    "Gemini API Anahtarı bulunamadı! Lütfen gemini_api_key.txt dosyasına geçerli bir anahtar kaydedin."
                )
            gemini_translate.translate_with_gemini(
                missing=missing,
                cache=cache,
                cache_path=cache_path,
                api_key=api_key,
                log=log,
                progress=progress,
                failed_out=failed,
                extra_instruction=extra_instruction,
                target_lang=target_lang,
                source_lang=source_lang,
            )
        elif selected_model in cloud_providers.TRANSLATE_IDS:
            from providers import translate_with_cloud

            translate_with_cloud(
                selected_model, missing, cache, cache_path, log=log, progress=progress,
                game_engine="Ren'Py Visual Novel", failed_out=failed, extra_instruction=extra_instruction,
                target_lang=target_lang, source_lang=source_lang,
            )
        elif selected_model in ("ollama", "local"):
            from engine_common import TranslationCache, make_llm_engine

            engine = make_llm_engine(selected_model, ollama_model, ollama_host, TranslationCache(cache_path, cache),
                                     PROTECTED, log, target_lang, source_lang)
            cache.update(engine.translate_batch(missing, progress=progress, failed_out=failed))
        else:
            translate_with_transformers(
                missing=missing,
                cache=cache,
                cache_path=cache_path,
                model_dir=model_dir,
                selected_model=selected_model,
                log=log,
                progress=progress,
                target_lang=target_lang,
                source_lang=source_lang,
            )

        unchanged.remember(missing, cache, cache_path, failed)

    by_file = {}
    for path, index, source in entries:
        by_file.setdefault(path, []).append((index, source))
    written = 0
    for path, file_entries in by_file.items():
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        for index, source in file_entries:
            raw = lines[index]
            ending = "\r\n" if raw.endswith("\r\n") else "\n" if raw.endswith("\n") else ""
            body = raw[: -len(ending)] if ending else raw
            if body.rstrip().endswith(PENDING_MARK.strip()):
                body = body.rstrip()[: -len(PENDING_MARK.strip())].rstrip()
            target = last_literal_match(body)
            if not target:
                continue
            # Deneme çevirisinde sıra gelmeyen ya da çevrilemeyen satır: oyunda boş görünmesin diye kaynağı yazılır,
            # sonraki çeviri bulsun diye işaretlenir (collect_empty_entries bekleyen sayar). İşaretsiz yazılan satır
            # dolu göründüğü için bir daha hiç denenmiyordu.
            done = source in cache and source not in failed
            value, mark = (cache[source], "") if done else (source, PENDING_MARK)
            lines[index] = (
                body[: target.start()]
                + encode_literal(value)
                + body[target.end() :]
                + mark
                + ending
            )
            written += 1
        atomic_write_text(path, "".join(lines))
    log(f"Dosyalara yazıldı: {written} satır")
    return written


def enable_turkish(info: GameInfo, force: bool, log: LogFn = print, fallback_font: Path | None = None):
    """Çeviriyi oyunun varsayılan dili yapar (ad tarihsel: info.language hangi dilse o)."""
    from languages import NO_FONT_FALLBACK, SUPPORTED_LANGUAGES, code_for_renpy_name
    language = info.language
    code = code_for_renpy_name(language)
    native = SUPPORTED_LANGUAGES[code].name_native
    support = info.support_file
    if not force:
        support.unlink(missing_ok=True)
        return
    # Başka bir dilin desteği kalırsa iki dil birbirini ezer; çeviri klasörleri silinmez
    for other in info.game_dir.glob("zz_*_autoload.rpy*"):
        if other.stem != support.stem and _is_support_script(other.name):
            other.unlink(missing_ok=True)

    # Hedef dilin karakterleri eksik olan fontları tespit et
    bad_font_names = []
    try:
        fonts = scan_game_fonts(info)
        for f in fonts:
            if f.get("missing_chars"):
                fname = Path(f["path"]).name
                if fname not in bad_font_names:
                    bad_font_names.append(fname)
    except Exception:
        swallowed.note("Oyun fontlarını tarama")

    dejavu_src = info.root / "renpy" / "common" / "DejaVuSans.ttf"
    dejavu_bold_src = info.root / "renpy" / "common" / "DejaVuSans-Bold.ttf"
    tl_turkish = info.tl_dir
    if code in NO_FONT_FALLBACK and not (fallback_font and Path(fallback_font).exists()):
        if bad_font_names:   # DejaVu bu yazıyı içermez: yanlış fonta geçmek metni bozar
            log(f"Uyarı: oyunun fontları {native} karakterlerini içermiyor; bu dil için font elle eklenmeli.")
        bad_font_names = []
    elif fallback_font and Path(fallback_font).exists() and bad_font_names:
        dejavu_src = dejavu_bold_src = Path(fallback_font)
    if tl_turkish.exists() and dejavu_src.exists():
        for bad_name in bad_font_names:
            target = tl_turkish / bad_name
            if not target.exists():
                try:
                    src = dejavu_bold_src if "bold" in bad_name.lower() and dejavu_bold_src.exists() else dejavu_src
                    shutil.copy2(src, target)
                    log(f"Font otomatik yamandı: {bad_name} -> DejaVuSans")
                except OSError as error:
                    log(f"Font kopyalanamadı: {bad_name}: {error}")

    font_block = ""
    regular = Path(fallback_font).name if fallback_font and code in NO_FONT_FALLBACK else "DejaVuSans.ttf"
    if regular != "DejaVuSans.ttf" and bad_font_names:   # Ren'Py yazı tipini oyun klasöründe arar
        shutil.copy2(fallback_font, info.game_dir / regular)
    bold = regular if regular != "DejaVuSans.ttf" else "DejaVuSans-Bold.ttf"
    if bad_font_names:
        bad_fonts_repr = repr(bad_font_names)
        font_block = (
            "\n"
            f"translate {language} python:\n"
            f"    gui.text_font = \"{regular}\"\n"
            f"    gui.name_text_font = \"{regular}\"\n"
            f"    gui.interface_text_font = \"{regular}\"\n"
            f"    gui.button_text_font = \"{regular}\"\n"
            f"    gui.choice_button_text_font = \"{regular}\"\n"
            "\n"
            "init 1503 python:\n"
            f"    for _orig in {bad_fonts_repr}:\n"
            f"        config.font_replacement_map[_orig, False, False] = (\"{regular}\", False, False)\n"
            f"        config.font_replacement_map[_orig, True, False] = (\"{bold}\", False, False)\n"
            f"        config.font_replacement_map[_orig, False, True] = (\"{regular}\", False, True)\n"
            f"        config.font_replacement_map[_orig, True, True] = (\"{bold}\", False, True)\n"
        )

    script = (
        "# Capri tarafından oluşturuldu.\n"
        "init 1499 python:\n"
        "    config.default_language = \"Turkish\"\n"
        "\n"
        "init 1501 python:\n"
        "    # Oyuncu Capri'nin dil düğmesiyle başka bir dil seçmediyse oyun hep çeviri dilinde açılır; oyunun\n"
        "    # kendi dil seçim ekranı bunu ezemez (eskiden yalnızca ilk açılışta bir kez ayarlanıyordu).\n"
        "    def _capri_start_in_turkish():\n"
        "        if persistent._capri_language in (None, \"Turkish\") and preferences.language != \"Turkish\":\n"
        "            renpy.change_language(\"Turkish\", force=True)\n"
        "    if _capri_start_in_turkish not in config.start_interact_callbacks:\n"
        "        config.start_interact_callbacks.append(_capri_start_in_turkish)\n"
        "    try:\n"
        "        if isinstance(available_langs, dict):\n"
        "            available_langs[\"Turkish\"] = [\"tr\", \"Türkçe\"]\n"
        "    except Exception:\n"
        "        pass\n"
        "\n"
        "screen capri_language_switcher():\n"
        "    if renpy.get_screen(\"preferences\"):\n"
        "        frame:\n"
        "            xalign 0.98\n"
        "            yalign 0.98\n"
        "            hbox:\n"
        "                spacing 12\n"
        "                textbutton \"English\" action [SetField(persistent, \"_capri_language\", \"__source__\"), "
        "Language(__SOURCE_LANGUAGE__)]\n"
        "                textbutton \"Türkçe\" action [SetField(persistent, \"_capri_language\", \"Turkish\"), "
        "Language(\"Turkish\")]\n"
        "\n"
        "init 999 python:\n"
        "    if \"capri_language_switcher\" not in config.overlay_screens:\n"
        "        config.overlay_screens.append(\"capri_language_switcher\")\n"
        "\n"
    )
    # Akrabalık adları tablosu yalnızca Türkçe için
    names_block = (
        "init 1502 python:\n"
        "    _capri_orig_names = {}\n"
        "    _capri_char_map = {\n"
        "        'Mom': 'Anne', 'mom': 'anne', 'Dad': 'Baba', 'dad': 'baba',\n"
        "        'Sister': 'Kardeşim', 'sister': 'kardeşim', 'Brother': 'Kardeşim', 'brother': 'kardeşim',\n"
        "        'Stepmom': 'Üvey Anne', 'stepmom': 'üvey anne', 'Stepdad': 'Üvey Baba', 'stepdad': 'üvey baba',\n"
        "        'Stepsister': 'Üvey Kardeş', 'stepsister': 'üvey kardeş', 'Stepbrother': 'Üvey Kardeş', 'stepbrother': 'üvey kardeş',\n"
        "        'Aunt': 'Teyze', 'aunt': 'teyze', 'Uncle': 'Amca', 'uncle': 'amca',\n"
        "        'Cousin': 'Kuzen', 'cousin': 'kuzen', 'Grandma': 'Büyükanne', 'grandma': 'büyükanne',\n"
        "        'Grandpa': 'Büyükbaba', 'grandpa': 'büyükbaba', 'Landlady': 'Ev Sahibi', 'landlady': 'ev sahibi',\n"
        "        'Landlord': 'Ev Sahibi', 'landlord': 'ev sahibi', 'Maid': 'Hizmetçi', 'maid': 'hizmetçi',\n"
        "        'Boss': 'Patron', 'boss': 'patron', 'Tenant': 'Kiracı', 'tenant': 'kiracı',\n"
        "        'Friend': 'Arkadaş', 'friend': 'arkadaş'\n"
        "    }\n"
        "    def _capri_fix_characters():\n"
        "        try:\n"
        "            is_tr = (getattr(renpy.game.preferences, 'language', None) == 'Turkish')\n"
        "            for var_name in dir(store):\n"
        "                if var_name.startswith('_'):\n"
        "                    continue\n"
        "                ch = getattr(store, var_name, None)\n"
        "                if ch is not None and hasattr(ch, 'name') and isinstance(getattr(ch, 'name', None), str):\n"
        "                    cname = ch.name\n"
        "                    if is_tr and cname in _capri_char_map:\n"
        "                        if var_name not in _capri_orig_names:\n"
        "                            _capri_orig_names[var_name] = cname\n"
        "                        ch.name = _capri_char_map[cname]\n"
        "                    elif not is_tr and var_name in _capri_orig_names:\n"
        "                        ch.name = _capri_orig_names[var_name]\n"
        "        except Exception:\n"
        "            pass\n"
        "    if _capri_fix_characters not in config.start_interact_callbacks:\n"
        "        config.start_interact_callbacks.append(_capri_fix_characters)\n"
    )
    script = script.replace('"Turkish"', f'"{language}"').replace('"tr", "Türkçe"', f'"{code}", "{native}"') \
        .replace('"Türkçe"', f'"{native}"')
    # "English" düğmesi: oyunun hazır İngilizcesi varsa ona (ör. Rusça yazılmış oyunlar), yoksa orijinal dile döner
    english = None if code == "en" else english_language_name(info.game_dir)
    script = script.replace("__SOURCE_LANGUAGE__", f'"{english}"' if english else "None")
    if code == "tr":
        script += names_block
    # Latin alfabeli dillerde (Türkçe dahil) orijinal motor gibi yalnızca tl/<dil>/ içine aynı adla DejaVu konur:
    # Ren'Py onu sadece o dil seçiliyken kullanır, oyunun diğer fontları ve görünümü bozulmaz. Arayüzün tamamını
    # yeni fonta zorlayan blok yalnızca Çince/Japonca/Korece'de gerekir (oyunun fontunda o alfabe hiç yoktur).
    if code in NO_FONT_FALLBACK:
        script += font_block
    atomic_write_text(support, script)
    log(f"{native} varsayılan dil olarak etkinleştirildi.")


def repair_safe_issues(tl_dir: Path, log: LogFn = print) -> int:
    repaired = 0
    for path in tl_dir.rglob("*.rpy"):
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        changed = False
        for index, line in enumerate(lines):
            if line.lstrip().startswith("renptr_source "):
                indentation = line[: len(line) - len(line.lstrip())]
                rest = line.lstrip()[len("renptr_source "):]
                lines[index] = indentation + "new " + rest
                changed = True
                repaired += 1
                line = lines[index]
            if line.lstrip().startswith(("#", "old ")):
                continue
            ending = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
            body = line[: -len(ending)] if ending else line
            match = last_literal_match(body)
            if not match:
                continue
            source = find_source_before(lines, index)
            if source is None:
                continue
            target = decode_literal(match.group(1))
            sanitized = re.sub(r"}X(?=\{|\n)", "}", target)
            if sanitized != target:
                target = sanitized
                lines[index] = (
                    body[: match.start()]
                    + encode_literal(target)
                    + body[match.end():]
                    + ending
                )
                body = lines[index].rstrip("\r\n")
                match = last_literal_match(body)
                changed = True
                repaired += 1
            source_tokens = collections.Counter(PROTECTED.findall(source))
            target_tokens = collections.Counter(PROTECTED.findall(target))
            safe_identity = not re.search(r"[A-Za-zÀ-ž]", source)
            unsafe_tokens = (
                source_tokens != target_tokens
                or re.search(r"XPH\d", target, flags=re.IGNORECASE)
            )
            if (
                (source and not target)
                or (safe_identity and source_tokens != target_tokens)
                or unsafe_tokens
            ):
                lines[index] = (
                    body[: match.start()]
                    + encode_literal(source)
                    + body[match.end() :]
                    + ending
                )
                changed = True
                repaired += 1
        if changed:
            atomic_write_text(path, "".join(lines))
    if repaired:
        log(f"Güvenli QA onarımı: {repaired} satır")
    return repaired


def qa_translation(tl_dir: Path) -> dict[str, int]:
    token_errors = 0
    empty_errors = 0
    artifacts = 0
    checked = 0
    for path in tl_dir.rglob("*.rpy"):
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            lines = handle.readlines()
        for index, line in enumerate(lines):
            if line.lstrip().startswith(("#", "old ")):
                continue
            match = last_literal_match(line.rstrip("\r\n"))
            if not match:
                continue
            source = find_source_before(lines, index)
            if source is None:
                continue
            target = decode_literal(match.group(1))
            checked += 1
            if collections.Counter(PROTECTED.findall(source)) != collections.Counter(
                PROTECTED.findall(target)
            ):
                token_errors += 1
            if source and not target:
                empty_errors += 1
            if "XPH" in target or re.search(r"}X(?=\{|\n)", target):
                artifacts += 1
    return {
        "checked": checked,
        "token_errors": token_errors,
        "empty_errors": empty_errors,
        "artifacts": artifacts,
    }


def cache_file_for(root: Path, app_data: Path) -> Path:
    identity = hashlib.sha1(str(root).lower().encode("utf-8")).hexdigest()[:12]
    return app_data / "cache" / f"{identity}.json"


def scan_game_fonts(info: GameInfo) -> list[dict]:
    """Oyun fontlarını tarayarak Türkçe karakter desteğini kontrol eder."""
    font_dirs = []
    gui_dir = info.game_dir / "gui"
    if gui_dir.exists():
        font_dirs.append(gui_dir)
    font_dirs.append(info.game_dir)
    font_dirs.append(info.root)

    from languages import LANGUAGE_CHARS, code_for_renpy_name
    chars = LANGUAGE_CHARS.get(code_for_renpy_name(info.language))
    results: list[dict] = []
    seen: set[Path] = set()
    for directory in font_dirs:
        for path in directory.rglob("*"):
            if path.suffix.lower() in (".ttf", ".otf", ".woff") and path.is_file():
                resolved = path.resolve()
                if resolved not in seen:
                    seen.add(resolved)
                    try:
                        from engine_common import FontChecker
                        results.append(FontChecker.check_turkish_support(path, chars))
                    except Exception:
                        swallowed.note("Font denetimi", path)
    return results

