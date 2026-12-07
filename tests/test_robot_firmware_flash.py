"""deploy/robot/flash_firmware.py against a fake 16 MB flash: --plan, --write, --restore, the esptool
allow-list and every refusal path. Nothing here touches a serial port."""
import hashlib
import struct
import subprocess
import sys
import types
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "deploy" / "robot"))
import flash_firmware as ff  # noqa: E402
import set_ota_url as ota  # noqa: E402

SECURITY_OK = "Chip type: ESP32-S3 (QFN56)\nFlash Encryption: Disabled\nSecure Boot: Disabled\n"
SIZE = ff.FLASH_SIZE


def part_entry(label, ptype, sub, off, size, flags=0):
    return struct.pack("<2sBBII16sI", b"\xaa\x50", ptype, sub, off, size, label.encode().ljust(16, b"\0"), flags)


def make_table(entries):
    body = b"".join(part_entry(label, *vals) for label, vals in entries)
    md5 = b"\xeb\xeb" + b"\xff" * 14 + hashlib.md5(body).digest()
    return (body + md5).ljust(ota.PT_SIZE, b"\xff")


NOUS_TABLE = make_table(list(ff.NOUS_LAYOUT.items()))
STOCK_ENTRIES = [("nvs", (1, 2, 0x9000, 0x4000)), ("otadata", (1, 0, 0xD000, 0x2000)), ("ota_0", (0, 0x10, 0x20000, 0x4F0000)),
                 ("assets", (1, 0x82, 0xA00000, 0x400000))]
STOCK_TABLE = make_table(STOCK_ENTRIES)
ODD_TABLE = make_table([("nvs", (1, 2, 0x9000, 0x4000))])


@pytest.fixture(autouse=True)
def stock_hash(monkeypatch):
    monkeypatch.setattr(ff, "STOCK_TABLE_SHA256", hashlib.sha256(STOCK_TABLE).hexdigest())


def boot_image(n, fill, header=b"\xe9\x03\x02\x40"):
    return header + bytes([fill]) * (n - 4)


class FakeFlash:
    """16 MB of bytes with the same method set as GuardedFlash."""

    def __init__(self, table=STOCK_TABLE, security=SECURITY_OK, size=SIZE, fail_read_at=None, corrupt_write_at=None):
        self.mem = bytearray(b"\xff" * size)
        self.mem[0:4] = b"\xe9\x03\x02\x40"
        self.mem[0x20000:0x20100] = (b"STOCKAPP" * 40)[:0x100]
        self.mem[0x9000:0x9010] = b"WIFI-CREDENTIALS"
        self.mem[ota.PT_OFFSET:ota.PT_OFFSET + ota.PT_SIZE] = table
        self.security, self.size = security, size
        self.writes, self.erases, self.resets = [], 0, 0
        self.fail_read_at, self.corrupt_write_at = fail_read_at, corrupt_write_at
        self.head_reads = 0
        self.raise_on_write = {}  # offset -> exception to raise instead of writing
        self.raise_on_reset = None

    def security_info(self): return self.security
    def flash_size(self): return self.size
    def reset(self):
        if self.raise_on_reset:
            raise self.raise_on_reset
        self.resets += 1
    def erase_all(self):
        self.erases += 1
        self.mem = bytearray(b"\xff" * self.size)

    def read(self, offset, size):
        data = bytes(self.mem[offset:offset + size])
        if offset == 0 and size == ota.PT_OFFSET + ota.PT_SIZE:
            self.head_reads += 1
            if self.fail_read_at == "head2" and self.head_reads == 1:
                data = b"\x00" + data[1:]
        if self.fail_read_at == offset and self.writes:
            data = b"\x00" + data[1:]
        return data

    def write(self, offset, data):
        if offset in self.raise_on_write:
            raise self.raise_on_write[offset]
        self.writes.append((offset, len(data)))
        if self.corrupt_write_at == offset:
            data = b"\x00" + data[1:]
        self.mem[offset:offset + len(data)] = data


def make_build(tmp_path, *, table=NOUS_TABLE, app_len=0x3000, assets_len=0x2000, header=b"\xe9\x03\x02\x40", sums=True,
               drop=None, corrupt=None, otadata_len=0x2000, bootloader_len=0x5000):
    d = tmp_path / "build"
    files = {
        "bootloader/bootloader.bin": boot_image(bootloader_len, 1, header),
        "partition_table/partition-table.bin": table,
        "ota_data_initial.bin": b"\xff" * otadata_len,
        "xiaozhi.bin": boot_image(app_len, 2, header),
        "generated_assets.bin": bytes([3]) * assets_len,
    }
    lines = []
    for rel, data in files.items():
        if rel == drop:
            continue
        path = d / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        lines.append(f"{hashlib.sha256(data).hexdigest()}  {rel}")
    if corrupt:
        (d / corrupt).write_bytes(b"tampered")
    if sums:
        (d / "SHA256SUMS").write_text("\n".join(lines) + "\n")
    return d


