"""Yarıda kalan indirme: inen bölüm durur, sonraki deneme oradan sürer; bozuk ya da değişmiş bölüm sessizce kurulmaz."""
import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import download

DATA = bytes(range(256)) * 8192                 # 2 MB
SHA = hashlib.sha256(DATA).hexdigest()


@pytest.fixture
def server():
    """state: ranges (parça desteği), cut (bu kadar bayttan sonra bağlantıyı keser), asked (gelen Range başlıkları)."""
    state = {"ranges": True, "cut": None, "asked": [], "wrong": False}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asked = self.headers.get("Range")
            state["asked"].append(asked)
            start = int(asked[6:-1]) if asked and state["ranges"] else 0
            if start >= len(DATA):
                self.send_error(416)
                return
            body = DATA[start:]
            self.send_response(206 if start else 200)
            if start:
                self.send_header("Content-Range", f"bytes {0 if state['wrong'] else start}-{len(DATA) - 1}/{len(DATA)}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body if state["cut"] is None else body[:state["cut"]])

        def log_message(self, *_args):
            pass

    web = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{web.server_address[1]}/model"
    yield state
    web.shutdown()
    web.server_close()


@pytest.fixture
def target(tmp_path):
    return tmp_path / "model.gguf"


def _part(target, data):
    download.part_path(target).write_bytes(data)


@pytest.mark.parametrize("size", [len(DATA), 0], ids=["boyu belli", "boyu belirsiz"])
def test_broken_connection_continues_where_it_stopped(server, target, size):
    server["cut"] = 700_000
    with pytest.raises(download.DownloadError, match="yarım kaldı"):
        download.fetch(server["url"], target, SHA, size, resume=True)
    assert not target.exists() and download.partial_size(target) == 700_000
    server["cut"], seen = None, []
    download.fetch(server["url"], target, SHA, size, resume=True, progress=lambda done, total: seen.append((done, total)))
    assert target.read_bytes() == DATA and server["asked"] == [None, "bytes=700000-"]
    assert seen[0][0] > 700_000 and seen[-1] == (len(DATA), len(DATA)), "ilerleme kaldığı yerden sürer"
    assert not download.part_path(target).exists()


def test_cancel_keeps_the_part_and_says_so(server, target):
    cancel = threading.Event()
    with pytest.raises(download.DownloadCancelled) as stopped:
        download.fetch(server["url"], target, SHA, len(DATA), resume=True, cancel=cancel, progress=lambda *_a: cancel.set())
    assert stopped.value.kept and 0 < download.partial_size(target) < len(DATA)
    cancel.clear()
    with pytest.raises(download.DownloadCancelled) as stopped:
        download.fetch(server["url"], target.with_name("küçük.zip"), SHA, cancel=cancel, progress=lambda *_a: cancel.set())
    assert not stopped.value.kept and not list(target.parent.glob("küçük*")), "resume istenmeyen indirme iz bırakmaz"


def test_stopping_from_the_progress_callback_keeps_the_part(server, target):
    """PyTorch ve OPUS-MT / NLLB indirmesini durduran "Durdur" düğmesi: iptal hatasını ilerleme çağrısı verir."""
    class Stopped(Exception):
        pass

    def stop(*_args):
        raise Stopped()
    with pytest.raises(Stopped) as stopped:
        download.fetch(server["url"], target, SHA, len(DATA), resume=True, progress=stop)
    kept = download.partial_size(target)
    assert stopped.value.kept and 0 < kept < len(DATA)
    download.fetch(server["url"], target, SHA, len(DATA), resume=True)
    assert target.read_bytes() == DATA and server["asked"][-1] == f"bytes={kept}-"
    with pytest.raises(Stopped) as stopped:
        download.fetch(server["url"], target.with_name("küçük.zip"), SHA, progress=stop)
    assert not stopped.value.kept and not list(target.parent.glob("küçük*"))


def test_cancel_before_the_first_byte_leaves_nothing(server, target):
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(download.DownloadCancelled) as stopped:
        download.fetch(server["url"], target, SHA, resume=True, cancel=cancel)
    assert not stopped.value.kept and not download.part_path(target).exists()


@pytest.mark.parametrize("case", ["bozuk bölüm", "parça desteklemeyen sunucu", "yanlış yerden gönderen sunucu", "fazla uzun bölüm", "bitmiş bölüm",
                                  "boyu bilinmeyen bitmiş bölüm"])
def test_unusable_part_is_replaced_not_installed(server, target, case):
    size = 0 if case.startswith("boyu") else len(DATA)
    _part(target, {"bozuk bölüm": b"x" * 5000, "fazla uzun bölüm": DATA + b"x"}.get(case, DATA if "bitmiş" in case else DATA[:5000]))
    server["ranges"] = case != "parça desteklemeyen sunucu"
    server["wrong"] = case.startswith("yanlış")
    download.fetch(server["url"], target, SHA, size, resume=True)
    assert target.read_bytes() == DATA and not download.part_path(target).exists()
    if case == "bitmiş bölüm":
        assert server["asked"] == [], "tamamı inmiş dosya için sunucuya gidilmez"


def test_file_that_never_matches_is_reported_and_removed(server, target):
    _part(target, DATA[:5000])
    with pytest.raises(download.DownloadError, match="doğrulanamadı"):
        download.fetch(server["url"], target, "0" * 64, len(DATA), resume=True)
    assert server["asked"] == ["bytes=5000-", None], "bir kez baştan denenir, döngüye girmez"
    assert not target.exists() and not download.part_path(target).exists()
