"""
Capri — isteğe bağlı ikinci ekran okuyucusu (PP-OCRv6)
======================================================
Windows'un OCR'ı kaynak dilin dil paketini ister ve süslü, konturlu yazıda zorlanır. PaddleOCR'ın açık kaynaklı
(Apache 2.0) PP-OCRv6 "small" modeli Latin alfabeli dilleri, Japoncayı ve Çinceyi paketsiz okur. ONNX Runtime ile
işlemcide çalışır; OpenCV gerekmez, ön ve son işlem burada numpy ile yapılır.

- `find_boxes()`   : bulucu modelin olasılık haritasından satır kutuları
- `reading_order()`: aynı satırdaki parçaları birleştirir, yukarıdan aşağıya dizer
- `decode()`       : tanıyıcının çıktısından metin ve güven
- `PpOcr`          : ikisini birleştirir; `recognize()` ocr.py'deki sonuç biçimini verir

Ölçüm: bench/ocr_compare.py ve bench/README.md.
"""
from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import numpy as np

import download
import gpu_runtime
from paths import APP_DIR

Box = Tuple[int, int, int, int]                       # x0, y0, x1, y1

PIXEL_THRESHOLD, BOX_THRESHOLD, UNCLIP = 0.2, 0.45, 1.4      # modelin kendi ayarları (inference.yml)
MIN_CONFIDENCE = 0.6                                  # altındaki okuma çoğunlukla arka plan deseni
MAX_SIDE = 1600                                       # bulucuya giden görüntünün en uzun kenarı
MIN_TEXT_SIDE = 320                                   # daha kısa alanlar büyütülür
LINE_HEIGHT = 48                                      # tanıyıcının beklediği satır yüksekliği
MAX_LINE_WIDTH = 3200
_MEAN = np.array([0.485, 0.456, 0.406], np.float32)
_STD = np.array([0.229, 0.224, 0.225], np.float32)