def run(argv, flash, tmp_path):
    lines = []
    rc = ff.main(["--port", "/dev/fake"] + argv, flash_factory=lambda p, b: flash, out=lines.append, root=tmp_path / "bk")
    return rc, "\n".join(lines)


def refused(capsys):
    return capsys.readouterr().err


# ---- DW-9.3: plan ----------------------------------------------------------------------------

def test_DW_9_3_plan_is_read_only_and_lists_every_region(tmp_path):
    build, flash = make_build(tmp_path), FakeFlash()
    before = bytes(flash.mem)
    rc, out = run(["--plan", "--images", str(build)], flash, tmp_path)
    assert rc == 0
    assert flash.writes == [] and flash.erases == 0 and flash.resets == 0 and bytes(flash.mem) == before
    assert "layout stock-v1.6.2" in out
    for offset in ("0x0000000", "0x0008000", "0x000d000", "0x0020000", "0x0b00000"):
        assert offset in out
    assert hashlib.sha256((build / "xiaozhi.bin").read_bytes()).hexdigest() in out
    assert not (tmp_path / "bk").exists()


def test_plan_needs_images(tmp_path, capsys):
    assert run(["--plan"], FakeFlash(), tmp_path)[0] == 2
    assert "--images" in refused(capsys)


# ---- DW-9.3: write gate ------------------------------------------------------------------------

def test_DW_9_3_write_refuses_without_any_backup_option(tmp_path, capsys):
    flash = FakeFlash()
    assert run(["--write", "--images", str(make_build(tmp_path))], flash, tmp_path)[0] == 2
    assert "exactly one of --backup-now or --confirm-backup" in refused(capsys)
    assert flash.writes == [] and flash.erases == 0


def test_write_refuses_both_backup_options(tmp_path, capsys):
    flash = FakeFlash()
    argv = ["--write", "--images", str(make_build(tmp_path)), "--backup-now", "--confirm-backup", str(tmp_path / "x.bin")]
    assert run(argv, flash, tmp_path)[0] == 2
    assert "exactly one" in refused(capsys)
    assert flash.erases == 0


def test_backup_options_without_write_are_refused(tmp_path, capsys):
    assert run(["--plan", "--images", str(make_build(tmp_path)), "--backup-now"], FakeFlash(), tmp_path)[0] == 2
    assert "only make sense with --write" in refused(capsys)


def test_DW_9_3_write_with_backup_now_flashes_verifies_and_prints_next_steps(tmp_path):
    build, flash = make_build(tmp_path), FakeFlash()
    original = bytes(flash.mem)
    rc, out = run(["--write", "--images", str(build), "--backup-now", "--pi-ip", "10.1.2.3"], flash, tmp_path)
    assert rc == 0
    backup_dir = next((tmp_path / "bk").iterdir())
    assert (backup_dir / "full-flash.bin").read_bytes() == original
    digest = (backup_dir / "full-flash.bin.sha256").read_text().split()[0]
    assert digest == hashlib.sha256(original).hexdigest()
    assert oct(backup_dir.stat().st_mode & 0o777) == "0o700"
    assert all(oct(f.stat().st_mode & 0o777) == "0o600" for f in backup_dir.iterdir())
    # chip erased once, then exactly the five images at the documented offsets
    assert flash.erases == 1 and flash.resets == 1
    assert flash.writes == [(0x0, 0x5000), (0x8000, ota.PT_SIZE), (0xD000, 0x2000), (0x20000, 0x3000), (0xB00000, 0x2000)]
    assert bytes(flash.mem[0x20000:0x20000 + 0x3000]) == (build / "xiaozhi.bin").read_bytes()
    assert bytes(flash.mem[0x9000:0x9010]) == b"\xff" * 16  # NVS (Wi-Fi) wiped: documented first-install behaviour
    assert "http://10.1.2.3:8003/xiaozhi/ota/" in out
    assert "Xiaozhi-" in out and "docker logs -f xiaozhi-esp32-server" in out
    assert f"--restore {backup_dir}" in out


def test_write_with_placeholder_when_no_pi_ip(tmp_path):
    rc, out = run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], FakeFlash(), tmp_path)
    assert rc == 0 and "http://<PI_IP>:8003/xiaozhi/ota/" in out


def test_bad_pi_ip_is_refused_before_anything_is_erased(tmp_path, capsys):
    flash = FakeFlash()
    assert run(["--write", "--images", str(make_build(tmp_path)), "--backup-now", "--pi-ip", "bad host"], flash, tmp_path)[0] == 2
    assert "URL" in refused(capsys)
    assert flash.erases == 0 and not (tmp_path / "bk").exists()


