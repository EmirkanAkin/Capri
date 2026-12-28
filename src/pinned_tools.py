"""
Capri — GitHub'dan indirilen yardımcı araçların sabit sürümleri
===============================================================
repak ve retoc (Unreal), BepInEx ve XUnity.AutoTranslator (Unity) ilk gerektiğinde, kullanıcı onaylayınca indirilir.
"En yeni sürüm" değil burada yazan sürüm iner; dosya boyutu ve SHA-256 özeti tutmazsa kurulmaz. Böylece bozuk ya da
değiştirilmiş bir sürüm Capri'ye kendiliğinden ulaşmaz ve her kullanıcıda aynı, denenmiş araç çalışır.

Yeni sürüme geçerken: dosyayı indir, bir oyunda dene, adresi, boyutu ve özeti birlikte değiştir.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict

import download

LogFn = Callable[[str], None]


@dataclass(frozen=True)
class Tool:
    label: str
    version: str
    url: str
    size: int
    sha256: str

    @property
    def filename(self) -> str:
        return self.url.rsplit("/", 1)[-1]


def _github(label: str, repo: str, tag: str, name: str, size: int, sha256: str) -> Tool:
    return Tool(label, tag, f"https://github.com/{repo}/releases/download/{tag}/{name}", size, sha256)


REPAK = _github("repak", "trumank/repak", "v0.2.3", "repak_cli-x86_64-pc-windows-msvc.zip", 2_022_374,
                "6720d602144d75df477a99d5bedb6ea780997546afc335901d4937cafeaa73fa")
RETOC = _github("retoc", "trumank/retoc", "v0.1.5", "retoc_cli-x86_64-pc-windows-msvc.zip", 2_854_438,
                "cc036b06ad3bdcf7003690b00d82719980c374e48a95bf0654f9959148d263aa")

_BEPINEX, _XUNITY = "BepInEx/BepInEx", "bbepis/XUnity.AutoTranslator"
# (çalışma zamanı, mimari) → paket
BEPINEX: Dict[tuple, Tool] = {
    ("mono", "x64"): _github("BepInEx", _BEPINEX, "v5.4.23.6", "BepInEx_win_x64_5.4.23.6.zip", 642_076,
                             "6c57a714a892efb4e9e1fef63d608a3391f30ec984031c465404e4ee381a0755"),
    ("mono", "x86"): _github("BepInEx", _BEPINEX, "v5.4.23.6", "BepInEx_win_x86_5.4.23.6.zip", 641_457,
                             "a4024dafaca5d3784097e34b3c2921415030c0b461e52f30053ed8914be9622d"),
    ("il2cpp", "x64"): _github("BepInEx", _BEPINEX, "v6.0.0-pre.2", "BepInEx-Unity.IL2CPP-win-x64-6.0.0-pre.2.zip",
                               34_146_254, "616ec7eb06cf11b2a0000e8fcef04d1b12bb58e84a2e0bdac9523234fc193ceb"),
    ("il2cpp", "x86"): _github("BepInEx", _BEPINEX, "v6.0.0-pre.2", "BepInEx-Unity.IL2CPP-win-x86-6.0.0-pre.2.zip",
                               31_250_185, "cfef3a1e946dac5db8b9de4de1a922f47584dd775da32863f36762fbaad80f19"),
}
XUNITY: Dict[str, Tool] = {
    "mono": _github("XUnity.AutoTranslator", _XUNITY, "v5.6.4", "XUnity.AutoTranslator-BepInEx-5.6.4.zip", 760_364,
                    "95e242dc842f09ef1fda87c2d3092fcae5e79141c030f32b7a1fb570065865d7"),
    "il2cpp": _github("XUnity.AutoTranslator", _XUNITY, "v5.6.4", "XUnity.AutoTranslator-BepInEx-IL2CPP-5.6.4.zip",
                      764_228, "0f3419c7c68bb0aa664bb594efeae15ad7c557e912f9d079f59d184282e7af6d"),
}


def fetch(tool: Tool, folder: Path, log: LogFn = print) -> Path:
    """Aracın paketi: folder'da doğrulanmış bir kopya varsa o, yoksa indirilip doğrulanır."""
    target = Path(folder) / tool.filename
    if not download.verified(target, tool.sha256, tool.size):
        log(f"{tool.label} {tool.version} indiriliyor…")
        download.fetch(tool.url, target, tool.sha256, tool.size, label=tool.label)
    return target
