"""The robot's Settings > Flashcards page: deploy/robot/nous-girl-build/anki-deck-menu.patch (fourth patch, applied after the
wake-word, overlay and menu patches). Checked for shape and for the safety rules that matter on the robot (the LVGL callbacks never
touch the network, only the overlay task sends, the key is never logged, the list is held only while the page is open), and its
pure-logic header is pulled out of the patch and run through the C++ host test with the sanitizers, so the tested code is exactly
the code that gets built. Set NOUS_GIRL_CHECKOUT to a nous-girl-stackchan checkout to also prove all four patches apply cleanly
to pristine dj7. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_focus_timer_firmware_patch import new_file

BUILD = Path(__file__).resolve().parent.parent / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "anki-deck-menu.patch").read_text(encoding="utf-8")
OVERLAY = (BUILD / "focus-timer-overlay.patch").read_text(encoding="utf-8")
MENU = (BUILD / "focus-timer-menu.patch").read_text(encoding="utf-8")
CORE = "main/boards/m5stack/core-s3/"


def file_hunks(path: str) -> str:
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?\n(.*?)(?=^diff --git |\Z)", PATCH, re.S | re.M)
    assert m, path
    return "\n".join(ln[1:] for ln in m.group(1).splitlines() if ln.startswith("+") and not ln.startswith("+++"))


def test_patch_touches_exactly_the_flashcard_files():
    files = re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)
    assert sorted(files) == sorted(CORE + n for n in ("hg_anki_logic.h", "hg_settings.cc", "hg_timer_overlay.cc", "hg_timer_overlay.h"))
    assert "--- /dev/null" in PATCH                                       # the logic header is a new file


def test_build_sh_applies_it_fourth_and_can_be_told_not_to():
    sh = (BUILD / "build.sh").read_text(encoding="utf-8")
    assert (sh.index("jenny-wake-word.patch\"") < sh.index("focus-timer-overlay.patch\"")
            < sh.index("focus-timer-menu.patch\"") < sh.index("anki-deck-menu.patch\""))
    assert "--no-anki-patch" in sh and "anki_patch" in sh
    assert sh.index("anki-deck-menu.patch\"") < sh.index("fi", sh.index("focus-timer-overlay.patch\""))   # inside the overlay's `if`
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


def test_patch_is_public_safe():
    assert not re.search(r"/home/|/Users/|\b(?:\d{1,3}\.){3}\d{1,3}\b(?<!192\.0\.2\.\d)", PATCH)
    assert not re.search(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", PATCH.replace("aa:bb:cc:dd:ee:ff", ""))
    assert not re.search(r'"https?://', "\n".join(ln for ln in PATCH.splitlines() if ln.startswith("+")))
    assert not re.search(r"[0-9a-f]{64}", PATCH)


def test_the_tap_callbacks_never_touch_the_network_or_flash():
    added = file_hunks(CORE + "hg_settings.cc")
    assert added.count("hg_timer::RequestDecks(") == 4                    # refresh, clear, pick, open
    for forbidden in ("socket", "connect(", "send(", "recv(", "getaddrinfo", "Exchange", "DeckSend", "nvs_", "xTaskCreate", "HttpClient"):
        assert forbidden not in added, forbidden
    assert not re.search(r"\bSettings\s*\w*\s*\(", "\n".join(ln for ln in added.splitlines() if not ln.lstrip().startswith("//")))


def test_request_decks_only_stores_and_wakes_the_task():
    cc = file_hunks(CORE + "hg_timer_overlay.cc")
    body = cc[cc.index("void RequestDecks("):cc.index("DeckView DeckSnapshot()")]
    for forbidden in ("Exchange", "DeckSend", "Settings", "socket", "lv_", "DisplayLock"):
        assert forbidden not in body, forbidden
    assert "xTaskNotifyGive(g_task)" in body and "g_ready" in body


def test_only_the_overlay_task_sends_and_only_while_idle_over_a_plain_socket():
    cc = file_hunks(CORE + "hg_timer_overlay.cc")
    assert cc.count("DeckSend(url, dc, &list)") == 1
    block = cc[cc.index("// Settings > Flashcards: same rules"):]
    assert "kDeviceStateIdle" in block[:block.index("DeckSend(url")] and "g_deck_slot.Take(" in block
    assert "HttpClient" not in cc and "Exchange(host, port, req, &raw, hg_anki::kMaxReply + 1024)" in cc
    assert "uxTaskGetStackHighWaterMark" in block                           # the stack watermark is logged on every exchange


def test_the_key_and_names_are_never_logged():
    for path in (CORE + "hg_timer_overlay.cc", CORE + "hg_settings.cc"):
        for line in file_hunks(path).splitlines():
            if "ESP_LOG" in line:
                assert not re.search(r"\b(key|token|req|raw|body|dc|cmd|list|title)\b\s*[,)]", line), line
    assert "key.assign(key.size(), '\\0')" in file_hunks(CORE + "hg_timer_overlay.cc")


def test_the_list_lives_only_while_the_page_is_open():
    s, cc = file_hunks(CORE + "hg_settings.cc"), file_hunks(CORE + "hg_timer_overlay.cc")
    assert "hg_timer::SetDeckPageOpen(true)" in s and "hg_timer::SetDeckPageOpen(false)" in s
    assert "lv_timer_delete(dp->timer)" in s and "delete dp;" in s
    assert "g_decks.reset()" in cc and "g_deck_open.load()" in cc


def test_the_list_is_bounded_and_the_stack_is_unchanged():
    cc, s = file_hunks(CORE + "hg_timer_overlay.cc"), file_hunks(CORE + "hg_settings.cc")
    assert "kMaxDeckRows = 100" in s and "lv_obj_scroll_to_y(g_body, keep_y" in s
    assert "raw.reserve(hg_anki::kMaxReply + 1024)" in cc
    assert "7168" not in PATCH and "xTaskCreate" not in cc                  # the task and its stack are the overlay patch's, untouched
    assert re.search(r"\"hg_timer\", 7168", MENU)                             # the menu patch's 7168 stays


def test_the_page_is_wired_into_the_settings_menu():
    s = file_hunks(CORE + "hg_settings.cc")
    assert '{"flash", LV_SYMBOL_DIRECTORY " Flashcards"}' in s and '{"flash", "Flashcards", PageAnki}' in s
    assert "| timer | flash | about" in s


def test_a_409_reloads_the_list():
    cc = file_hunks(CORE + "hg_timer_overlay.cc")
    assert "hg_anki::Result::kStale" in cc and "hg_anki::Kind::kLoad" in cc


def _extract(tmp_path):
    for name, src, text in (("hg_timer_logic.h", OVERLAY, OVERLAY), ("hg_timer_menu_logic.h", MENU, MENU), ("hg_anki_logic.h", PATCH, PATCH)):
        (tmp_path / name).write_text(new_file(text, CORE + name), encoding="utf-8")


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")
def test_host_tests_for_the_flashcard_logic_pass(tmp_path):
    _extract(tmp_path)
    exe = tmp_path / "t"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-I", str(tmp_path), str(BUILD / "host-tests" / "test_hg_anki.cc"), "-o", str(exe)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"\d+ checks, 0 failed", run.stdout)


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patches apply to pristine dj7")
def test_all_four_patches_apply_cleanly_to_pristine_dj7_through_build_sh(tmp_path):
    work = tmp_path / "work"
    run = subprocess.run(["bash", str(BUILD / "build.sh"), os.environ["NOUS_GIRL_CHECKOUT"], str(work), "--prepare-only", "--no-sync-patch"],
                         capture_output=True, text=True, env={**os.environ, "IDF_PATH": "/unused"})
    assert run.returncode == 0, run.stdout + run.stderr
    assert "FAILED" not in run.stdout + run.stderr and "fuzz" not in run.stdout and ".rej" not in run.stdout
    assert not list(work.rglob("*.rej")) and not list(work.rglob("*.orig"))
    assert (work / "fw" / CORE / "hg_anki_logic.h").read_text(encoding="utf-8") == new_file(PATCH, CORE + "hg_anki_logic.h")