def make_confirmed_backup(flash, tmp_path, name="full-flash.bin"):
    path = tmp_path / name
    data = bytes(flash.mem)
    path.write_bytes(data)
    path.with_name(name + ".sha256").write_text(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    return path


def test_DW_9_3_write_with_confirmed_backup(tmp_path):
    flash = FakeFlash()
    backup = make_confirmed_backup(flash, tmp_path)
    rc, out = run(["--write", "--images", str(make_build(tmp_path)), "--confirm-backup", str(backup)], flash, tmp_path)
    assert rc == 0 and "confirmed backup" in out and flash.erases == 1
    assert not (tmp_path / "bk").exists()  # no second backup taken


@pytest.mark.parametrize("breakage,message", [
    ("missing", "does not exist"),
    ("no_sidecar", "missing"),
    ("bad_sha", "sha256 does not match"),
    ("wrong_size", "bytes but this device has"),
    ("other_table", "partition table differs"),
])
def test_DW_9_3_confirmed_backup_is_refused_when_untrustworthy(tmp_path, capsys, breakage, message):
    flash = FakeFlash()
    backup = make_confirmed_backup(flash, tmp_path)
    if breakage == "missing":
        backup = tmp_path / "nope.bin"
    elif breakage == "no_sidecar":
        backup.with_name("full-flash.bin.sha256").unlink()
    elif breakage == "bad_sha":
        backup.with_name("full-flash.bin.sha256").write_text("0" * 64 + "  full-flash.bin\n")
    elif breakage == "wrong_size":
        backup.write_bytes(backup.read_bytes()[:-1])
        backup.with_name("full-flash.bin.sha256").write_text(f"{hashlib.sha256(backup.read_bytes()).hexdigest()}  x\n")
    else:
        data = bytearray(backup.read_bytes())
        data[ota.PT_OFFSET:ota.PT_OFFSET + ota.PT_SIZE] = NOUS_TABLE
        backup.write_bytes(bytes(data))
        backup.with_name("full-flash.bin.sha256").write_text(f"{hashlib.sha256(bytes(data)).hexdigest()}  x\n")
    assert run(["--write", "--images", str(make_build(tmp_path)), "--confirm-backup", str(backup)], flash, tmp_path)[0] == 2
    assert message in refused(capsys)
    assert flash.erases == 0 and flash.writes == []


def test_backup_now_refuses_an_inconsistent_full_read(tmp_path, capsys):
    flash = FakeFlash(fail_read_at="head2")
    assert run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], flash, tmp_path)[0] == 2
    assert "two reads" in refused(capsys)
    assert flash.erases == 0


def test_backup_now_refuses_when_full_read_disagrees_with_table(tmp_path, capsys):
    flash = FakeFlash()
    real_read = flash.read
    flash.read = lambda o, s: (b"\x00" * s) if (o, s) == (0, SIZE) else real_read(o, s)
    assert run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], flash, tmp_path)[0] == 2
    assert "inconsistent" in refused(capsys)
    assert flash.erases == 0


def test_backup_now_refuses_when_disk_copy_differs(tmp_path, capsys, monkeypatch):
    flash = FakeFlash()
    real = ota.write_private

    def corrupt_full(path, data):
        real(path, b"x" + data[1:] if path.name == "full-flash.bin" else data)

    monkeypatch.setattr(ota, "write_private", corrupt_full)
    assert run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], flash, tmp_path)[0] == 2
    assert "on disk does not match" in refused(capsys)
    assert flash.erases == 0


# ---- device checks --------------------------------------------------------------------------

@pytest.mark.parametrize("security,message", [
    ("Chip type: ESP32-C3\nFlash Encryption: Disabled\n", "ESP32-S3"),
    ("Chip type: ESP32-S3\nFlash Encryption: Enabled\n", "ENABLED"),
    ("Chip type: ESP32-S3\nFlash Encryption: Disabled\nSecure Boot: Enabled\n", "secure boot is ENABLED"),
    ("Chip type: ESP32-S3\n", "could not confirm"),
])
def test_DW_9_3_chip_and_protection_checks_refuse_every_mode(tmp_path, capsys, security, message):
    build = make_build(tmp_path)
    for argv in (["--plan", "--images", str(build)], ["--write", "--images", str(build), "--backup-now"], ["--restore", str(tmp_path)]):
        flash = FakeFlash(security=security)
        assert run(argv, flash, tmp_path)[0] == 2
        assert message in refused(capsys)
        assert flash.writes == [] and flash.erases == 0


def test_refuses_non_16mb_flash(tmp_path, capsys):
    flash = FakeFlash(size=8 * 1024 * 1024)
    assert run(["--plan", "--images", str(make_build(tmp_path))], flash, tmp_path)[0] == 2
    assert "16 MB" in refused(capsys)


def test_write_refuses_unknown_device_layout_but_restore_accepts_it(tmp_path, capsys):
    flash = FakeFlash(table=ODD_TABLE)
    assert run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], flash, tmp_path)[0] == 2
    assert "neither the stock" in refused(capsys)
    assert flash.erases == 0
    backup = FakeFlash()
    path = make_confirmed_backup(backup, tmp_path)
    rc, out = run(["--restore", str(path)], flash, tmp_path)
    assert rc == 0 and "device layout unknown" in out


