"""The robot's Settings > Focus timer page: deploy/robot/nous-girl-build/focus-timer-menu.patch (third patch, applied after the
wake-word and overlay patches). Checked for shape and for the safety rules that matter on the robot (the LVGL callback never
touches the network, only the overlay task sends, the key is never logged), and its pure-logic header is pulled out of the patch
and run through the C++ host test with the sanitizers, so the tested code is exactly the code that gets built.
Set NOUS_GIRL_CHECKOUT to a nous-girl-stackchan checkout to also prove all three patches apply cleanly to pristine dj7.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_focus_timer_firmware_patch import new_file

BUILD = Path(__file__).resolve().parent.parent / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "focus-timer-menu.patch").read_text(encoding="utf-8")
OVERLAY = (BUILD / "focus-timer-overlay.patch").read_text(encoding="utf-8")
CORE = "main/boards/m5stack/core-s3/"


def file_hunks(path: str) -> str:
    """The added lines ('+') of one file's diff in the menu patch."""
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?\n(.*?)(?=^diff --git |\Z)", PATCH, re.S | re.M)
    assert m, path
    return "\n".join(ln[1:] for ln in m.group(1).splitlines() if ln.startswith("+") and not ln.startswith("+++"))


def test_patch_touches_exactly_the_menu_files():
    files = re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)
    assert sorted(files) == sorted([CORE + n for n in ("hg_settings.cc", "hg_timer_menu_logic.h", "hg_timer_overlay.cc", "hg_timer_overlay.h")]
                                   + ["main/ota.cc"])


def test_build_sh_applies_it_third_and_can_be_told_not_to():
    sh = (BUILD / "build.sh").read_text(encoding="utf-8")
    assert sh.index("jenny-wake-word.patch\"") < sh.index("focus-timer-overlay.patch\"") < sh.index("focus-timer-menu.patch\"")
    assert "--no-menu-patch" in sh and "menu_patch" in sh
    # the menu patch builds on the overlay's files, so it is inside the overlay's `if`
    assert sh.index("focus-timer-menu.patch\"") < sh.index("fi", sh.index("focus-timer-overlay.patch\""))
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


