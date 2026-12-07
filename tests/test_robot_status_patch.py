"""The robot's status header: deploy/robot/nous-girl-build/robot-status.patch (plan 2026-12-07-mdns-mobility, DW-8.1).

Her focus-timer poll carries one extra request header (internal SRAM free and lowest-ever, PSRAM free, Wi-Fi signal, chip
temperature, uptime; battery is left out on purpose) for the Pi dashboard's Robot health card. Checked here: the files it
touches, that only the poll's GET carries the header, build.sh's switch and order, the pure header (pulled out of the patch
itself) under the C++ host test with ASan/UBSan, that its field ranges equal the server's parser table, and, with
NOUS_GIRL_CHECKOUT set, that it applies cleanly to pristine dj7 in build.sh's order.
AI-drafted (Claude Sonnet 5.5); human review pending.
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
PATCH = (BUILD / "robot-status.patch").read_text(encoding="utf-8")
CORE = "main/boards/m5stack/core-s3/"


def new_file(patch: str, path: str) -> str:
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?\n--- /dev/null\n\+\+\+ b/\S+\n@@ [^\n]*\n(.*?)(?=^diff --git |\Z)",
                  patch, re.S | re.M)
    assert m, path
    lines = m.group(1).splitlines()
    assert all(ln.startswith("+") for ln in lines)
    return "\n".join(ln[1:] for ln in lines) + "\n"


def hunks(patch: str, path: str) -> str:
    """The changed ('+'/'-') lines the patch makes to one existing file."""
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?(?=^diff --git |\Z)", patch, re.S | re.M)
    assert m, path
    return "\n".join(ln for ln in m.group(0).splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---")))


def test_DW_8_1_patch_touches_exactly_the_status_files_and_the_poll():
    files = re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)
    assert sorted(files) == sorted(CORE + f for f in ("hg_status.cc", "hg_status.h", "hg_status_logic.h", "hg_timer_overlay.cc"))


def test_DW_8_1_only_the_focus_timer_get_carries_the_header():
    d = hunks(PATCH, CORE + "hg_timer_overlay.cc")
    assert [ln for ln in d.splitlines() if ln.startswith("-")] == [
        "-    if (!Exchange(host, port, BuildRequest(host, port, path, SystemInfo::GetMacAddress()), &raw)) return false;"]
    assert "+    std::string request = BuildRequest(host, port, path, SystemInfo::GetMacAddress());" in d
    assert "+    if (hg_status::Sample(status, sizeof(status))) hg_status::AddHeader(&request, status);" in d
    assert "+    if (!Exchange(host, port, request, &raw)) return false;" in d
    assert "+    char status[hg_status::kMaxLine];" in d          # a small stack buffer, no heap string for the line
    assert d.count("hg_status::Sample") == 1                     # not in Send (POST), the deck list or the sync calls
    assert "BuildPostRequest" not in d


def test_DW_8_1_hunk_context_is_what_mdns_cache_leaves_so_it_applies_after_it():
    mdns = (BUILD / "mdns-cache.patch").read_text(encoding="utf-8")
    ctx = [ln[1:] for ln in re.search(r"^diff --git a/" + re.escape(CORE + "hg_timer_overlay.cc") + r" .*?(?=^diff --git |\Z)", PATCH, re.S | re.M)
           .group(0).splitlines() if ln.startswith(" ") and "hg_host_cache.h" in ln]
    assert ctx and all(c in mdns for c in ctx)


def test_DW_8_1_sampling_is_cheap_safe_and_leaves_the_battery_out():
    cc = new_file(PATCH, CORE + "hg_status.cc")
    assert "heap_caps_get_free_size(MALLOC_CAP_INTERNAL)" in cc and "heap_caps_get_minimum_free_size(MALLOC_CAP_INTERNAL)" in cc
    assert "heap_caps_get_free_size(MALLOC_CAP_SPIRAM)" in cc and "WifiManager::GetInstance().GetRssi()" in cc
    assert "esp_timer_get_time() / 1000000" in cc and "temperature_sensor_get_celsius" in cc
    # Board::GetBatteryLevel reads the PMIC through ESP_ERROR_CHECK (an I2C timeout reboots her): never called from the timer task
    assert not re.search(r"GetBatteryLevel\s*\(|GetTemperature\s*\(|GetPmic|ReadReg", cc)
    assert "xTaskCreate" not in cc and "new " not in cc and "std::vector" not in cc and "malloc" not in cc   # no task, no buffers
    assert len(re.findall(r"ESP_LOG[EWIDV]\s*\(", cc)) == 1       # one warning, once, if the sensor is missing; nothing per poll


def test_DW_8_1_logic_header_is_pure():
    logic = new_file(PATCH, CORE + "hg_status_logic.h")
    assert "ESP_LOG" not in logic and "#include <esp" not in logic and "freertos" not in logic and "lwip" not in logic
    assert "constexpr size_t kMaxLine = 160;" in logic


def test_DW_8_1_firmware_ranges_equal_the_servers_parser_table():
    logic = new_file(PATCH, CORE + "hg_status_logic.h")
    consts = {"kMaxBytes": 1 << 30, "kMaxSeconds": 2**31 - 1}
    table = {}
    for key, lo, hi in re.findall(r'\{"(\w+)", &Report::\w+, (-?\w+), (-?\w+)\}', logic):
        table[key] = tuple(consts[v] if v in consts else int(v) for v in (lo, hi))
    spec = ilu.spec_from_file_location("robot_apps_status", ROOT / "custom-providers" / "xiaozhi-patches" / "robot_apps.py")
    ra = ilu.module_from_spec(spec)
    spec.loader.exec_module(ra)
    assert table and table == {k: v[1:] for k, v in ra.STATUS_FIELDS.items()}
    assert f'kName[] = "{ra.STATUS_HEADER}"' in logic
    assert ra.STATUS_MAX_LEN > 110      # a full line is about 90 characters: room for fields a later firmware adds


def test_DW_8_1_patch_is_public_safe():
    assert not re.search(r"/home/|/Users/|\b(?:\d{1,3}\.){3}\d{1,3}\b", PATCH)
    assert not re.search(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", PATCH)
    plus = "\n".join(ln for ln in PATCH.splitlines() if ln.startswith("+"))
    assert plus.count("AI-drafted (Claude Sonnet 5.5)") == 3   # each of the three new files


def test_DW_8_1_build_sh_applies_it_after_mdns_cache_with_a_switch():
    sh = (BUILD / "build.sh").read_text(encoding="utf-8")
    assert "--no-robot-status-patch) robot_status_patch=0" in sh
    assert 'patch -p1 < "$here/robot-status.patch"' in sh
    assert sh.index('mdns-cache.patch")') < sh.index('robot-status.patch")')
    assert "$robot_status_patch -eq 1 && $mdns_cache_patch -eq 1" in sh      # --no-mdns-cache-patch skips both
    usage = "\n".join(sh.splitlines()[1:21])
    assert "--no-robot-status-patch" in usage and "robot-status.patch" in usage
    assert "sed -n '2,21p'" in sh   # the usage print still covers the new switch
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


@pytest.mark.skipif(shutil.which("g++") is None, reason="needs g++")
def test_DW_8_1_host_test_passes_under_sanitizers(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "hg_status_logic.h").write_text(new_file(PATCH, CORE + "hg_status_logic.h"))
    exe = tmp_path / "test_hg_status"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-I", str(tmp_path / "core"), str(BUILD / "host-tests" / "test_hg_status.cc"), "-o", str(exe)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"(\d+)/\1 checks passed", run.stdout)


@pytest.mark.skipif(shutil.which("g++") is None, reason="needs g++")
def test_DW_8_1_what_the_encoder_writes_the_server_parser_accepts(tmp_path):
    """End to end across the seam: the firmware's encoder output (host-built) through the Pi's parse_status_header."""
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "hg_status_logic.h").write_text(new_file(PATCH, CORE + "hg_status_logic.h"))
    src = tmp_path / "enc.cc"
    src.write_text('#include "hg_status_logic.h"\n#include <cstdio>\nint main(){ hg_status::Report r; r.internal_free=61234; '
                   'r.internal_min=48012; r.psram_free=6123456; r.battery=87; r.charging=1; r.rssi=-58; r.temp_c=-12; '
                   'r.uptime_s=2147483647; char b[hg_status::kMaxLine]; hg_status::Encode(r,b,sizeof b); std::puts(b); }\n')
    exe = tmp_path / "enc"
    assert subprocess.run(["g++", "-std=c++17", "-I", str(tmp_path / "core"), str(src), "-o", str(exe)]).returncode == 0
    line = subprocess.run([str(exe)], capture_output=True, text=True).stdout.strip()
    name, _, value = line.partition(": ")
    spec = ilu.spec_from_file_location("robot_apps_status2", ROOT / "custom-providers" / "xiaozhi-patches" / "robot_apps.py")
    ra = ilu.module_from_spec(spec)
    spec.loader.exec_module(ra)
    assert name == ra.STATUS_HEADER
    assert ra.parse_status_header(value) == {"internal_free": 61234, "internal_min": 48012, "psram_free": 6123456, "battery": 87,
                                             "charging": 1, "rssi": -58, "temp_c": -12, "uptime_s": 2147483647}


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patch applies to pristine dj7")
def test_DW_8_1_applies_cleanly_to_pristine_dj7_in_build_sh_order(tmp_path):
    work = tmp_path / "work"
    env = {**os.environ, "IDF_PATH": str(tmp_path)}
    run = subprocess.run(["bash", str(BUILD / "build.sh"), os.environ["NOUS_GIRL_CHECKOUT"], str(work), "--prepare-only"],
                         capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "hg_status.cc" in run.stdout and "FAILED" not in run.stdout
    core = work / "fw" / "main" / "boards" / "m5stack" / "core-s3"
    overlay = (core / "hg_timer_overlay.cc").read_text()
    assert "hg_status::AddHeader(&request, status)" in overlay and "hg_hostcache::Resolve(host, &target)" in overlay
    assert overlay.count("hg_status::Sample") == 1
    assert not list((work / "fw").rglob("*.rej")) and not list((work / "fw").rglob("*.orig"))


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT")
def test_DW_8_1_the_switch_and_the_mdns_switch_leave_it_out(tmp_path):
    env = {**os.environ, "IDF_PATH": str(tmp_path)}
    co = os.environ["NOUS_GIRL_CHECKOUT"]
    for n, flags in enumerate((["--no-robot-status-patch"], ["--no-mdns-cache-patch"])):
        run = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / f"w{n}"), "--prepare-only", *flags],
                             capture_output=True, text=True, env=env)
        assert run.returncode == 0, run.stderr
        assert not (tmp_path / f"w{n}" / "fw" / "main" / "boards" / "m5stack" / "core-s3" / "hg_status.cc").exists()