def test_device_already_on_nous_layout_is_a_known_layout(tmp_path):
    flash = FakeFlash(table=NOUS_TABLE)
    rc, out = run(["--plan", "--images", str(make_build(tmp_path))], flash, tmp_path)
    assert rc == 0 and "layout nous-girl-16m_hg36" in out


def test_table_layout_never_raises_on_garbage():
    assert ff.table_layout(b"\x00" * ota.PT_SIZE) == ff.UNKNOWN
    assert ff.table_layout(NOUS_TABLE) == ff.NOUS
    assert ff.table_layout(STOCK_TABLE) == ff.STOCK


# ---- image validation -----------------------------------------------------------------------

@pytest.mark.parametrize("kwargs,message", [
    ({"sums": False}, "has no SHA256SUMS"),
    ({"drop": "xiaozhi.bin"}, "missing image"),
    ({"drop": "ota_data_initial.bin"}, "missing image"),
    ({"corrupt": "generated_assets.bin"}, "does not match its SHA256SUMS"),
    ({"table": ODD_TABLE}, "not the documented 16m_hg36"),
    ({"header": b"\x00\x03\x02\x40"}, "no ESP image header"),
    ({"header": b"\xe9\x03\x02\x20"}, "not built for 16 MB"),
    ({"app_len": 0x580000}, "does not fit its ota_0"),
    ({"assets_len": 0x500001}, "does not fit its assets"),
    ({"otadata_len": 0x2001}, "does not fit its otadata"),
    ({"bootloader_len": 0x8001}, "bootloader image is larger"),
])
def test_DW_9_3_bad_image_sets_are_refused_before_the_device_is_touched(tmp_path, capsys, kwargs, message):
    flash = FakeFlash()
    assert run(["--write", "--images", str(make_build(tmp_path, **kwargs)), "--backup-now"], flash, tmp_path)[0] == 2
    assert message in refused(capsys)
    assert flash.writes == [] and flash.erases == 0 and not (tmp_path / "bk").exists()


def test_images_must_be_a_directory(tmp_path, capsys):
    assert run(["--plan", "--images", str(tmp_path / "nothing")], FakeFlash(), tmp_path)[0] == 2
    assert "not a directory" in refused(capsys)


def test_empty_image_is_refused(tmp_path, capsys):
    build = make_build(tmp_path)
    (build / "ota_data_initial.bin").write_bytes(b"")
    lines = [ln for ln in (build / "SHA256SUMS").read_text().splitlines() if "ota_data" not in ln]
    lines.append(f"{hashlib.sha256(b'').hexdigest()}  ota_data_initial.bin")
    (build / "SHA256SUMS").write_text("\n".join(lines) + "\njunk line\n")
    assert run(["--plan", "--images", str(build)], FakeFlash(), tmp_path)[0] == 2
    assert "is empty" in refused(capsys)


def test_overlapping_regions_are_refused(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(ff, "BOOTLOADER_MAX", 0x20000)
    build = make_build(tmp_path, bootloader_len=0x9000)  # runs into the partition table at 0x8000
    assert run(["--plan", "--images", str(build)], FakeFlash(), tmp_path)[0] == 2
    assert "overlaps" in refused(capsys)


# ---- failures while writing -------------------------------------------------------------------

def test_DW_9_3_readback_mismatch_stops_and_names_the_restore_command(tmp_path, capsys):
    flash = FakeFlash(corrupt_write_at=0x20000)
    assert run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], flash, tmp_path)[0] == 2
    err = refused(capsys)
    backup_dir = next((tmp_path / "bk").iterdir())
    assert "read-back of app does not match" in err and f"--restore {backup_dir}" in err and "Restore NOW" in err
    assert flash.resets == 0 and (0xB00000, 0x2000) not in flash.writes


# ---- DW-9.3: restore returns byte-equal ---------------------------------------------------------

def test_DW_9_3_restore_after_write_returns_the_original_bytes(tmp_path):
    flash = FakeFlash()
    original = bytes(flash.mem)
    assert run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], flash, tmp_path)[0] == 0
    assert bytes(flash.mem) != original
    backup_dir = next((tmp_path / "bk").iterdir())
    flash.writes.clear()
    rc, out = run(["--restore", str(backup_dir)], flash, tmp_path)
    assert rc == 0
    assert bytes(flash.mem) == original
    assert flash.writes == [(0, SIZE)] and flash.resets == 2
    assert "restored and verified byte for byte" in out and "backup layout stock-v1.6.2, device layout nous-girl-16m_hg36" in out


def test_restore_accepts_the_file_path_too(tmp_path):
    source = FakeFlash()
    path = make_confirmed_backup(source, tmp_path)
    flash = FakeFlash(table=NOUS_TABLE)
    assert run(["--restore", str(path)], flash, tmp_path)[0] == 0
    assert bytes(flash.mem) == bytes(source.mem)


