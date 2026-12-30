"""
Capri — Oyunu tanıma ve dosyalarına bakma
========================================
Klasördeki oyunun motoru, kök klasörü ve adı; hızlı satır tahmini; güncelleme damgası; dosya seçerek çeviri için
oyunun metin dosyaları. Hiçbiri oyuna yazmaz.
"""
from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import processes
import swallowed
from characters import renpy_script_texts
from engine_catalog import IN_PLACE_ENGINES, KAG_ENGINES
from project_store import read_json


def _detect_here(p: Path) -> Tuple[Optional[str], Any]:
    """Tek bir klasörde motor tespiti (alt klasörlere inmez)."""
    try:
        if (p / "game").is_dir() or any(p.glob("*.rpy")) or any(p.glob("*.rpa")):
            from engine_renpy import analyze_game
            return "renpy", analyze_game(str(p), log=lambda s: None)
    except Exception:
        swallowed.note("Oyunu tanıma: Ren'Py", p.name)
    try:
        from engine_unity import detect_unity_game
        info = detect_unity_game(str(p))
        if info:
            return "unity", info
    except Exception:
        swallowed.note("Oyunu tanıma: Unity", p.name)
    try:
        from engine_unreal import detect_unreal_game
        info = detect_unreal_game(str(p))
        if info:
            return "unreal", info
    except Exception:
        swallowed.note("Oyunu tanıma: Unreal", p.name)
    try:
        from engine_kag import detect_kag_game
        info = detect_kag_game(p)
        if info:
            return info.dialect, info
    except Exception:
        swallowed.note("Oyunu tanıma: KiriKiri / Tyrano", p.name)
    try:
        from engine_godot import detect_godot
        info = detect_godot(p)
        if info:
            return "godot", info
    except Exception:
        swallowed.note("Oyunu tanıma: Godot", p.name)
    try:
        from engine_wolf import detect_wolf
        info = detect_wolf(p)
        if info:
            return "wolf", info
    except Exception:
        swallowed.note("Oyunu tanıma: WOLF RPG", p.name)
    try:
        from engine_rpgm2k import detect_rpgm2k
        info = detect_rpgm2k(p)
        if info:
            return "rpgm2k", info
    except Exception:
        swallowed.note("Oyunu tanıma: RPG Maker 2000 / 2003", p.name)
    try:
        from engine_rpgmaker import detect_rpgmaker_game
        return "rpgmaker", detect_rpgmaker_game(str(p))
    except ValueError:        # RPG Maker oyunu değil
        pass
    except Exception:
        swallowed.note("Oyunu tanıma: RPG Maker", p.name)
    return None, None


def detect_any_game_type(path_str: str) -> Tuple[Optional[str], Any]:
    """
    Seçilen klasördeki oyun motorunu tespit eder. Klasörün kendisinde oyun
    yoksa (ör. indirme sarmalayıcısı) bir alt seviyedeki klasörlere bakar.
    """
    if not path_str:
        return None, None
    p = Path(path_str)
    if not p.is_dir():
        return None, None
    found = _detect_here(p)
    if found[0]:
        return found

    def children_of(folder: Path) -> List[Path]:
        try:
            items = [c for c in folder.iterdir() if c.is_dir() and not c.name.startswith((".", "_"))]
        except OSError:
            return []
        # Çalıştırılabilir dosya içeren alt klasörler önce denenir
        return sorted(items, key=lambda c: (not any(c.glob("*.exe")), c.name.lower()))[:12]

    # 1. kat: her alt klasör. 2. kat: yalnızca sarmalayıcıya benzeyen (en fazla 4 alt klasörlü) klasörlerin içi —
    # ör. "Oyun_v1.1.3_Windows\Oyun v1.1.3 Windows\PC\Oyun.exe". Tarama büyük klasörlerde yavaşlamaz.
    frontier = [p]
    for level in range(2):
        deeper: List[Path] = []
        for folder in frontier:
            children = children_of(folder)
            if level > 0 and len(children) > 4:
                continue
            for child in children:
                found = _detect_here(child)
                if found[0]:
                    return found
                deeper.append(child)
        frontier = deeper
    return None, None


def game_root_of(game_type: str, info: Any, fallback: Path) -> Path:
    root = getattr(info, "root", None)
    return Path(root) if root else fallback


def parse_glossary_file(path: Path) -> List[List[str]]:
    import csv
    from patch_safety import csv_text
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".csv":
        rows = [[csv_text(cell) for cell in r] for r in csv.reader(text.splitlines()) if len(r) >= 2]
        if rows and rows[0][0].strip().lower() in ("kaynak", "source", "en", "english"):
            rows = rows[1:]
        return [[a.strip(), b.strip()] for a, b, *_ in rows if a.strip() and b.strip()]
    data = json.loads(text)
    items = data.items() if isinstance(data, dict) else (tuple(x[:2]) for x in data if isinstance(x, (list, tuple)) and len(x) >= 2)
    return [[str(a), str(b)] for a, b in items if not str(a).startswith("_") and str(a).strip() and str(b).strip()]


