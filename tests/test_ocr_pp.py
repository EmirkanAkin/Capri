"""İsteğe bağlı PP-OCR okuyucusu: son işlem, kurulum ve hangi okuyucunun kullanılacağı (model indirilmez)."""
import hashlib
import io

import numpy as np
import pytest

import download
import gpu_runtime
import ocr
import ocr_pp
from test_app import make_bridge
from test_ocr import text_shot


def test_boxes_are_found_grown_and_weak_ones_dropped():
    prob = np.zeros((100, 300), np.float32)
    prob[20:30, 40:240] = 0.9
    prob[15:20, 100:120] = 0.8                    # aynı bölgeye üstten bağlı harf
    prob[60:70, 40:100] = 0.3                     # eşiği geçer ama ortalaması düşük
    prob[80:81, 10:12] = 0.9                      # toz
    boxes = ocr_pp.find_boxes(prob)
    assert len(boxes) == 1
    x0, y0, x1, y1 = boxes[0]
    assert x0 < 40 and y0 < 15 and x1 > 240 and y1 > 30 and x0 > 20 and y1 < 45


def test_u_shaped_region_is_one_box():
    prob = np.zeros((40, 60), np.float32)
    prob[5:30, 10:18] = prob[5:30, 40:48] = prob[24:30, 10:48] = 0.95
    prob[5:30, 10:48] = np.maximum(prob[5:30, 10:48], 0.15)
    assert len(ocr_pp.find_boxes(prob)) == 1


def test_pieces_of_a_row_are_joined_left_to_right():
    rows = ocr_pp.reading_order([(200, 12, 300, 32), (10, 60, 200, 80), (10, 10, 180, 30), (900, 11, 990, 31)])
    assert rows == [[(10, 10, 180, 30), (200, 12, 300, 32)], [(900, 11, 990, 31)], [(10, 60, 200, 80)]]


def test_decode_collapses_repeats_and_blanks():
    scores = np.full((7, 4), 0.02, np.float32)
    for step, index in enumerate([1, 1, 0, 1, 2, 2, 0]):
        scores[step, index] = 0.9
    text, confidence = ocr_pp.decode(scores, ["", "a", "b", " "])
    assert text == "aab" and confidence == pytest.approx(0.9)
    assert ocr_pp.decode(np.eye(4, dtype=np.float32)[[0, 0]], ["", "a", "b", " "]) == ("", 0.0)


def test_character_list_is_read_without_yaml(tmp_path):
    path = tmp_path / "rec.yml"
    path.write_text("PostProcess:\n  name: CTC\n  character_dict:\n  - '!'\n  - ''''\n  - a\n  - \"\\u3042\"\n  - \\\nOther: 1\n", encoding="utf-8")
    assert ocr_pp.read_chars(path) == ["", "!", "'", "a", "あ", "\\", " "]


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(ocr_pp, "MODEL_DIR", tmp_path / "models_ocr")
    monkeypatch.setattr(gpu_runtime, "SITE_DIR", tmp_path / "site-packages")
    monkeypatch.setattr(gpu_runtime, "ort_ready", lambda: True)
    monkeypatch.setattr(ocr_pp, "_reader", None)
    return tmp_path / "models_ocr"


def test_install_verifies_skips_present_files_and_removes(folder, monkeypatch):
    data = b"model"
    monkeypatch.setattr(ocr_pp, "FILES", {n: (f"https://x/{n}", hashlib.sha256(data).hexdigest()) for n in ocr_pp.FILES})
    got = []
    monkeypatch.setattr(download, "open_url", lambda url, timeout=60: got.append(url) or io.BytesIO(data))
    assert not ocr_pp.ready()
    ocr_pp.install()
    assert ocr_pp.ready() and len(got) == 3
    (folder / "rec.onnx").write_bytes(b"yarim")
    ocr_pp.install()
    assert got[3:] == ["https://x/rec.onnx"], "yalnızca bozuk dosya yeniden iner"
    ocr_pp.remove()
    assert not ocr_pp.ready() and not folder.exists()


def test_downloads_are_pinned():
    for url, sha in ocr_pp.FILES.values():
        assert "/resolve/main/" not in url and len(sha) == 64 and url.startswith("https://huggingface.co/PaddlePaddle/")


def test_reader_choice_and_fallback(tmp_path, monkeypatch):
    bridge = make_bridge(tmp_path, monkeypatch, model="gemini")
    shot = text_shot([(20, "Hello there.")])
    monkeypatch.setattr(ocr.OCR, "recognize", lambda s, lang, *a: ocr.OcrResult([], 1.0, "windows"))
    monkeypatch.setattr(ocr.OCR, "available", lambda: (False, "paket yok"))
    monkeypatch.setattr(ocr.OCR, "languages", lambda: ["tr"])
    bridge._settings["source"] = "ja"
    assert bridge._read_screen(shot).language == "windows" and not bridge._ocr_available()[0]
    assert bridge._missing_ocr_pack() == {"level": "unreadable", "language": "日本語", "pp": True}

    class Reader:
        broken = False

        def recognize(self, s, lang):
            if self.broken:
                raise OSError("dll")
            return ocr.OcrResult([], 1.0, "PP-OCRv6")
    monkeypatch.setattr(ocr_pp, "ready", lambda: True)
    monkeypatch.setattr(ocr_pp, "reader", Reader)
    assert bridge._read_screen(shot).language == "PP-OCRv6" and bridge._ocr_available()[0], "Windows'ta hiç OCR paketi yokken de okur"
    assert bridge._missing_ocr_pack() == {} and bridge.ocr_status()["reader"]["active"]
    bridge._settings["source"] = "ko"
    assert bridge._read_screen(shot).language == "windows" and bridge._missing_ocr_pack()["pp"] is False, "modelin bilmediği alfabe"
    bridge._settings.update(source="en", ocr_reader="windows")
    assert bridge._read_screen(shot).language == "windows"
    bridge._settings["ocr_reader"] = "pp"
    Reader.broken = True
    assert bridge._read_screen(shot).language == "windows" and not bridge._pp_active(), "çalışmazsa oturum Windows OCR ile sürer"


@pytest.mark.skipif(not ocr_pp.ready(), reason="PP-OCR indirilmemiş")
def test_real_model_reads_dialogue():
    shot = text_shot([(20, "I never thought we'd make it this far."), (70, "Let's rest here for the night.")])
    assert ocr_pp.PpOcr(ocr_pp.MODEL_DIR).recognize(shot).text == "I never thought we'd make it this far. Let's rest here for the night."
