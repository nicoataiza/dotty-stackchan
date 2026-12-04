#!/usr/bin/env python3
"""Flash the locally built Nous-Girl firmware onto a stock StackChan over USB, with a verified backup
first and a one-command restore. Same guards as set_ota_url.py. AI-drafted (Claude Sonnet 5.5); human review pending.

Run on the workstation with the robot on USB-C. No system installs:

    uv run --with esptool deploy/robot/flash_firmware.py --plan  --images ~/stackchan-fw-build/out/<build>
    uv run --with esptool deploy/robot/flash_firmware.py --write --images <same dir> --backup-now --pi-ip <PI_IP>
    uv run --with esptool deploy/robot/flash_firmware.py --restore ~/stackchan-robot-backup/<ts>     # undo

* ``--plan`` is read-only: chip / encryption / layout checks, then every region it would write.
* ``--write`` needs a full-flash backup that this very run takes (``--backup-now``: full read, written
  mode 600 with a sha256 sidecar, re-read from disk) or ``--confirm-backup FULL_FLASH_BIN`` whose sha256 file matches,
  whose size is the device's and whose partition table equals the device's. It then erases the chip (the documented
  first install: Wi-Fi and settings are wiped), writes bootloader, partition table, otadata, app and assets at the
  offsets of the ``16m_hg36`` layout, reads every region back and compares byte for byte.
* ``--update`` is the no-erase mode for a robot that already runs the ``16m_hg36`` layout (a later build of the same
  firmware). It refuses unless the device layout is ``16m_hg36`` and ``otadata`` (read from the device) says the boot
  slot is ``ota_0``; it takes the same backup gate, then writes ONLY the app at 0x20000 (and the assets only when they
  differ from the device's), reads each back, and checks that NVS, otadata and phy_init are byte-identical afterwards.
  Wi-Fi and the server URL are kept. ``--plan`` prints which of the two modes applies to the device.
* ``--restore BACKUP`` writes a verified 16 MB backup back at 0x0 and reads all of it back.

The only esptool commands this tool can issue are get-security-info, flash-id, read-flash, write-flash, erase-flash
and chip-id; nothing else (write-mem, erase-region, efuse ...) is reachable. Nothing is written without an explicit
``--write``, ``--update`` or ``--restore``. ``--plan`` and refusals leave the chip in ROM download mode:
press reset or replug USB-C afterwards to start the robot again.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import struct
import subprocess
import sys
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import set_ota_url as ota  # noqa: E402

Refusal = ota.Refusal

FLASH_SIZE = 16 * 1024 * 1024
PORT_OTA = 8003
BOOT_MAGIC = 0xE9
ESPTOOL_ALLOWED = ("get-security-info", "flash-id", "read-flash", "write-flash", "erase-flash", "chip-id")
# sha256 of the 0xC00 partition-table bytes of the owner's stock V1.6.2 robot (backup 20261204-011757).
STOCK_TABLE_SHA256 = "48da0866f56d9d8eb1fe786412984d8f1a4a01b3f13f965621fcb916761e1a4b"
STOCK, NOUS, UNKNOWN = "stock-v1.6.2", "nous-girl-16m_hg36", "unknown"
# partitions/v2/16m_hg36.csv of nous-girl firmware-src/v3.6.7-dj7: label -> (type, subtype, offset, size)
NOUS_LAYOUT = {
    "nvs": (0x01, 0x02, 0x9000, 0x4000), "otadata": (0x01, 0x00, 0xD000, 0x2000),
    "phy_init": (0x01, 0x01, 0xF000, 0x1000), "ota_0": (0x00, 0x10, 0x20000, 0x570000),
    "ota_1": (0x00, 0x11, 0x590000, 0x570000), "assets": (0x01, 0x82, 0xB00000, 0x500000),
}
# name, file inside the build directory, partition label whose offset it goes to (None = fixed offset)
BOOTLOADER_OFFSET, BOOTLOADER_MAX = 0x0, ota.PT_OFFSET
IMAGES = (
    ("bootloader", "bootloader/bootloader.bin", None),
    ("partition-table", "partition_table/partition-table.bin", None),
    ("otadata", "ota_data_initial.bin", "otadata"),
    ("app", "xiaozhi.bin", "ota_0"),
    ("assets", "generated_assets.bin", "assets"),
)
SUMS_FILE = "SHA256SUMS"
# esp_ota_select_entry_t x2 (one per 4 KB sector of otadata): ota_seq, seq_label[20], ota_state, crc32(ota_seq).
OTADATA_SIZE, OTA_SECTOR = 0x2000, 0x1000
OTA_STATE_OK = (0xFFFFFFFF, 2)  # UNDEFINED, VALID; NEW / PENDING_VERIFY / INVALID / ABORTED are "unsure"
KEEP_START, KEEP_END = 0x9000, 0x10000  # nvs, otadata, phy_init: an update must leave these byte-identical


@dataclass(frozen=True)
class Region:
    name: str
    offset: int
    data: bytes

    @property
    def sha256(self) -> str:
        return ota.sha256_hex(self.data)


@dataclass
class Session:
    flash: object
    table_raw: bytes
    flash_size: int
    layout: str


# ---- flash access -----------------------------------------------------------------------------

class GuardedFlash(ota.EsptoolFlash):
    """EsptoolFlash that can only issue the six commands this tool needs, plus a chip erase."""

    def _esptool(self, *args: str, **kw) -> str:
        if not args or args[0] not in ESPTOOL_ALLOWED:
            raise Refusal(f"esptool command {args[:1]} is not permitted in this tool")
        return super()._esptool(*args, **kw)

    def erase_all(self) -> None:
        self._esptool("erase-flash")


# ---- pure helpers -------------------------------------------------------------------------------

def table_layout(raw: bytes) -> str:
    """Which known partition table these 0xC00 bytes are; never raises."""
    if ota.sha256_hex(raw) == STOCK_TABLE_SHA256:
        return STOCK
    try:
        found = {p.label: (p.type, p.subtype, p.offset, p.size) for p in ota.parse_partition_table(raw)}
    except Refusal:
        return UNKNOWN
    return NOUS if found == NOUS_LAYOUT else UNKNOWN


def check_secure_boot(text: str) -> None:
    if re.search(r"Secure Boot:\s*Enabled", text):
        raise Refusal("secure boot is ENABLED; this tool will not write to this device")


def pi_ota_url(pi_ip: str | None) -> str:
    if pi_ip is None:
        return f"http://<PI_IP>:{PORT_OTA}/xiaozhi/ota/"
    return ota.validate_url(f"http://{pi_ip}:{PORT_OTA}/xiaozhi/ota/")


def read_sums(directory: Path) -> dict[str, str]:
    sums = directory / SUMS_FILE
    if not sums.is_file():
        raise Refusal(f"{directory} has no {SUMS_FILE}; refusing images that were not recorded by the build")
    out = {}
    for line in sums.read_text().splitlines():
        digest, _, name = line.strip().partition("  ")
        if len(digest) == 64 and name:
            out[name.strip()] = digest
    return out


def sums_sha256(directory: Path) -> str:
    """sha256 of the build's SHA256SUMS file: one value that stands for the whole image set. Pin it with
    --expect-sums-sha256 (the value printed by --plan and recorded in docs/nous-girl-firmware.md)."""
    return ota.sha256_hex((directory / SUMS_FILE).read_bytes())


def load_regions(directory: Path, expect_sums_sha256: str | None = None) -> list[Region]:
    """The five images of one build, every file checked against SHA256SUMS, the partition table against the
    documented layout, sizes against their partitions and the image headers. Sorted by offset, no overlap.
    With ``expect_sums_sha256`` the SHA256SUMS file itself must be the pinned one."""
    if not directory.is_dir():
        raise Refusal(f"{directory} is not a directory")
    sums = read_sums(directory)
    if expect_sums_sha256 is not None and sums_sha256(directory) != expect_sums_sha256.strip().lower():
        raise Refusal(f"{SUMS_FILE} sha256 is {sums_sha256(directory)}, not the pinned {expect_sums_sha256}; refusing")
    blobs: dict[str, bytes] = {}
    for name, rel, _ in IMAGES:
        path = directory / rel
        if not path.is_file():
            raise Refusal(f"missing image {rel} in {directory}")
        data = path.read_bytes()
        if sums.get(rel) != ota.sha256_hex(data):
            raise Refusal(f"{rel} does not match its {SUMS_FILE} entry; refusing")
        if not data:
            raise Refusal(f"{rel} is empty")
        blobs[name] = data
    table = blobs["partition-table"]
    if len(table) != ota.PT_SIZE or table_layout(table) != NOUS:
        raise Refusal("the build's partition table is not the documented 16m_hg36 layout; refusing")
    for name in ("bootloader", "app"):
        if blobs[name][0] != BOOT_MAGIC:
            raise Refusal(f"{name} image has no ESP image header (0xE9)")
        if blobs[name][3] >> 4 != 0x4:  # high nibble of the flash-size/frequency byte: 0x4 = 16 MB
            raise Refusal(f"{name} image is not built for 16 MB flash")
    if len(blobs["bootloader"]) > BOOTLOADER_MAX:
        raise Refusal("bootloader image is larger than the space before the partition table")
    parts = {label: (off, size) for label, (_, _, off, size) in NOUS_LAYOUT.items()}
    regions = [Region("bootloader", BOOTLOADER_OFFSET, blobs["bootloader"]), Region("partition-table", ota.PT_OFFSET, table)]
    for name, _, label in IMAGES:
        if label is None:
            continue
        offset, size = parts[label]
        if len(blobs[name]) > size:
            raise Refusal(f"{name} image ({len(blobs[name])} bytes) does not fit its {label} partition ({size})")
        regions.append(Region(name, offset, blobs[name]))
    regions.sort(key=lambda r: r.offset)
    for a, b in zip(regions, regions[1:]):
        if a.offset + len(a.data) > b.offset:
            raise Refusal(f"{a.name} overlaps {b.name}")
    return regions


def boot_slot(raw: bytes) -> str:
    """The OTA slot the bootloader boots, from the 8 KB of otadata. Blank otadata (a fresh flash) boots ota_0.
    Refuses anything it is not sure about: wrong size, a half-written or corrupt entry, equal or zero sequence
    numbers, or a selected image that is not marked valid."""
    if len(raw) != OTADATA_SIZE:
        raise Refusal(f"otadata read is {len(raw)} bytes, expected {OTADATA_SIZE}")
    valid = []
    for i in range(0, OTADATA_SIZE, OTA_SECTOR):
        entry = raw[i:i + 32]
        if entry == b"\xff" * 32:
            continue  # blank sector
        seq, _, state, crc = struct.unpack("<I20sII", entry)
        if seq == 0xFFFFFFFF or zlib.crc32(struct.pack("<I", seq), 0xFFFFFFFF) != crc:
            raise Refusal(f"otadata sector {i // OTA_SECTOR} is neither blank nor a valid entry; cannot tell the boot slot")
        valid.append((seq, state))
    if not valid:
        return "ota_0"
    seq, state = max(valid)
    if len(valid) == 2 and valid[0][0] == valid[1][0] or seq == 0:
        raise Refusal("otadata sequence numbers are ambiguous; cannot tell the boot slot")
    if state not in OTA_STATE_OK:
        raise Refusal(f"otadata marks the selected image state {state}, not valid; cannot trust the boot slot")
    return "ota_0" if (seq - 1) % 2 == 0 else "ota_1"


def update_regions(sess: Session, regions: list[Region]) -> tuple[str, list[Region]]:
    """The boot slot and what --update would write, or a Refusal: needs the 16m_hg36 layout and ota_0 as the boot slot. The app is
    always written; the assets only when the device's copy differs."""
    if sess.layout != NOUS:
        raise Refusal(f"--update needs the device to already run the 16m_hg36 layout (it is {sess.layout}); "
                      "use --write for the first install")
    slot = boot_slot(sess.flash.read(NOUS_LAYOUT["otadata"][2], OTADATA_SIZE))
    if slot != "ota_0":
        raise Refusal(f"the boot slot is {slot}, not ota_0; --update only writes ota_0")
    by_name = {r.name: r for r in regions}
    todo = [by_name["app"]]
    assets = by_name["assets"]
    if sess.flash.read(assets.offset, len(assets.data)) != assets.data:
        todo.append(assets)
    return slot, todo


