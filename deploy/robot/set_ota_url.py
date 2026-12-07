#!/usr/bin/env python3
"""Point a stock StackChan (firmware V1.6.2) at your own xiaozhi server by writing ONE NVS key,
`wifi.ota_url`, over USB. Only the NVS partition is ever written; the app firmware is never touched.

Run on the workstation with the robot on USB-C. No system installs:

    uv run --with esptool --with esp-idf-nvs-partition-gen deploy/robot/set_ota_url.py            # inspect + full backup
    uv run ... set_ota_url.py --plan http://<PI_IP>:8003/xiaozhi/ota/                              # dry run, shows key diff
    uv run ... set_ota_url.py --write http://<PI_IP>:8003/xiaozhi/ota/ --confirm-backup ~/stackchan-robot-backup/<ts>/full-flash.bin
    uv run ... set_ota_url.py --restore ~/stackchan-robot-backup/<ts>                              # put the old NVS back

Default mode is read-only: it checks the chip and that flash/NVS encryption are off, reads the partition table, writes a full
flash backup (+ NVS alone, sha256 files, parsed NVS JSON; mode 600, directory 700) and prints the current `wifi.ota_url`.
Wi-Fi passwords are never printed. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nvs_image as nvs  # noqa: E402

DEFAULT_URL = "https://api.tenclass.net/xiaozhi/ota/"
OTA_KEY = ("wifi", "ota_url")
URL_SUFFIX = "/xiaozhi/ota/"
EXPECTED_CHIP = "ESP32-S3"
PT_OFFSET, PT_SIZE = 0x8000, 0xC00
BACKUP_ROOT = Path.home() / "stackchan-robot-backup"
TYPE_APP, TYPE_DATA, SUBTYPE_NVS, SUBTYPE_NVS_KEYS = 0x00, 0x01, 0x02, 0x04


class Refusal(RuntimeError):
    """A safety check failed; nothing was (further) written."""


@dataclass(frozen=True)
class Partition:
    label: str
    type: int
    subtype: int
    offset: int
    size: int
    flags: int


# ---- pure helpers -----------------------------------------------------------------------

def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def validate_url(url: str) -> str:
    """The URL the firmware will accept: absolute http(s), <= 255 ASCII bytes, host, sane port, ends /xiaozhi/ota/."""
    if not url.isascii() or len(url) > 255 or re.search(r"\s", url):
        raise Refusal("URL must be ASCII, <= 255 bytes, no whitespace")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise Refusal("URL must be absolute http:// or https:// with a host")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise Refusal("URL must not contain credentials, a query or a fragment")
    try:
        port = parts.port
    except ValueError:
        port = 0
    if port == 0:
        raise Refusal("URL port must be 1-65535")
    if not url.endswith(URL_SUFFIX):
        raise Refusal(f"URL must end with {URL_SUFFIX} (trailing slash required)")
    return url


def parse_partition_table(raw: bytes) -> list[Partition]:
    """Entries of an ESP-IDF partition table (0xC00 bytes read from 0x8000); verifies the MD5 entry if present."""
    parts, off = [], 0
    while off + 32 <= len(raw):
        entry = raw[off:off + 32]
        if entry[:2] == b"\xeb\xeb":
            if hashlib.md5(raw[:off]).digest() != entry[16:32]:
                raise Refusal("partition table MD5 mismatch (corrupt or not a partition table)")
            return parts
        if entry == b"\xff" * 32:
            break
        if entry[:2] != b"\xaa\x50":
            raise Refusal(f"bad partition table entry magic at +{off:#x}")
        _, ptype, sub, poff, psize, label, flags = struct.unpack("<2sBBII16sI", entry)
        parts.append(Partition(label.split(b"\0")[0].decode("ascii", "replace"), ptype, sub, poff, psize, flags))
        off += 32
    if not parts:
        raise Refusal("no partition table found at 0x8000")
    return parts


def find_nvs(parts: list[Partition]) -> Partition:
    """The single plain NVS partition; refuses NVS encryption, flash-encrypted flags and ambiguity."""
    if any(p.type == TYPE_DATA and p.subtype == SUBTYPE_NVS_KEYS for p in parts):
        raise Refusal("an nvs_keys partition exists: NVS encryption is on; refusing")
    cands = [p for p in parts if p.type == TYPE_DATA and p.subtype == SUBTYPE_NVS]
    if len(cands) != 1:
        raise Refusal(f"expected exactly one NVS partition, found {len(cands)}")
    nvs_part = cands[0]
    if nvs_part.flags & 1:
        raise Refusal("the NVS partition is flagged encrypted; refusing")
    if nvs_part.size % nvs.PAGE or nvs_part.size < 3 * nvs.PAGE or nvs_part.offset % 0x1000:
        raise Refusal(f"unusable NVS partition geometry offset={nvs_part.offset:#x} size={nvs_part.size:#x}")
    return nvs_part


def check_security(text: str) -> None:
    """Abort unless the chip is an ESP32-S3 and flash encryption is explicitly reported Disabled."""
    if EXPECTED_CHIP not in text:
        raise Refusal(f"expected an {EXPECTED_CHIP}; esptool reported something else")
    if re.search(r"Flash Encryption:\s*Enabled", text):
        raise Refusal("flash encryption is ENABLED; this tool will not write to this device")
    if not re.search(r"Flash Encryption:\s*Disabled", text):
        raise Refusal("could not confirm that flash encryption is disabled; refusing")


def parse_flash_size(text: str) -> int:
    m = re.search(r"Detected flash size:\s*(\d+)\s*([KM])B", text)
    if not m:
        raise Refusal("could not detect the flash size")
    return int(m[1]) * (1 << (10 if m[2] == "K" else 20))


def detect_port(globber=glob.glob) -> str:
    ports = sorted(globber("/dev/ttyACM*"))
    if len(ports) != 1:
        raise Refusal(f"found {len(ports)} /dev/ttyACM* ports ({ports}); plug in only the robot or pass --port")
    return ports[0]


# ---- flash access (real: esptool subprocess; tests: a fake with the same methods) -----------

class EsptoolFlash:
    """Thin wrapper over `python -m esptool`. After every command the chip stays in the bootloader
    (`--after no-reset`) so the robot's app cannot rewrite NVS between steps; `reset()` boots the app."""

    def __init__(self, port: str, baud: int | None = None, run=subprocess.run):
        self.port, self.baud, self._run = port, baud, run

    def _esptool(self, *args: str, reboot: bool = False, timeout: int = 1800) -> str:
        cmd = [sys.executable, "-m", "esptool", "--port", self.port, "--after", "hard-reset" if reboot else "no-reset"]
        if self.baud:
            cmd += ["--baud", str(self.baud)]
        res = self._run(cmd + list(args), capture_output=True, text=True, timeout=timeout)
        out = (res.stdout or "") + (res.stderr or "")
        if res.returncode != 0:
            raise Refusal(f"esptool {args[0]} failed: {out.strip()[-300:]}")
        return out

    def security_info(self) -> str:
        return self._esptool("get-security-info")

    def flash_size(self) -> int:
        return parse_flash_size(self._esptool("flash-id"))

    def read(self, offset: int, size: int) -> bytes:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "read.bin")
            self._esptool("read-flash", "--no-progress", hex(offset), str(size), path)
            return Path(path).read_bytes()

    def reset(self) -> None:
        """Leave the bootloader and boot the app."""
        self._esptool("chip-id", reboot=True)

    def write(self, offset: int, data: bytes) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "write.bin")
            Path(path).write_bytes(data)
            self._esptool("write-flash", "--no-progress", hex(offset), path)


