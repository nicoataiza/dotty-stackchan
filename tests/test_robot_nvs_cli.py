"""deploy/robot/set_ota_url.py against a fake flash (bytearray) with generated NVS images:
read-only default, --plan, --write, --restore, and every refusal path."""
import hashlib
import struct
import sys
from pathlib import Path

import pytest

pytest.importorskip("esp_idf_nvs_partition_gen")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "deploy" / "robot"))
import nvs_image as nvs  # noqa: E402
import set_ota_url as cli  # noqa: E402

URL = "http://<PI_IP>:8003/xiaozhi/ota/".replace("<PI_IP>", "10.1.2.3")
NVS_OFF, NVS_SIZE, FLASH = 0x9000, 0x4000, 0x100000
SECURITY_OK = "Chip type: ESP32-S3 (QFN56)\nFlash Encryption: Disabled\nSecure Boot: Disabled\n"
ITEMS = [nvs.Item("wifi", "ssid0", "string", "HomeNet"), nvs.Item("wifi", "password0", "string", "hunter2"),
         nvs.Item("audio", "output_volume", "i32", 70), nvs.Item("misc", "blob", "blob", b"\x01\x02\x03")]


def part_entry(label, ptype, sub, off, size, flags=0):
    return struct.pack("<2sBBII16sI", b"\xaa\x50", ptype, sub, off, size, label.encode().ljust(16, b"\0"), flags)


def partition_table(extra=(), nvs_flags=0, nvs_size=NVS_SIZE):
    entries = [part_entry("nvs", 1, 2, NVS_OFF, nvs_size, nvs_flags), part_entry("otadata", 1, 0, 0xD000, 0x2000),
               part_entry("ota_0", 0, 0x10, 0x20000, 0x80000)] + [part_entry(*e) for e in extra]
    body = b"".join(entries)
    md5 = b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(body).digest()
    return (body + md5).ljust(cli.PT_SIZE, b"\xff")


class FakeFlash:
    def __init__(self, items=ITEMS, security=SECURITY_OK, table=None, size=FLASH, nvs_image=None):
        self.mem = bytearray(b"\xff" * size)
        self.mem[0x20000:0x20100] = (b"APPFIRMWARE" * 24)[:0x100]
        self.table = table or partition_table()
        self.mem[cli.PT_OFFSET:cli.PT_OFFSET + cli.PT_SIZE] = self.table
        image = nvs_image if nvs_image is not None else nvs.build(items, NVS_SIZE)
        self.mem[NVS_OFF:NVS_OFF + len(image)] = image
        self.security, self.size = security, size
        self.writes, self.resets = [], 0

    def security_info(self): return self.security
    def flash_size(self): return self.size
    def read(self, offset, size): return bytes(self.mem[offset:offset + size])
    def reset(self): self.resets += 1

    def write(self, offset, data):
        self.writes.append((offset, len(data)))
        self.mem[offset:offset + len(data)] = data


def run(argv, flash, tmp_path):
    lines = []
    rc = cli.main(["--port", "/dev/fake"] + argv, flash_factory=lambda p, b: flash, out=lines.append, root=tmp_path / "bk")
    return rc, "\n".join(lines)


def make_backup(flash, tmp_path):
    rc, out = run([], flash, tmp_path)
    assert rc == 0
    return next((tmp_path / "bk").iterdir())


# ---- default (read-only) mode -------------------------------------------------------------

