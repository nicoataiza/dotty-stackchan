"""deploy/robot/nous-girl-build/link-resilience.patch (2026-12-08).

Two firmware changes for the home 2.4 GHz link, whose stalls come in bursts: the camera's per-frame send deadline goes
from 2 s to 6 s (the Pi's sink waits 8 s), and hg_link_watchdog drops a Wi-Fi connection that is "up" but has passed no
gateway ping for 60 s, so the normal reconnect runs (she once sat 18 min connected-but-dead). Checked here: the files it
touches, the one-line camera change, the hooks, build.sh's switch and order, the pure decision header (pulled out of
the patch) under the C++ host test with ASan/UBSan, and, with NOUS_GIRL_CHECKOUT set, that it applies cleanly to
pristine dj7 in build.sh's order. AI-drafted (Claude Opus 5.5); human review pending.
"""
import importlib.util as ilu
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "link-resilience.patch").read_text(encoding="utf-8")
CORE = "main/boards/m5stack/core-s3/"


def new_file(patch: str, path: str) -> str:
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?\n--- /dev/null\n\+\+\+ b/\S+\n@@ [^\n]*\n(.*?)(?=^diff --git |\Z)",
                  patch, re.S | re.M)
    assert m, path
    lines = m.group(1).splitlines()
    assert all(ln.startswith("+") for ln in lines)
    return "\n".join(ln[1:] for ln in lines) + "\n"


def hunks(patch: str, path: str) -> str:
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?(?=^diff --git |\Z)", patch, re.S | re.M)
    assert m, path
    return "\n".join(ln for ln in m.group(0).splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---")))


def test_touches_exactly_the_watchdog_files_the_stream_deadline_and_the_board_hook():
    files = re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)
    assert sorted(files) == sorted(CORE + f for f in ("hg_link_watchdog.cc", "hg_link_watchdog.h", "hg_link_watchdog_logic.h",
                                                      "hg_stream_logic.h", "m5stack_core_s3.cc"))


def test_camera_deadline_is_the_only_stream_change_and_below_the_sink_gap():
    d = hunks(PATCH, CORE + "hg_stream_logic.h").splitlines()
    assert d[0] == "-constexpr int kFrameSendDeadlineMs = 2000;" and len(d) == 2
    assert d[1].startswith("+constexpr int kFrameSendDeadlineMs = 6000;")
    spec = ilu.spec_from_file_location("vision_sink_lr", ROOT / "custom-providers" / "xiaozhi-patches" / "vision_sink.py")
    src = (ROOT / "custom-providers" / "xiaozhi-patches" / "vision_sink.py").read_text()
    gap = float(re.search(r"^FRAME_GAP_TIMEOUT_S = ([0-9.]+)", src, re.M).group(1))
    assert gap > 6.0 and spec is not None       # the Pi must not cut a stream the robot is still riding out


def test_board_only_includes_and_starts_it_next_to_wifi_add():
    d = hunks(PATCH, CORE + "m5stack_core_s3.cc").splitlines()
    assert [ln for ln in d if ln.startswith("-")] == []
    assert len(d) == 2
    assert d[0].startswith('+#include "hg_link_watchdog.h"') and d[1].startswith("+        hg_link_watchdog::Start();")


def test_glue_only_drops_the_link_through_the_decision_and_never_while_a_gateway_is_unproven():
    cc = new_file(PATCH, CORE + "hg_link_watchdog.cc")
    assert cc.count("esp_wifi_disconnect()") == 1
    assert "watch.Step(associated, replies) == hg_link::Action::kReconnect" in cc
    assert "MALLOC_CAP_SPIRAM" in cc                       # the task stack stays out of internal RAM
    assert "ESP_PING_COUNT_INFINITE" in cc                 # one long ping session, not one per window
    logic = new_file(PATCH, CORE + "hg_link_watchdog_logic.h")
    assert "kDeadWindows = 6" in logic and "kCheckEveryMs = 10000" in logic


def test_build_sh_applies_it_last_with_its_switch():
    sh = (BUILD / "build.sh").read_text()
    assert "--no-link-resilience-patch) link_patch=0 ;;" in sh
    assert sh.index('robot-status.patch")') < sh.index('link-resilience.patch")')
    usage = sh.splitlines()[4]
    assert "--no-link-resilience-patch" in usage
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


@pytest.mark.skipif(shutil.which("g++") is None, reason="needs g++")
def test_host_test_passes_under_sanitizers(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "hg_link_watchdog_logic.h").write_text(new_file(PATCH, CORE + "hg_link_watchdog_logic.h"))
    exe = tmp_path / "test_hg_link_watchdog"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-I", str(tmp_path / "core"), str(BUILD / "host-tests" / "test_hg_link_watchdog.cc"), "-o", str(exe)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"(\d+)/\1 checks passed", run.stdout)


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patch applies to pristine dj7")
def test_applies_cleanly_to_pristine_dj7_in_build_sh_order_and_the_switch_leaves_it_out(tmp_path):
    env = {**os.environ, "IDF_PATH": str(tmp_path)}
    co = os.environ["NOUS_GIRL_CHECKOUT"]
    run = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / "w"), "--prepare-only"],
                         capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stdout + run.stderr
    core = tmp_path / "w" / "fw" / "main" / "boards" / "m5stack" / "core-s3"
    assert (core / "hg_link_watchdog.cc").exists() and "hg_link_watchdog::Start();" in (core / "m5stack_core_s3.cc").read_text()
    assert not list((tmp_path / "w" / "fw").rglob("*.rej")) and not list((tmp_path / "w" / "fw").rglob("*.orig"))
    run = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / "n"), "--prepare-only", "--no-link-resilience-patch"],
                         capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stderr
    assert not (tmp_path / "n" / "fw" / "main" / "boards" / "m5stack" / "core-s3" / "hg_link_watchdog.cc").exists()