MEMORY_LIMIT = 20_000
_UI_TEXT = re.compile(r"[A-Za-z][A-Za-z'&\- ]*")


def is_ui_text(source: str) -> bool:
    """Oyunlar arası paylaşılabilecek kısa arayüz metni mi? ("Save", "Load Game", "Start Day")
    Cümle, noktalama, etiket ve değişken içerenler bağlama göre değişebileceğinden paylaşılmaz."""
    text = source.strip()
    return (text == source and 2 <= len(text) <= 24 and len(text.split()) <= 3
            and bool(_UI_TEXT.fullmatch(text)) and text[0].isupper())


def quick_line_count(game: Dict[str, Any]) -> Optional[int]:
    """Tarama önerileri için satır tahmini (salt okunur). Unity'de açık metin tabloları, Utage ve I2 okunur;
    Unreal'da yalnızca açık .locres dosyaları (paketli olanlar dış araç gerektirir, analizde sayılır)."""
    root = Path(game["path"])
    quiet = lambda s: None   # noqa: E731
    if game["engine"] == "renpy":
        game_dir = root / "game" if (root / "game").is_dir() else root
        return estimate_renpy_text(game_dir).get("unique") or None
    if game["engine"] == "rpgmaker":
        from engine_rpgmaker import detect_rpgmaker_game, extract_texts_mv_mz
        info = detect_rpgmaker_game(root)
        if info.engine_type in ("mv", "mz"):
            return len({t.original for t in extract_texts_mv_mz(info.data_dir, log=quiet)}) or None
    if game["engine"] == "unity":
        from engine_unity import detect_unity_game, extract_texts_unity
        info = detect_unity_game(root)
        if info is not None:
            return len({t.original for t in extract_texts_unity(info, log=quiet) if t.original.strip()}) or None
    if game["engine"] == "unreal":
        from engine_unreal import detect_unreal_game, extract_texts_unreal
        info = detect_unreal_game(root)
        if info is not None and info.locres_files:
            return len({t.original for t in extract_texts_unreal(info, log=quiet) if t.original.strip()}) or None
    if game["engine"] in KAG_ENGINES:
        from engine_kag import detect_kag_game, extract_texts
        info = detect_kag_game(root)
        if info is not None and not info.encrypted:
            return len({t.original for t in extract_texts(info, log=quiet)}) or None
    if game["engine"] == "godot":
        import engine_godot
        info = engine_godot.detect_godot(root)
        if info is not None and not info.encrypted:
            return len({t.original for t in engine_godot.extract_texts(info, log=quiet)}) or None
    if game["engine"] == "wolf":
        import engine_wolf
        info = engine_wolf.detect_wolf(root)
        if info is not None and not info.archived:
            return len({t.original for t in engine_wolf.extract_texts(info, log=quiet)}) or None
    if game["engine"] == "rpgm2k":
        import engine_rpgm2k
        info = engine_rpgm2k.detect_rpgm2k(root)
        if info is not None:
            return len({t.original for t in engine_rpgm2k.extract_texts(info, log=quiet)}) or None
    return None


def readable_folder_name(root: Path) -> str:
    """Klasör adından oyun adı: game/ gibi genel adlarda üst klasör; 'Oyun.Adi.3' → 'Oyun Adi 3'."""
    root = Path(root)
    name = root.parent.name if root.name.lower() in ("game", "games", "data", "bin") and root.parent.name else root.name
    return re.sub(r"[._]+", " ", name).strip() if " " not in name else name


def game_title_of(game_type: str, info: Any, root: Path) -> str:
    if game_type == "unity" and getattr(info, "game_title", ""):
        return info.game_title
    if game_type == "rpgm2k":
        from engine_rpgm2k import game_title
        return game_title(info) or readable_folder_name(root)
    if game_type == "rpgmaker":
        try:
            system = json.loads((info.data_dir / "System.json").read_text(encoding="utf-8-sig"))
            if system.get("gameTitle"):
                return str(system["gameTitle"])
        except FileNotFoundError:        # bu sürümde o dosya yok
            pass
        except Exception:
            swallowed.note("Oyun adı (System.json)", readable_folder_name(root))
        try:  # XP / VX / VX Ace: System.r*data* (Ruby Marshal)
            import rgss_marshal
            from engine_rpgmaker import RGSS_EXT
            path = info.data_dir / f"System{RGSS_EXT.get(info.engine_type, '.rvdata2')}"
            title = rgss_marshal.loads(path.read_bytes()).get("@game_title")
            if title is not None and title.text.strip():
                return title.text.strip()
        except FileNotFoundError:        # bu sürümde o dosya yok
            pass
        except Exception:
            swallowed.note("Oyun adı (System.r*data*)", readable_folder_name(root))
        try:  # şifreli arşivli oyunlar: Game.ini → Title=
            raw = (Path(root) / "Game.ini").read_bytes()
            for enc in ("utf-8", "cp932", "cp1252"):
                try:
                    text = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            title = re.search(r"^\s*Title\s*=\s*(.+?)\s*$", text, re.MULTILINE)
            if title:
                return title.group(1)
        except FileNotFoundError:        # bu sürümde o dosya yok
            pass
        except Exception:
            swallowed.note("Oyun adı (Game.ini)", readable_folder_name(root))
    return readable_folder_name(root)