def test_default_mode_backs_up_everything_and_writes_nothing_to_the_device(tmp_path):
    flash = FakeFlash()
    rc, out = run([], flash, tmp_path)
    assert rc == 0 and flash.writes == [] and flash.resets == 0
    dest = next((tmp_path / "bk").iterdir())
    assert (dest / "full-flash.bin").read_bytes() == bytes(flash.mem)
    assert (dest / "nvs.bin").read_bytes() == bytes(flash.mem[NVS_OFF:NVS_OFF + NVS_SIZE])
    for name in ("full-flash.bin", "nvs.bin", "partition-table.bin"):
        digest = (dest / f"{name}.sha256").read_text().split()[0]
        assert digest == hashlib.sha256((dest / name).read_bytes()).hexdigest()
    assert oct(dest.stat().st_mode & 0o777) == "0o700"
    assert all(oct(f.stat().st_mode & 0o777) == "0o600" for f in dest.iterdir())
    assert "hunter2" in (dest / "nvs.json").read_text()          # full values only in the private backup
    assert "hunter2" not in out and "<redacted>" in out
    assert "wifi.ota_url: unset -> firmware default https://api.tenclass.net/xiaozhi/ota/" in out
    assert "esptool --port <PORT> write-flash 0x0" in out


def test_default_mode_prints_existing_ota_url(tmp_path):
    flash = FakeFlash(items=ITEMS + [nvs.Item("wifi", "ota_url", "string", "https://old.example/xiaozhi/ota/")])
    rc, out = run([], flash, tmp_path)
    assert rc == 0 and "wifi.ota_url: 'https://old.example/xiaozhi/ota/'" in out


# ---- --plan -----------------------------------------------------------------------------

def test_plan_is_read_only_preserves_entries_and_hides_values(tmp_path):
    flash = FakeFlash()
    before = bytes(flash.mem)
    save = tmp_path / "plan.bin"
    rc, out = run(["--plan", URL, "--save-plan", str(save)], flash, tmp_path)
    assert rc == 0 and bytes(flash.mem) == before and flash.writes == []
    assert f"+ wifi.ota_url = '{URL}'" in out
    assert "(unchanged)" in out and "hunter2" not in out and "HomeNet" in out.split("plan for")[0]
    items, _ = nvs.parse(save.read_bytes())
    assert {(i.ns, i.key): i.value for i in items}[("wifi", "ota_url")] == URL
    assert [i for i in items if i.key != "ota_url"] == sorted(ITEMS, key=lambda i: (i.ns, i.key))
    assert oct(save.stat().st_mode & 0o777) == "0o600"


def test_plan_replaces_existing_ota_url(tmp_path):
    flash = FakeFlash(items=ITEMS + [nvs.Item("wifi", "ota_url", "string", "https://old.example/xiaozhi/ota/")])
    rc, out = run(["--plan", URL], flash, tmp_path)
    assert rc == 0 and "~ wifi.ota_url: 'https://old.example/xiaozhi/ota/' -> " + repr(URL) in out


@pytest.mark.parametrize("bad", [
    "ftp://h/xiaozhi/ota/", "http://h/xiaozhi/ota", "http://h/other/", "http:///xiaozhi/ota/", "http://h:0/xiaozhi/ota/",
    "http://h:99999/xiaozhi/ota/", "http://u:p@h/xiaozhi/ota/", "http://h/xiaozhi/ota/?x=1", "http://h /xiaozhi/ota/",
    "http://h/xiaozhi/ota/" + "a" * 300, "http://hé/xiaozhi/ota/", "h/xiaozhi/ota/",
])
def test_bad_urls_are_refused_before_touching_the_device(bad, tmp_path, capsys):
    calls = []
    rc = cli.main(["--plan", bad], flash_factory=lambda p, b: calls.append(1), out=lambda s: None)
    assert rc == 2 and calls == [] and "REFUSED" in capsys.readouterr().err


def test_valid_https_url_and_port_accepted():
    assert cli.validate_url("https://pi.local:8443/xiaozhi/ota/")


# ---- --write ----------------------------------------------------------------------------

