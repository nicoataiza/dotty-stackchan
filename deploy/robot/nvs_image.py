"""Read and rebuild ESP-IDF NVS partition images (plain, unencrypted), standard library only for
parsing; generation delegates to Espressif's `esp-idf-nvs-partition-gen`.

Used by set_ota_url.py. Parsing is strict: any CRC error, unknown entry type or inconsistent blob makes it
raise NvsError, because dropping an entry silently would lose device settings. AI-drafted (Claude Sonnet 5.5);
human review pending.
"""
from __future__ import annotations

import csv
import io
import os
import struct
import sys
import tempfile
import zlib
from dataclasses import dataclass

PAGE = 4096
HEADER = 32
ENTRY = 32
BITMAP_OFF, ENTRIES_OFF, ENTRIES_PER_PAGE = 32, 64, 126
STATE_UNINIT, STATE_ACTIVE, STATE_FULL, STATE_FREEING = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFC, 0xFFFFFFF8
VERSION1, VERSION2 = 0xFF, 0xFE
INT_TYPES = {0x01: ("u8", "<B"), 0x11: ("i8", "<b"), 0x02: ("u16", "<H"), 0x12: ("i16", "<h"),
             0x04: ("u32", "<I"), 0x14: ("i32", "<i"), 0x08: ("u64", "<Q"), 0x18: ("i64", "<q")}
T_STR, T_BLOB, T_BLOB_DATA, T_BLOB_IDX = 0x21, 0x41, 0x42, 0x48
# Keys whose values must never be printed (kept only in the backup files).
SECRET_NAME_PARTS = ("pass", "pwd", "psk", "secret", "token", "key")


class NvsError(ValueError):
    """The image is not a plain, intact NVS partition (or cannot be rebuilt faithfully)."""


@dataclass(frozen=True)
class Item:
    ns: str
    key: str
    type: str          # u8..i64, string, blob
    value: object      # int | str | bytes


def crc32(data: bytes) -> int:
    return zlib.crc32(data, 0xFFFFFFFF) & 0xFFFFFFFF


def _cstr(raw: bytes) -> str:
    return raw.split(b"\0", 1)[0].decode("utf-8", "strict")