RENPY_SAY = re.compile(r'''^[ \t]*(?:[A-Za-z_]\w*[ \t]+)?"((?:[^"\\\n]|\\.)+)"''', re.MULTILINE)
RPYC_BYTES_PER_LINE = 150      # yalnızca derlenmiş betik varsa kaba ölçek


# tl dosyasındaki çeviri satırları: `e "..."`, `"..."`, `new "..."` — `old "..."` ve `# ...` (orijinal) hariç
RENPY_TL_SOURCE = re.compile(r'''^[ \t]*(?!old[ \t])(?:[A-Za-z_]\w*[ \t]+)?"((?:[^"\\\n]|\\.)+)"''', re.MULTILINE)
_MEDIA_FILE = re.compile(r"\.(?:ogg|mp3|wav|opus|flac|png|jpe?g|webp|webm|avi|mp4|ttf|otf)$", re.IGNORECASE)


def _is_renpy_text(value: str) -> bool:
    """Diyalog mu? Herhangi bir alfabede (Rusça, Japonca…) en az iki harf; dosya yolu değil."""
    return bool(re.search(r"[^\W\d_]{2}", value)) and not _MEDIA_FILE.search(value.strip())


def _renpy_english_lines(game_dir: Path) -> set:
    """Oyunun hazır İngilizce çevirisi (tl/english, açık ya da RPA içinde) varsa onun diyalog + arayüz metinleri."""
    from engine_renpy import language_reference
    lines: set = set()
    with language_reference(game_dir, "english", log=lambda _message: None) as folder:
        if folder is None:
            return lines
        for path in folder.rglob("*.rpy"):
            try:
                text = path.read_text(encoding="utf-8-sig", errors="ignore")
            except OSError:
                continue
            lines.update(m.group(1) for m in RENPY_TL_SOURCE.finditer(text) if _is_renpy_text(m.group(1)))
    return lines


def estimate_renpy_text(game_dir: Path, target: str = "tr") -> Dict[str, Any]:
    """Ren'Py'de kesin liste çeviri başlarken üretilir; analizde süre tahmini için diyalog sayısı kestirilir."""
    lines: set = set()
    for text in renpy_script_texts(game_dir):
        lines.update(m.group(1) for m in RENPY_SAY.finditer(text) if _is_renpy_text(m.group(1)))
    english = _renpy_english_lines(game_dir) if target != "en" else None
    if english and len(english) >= len(lines) * 0.5:
        lines = english   # oyun başka dilde yazılmış, hazır İngilizcesi var: çeviri o metinlerden yapılır
    if lines:
        chars = sum(len(line) for line in lines)
        return {"unique": len(lines), "chars": chars, "words": sum(len(line.split()) for line in lines), "exact": False,
                "sample": list(itertools.islice(lines, 3000))}
    size = sum(p.stat().st_size for p in game_dir.rglob("*.rpyc") if "tl" not in {x.lower() for x in p.relative_to(game_dir).parts})
    approx = size // RPYC_BYTES_PER_LINE
    return {"unique": approx, "chars": approx * 45, "words": approx * 8, "exact": False} if approx else {}