# ---- session ---------------------------------------------------------------------------------

def open_session(flash, *, require_known_layout: bool) -> Session:
    """Chip is an ESP32-S3, flash encryption and secure boot off, 16 MB flash, partition table readable."""
    text = flash.security_info()
    ota.check_security(text)
    check_secure_boot(text)
    size = flash.flash_size()
    if size != FLASH_SIZE:
        raise Refusal(f"flash is {size} bytes; this tool only handles the 16 MB StackChan")
    raw = flash.read(ota.PT_OFFSET, ota.PT_SIZE)
    layout = table_layout(raw)
    if require_known_layout and layout == UNKNOWN:
        raise Refusal("the device's partition table is neither the stock V1.6.2 table nor the Nous-Girl one; refusing")
    return Session(flash, raw, size, layout)


# ---- backup ----------------------------------------------------------------------------------

def take_backup(sess: Session, root: Path, out, now=time.strftime) -> Path:
    """Full 16 MB read into a new directory (700) with sha256 sidecars (600), then re-read from disk and compared.
    Returns the path of full-flash.bin."""
    os.umask(0o077)
    full = sess.flash.read(0, sess.flash_size)
    if len(full) != sess.flash_size or full[ota.PT_OFFSET:ota.PT_OFFSET + ota.PT_SIZE] != sess.table_raw:
        raise Refusal("full-flash read is inconsistent with the partition table; not keeping it")
    if sess.flash.read(0, ota.PT_OFFSET + ota.PT_SIZE) != full[:ota.PT_OFFSET + ota.PT_SIZE]:
        raise Refusal("two reads of the first flash sectors differ (is the robot still running?); retry")
    dest = root / now("%Y%m%d-%H%M%S")
    dest.mkdir(parents=True, mode=0o700, exist_ok=False)
    digest = ota.sha256_hex(full)
    ota.write_private(dest / "full-flash.bin", full)
    ota.write_private(dest / "full-flash.bin.sha256", f"{digest}  full-flash.bin\n".encode())
    ota.write_private(dest / "partition-table.bin", sess.table_raw)
    ota.write_private(dest / "partition-table.bin.sha256", f"{ota.sha256_hex(sess.table_raw)}  partition-table.bin\n".encode())
    ota.write_private(dest / "meta.json", json.dumps({"flash_size": sess.flash_size, "layout": sess.layout}).encode())
    if ota.sha256_hex((dest / "full-flash.bin").read_bytes()) != digest:
        raise Refusal("the backup file on disk does not match what was read; refusing")
    out(f"full backup written and re-verified: {dest / 'full-flash.bin'}  sha256 {digest}")
    return dest / "full-flash.bin"