def test_write_changes_only_the_nvs_partition_and_keeps_every_other_byte(tmp_path):
    flash = FakeFlash()
    backup = make_backup(flash, tmp_path)
    before = bytes(flash.mem)
    rc, out = run(["--write", URL, "--confirm-backup", str(backup / "full-flash.bin")], flash, tmp_path)
    assert rc == 0 and flash.writes == [(NVS_OFF, NVS_SIZE)] and flash.resets == 1
    after = bytes(flash.mem)
    assert after[:NVS_OFF] == before[:NVS_OFF] and after[NVS_OFF + NVS_SIZE:] == before[NVS_OFF + NVS_SIZE:]
    items, _ = nvs.parse(after[NVS_OFF:NVS_OFF + NVS_SIZE])
    got = {(i.ns, i.key): i.value for i in items}
    assert got[("wifi", "ota_url")] == URL and got[("wifi", "password0")] == "hunter2"
    assert got[("audio", "output_volume")] == 70 and got[("misc", "blob")] == b"\x01\x02\x03"
    assert "verified byte-for-byte" in out and "--restore" in out and "hunter2" not in out


def test_write_then_restore_returns_the_original_nvs_bytes(tmp_path):
    flash = FakeFlash()
    backup = make_backup(flash, tmp_path)
    original_nvs = bytes(flash.mem[NVS_OFF:NVS_OFF + NVS_SIZE])
    assert run(["--write", URL, "--confirm-backup", str(backup / "full-flash.bin")], flash, tmp_path)[0] == 0
    assert bytes(flash.mem[NVS_OFF:NVS_OFF + NVS_SIZE]) != original_nvs
    rc, out = run(["--restore", str(backup)], flash, tmp_path)
    assert rc == 0 and bytes(flash.mem[NVS_OFF:NVS_OFF + NVS_SIZE]) == original_nvs and "restored" in out
    assert all(w == (NVS_OFF, NVS_SIZE) for w in flash.writes)


def test_write_notes_when_nvs_changed_since_backup(tmp_path):
    flash = FakeFlash()
    backup = make_backup(flash, tmp_path)
    flash.mem[NVS_OFF:NVS_OFF + NVS_SIZE] = nvs.build(ITEMS + [nvs.Item("misc", "boots", "u32", 9)], NVS_SIZE)
    rc, out = run(["--write", URL, "--confirm-backup", str(backup / "full-flash.bin")], flash, tmp_path)
    assert rc == 0 and "changed since the backup" in out
    assert any(i.key == "boots" for i in nvs.parse(bytes(flash.mem[NVS_OFF:NVS_OFF + NVS_SIZE]))[0])


def test_write_refuses_without_confirm_backup_or_with_missing_file(tmp_path, capsys):
    flash = FakeFlash()
    assert run(["--write", URL], flash, tmp_path)[0] == 2
    assert run(["--write", URL, "--confirm-backup", str(tmp_path / "nope.bin")], flash, tmp_path)[0] == 2
    assert run(["--plan", URL, "--confirm-backup", "x"], flash, tmp_path)[0] == 2
    assert flash.writes == [] and "--confirm-backup" in capsys.readouterr().err


