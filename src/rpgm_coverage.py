"""RPG Maker MV / MZ kapsam denetimi: oyunda kaynak dilde kalan cümleler, nerede kaldıklarıyla.

Çevirinin okuduğu yerlerden bağımsız olarak oyunun bütün metin taşıyabilen yerleri taranır: veri dosyalarındaki her
dizgi (olay komutları kod koduna, diğer alanlar adına göre gruplanır), plugins.js parametreleri ve eklenti
dosyalarındaki JavaScript dizgileri. Yorumlar (108/408), notlar ve teknik alanlar sayılmaz.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Iterator, List, Optional, Tuple

import rpgm_scripts as rs
import text_discovery as td
import rpgm_plugin_meta
from engine_rpgmaker import PROTECTED_RPGM, _plugin_lines, plugins_file

_SKIP_KEYS = {"note", "meta", "@note", "formula", "script", "eval", "code", "image", "faceName", "characterName",
              "battlerName", "battleback1Name", "battleback2Name", "parallaxName", "title1Name", "title2Name", "name@"}
# Yorumlar, seçenek dallarının editör etiketleri ve MZ eklenti komutunun editörde görünen özeti (657): oyun göstermez
_COMMENTS = {108, 408, 402, 403, 657}
_EDITOR_ONLY = {"MapInfos.json", "Animations.json", "Tilesets.json"}   # yalnızca editörde görünen adlar


def _shown(cat, plugin: str, name: str, spec, value: Any) -> List[str]:
    """Eklenti değerinin içindeki dizgiler. Eklentinin seçenek / kimlik / sayı olarak bildirdiği ve kodda anahtar olan
    değerler metin değildir."""
    out: List[str] = []

    def visit(_key, leaf, leaf_spec):
        if isinstance(leaf, str) and leaf.strip() not in cat.blocked and not (leaf_spec and (
                leaf.strip() in leaf_spec.options or leaf_spec.base in rpgm_plugin_meta.NON_TEXT_TYPES)):
            out.append(leaf)
        return leaf
    cat.walk(plugin, spec, name, value, visit)
    return out


def _walk(node: Any, label: str, cat) -> Iterator[Tuple[str, str]]:
    if isinstance(node, dict):
        code = node.get("code")
        if isinstance(code, int) and isinstance(node.get("parameters"), list):
            script = rs.script_param(code, node["parameters"])
            if script is not None:                        # betik: yalnızca içindeki dizge sabitleri
                for value in _js_literals(node["parameters"][script]):
                    yield f"{label} · betik", value
            elif code == 357 and len(node["parameters"]) > 3 and isinstance(node["parameters"][3], dict):
                plugin, command = map(str, node["parameters"][:2])
                for arg, value in node["parameters"][3].items():
                    for text in _shown(cat, plugin, str(arg), cat.arg(plugin, command, str(arg)), value):
                        yield f"{label} · {plugin}", text
            elif code not in _COMMENTS:
                for value in _strings(node["parameters"]):
                    yield f"{label} · komut {code}", value
            return
        for key, value in node.items():
            if key in _SKIP_KEYS or (key == "name" and label.startswith("Map")):     # olay adları: editör etiketi
                continue
            if isinstance(value, str):
                yield f"{label} · {key}", value
            else:
                yield from _walk(value, label, cat)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item, label, cat)


def _strings(node: Any) -> Iterator[str]:
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _strings(item)
    elif isinstance(node, dict):
        for item in node.values():
            yield from _strings(item)


def _js_literals(source: str) -> Iterator[str]:
    for m in rs._TOKEN.finditer(source):
        tok = m.group(0)
        if tok[:1] in "'\"" and not tok.startswith(("//", "/*")):
            yield rs.js_unquote(tok)


def found_strings(data_dir: Path) -> List[Tuple[str, str]]:
    data_dir = Path(data_dir)
    out: List[Tuple[str, str]] = []
    cat = rpgm_plugin_meta.catalog(data_dir)
    for path in sorted(data_dir.glob("*.json")):
        if path.name in _EDITOR_ONLY:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        out += list(_walk(data, path.name, cat))
    plugins = plugins_file(data_dir)
    if plugins.is_file():
        _lines, entries = _plugin_lines(plugins.read_text(encoding="utf-8-sig", errors="replace"))
        for _index, plugin in entries:
            if plugin.get("status", True):
                name = str(plugin.get("name", ""))
                for param, value in plugin["parameters"].items():
                    out += [(f"js/plugins.js · {name}", text)
                            for text in _shown(cat, name, str(param), cat.param(name, str(param)), value)]
    for path in rs.enabled_plugins(data_dir):
        try:
            source = path.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        # Oyuncunun görebileceği dizgiler: anahtar / dizin / karşılaştırma değerleri (kod) sayılmaz
        out += [(f"js/plugins/{path.name}", s.text) for s in rs.scan(source).sites]
    return out


def coverage(data_dir: Path, lang: Optional[str] = None, ignore: Optional[Callable[[str], bool]] = None):
    """(kaynak dilde kalan benzersiz cümle, [Leftover]) — text_discovery.coverage ile aynı biçim."""
    return td.coverage(found_strings(data_dir), lang or td.DEFAULT_LANG, PROTECTED_RPGM, ignore=ignore)
