"""
Capri — Hazır menü sözlüğü
==========================
Her oyunda geçen menü sözcüklerinin Türkçe karşılıkları ("Save" → "Kaydet"). Bütün motorlar buradan alır; sözlük
Türkçe olduğu için yalnızca Türkçe hedefte kullanılır (menu_terms), başka dilde boştur.
"""
from __future__ import annotations

from typing import Dict, Iterable, Mapping

COMMON: Dict[str, str] = {
    "Save": "Kaydet", "Load": "Yükle", "Settings": "Ayarlar", "Preferences": "Tercihler", "Gallery": "Galeri",
    "Replay": "Tekrar Oynat", "History": "Geçmiş", "Skip": "Atla", "Auto": "Otomatik", "Continue": "Devam Et",
    "Start": "Başla", "Main Menu": "Ana Menü", "Quit": "Çıkış", "Yes": "Evet", "No": "Hayır", "Return": "Geri Dön",
    "Back": "Geri", "About": "Hakkında", "Help": "Yardım", "Language": "Dil", "Tasks": "Görevler", "Task": "Görev",
    "Quest": "Görev", "Quests": "Görevler", "Objectives": "Hedefler", "Objective": "Hedef",
    "Notifications": "Bildirimler", "Notification": "Bildirim", "Messages": "Mesajlar", "Message": "Mesaj",
    "Contacts": "Kişiler", "Contact": "Kişi", "Inventory": "Envanter", "Map": "Harita", "Journal": "Günlük",
    "Hints": "İpuçları", "Hint": "İpucu", "Money": "Para", "Stats": "İstatistikler", "Status": "Durum",
    "Relationship": "İlişki", "Reputation": "İtibar", "Location": "Konum", "Morning": "Sabah",
    "Afternoon": "Öğleden sonra", "Evening": "Akşam", "Night": "Gece", "Day": "Gün", "Delete": "Sil",
    "Confirm": "Onayla", "Cancel": "İptal", "Close": "Kapat", "Next": "Sonraki", "Previous": "Önceki",
    "New Game": "Yeni Oyun", "Quick Save": "Hızlı Kaydet", "Quick Load": "Hızlı Yükle", "Fullscreen": "Tam Ekran",
    "Window": "Pencere", "Display": "Görüntü", "Music Volume": "Müzik Seviyesi",
    "Sound Volume": "Ses Efekti Seviyesi", "Voice Volume": "Konuşma Seviyesi", "Text Speed": "Metin Hızı",
    "Mute All": "Tümünü Sustur", "Phone": "Telefon", "OK": "Tamam",
}

# Motora özel ekler: aynı sözcüğün karşılığı motorda farklıysa buradaki geçerlidir
EXTRA: Dict[str, Dict[str, str]] = {
    "renpy": {
        "Select your Language": "Dilini Seç", "Landlady": "Ev Sahibi", "Landlord": "Ev Sahibi", "Tenant": "Kiracı",
        "Waiter": "Garson", "Dancer": "Dansçı", "⬆": "⬆", "⬇": "⬇", "←": "←", "→": "→", "<": "<", ">": ">",
    },
    "unity": {
        "Load Game": "Oyunu Yükle", "Save Game": "Oyunu Kaydet", "Options": "Seçenekler", "Credits": "Emeği Geçenler",
        "Exit": "Çıkış", "Exit to Main Menu": "Ana Menüye Çık", "Exit to Desktop": "Masaüstüne Çık", "Resume": "Devam Et",
        "Pause": "Duraklat", "Audio": "Ses", "Video": "Görüntü", "Graphics": "Grafikler", "Controls": "Kontroller",
        "English": "İngilizce", "Turkish": "Türkçe", "Music": "Müzik", "Sound": "Ses Efektleri", "SFX": "Ses Efektleri",
        "Voice": "Seslendirme", "Master Volume": "Genel Ses", "Windowed": "Pencereli", "Resolution": "Çözünürlük",
        "Next": "İleri", "Apply": "Uygula", "Empty": "Boş", "Log": "Kayıt", "Shop": "Mağaza", "Warning": "Uyarı",
        "Error": "Hata",
    },
    "unreal": {
        "Load Game": "Oyunu Yükle", "Save Game": "Oyunu Kaydet", "Options": "Seçenekler", "Audio": "Ses",
        "Video": "Görüntü", "Graphics": "Grafikler", "Display": "Ekran", "Controls": "Kontroller", "Gameplay": "Oynanış",
        "Accessibility": "Erişilebilirlik", "Subtitles": "Altyazılar", "Master Volume": "Ana Ses",
        "Music Volume": "Müzik Sesi", "SFX Volume": "Efekt Sesi", "Voice Volume": "Seslendirme", "Windowed": "Pencereli",
        "Borderless": "Çerçevesiz Pencereli", "Resolution": "Çözünürlük", "V-Sync": "Dikey Eşitleme (V-Sync)",
        "Frame Rate Limit": "Kare Hızı Sınırı", "Motion Blur": "Hareket Bulanıklığı", "Quality": "Kalite", "Low": "Düşük",
        "Medium": "Orta", "High": "Yüksek", "Epic": "Epik", "Cinematic": "Sinematik", "Ultra": "Ultra", "Apply": "Uygula",
        "Next": "İleri", "Exit Game": "Oyundan Çık", "Exit to Main Menu": "Ana Menüye Çık",
        "Exit to Desktop": "Masaüstüne Çık", "Restart": "Yeniden Başlat", "Resume": "Devam Et", "Pause": "Duraklat",
        "Accept": "Kabul Et", "Decline": "Reddet",
    },
}


def menu_terms(target_lang: str, engine: str = "") -> Dict[str, str]:
    """Hedef dil Türkçeyse hazır karşılıklar, değilse boş."""
    if not is_turkish(target_lang):
        return {}
    return {**COMMON, **EXTRA.get(engine, {})}


def is_turkish(lang: str) -> bool:
    return (lang or "").lower() in ("tr", "turkish", "türkçe")


def drop_turkish(cache: Dict[str, str], target_lang: str, more: Iterable[Mapping[str, str]] = ()) -> int:
    """Eski sürümler Türkçe karşılıkları başka hedef dilin belleğine de yazardı (Almanca çeviride "Kaydet"). Onları
    bellekten çıkarır, yeniden çevrilsinler. more: uygulamanın düzenlenebilen Türkçe sözlükleri. Çıkarılan sayısını verir."""
    if is_turkish(target_lang):
        return 0
    gone = 0
    for table in (COMMON, *EXTRA.values(), *more):
        for source, turkish in table.items():
            if turkish != source and cache.get(source) == turkish:
                del cache[source]
                gone += 1
    return gone