def parse(image: bytes) -> tuple[list[Item], int]:
    """Items of the image (namespaces resolved) and the NVS version byte (0xFE = v2)."""
    if len(image) % PAGE or len(image) < 3 * PAGE:
        raise NvsError(f"NVS image size {len(image)} is not a multiple of 4096 (>= 3 pages)")
    pages = []
    version = None
    for off in range(0, len(image), PAGE):
        page = image[off:off + PAGE]
        state, seq, ver = struct.unpack_from("<IIB", page, 0)
        if state == STATE_UNINIT and page == b"\xff" * PAGE:
            continue
        if state not in (STATE_ACTIVE, STATE_FULL, STATE_FREEING):
            raise NvsError(f"page at {off:#x} has state {state:#x}: not a plain NVS page (encrypted or corrupt?)")
        if struct.unpack_from("<I", page, 28)[0] != crc32(page[4:28]):
            raise NvsError(f"page header CRC mismatch at {off:#x}: not a plain NVS page (encrypted or corrupt?)")
        if ver not in (VERSION1, VERSION2):
            raise NvsError(f"unknown NVS page version {ver:#x} at {off:#x}")
        version = ver if version is None else version
        if ver != version:
            raise NvsError("mixed NVS page versions")
        pages.append((seq, page))
    if not pages:
        raise NvsError("no NVS pages found: the partition is blank")
    pages.sort(key=lambda p: p[0])

    namespaces: dict[int, str] = {}
    values: dict[tuple, tuple] = {}      # (ns_idx, key) -> (type, value) for non-blob-v2
    chunks: dict[tuple, dict[int, bytes]] = {}
    index: dict[tuple, tuple[int, int, int]] = {}
    for _, page in pages:
        bitmap = page[BITMAP_OFF:BITMAP_OFF + 32]
        i = 0
        while i < ENTRIES_PER_PAGE:
            state = (bitmap[i // 4] >> ((i % 4) * 2)) & 3
            if state != 2:                       # empty (3) or erased (0)
                i += 1
                continue
            off = ENTRIES_OFF + i * ENTRY
            raw = page[off:off + ENTRY]
            ns, typ, span, chunk_idx, crc = struct.unpack_from("<BBBBI", raw, 0)
            if span < 1 or i + span > ENTRIES_PER_PAGE:
                raise NvsError(f"bad entry span {span} at page entry {i}")
            if crc != crc32(raw[0:4] + raw[8:32]):
                raise NvsError(f"entry CRC mismatch at page entry {i}")
            key = _cstr(raw[8:24])
            data = raw[24:32]
            payload = b""
            if span > 1:
                payload = page[off + ENTRY:off + span * ENTRY]
            if ns == 0 and typ == 0x01:
                namespaces[data[0]] = key
            elif typ in INT_TYPES:
                name, fmt = INT_TYPES[typ]
                values[(ns, key)] = (name, struct.unpack_from(fmt, data, 0)[0])
            elif typ in (T_STR, T_BLOB):
                size, _, dcrc = struct.unpack_from("<HHI", data, 0)
                body = payload[:size]
                if len(body) != size or crc32(body) != dcrc:
                    raise NvsError(f"data CRC mismatch for {key!r}")
                if typ == T_STR:
                    values[(ns, key)] = ("string", _cstr(body))
                else:
                    values[(ns, key)] = ("blob", bytes(body))
            elif typ == T_BLOB_DATA:
                size, _, dcrc = struct.unpack_from("<HHI", data, 0)
                body = payload[:size]
                if len(body) != size or crc32(body) != dcrc:
                    raise NvsError(f"blob chunk CRC mismatch for {key!r}")
                chunks.setdefault((ns, key), {})[chunk_idx] = bytes(body)
            elif typ == T_BLOB_IDX:
                size, count, start = struct.unpack_from("<IBB", data, 0)
                index[(ns, key)] = (size, count, start)
            else:
                raise NvsError(f"unsupported NVS entry type {typ:#x} for {key!r}")
            i += span

    for (ns, key), (size, count, start) in index.items():
        parts = chunks.get((ns, key), {})
        wanted = [start + n for n in range(count)]
        if any(c not in parts for c in wanted):
            raise NvsError(f"blob {key!r} is missing chunks")
        body = b"".join(parts[c] for c in wanted)
        if len(body) != size:
            raise NvsError(f"blob {key!r} has {len(body)} bytes, index says {size}")
        values[(ns, key)] = ("blob", body)
    orphan = set(chunks) - set(index)
    if orphan:
        raise NvsError(f"blob data without index: {sorted(k for _, k in orphan)}")

    items = []
    for (ns, key), (typ, value) in values.items():
        if ns not in namespaces:
            raise NvsError(f"entry {key!r} refers to unknown namespace index {ns}")
        items.append(Item(namespaces[ns], key, typ, value))
    return sorted(items, key=lambda it: (it.ns, it.key)), version


def build(items: list[Item], size: int, version: int = VERSION2) -> bytes:
    """A fresh NVS image of `size` bytes holding exactly `items`, made by Espressif's generator."""
    if size % PAGE or size < 3 * PAGE:
        raise NvsError(f"NVS partition size {size:#x} must be a multiple of 4096 and >= 0x3000")
    from esp_idf_nvs_partition_gen import nvs_partition_gen as gen
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(["key", "type", "encoding", "value"])
    current = None
    for it in sorted(items, key=lambda x: (x.ns, x.key)):
        for text in (it.ns, it.key) + ((it.value,) if it.type == "string" else ()):
            if "\n" in text or "\r" in text or "\0" in text:
                raise NvsError("control characters in an NVS name or string cannot be regenerated safely")
        if it.key.startswith("#") or it.ns.startswith("#"):
            raise NvsError("NVS names starting with '#' cannot be regenerated safely")
        if it.ns != current:
            writer.writerow([it.ns, "namespace", "", ""])
            current = it.ns
        if it.type == "string":
            writer.writerow([it.key, "data", "string", it.value])
        elif it.type == "blob":
            writer.writerow([it.key, "data", "hex2bin", it.value.hex()])
        else:
            writer.writerow([it.key, "data", it.type, it.value])
    with tempfile.TemporaryDirectory() as tmp:
        src, out = os.path.join(tmp, "in.csv"), "out.bin"
        with open(src, "w", encoding="utf-8") as fh:
            fh.write(buf.getvalue())
        args = type("Args", (), dict(input=src, output=out, size=hex(size), version=2 if version == VERSION2 else 1,
                                     outdir=tmp, encrypt=None, keygen=None, keyfile=None, inputkey=None,
                                     key_protect_hmac=False))()
        saved = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()      # the generator is chatty
        try:
            gen.generate(args)
        except (SystemExit, Exception) as exc:     # the generator exits or raises depending on the error
            detail = sys.stderr.getvalue().strip().splitlines()[:1] or [str(exc)]
            raise NvsError("NVS generator rejected the entries: " + detail[0]) from exc
        finally:
            sys.stdout, sys.stderr = saved
        with open(os.path.join(tmp, out), "rb") as fh:
            image = fh.read()
    if len(image) != size:
        raise NvsError(f"generated image is {len(image)} bytes, expected {size}")
    return image


def is_secret(item: Item) -> bool:
    name = item.key.lower()
    return item.type in ("string", "blob") and any(p in name for p in SECRET_NAME_PARTS)


def redacted(item: Item, reveal: tuple[tuple[str, str], ...] = (), plain: bool = True) -> str:
    """Printable value. `reveal` names are shown as-is. Otherwise: with plain=False nothing is shown;
    with plain=True integers and non-secret strings are shown, secret-looking strings are redacted and
    blobs show only their length."""
    if (item.ns, item.key) in reveal:
        return repr(item.value)
    if not plain:
        return "<hidden>"
    if is_secret(item):
        return "<redacted>"
    if item.type == "blob":
        return f"<blob {len(item.value)} bytes>"
    if item.type == "string":
        return repr(item.value)
    return str(item.value)


def to_json(items: list[Item]) -> dict:
    """{namespace: {key: {"type", "value"}}} with the full, unredacted values (backup files only)."""
    out: dict = {}
    for it in items:
        value = it.value.hex() if it.type == "blob" else it.value
        out.setdefault(it.ns, {})[it.key] = {"type": it.type, "value": value}
    return out


def diff(before: list[Item], after: list[Item], reveal: tuple[tuple[str, str], ...] = ()) -> list[str]:
    """Human-readable key diff; every value is hidden except those named in `reveal`."""
    b = {(i.ns, i.key): i for i in before}
    a = {(i.ns, i.key): i for i in after}
    lines = []
    for k in sorted(set(a) | set(b)):
        name = f"{k[0]}.{k[1]}"
        if k not in b:
            lines.append(f"+ {name} = {redacted(a[k], reveal, False)}")
        elif k not in a:
            lines.append(f"- {name}")
        elif a[k] != b[k]:
            lines.append(f"~ {name}: {redacted(b[k], reveal, False)} -> {redacted(a[k], reveal, False)}")
        else:
            lines.append(f"  {name} (unchanged)")
    return lines
