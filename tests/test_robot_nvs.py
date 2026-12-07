"""deploy/robot/nvs_image.py: parse/build round trips, dirty-image handling, redaction, diff."""
import struct
import sys
from pathlib import Path

import pytest

pytest.importorskip("esp_idf_nvs_partition_gen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "deploy" / "robot"))
import nvs_image as nvs  # noqa: E402

ITEMS = [
    nvs.Item("wifi", "ssid0", "string", "HomeNet"),
    nvs.Item("wifi", "password0", "string", "hunter2, with comma"),
    nvs.Item("audio", "output_volume", "i32", 70),
    nvs.Item("misc", "flag", "u8", 1),
    nvs.Item("misc", "neg", "i16", -3),
    nvs.Item("misc", "big", "u64", 2 ** 40),
    nvs.Item("misc", "blob", "blob", bytes(range(256)) * 7),
]


def srt(items):
    return sorted(items, key=lambda i: (i.ns, i.key))


@pytest.mark.parametrize("version", [nvs.VERSION2, nvs.VERSION1])
def test_build_parse_round_trip_preserves_every_entry(version):
    image = nvs.build(ITEMS, 0x4000, version)
    got, ver = nvs.parse(image)
    assert got == srt(ITEMS) and ver == version and len(image) == 0x4000


def test_blob_larger_than_one_page_round_trips_in_v2():
    big = [nvs.Item("x", "b", "blob", bytes(range(256)) * 20)]
    assert nvs.parse(nvs.build(big, 0x6000, nvs.VERSION2))[0] == big


def test_erased_entry_is_not_reported():
    image = bytearray(nvs.build(ITEMS, 0x4000))
    # mark the first data entry after the namespace entries as erased (bitmap bits -> 00)
    page = image[:nvs.PAGE]
    target = None
    for i in range(nvs.ENTRIES_PER_PAGE):
        off = nvs.ENTRIES_OFF + i * nvs.ENTRY
        if page[off + 8:off + 8 + 5] == b"flag\0":
            target = i
    assert target is not None
    image[nvs.BITMAP_OFF + target // 4] &= ~(3 << ((target % 4) * 2)) & 0xFF
    got, _ = nvs.parse(bytes(image))
    assert all(i.key != "flag" for i in got) and len(got) == len(ITEMS) - 1


@pytest.mark.parametrize("mutate,match", [
    (lambda b: b[:100], "multiple of 4096"),
    (lambda b: b"\xff" * len(b), "blank"),
    (lambda b: bytes(range(256)) * (len(b) // 256), "not a plain NVS page"),
])
def test_parse_refuses_wrong_sizes_blank_and_encrypted_looking_images(mutate, match):
    image = nvs.build(ITEMS, 0x4000)
    with pytest.raises(nvs.NvsError, match=match):
        nvs.parse(mutate(image))


def test_parse_refuses_corrupt_entry_crc():
    image = bytearray(nvs.build(ITEMS, 0x4000))
    image[nvs.ENTRIES_OFF + 40] ^= 0xFF      # inside the first data entries
    with pytest.raises(nvs.NvsError):
        nvs.parse(bytes(image))


def test_parse_refuses_unknown_page_version():
    image = bytearray(nvs.build(ITEMS, 0x4000))
    image[8] = 0x77
    image[28:32] = struct.pack("<I", nvs.crc32(bytes(image[4:28])))
    with pytest.raises(nvs.NvsError, match="version"):
        nvs.parse(bytes(image))


def test_build_rejects_bad_sizes_and_unsafe_text_and_overflow():
    with pytest.raises(nvs.NvsError, match="multiple of 4096"):
        nvs.build(ITEMS, 0x4100)
    with pytest.raises(nvs.NvsError, match="control characters"):
        nvs.build([nvs.Item("a", "k", "string", "x\ny")], 0x4000)
    with pytest.raises(nvs.NvsError, match="'#'"):
        nvs.build([nvs.Item("a", "#k", "string", "x")], 0x4000)
    with pytest.raises(nvs.NvsError, match="rejected"):
        nvs.build([nvs.Item("a", f"k{i}", "string", "v" * 400) for i in range(40)], 0x3000)


def test_redaction_hides_passwords_blobs_and_all_diff_values():
    pw, ssid, blob, num = ITEMS[1], ITEMS[0], ITEMS[6], ITEMS[2]
    assert nvs.redacted(pw) == "<redacted>"
    assert nvs.redacted(ssid) == "'HomeNet'" and nvs.redacted(num) == "70"
    assert nvs.redacted(blob) == "<blob 1792 bytes>"
    assert nvs.redacted(pw, (("wifi", "password0"),)) == "'hunter2, with comma'"
    assert nvs.redacted(ssid, plain=False) == "<hidden>"


def test_diff_marks_add_remove_change_and_hides_values_except_revealed():
    before = [nvs.Item("wifi", "a", "string", "old"), nvs.Item("wifi", "gone", "u8", 1), nvs.Item("wifi", "same", "u8", 2)]
    after = [nvs.Item("wifi", "a", "string", "new"), nvs.Item("wifi", "same", "u8", 2),
             nvs.Item("wifi", "ota_url", "string", "http://h/xiaozhi/ota/")]
    lines = nvs.diff(before, after, (("wifi", "ota_url"),))
    text = "\n".join(lines)
    assert "~ wifi.a: <hidden> -> <hidden>" in text and "- wifi.gone" in text
    assert "+ wifi.ota_url = 'http://h/xiaozhi/ota/'" in text and "wifi.same (unchanged)" in text
    assert "old" not in text and "new" not in text


def test_to_json_keeps_full_values_for_the_backup_file():
    out = nvs.to_json(ITEMS)
    assert out["wifi"]["password0"] == {"type": "string", "value": "hunter2, with comma"}
    assert out["misc"]["blob"]["value"] == (bytes(range(256)) * 7).hex()


# ---- malformed images (entries rewritten with valid CRCs so the specific check fires) ----------

def _entry_offset(image, key, page=0):
    base = page * nvs.PAGE
    for i in range(nvs.ENTRIES_PER_PAGE):
        off = base + nvs.ENTRIES_OFF + i * nvs.ENTRY
        if image[off + 8:off + 8 + len(key) + 1] == key.encode() + b"\0":
            return off
    raise AssertionError(key)


def _recrc(image, off):
    image[off + 4:off + 8] = struct.pack("<I", nvs.crc32(bytes(image[off:off + 4]) + bytes(image[off + 8:off + 32])))


def test_parse_refuses_bad_page_header_crc_and_mixed_versions():
    image = bytearray(nvs.build(ITEMS, 0x4000))
    image[4] ^= 0x01                                   # sequence number changed, CRC not
    with pytest.raises(nvs.NvsError, match="header CRC"):
        nvs.parse(bytes(image))
    many = [nvs.Item("n", f"k{i}", "string", "v" * 100) for i in range(30)]
    image = bytearray(nvs.build(many, 0x4000))
    image[nvs.PAGE + 8] = nvs.VERSION1
    image[nvs.PAGE + 28:nvs.PAGE + 32] = struct.pack("<I", nvs.crc32(bytes(image[nvs.PAGE + 4:nvs.PAGE + 28])))
    with pytest.raises(nvs.NvsError, match="mixed"):
        nvs.parse(bytes(image))


@pytest.mark.parametrize("patch,match", [
    (lambda im, off: im.__setitem__(off + 2, 0), "bad entry span"),
    (lambda im, off: im.__setitem__(off + 1, 0x77), "unsupported NVS entry type"),
    (lambda im, off: im.__setitem__(off, 99), "unknown namespace index"),
])
def test_parse_refuses_structurally_bad_entries(patch, match):
    image = bytearray(nvs.build(ITEMS, 0x4000))
    off = _entry_offset(image, "output_volume")
    patch(image, off)
    _recrc(image, off)
    with pytest.raises(nvs.NvsError, match=match):
        nvs.parse(bytes(image))


def test_parse_refuses_string_payload_corruption():
    image = bytearray(nvs.build(ITEMS, 0x4000))
    off = _entry_offset(image, "ssid0")
    image[off + ENTRY_PAYLOAD] ^= 0x01
    with pytest.raises(nvs.NvsError, match="data CRC"):
        nvs.parse(bytes(image))


ENTRY_PAYLOAD = nvs.ENTRY   # the span-1 payload entry follows the header entry