def test_restore_readback_mismatch_is_reported_as_not_restored(tmp_path, capsys):
    source = FakeFlash()
    path = make_confirmed_backup(source, tmp_path)
    flash = FakeFlash(table=NOUS_TABLE, fail_read_at=0)
    assert run(["--restore", str(path)], flash, tmp_path)[0] == 2
    assert "NOT restored" in refused(capsys) and flash.resets == 0


@pytest.mark.parametrize("breakage,message", [
    ("missing", "does not exist"),
    ("no_sidecar", "missing"),
    ("bad_sha", "sha256 does not match"),
    ("short", "bytes but this device has"),
    ("no_boot", "does not start with a bootloader"),
    ("bad_table", "partition table"),
])
def test_restore_refuses_untrustworthy_backups(tmp_path, capsys, breakage, message):
    source = FakeFlash()
    path = make_confirmed_backup(source, tmp_path)
    side = path.with_name("full-flash.bin.sha256")
    data = bytearray(path.read_bytes())

    def rewrite(blob):
        path.write_bytes(bytes(blob))
        side.write_text(f"{hashlib.sha256(bytes(blob)).hexdigest()}  x\n")

    if breakage == "missing":
        path = tmp_path / "gone.bin"
    elif breakage == "no_sidecar":
        side.unlink()
    elif breakage == "bad_sha":
        side.write_text("1" * 64 + "\n")
    elif breakage == "short":
        rewrite(data[:-4096])
    elif breakage == "no_boot":
        data[0] = 0
        rewrite(data)
    else:
        data[ota.PT_OFFSET:ota.PT_OFFSET + ota.PT_SIZE] = b"\x00" * ota.PT_SIZE
        rewrite(data)
    flash = FakeFlash(table=NOUS_TABLE)
    assert run(["--restore", str(path)], flash, tmp_path)[0] == 2
    assert message in refused(capsys)
    assert flash.writes == []


# ---- GuardedFlash (the real esptool wrapper, with a fake runner) ---------------------------------

class FakeRunner:
    def __init__(self, returncode=0, stdout="ok"):
        self.calls, self.returncode, self.stdout = [], returncode, stdout

    def __call__(self, cmd, **kw):
        self.calls.append(cmd)
        if "read-flash" in cmd:
            Path(cmd[-1]).write_bytes(b"\x07" * int(cmd[-2]))
        return types.SimpleNamespace(returncode=self.returncode, stdout=self.stdout, stderr="")


def test_guarded_flash_issues_only_allowed_commands():
    runner = FakeRunner(stdout="Detected flash size: 16MB")
    flash = ff.GuardedFlash("/dev/fake", 460800, run=runner)
    flash.security_info()
    assert flash.flash_size() == SIZE
    assert flash.read(0x8000, 16) == b"\x07" * 16
    flash.write(0x20000, b"abc")
    flash.erase_all()
    flash.reset()
    commands = [next(a for a in c if a in ff.ESPTOOL_ALLOWED) for c in runner.calls]
    assert commands == ["get-security-info", "flash-id", "read-flash", "write-flash", "erase-flash", "chip-id"]
    assert [c[c.index("--after") + 1] for c in runner.calls] == ["no-reset"] * 5 + ["hard-reset"]
    assert "460800" in runner.calls[0]


@pytest.mark.parametrize("args", [("write-mem", "0x0", "x"), ("erase-region", "0x0", "0x1000"), ("espefuse",), ()])
def test_guarded_flash_refuses_every_other_esptool_command(args):
    runner = FakeRunner()
    with pytest.raises(ota.Refusal, match="not permitted"):
        ff.GuardedFlash("/dev/fake", run=runner)._esptool(*args)
    assert runner.calls == []


def test_guarded_flash_reports_esptool_failure():
    with pytest.raises(ota.Refusal, match="erase-flash failed"):
        ff.GuardedFlash("/dev/fake", run=FakeRunner(returncode=2, stdout="boom")).erase_all()


def test_main_builds_a_guarded_flash_by_default(monkeypatch, tmp_path, capsys):
    seen = {}

    class Stub(FakeFlash):
        def __init__(self, port, baud):
            super().__init__()
            seen["args"] = (port, baud)

    monkeypatch.setattr(ff, "GuardedFlash", Stub)
    assert ff.main(["--plan", "--images", str(make_build(tmp_path)), "--port", "/dev/x", "--baud", "115200"], out=lambda s: None) == 0
    assert seen["args"] == ("/dev/x", 115200)
    monkeypatch.setattr(ota, "detect_port", lambda: "/dev/auto")
    assert ff.main(["--plan", "--images", str(make_build(tmp_path))], out=lambda s: None) == 0
    assert seen["args"] == ("/dev/auto", None)