def require_backup(sess: Session, backup_now: bool, confirm: Path | None, root: Path, out) -> Path:
    """The write gate: exactly one of a backup taken now, or a confirmed one that is the device's."""
    if backup_now == (confirm is not None):
        raise Refusal("--write and --update need exactly one of --backup-now or --confirm-backup <full-flash.bin>")
    if backup_now:
        return take_backup(sess, root, out)
    ota.verify_backup(confirm, sess)
    out(f"confirmed backup {confirm}: sha256 matches, 16 MB, same partition table as the device")
    return confirm


# ---- modes -----------------------------------------------------------------------------------

def show_plan(sess: Session, regions: list[Region], out, sums_sha: str = "", *, footer: bool = True,
              update: bool = False) -> None:
    out(f"device layout: {sess.layout}")
    if sums_sha:
        out(f"image set {SUMS_FILE} sha256 {sums_sha}  (pin it with --expect-sums-sha256)")
    out("update = NO erase; Wi-Fi, server URL and settings are kept; writes only:" if update else
        "first install = erase the whole chip (Wi-Fi and settings are wiped), then write:")
    for r in regions:
        out(f"  {r.offset:#09x}  {len(r.data):>8} bytes  {r.name:<16} sha256 {r.sha256}")
    if footer:
        out("nothing is written until you run --update" if update else "nothing is written until you run --write")


