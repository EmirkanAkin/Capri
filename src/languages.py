"""
Evrensel Çoklu Dil Desteği Modülü (Multi-Language Support)
=========================================================
Oyun çevirilerinde kaynak ve hedef dil tanımları, dil kodları,
doğal adlar ve yapay zeka sistem talimatı (prompt) oluşturucu.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class Language:
    code: str              # Standart ISO kodu (örn: 'tr', 'es', 'ru')
    name_en: str          # İngilizce adı (örn: 'Turkish')
    name_native: str      # Kendi dilindeki adı (örn: 'Türkçe')
    icon: str = ""        # Bayrak / simge


SUPPORTED_LANGUAGES: Dict[str, Language] = {
    "tr": Language(code="tr", name_en="Turkish", name_native="Türkçe", icon="🇹🇷"),
    "en": Language(code="en", name_en="English", name_native="English", icon="🇬🇧"),
    "es": Language(code="es", name_en="Spanish", name_native="Español", icon="🇪🇸"),
    "ru": Language(code="ru", name_en="Russian", name_native="Русский", icon="🇷🇺"),
    "de": Language(code="de", name_en="German", name_native="Deutsch", icon="🇩🇪"),
    "fr": Language(code="fr", name_en="French", name_native="Français", icon="🇫🇷"),
    "it": Language(code="it", name_en="Italian", name_native="Italiano", icon="🇮🇹"),
    "pt-BR": Language(code="pt-BR", name_en="Portuguese (Brazil)", name_native="Português (Brasil)", icon="🇧🇷"),
    "pt": Language(code="pt", name_en="Portuguese", name_native="Português", icon="🇵🇹"),
    "pl": Language(code="pl", name_en="Polish", name_native="Polski", icon="🇵🇱"),
    "ja": Language(code="ja", name_en="Japanese", name_native="日本語", icon="🇯🇵"),
    "zh-CN": Language(code="zh-CN", name_en="Simplified Chinese", name_native="简体中文", icon="🇨🇳"),
    "zh-TW": Language(code="zh-TW", name_en="Traditional Chinese", name_native="繁體中文", icon="🇹🇼"),
    "ko": Language(code="ko", name_en="Korean", name_native="한국어", icon="🇰🇷"),
    "ar": Language(code="ar", name_en="Arabic", name_native="العربية", icon="🇸🇦"),
    "uk": Language(code="uk", name_en="Ukrainian", name_native="Українська", icon="🇺🇦"),
    "nl": Language(code="nl", name_en="Dutch", name_native="Nederlands", icon="🇳🇱"),
}


# ── Harf dönüşümü ──────────────────────────────────────────────────────────────────────────
# Türkçe ve Azericede noktalı / noktasız i ayrı harftir: i ↔ İ, ı ↔ I (Python'un upper/lower'ı bunu bilmez).
_DOTTED_I = ("tr", "az")


def upper(text: str, lang: str = "en") -> str:
    if lang.split("-")[0] in _DOTTED_I:
        text = text.replace("i", "İ").replace("ı", "I")
    return text.upper()


def lower(text: str, lang: str = "en") -> str:
    if lang.split("-")[0] in _DOTTED_I:
        text = text.replace("I", "ı").replace("İ", "i")
    return text.lower()


_ONE_I = str.maketrans("Iİı", "iii")


def search_key(text: str) -> str:
    """Aramada karşılaştırılan hâl: büyük / küçük harf ve I / İ / ı / i ayrımı yok. Aranan metnin dili bilinmez;
    "indigo" da "ışık" da büyük harfle yazılmış hâlini bulur."""
    return unicodedata.normalize("NFC", text).translate(_ONE_I).casefold()


# ── Metnin dilini tanıma ───────────────────────────────────────────────────────────────────
_KANA, _HANGUL, _HAN = re.compile(r"[\u3040-\u30ff]"), re.compile(r"[\uac00-\ud7af]"), re.compile(r"[\u3400-\u9fff]")
_CYRILLIC, _ARABIC = re.compile(r"[\u0400-\u04ff]{2}"), re.compile(r"[\u0600-\u06ff]{2}")
_UKRAINIAN, _RUSSIAN = re.compile(r"[іїєґ]", re.I), re.compile(r"[ыэъё]", re.I)
_TRADITIONAL, _SIMPLIFIED = re.compile(r"[們說這還會個來對時麼嗎沒為過]"), re.compile(r"[们说这还会个来对时么吗没为过]")
# Latin alfabeli dillerin en sık sözcükleri. İki dilde birden olan sözcük ikisine de yarım sayılır.
_COMMON_WORDS = {code: frozenset(words.split()) for code, words in {
    "en": "the and you your is are was it that this what have not to of for with but my me we he she they do don't can "
          "will i'm it's be on at so just know all here there no yes how",
    "de": "der die das und ist nicht ich du sie wir ihr mit auf für ein eine einen aber auch noch was wie zu im den dem "
          "mir mich dich dir hier ja nein kann hast habe war sind bist wenn schon",
    "fr": "le la les des une est pas vous nous avec mais pour dans sur je tu il elle que qui ce c'est j'ai un et de du au "
          "mon ma ton ta oui non bien plus tout suis être comme",
    "es": "el la los las que de una un por para con del pero muy está estoy eres es no sí y en lo se me te mi tu su qué "
          "cómo bien aquí todo más hay ser",
    "it": "il lo la gli che di non sono per una un della questo quello anche molto è e ma come cosa mi ti si ho hai con "
          "del bene tutto più qui perché sei",
    "pt": "o os as que de não uma um por para com do da mas muito está estou você é eu isso então aqui vou sim meu minha "
          "se me no na ele ela bem tudo mais",
    "pl": "nie to się jest że na co jak ale tak czy już mi ci mnie ciebie w z do i jestem dla tylko tu może być był mam "
          "masz wszystko dobrze",
    "nl": "de het een en is niet ik je jij wij van dat die op met voor maar ook nog wat hoe zijn heb hebt ben hier ja nee "
          "kan mijn wel naar als er",
    "tr": "ve bir bu da de ne için ile mi mı çok daha ama gibi ben sen biz siz evet hayır var yok değil şey neden şimdi "
          "bana sana beni seni kadar sonra her hiç"}.items()}
_LATIN_WORD = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")
_TAG = re.compile(r"\{[^{}]*\}|\[[^\[\]]*\]|<[^<>]*>|\\[A-Za-z]+\[[^\]]*\]|%\w+")
IDENTIFY_SAMPLE = 3000


def identify(texts: Sequence[str], default: str = "en", skip: str = "") -> str:
    """Metinlerin dili: önce alfabe (Japonca, Korece, Çince, Rusça, Ukraynaca, Arapça), Latin alfabesinde en sık
    sözcükler. Emin olunamazsa default. skip: aranmayan dil (hedef dil: yarısı çevrilmiş oyunun kaynağı sanılmasın)."""
    lines = [t for t in texts if isinstance(t, str) and t.strip()]
    if not lines:
        return default
    sample = lines[::max(1, len(lines) // IDENTIFY_SAMPLE)][:IDENTIFY_SAMPLE]      # liste alfabetik olabilir: baştan sona
    found = _by_script(sample) or _by_words(sample, _base(skip))
    return found if found and found != skip else default


def _by_script(sample: Sequence[str]) -> str:
    def share(rx) -> float:
        return sum(1 for t in sample if rx.search(t)) / len(sample)
    if share(_KANA) > 0.2:
        return "ja"
    if share(_HANGUL) > 0.2:
        return "ko"
    if share(_HAN) > 0.3:
        return "zh-TW" if share(_TRADITIONAL) > share(_SIMPLIFIED) else "zh-CN"
    if share(_CYRILLIC) > 0.4:
        return "uk" if share(_UKRAINIAN) > share(_RUSSIAN) else "ru"
    return "ar" if share(_ARABIC) > 0.4 else ""


def _by_words(sample: Sequence[str], skip: str) -> str:
    counts: Dict[str, int] = {}
    total = 0
    for text in sample:
        for word in _LATIN_WORD.findall(_TAG.sub(" ", text.replace("\u2019", "'")).lower()):
            counts[word] = counts.get(word, 0) + 1
            total += 1
    scores = {code: 0.0 for code in _COMMON_WORDS if code != skip}
    for word, n in counts.items():
        owners = [code for code in scores if word in _COMMON_WORDS[code]]
        for code in owners:
            scores[code] += n / len(owners)
    (best, high), (_next, second) = sorted(scores.items(), key=lambda kv: -kv[1])[:2]
    return best if high >= 5 and high >= 0.08 * total and high >= 1.4 * second else ""


def spoken(setting: str, texts: Sequence[str], target_lang: str = "", default: str = "en") -> str:
    """Modele bildirilecek kaynak dil. Ayar "Otomatik" ya da hazır gelen İngilizce ise metinlerden tanınır. Başka bir dil
    elle seçildiyse o geçerlidir; yalnızca Latin alfabeli bir dil seçiliyken oyun başka alfabedeyse metne uyulur.
    default: tanınamazsa (ör. motorun kendi dosyasında yazan dil)."""
    found = identify(texts, "", target_lang)
    if (setting or "auto") in ("auto", "en"):
        if not found and _base(target_lang) == "en" and identify(texts, "") == "en":
            return "en"              # oyun zaten İngilizce: motorun varsayılan dili (ör. KAG'de Japonca) sanılmasın
        return found or default or "en"
    return found if found in NON_LATIN and setting not in NON_LATIN else setting


NON_LATIN = frozenset(("ja", "ko", "zh", "zh-CN", "zh-TW", "ru", "uk", "ar"))


# ── Oyunun dil seçim listesi ───────────────────────────────────────────────────────────────
# Dillerin kendi dillerindeki adları → dil kodu: dil seçim listesinde her dil kendi adıyla yazılır ("Español", "日本語")
LANGUAGE_NAMES = {
    "English": "en", "日本語": "ja", "简体中文": "zh-CN", "繁體中文": "zh-TW", "中文": "zh", "한국어": "ko",
    "Español": "es", "Français": "fr", "Deutsch": "de", "Italiano": "it", "Português": "pt",
    "Português (Brasil)": "pt-BR", "Русский": "ru", "Polski": "pl", "Türkçe": "tr", "Українська": "uk",
    "Tiếng Việt": "vi", "ไทย": "th", "Bahasa Indonesia": "id", "Nederlands": "nl", "Čeština": "cs", "Magyar": "hu",
    "Svenska": "sv", "Suomi": "fi", "Dansk": "da", "Norsk": "no", "العربية": "ar", "Ελληνικά": "el", "Română": "ro",
    "Български": "bg", "Filipino": "fil", "Bahasa Melayu": "ms"}
# Aynı dillerin İngilizce adları: birçok motorun dil menüsü bunları kullanır (Naninovel: "English", "Japanese")
_ENGLISH_NAMES = {
    "japanese": "ja", "chinese": "zh", "simplified chinese": "zh-CN", "traditional chinese": "zh-TW",
    "korean": "ko", "spanish": "es", "french": "fr", "german": "de", "italian": "it", "portuguese": "pt",
    "brazilian portuguese": "pt-BR", "russian": "ru", "polish": "pl", "turkish": "tr", "ukrainian": "uk",
    "vietnamese": "vi", "thai": "th", "indonesian": "id", "dutch": "nl", "czech": "cs", "hungarian": "hu",
    "swedish": "sv", "finnish": "fi", "danish": "da", "norwegian": "no", "arabic": "ar", "greek": "el",
    "romanian": "ro", "bulgarian": "bg", "malay": "ms"}
_NATIVE_NAMES = {name.casefold(): code for name, code in LANGUAGE_NAMES.items()}
_NAME_OF = {code: name for name, code in LANGUAGE_NAMES.items()}


def _base(code: str) -> str:
    return (code or "").split("-")[0].split("_")[0].lower()


def language_code(text: str) -> Optional[str]:
    """Tek başına bir dil adıysa ("English", "日本語", "JAPANESE") dil kodu, değilse None."""
    key = text.strip().casefold() if isinstance(text, str) else ""
    return _NATIVE_NAMES.get(key) or _ENGLISH_NAMES.get(key)


def language_names(texts, source_lang: str, target_lang: str) -> Dict[str, str]:
    """Dil seçim listesindeki adların sabit karşılıkları; bunlar modele gönderilmez.
    Oyunda tek başına duran en az iki farklı dilin adı varsa bu bir dil listesidir; tek bir "English" (ör. ders adı)
    liste sayılmaz ve normal çevrilir. Capri kaynak dilin metninin yerine hedef dili yazdığı için listede kaynak dilin
    seçeneği artık çeviriyi açar: adı hedef dilin kendi adı olur ("English" → "Türkçe", "ENGLISH" → "TÜRKÇE").
    Liste hedef dili zaten içeriyorsa ("Türkçe" ya da "Turkish") kaynak dilin adı değişmez. Diğer dillerin kendi adları ("日本語", "Español")
    olduğu gibi kalır; İngilizce adları ("Japanese") arayüzün geri kalanı gibi normal çevrilir.
    Yeni bir dil ekleyen motorlar (Ren'Py) bu işlevi kullanmaz: orada kaynak dilin seçeneği kaynak dili açar."""
    found = {t: code for t in texts if isinstance(t, str) for code in [language_code(t)] if code}
    codes = {_base(code) for code in found.values()}
    if len(codes) < 2:
        return {}
    language = SUPPORTED_LANGUAGES.get(target_lang)
    target_name = language.name_native if language else _NAME_OF.get(target_lang) or _NAME_OF.get(_base(target_lang))
    source = _base(source_lang)
    source = "en" if source in ("", "auto") else source
    # Oyun hedef dili zaten sunuyor mu ("Türkçe" ya da "Turkish")? Öyleyse kaynak dilin adı değişmez: menüde iki
    # "Türkçe" seçeneği olmaz, oyunun kendi Türkçe seçeneği de çevirisiyle ("Turkish" → "Türkçe") görünür
    has_target = _base(target_lang) in codes
    result: Dict[str, str] = {}
    for text, code in found.items():
        name = text.strip()
        if _base(code) == source and target_name and not has_target:
            new = upper(target_name, target_lang) if name.isupper() else \
                lower(target_name, target_lang) if name.islower() else target_name
            result[text] = text[:len(text) - len(text.lstrip())] + new + text[len(text.rstrip()):]
        elif name.casefold() in _NATIVE_NAMES:
            result[text] = text
    return result


def normalize_language_code(input_str: str) -> str:
    """Metin veya isimden standart dil kodunu bulur."""
    cleaned = input_str.strip().lower()
    for code, lang in SUPPORTED_LANGUAGES.items():
        if (
            cleaned == code.lower()
            or cleaned == lang.name_en.lower()
            or cleaned == lang.name_native.lower()
        ):
            return code
    return "tr"


def get_language(code_or_name: str) -> Language:
    """Belirtilen koda ait Language nesnesini döndürür."""
    code = normalize_language_code(code_or_name)
    return SUPPORTED_LANGUAGES.get(code, SUPPORTED_LANGUAGES["tr"])


def get_all_target_languages() -> List[Tuple[str, str]]:
    """Arayüz açılır menüsü için liste döndürür: [('Türkçe (tr)', 'tr'), ...]"""
    res = []
    for code, lang in SUPPORTED_LANGUAGES.items():
        label = f"{lang.name_native} ({lang.name_en})"
        res.append((label, code))
    return res


def get_all_source_languages() -> List[Tuple[str, str]]:
    """Arayüz kaynak dili için liste döndürür."""
    res = [("Otomatik Algıla (Auto)", "auto")]
    for code, lang in SUPPORTED_LANGUAGES.items():
        label = f"{lang.name_native} ({lang.name_en})"
        res.append((label, code))
    return res


def build_system_instruction(
    target_lang_code: str = "tr",
    source_lang_code: str = "en",
    game_engine: str = "visual novel",
) -> str:
    """
    Yapay zeka (Gemini / Ollama) için seçilen kaynak ve hedef dile
    göre kusursuz sistem talimatı oluşturur.
    """
    target = get_language(target_lang_code)
    source = get_language(source_lang_code) if source_lang_code != "auto" else None
    src_name = source.name_en if source else "source language"

    if target.code == "tr":
        return (
            f"Sen profesyonel bir video oyunu ve görsel roman ({game_engine}) çevirmenisin; metinleri Türkçeye çevirirsin.\n"
            f"Görevin: Verilen numaralı JSON nesnesindeki her metni Türkçeye çevirmek. Metinler çoğunlukla {src_name}; "
            "başka dilde (ör. Japonca) metin de olabilir, hepsini Türkçeye çevir.\n"
            "Kurallar:\n"
            "1. Tamamen doğal, akıcı günlük konuşma dili kullan; deyimleri Türkçe karşılıklarıyla ver, kelimesi "
            "kelimesine çevirme.\n"
            "2. Çıktı yalnızca Türkçe olmalı: kaynak dildeki kelimeleri çevirmeden bırakma, başka bir dilde ya da "
            "alfabede (İngilizce, Japonca, Kiril…) yazma. Yalnızca özel adlar, marka adları ve -san, -kun, -chan gibi "
            "hitap ekleri olduğu gibi kalır.\n"
            "3. Türkçe yazım kurallarına uy: uydurma ya da bozuk kelime yazma, harfleri karıştırma; özel adlara gelen "
            "ekleri kesme işaretiyle ayır (Emma'nın). Konuşma dilini de standart yazımla yaz ('oluyo', 'bi'', "
            "'napıyosun' değil 'oluyor', 'bir', 'ne yapıyorsun'); kaynakta karakter özellikle şiveli konuşmuyorsa "
            "ağız taklidi yapma.\n"
            "4. Sansür yapma, yetişkin/argo ifadeleri sahnenin doğallığına uygun çevir.\n"
            "5. Bir metin birden çok satır olabilir (\\n): satırlar tek bir mesajdır ve cümleler satırlara bölünmüş "
            "olabilir; metni bütün olarak, anlamı bozmadan çevir. Satır sayısını yaklaşık koru, satır sonlarının yerini "
            "Türkçe cümleye göre seç.\n"
            "6. Satır başındaki 'Ad:' biçimindeki konuşmacı etiketlerinde özel adları koru, unvan ve rol adlarını çevir "
            "(Shop assistant: → Mağaza görevlisi:).\n"
            "7. Ses yansımalarını ve inlemeleri Türkçe okunuşa uyarla ya da olduğu gibi bırak.\n"
            "8. Oyun etiketlerini ({i}, {b}, {color=...}, [NAME], {0}, [mc], \\C[2], %1 vb.) ve değişkenlerini harfi "
            "harfine koru.\n"
            "9. Her numaranın yanıtı yalnızca o numaranın çevirisi olmalı: metinleri birleştirme, bölme, atlama; cümle "
            "sonraki numarada sürse bile her numarayı kendi içinde çevir.\n"
            '10. YALNIZCA aynı numaralarla geçerli bir JSON nesnesi döndür: {"1": "çeviri", "2": "çeviri"}'
        )
    else:
        return (
            f"You are a professional video game and visual novel ({game_engine}) translator into {target.name_en}.\n"
            f"Your task: Translate every text of the given numbered JSON object to natural, fluent {target.name_en} "
            f"({target.name_native}). The texts are mostly {src_name}; texts in another language (e.g. Japanese) may "
            f"also appear, translate them all into {target.name_en}.\n"
            "Rules:\n"
            f"1. Use natural, conversational, fluent {target.name_en}. Adapt idioms accurately to colloquial speech.\n"
            f"2. Output only {target.name_en}: do not leave source-language words untranslated and never write in "
            "another language or script; only proper names, brand names and honorifics (-san, -kun) stay as they are.\n"
            "3. Never censor: translate adult/mature content, slang, and profanity faithfully to fit character personalities.\n"
            "4. A text may span several lines (\\n): the lines are one message and sentences may be split across "
            "them; translate the text as a whole, keep roughly the same number of lines and place the breaks where they "
            f"fit the {target.name_en} sentence.\n"
            "5. Strictly preserve all game tags, codes, formatters, and variables ({i}, {b}, {0}, [NAME], <color=...>, [mc], \\C[2], %1, etc.) verbatim.\n"
            "6. The answer for a number must be the translation of that number only: never merge, split or skip texts, "
            "even when a sentence continues in the next number.\n"
            '7. Return ONLY a valid JSON object with the same numbers: {"1": "translation", "2": "translation"}'
        )


# Font uyumu için her dilin ayırt edici karakterleri
LANGUAGE_CHARS: Dict[str, str] = {
    "en": "", "tr": "çğıİöşüÇĞÖŞÜ", "de": "äöüßÄÖÜ", "es": "áéíñóúü¿¡", "fr": "àâçéèêëîïôùûœ", "it": "àèéìòù",
    "pt": "ãáâçéêíóõú", "pt-BR": "ãáâçéêíóõú", "pl": "ąćęłńóśźżŁŚŻ", "nl": "ëéï",
    "ru": "абвгдеёжзийклмнопрстуфхцчшщъыьэюя", "uk": "абвгґдеєжзиіїйклмнопрстуфхцчшщьюя",
    "ar": "ابتثجحخدذرزسشصضطظعغفقكلمنهوي", "ja": "あいうアイウ日本語", "ko": "한국어가나다", "zh-CN": "简体中文的是", "zh-TW": "繁體中文的是",
}
# DejaVu bu yazı sistemlerini içermez; Ren'Py'de otomatik font yaması uygulanamaz
NO_FONT_FALLBACK = ("ja", "ko", "zh-CN", "zh-TW")


def renpy_language_name(code: str) -> str:
    """Ren'Py dil klasörü adı: tl/<ad>. Yalnızca harf: 'Simplified Chinese' → 'SimplifiedChinese'."""
    language = SUPPORTED_LANGUAGES.get(code) or SUPPORTED_LANGUAGES["tr"]
    return "".join(ch for ch in language.name_en if ch.isalnum())


def code_for_renpy_name(name: str) -> str:
    for code in SUPPORTED_LANGUAGES:
        if renpy_language_name(code) == name:
            return code
    return "tr"
