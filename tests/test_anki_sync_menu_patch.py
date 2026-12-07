"""The robot's Sync button on Settings > Flashcards: deploy/robot/nous-girl-build/anki-sync.patch (fifth patch, applied after
anki-deck-menu.patch and before perf-tune). Checked for shape and for the safety rules that matter on the robot (the tap only
stores a command, only the overlay task touches the network and only through the existing plain-socket DeckSend, the follow-up
reads are bounded, the stack is unchanged, nothing is logged that should not be), and the pure-logic header is rebuilt from the two
patches and run through the C++ host tests with the sanitizers, so the tested code is exactly the code that gets built. Set
NOUS_GIRL_CHECKOUT to a nous-girl-stackchan checkout to also prove every patch applies cleanly to pristine dj7 in build.sh order,
with and without --diag. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_focus_timer_firmware_patch import new_file

BUILD = Path(__file__).resolve().parent.parent / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "anki-sync.patch").read_text(encoding="utf-8")
ANKI = (BUILD / "anki-deck-menu.patch").read_text(encoding="utf-8")
OVERLAY = (BUILD / "focus-timer-overlay.patch").read_text(encoding="utf-8")
MENU = (BUILD / "focus-timer-menu.patch").read_text(encoding="utf-8")
SH = (BUILD / "build.sh").read_text(encoding="utf-8")
CORE = "main/boards/m5stack/core-s3/"


def section(path: str) -> str:
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?(?=^diff --git |\Z)", PATCH, re.S | re.M)
    assert m, path
    return m.group(0)


def added(path: str) -> str:
    return "\n".join(ln[1:] for ln in section(path).splitlines() if ln.startswith("+") and not ln.startswith("+++"))


def test_patch_modifies_exactly_the_flashcard_files_and_creates_none():
    files = re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)
    assert sorted(files) == sorted(CORE + n for n in ("hg_anki_logic.h", "hg_settings.cc", "hg_timer_overlay.cc", "hg_timer_overlay.h"))
    assert "/dev/null" not in PATCH and "new file mode" not in PATCH


def test_build_sh_applies_it_fifth_after_the_flashcards_and_before_perf_and_can_be_told_not_to():
    order = [SH.index(f'{n}.patch"') for n in ("jenny-wake-word", "focus-timer-overlay", "focus-timer-menu", "anki-deck-menu", "anki-sync", "perf-tune", "diag-measure")]
    assert order == sorted(order)
    assert "--no-sync-patch" in SH and "sync_patch" in SH
    assert SH.index("anki-sync.patch\"") < SH.index("fi", SH.index("anki-deck-menu.patch\""))        # inside the flashcards' own `if`: it needs them
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


def test_patch_is_public_safe():
    assert not re.search(r"/home/|/Users/|\b(?:\d{1,3}\.){3}\d{1,3}\b(?<!192\.0\.2\.\d)", PATCH)
    assert not re.search(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", PATCH.replace("aa:bb:cc:dd:ee:ff", ""))
    assert not re.search(r'"https?://', "\n".join(ln for ln in PATCH.splitlines() if ln.startswith("+")))
    assert not re.search(r"[0-9a-f]{64}", PATCH)


def test_the_tap_only_stores_a_command_and_never_touches_the_network_or_flash():
    s = added(CORE + "hg_settings.cc")
    assert s.count("hg_timer::RequestDecks(c)") == 1 and "Kind::kSync" in s
    for forbidden in ("socket", "connect(", "send(", "recv(", "getaddrinfo", "Exchange", "DeckSend", "FollowSync", "nvs_", "xTaskCreate", "HttpClient", "Settings hg"):
        assert forbidden not in s, forbidden
    assert "DisplayLockGuard" not in s                                                                 # the page callbacks already run under LVGL's lock


def test_request_decks_still_only_stores_and_wakes_the_task():
    cc = ANKI + "\n" + added(CORE + "hg_timer_overlay.cc")
    assert "g_sync_text = \"Syncing...\"" in added(CORE + "hg_timer_overlay.cc")
    body = cc[cc.index("void RequestDecks("):cc.index("DeckView DeckSnapshot()")]
    for forbidden in ("Exchange", "DeckSend", "FollowSync", "socket", "lv_", "DisplayLock"):
        assert forbidden not in body, forbidden
    assert "xTaskNotifyGive(g_task)" in body


def test_the_overlay_task_stays_the_only_network_user_over_the_existing_plain_socket():
    cc = added(CORE + "hg_timer_overlay.cc")
    for forbidden in ("HttpClient", "socket(", "connect(", "send(", "recv(", "getaddrinfo", "Exchange(", "esp_http", "xTaskCreate", "lv_", "DisplayLock"):
        assert forbidden not in cc, forbidden
    assert cc.count("DeckSend(url, load, &list)") == 1 and "FollowSync(url, &sync_watch)" in cc
    assert "uxTaskGetStackHighWaterMark" in cc                                                         # the watermark is logged on every follow-up read


def test_follow_up_reads_only_while_the_page_is_open_and_she_is_idle_and_are_bounded():
    cc = added(CORE + "hg_timer_overlay.cc")
    block = cc[cc.index("// The follow-up reads after a Sync press: only while"):]
    assert "sync_watch.Stop()" in block and "g_deck_open.load()" in block and "kDeviceStateIdle" in block and "sync_watch.Due(" in block
    logic = added(CORE + "hg_anki_logic.h")
    assert "kMaxPolls = 8" in logic and "kEveryMs = 3000" in logic and "kGiveUpMs = 45000" in logic


def test_the_stack_and_the_task_are_untouched_and_the_key_is_never_logged():
    assert "7168" not in PATCH and "xTaskCreate" not in PATCH and "6144" not in PATCH
    assert re.search(r"\"hg_timer\", 7168", MENU)                                                       # the menu patch's size stays
    for path in (CORE + "hg_timer_overlay.cc", CORE + "hg_settings.cc"):
        for line in added(path).splitlines():
            if "ESP_LOG" in line:
                assert not re.search(r"\b(key|token|req|raw|body|dc|cmd|list|title|text)\b\s*[,)]", line), line


def test_the_status_text_dies_with_the_page_and_a_dropped_press_does_not_leave_syncing_behind():
    cc = added(CORE + "hg_timer_overlay.cc")
    assert "g_sync_text.clear()" in cc and cc.count("g_sync_text.clear()") >= 3
    assert "if (!open) { g_decks.reset(); g_deck_result.clear(); g_sync_text.clear(); }" in cc


def test_the_page_has_the_button_and_follows_the_status_line():
    s = added(CORE + "hg_settings.cc")
    assert "Sync with AnkiWeb" in s and "FollowText(p->sync, v.sync_text)" in s and "dp->sync = Label(\"\", true)" in s


def test_no_upload_wording_anywhere_in_what_she_sends_or_says():
    # the Pi only ever syncs incrementally or downloads; the robot must not suggest an upload to the owner
    texts = re.findall(r'"([^"\n]*)"', "\n".join(ln for ln in PATCH.splitlines() if ln.startswith("+") and "return" in ln))
    assert not [t for t in texts if re.search(r"upload", t, re.I) and "refused" not in t and "wants" not in t]


def _header(tmp_path: Path) -> None:
    for name, src in (("hg_timer_logic.h", OVERLAY), ("hg_timer_menu_logic.h", MENU), ("hg_anki_logic.h", ANKI)):
        (tmp_path / name).write_text(new_file(src, CORE + name), encoding="utf-8")
    tree = tmp_path / "tree"
    (tree / CORE).mkdir(parents=True)
    (tree / CORE / "hg_anki_logic.h").write_text(new_file(ANKI, CORE + "hg_anki_logic.h"), encoding="utf-8")
    run = subprocess.run(["patch", "-p1", "--no-backup-if-mismatch", "-d", str(tree)], input=section(CORE + "hg_anki_logic.h"),
                         capture_output=True, text=True)
    assert run.returncode == 0 and "fuzz" not in run.stdout, run.stdout + run.stderr
    shutil.copy(tree / CORE / "hg_anki_logic.h", tmp_path / "hg_anki_logic.h")


@pytest.mark.skipif(shutil.which("g++") is None or shutil.which("patch") is None, reason="g++ or patch not installed")
@pytest.mark.parametrize("test", ["test_hg_anki.cc", "test_hg_anki_sync.cc"])
def test_host_tests_pass_on_the_header_the_two_patches_build(tmp_path, test):
    _header(tmp_path)
    exe = tmp_path / "t"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-I", str(tmp_path), str(BUILD / "host-tests" / test), "-o", str(exe)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"\d+ checks, 0 failed", run.stdout)


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patches apply to pristine dj7")
@pytest.mark.parametrize("extra", [[], ["--diag"]])
def test_every_patch_applies_cleanly_to_pristine_dj7_in_build_order(tmp_path, extra):
    work = tmp_path / "work"
    run = subprocess.run(["bash", str(BUILD / "build.sh"), os.environ["NOUS_GIRL_CHECKOUT"], str(work), "--prepare-only", *extra],
                         capture_output=True, text=True, env={**os.environ, "IDF_PATH": "/unused"})
    out = run.stdout + run.stderr
    assert run.returncode == 0, out
    assert "FAILED" not in out and "fuzz" not in out and ".rej" not in out      # a shifted-by-a-line hunk (offset) is fine, a fuzzy one is not
    assert not list(work.rglob("*.rej")) and not list(work.rglob("*.orig"))
    header = (work / "fw" / CORE / "hg_anki_logic.h").read_text(encoding="utf-8")
    assert "kSyncPath" in header and "class SyncWatch" in header
    assert "FollowSync" in (work / "fw" / CORE / "hg_timer_overlay.cc").read_text(encoding="utf-8")
    assert (("HgDiag" in (work / "fw" / CORE / "hg_diag.cc").read_text(encoding="utf-8")) if extra else not (work / "fw" / CORE / "hg_diag.cc").exists())


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patches apply to pristine dj7")
def test_without_the_sync_patch_the_tree_is_the_flashcards_build(tmp_path):
    work = tmp_path / "work"
    run = subprocess.run(["bash", str(BUILD / "build.sh"), os.environ["NOUS_GIRL_CHECKOUT"], str(work), "--prepare-only", "--no-sync-patch"],
                         capture_output=True, text=True, env={**os.environ, "IDF_PATH": "/unused"})
    assert run.returncode == 0, run.stdout + run.stderr
    assert (work / "fw" / CORE / "hg_anki_logic.h").read_text(encoding="utf-8") == new_file(ANKI, CORE + "hg_anki_logic.h")