def game_files_stamp(root: str | Path, engine: str) -> Optional[str]:
    """Oyunun ana veri dosyalarının (ad, boyut, değişme zamanı) parmak izi. Capri'nin kendi yazdığı çeviri klasörleri,
    yedekler ve Ren'Py'nin her açılışta yeniden yazdığı .rpyc dosyaları dahil edilmez."""
    root = Path(root)
    if engine == "unity":
        files = [f for d in root.glob("*_Data") for f in list(d.glob("*.assets")) + list(d.glob("data.unity3d"))]
    elif engine == "rpgmaker":
        files = [f for pattern in ("www/data/*.json", "data/*.json", "www/js/plugins.js", "js/plugins.js", "Data/*.rvdata2", "Data/*.rvdata", "Data/*.rxdata",
                                   "Game.rgss3a", "Game.rgss2a", "Game.rgssad") for f in root.glob(pattern)]
    elif engine == "renpy":
        files = [f for f in list(root.glob("game/**/*.rpa")) + list(root.glob("game/**/*.rpy"))
                 if "tl" not in f.relative_to(root / "game").parts[:1] and not f.name.lower().startswith(("zz_", "turkish_support"))]
    elif engine == "unreal":
        files = [f for ext in ("pak", "utoc", "ucas") for f in root.glob(f"**/Content/Paks/*.{ext}") if "~mods" not in f.parts]
    elif engine in KAG_ENGINES:
        from engine_kag import files_stamp_paths
        files = files_stamp_paths(root)
    elif engine == "godot":
        from engine_godot import files_stamp_paths
        files = files_stamp_paths(root)
    elif engine == "wolf":
        from engine_wolf import files_stamp_paths
        files = files_stamp_paths(root)
    elif engine == "rpgm2k":
        from engine_rpgm2k import files_stamp_paths
        files = files_stamp_paths(root)
    else:
        return None
    files = sorted({f for f in files if f.is_file() and "_capri_backups" not in f.parts})[:5000]
    if not files:
        return None
    digest = hashlib.sha1()
    for f in files:
        st = f.stat()
        digest.update(f"{f.relative_to(root).as_posix()}|{st.st_size}|{int(st.st_mtime)}\n".encode("utf-8"))
    return digest.hexdigest()


FILE_PICK_ENGINES = ("renpy", *IN_PLACE_ENGINES)   # "Dosya seç" ile kısmen çevrilebilen motorlar


def text_file(text: Any) -> str:
    """Metin biriminin geldiği dosya (motorlar alanı farklı adlandırıyor: file, path, file_path)."""
    for attr in ("file", "path", "file_path"):
        value = getattr(text, attr, None)
        if value:
            return str(value).replace("\\", "/")
    return ""


def file_lines(texts: Iterable[Any]) -> List[Dict[str, Any]]:
    """Dosya başına benzersiz satır sayısı (ada göre doğal sıra): {name, lines}."""
    lines: Dict[str, set] = {}
    for t in texts:
        if t.original.strip():
            lines.setdefault(text_file(t), set()).add(t.original)
    natural = lambda name: [int(x) if x.isdigit() else x.lower() for x in re.split(r"(\d+)", name)]
    return [{"name": name, "lines": len(lines[name])} for name in sorted(lines, key=natural) if name]


def _rel_name(path: Any, base: Path) -> str:
    """Dosyanın veri klasörüne göre göreli adı (dışındaysa yalnızca adı)."""
    path = Path(path)
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return path.name


def rpgm_files(texts: Iterable[Any], data_dir: Path) -> List[Dict[str, Any]]:
    """RPG Maker'ın çevrilecek metin içeren dosyaları: {name, lines (benzersiz satır), label (harita adı)}. Haritalar
    numara sırasıyla, ardından diğer dosyalar ada göre."""
    lines: Dict[str, set] = {}
    for t in texts:
        if t.original.strip():
            lines.setdefault(_rel_name(t.file_path, data_dir), set()).add(t.original)
    names: Dict[int, str] = {}
    infos = read_json(data_dir / "MapInfos.json", [])
    for item in infos if isinstance(infos, list) else []:
        if isinstance(item, dict) and isinstance(item.get("id"), int):
            names[item["id"]] = str(item.get("name") or "").strip()

    def label(name: str) -> str:
        m = re.fullmatch(r"Map(\d+)\.\w+", name)
        return names.get(int(m.group(1)), "") if m else ""

    def order(name: str):
        m = re.fullmatch(r"Map(\d+)\.\w+", name)
        return (0, int(m.group(1)), "") if m else (1, 0, name.lower())

    return [{"name": name, "lines": len(lines[name]), "label": label(name)} for name in sorted(lines, key=order)]


def _resolve_shortcut(path: str) -> Optional[str]:
    """Windows .lnk kısayolunun hedefini çözer. Yol komut metnine konmaz, ortam değişkeniyle verilir: kesme işareti ve
    Türkçe / Japonca harf içeren yollar da çalışır (WScript.Shell bunların bir kısmını bozar, Shell.Application bozmaz)."""
    script = ("[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false; $p = $env:CAPRI_LNK; "
              "$i = (New-Object -ComObject Shell.Application).NameSpace([IO.Path]::GetDirectoryName($p))"
              ".ParseName([IO.Path]::GetFileName($p)); [Console]::Out.Write($i.GetLink.Path)")
    try:
        out = processes.powershell(script, timeout=8, env={**os.environ, "CAPRI_LNK": str(Path(path).absolute())})
        return out.stdout.strip() or None
    except Exception:
        swallowed.note("Kısayolun hedefi")
        return None
