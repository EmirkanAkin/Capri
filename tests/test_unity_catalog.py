"""Unity Addressables ikili kataloğu (catalog.bin): yalnızca istenen paketin CRC'si kapanır, gerisi bayt bayt aynı kalır."""
import json
import struct
from types import SimpleNamespace

import pytest

import unity_catalog as uc
import unity_localization as ul
import unity_typed
from test_discovery_rules import _game

NONE = uc.NONE
OPTIONS = "UnityEngine.ResourceManagement.ResourceProviders.AssetBundleRequestOptions"
RUNTIME = "{UnityEngine.AddressableAssets.Addressables.RuntimePath}"


class Catalog:
    """Addressables'ın yazdığı düzende küçük bir katalog."""

    def __init__(self, version=2):
        self.version = version
        self.data = bytearray(struct.pack("<IiIIIIII", uc.MAGIC, version, *[NONE] * 6))
        self.locations = []

    def put(self, raw, sized=False):
        if sized:
            self.data += struct.pack("<I", len(raw))
        at = len(self.data)
        self.data += raw
        return at

    def array(self, values):
        return self.put(struct.pack(f"<{len(values)}I", *values), sized=True)

    def text(self, value, separator=""):
        parts = value.split(separator) if separator else [value]
        if len(parts) == 1:
            if value.isascii():
                return self.put(value.encode("ascii"), sized=True)
            return self.put(value.encode("utf-16-le"), sized=True) | 0x80000000
        refs = [self.text(p) for p in parts]
        chained = NONE
        for ref in (reversed(refs) if self.version == 1 else refs):    # zincirin başı en son yazılır
            chained = self.put(struct.pack("<2I", ref, chained)) | (0x40000000 if self.version != 1 else 0)
        return chained | 0x40000000

    def type(self, name):
        return self.put(struct.pack("<2I", self.text("Unity.ResourceManager", "."), self.text(name, ".")))

    def location(self, internal_id, extra=NONE, dependencies=NONE):
        return self.put(struct.pack("<7I", self.text("key"), self.text(internal_id, "/"), self.text("Some.Provider", "."),
                                    dependencies, 0, extra, NONE))

    def bundle(self, name, crc):
        options = self.put(struct.pack("<5I", NONE, self.text(name), crc, 2048, NONE))
        extra = self.put(struct.pack("<2I", self.type(OPTIONS), options))
        return self.location(f"{RUNTIME}/StandaloneWindows64/{name}.bundle", extra), options + 8

    def finish(self, locations):
        sets = [self.array([loc]) for loc in locations]
        keys = self.array([v for s in sets for v in (self.text("k"), s)])
        struct.pack_into("<I", self.data, 8, keys)
        return bytes(self.data)


@pytest.mark.parametrize("version", uc.VERSIONS)
def test_only_the_asked_bundle_is_changed(version):
    c = Catalog(version)
    wanted, crc_at = c.bundle("Dialogue_assets_all_0f3a", 0x11223344)
    other, other_at = c.bundle("müzik_assets_all", 0x55667788)                     # ASCII dışı ad UTF-16 yazılır
    asset = c.location("Assets/Text/intro.asset", dependencies=c.array([wanted]))  # paket yalnızca bağımlılıkta da olabilir
    note = c.location("Assets/other.asset", c.put(struct.pack("<2I", c.type("System.Int32"), other_at)))
    data = c.finish([asset, other, note])
    assert uc.bundle_crcs(data) == {"dialogue_assets_all_0f3a": [crc_at], "müzik_assets_all": [other_at]}
    assert uc.zero_crcs(data, []) == (data, []) and uc.zero_crcs(data, ["olmayan"]) == (data, [])
    new, found = uc.zero_crcs(data, ["dialogue_assets_all_0f3a", "olmayan"])
    assert found == ["dialogue_assets_all_0f3a"]
    assert new == data[:crc_at] + bytes(4) + data[crc_at + 4:], "dört baytın dışında hiçbir şey değişmez"
    assert uc.zero_crcs(new, found) == (new, found), "ikinci kez değişmez"


def test_bundle_without_options_is_known_and_needs_no_change():
    c = Catalog()
    data = c.finish([c.location(f"{RUNTIME}\\StandaloneWindows64\\plain.bundle"), c.location("Assets/a.asset")])
    assert uc.bundle_crcs(data) == {"plain": []}
    assert uc.zero_crcs(data, ["plain"]) == (data, ["plain"])


