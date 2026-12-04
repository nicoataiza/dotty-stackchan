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
* ``--restore BACKUP`` writes a verified 16 MB backup back at 0x0 and reads all of it back.

The only esptool commands this tool can issue are get-security-info, flash-id, read-flash, write-flash, erase-flash
and chip-id; nothing else (write-mem, erase-region, efuse ...) is reachable. Nothing is written without an explicit
``--write`` or ``--restore``.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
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
        raise Refusal("--write needs exactly one of --backup-now or --confirm-backup <full-flash.bin>")
    if backup_now:
        return take_backup(sess, root, out)
    ota.verify_backup(confirm, sess)
    out(f"confirmed backup {confirm}: sha256 matches, 16 MB, same partition table as the device")
    return confirm


# ---- modes -----------------------------------------------------------------------------------

def show_plan(sess: Session, regions: list[Region], out, sums_sha: str = "") -> None:
    out(f"device layout: {sess.layout}")
    if sums_sha:
        out(f"image set {SUMS_FILE} sha256 {sums_sha}  (pin it with --expect-sums-sha256)")
    out("first install = erase the whole chip (Wi-Fi and settings are wiped), then write:")
    for r in regions:
        out(f"  {r.offset:#09x}  {len(r.data):>8} bytes  {r.name:<16} sha256 {r.sha256}")
    out("nothing is written until you run --write")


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


def do_write(sess: Session, images: Path, backup_now: bool, confirm: Path | None, pi_ip: str | None, root: Path, out,
             expect_sums: str | None = None) -> None:
    pi_ota_url(pi_ip)  # fail on a bad --pi-ip before touching the chip
    regions = load_regions(images, expect_sums)
    backup = require_backup(sess, backup_now, confirm, root, out)
    show_plan(sess, regions, out, sums_sha256(images))
    restore_cmd = f"flash_firmware.py --restore {backup.parent}"
    try:  # from the erase to the last read-back, anything that goes wrong leaves a half-written chip
        sess.flash.erase_all()
        for r in regions:
            sess.flash.write(r.offset, r.data)
            if sess.flash.read(r.offset, len(r.data)) != r.data:
                raise Refusal(f"read-back of {r.name} does not match")
            out(f"  wrote and verified {r.name} at {r.offset:#x}")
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
    mode.add_argument("--plan", action="store_true", help="read-only: checks, then the regions --write would write")
    mode.add_argument("--write", action="store_true", help="erase and flash the build (needs a backup, see --backup-now)")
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
        if (args.plan or args.write) and args.images is None:
            raise Refusal("--plan and --write need --images <build output directory>")
        if (args.backup_now or args.confirm_backup) and not args.write:
            raise Refusal("--backup-now / --confirm-backup only make sense with --write")
        factory = flash_factory or (lambda port, baud: GuardedFlash(port, baud))
        flash = factory(args.port or ota.detect_port(), args.baud)
        sess = open_session(flash, require_known_layout=not args.restore)
        out(f"chip OK ({ota.EXPECTED_CHIP}), flash encryption and secure boot off, 16 MB, layout {sess.layout}")
        if args.plan:
            show_plan(sess, load_regions(args.images, args.expect_sums_sha256), out, sums_sha256(args.images))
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
