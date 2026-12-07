"""The light "Hey Jenny" detector: deploy/robot/nous-girl-build/mww-tflm.patch + mww-engine.patch (microWakeWord on TFLite
Micro) and mww_model_header.py (installs the trained model). Checked for what each may change, for the rules that keep the
robot safe (microWakeWord is the default since jenny-stream-run1, MultiNet the switch-off choice and the fallback, the model memory lives in PSRAM, a bad model fails the build), and
for licences (no ESPHome GPLv3 code; the vendored front-end keeps its Apache-2.0 / BSD notices). The engine's pure logic is
pulled out of the patch and run through the C++ host test with the sanitizers. AI-drafted (Claude Opus 5.5); human review pending.
"""
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_focus_timer_firmware_patch import new_file
from tests.test_perf_diag_patches import added, files, hunk, removed

BUILD = Path(__file__).resolve().parent.parent / "deploy" / "robot" / "nous-girl-build"
TFLM = (BUILD / "mww-tflm.patch").read_text(encoding="utf-8")
ENGINE = (BUILD / "mww-engine.patch").read_text(encoding="utf-8")
PMIC = (BUILD / "pmic-i2c.patch").read_text(encoding="utf-8")
SH = (BUILD / "build.sh").read_text(encoding="utf-8")
WW = "main/audio/wake_words/"
FRONTEND = WW + "mww_frontend/"
AFE = "main/audio/engines/afe_audio_engine.cc"

sys.path.insert(0, str(BUILD))
import mww_model_header  # noqa: E402


# ---- mww-tflm.patch -----------------------------------------------------------------------------------------------------

def test_tflm_touches_only_the_dependency_files_and_the_top_cmake():
    assert sorted(files(TFLM)) == ["CMakeLists.txt", "dependencies.lock", "main/idf_component.yml", "sdkconfig"]


def test_tflm_sdkconfig_only_adds_the_new_components_defaults():
    cfg = hunk(TFLM, "sdkconfig")
    assert not [ln for ln in removed(cfg).splitlines() if ln.strip()]
    settings = [ln for ln in added(cfg).splitlines() if ln.startswith("CONFIG_")]
    assert all(ln.startswith(("CONFIG_NN_", "CONFIG_ESP_TFLITE_MICRO_")) for ln in settings), settings
    assert "CONFIG_NN_SKIP_NUDGE=y" not in settings      # bit-exact int8, as the offline evaluation assumes


def test_tflm_adds_exactly_two_pinned_components_and_moves_nothing_else():
    assert "espressif/esp-tflite-micro: ==1.4.3" in added(TFLM)
    lock = hunk(TFLM, "dependencies.lock")
    versions_added = re.findall(r"^\+    version: (\S+)$", lock, re.M)   # component versions (constraints are deeper)
    assert sorted(versions_added) == ["1.4.3", "1.6.0"]                     # esp-tflite-micro, esp-nn
    gone = [ln for ln in removed(lock).splitlines() if ln.strip()]
    assert all(ln.startswith("manifest_hash:") for ln in gone), gone        # no other component changed version


def test_tflm_quiets_and_shrinks_only_the_tflm_library():
    cmake = added(hunk(TFLM, "CMakeLists.txt"))
    assert "if(TARGET __idf_espressif__esp-tflite-micro)" in cmake
    assert '-Wno-shadow "SHELL:-Os"' in cmake
    assert "add_compile_options" not in cmake                               # nothing project-wide


# ---- mww-engine.patch ---------------------------------------------------------------------------------------------------

def test_engine_touches_only_its_files():
    allowed = {"main/CMakeLists.txt", AFE, "main/audio/engines/afe_audio_engine.h",
               "main/boards/m5stack/core-s3/hg_settings.cc", WW + "custom_wake_word.h"}
    for f in files(ENGINE):
        assert f in allowed or (f.startswith(WW) and "/models/" not in f), f


def test_engine_new_files_are_attributed_and_licensed():
    for f in ("hg_mww_logic.h", "hg_mono_wake_word.h", "mww_wake_word.h", "mww_wake_word.cc"):
        assert "AI-drafted (Claude Opus 5.5)" in new_file(ENGINE, WW + f)
    assert "Apache License" in new_file(ENGINE, FRONTEND + "LICENSE-tflite-microfrontend.txt")
    assert "Mark Borgerding" in new_file(ENGINE, FRONTEND + "LICENSE-kissfft.txt")
    assert "Mark Borgerding" in new_file(ENGINE, FRONTEND + "kissfft/kiss_fft.cc")   # notices kept in the sources too


def test_no_esphome_gpl_code():
    ours = "".join(new_file(ENGINE, WW + f) for f in ("hg_mww_logic.h", "mww_wake_word.h", "mww_wake_word.cc"))
    assert "GNU General Public License" not in ENGINE
    assert "esphome::" not in ours and "namespace esphome" not in ours
    assert ours.lower().count("esphome") == 2            # the two "no ESPHome code" notes, nothing else