def test_dunder_main_runs(monkeypatch, tmp_path):
    import runpy
    monkeypatch.setattr(sys, "argv", ["flash_firmware.py", "--plan", "--images", str(tmp_path / "missing"), "--port", "/dev/none"])
    def refuse(self, *args, **kw):
        raise ota.Refusal("no real esptool in tests")

    monkeypatch.setattr(ota.EsptoolFlash, "_esptool", refuse)
    with pytest.raises(SystemExit) as exc:
        runpy.run_path(str(Path(ff.__file__)), run_name="__main__")
    assert exc.value.code == 2


# ---- exceptions after the erase, sums pin, undo hint --------------------------------------------------

@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired(["esptool"], 1800), OSError("usb gone")])
def test_DW_9_3_timeouts_and_os_errors_after_the_erase_become_a_refusal_with_the_restore_command(tmp_path, capsys, exc):
    flash = FakeFlash()
    flash.raise_on_write = {0x20000: exc}
    assert run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], flash, tmp_path)[0] == 2
    err = refused(capsys)
    backup_dir = next((tmp_path / "bk").iterdir())
    assert "Restore NOW" in err and f"--restore {backup_dir}" in err and "REFUSED" in err
    assert flash.erases == 1 and flash.resets == 0


def test_a_failed_reboot_after_a_verified_write_says_so_and_does_not_call_it_half_written(tmp_path, capsys):
    flash = FakeFlash()
    flash.raise_on_reset = OSError("no port")
    assert run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], flash, tmp_path)[0] == 2
    err = refused(capsys)
    assert "written and verified" in err and "replug" in err and "Restore NOW" not in err


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired(["esptool"], 1800), OSError("usb gone")])
def test_restore_exceptions_become_a_refusal_that_says_to_retry(tmp_path, capsys, exc):
    source = FakeFlash()
    path = make_confirmed_backup(source, tmp_path)
    flash = FakeFlash(table=NOUS_TABLE)
    flash.raise_on_write = {0: exc}
    assert run(["--restore", str(path)], flash, tmp_path)[0] == 2
    assert "NOT restored" in refused(capsys)


def test_plan_prints_the_sums_sha_and_a_matching_pin_is_accepted(tmp_path):
    build = make_build(tmp_path)
    digest = hashlib.sha256((build / "SHA256SUMS").read_bytes()).hexdigest()
    rc, out = run(["--plan", "--images", str(build)], FakeFlash(), tmp_path)
    assert rc == 0 and digest in out
    rc, _ = run(["--plan", "--images", str(build), "--expect-sums-sha256", digest.upper()], FakeFlash(), tmp_path)
    assert rc == 0


def test_a_wrong_pin_refuses_before_any_backup_or_erase(tmp_path, capsys):
    flash = FakeFlash()
    argv = ["--write", "--images", str(make_build(tmp_path)), "--backup-now", "--expect-sums-sha256", "0" * 64]
    assert run(argv, flash, tmp_path)[0] == 2
    assert "not the pinned" in refused(capsys)
    assert flash.erases == 0 and not (tmp_path / "bk").exists()


def test_undo_hint_names_stock_only_for_a_stock_device_and_points_at_the_original_backup_otherwise(tmp_path):
    _, stock_out = run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], FakeFlash(), tmp_path)
    assert "Undo (stock firmware back)" in stock_out and "20261204-011757" not in stock_out
    assert "set-firmware.sh nous-girl" in stock_out
    _, nous_out = run(["--write", "--images", str(make_build(tmp_path / "again")), "--backup-now"],
                      FakeFlash(table=NOUS_TABLE), tmp_path / "again")
    assert "stock firmware back" not in nous_out and "before this run" in nous_out and "20261204-011757" in nous_out


# ---- --update: app-only, no erase -------------------------------------------------------------------

def ota_entry(seq, state=2, good_crc=True):
    crc = zlib.crc32(struct.pack("<I", seq), 0xFFFFFFFF) if good_crc else 0x12345678
    return struct.pack("<I20sII", seq, b"\xff" * 20, state, crc).ljust(ff.OTA_SECTOR, b"\xff")


def nous_flash(otadata=None, assets_match=False, **kw):
    """A robot that already runs 16m_hg36 (the app and assets of an earlier build, Wi-Fi in NVS)."""
    flash = FakeFlash(table=NOUS_TABLE, **kw)
    flash.mem[0x20000:0x20100] = b"OLDAPP" * 40 + b"\0" * 16
    if otadata is not None:
        flash.mem[0xD000:0xD000 + 0x2000] = otadata
    if assets_match:
        flash.mem[0xB00000:0xB00000 + 0x2000] = bytes([3]) * 0x2000
    return flash


UPDATE = ["--update", "--backup-now"]


