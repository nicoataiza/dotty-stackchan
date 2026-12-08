"""The robot's performance work: deploy/robot/nous-girl-build/perf-tune.patch (applied by default, last) and diag-measure.patch
(optional measurement build, `build.sh --diag`). Checked for shape, for what each is allowed to change, and for the rules that keep
the robot stable; the measurement build's pure logic header is pulled out of the patch and run through the C++ host test with the
sanitizers, so the tested code is exactly the code that gets built. Set NOUS_GIRL_CHECKOUT to a nous-girl-stackchan checkout to also
prove every patch combination applies cleanly to pristine dj7. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_focus_timer_firmware_patch import new_file

BUILD = Path(__file__).resolve().parent.parent / "deploy" / "robot" / "nous-girl-build"
PERF = (BUILD / "perf-tune.patch").read_text(encoding="utf-8")
DIAG = (BUILD / "diag-measure.patch").read_text(encoding="utf-8")
SH = (BUILD / "build.sh").read_text(encoding="utf-8")
CORE = "main/boards/m5stack/core-s3/"


def files(patch: str):
    return re.findall(r"^diff --git a/(\S+) b/", patch, re.M)


def added(patch: str) -> str:
    return "\n".join(ln[1:] for ln in patch.splitlines() if ln.startswith("+") and not ln.startswith("+++"))


def removed(patch: str) -> str:
    return "\n".join(ln[1:] for ln in patch.splitlines() if ln.startswith("-") and not ln.startswith("---"))


# ---- perf-tune.patch -------------------------------------------------------------------------------------------------

def hunk(patch: str, path: str) -> str:
    start = patch.index("diff --git a/" + path + " ")
    nxt = patch.find("diff --git ", start + 10)
    return patch[start:] if nxt < 0 else patch[start:nxt]


def test_perf_tune_touches_only_its_files():
    assert sorted(files(PERF)) == sorted([CORE + n for n in ("hg_gaze.h", "m5stack_core_s3.cc", "hg_settings.cc")] + ["main/display/hg_perf_logic.h"]
                                         + ["main/boards/common/esp_video.cc", "main/boards/common/esp_video.h", "main/audio/engines/afe_audio_engine.cc",
                                            "main/display/lcd_display.cc", "main/display/lvgl_display/gif/lvgl_gif.cc", "main/display/lvgl_display/gif/lvgl_gif.h",
                                            "main/audio/wake_words/custom_wake_word.cc", "sdkconfig", "sdkconfig.defaults.cores3-k151"])


def test_perf_tune_no_longer_changes_lvgl_flags_that_measured_nothing():
    assert "-O2" not in PERF and "hg_lvgl_lib" not in PERF and "LV_DEF_REFR_PERIOD" not in PERF and "CMakeLists" not in PERF   # run1: no gain
    assert "AUDIO_DECODER" not in PERF   # the codec trial measured 0 bytes


def test_perf_tune_removes_the_jarvis_wakenet_model_and_nothing_else_in_the_config():
    for cfg in (hunk(PERF, "sdkconfig"), hunk(PERF, "sdkconfig.defaults.cores3-k151")):
        assert "CONFIG_SR_WN_WN9_JARVIS_TTS=y" in removed(cfg)
        assert "# CONFIG_SR_WN_WN9_JARVIS_TTS is not set" in added(cfg)
        assert [ln for ln in added(cfg).splitlines() if not ln.startswith("#")] == []   # only "is not set" and "# default:" lines
        assert "SR_MN" not in removed(cfg) + added(cfg)                                  # MultiNet ("Hey Jenny") untouched


def test_perf_tune_leaves_hey_jenny_always_on_and_drops_the_other_wake_words():
    cww = hunk(PERF, "main/audio/wake_words/custom_wake_word.cc")
    assert '"hey jenny"' in cww and '"hey jeannie"' in cww and '"hey yub"' in removed(cww) and '"hey yub"' not in added(cww)
    assert 'GetInt("ww_nous"' in removed(cww) and "ww_nous" not in "\n".join(line for line in added(cww).splitlines() if "GetInt" in line)   # no switch can leave her deaf
    afe = hunk(PERF, "main/audio/engines/afe_audio_engine.cc")
    assert 'HgWw("ww_jarvis", 1)' in removed(afe) and "return false;" in added(afe)
    assert 'HgWw("ww_nous", 1) != 0 || HgWw("ww_yub", 0) != 0' in removed(afe)
    ui = hunk(PERF, CORE + "hg_settings.cc")
    assert "Hey Jarvis" in removed(ui) and "Hey YuB" in removed(ui) and "ww_jarvis" not in added(ui) and "ww_yub" not in added(ui)
    assert "ww_nous" in removed(ui) and "ww_nous" not in added(ui)
    assert "Wake words on" not in removed(ui)   # the master switch stays


def test_perf_tune_eye_tracking_is_off_by_default_has_a_switch_and_stops_the_stream():
    board = hunk(PERF, CORE + "m5stack_core_s3.cc")
    assert 'settings.GetInt("follow", -1)' in removed(board) and 'settings.GetInt("eye", -1)' in added(board)   # the old saved "on" is ignored
    assert 'settings.SetInt("follow", on ? 1 : 0)' in removed(board) and 'settings.SetInt("eye", on ? 1 : 0)' in added(board)
    assert added(board).count("camera_->SetStreaming(") == 3 and "SetStreaming(true)" in added(board) and "SetStreaming(false)" in added(board)
    assert "vTaskDelay(pdMS_TO_TICKS(hg_gaze::kLoopMs));" in removed(board) and "hg_perf::GazeLoopDelayMs(hg_gaze::kLoopMs, last_seen, now_ms())" in added(board)
    assert "Eye tracking" in added(hunk(PERF, CORE + "hg_settings.cc"))
    gaze = hunk(PERF, CORE + "hg_gaze.h")
    assert not removed(gaze) and sum('#include "display/hg_perf_logic.h"' in ln for ln in added(gaze).splitlines()) == 1


def test_perf_tune_camera_stream_stays_on():
    # Camera fix (2026-12-06): gating the stream (STREAMOFF at init, STREAMON for a photo or follow faces) left the GC0308
    # sending flat frames on the robot, so every photo was refused as blank. The stream must never be stopped again.
    cc = added(hunk(PERF, "main/boards/common/esp_video.cc"))
    h = added(hunk(PERF, "main/boards/common/esp_video.h"))
    assert "StreamLocked(false);   // perf-tune.patch: idle" not in cc                            # nothing stops it at init
    setter = cc[cc.index("void EspVideo::SetStreaming(bool on) {"):]
    setter = setter[:setter.index("\n}")]
    assert "StreamLocked" not in setter and "stream_wanted_.store" not in setter                    # SetStreaming is a no-op
    assert "stream_wanted_{true}" in h                                                              # so the photo guard never stops it
    assert "hw_stream_ = true;" in cc
    assert not [ln for ln in removed(hunk(PERF, "main/boards/common/esp_video.cc")).splitlines() if ln.strip() and "streaming_on_ || video_fd_ < 0" not in ln]


def test_perf_tune_gif_frames_are_cached_as_rgb565_with_safe_fallbacks():
    gif = added(hunk(PERF, "main/display/lvgl_display/gif/lvgl_gif.cc"))
    assert "kMaxCachedFrames = 6" in gif and "kMinFreePsramAfter" in gif and "MALLOC_CAP_SPIRAM" in gif   # bounded PSRAM use
    assert "hg_perf::BgraToRgb565(gif_->canvas, px, out, bg.red, bg.green, bg.blue)" in gif   # the transparent canvas is blended over the screen colour
    assert "lv_obj_get_style_bg_color(lv_screen_active(), LV_PART_MAIN)" in gif
    assert "    CacheFrame();   // perf-tune.patch: first frame" not in gif   # the constructor's canvas is blank: only decoded frames are cached
    logic = new_file(PERF, "main/display/hg_perf_logic.h")
    assert "(r * a + br * (255 - a)) / 255" in logic and "((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)" in logic
    cb = added(hunk(PERF, "main/display/lcd_display.cc"))
    assert "TakeChangedArea" in cb and "lv_obj_invalidate_area(emoji_image_, &a)" in cb      # redraw only the changed box
    assert "lv_area_get_width(&c) == gif_controller_->width()" in cb                          # and only when the image is drawn 1:1
    assert "lv_image_set_src(emoji_image_, gif_controller_->image_dsc())" in cb               # otherwise as before
    assert "LV_COLOR_FORMAT_RGB565" in gif and "lv_image_header_cache_drop" in gif   # a format flip drops LVGL's cached header
    assert "cache_complete_ = true" in gif and "cache_idx_ = (cache_idx_ + 1) % cache_.size()" in gif
    assert gif.count("LV_PROFILER_TIMER_BEGIN_TAG") == 1 and gif.count("LV_PROFILER_TIMER_END_TAG") >= 4   # every exit closes the label
    assert "    DropCache();\n" in gif                                              # freed with the GIF


def test_perf_tune_espnow_remote_is_off_unless_switched_on():
    board = hunk(PERF, CORE + "m5stack_core_s3.cc")
    assert "InitializeEspNowRemote();      // ★ 现在才安全" in removed(board)
    assert 'if (Settings("hg", false).GetInt("remote", 0) != 0) InitializeEspNowRemote();' in added(board)


def test_perf_tune_display_and_wifi_settings():
    assert ".double_buffer = false," in removed(hunk(PERF, "main/display/lcd_display.cc")) and ".double_buffer = true," in added(hunk(PERF, "main/display/lcd_display.cc"))
    board = added(hunk(PERF, CORE + "m5stack_core_s3.cc"))
    assert "WifiBoard::SetPowerSaveLevel(PowerSaveLevel::PERFORMANCE);" in board     # Wi-Fi power save off for good
    assert "WifiBoard::SetPowerSaveLevel(level);" in removed(hunk(PERF, CORE + "m5stack_core_s3.cc"))


def test_perf_tune_does_not_touch_boot_cpu_or_audio_pipeline_settings():
    text = "\n".join(ln for ln in (added(PERF) + "\n" + removed(PERF)).splitlines() if not ln.lstrip().startswith("//"))
    for forbidden in ("SPIRAM_", "CPU_FREQ", "FLASH", "I2S", "WIFI", "PM_", "WDT", "COMPILER_OPTIMIZATION", "FREERTOS", "CODEC_", "partition"):
        assert forbidden not in text, forbidden


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")
def test_host_test_for_the_perf_logic_passes(tmp_path):
    (tmp_path / "hg_perf_logic.h").write_text(new_file(PERF, "main/display/hg_perf_logic.h"), encoding="utf-8")
    exe = tmp_path / "t"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-I", str(tmp_path),
                            str(BUILD / "host-tests" / "test_hg_perf.cc"), "-o", str(exe)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"\d+ checks, 0 failed", run.stdout)


# ---- diag-measure.patch ----------------------------------------------------------------------------------------------

def test_diag_touches_only_its_own_files_the_board_hooks_and_its_config_lines():
    assert sorted(files(DIAG)) == sorted(["CMakeLists.txt", "sdkconfig", "sdkconfig.defaults", "main/display/hg_prof_hooks.h"]
                                         + [CORE + n for n in ("hg_diag.cc", "hg_diag.h", "hg_diag_logic.h", "m5stack_core_s3.cc")])
    cfg = DIAG[DIAG.index("diff --git a/sdkconfig "):DIAG.index("diff --git a/sdkconfig.defaults")]
    assert removed(cfg).strip() == ("# default:\n# CONFIG_FREERTOS_VTASKLIST_INCLUDE_COREID is not set\n# default:\n# CONFIG_LV_USE_PROFILER is not set")
    assert "CONFIG_FREERTOS_VTASKLIST_INCLUDE_COREID=y" in added(cfg)
    assert "CONFIG_LV_USE_PROFILER=y" in added(cfg) and "# CONFIG_LV_USE_PROFILER_BUILTIN is not set" in added(cfg)
    assert 'CONFIG_LV_PROFILER_INCLUDE="hg_prof_hooks.h"' in added(cfg)
    assert "CONFIG_LV_DEF_REFR_PERIOD" not in DIAG and "AUDIO_" not in DIAG                  # the perf-tune values are not in the measurement patch


def test_diag_profiler_hooks_redirect_the_four_lvgl_macros_and_stay_idle_until_the_sampler_runs():
    hdr = new_file(DIAG, "main/display/hg_prof_hooks.h")
    for m in ("LV_PROFILER_BEGIN hg_prof_begin(__func__)", "LV_PROFILER_END hg_prof_end(__func__)",
              "LV_PROFILER_BEGIN_TAG(tag) hg_prof_begin(tag)", "LV_PROFILER_END_TAG(tag) hg_prof_end(tag)"):
        assert m in hdr, m
    cmake = DIAG[DIAG.index("diff --git a/CMakeLists.txt"):DIAG.index("diff --git ", DIAG.index("diff --git a/CMakeLists.txt") + 10)]
    assert not removed(cmake) and added(cmake).count("add_compile_options(\"-I${CMAKE_CURRENT_LIST_DIR}/main/display\")") == 1   # every component that includes lvgl.h sees the header
    cc = new_file(DIAG, CORE + "hg_diag.cc")
    assert 'extern "C" void hg_prof_begin' in cc and 'extern "C" void hg_prof_end' in cc
    assert cc.index("g_prof_on.store(true)") > cc.index("void Task(void*)")                  # hooks do nothing during boot
    assert cc.index("DisplayLockGuard lock(g_display)") < cc.index("g_prof.Take(")           # the table is read under the LVGL lock
    for needle in ('"area: %u rendered refreshes', '"prof %-34s self', '"touch events: %u polls (%u failed reads)'):
        assert needle in cc, needle


def test_diag_board_hooks_are_four_one_line_additions():
    start = DIAG.index("diff --git a/" + CORE + "m5stack_core_s3.cc")
    board = DIAG[start:DIAG.index("diff --git ", start + 10)]
    assert not [ln for ln in board.splitlines() if ln.startswith("-") and not ln.startswith("---")]   # it removes nothing
    plus = [ln[1:].strip() for ln in board.splitlines() if ln.startswith("+") and not ln.startswith("+++")]
    assert len(plus) == 4 and sum("hg_diag" in p for p in plus) == 4


def test_diag_does_not_take_boot_time_sram_and_never_acts_on_what_it_reads():
    cc = new_file(DIAG, CORE + "hg_diag.cc")
    assert "kStartAfterUs = 25LL" in cc and "esp_timer_start_once(timer, kStartAfterUs)" in cc   # the task (4 KB internal stack) starts after boot
    assert "xTaskCreatePinnedToCore(Task, \"hg_diag\", 4096, nullptr, 1, nullptr, 0)" in cc       # priority 1, core 0: same as LVGL and the main task
    assert "MALLOC_CAP_SPIRAM" in cc                                                              # the sample arrays live in PSRAM
    for forbidden in ("esp_restart", "nvs_", "Settings", "lv_obj_", "lv_label", "esp_wifi", "socket(", "vTaskSuspend", "vTaskPrioritySet"):
        assert forbidden not in cc, forbidden
    assert "%f" not in cc and "%.1f" not in cc                                                    # no float printf on this libc


def test_diag_registers_listeners_under_the_display_lock():
    cc = new_file(DIAG, CORE + "hg_diag.cc")
    assert cc.index("DisplayLockGuard lock(display)") < cc.index("lv_display_add_event_cb")
    for code in ("REFR_START", "REFR_READY", "RENDER_START", "RENDER_READY", "FLUSH_START", "FLUSH_FINISH", "FLUSH_WAIT_START", "FLUSH_WAIT_FINISH"):
        assert "LV_EVENT_" + code in cc


def test_diag_logs_what_the_owner_asked_to_see():
    cc = new_file(DIAG, CORE + "hg_diag.cc")
    for needle in ('"cpu%d busy', '"lvgl: refreshes', '"touch (avg/max ms)', '"sched: prio-1 task wake lateness', '"heap: internal free',
                   "uxTaskGetSystemState", "heap_caps_get_minimum_free_size", "heap_caps_get_largest_free_block"):
        assert needle in cc, needle


# ---- both ---------------------------------------------------------------------------------------------------------------

def test_patches_are_public_safe():
    for patch in (PERF, DIAG):
        assert not re.search(r"/home/|/Users/|\b(?:\d{1,3}\.){3}\d{1,3}\b(?<!192\.0\.2\.\d)", patch)
        assert not re.search(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", patch)


def test_build_sh_applies_perf_last_by_default_and_diag_only_on_request():
    assert SH.index("anki-deck-menu.patch\"") < SH.index("perf-tune.patch\"") < SH.index("diag-measure.patch\"")
    assert "--no-perf-patch" in SH and "perf_patch=1; mww_patch=1; stream_patch=1; diag_patch=0" in SH and "--diag) diag_patch=1" in SH
    assert "--diag needs the focus-timer overlay patch" in SH
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")
def test_host_test_for_the_diag_logic_passes(tmp_path):
    (tmp_path / "hg_diag_logic.h").write_text(new_file(DIAG, CORE + "hg_diag_logic.h"), encoding="utf-8")
    exe = tmp_path / "t"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-I", str(tmp_path),
                            str(BUILD / "host-tests" / "test_hg_diag.cc"), "-o", str(exe)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"\d+ checks, 0 failed", run.stdout)


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patches apply to pristine dj7")
@pytest.mark.parametrize("flags", [[], ["--no-perf-patch", "--no-mww-patch", "--diag"], ["--diag"], ["--no-perf-patch", "--no-mww-patch"],
                                   ["--no-mww-patch"]])
def test_every_combination_applies_cleanly_to_pristine_dj7(tmp_path, flags):
    work = tmp_path / "work"
    run = subprocess.run(["bash", str(BUILD / "build.sh"), os.environ["NOUS_GIRL_CHECKOUT"], str(work), "--prepare-only", *flags,
                          *(["--no-mdns-cache-patch"] if any(f.startswith("--no-") for f in flags) else [])],
                         capture_output=True, text=True, env={**os.environ, "IDF_PATH": "/unused"})
    assert run.returncode == 0, run.stdout + run.stderr
    assert "FAILED" not in run.stdout + run.stderr and "fuzz" not in run.stdout and ".rej" not in run.stdout
    assert not list(work.rglob("*.rej"))   # a plain line offset (an earlier patch moved the context) is fine; fuzz is not
    assert ("hg_diag.cc" in run.stdout) == ("--diag" in flags)
    assert (work / "fw" / "main" / "display" / "hg_perf_logic.h").exists() == ("--no-perf-patch" not in flags)
    assert (work / "fw" / "main" / "display" / "hg_prof_hooks.h").exists() == ("--diag" in flags)