def test_model_memory_is_psram_and_released_on_every_failure():
    cc = new_file(ENGINE, WW + "mww_wake_word.cc")
    for what in ("heap_caps_aligned_alloc(16, config_.tensor_arena_size, MALLOC_CAP_SPIRAM)",
                 "heap_caps_malloc(sizeof(Resolver), MALLOC_CAP_SPIRAM)",
                 "heap_caps_calloc(1, sizeof(FrontendState), MALLOC_CAP_SPIRAM)",
                 "heap_caps_malloc(sizeof(tflite::micro::MicroInterpreter), MALLOC_CAP_SPIRAM)"):
        assert what in cc, what
    internal = re.findall(r"heap_caps_(?:malloc|calloc|aligned_alloc)\([^;]*MALLOC_CAP_INTERNAL", cc)
    assert len(internal) == 1 and "StaticTask_t" in internal[0]   # only the encoder's task control block, as CustomWakeWord
    init = cc[cc.index("bool MicroWakeWord::Initialize"):cc.index("void MicroWakeWord::OnWakeWordDetected")]
    assert init.count("return false;") == init.count("Release();") + 2   # bad config and wrong schema return before any allocation
    assert "mutex_.unlock" not in cc


def test_wake_callback_runs_outside_the_lock_and_opus_never_waits_forever():
    cc = new_file(ENGINE, WW + "mww_wake_word.cc")
    feed = cc[cc.index("void MicroWakeWord::FeedMono"):cc.index("void MicroWakeWord::ProcessStep")]
    assert feed.index("}\n    // Outside the lock") < feed.index("callback_(last_detected_wake_word_)")
    enc = cc[cc.index("void MicroWakeWord::EncodeWakeWordData"):cc.index("bool MicroWakeWord::GetWakeWordOpus")]
    assert enc.count("opus_.push_back(std::vector<uint8_t>())") == 2      # the end marker on both paths (and finish())
    assert "finish();" in enc


def test_start_forgets_the_audio_from_before_the_conversation():
    cc = new_file(ENGINE, WW + "mww_wake_word.cc")
    start = cc[cc.index("void MicroWakeWord::Start()"):cc.index("void MicroWakeWord::Stop()")]
    # the streaming state still holds the "Hey Jenny" that started the conversation: without this she wakes herself
    assert "vars_->ResetAll();" in start and "interpreter_->Reset();" in start and "detector_.Reset();" in start
    assert start.index("ResetAll") < start.index("running_ = true")


def test_engine_switch_defaults_to_multinet_and_falls_back_to_it():
    afe = added(hunk(ENGINE, AFE))
    assert 'HgWw("ww_eng", 1)' in afe                                       # default 1 = microWakeWord (owner test 2026-12-07)
    assert 'ww_eng == 1' in afe and "falling back to MultiNet" in afe
    assert "unknown wake-word engine" in afe
    assert "if (custom_wake_word_ == nullptr && multinet_model_name != nullptr)" in afe
    assert "CutoffForSensitivity(HG_MWW_PROBABILITY_CUTOFF, HgWw(\"ww_sens\", 1))" in afe
    settings = added(hunk(ENGINE, "main/boards/m5stack/core-s3/hg_settings.cc"))
    assert 'w.SetInt("ww_eng", on ? 1 : 0)' in settings and 's.GetInt("ww_eng", 1) == 1' in settings


def test_multinet_path_is_unchanged_apart_from_its_base_class():
    h = hunk(ENGINE, WW + "custom_wake_word.h")
    assert len([ln for ln in removed(h).splitlines() if ln.strip()]) == 3   # base class, include, FeedMono override
    assert "custom_wake_word.cc" not in "".join(files(ENGINE))


def test_model_is_embedded_from_the_generated_dir_only():
    cmake = added(hunk(ENGINE, "main/CMakeLists.txt"))
    assert 'set(HG_MWW_EMBED "audio/wake_words/models/hg_mww_model.tflite")' in cmake
    assert "${HG_MWW_EMBED}" in cmake
    assert not any("/models/" in f for f in files(ENGINE))                  # the model itself is never in a patch


def test_patches_are_public_safe():
    for patch in (TFLM, ENGINE, PMIC):
        assert not re.search(r"/home/|/Users/|\b(?:\d{1,3}\.){3}\d{1,3}\b(?<!192\.0\.2\.\d)", patch)


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")
def test_host_test_for_the_mww_logic_passes(tmp_path):
    (tmp_path / "hg_mww_logic.h").write_text(new_file(ENGINE, WW + "hg_mww_logic.h"), encoding="utf-8")
    exe = tmp_path / "t"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-I", str(tmp_path),
                            str(BUILD / "host-tests" / "test_hg_mww.cc"), "-o", str(exe)], capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"\d+ checks, 0 failed", run.stdout)


# ---- pmic-i2c.patch ----------------------------------------------------------------------------------------------------

def consume_short_press_after():
    body = "\n".join(ln[1:] for ln in PMIC.splitlines() if ln[:1] in " +" and not ln.startswith("+++"))
    start = body.index("bool ConsumeShortPress()")
    return body[start:body.index("\n};", start)]