def find_boxes(prob: np.ndarray) -> List[Box]:
    """Olasılık haritasındaki bağlı bölgelerin (satırların) harfleri tam örtecek kadar genişletilmiş kutuları."""
    height, width = prob.shape
    mask = np.zeros((height, width + 2), np.int8)
    mask[:, 1:-1] = prob > PIXEL_THRESHOLD
    edges = np.diff(mask, axis=1)
    rows, starts = np.nonzero(edges == 1)
    ends = np.nonzero(edges == -1)[1]
    parent = list(range(len(rows)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first = np.searchsorted(rows, np.arange(height + 1)).tolist()
    s, e = starts.tolist(), ends.tolist()
    for y in range(1, height):                        # üst üste gelen parçalar aynı bölgedir
        i, j = first[y - 1], first[y]
        while i < first[y] and j < first[y + 1]:
            if s[i] < e[j] and s[j] < e[i]:
                parent[root(j)] = root(i)
            if e[i] < e[j]:
                i += 1
            else:
                j += 1
    areas = {}
    for i, y in enumerate(rows.tolist()):
        r = root(i)
        old = areas.get(r)
        areas[r] = (min(old[0], s[i]), old[1], max(old[2], e[i]), y + 1) if old else (s[i], y, e[i], y + 1)
    boxes = []
    for x0, y0, x1, y1 in areas.values():
        w, h = x1 - x0, y1 - y0
        if min(w, h) < 3 or prob[y0:y1, x0:x1].mean() < BOX_THRESHOLD:
            continue
        grow = w * h * UNCLIP / (2 * (w + h))
        boxes.append((max(0, int(x0 - grow)), max(0, int(y0 - grow)),
                      min(width, int(x1 + grow + 1)), min(height, int(y1 + grow + 1))))
    return boxes


def reading_order(boxes: Sequence[Box]) -> List[List[Box]]:
    """Kutuları satırlara toplar: yükseklikçe yarıdan fazla örtüşen parçalar aynı satırdır (geniş boşlukta bölünmüş)."""
    lines: List[List[Box]] = []
    for box in sorted(boxes, key=lambda b: (b[1] + b[3])):
        for line in reversed(lines):
            ref = line[-1]
            overlap = min(ref[3], box[3]) - max(ref[1], box[1])
            tall, short = max(ref[3] - ref[1], box[3] - box[1]), min(ref[3] - ref[1], box[3] - box[1])
            gap = max(box[0] - max(b[2] for b in line), min(b[0] for b in line) - box[2])
            if overlap > 0.5 * short and short > 0.6 * tall and gap < 2 * tall:
                line.append(box)
                break
        else:
            lines.append([box])
    return [sorted(line) for line in lines]


def decode(scores: np.ndarray, chars: Sequence[str]) -> Tuple[str, float]:
    """CTC: art arda yinelenen ve boş işaretler atılır; güven kalan harflerin ortalamasıdır."""
    best = scores.argmax(axis=1)
    keep = best != 0
    keep[1:] &= best[1:] != best[:-1]
    if not keep.any():
        return "", 0.0
    text = "".join(chars[i] for i in best[keep].tolist())
    return text, float(scores.max(axis=1)[keep].mean())


def read_chars(path: Path) -> List[str]:
    """Modelin harf listesi (inference.yml, `character_dict`); 0 boş işaret, son sıra boşluk karakteri."""
    chars, inside = [""], False
    for line in path.read_text(encoding="utf-8").split("\n"):
        if line.strip() == "character_dict:":
            inside = True
        elif inside:
            if not line.startswith("  - "):
                break
            item = line[4:]
            if len(item) > 1 and item[0] == item[-1] == "'":
                item = item[1:-1].replace("''", "'")
            elif len(item) > 1 and item[0] == item[-1] == '"':
                item = item[1:-1].encode("ascii", "backslashreplace").decode("unicode_escape")
            chars.append(item)
    return chars + [" "]


class PpOcr:
    """Modeller ilk okumada yüklenir (~0,3 sn). Oyunu yavaşlatmamak için en çok `threads` çekirdek kullanır."""

    def __init__(self, folder: Path, threads: int = 4):
        self.folder, self.threads = Path(folder), threads
        self._lock = threading.Lock()
        self._det = self._rec = None
        self._chars: List[str] = []

    def _load(self) -> None:
        if self._rec is not None:
            return
        import onnxruntime as ort
        options = ort.SessionOptions()
        options.intra_op_num_threads = self.threads
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")      # boştayken çekirdek yakmasın
        self._chars = read_chars(self.folder / "rec.yml")
        self._det = ort.InferenceSession(str(self.folder / "det.onnx"), options, providers=["CPUExecutionProvider"])
        self._rec = ort.InferenceSession(str(self.folder / "rec.onnx"), options, providers=["CPUExecutionProvider"])

    def _boxes(self, bgr: np.ndarray) -> List[Box]:
        from PIL import Image
        height, width = bgr.shape[:2]
        scale = min(MAX_SIDE / max(height, width), max(1.0, MIN_TEXT_SIDE / min(height, width)))
        w, h = (max(32, round(v * scale / 32) * 32) for v in (width, height))
        image = np.asarray(Image.fromarray(bgr).resize((w, h), Image.BILINEAR), np.float32) / 255
        tensor = ((image - _MEAN) / _STD).transpose(2, 0, 1)[None]
        prob = self._det.run(None, {self._det.get_inputs()[0].name: tensor})[0][0, 0]
        fx, fy = width / w, height / h
        return [(int(x0 * fx), int(y0 * fy), min(width, round(x1 * fx)), min(height, round(y1 * fy)))
                for x0, y0, x1, y1 in find_boxes(prob)]

    def _read(self, part: np.ndarray) -> Tuple[str, float]:
        from PIL import Image
        height, width = part.shape[:2]
        w = min(MAX_LINE_WIDTH, max(LINE_HEIGHT, round(width * LINE_HEIGHT / height)))
        image = np.asarray(Image.fromarray(part).resize((w, LINE_HEIGHT), Image.BILINEAR), np.float32)
        tensor = (image / 127.5 - 1).transpose(2, 0, 1)[None]
        return decode(self._rec.run(None, {self._rec.get_inputs()[0].name: tensor})[0][0], self._chars)

    def recognize(self, shot, source_lang: str = "en", thorough: bool = True):
        from ocr import OcrLine, OcrResult
        started = time.perf_counter()
        bgr = np.ascontiguousarray(np.frombuffer(shot.bgra, np.uint8).reshape(shot.height, shot.width, 4)[..., :3])
        lines = []
        with self._lock:
            self._load()
            for group in reading_order(self._boxes(bgr)):
                texts: List[str] = []
                used: List[Box] = []
                for x0, y0, x1, y1 in group:
                    if x1 - x0 < 4 or y1 - y0 < 4:
                        continue
                    text, confidence = self._read(bgr[y0:y1, x0:x1])
                    if text.strip() and confidence >= MIN_CONFIDENCE:
                        texts.append(text.strip())
                        used.append((x0, y0, x1, y1))
                if texts:
                    x0, y0 = min(b[0] for b in used), min(b[1] for b in used)
                    x1, y1 = max(b[2] for b in used), max(b[3] for b in used)
                    lines.append(OcrLine(" ".join(texts), x0, y0, x1 - x0, y1 - y0))
        return OcrResult(lines, (time.perf_counter() - started) * 1000, "PP-OCRv6")


# ═══════════════════════════════════════════════════════════════════════════════
# İsteğe bağlı kurulum
# ═══════════════════════════════════════════════════════════════════════════════

MODEL_DIR = APP_DIR / "models_ocr" / "ppocrv6-small"
_REPO = "https://huggingface.co/PaddlePaddle/PP-OCRv6_small_{kind}_onnx/resolve/{revision}/{name}"
_DET, _REC = "28fe5895c24fd108c19eb3e8479f4ab385fbfc62", "b8f84f0b80c529de40b4fbb3544b84fa7233a513"
FILES = {      # dosya: (adres, SHA-256)
    "det.onnx": (_REPO.format(kind="det", revision=_DET, name="inference.onnx"),
                 "d73e0058b7a8086bbd57f3d10b8bcd4ff95363f67e06e2762b5e814fe9c9410e"),
    "rec.onnx": (_REPO.format(kind="rec", revision=_REC, name="inference.onnx"),
                 "5435fd747c9e0efe15a96d0b378d5bd157e9492ed8fd80edf08f30d02fa24634"),
    "rec.yml": (_REPO.format(kind="rec", revision=_REC, name="inference.yml"),
                "ab078671bb49f06228eadccd34f1bb501e157f7a047095ffb943ba81512c77d1"),
}
DOWNLOAD_MB = 47                                      # ONNX Runtime 16 + modeller 31
UNSUPPORTED = ("ko", "ru", "uk", "bg", "sr", "ar", "fa", "he", "el", "hi", "th")      # harfleri modelin listesinde yok
_reader: Optional[PpOcr] = None


def supports(source_lang: str) -> bool:
    return (source_lang or "").split("-")[0].lower() not in UNSUPPORTED


def ready() -> bool:
    return all((MODEL_DIR / name).is_file() for name in FILES) and gpu_runtime.ort_ready()


def reader() -> PpOcr:
    global _reader
    if _reader is None:
        _reader = PpOcr(MODEL_DIR)
    return _reader


def install(log=print, progress=None) -> None:
    """ONNX Runtime'ı ve modelleri indirir (SHA-256 doğrulamalı); yerinde olan yeniden inmez."""
    if not gpu_runtime.ort_ready():
        gpu_runtime.install_ort(log=log, progress=progress)
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    for name, (url, sha) in FILES.items():
        target = MODEL_DIR / name
        if not download.verified(target, sha):
            download.fetch(url, target, sha, label=f"PP-OCR {name}", progress=gpu_runtime.in_mb(progress))


def remove() -> None:
    """Modelleri siler; ONNX Runtime'ın dosyaları program açıkken kilitli olabilir, silinebildiği kadar silinir."""
    global _reader
    _reader = None
    shutil.rmtree(MODEL_DIR, ignore_errors=True)
    for folder in gpu_runtime.SITE_DIR.glob("onnxruntime*"):
        shutil.rmtree(folder, ignore_errors=True)