# ---- session: checks every mode runs first ----------------------------------------------

@dataclass
class Session:
    flash: object
    nvs_part: Partition
    table_raw: bytes
    flash_size: int


def open_session(flash) -> Session:
    check_security(flash.security_info())
    size = flash.flash_size()
    raw = flash.read(PT_OFFSET, PT_SIZE)
    part = find_nvs(parse_partition_table(raw))
    if part.offset + part.size > size:
        raise Refusal("NVS partition lies beyond the detected flash size")
    return Session(flash, part, raw, size)


def read_nvs(sess: Session) -> tuple[bytes, list[nvs.Item], int]:
    image = sess.flash.read(sess.nvs_part.offset, sess.nvs_part.size)
    try:
        items, version = nvs.parse(image)
    except nvs.NvsError as exc:
        raise Refusal(f"cannot parse the NVS partition (encrypted or damaged?): {exc}") from exc
    return image, items, version


def current_url(items: list[nvs.Item]) -> str | None:
    for it in items:
        if (it.ns, it.key) == OTA_KEY and it.type == "string":
            return it.value
    return None


def describe(items: list[nvs.Item], out) -> None:
    out("NVS contents (passwords and blobs are not shown):")
    for it in items:
        out(f"  {it.ns}.{it.key} [{it.type}] = {nvs.redacted(it, (OTA_KEY,))}")
    url = current_url(items)
    out(f"wifi.ota_url: {url!r}" if url else f"wifi.ota_url: unset -> firmware default {DEFAULT_URL}")