def test_unknown_or_damaged_catalog_is_refused():
    c = Catalog()
    data = c.finish([c.bundle("a", 5)[0]])
    for bad in (b"", b"\x00binary", data[:4] + struct.pack("<i", 9) + data[8:], data[:-9],
                data[:8] + struct.pack("<I", len(data) + 40) + data[12:]):
        with pytest.raises(ValueError):
            uc.bundle_crcs(bad)
    loop = Catalog()
    part = loop.text("x")
    at = loop.put(struct.pack("<2I", part, 0))
    struct.pack_into("<I", loop.data, at + 4, at)
    location = loop.put(struct.pack("<7I", part, at | 0x40000000, part, NONE, 0, NONE, NONE))
    with pytest.raises(ValueError):
        uc.bundle_crcs(loop.finish([location]))


def _binary_game(tmp_path):
    info, bundle, container, item = _game(tmp_path, "catalog.bin")
    c = Catalog()
    location, crc_at = c.bundle(bundle.stem, 123456789)
    catalog = info.streaming_assets_dir / "aa" / "catalog.bin"
    catalog.write_bytes(c.finish([location]))
    return info, bundle, container, item, catalog, crc_at


def test_bundle_with_binary_catalog_is_written_in_place(tmp_path):
    info, bundle, container, item, catalog, crc_at = _binary_game(tmp_path)
    assert unity_typed.rewritable(info, container)
    assert unity_typed.runtime_only(info, [item]) == []
    assert unity_typed.backup_files(info, [item]) == [catalog], "değişecek katalog yedeklenir"
    before = catalog.read_bytes()
    unity_typed._disable_crc(info, bundle, lambda _m: None)
    assert catalog.read_bytes() == before[:crc_at] + bytes(4) + before[crc_at + 4:]


def test_string_table_bundle_waits_for_the_binary_catalog(tmp_path, monkeypatch):
    info, bundle, _container, _item, catalog, crc_at = _binary_game(tmp_path)
    tree = {"m_TableData": [{"m_Id": 7, "m_Localized": "Hello there."}]}
    obj = SimpleNamespace(path_id=1, save_typetree=lambda _t, nodes=None: None,
                          read_typetree=lambda: {"m_TableData": [{"m_Id": 7, "m_Localized": "Merhaba."}]})
    env = SimpleNamespace(objects=[obj], file=SimpleNamespace(save=lambda **_k: b"yeni paket"))
    monkeypatch.setattr("UnityPy.load", lambda _data: env)
    monkeypatch.setattr(unity_typed, "read_exact", lambda _obj: ("node", tree))
    entry = ul.BundleEntry(bundle, 1, 0, 7, "Hello there.", "en")
    crc_when_written = []

    def write(path, data):
        crc_when_written.append(catalog.read_bytes()[crc_at:crc_at + 4])
        path.write_bytes(data)
    assert ul.write_bundles(info, {"Hello there.": "Merhaba."}, [entry], lambda _m: None, replace_file=write) == 1
    assert crc_when_written == [bytes(4)], "paket yazılırken katalogdaki denetim çoktan kapalı olmalı"
    # Tanınmayan katalogda ne katalog ne paket değişir
    catalog.write_bytes(b"\x00binary")
    bundle.write_bytes(b"eski")
    tree["m_TableData"][0]["m_Localized"] = "Hello there."
    assert ul.write_bundles(info, {"Hello there.": "Merhaba."}, [entry], lambda _m: None, replace_file=write) == 0
    assert (catalog.read_bytes(), bundle.read_bytes()) == (b"\x00binary", b"eski")


def test_settings_file_decides_between_two_catalogs(tmp_path):
    info, _bundle, _container, _item, catalog, _crc = _binary_game(tmp_path)
    aa = catalog.parent
    (aa / "catalog.json").write_text("{}", encoding="utf-8")
    assert ul.catalog_path(info) is None, "hangisinin okunduğu bilinmiyorsa hiçbirine dokunulmaz"
    for name in ("catalog.bin", "catalog.json"):
        (aa / "settings.json").write_text(json.dumps({"m_CatalogLocations": [{"m_InternalId": f"{RUNTIME}/{name}"}]}),
                                          encoding="utf-8")
        assert ul.catalog_path(info) == aa / name