def test_write_refuses_on_sha_mismatch_missing_sidecar_wrong_size_and_other_partition_table(tmp_path, capsys):
    flash = FakeFlash()
    backup = make_backup(flash, tmp_path)
    full = backup / "full-flash.bin"
    args = ["--write", URL, "--confirm-backup", str(full)]
    # sha mismatch
    good = full.read_bytes()
    full.write_bytes(good[:-1] + b"\x00")
    assert run(args, flash, tmp_path)[0] == 2
    # missing sidecar
    full.write_bytes(good)
    sidecar = full.with_name("full-flash.bin.sha256")
    text = sidecar.read_text()
    sidecar.unlink()
    assert run(args, flash, tmp_path)[0] == 2
    # wrong size (consistent sidecar)
    sidecar.write_text(text)
    short = good[:FLASH // 2]
    full.write_bytes(short)
    sidecar.write_text(f"{hashlib.sha256(short).hexdigest()}  full-flash.bin\n")
    assert run(args, flash, tmp_path)[0] == 2
    # other device layout
    other = bytearray(good)
    other[cli.PT_OFFSET + 40] ^= 0x01
    full.write_bytes(bytes(other))
    sidecar.write_text(f"{hashlib.sha256(bytes(other)).hexdigest()}  full-flash.bin\n")
    assert run(args, flash, tmp_path)[0] == 2
    err = capsys.readouterr().err
    assert flash.writes == [] and "sha256 does not match" in err and ".sha256" in err
    assert "device has" in err and "partition table differs" in err


def test_write_refuses_when_readback_differs_and_never_resets(tmp_path):
    class Corrupting(FakeFlash):
        def write(self, offset, data):
            super().write(offset, data)
            self.mem[offset + 5] ^= 0xFF
    flash = Corrupting()
    backup = make_backup(flash, tmp_path)
    rc, _ = run(["--write", URL, "--confirm-backup", str(backup / "full-flash.bin")], flash, tmp_path)
    assert rc == 2 and flash.resets == 0


# ---- device-state refusals ---------------------------------------------------------------

@pytest.mark.parametrize("flash_kwargs,msg", [
    (dict(security="Chip type: ESP32-S3\nFlash Encryption: Enabled\n"), "flash encryption is ENABLED"),
    (dict(security="Chip type: ESP32-S3\n"), "could not confirm"),
    (dict(security="Chip type: ESP32-C3\nFlash Encryption: Disabled\n"), "expected an ESP32-S3"),
    (dict(table=partition_table(extra=[("nvs_keys", 1, 4, 0x13000, 0x1000)])), "NVS encryption is on"),
    (dict(table=partition_table(nvs_flags=1)), "flagged encrypted"),
    (dict(table=partition_table(nvs_size=0x2000)), "unusable NVS partition geometry"),
    (dict(table=partition_table(nvs_size=0x4100)), "unusable NVS partition geometry"),
    (dict(table=partition_table(extra=[("nvs2", 1, 2, 0x14000, 0x4000)])), "exactly one NVS partition"),
    (dict(table=b"\xff" * cli.PT_SIZE), "no partition table"),
    (dict(size=0x8000), "beyond the detected flash size"),
    (dict(nvs_image=bytes(range(256)) * (NVS_SIZE // 256)), "cannot parse the NVS partition"),
])
def test_refusals_for_unsafe_devices_apply_to_every_mode(flash_kwargs, msg, tmp_path, capsys):
    for argv in ([], ["--plan", URL]):
        flash = FakeFlash(**flash_kwargs)
        assert run(argv, flash, tmp_path)[0] == 2
        assert flash.writes == []
    assert msg in capsys.readouterr().err
    assert not (tmp_path / "bk").exists()


def test_corrupt_partition_table_md5_is_refused():
    raw = bytearray(partition_table())
    raw[10] ^= 0x01
    with pytest.raises(cli.Refusal, match="MD5"):
        cli.parse_partition_table(bytes(raw))
    bad = b"\x00" * 32 + b"\xff" * 64
    with pytest.raises(cli.Refusal, match="magic"):
        cli.parse_partition_table(bad)


def test_backup_refuses_when_nvs_changes_or_flash_read_inconsistent(tmp_path, capsys):
    class Racing(FakeFlash):
        def read(self, offset, size):
            if offset == 0:                        # the app rewrote NVS while the full read ran
                self.mem[NVS_OFF + 100] ^= 0xFF
            return super().read(offset, size)
    assert run([], Racing(), tmp_path)[0] == 2

    class Short(FakeFlash):
        def read(self, offset, size):
            return super().read(offset, size)[:-1] if offset == 0 else super().read(offset, size)
    assert run([], Short(), tmp_path)[0] == 2
    assert "NVS changed during the backup" in capsys.readouterr().err


# ---- restore refusals ---------------------------------------------------------------------

def test_restore_refuses_bad_backups(tmp_path, capsys):
    flash = FakeFlash()
    backup = make_backup(flash, tmp_path)
    nvs_bin, side = backup / "nvs.bin", backup / "nvs.bin.sha256"
    good = nvs_bin.read_bytes()
    nvs_bin.write_bytes(good[:-1] + b"\x00")
    assert run(["--restore", str(backup)], flash, tmp_path)[0] == 2                    # sha mismatch
    nvs_bin.write_bytes(good)
    (backup / "partition-table.bin").write_bytes(b"\x00" * cli.PT_SIZE)
    assert run(["--restore", str(backup)], flash, tmp_path)[0] == 2                    # other layout
    (backup / "partition-table.bin").write_bytes(flash.table)
    junk = bytes(range(256)) * (NVS_SIZE // 256)
    nvs_bin.write_bytes(junk)
    side.write_text(f"{hashlib.sha256(junk).hexdigest()}  nvs.bin\n")
    assert run(["--restore", str(backup)], flash, tmp_path)[0] == 2                    # unparseable
    short = good[:0x3000]
    nvs_bin.write_bytes(short)
    side.write_text(f"{hashlib.sha256(short).hexdigest()}  nvs.bin\n")
    assert run(["--restore", str(backup)], flash, tmp_path)[0] == 2                    # wrong size
    assert run(["--restore", str(tmp_path / "empty")], flash, tmp_path)[0] == 2        # no files
    err = capsys.readouterr().err
    assert flash.writes == [] and "sha256 does not match" in err and "does not parse" in err
    assert "NVS partition is" in err and "no nvs.bin" in err


# ---- esptool wrapper and helpers ------------------------------------------------------------

class Proc:
    def __init__(self, rc=0, out=""): self.returncode, self.stdout, self.stderr = rc, out, ""


def test_esptool_wrapper_builds_commands_and_resets_only_on_request(tmp_path):
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        if "read-flash" in cmd:
            Path(cmd[-1]).write_bytes(b"\x01\x02")
        if "flash-id" in cmd:
            return Proc(out="Detected flash size: 16MB")
        return Proc(out=SECURITY_OK)
    f = cli.EsptoolFlash("/dev/ttyACM0", baud=921600, run=fake_run)
    assert "ESP32-S3" in f.security_info() and f.flash_size() == 16 * 2 ** 20
    assert f.read(0x9000, 2) == b"\x01\x02"
    f.write(0x9000, b"\x00" * 4)
    f.reset()
    assert all("no-reset" in c for c in seen[:-1]) and "hard-reset" in seen[-1] and "--baud" in seen[0]
    assert seen[2][-4:-1] == ["--no-progress", "0x9000", "2"] and seen[3][-4:-1] == ["write-flash", "--no-progress", "0x9000"]
    assert [c for c in seen if "write-flash" in c] and not any("erase-flash" in " ".join(c) for c in seen)


def test_esptool_wrapper_reports_failures():
    f = cli.EsptoolFlash("/dev/ttyACM0", run=lambda cmd, **kw: Proc(1, "A fatal error occurred: no serial data"))
    with pytest.raises(cli.Refusal, match="no serial data"):
        f.security_info()


def test_flash_size_and_port_detection():
    assert cli.parse_flash_size("Detected flash size: 8MB") == 8 * 2 ** 20
    assert cli.parse_flash_size("Detected flash size: 512KB") == 512 * 1024
    with pytest.raises(cli.Refusal):
        cli.parse_flash_size("nothing")
    assert cli.detect_port(lambda pat: ["/dev/ttyACM0"]) == "/dev/ttyACM0"
    for ports in ([], ["/dev/ttyACM0", "/dev/ttyACM1"]):
        with pytest.raises(cli.Refusal):
            cli.detect_port(lambda pat, p=ports: p)


def test_main_detects_port_when_not_given(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "detect_port", lambda: "/dev/ttyACM7")
    rc = cli.main([], flash_factory=lambda p, b: seen.append((p, b)) or FakeFlash(), out=lambda s: None,
                  root=tmp_path / "bk")
    assert rc == 0 and seen == [("/dev/ttyACM7", None)]


def test_make_plan_refuses_if_generated_image_does_not_reparse(monkeypatch):
    real = nvs.build
    monkeypatch.setattr(nvs, "build", lambda items, size, version: real(items[:-1], size, version))
    with pytest.raises(cli.Refusal, match="does not re-parse"):
        cli.make_plan(ITEMS, nvs.VERSION2, NVS_SIZE, URL)