def show_mode_plan(sess: Session, regions: list[Region], out, sums_sha: str) -> None:
    """--plan: report which flash mode applies to this device and what it would write."""
    try:
        slot, todo = update_regions(sess, regions)
    except Refusal as exc:
        if sess.layout != NOUS:
            out("mode: first install (--write)")
            show_plan(sess, regions, out, sums_sha)
            return
        out(f"mode: --update is NOT possible here: {exc}")
        show_plan(sess, regions, out, sums_sha)
        out("(--write would erase the chip including Wi-Fi and settings; do not use it on a robot that is set up)")
        return
    out(f"mode: update (--update --backup-now): the robot runs the 16m_hg36 layout and otadata says boot slot {slot}")
    show_plan(sess, todo, out, sums_sha, footer=False, update=True)
    for r in regions:
        if r.name in ("app", "assets") and r not in todo:
            out(f"  {r.name}: the device already holds exactly these bytes; not written")
    out("  never written in update mode: bootloader, partition table, otadata, NVS (0x9000)")
    out("nothing is written until you run --update")


def undo_hint(layout: str, backup_dir: Path) -> str:
    what = {STOCK: "stock firmware back"}.get(layout, "the firmware that was on the robot before this run back")
    return f"  Undo ({what}): flash_firmware.py --restore {backup_dir}"


