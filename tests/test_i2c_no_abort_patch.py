"""deploy/robot/nous-girl-build/i2c-no-abort.patch (2026-12-09): a bus error no longer reboots her.

At 01:23 a 100 ms timeout reading the power chip (battery status in the status bar) hit ESP_ERROR_CHECK in
I2cDevice::ReadReg and abort()ed the robot mid-conversation. Now reads and writes are retried (3 tries, 200 ms each),
then logged (rate-limited) and survived: a read yields zeros. Checked here: the files it touches, that no
ESP_ERROR_CHECK is left on a transfer, build.sh's switch and order, the host test, and with NOUS_GIRL_CHECKOUT set the
clean apply to pristine dj7. AI-drafted (Claude Opus 5.5); human review pending.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "i2c-no-abort.patch").read_text(encoding="utf-8")
COMMON = "main/boards/common/"


def section(path):
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?(?=^diff --git |\Z)", PATCH, re.S | re.M)
    assert m, path
    return m.group(0)


def new_file(path):
    lines = section(path).split("\n@@", 1)[1].split("\n", 1)[1].splitlines()
    return "\n".join(ln[1:] for ln in lines if ln.startswith("+")) + "\n"


def test_touches_only_the_i2c_device_and_its_rule():
    assert sorted(re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)) == [COMMON + "i2c_device.cc", COMMON + "i2c_retry_logic.h"]


def test_no_transfer_aborts_any_more():
    d = section(COMMON + "i2c_device.cc")
    removed = [ln for ln in d.splitlines() if ln.startswith("-") and not ln.startswith("---")]
    added = [ln for ln in d.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    assert sum("ESP_ERROR_CHECK(i2c_master_transmit" in ln for ln in removed) == 4
    assert not any("ESP_ERROR_CHECK" in ln for ln in added)
    body = "\n".join(added)
    assert body.count("i2c_retry::WithRetry") == 4 and "memset(buffer, 0, length);" in body and "return 0;" in body


@pytest.mark.skipif(shutil.which("g++") is None, reason="needs g++")
def test_host_test_passes_under_sanitizers(tmp_path):
    (tmp_path / "i2c_retry_logic.h").write_text(new_file(COMMON + "i2c_retry_logic.h"))
    exe = tmp_path / "t"
    b = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-I",
                        str(tmp_path), str(BUILD / "host-tests" / "test_i2c_retry.cc"), "-o", str(exe)],
                       capture_output=True, text=True)
    assert b.returncode == 0, b.stderr
    r = subprocess.run([str(exe)], capture_output=True, text=True)
    assert r.returncode == 0 and re.search(r"(\d+)/\1 checks passed", r.stdout), r.stdout


def test_build_sh_applies_it_last_with_its_switch():
    sh = (BUILD / "build.sh").read_text()
    assert "--no-i2c-no-abort-patch) i2c_patch=0 ;;" in sh and "--no-i2c-no-abort-patch" in sh.splitlines()[4]
    assert sh.index('voice-tls.patch")') < sh.index('i2c-no-abort.patch")')
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patch applies to pristine dj7")
def test_applies_cleanly_to_pristine_dj7_and_the_switch_leaves_it_out(tmp_path):
    env = {**os.environ, "IDF_PATH": str(tmp_path)}
    co = os.environ["NOUS_GIRL_CHECKOUT"]
    r = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / "w"), "--prepare-only"],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert (tmp_path / "w" / "fw" / COMMON / "i2c_retry_logic.h").exists()
    assert not list((tmp_path / "w" / "fw").rglob("*.rej")) and not list((tmp_path / "w" / "fw").rglob("*.orig"))
    r = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / "n"), "--prepare-only", "--no-i2c-no-abort-patch"],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    assert not (tmp_path / "n" / "fw" / COMMON / "i2c_retry_logic.h").exists()
