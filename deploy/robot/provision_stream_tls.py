#!/usr/bin/env python3
"""Give the robot what her encrypted camera stream needs, over USB: the Pi's certificate (the ONE certificate she will
trust for the stream) and her stream key. Two NVS keys in namespace `hg`, nothing else:

* `hg.stream_ca`  (blob): the Pi's certificate, DER (deploy/pi/stream-tls.sh made it; public, but pinned)
* `hg.stream_key` (string): HMAC-SHA256(DOTTY_APPS_SECRET, "dotty-camera-stream-v1|" + her device id), 64 hex

Why USB: the key must never travel over the Wi-Fi in plain (her apps key does, in the OTA reply), and the certificate
must come from somewhere a stranger on the network cannot tamper with. The key goes from the Pi to this workstation over
SSH and from here to the robot over the USB cable, and is never printed or saved here.

Run on the workstation with the robot on USB-C (it reboots her once when it writes):

    uv run --with esptool --with esp-idf-nvs-partition-gen deploy/robot/provision_stream_tls.py --pi nic@raspberrypi.local
        # read-only: checks the chip, reads her device id, fetches certificate + key from the Pi, shows the plan
    uv run ... provision_stream_tls.py --pi nic@raspberrypi.local --backup
        # a full flash backup first (as set_ota_url.py makes it)
    uv run ... provision_stream_tls.py --pi nic@raspberrypi.local --write --confirm-backup ~/stackchan-robot-backup/<ts>/full-flash.bin
    uv run ... provision_stream_tls.py --restore ~/stackchan-robot-backup/<ts>      # put the old NVS back

The write keeps every other NVS entry (Wi-Fi, settings) byte-for-byte in meaning, re-parses the new image before writing,
and reads it back after. AI-drafted (Claude Opus 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import re
import shlex
import ssl
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nvs_image as nvs  # noqa: E402
import set_ota_url as base  # noqa: E402
from set_ota_url import Refusal  # noqa: E402

CA_KEY = ("hg", "stream_ca")
STREAM_KEY = ("hg", "stream_key")
MAC_RE = re.compile(r"\bMAC:\s*((?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2})\b")
KEY_RE = re.compile(r"[0-9a-f]{64}")
PI_RE = re.compile(r"[A-Za-z0-9._-]+(@[A-Za-z0-9._-]+)?")
XIAOZHI_CONTAINER = "xiaozhi-esp32-server"
# Computed inside xiaozhi (it holds DOTTY_APPS_SECRET); prints only the key.
KEY_SNIPPET = ("import sys; from core.api.vision_sink import stream_key; "
               "k = stream_key(sys.argv[1]); print(k or ''); sys.exit(0 if k else 3)")


class Flash(base.EsptoolFlash):
    def read_mac(self) -> str:
        return parse_mac(self._esptool("read-mac"))


def parse_mac(text: str) -> str:
    """Her device id as the firmware sends it (Device-Id: the Wi-Fi MAC, lower case)."""
    m = MAC_RE.search(text)
    if m is None:
        raise Refusal("esptool did not report a MAC address")
    return m.group(1).lower()


def pem_to_der(pem: str) -> bytes:
    if pem.count("-----BEGIN CERTIFICATE-----") != 1:
        raise Refusal("the Pi's cert.pem does not hold exactly one certificate")
    try:
        der = ssl.PEM_cert_to_DER_cert(pem.strip() + "\n")
    except ValueError as exc:
        raise Refusal(f"the Pi's cert.pem does not parse: {exc}") from exc
    if not (100 <= len(der) <= 2048) or der[0] != 0x30:      # the firmware's CertLooksDer
        raise Refusal(f"the certificate is {len(der)} bytes of DER; expected 100..2048")
    return der


def remote_path(path: str) -> str:
    """A shell-quoted path for the Pi's shell; a leading ~/ still means the Pi user's home."""
    if path == "~":
        return '"$HOME"'
    if path.startswith("~/"):
        return '"$HOME"/' + shlex.quote(path[2:])
    return shlex.quote(path)


def fetch_from_pi(pi: str, device: str, repo: str, run=subprocess.run) -> tuple[bytes, str]:
    """(certificate DER, stream key) from the Pi over SSH. Nothing is written to disk here."""
    if not PI_RE.fullmatch(pi):
        raise Refusal(f"--pi must look like user@host, got {pi!r}")

    def ssh(command: str) -> str:
        res = run(["ssh", "-o", "BatchMode=yes", pi, command], capture_output=True, text=True, timeout=60)
        if res.returncode != 0:
            raise Refusal(f"on the Pi, `{command.split()[0]} ...` failed: {(res.stderr or '').strip()[-200:]}")
        return res.stdout

    cert = ssh(f"cat {remote_path(repo)}/deploy/pi/data/stream-tls/cert.pem")
    key = ssh(f"docker exec {XIAOZHI_CONTAINER} python -c {shlex.quote(KEY_SNIPPET)} {shlex.quote(device)}").strip()
    if not KEY_RE.fullmatch(key):
        raise Refusal("the Pi did not give a stream key (is DOTTY_APPS_SECRET set in deploy/pi/.env?)")
    return pem_to_der(cert), key


def current(items: list[nvs.Item], which: tuple[str, str]):
    return next((i.value for i in items if (i.ns, i.key) == which), None)


def make_plan(items: list[nvs.Item], version: int, size: int, der: bytes, key: str) -> tuple[bytes, list[nvs.Item]]:
    """Every existing item + the two stream entries set/replaced; re-parsed and checked before anything is written."""
    new_items = [i for i in items if (i.ns, i.key) not in (CA_KEY, STREAM_KEY)] + [
        nvs.Item(*CA_KEY, "blob", der), nvs.Item(*STREAM_KEY, "string", key)]
    image = nvs.build(new_items, size, version)
    reparsed, _ = nvs.parse(image)
    if reparsed != sorted(new_items, key=lambda i: (i.ns, i.key)):
        raise Refusal("generated NVS image does not re-parse to the intended entries; refusing")
    return image, reparsed


def main(argv=None, flash_factory=None, fetch=fetch_from_pi, out=print, root: Path | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--backup", action="store_true", help="write a full flash backup (nothing written to the robot)")
    mode.add_argument("--write", action="store_true", help="write hg.stream_ca + hg.stream_key (needs --confirm-backup)")
    mode.add_argument("--restore", metavar="BACKUP_DIR", type=Path, help="write the backed-up NVS partition back")
    ap.add_argument("--pi", help="user@host of the Pi (SSH), e.g. nic@raspberrypi.local")
    ap.add_argument("--repo", default="~/stackchan-repo", help="the repo on the Pi (default ~/stackchan-repo)")
    ap.add_argument("--confirm-backup", metavar="FULL_FLASH_BIN", type=Path)
    ap.add_argument("--port")
    ap.add_argument("--baud", type=int)
    args = ap.parse_args(argv)
    try:
        if args.write and not args.confirm_backup:
            raise Refusal("--write requires --confirm-backup <path-to-full-flash.bin>")
        if args.confirm_backup and not args.write:
            raise Refusal("--confirm-backup only makes sense with --write")
        if not (args.restore or args.backup) and not args.pi:
            raise Refusal("--pi user@host is needed to fetch the certificate and key")
        factory = flash_factory or (lambda port, baud: Flash(port, baud))
        flash = factory(args.port or base.detect_port(), args.baud)
        sess = base.open_session(flash)
        out(f"chip OK ({base.EXPECTED_CHIP}), flash encryption off, NVS at {sess.nvs_part.offset:#x}")
        if args.restore:
            base.do_restore(sess, args.restore, out)
            return 0
        if args.backup:
            base.do_backup(sess, root or base.BACKUP_ROOT, out)
            return 0
        device = flash.read_mac()
        der, key = fetch(args.pi, device, args.repo)
        out(f"robot device id {device}; the Pi's certificate is {len(der)} bytes (sha256 {base.sha256_hex(der)[:16]}...)")
        if args.write:
            base.verify_backup(args.confirm_backup, sess)
        live, items, version = base.read_nvs(sess)
        if current(items, CA_KEY) == der and current(items, STREAM_KEY) == key:
            out("already provisioned with this Pi's certificate and key: nothing to write")
            return 0
        image, new_items = make_plan(items, version, sess.nvs_part.size, der, key)
        out("plan (values of secrets are not shown):")
        for line in nvs.diff(items, new_items):
            out("  " + line)
        if not args.write:
            out("read-only: nothing written. Add --write --confirm-backup <full-flash.bin> to write it.")
            return 0
        base.guarded_write(sess, image)
        out("NVS written and verified byte-for-byte. The robot is rebooting; her camera now streams only over TLS.")
        if (args.confirm_backup.parent / "nvs.bin").is_file():
            out(f"Undo: provision_stream_tls.py --restore {args.confirm_backup.parent}")
        else:   # a flash_firmware.py backup: the whole flash, no separate NVS copy
            out("Undo: the two entries are harmless to older firmware; to remove them, restore the full flash backup "
                f"({args.confirm_backup}) with esptool write-flash 0x0, or make a set_ota_url.py backup first next time.")
    except Refusal as exc:
        print(f"REFUSED: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