def make_plan(items: list[nvs.Item], version: int, size: int, url: str) -> tuple[bytes, list[nvs.Item]]:
    """New image = every existing item + wifi.ota_url set/replaced; re-parsed and checked to differ only there."""
    new_items = [i for i in items if (i.ns, i.key) != OTA_KEY] + [nvs.Item("wifi", "ota_url", "string", url)]
    image = nvs.build(new_items, size, version)
    reparsed, _ = nvs.parse(image)
    expected = sorted(new_items, key=lambda i: (i.ns, i.key))
    if reparsed != expected:
        raise Refusal("generated NVS image does not re-parse to the intended entries; refusing")
    return image, reparsed


# ---- modes -----------------------------------------------------------------------------

def write_private(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def do_backup(sess: Session, root: Path, out, now=time.strftime) -> Path:
    os.umask(0o077)
    nvs_image, items, _ = read_nvs(sess)
    full = sess.flash.read(0, sess.flash_size)
    if len(full) != sess.flash_size or full[PT_OFFSET:PT_OFFSET + PT_SIZE] != sess.table_raw:
        raise Refusal("full-flash read is inconsistent with the partition table; not keeping it")
    if full[sess.nvs_part.offset:sess.nvs_part.offset + sess.nvs_part.size] != nvs_image:
        raise Refusal("NVS changed during the backup (is the robot still running?); retry")
    dest = root / now("%Y%m%d-%H%M%S")
    dest.mkdir(parents=True, mode=0o700, exist_ok=False)
    files = {"full-flash.bin": full, "nvs.bin": nvs_image, "partition-table.bin": sess.table_raw}
    for name, data in files.items():
        write_private(dest / name, data)
        write_private(dest / f"{name}.sha256", f"{sha256_hex(data)}  {name}\n".encode())
    write_private(dest / "nvs.json", json.dumps(nvs.to_json(items), indent=2, ensure_ascii=False).encode())
    write_private(dest / "meta.json", json.dumps({
        "nvs_offset": sess.nvs_part.offset, "nvs_size": sess.nvs_part.size, "flash_size": sess.flash_size}).encode())
    out(f"backup written to {dest} (directory 700, files 600; nvs.json holds Wi-Fi passwords, keep it private)")
    out(f"full flash restore, if ever needed:  esptool --port <PORT> write-flash 0x0 {dest / 'full-flash.bin'}")
    return dest


def verify_backup(path: Path, sess: Session) -> None:
    """The backup must exist, match its sha256 sidecar, be this device's flash size and carry this partition table."""
    if not path.is_file():
        raise Refusal(f"backup {path} does not exist; run the default (backup) mode first")
    sidecar = path.with_name(path.name + ".sha256")
    if not sidecar.is_file():
        raise Refusal(f"missing {sidecar.name}; refusing to trust the backup")
    data = path.read_bytes()
    if sidecar.read_text().split()[:1] != [sha256_hex(data)]:
        raise Refusal("backup sha256 does not match its .sha256 file; refusing")
    if len(data) != sess.flash_size:
        raise Refusal(f"backup is {len(data)} bytes but this device has {sess.flash_size}; wrong device or truncated")
    if data[PT_OFFSET:PT_OFFSET + PT_SIZE] != sess.table_raw:
        raise Refusal("backup partition table differs from the device's; refusing")


def guarded_write(sess: Session, data: bytes) -> None:
    """The only write path: exactly the NVS partition's bytes at its offset."""
    if len(data) != sess.nvs_part.size:
        raise Refusal(f"image is {len(data)} bytes, NVS partition is {sess.nvs_part.size}; refusing")
    sess.flash.write(sess.nvs_part.offset, data)
    if sess.flash.read(sess.nvs_part.offset, sess.nvs_part.size) != data:
        raise Refusal("read-back after writing does not match; restore with --restore")
    sess.flash.reset()


def do_write(sess: Session, url: str, backup: Path, out) -> None:
    verify_backup(backup, sess)
    live, items, version = read_nvs(sess)
    backup_nvs = backup.parent / "nvs.bin"
    if backup_nvs.is_file() and backup_nvs.read_bytes() != live:
        out("note: the device NVS changed since the backup (the robot ran in between); the backup still holds the older state")
    image, new_items = make_plan(items, version, sess.nvs_part.size, url)
    for line in nvs.diff(items, new_items, (OTA_KEY,)):
        out(line)
    guarded_write(sess, image)
    out("NVS written and verified byte-for-byte. The robot is rebooting; if it did not, unplug and replug USB-C.")
    out(f"Next: watch the Pi: docker logs -f xiaozhi-esp32-server   (expect an OTA POST to {url})")
    out(f"Undo: set_ota_url.py --restore {backup.parent}")


def do_restore(sess: Session, backup_dir: Path, out) -> None:
    image_path = backup_dir / "nvs.bin"
    sidecar = backup_dir / "nvs.bin.sha256"
    if not image_path.is_file() or not sidecar.is_file():
        raise Refusal(f"{backup_dir} has no nvs.bin / nvs.bin.sha256")
    data = image_path.read_bytes()
    if sidecar.read_text().split()[:1] != [sha256_hex(data)]:
        raise Refusal("nvs.bin sha256 does not match its .sha256 file; refusing")
    table = backup_dir / "partition-table.bin"
    if table.is_file() and table.read_bytes() != sess.table_raw:
        raise Refusal("backup partition table differs from the device's; refusing")
    try:
        nvs.parse(data)
    except nvs.NvsError as exc:
        raise Refusal(f"backup nvs.bin does not parse: {exc}") from exc
    guarded_write(sess, data)
    out("NVS restored from backup and verified. The robot is rebooting.")


def main(argv=None, flash_factory=None, out=print, root: Path | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--plan", metavar="URL", help="read-only: show the key diff for this OTA URL")
    mode.add_argument("--write", metavar="URL", help="write wifi.ota_url (needs --confirm-backup)")
    mode.add_argument("--restore", metavar="BACKUP_DIR", type=Path, help="write the backed-up NVS partition back")
    ap.add_argument("--confirm-backup", metavar="FULL_FLASH_BIN", type=Path)
    ap.add_argument("--port")
    ap.add_argument("--baud", type=int)
    ap.add_argument("--save-plan", type=Path, help="with --plan: also save the generated NVS image here")
    args = ap.parse_args(argv)
    try:
        if args.write and not args.confirm_backup:
            raise Refusal("--write requires --confirm-backup <path-to-full-flash.bin>")
        if args.confirm_backup and not args.write:
            raise Refusal("--confirm-backup only makes sense with --write")
        url = validate_url(args.plan or args.write) if (args.plan or args.write) else None
        factory = flash_factory or (lambda port, baud: EsptoolFlash(port, baud))
        flash = factory(args.port or detect_port(), args.baud)
        sess = open_session(flash)
        out(f"chip OK ({EXPECTED_CHIP}), flash encryption off, NVS at {sess.nvs_part.offset:#x} size {sess.nvs_part.size:#x}")
        if args.write:
            do_write(sess, url, args.confirm_backup, out)
        elif args.restore:
            do_restore(sess, args.restore, out)
        else:
            _, items, version = read_nvs(sess)
            describe(items, out)
            if args.plan:
                image, new_items = make_plan(items, version, sess.nvs_part.size, url)
                out(f"plan for wifi.ota_url = {url}  (read-only; nothing written):")
                for line in nvs.diff(items, new_items, (OTA_KEY,)):
                    out("  " + line)
                if args.save_plan:
                    write_private(args.save_plan, image)
            else:
                do_backup(sess, root or BACKUP_ROOT, out)
    except Refusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
