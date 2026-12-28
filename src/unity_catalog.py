"""Unity Addressables ikili kataloğu (catalog.bin) — yalnızca paketlerin CRC kaydı.

Addressables 1.21'den beri katalog ikili olabilir (2.x'te varsayılan). Katalog, her paketin CRC değerini tutar; değişen
paket bu değerle uyuşmazsa oyun onu yüklemez. Burada yalnızca o dört bayt 0 yapılır (0 = denetleme); dosyanın boyu ve
geri kalanı aynı kalır.

Biçim (sürüm 1, 2 ve 3; Addressables kaynağındaki BinaryStorageBuffer ve ContentCatalogData ile aynı):
  başlık          magic, sürüm, anahtar dizisinin yeri, …
  dizi            önündeki 4 bayt bayt sayısı, sonra öğeler
  anahtar         {ad, konum kümesi}  → konum kümesi: konum yerleri dizisi
  konum           {anahtar, iç kimlik, sağlayıcı, bağımlılık kümesi, karma, ek veri, tür}
  ek veri         {tür, nesne}; paketlerde nesne {karma, paket adı, CRC, boyut, ortak}
  metin           üst iki bit bayraktır: UTF-16 ve parçalı ({parça, sonraki} zinciri)
Tanınmayan sürümde ya da tutarsız yapıda ValueError yükselir; çağıran o zaman pakete dokunmaz."""
from __future__ import annotations

import re
import struct
from typing import Dict, Iterable, List, Set, Tuple

MAGIC = 0x0DE38942
VERSIONS = (1, 2, 3)
NONE = 0xFFFFFFFF
_UNICODE, _DYNAMIC, _OFFSET = 0x80000000, 0x40000000, 0x3FFFFFFF
_OPTIONS_CLASS = "AssetBundleRequestOptions"
_CRC_FIELD = 8          # nesne içinde CRC'nin yeri: karma (4) + paket adı (4)


def is_binary(data: bytes) -> bool:
    return len(data) >= 28 and int.from_bytes(data[:4], "little") == MAGIC


class _Reader:
    def __init__(self, data: bytes) -> None:
        if not is_binary(data):
            raise ValueError("ikili Addressables kataloğu değil")
        self.data = data
        self.version, self.keys = struct.unpack_from("<iI", data, 4)
        if self.version not in VERSIONS:
            raise ValueError(f"bilinmeyen ikili katalog sürümü: {self.version}")

    def ints(self, offset: int, count: int) -> Tuple[int, ...]:
        if offset < 0 or offset + 4 * count > len(self.data):
            raise ValueError("ikili katalog tutarsız")
        return struct.unpack_from(f"<{count}I", self.data, offset)

    def array(self, offset: int) -> Tuple[int, ...]:
        if offset == NONE:
            return ()
        size = self.ints(offset - 4, 1)[0]
        if size % 4:
            raise ValueError("ikili katalog tutarsız")
        return self.ints(offset, size // 4)

    def _plain(self, ref: int) -> str:
        offset = ref & _OFFSET if ref & _UNICODE else ref
        size = self.ints(offset - 4, 1)[0]
        if offset + size > len(self.data):
            raise ValueError("ikili katalog tutarsız")
        return self.data[offset:offset + size].decode("utf-16-le" if ref & _UNICODE else "latin-1")

    def text(self, ref: int, separator: str) -> str:
        if ref == NONE:
            return ""
        if not ref & _DYNAMIC:
            return self._plain(ref)
        parts: List[str] = []
        seen: Set[int] = set()
        while ref != NONE:
            offset = ref & _OFFSET
            if offset in seen:
                raise ValueError("ikili katalog tutarsız")
            seen.add(offset)
            part, ref = self.ints(offset, 2)
            parts.append(self._plain(part))
        # 1. sürüm parçaları baştan, sonrakiler sondan başlayarak zincirler
        return separator.join(parts if self.version == 1 else reversed(parts))


def _file_name(internal_id: str) -> str:
    return re.split(r"[\\/]", internal_id)[-1].lower()


def bundle_crcs(data: bytes) -> Dict[str, List[int]]:
    """Paket dosya adı (küçük harf, uzantısız) → o paketin CRC değerlerinin dosyadaki yerleri."""
    reader = _Reader(data)
    keys = reader.array(reader.keys)
    if len(keys) % 2:
        raise ValueError("ikili katalog tutarsız")
    is_options: Dict[int, bool] = {}
    out: Dict[str, List[int]] = {}
    sets, seen_sets, seen = list(dict.fromkeys(keys[1::2])), set(), set()
    while sets:
        current = sets.pop()
        if current in seen_sets:
            continue
        seen_sets.add(current)
        for location in reader.array(current):
            if location in seen:
                continue
            seen.add(location)
            _key, internal_id, _provider, dependencies, _hash, extra, _type = reader.ints(location, 7)
            if dependencies != NONE:
                sets.append(dependencies)
            if extra == NONE:
                # Seçeneği olmayan paketi Unity CRC 0 ile açar: kaydı var, kapatılacak bir şey yok
                if (name := _file_name(reader.text(internal_id, "/"))).endswith(".bundle"):
                    out.setdefault(name[:-7], [])
                continue
            type_ref, options = reader.ints(extra, 2)
            if type_ref not in is_options:
                class_name = "" if type_ref == NONE else reader.text(reader.ints(type_ref, 2)[1], ".")
                is_options[type_ref] = class_name.rsplit(".", 1)[-1] == _OPTIONS_CLASS
            if not is_options[type_ref] or options == NONE:
                continue
            reader.ints(options, 5)
            name = _file_name(reader.text(internal_id, "/"))
            out.setdefault(name[:-7] if name.endswith(".bundle") else name, []).append(options + _CRC_FIELD)
    return out


def zero_crcs(data: bytes, bundle_names: Iterable[str]) -> Tuple[bytes, List[str]]:
    """Verilen paketlerin CRC değerini 0 yapar: (yeni içerik, katalogda bulunan paketler)."""
    crcs = bundle_crcs(data)
    found = [name for name in dict.fromkeys(n.lower() for n in bundle_names) if name in crcs]
    new = bytearray(data)
    for name in found:
        for offset in crcs[name]:
            new[offset:offset + 4] = bytes(4)
    return bytes(new), found


__all__ = ["bundle_crcs", "is_binary", "zero_crcs"]
