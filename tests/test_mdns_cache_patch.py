"""The robot's server-name cache: deploy/robot/nous-girl-build/mdns-cache.patch (plan 2026-12-07-mdns-mobility, DW-3.4).

She finds the Pi as stackchan-pi.local; lwIP does not cache an mDNS answer, so every poll multicast a query and camera streams
broke off. The patch resolves a .local server once and reuses the IPv4 until 10 minutes pass or a connect fails. Checked here:
the files it touches, every call site (timer-overlay Exchange, camera-stream Open), build.sh's switch and order, the pure
header (pulled out of the patch itself) under the C++ host test with ASan/UBSan, and, with NOUS_GIRL_CHECKOUT set, that it
applies cleanly to pristine dj7 in build.sh's order.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "mdns-cache.patch").read_text(encoding="utf-8")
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


def test_DW_3_4_patch_touches_exactly_the_cache_files_and_both_call_sites():
    files = re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)
    assert sorted(files) == sorted(CORE + f for f in ("hg_cam_stream.cc", "hg_host_cache.cc", "hg_host_cache.h",
                                                       "hg_host_cache_logic.h", "hg_timer_overlay.cc"))


def test_DW_3_4_timer_poll_exchange_resolves_through_the_cache_and_invalidates_on_connect_failure():
    d = hunks(PATCH, CORE + "hg_timer_overlay.cc")
    assert '+#include "hg_host_cache.h"' in d
    assert "+    if (!hg_hostcache::Resolve(host, &target)) return false;" in d
    assert "+    if (getaddrinfo(target.c_str(), std::to_string(port).c_str(), &hints, &res) != 0 || res == nullptr) return false;" in d
    assert "-    if (getaddrinfo(host.c_str(), std::to_string(port).c_str(), &hints, &res) != 0 || res == nullptr) return false;" in d
    # connected is set only after the SO_ERROR check; a call that never connected drops the cached address
    assert d.index("+        connected = true;") > 0
    assert "+    if (!connected) hg_hostcache::Invalidate(host);" in d
    assert "Host:" not in d   # the Host header (built from the name by the callers) is untouched


def test_DW_3_4_camera_stream_connects_to_the_cached_address_and_invalidates_on_failure():
    d = hunks(PATCH, CORE + "hg_cam_stream.cc")
    assert "+    if (!hg_hostcache::Resolve(ep.host, &target)) return false;" in d
    assert "+    if (esp_tls_conn_new_sync(target.c_str(), static_cast<int>(target.size()), ep.port, &cfg, link->tls) != 1) {" in d
    assert "+        hg_hostcache::Invalidate(ep.host);" in d
    assert "-    if (esp_tls_conn_new_sync(ep.host.c_str(), static_cast<int>(ep.host.size()), ep.port, &cfg, link->tls) != 1) {" in d


def test_DW_3_4_wrapper_is_thread_safe_and_logs_only_on_change():
    cc = new_file(PATCH, CORE + "hg_host_cache.cc")
    assert cc.count("std::lock_guard<std::mutex>") == 3          # lookup, store, invalidate
    assert re.search(r"getaddrinfo\(", cc) and "AF_INET" in cc and "AF_UNSPEC" not in cc
    logs = re.findall(r"ESP_LOG[EWIDV]\s*\(.*?\);", cc, re.S)
    assert len(logs) == 1 and "if (changed) ESP_LOGI" in cc
    logic = new_file(PATCH, CORE + "hg_host_cache_logic.h")
    assert "ESP_LOG" not in logic and "#include <esp" not in logic and "freertos" not in logic and "lwip" not in logic
    assert "constexpr int64_t kExpiryMs = 10 * 60 * 1000;" in logic


def test_DW_3_4_lookup_is_not_inside_the_lock():
    cc = new_file(PATCH, CORE + "hg_host_cache.cc")
    first_lock_scope_end = cc.index("    }\n", cc.index("std::lock_guard"))
    assert cc.index("getaddrinfo(") > first_lock_scope_end
    store_scope = cc[cc.index("g_cache.Store"):]
    assert "getaddrinfo" not in store_scope


def test_DW_3_4_patch_is_public_safe():
    assert not re.search(r"/home/|/Users/|\b(?:\d{1,3}\.){3}\d{1,3}\b", PATCH.replace("0.0.0.0", ""))   # 0.0.0.0 is the "unusable address" test
    assert not re.search(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", PATCH)
    plus = "\n".join(ln for ln in PATCH.splitlines() if ln.startswith("+"))
    assert plus.count("AI-drafted (Claude Sonnet 5.5)") == 3   # each of the three new files


def test_DW_3_4_build_sh_applies_it_last_with_a_switch():
    sh = (BUILD / "build.sh").read_text(encoding="utf-8")
    assert "--no-mdns-cache-patch) mdns_cache_patch=0" in sh
    assert 'patch -p1 < "$here/mdns-cache.patch"' in sh
    assert sh.index('wifi-add.patch")') < sh.index('mdns-cache.patch")')
    assert sh.index('camera-stream.patch")') < sh.index('mdns-cache.patch")')
    assert "mdns-cache.patch needs the full chain" in sh and "exit 2" in sh[sh.index("mdns-cache.patch needs"):][:200]
    usage = "\n".join(sh.splitlines()[1:21])
    assert "--no-mdns-cache-patch" in usage
    assert "sed -n '2,21p'" in sh   # the usage print still covers the new switch (line 5)
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


def test_DW_3_4_build_sh_guard_names_every_chain_patch():
    sh = (BUILD / "build.sh").read_text(encoding="utf-8")
    guard = re.search(r"if \[\[ \$mdns_cache_patch -eq 1 \]\]; then\n\s+(\[\[.*?\]\])", sh).group(1)
    for var in ("timer_patch", "menu_patch", "anki_patch", "sync_patch", "perf_patch", "mww_patch", "stream_patch"):
        assert f"${var} -eq 1" in guard, var


@pytest.mark.skipif(shutil.which("g++") is None, reason="needs g++")
def test_DW_3_4_host_test_passes_under_sanitizers(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "hg_host_cache_logic.h").write_text(new_file(PATCH, CORE + "hg_host_cache_logic.h"))
    exe = tmp_path / "test_hg_host_cache"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-I", str(tmp_path / "core"), str(BUILD / "host-tests" / "test_hg_host_cache.cc"), "-o", str(exe)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"(\d+)/\1 checks passed", run.stdout)


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patch applies to pristine dj7")
def test_DW_3_4_applies_cleanly_to_pristine_dj7_in_build_sh_order(tmp_path):
    work = tmp_path / "work"
    env = {**os.environ, "IDF_PATH": str(tmp_path)}
    run = subprocess.run(["bash", str(BUILD / "build.sh"), os.environ["NOUS_GIRL_CHECKOUT"], str(work), "--prepare-only"],
                         capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stdout + run.stderr
    assert "hg_host_cache.cc" in run.stdout and "fuzz" not in run.stdout.lower() and "FAILED" not in run.stdout
    core = work / "fw" / "main" / "boards" / "m5stack" / "core-s3"
    assert "hg_hostcache::Resolve(host, &target)" in (core / "hg_timer_overlay.cc").read_text()
    assert "hg_hostcache::Resolve(ep.host, &target)" in (core / "hg_cam_stream.cc").read_text()
    assert not list((work / "fw").rglob("*.rej"))


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT")
def test_DW_3_4_partial_chain_exits_2_and_the_switch_allows_it(tmp_path):
    env = {**os.environ, "IDF_PATH": str(tmp_path)}
    co = os.environ["NOUS_GIRL_CHECKOUT"]
    bad = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / "w1"), "--prepare-only", "--no-stream-patch"],
                         capture_output=True, text=True, env=env)
    assert bad.returncode == 2 and "mdns-cache.patch needs the full chain" in bad.stderr
    ok = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / "w2"), "--prepare-only", "--no-stream-patch",
                         "--no-mdns-cache-patch"], capture_output=True, text=True, env=env)
    assert ok.returncode == 0, ok.stderr
    assert not (tmp_path / "w2" / "fw" / "main" / "boards" / "m5stack" / "core-s3" / "hg_host_cache.cc").exists()