def test_pmic_patch_touches_only_the_power_key_poll():
    assert files(PMIC) == ["main/boards/m5stack/core-s3/m5stack_core_s3.cc"]
    assert PMIC.count("\n@@ ") == 1                     # one hunk: ConsumeShortPress and its helpers
    old = "\n".join(ln[1:] for ln in PMIC.splitlines() if ln[:1] in " -" and not ln.startswith("---"))
    assert removed(PMIC).strip() and all(ln in old for ln in removed(PMIC).splitlines())
    assert "bool ConsumeShortPress() {" in old


def test_power_key_poll_never_aborts_on_an_i2c_failure():
    poll = consume_short_press_after()
    # Only the non-aborting reads and writes: ReadReg/WriteReg are ESP_ERROR_CHECK (abort on one timeout).
    assert not re.search(r"(?<!Try)\b(?:ReadReg|WriteReg|ReadRegs|WriteRegs)\(", poll), poll
    assert poll.count("TryReadReg(") == 2 and "i2c_master_transmit(" in poll and "ESP_ERROR_CHECK" not in poll
    # A short press whose flag could not be cleared is not reported: the next poll still sees it.
    assert "return TryWriteReg(0x49, st2);" in poll
    # The failure log is rate-limited (the poll runs at 10 Hz).
    assert "% 100 == 0" in poll


# ---- build.sh -----------------------------------------------------------------------------------------------------------

def test_build_sh_applies_mww_after_perf_and_before_diag_and_can_leave_it_out():
    assert SH.index('perf-tune.patch")') < SH.index('mww-tflm.patch")') < SH.index('mww-engine.patch")') \
        < SH.index('pmic-i2c.patch")') < SH.index('mww_model_header.py"') < SH.index('diag-measure.patch")')
    assert "--no-mww-patch) mww_patch=0" in SH and "mww_patch=1" in SH
    assert "MWW_MANIFEST:-$here/../mww-training/models/hey_jenny.json" in SH
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


# ---- mww_model_header.py ------------------------------------------------------------------------------------------------

TFL = b"\x1c\x00\x00\x00TFL3" + b"\x00" * 64


def manifest(**micro):
    m = {"type": "micro", "version": 2, "wake_word": "Hey Jenny", "model": "m.tflite",
         "micro": {"probability_cutoff": 0.9, "sliding_window_size": 5, "feature_step_size": 10, "tensor_arena_size": 30000}}
    m["micro"].update(micro)
    return m


def test_model_header_installs_a_good_model(tmp_path):
    (tmp_path / "m.tflite").write_bytes(TFL)
    man = manifest()
    man["sha256"] = hashlib.sha256(TFL).hexdigest()
    (tmp_path / "m.json").write_text(json.dumps(man))
    fw = tmp_path / "fw"
    assert mww_model_header.main(["x", str(tmp_path / "m.json"), str(fw)]) == 0
    out = fw / "main/audio/wake_words/models"
    assert (out / "hg_mww_model.tflite").read_bytes() == TFL
    h = (out / "hg_mww_model_config.h").read_text()
    assert '#define HG_MWW_PHRASE "Hey Jenny"' in h and "#define HG_MWW_PROBABILITY_CUTOFF 0.9000f" in h
    assert "#define HG_MWW_TENSOR_ARENA 30000" in h and "#define HG_MWW_SLIDING_WINDOW 5" in h


@pytest.mark.parametrize("change", [
    {"probability_cutoff": 1.0}, {"probability_cutoff": 0}, {"probability_cutoff": float("nan")}, {"probability_cutoff": True},
    {"sliding_window_size": 0}, {"sliding_window_size": 33}, {"sliding_window_size": 2.5},
    {"feature_step_size": 20}, {"tensor_arena_size": 100}, {"tensor_arena_size": 10**7},
])
def test_model_header_refuses_bad_settings(tmp_path, change):
    with pytest.raises(mww_model_header.BadModel):
        mww_model_header.check(manifest(**change), TFL)


def test_model_header_refuses_a_bad_file_or_manifest(tmp_path):
    with pytest.raises(mww_model_header.BadModel):
        mww_model_header.check(manifest(), b"\x00" * 64)                    # not TFL3
    with pytest.raises(mww_model_header.BadModel, match="sha256"):
        mww_model_header.check(manifest() | {"sha256": "0" * 64}, TFL)
    with pytest.raises(mww_model_header.BadModel):
        mww_model_header.check(manifest() | {"wake_word": 'Hey "Jenny"\\n'}, TFL)   # would break the C string
    with pytest.raises(mww_model_header.BadModel):
        mww_model_header.check(manifest() | {"version": 1}, TFL)
    (tmp_path / "m.json").write_text(json.dumps(manifest() | {"model": "../m.tflite"}))
    assert mww_model_header.main(["x", str(tmp_path / "m.json"), str(tmp_path / "fw")]) == 2
    assert not (tmp_path / "fw").exists()                                    # nothing written on a refusal
