"""
Capri — ekran çevirisinin oyun profilleri
=========================================
Bir oyunda ayarlanan alanlar (izlenen ve yok sayılan) ile çevirinin yeri saklanır; oyun bir daha açıldığında kısayol
aynı alanlarla başlar. Profil programın dosya adı ve pencere başlığıyla bulunur; alanlar pencereye orandır.
Ayarlarda `ocr_profiles` listesi olarak durur, en son kullanılan başta.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from ocr import clean_area
from screen_watch import MAX_AREAS, MAX_IGNORED

MAX_PROFILES = 40
# Birçok oyunun ortak kullandığı program adları: yalnız ada bakıp başka oyunun profili seçilmesin
SHARED_PROGRAMS = {"", "game.exe", "nw.exe", "rpg_rt.exe", "electron.exe", "java.exe", "javaw.exe", "python.exe", "pythonw.exe",
                   "chrome.exe", "msedge.exe", "firefox.exe", "opera.exe", "brave.exe", "retroarch.exe", "dolphin.exe",
                   "pcsx2-qt.exe", "rpcs3.exe", "ryujinx.exe", "ppssppwindows64.exe", "duckstation-qt-x64-releaseltcg.exe",
                   "hd-player.exe", "dnplayer.exe", "vlc.exe", "obs64.exe", "applicationframehost.exe"}


def _loose(title: str) -> str:
    """Sayıları (FPS, sürüm) önemsemeyen başlık."""
    return re.sub(r"\d+", "#", (title or "").strip().casefold())


def _areas(value: Any, limit: int) -> List[List[float]]:
    found = [clean_area(a) for a in value] if isinstance(value, list) else []
    return [[round(v, 5) for v in a] for a in found if a][:limit]


def clean(profiles: Any) -> List[Dict[str, Any]]:
    """Elle bozulmuş ya da eski biçimli kayıtlar atılır."""
    out = []
    for p in profiles if isinstance(profiles, list) else []:
        areas = _areas(p.get("areas"), MAX_AREAS) if isinstance(p, dict) else []
        if areas:
            out.append({"exe": str(p.get("exe") or "").lower(), "title": str(p.get("title") or "")[:200], "areas": areas,
                        "ignored": _areas(p.get("ignored"), MAX_IGNORED),
                        "place": "over" if p.get("place") == "over" else "below"})
    return out[:MAX_PROFILES]


def migrate(settings: Dict[str, Any]) -> bool:
    """Eski sürümün tek pencerelik kaydını (`ocr_window_area`) profile çevirir."""
    area = settings.pop("ocr_window_area", None)
    settings["ocr_profiles"] = clean(settings.get("ocr_profiles"))
    if area and settings.get("ocr_window_title"):
        remember(settings, "", settings["ocr_window_title"], [area], [], settings.get("ocr_place") or "below")
    return area is not None


def find(profiles: List[Dict[str, Any]], exe: str, title: str) -> Optional[Dict[str, Any]]:
    """Önce aynı program ve başlık; yoksa yalnızca program (başlığı değişen oyun), ortak program adlarında hiç."""
    exe, title = (exe or "").lower(), _loose(title)
    if title:
        for p in profiles:
            if _loose(p["title"]) == title and (p["exe"] == exe or not p["exe"] or not exe):
                return p
    if exe in SHARED_PROGRAMS:
        return None
    same = [p for p in profiles if p["exe"] == exe]
    return same[0] if len(same) == 1 else None


def remember(settings: Dict[str, Any], exe: str, title: str, areas: List[Any], ignored: List[Any], place: str) -> None:
    profiles = clean(settings.get("ocr_profiles"))
    old = find(profiles, exe, title)
    fresh = clean([{"exe": exe, "title": title, "areas": list(areas), "ignored": list(ignored), "place": place}])
    settings["ocr_profiles"] = (fresh + [p for p in profiles if p is not old])[:MAX_PROFILES]


def forget(settings: Dict[str, Any], exe: str, title: str) -> bool:
    kept = [p for p in settings.get("ocr_profiles") or [] if (p["exe"], p["title"]) != (exe, title)]
    changed = len(kept) != len(settings.get("ocr_profiles") or [])
    settings["ocr_profiles"] = kept
    return changed
