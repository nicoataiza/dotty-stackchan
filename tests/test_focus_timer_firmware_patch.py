"""The robot half of the focus timer: deploy/robot/nous-girl-build/focus-timer-overlay.patch.

The patch is checked for shape (what it touches, that build.sh applies it second, that it carries no private data), and
its pure-logic header (hg_timer_logic.h) is pulled out of the patch itself and run through the C++ host test with g++
and the address/undefined-behaviour sanitizers, so the tested code is exactly the code that gets built into the firmware.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

BUILD = Path(__file__).resolve().parent.parent / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "focus-timer-overlay.patch").read_text(encoding="utf-8")
CORE = "main/boards/m5stack/core-s3/"


def new_file(patch: str, path: str) -> str:
    """The body of a file the patch creates (its '+' lines)."""
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?\n--- /dev/null\n\+\+\+ b/\S+\n@@ [^\n]*\n(.*?)(?=^diff --git |\Z)",
                  patch, re.S | re.M)
    assert m, path
    lines = m.group(1).splitlines()
    assert all(ln.startswith("+") for ln in lines)
    return "\n".join(ln[1:] for ln in lines) + "\n"


def test_patch_touches_exactly_the_overlay_files_and_the_board():
    files = re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)
    assert files == [CORE + n for n in ("hg_timer_logic.h", "hg_timer_overlay.h", "hg_timer_overlay.cc", "m5stack_core_s3.cc")]


def test_patch_leaves_the_wake_word_patch_files_alone():
    wake = (BUILD / "jenny-wake-word.patch").read_text(encoding="utf-8")
    ours = set(re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M))
    assert ours.isdisjoint(re.findall(r"^diff --git a/(\S+) b/", wake, re.M))   # each applies to pristine dj7 on its own


def test_build_sh_applies_it_after_the_wake_word_patch_unless_asked_not_to():
    sh = (BUILD / "build.sh").read_text(encoding="utf-8")
    assert sh.index("jenny-wake-word.patch\"") < sh.index("focus-timer-overlay.patch\"")
    assert "--no-timer-patch" in sh and "timer_patch" in sh
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


def test_patch_is_public_safe():
    assert not re.search(r"/home/|/Users/|\b(?:\d{1,3}\.){3}\d{1,3}\b(?<!192\.0\.2\.\d)", PATCH)
    assert not re.search(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", PATCH)
    assert "your-server.example.invalid" not in "".join(ln for ln in PATCH.splitlines() if ln.startswith("+"))


def test_only_polls_the_saved_plain_http_server_and_never_a_hardcoded_address():
    cc = new_file(PATCH, CORE + "hg_timer_overlay.cc")
    assert 'Settings s("wifi", false)' in cc and '"ota_url"' in cc and "BaseFromOtaUrl" in cc
    assert not re.search(r'"https?://', cc)


def test_alert_is_keyed_on_the_timer_id_not_rev():
    h = new_file(PATCH, CORE + "hg_timer_logic.h")
    assert "alerted_id_" in h and "rev" in h and "alerted_rev" not in h


def test_wiring_taps_and_led_hooks_in_the_board_file():
    assert "hg_timer::AlertShown()" in PATCH and "hg_timer::DismissAlert()" in PATCH
    assert "hg_timer::Start(GetDisplay(), std::move(th))" in PATCH
    assert 'ApplyLight("normal"' in PATCH        # the LED pulse hands the lights back


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")
def test_host_tests_for_the_pure_logic_pass(tmp_path):
    (tmp_path / "hg_timer_logic.h").write_text(new_file(PATCH, CORE + "hg_timer_logic.h"), encoding="utf-8")
    exe = tmp_path / "t"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-I", str(tmp_path), str(BUILD / "host-tests" / "test_hg_timer.cc"), "-o", str(exe)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"\d+ checks, 0 failed", run.stdout)
