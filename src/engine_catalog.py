"""Oyun motorlarının ve çeviri modellerinin adları ve sınıfları (arayüz ve köprünün bütün parçaları kullanır)."""
import cloud_providers

ENGINE_LABELS = {
    "renpy": "Ren'Py",
    "unity": "Unity",
    "unreal": "Unreal Engine",
    "rpgmaker": "RPG Maker",
    "tyrano": "TyranoScript",
    "kirikiri": "KiriKiri",
    "godot": "Godot",
    "wolf": "WOLF RPG",
    "rpgm2k": "RPG Maker 2000 / 2003",
}
KAG_ENGINES = ("tyrano", "kirikiri")
IN_PLACE_ENGINES = ("unity", "rpgmaker", "godot", "wolf", "rpgm2k", *KAG_ENGINES)   # çeviri oyunun kendi dosyalarına yazılır
MODEL_LABELS = {
    "gemini": "Google Gemini",
    "openai": "OpenAI",
    "anthropic": "Anthropic Claude",
    "deepl": "DeepL",
    **{pid: meta["title"] for pid, meta in cloud_providers.ALL.items()},
    "local": "Yerel model (dahili)",
    "ollama": "Ollama (yerel LLM)",
    "opus": "OPUS-MT (çevrimdışı)",
    "nllb": "NLLB-200 (çevrimdışı)",
}
FULL_TRANSLATION_MODELS = tuple(MODEL_LABELS)
CLOUD_MODELS = ("openai", "anthropic", "deepl", *cloud_providers.ALL)
LOCAL_MODELS = ("opus", "nllb")          # Ekran kartında çalışan çevrimdışı modeller
TURKISH_ONLY_MODELS = ("opus",)           # OPUS-MT yalnızca EN→TR; NLLB-200 çok dilli