def test_update_writes_only_the_app_and_keeps_settings(tmp_path):
    build, flash = make_build(tmp_path), nous_flash(assets_match=True)
    before = bytes(flash.mem)
    rc, out = run(UPDATE + ["--images", str(build)], flash, tmp_path)
    assert rc == 0
    assert flash.erases == 0 and flash.resets == 1
    assert flash.writes == [(0x20000, 0x3000)]  # assets identical on the device: not rewritten
    assert bytes(flash.mem[0x20000:0x23000]) == (build / "xiaozhi.bin").read_bytes()
    assert bytes(flash.mem[:0x20000]) == before[:0x20000]  # bootloader, table, NVS, otadata, phy_init untouched
    assert bytes(flash.mem[0x9000:0x9010]) == b"WIFI-CREDENTIALS"
    assert bytes(flash.mem[0x23000:]) == before[0x23000:]
    assert "wrote and verified app at 0x20000" in out and "settings kept" in out
    backup_dir = next((tmp_path / "bk").iterdir())
    assert (backup_dir / "full-flash.bin").read_bytes() == before
    assert f"--restore {backup_dir}" in out
    assert "nothing is written until" not in out  # the footer belongs to --plan only


def test_update_writes_changed_assets_too(tmp_path):
    build, flash = make_build(tmp_path), nous_flash()
    rc, _ = run(UPDATE + ["--images", str(build)], flash, tmp_path)
    assert rc == 0
    assert flash.writes == [(0x20000, 0x3000), (0xB00000, 0x2000)]
    assert bytes(flash.mem[0xB00000:0xB02000]) == bytes([3]) * 0x2000
    assert flash.erases == 0


def test_update_with_confirmed_backup(tmp_path):
    flash = nous_flash()
    backup = make_confirmed_backup(flash, tmp_path)
    rc, out = run(["--update", "--confirm-backup", str(backup), "--images", str(make_build(tmp_path))], flash, tmp_path)
    assert rc == 0 and "confirmed backup" in out and not (tmp_path / "bk").exists()


def test_update_needs_a_backup_option(tmp_path, capsys):
    flash = nous_flash()
    assert run(["--update", "--images", str(make_build(tmp_path))], flash, tmp_path)[0] == 2
    assert "exactly one of --backup-now or --confirm-backup" in refused(capsys)
    assert flash.writes == []


def test_update_needs_images(tmp_path, capsys):
    assert run(UPDATE, nous_flash(), tmp_path)[0] == 2
    assert "--images" in refused(capsys)


@pytest.mark.parametrize("table,message", [(STOCK_TABLE, "16m_hg36"), (ODD_TABLE, "neither the stock")])
def test_update_refuses_any_layout_but_16m_hg36(tmp_path, capsys, table, message):
    flash = FakeFlash(table=table)
    assert run(UPDATE + ["--images", str(make_build(tmp_path))], flash, tmp_path)[0] == 2
    assert message in refused(capsys)
    assert flash.writes == [] and flash.erases == 0 and not (tmp_path / "bk").exists()


@pytest.mark.parametrize("otadata,message", [
    (ota_entry(2) + b"\xff" * 0x1000, "boot slot is ota_1"),  # seq 2 -> ota_1
    (ota_entry(1) + ota_entry(2), "boot slot is ota_1"),  # newest entry wins
    (ota_entry(1, good_crc=False) + b"\xff" * 0x1000, "neither blank nor a valid entry"),
    (b"\x00" * 0x1000 + b"\xff" * 0x1000, "neither blank nor a valid entry"),
    (ota_entry(3) + ota_entry(3), "ambiguous"),
    (ota_entry(0) + b"\xff" * 0x1000, "ambiguous"),
    (ota_entry(1, state=1) + b"\xff" * 0x1000, "not valid"),  # pending verify
    (ota_entry(1, state=3) + b"\xff" * 0x1000, "not valid"),  # invalid
])
def test_update_refuses_unless_otadata_clearly_says_ota_0(tmp_path, capsys, otadata, message):
    flash = nous_flash(otadata)
    assert run(UPDATE + ["--images", str(make_build(tmp_path))], flash, tmp_path)[0] == 2
    assert message in refused(capsys)
    assert flash.writes == [] and flash.erases == 0 and not (tmp_path / "bk").exists()


@pytest.mark.parametrize("otadata", [
    b"\xff" * 0x2000,  # fresh flash: blank otadata boots ota_0
    ota_entry(1) + b"\xff" * 0x1000,
    b"\xff" * 0x1000 + ota_entry(1),  # only the second sector is valid
    ota_entry(3) + ota_entry(2),  # seq 3 -> ota_0
    ota_entry(1, state=0xFFFFFFFF) + b"\xff" * 0x1000,
])
def test_boot_slot_ota_0_cases(otadata):
    assert ff.boot_slot(otadata) == "ota_0"


def test_boot_slot_refuses_wrong_size():
    with pytest.raises(ff.Refusal, match="expected 8192"):
        ff.boot_slot(b"\xff" * 100)