def test_patch_is_public_safe():
    assert not re.search(r"/home/|/Users/|\b(?:\d{1,3}\.){3}\d{1,3}\b(?<!192\.0\.2\.\d)", PATCH)
    assert not re.search(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", PATCH.replace("aa:bb:cc:dd:ee:ff", ""))
    assert not re.search(r'"https?://', "\n".join(ln for ln in PATCH.splitlines() if ln.startswith("+")))
    assert not re.search(r"[0-9a-f]{64}", PATCH)             # no real key


def test_the_tap_callback_never_touches_the_network_or_flash():
    """hg_settings.cc runs in the LVGL task: it may only hand a Command to hg_timer::Request."""
    added = file_hunks(CORE + "hg_settings.cc")
    assert "hg_timer::Request(c)" in added
    for forbidden in ("socket", "connect(", "send(", "recv(", "getaddrinfo", "Exchange", "Send(", "nvs_", "xTaskCreate", "Work("):
        assert forbidden not in added, forbidden
    assert not re.search(r"\bSettings\s*\w*\s*\(", "\n".join(ln for ln in added.splitlines() if not ln.lstrip().startswith("//")))   # no NVS


def test_request_only_stores_and_wakes_the_task():
    cc = file_hunks(CORE + "hg_timer_overlay.cc")
    body = cc[cc.index("void Request(const Command& cmd)"):cc.index("std::string StatusText()")]
    for forbidden in ("Exchange", "Send(", "Settings", "socket", "lv_", "DisplayLock"):
        assert forbidden not in body, forbidden
    assert "xTaskNotifyGive(g_task)" in body and "g_ready" in body       # nothing is queued before boot has settled


def test_only_the_overlay_task_sends_and_only_while_idle():
    cc = file_hunks(CORE + "hg_timer_overlay.cc")
    assert cc.count("Send(url, cmd, &snap)") == 1                          # one call site
    loop = cc[cc.index("// A Settings press (Request)"):]
    assert "GetDeviceState() == kDeviceStateIdle" in loop[:loop.index("Send(url")]
    assert "g_slot.Take(" in loop and "kActionWaitMs" in file_hunks(CORE + "hg_timer_menu_logic.h")


def test_the_key_is_never_logged_or_put_in_a_message():
    for path in (CORE + "hg_timer_overlay.cc", "main/ota.cc", CORE + "hg_settings.cc"):
        added = file_hunks(path)
        for line in added.splitlines():
            if "ESP_LOG" in line:
                assert re.fullmatch(r'\s*ESP_LOG[IWE]\(TAG, "[^"%]*"\);', line) or "settings press" in line, line
                assert not re.search(r"\b(key|token|req|apps_tok|valuestring)\b\s*[,)]", line), line
    cc = file_hunks(CORE + "hg_timer_overlay.cc")
    assert "key.assign(key.size(), '\\0')" in cc                              # not kept around after building the request
    assert "OutcomeText" in cc and "SetResult(" in cc


def test_ota_stores_only_a_well_formed_key_and_leaves_it_alone_when_absent():
    ota = file_hunks("main/ota.cc")
    assert 'cJSON_GetObjectItem(root, "apps")' in ota and '"apps_tok"' in ota and 'Settings hg("hg", true)' in ota
    assert "strlen(token->valuestring) == 64" in ota and "isxdigit" in ota
    assert "if (hg.GetString(\"apps_tok\") != token->valuestring)" in ota        # no flash write when unchanged
    assert "SetString(\"apps_tok\", \"\")" not in ota and "Erase" not in ota       # a server that sends none never clears it


def test_the_page_is_wired_into_the_settings_menu():
    s = file_hunks(CORE + "hg_settings.cc")
    assert '{"timer", LV_SYMBOL_LOOP " Focus timer"}' in s and '{"timer", "Focus timer", PageTimer}' in s
    assert "for (int m : hg_timer::kPresetMinutes)" in s and "hg_timer::Action::kStop" in s
    assert "lv_timer_delete(tp->timer); delete tp;" in s                       # the page's timer dies with the page
    assert "| timer | about" in s                                              # the voice tool's page list knows it
    assert re.search(r"kPresetMinutes\[\] = \{5, 15, 25, 50\}", file_hunks(CORE + "hg_timer_menu_logic.h"))


def test_overlay_patch_itself_is_unchanged_in_shape():
    """The menu patch layers on top: the overlay patch still creates the same four files on its own."""
    files = re.findall(r"^diff --git a/(\S+) b/", OVERLAY, re.M)
    assert CORE + "hg_timer_menu_logic.h" not in files and "main/ota.cc" not in files


def _extract(tmp_path):
    (tmp_path / "hg_timer_logic.h").write_text(new_file(OVERLAY, CORE + "hg_timer_logic.h"), encoding="utf-8")
    (tmp_path / "hg_timer_menu_logic.h").write_text(new_file(PATCH, CORE + "hg_timer_menu_logic.h"), encoding="utf-8")


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")
def test_host_tests_for_the_menu_logic_pass(tmp_path):
    _extract(tmp_path)
    exe = tmp_path / "t"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-I", str(tmp_path), str(BUILD / "host-tests" / "test_hg_timer_menu.cc"), "-o", str(exe)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"\d+ checks, 0 failed", run.stdout)


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patches apply to pristine dj7")
def test_all_three_patches_apply_cleanly_to_pristine_dj7_through_build_sh(tmp_path):
    work = tmp_path / "work"
    run = subprocess.run(["bash", str(BUILD / "build.sh"), os.environ["NOUS_GIRL_CHECKOUT"], str(work), "--prepare-only"],
                         capture_output=True, text=True, env={**os.environ, "IDF_PATH": "/unused"})
    assert run.returncode == 0, run.stdout + run.stderr
    assert "FAILED" not in run.stdout + run.stderr and "fuzz" not in run.stdout and ".rej" not in run.stdout
    assert not list(work.rglob("*.rej")) and not list(work.rglob("*.orig"))
    built = (work / "fw" / CORE / "hg_timer_menu_logic.h").read_text(encoding="utf-8")
    assert built == new_file(PATCH, CORE + "hg_timer_menu_logic.h")
