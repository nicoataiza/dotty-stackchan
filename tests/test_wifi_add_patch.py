"""The robot's add-only Wi-Fi tool: deploy/robot/nous-girl-build/wifi-add.patch (plan 2026-12-07-mdns-mobility, phase 3).

Checked for shape (the files it touches, that build.sh applies it and has the switch, the schema in the tools manifest
matches the C++ tool), for the secrecy rule (no log line formats the password; the reply carries none), and its pure header
is pulled out of the patch itself and run through the C++ host test under ASan/UBSan, so the tested code is the built code.
Set NOUS_GIRL_CHECKOUT to a nous-girl-stackchan checkout to also prove it applies cleanly to pristine dj7.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "wifi-add.patch").read_text(encoding="utf-8")
CORE = "main/boards/m5stack/core-s3/"


def new_file(patch: str, path: str) -> str:
    """The body of a file the patch creates (its '+' lines)."""
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?\n--- /dev/null\n\+\+\+ b/\S+\n@@ [^\n]*\n(.*?)(?=^diff --git |\Z)",
                  patch, re.S | re.M)
    assert m, path
    lines = m.group(1).splitlines()
    assert all(ln.startswith("+") for ln in lines)
    return "\n".join(ln[1:] for ln in lines) + "\n"


def added(patch: str, path: str) -> str:
    """The '+' lines a patch adds to one existing file."""
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?(?=^diff --git |\Z)", patch, re.S | re.M)
    assert m, path
    return "\n".join(ln[1:] for ln in m.group(0).splitlines() if ln.startswith("+") and not ln.startswith("+++"))


def log_statements(cc: str) -> list[str]:
    """Every ESP_LOG* call, whole (they may span lines)."""
    return re.findall(r"ESP_LOG[EWIDV]\s*\(.*?\);", cc, re.S)


def test_DW_3_2_patch_touches_exactly_the_wifi_add_files():
    files = re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)
    assert sorted(files) == sorted([CORE + "hg_wifi_add.cc", CORE + "hg_wifi_add.h", CORE + "hg_wifi_add_logic.h",
                                    CORE + "m5stack_core_s3.cc"])
    board = added(PATCH, CORE + "m5stack_core_s3.cc")
    assert '#include "hg_wifi_add.h"' in board and "hg_wifi_add::Init();" in board


def test_DW_3_2_no_log_line_formats_the_password():
    cc = new_file(PATCH, CORE + "hg_wifi_add.cc")
    logs = log_statements(cc)
    assert logs, "the tool logs its outcome"
    for stmt in logs:
        assert not re.search(r"pw\b|pass|secret", stmt, re.I), stmt
        assert not re.search(r"\bssid\b", re.sub(r'"[^"]*"', "", stmt)), stmt   # the SSID variable is not logged either
    # nothing else writes it out either: no printf family, no cJSON, no string building of the password into a reply
    for forbidden in ("printf(", "puts(", "std::cout", "std::cerr", "cJSON"):
        assert forbidden not in cc, forbidden
    logic = new_file(PATCH, CORE + "hg_wifi_add_logic.h")
    reply = logic[logic.index("inline std::string Reply("):]
    assert "password" not in reply and "pw" not in reply   # the reply is built from the plan: words and a count only
    assert "ESP_LOG" not in logic and "#include <esp" not in logic and "freertos" not in logic   # pure: host-testable


def test_DW_3_2_tool_only_adds_and_never_touches_the_live_connection():
    cc = new_file(PATCH, CORE + "hg_wifi_add.cc")
    assert cc.count("AddSsid(") == 1 and "if (plan.error == Error::kNone) ssids.AddSsid(ssid, pw);" in cc
    for forbidden in ("RemoveSsid", "SetDefaultSsid", "Clear()", "StartStation", "StopStation", "Scan", "esp_wifi_",
                      "SetPowerSave", "esp_restart", "nvs_"):
        assert forbidden not in cc, forbidden
    assert "wifi.IsConnected() ? wifi.GetSsid()" in cc    # refuses against the network she is on now
    logic = new_file(PATCH, CORE + "hg_wifi_add_logic.h")
    assert "constexpr size_t kMaxSaved = 10;" in logic and "kMaxSsidBytes = 32" in logic
    assert "kMinPasswordChars = 8" in logic and "kMaxPasswordChars = 63" in logic


def test_DW_3_2_patch_is_public_safe():
    assert not re.search(r"/home/|/Users/|\b(?:\d{1,3}\.){3}\d{1,3}\b", PATCH)
    assert not re.search(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", PATCH)
    plus = "\n".join(ln for ln in PATCH.splitlines() if ln.startswith("+"))
    assert "AI-drafted (Claude Sonnet 5.5)" in plus


def test_DW_3_2_tool_schema_matches_the_documented_manifest():
    cc = new_file(PATCH, CORE + "hg_wifi_add.cc")
    doc = {t["name"]: t for t in json.loads((ROOT / "docs" / "nous-girl-firmware-tools.json").read_text())}
    tool = doc["self.wifi.add_network"]
    assert tool["inputSchema"] == {"type": "object", "properties": {"ssid": {"type": "string"}, "password": {"type": "string"}},
                                   "required": ["ssid", "password"]}
    assert 'Property("ssid", kPropertyTypeString)' in cc and 'Property("password", kPropertyTypeString)' in cc
    described = re.search(r'"self\.wifi\.add_network",\s*((?:"[^"]*"\s*)+),', cc).group(1)
    text = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', described)).replace("\\n", "\n")
    assert text == tool["description"]
    for word in ("current_network", "list_full", "invalid_ssid", "invalid_password"):
        assert word in tool["description"]


def test_DW_3_3_build_sh_applies_it_with_a_switch():
    sh = (BUILD / "build.sh").read_text(encoding="utf-8")
    assert "--no-wifi-add-patch) wifi_add_patch=0" in sh
    assert "[[ $wifi_add_patch -eq 0 ]] || (cd \"$fw\" && patch -p1 < \"$here/wifi-add.patch\")" in sh
    assert sh.index('diag-measure.patch")') < sh.index('wifi-add.patch")')   # after --diag: its hunks sit beside ours
    usage = "\n".join(sh.splitlines()[1:21])
    assert "--no-wifi-add-patch" in usage
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


@pytest.mark.skipif(shutil.which("g++") is None, reason="needs g++")
def test_DW_3_1_host_test_passes_under_sanitizers(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "hg_wifi_add_logic.h").write_text(new_file(PATCH, CORE + "hg_wifi_add_logic.h"))
    exe = tmp_path / "test_hg_wifi_add"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-I", str(tmp_path / "core"), str(BUILD / "host-tests" / "test_hg_wifi_add.cc"), "-o", str(exe)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"(\d+)/\1 checks passed", run.stdout)


def test_DW_3_1_host_test_pins_the_boundary_vectors():
    """Phase 4 writes tests/fixtures/wifi_credential_cases.json from these; Phase 5 checks they match."""
    src = (BUILD / "host-tests" / "test_hg_wifi_add.cc").read_text(encoding="utf-8")
    block = src[src.index("BOUNDARY VECTORS"):src.index("END BOUNDARY VECTORS")]
    assert "{{0, false}, {1, true}, {32, true}, {33, false}}" in block
    for n, ok in ((0, "true"), (7, "false"), (8, "true"), (63, "true"), (64, "false")):
        assert f"{{std::string({n}, 'p'), {ok}}}" in block
    assert 'std::string("pass\\x01word"), false' in block


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patch applies to pristine dj7")
@pytest.mark.parametrize("extra", [[], ["--no-stream-patch"], ["--no-mww-patch", "--no-stream-patch"]])
def test_DW_3_2_applies_cleanly_to_pristine_dj7_in_build_sh_order(tmp_path, extra):
    work = tmp_path / "work"
    env = {**os.environ, "IDF_PATH": str(tmp_path)}
    run = subprocess.run(["bash", str(BUILD / "build.sh"), os.environ["NOUS_GIRL_CHECKOUT"], str(work), "--prepare-only", "--no-mdns-cache-patch", *extra],
                         capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "hg_wifi_add.cc" in run.stdout and "fuzz" not in run.stdout.lower() and "FAILED" not in run.stdout   # an offset is fine, fuzz or a reject is not
    tool = (work / "fw" / "main" / "boards" / "m5stack" / "core-s3" / "hg_wifi_add.cc").read_text()
    assert "self.wifi.add_network" in tool
    assert not list((work / "fw").rglob("*.rej"))