def test_update_refuses_bad_images_before_touching_the_device(tmp_path, capsys):
    flash = nous_flash()
    assert run(UPDATE + ["--images", str(make_build(tmp_path, corrupt="xiaozhi.bin"))], flash, tmp_path)[0] == 2
    assert "does not match its SHA256SUMS" in refused(capsys)
    assert flash.writes == [] and not (tmp_path / "bk").exists()


def test_update_honours_the_pinned_sums_sha(tmp_path, capsys):
    flash = nous_flash()
    assert run(UPDATE + ["--images", str(make_build(tmp_path)), "--expect-sums-sha256", "0" * 64], flash, tmp_path)[0] == 2
    assert "pinned" in refused(capsys)
    assert flash.writes == []


def test_update_readback_mismatch_names_the_restore_command(tmp_path, capsys):
    flash = nous_flash(corrupt_write_at=0x20000)
    assert run(UPDATE + ["--images", str(make_build(tmp_path))], flash, tmp_path)[0] == 2
    err = refused(capsys)
    backup_dir = next((tmp_path / "bk").iterdir())
    assert "read-back of app does not match" in err and f"--restore {backup_dir}" in err and "Restore NOW" in err
    assert flash.resets == 0 and flash.erases == 0


def test_update_write_error_names_the_restore_command(tmp_path, capsys):
    flash = nous_flash()
    flash.raise_on_write[0x20000] = subprocess.TimeoutExpired("esptool", 1)
    assert run(UPDATE + ["--images", str(make_build(tmp_path))], flash, tmp_path)[0] == 2
    assert "Restore NOW" in refused(capsys)
    assert flash.erases == 0


def test_update_detects_nvs_changed_underneath(tmp_path, capsys):
    flash = nous_flash()
    real_write = flash.write

    def write_and_clobber(offset, data):
        real_write(offset, data)
        flash.mem[0x9000:0x9004] = b"XXXX"

    flash.write = write_and_clobber
    assert run(UPDATE + ["--images", str(make_build(tmp_path))], flash, tmp_path)[0] == 2
    err = refused(capsys)
    assert "NVS / otadata / phy_init changed" in err and "Restore NOW" in err
    assert flash.resets == 0


def test_update_reboot_failure_is_reported_after_a_verified_write(tmp_path, capsys):
    flash = nous_flash()
    flash.raise_on_reset = OSError("usb gone")
    assert run(UPDATE + ["--images", str(make_build(tmp_path))], flash, tmp_path)[0] == 2
    assert "written and verified, but the reboot failed" in refused(capsys)


@pytest.mark.parametrize("argv", [["--update", "--restore", "x"], ["--update", "--write"], ["--update", "--plan"]])
def test_update_is_exclusive_with_the_other_modes(tmp_path, argv):
    with pytest.raises(SystemExit):
        run(argv, nous_flash(), tmp_path)


# ---- --plan names the mode that applies ----------------------------------------------------------

def test_plan_on_a_set_up_robot_shows_update_mode_and_writes_nothing(tmp_path):
    build, flash = make_build(tmp_path), nous_flash(assets_match=True)
    before = bytes(flash.mem)
    rc, out = run(["--plan", "--images", str(build)], flash, tmp_path)
    assert rc == 0 and bytes(flash.mem) == before
    assert flash.writes == [] and flash.erases == 0 and flash.resets == 0
    assert "mode: update (--update --backup-now)" in out and "boot slot ota_0" in out and "NO erase" in out
    assert out.endswith("nothing is written until you run --update")
    assert "0x0020000" in out and "0x0b00000" not in out
    assert "assets: the device already holds exactly these bytes" in out
    assert "never written in update mode: bootloader, partition table, otadata, NVS (0x9000)" in out
    assert "nothing is written until you run --update" in out


def test_plan_update_lists_assets_when_they_differ(tmp_path):
    rc, out = run(["--plan", "--images", str(make_build(tmp_path))], nous_flash(), tmp_path)
    assert rc == 0 and "0x0b00000" in out and "already holds" not in out


def test_plan_on_a_stock_robot_shows_first_install_mode(tmp_path):
    rc, out = run(["--plan", "--images", str(make_build(tmp_path))], FakeFlash(), tmp_path)
    assert rc == 0 and "mode: first install (--write)" in out and "wiped" in out
    assert "nothing is written until you run --write" in out


def test_plan_says_when_update_is_not_possible(tmp_path):
    flash = nous_flash(ota_entry(2) + b"\xff" * 0x1000)
    rc, out = run(["--plan", "--images", str(make_build(tmp_path))], flash, tmp_path)
    assert rc == 0 and "--update is NOT possible here" in out and "boot slot is ota_1" in out
    assert "do not use it on a robot that is set up" in out


def test_write_no_longer_claims_nothing_is_written(tmp_path):
    rc, out = run(["--write", "--images", str(make_build(tmp_path)), "--backup-now"], FakeFlash(), tmp_path)
    assert rc == 0 and "nothing is written until" not in out