def next_steps(pi_ip: str | None, backup_dir: Path, layout: str, out) -> None:
    url = pi_ota_url(pi_ip)
    out("Flashed and verified. The robot is rebooting into Nous-Girl firmware. Next:")
    out("  1. Wi-Fi: she starts a hotspot named Xiaozhi-XXXX (no password). Join it from a phone, open http://192.168.4.1,")
    out("     pick your 2.4 GHz home Wi-Fi, enter the password, Connect. She restarts.")
    out(f"  2. Server: hold the screen 1.5 s > Server > type {url} > Save + restart")
    out("     (the setup page's Advanced tab > Custom OTA URL does the same).")
    out("  3. On the Pi: docker logs -f xiaozhi-esp32-server   (expect the OTA POST, then a WebSocket hello, then the MCP tools/list)")
    out("  4. On the Pi, tell the stack which firmware this is:  deploy/pi/set-firmware.sh nous-girl")
    out(undo_hint(layout, backup_dir))
    if layout != STOCK:
        out("  The original stock backup is ~/stackchan-robot-backup/20261204-011757 (restore it with the same command).")


def write_verified(sess: Session, r: Region, out) -> None:
    sess.flash.write(r.offset, r.data)
    if sess.flash.read(r.offset, len(r.data)) != r.data:
        raise Refusal(f"read-back of {r.name} does not match")
    out(f"  wrote and verified {r.name} at {r.offset:#x}")


def do_update(sess: Session, images: Path, backup_now: bool, confirm: Path | None, root: Path, out,
              expect_sums: str | None = None) -> None:
    """App-only flash with no erase: see the module docstring. Every check runs before the backup and the first write."""
    regions = load_regions(images, expect_sums)
    _, todo = update_regions(sess, regions)
    backup = require_backup(sess, backup_now, confirm, root, out)
    show_plan(sess, todo, out, sums_sha256(images), footer=False, update=True)
    restore_cmd = f"flash_firmware.py --restore {backup.parent}"
    kept = sess.flash.read(KEEP_START, KEEP_END - KEEP_START)
    try:  # from the first write on, a failure can leave the app half-written
        for r in todo:
            write_verified(sess, r, out)
        if sess.flash.read(KEEP_START, KEEP_END - KEEP_START) != kept:
            raise Refusal("NVS / otadata / phy_init changed during the update")
        out("  NVS, otadata and phy_init are byte-identical to before: settings kept")
    except (Refusal, subprocess.TimeoutExpired, OSError) as exc:
        raise Refusal(f"{exc}. The app may be half-written; it stays in the bootloader. Restore NOW: {restore_cmd}") from exc
    try:
        sess.flash.reset()
    except (Refusal, subprocess.TimeoutExpired, OSError) as exc:
        raise Refusal(f"everything was written and verified, but the reboot failed ({exc}); unplug and replug USB-C") from exc
    out("Updated and verified. The robot is rebooting with Wi-Fi and the server URL unchanged.")
    out(undo_hint(sess.layout, backup.parent))


def do_write(sess: Session, images: Path, backup_now: bool, confirm: Path | None, pi_ip: str | None, root: Path, out,
             expect_sums: str | None = None) -> None:
    pi_ota_url(pi_ip)  # fail on a bad --pi-ip before touching the chip
    regions = load_regions(images, expect_sums)
    backup = require_backup(sess, backup_now, confirm, root, out)
    show_plan(sess, regions, out, sums_sha256(images), footer=False)
    restore_cmd = f"flash_firmware.py --restore {backup.parent}"
    try:  # from the erase to the last read-back, anything that goes wrong leaves a half-written chip
        sess.flash.erase_all()
        for r in regions:
            write_verified(sess, r, out)
    except (Refusal, subprocess.TimeoutExpired, OSError) as exc:
        raise Refusal(f"{exc}. The chip may be half-written; it stays in the bootloader. Restore NOW: {restore_cmd}") from exc
    try:
        sess.flash.reset()
    except (Refusal, subprocess.TimeoutExpired, OSError) as exc:
        raise Refusal(f"everything was written and verified, but the reboot failed ({exc}); unplug and replug USB-C") from exc
    next_steps(pi_ip, backup.parent, sess.layout, out)


