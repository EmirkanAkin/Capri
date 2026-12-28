import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

# Birçok test dosyasının kullandığı ortak fixture'lar; dosyalar bunları ayrıca içe aktarmaz.
from test_app import fake_ollama  # noqa: E402,F401
from test_local_llm import fake_runtime  # noqa: E402,F401


@pytest.fixture(autouse=True)
def _own_data_dir(monkeypatch, tmp_path_factory):
    """Hiçbir test kullanıcının portable_cache klasörüne dokunmaz; kendi klasörünü isteyen test bunu ayrıca değiştirir."""
    import project_store
    monkeypatch.setattr(project_store, "DATA_DIR", tmp_path_factory.mktemp("veri"))


@pytest.fixture(autouse=True)
def _own_removed_models(monkeypatch, tmp_path_factory):
    """Sahte 404 yanıtları gerçek "kaldırılmış modeller" dosyasına yazılmaz."""
    import providers
    monkeypatch.setattr(providers, "GEMINI_REMOVED_FILE", tmp_path_factory.getbasetemp() / "gemini" / "removed.json")
    providers.GEMINI_REMOVED_FILE.unlink(missing_ok=True)


@pytest.fixture(autouse=True)
def _silent(monkeypatch):
    """Testler hoparlörden ses çıkarmaz: çeviri bitince çalan bildirim sesi susturulur."""
    try:
        import winsound
    except ImportError:
        return
    monkeypatch.setattr(winsound, "PlaySound", lambda *args: None)


@pytest.fixture(autouse=True)
def _own_model_quality(monkeypatch, tmp_path_factory):
    """Sahte sunucuların yanıtları kullanıcının model kalite kaydına (portable_cache/model_quality.json) yazılmaz."""
    import translation_check
    monkeypatch.setattr(translation_check, "_path", tmp_path_factory.getbasetemp() / "model_quality.json")
    monkeypatch.setattr(translation_check, "_health", {})


@pytest.fixture(autouse=True)
def _default_source_language(monkeypatch):
    """Analiz, oyunun dilini süreç genelinde ayarlar; Japonca bir oyunun testi sonraki testlerin dilini değiştirmez."""
    import text_discovery
    monkeypatch.setattr(text_discovery, "DEFAULT_LANG", "en")


def pytest_terminal_summary(terminalreporter):
    """GitHub'da başarısız testin adı ve nedeni çalışmanın özetine yazılır: günlüğü okumak için oturum açmak gerekir."""
    if not os.environ.get("GITHUB_ACTIONS"):
        return
    for kind in ("failed", "error"):
        for report in terminalreporter.stats.get(kind, []):
            reason = report.longreprtext[-1500:].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
            terminalreporter.write_line(f"::error title={report.nodeid.replace(':', '%3A').replace(',', '%2C')}::{reason}")