def do_restore(sess: Session, backup: Path, out) -> None:
    path = backup / "full-flash.bin" if backup.is_dir() else backup
    check_restore_file(path, sess.flash_size)
    data = path.read_bytes()
    out(f"restoring {path} ({len(data)} bytes; backup layout {table_layout(data[ota.PT_OFFSET:ota.PT_OFFSET + ota.PT_SIZE])}, device layout {sess.layout})")
    try:
        sess.flash.write(0, data)
        if sess.flash.read(0, len(data)) != data:
            raise Refusal("read-back after restoring does not match")
        sess.flash.reset()
    except (Refusal, subprocess.TimeoutExpired, OSError) as exc:
        raise Refusal(f"{exc}; the device is NOT restored. Retry --restore (the chip stays in the bootloader)") from exc
    out("restored and verified byte for byte. The robot is rebooting into the backed-up firmware.")


def check_restore_file(path: Path, flash_size: int) -> None:
    """A restore image must exist, match its sha256 sidecar, fill the flash and start like a bootable image
    with a valid partition table. (The device's own table is deliberately not compared: after a bad flash it is
    the thing being repaired.)"""
    if not path.is_file():
        raise Refusal(f"backup {path} does not exist")
    sidecar = path.with_name(path.name + ".sha256")
    if not sidecar.is_file():
        raise Refusal(f"missing {sidecar.name}; refusing to trust the backup")
    data = path.read_bytes()
    if sidecar.read_text().split()[:1] != [ota.sha256_hex(data)]:
        raise Refusal("backup sha256 does not match its .sha256 file; refusing")
    if len(data) != flash_size:
        raise Refusal(f"backup is {len(data)} bytes but this device has {flash_size}; wrong device or truncated")
    if data[0] != BOOT_MAGIC:
        raise Refusal("backup does not start with a bootloader image; refusing")
    ota.parse_partition_table(data[ota.PT_OFFSET:ota.PT_OFFSET + ota.PT_SIZE])


def main(argv=None, flash_factory=None, out=print, root: Path | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true", help="read-only: checks, then which mode applies (--update or --write) and the regions it would write")
    mode.add_argument("--write", action="store_true", help="erase and flash the build (needs a backup, see --backup-now)")
    mode.add_argument("--update", action="store_true", help="no erase: write only the app (and changed assets), keep Wi-Fi and settings")
    mode.add_argument("--restore", metavar="BACKUP", type=Path, help="write a verified full backup (dir or full-flash.bin) back at 0x0")
    ap.add_argument("--images", type=Path, help="build output directory holding the five images and SHA256SUMS")
    ap.add_argument("--backup-now", action="store_true", help="take and verify a full backup in this run")
    ap.add_argument("--confirm-backup", metavar="FULL_FLASH_BIN", type=Path, help="an existing backup of THIS device")
    ap.add_argument("--expect-sums-sha256", metavar="HEX", help="refuse unless the image set's SHA256SUMS has this sha256 (see --plan)")
    ap.add_argument("--pi-ip", help="your Pi's address, only used to print the Settings > Server line")
    ap.add_argument("--port")
    ap.add_argument("--baud", type=int)
    args = ap.parse_args(argv)
    try:
        if (args.plan or args.write or args.update) and args.images is None:
            raise Refusal("--plan, --write and --update need --images <build output directory>")
        if (args.backup_now or args.confirm_backup) and not (args.write or args.update):
            raise Refusal("--backup-now / --confirm-backup only make sense with --write or --update")
        factory = flash_factory or (lambda port, baud: GuardedFlash(port, baud))
        flash = factory(args.port or ota.detect_port(), args.baud)
        sess = open_session(flash, require_known_layout=not args.restore)
        out(f"chip OK ({ota.EXPECTED_CHIP}), flash encryption and secure boot off, 16 MB, layout {sess.layout}")
        if args.plan:
            show_mode_plan(sess, load_regions(args.images, args.expect_sums_sha256), out, sums_sha256(args.images))
        elif args.update:
            do_update(sess, args.images, args.backup_now, args.confirm_backup, root or ota.BACKUP_ROOT, out,
                      args.expect_sums_sha256)
        elif args.write:
            do_write(sess, args.images, args.backup_now, args.confirm_backup, args.pi_ip, root or ota.BACKUP_ROOT, out,
                     args.expect_sums_sha256)
        else:
            do_restore(sess, args.restore, out)
    except Refusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
