"""deploy/robot/nous-girl-build/cam-udp.patch (2026-12-08): camera frames as AES-256-GCM UDP datagrams.

On TCP one lost Wi-Fi packet held back every later frame until it was resent, so a few seconds of bad Wi-Fi ended the
stream. With this patch she asks for UDP on the (pinned TLS) upload, takes the Pi's fresh per-stream key from the reply,
and sends each frame as encrypted datagrams; a lost one costs a frame. Checked here: the files it touches, build.sh's
switch and order, that her side and the Pi's side (vision_sink.py) agree on the datagram layout and sizes, the host test
of the pure rules under ASan/UBSan (the header rebuilt from the three patches that touch it), and, with NOUS_GIRL_CHECKOUT
set, that it applies cleanly to pristine dj7 in build.sh's order. AI-drafted (Claude Opus 5.5); human review pending.
"""
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "cam-udp.patch").read_text(encoding="utf-8")
CORE = "main/boards/m5stack/core-s3/"
SINK = (ROOT / "custom-providers" / "xiaozhi-patches" / "vision_sink.py").read_text(encoding="utf-8")


def section(patch: str, path: str) -> str:
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?(?=^diff --git |\Z)", patch, re.S | re.M)
    assert m, path
    return m.group(0)


def new_file(patch: str, path: str) -> str:
    body = section(patch, path).split("\n@@", 1)[1].split("\n", 1)[1]
    return "\n".join(ln[1:] for ln in body.splitlines() if ln.startswith("+")) + "\n"


def added(patch: str, path: str) -> str:
    return "\n".join(ln[1:] for ln in section(patch, path).splitlines() if ln.startswith("+") and not ln.startswith("+++"))


def test_touches_only_the_stream_logic_and_the_stream_task():
    assert sorted(re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)) == [CORE + "hg_cam_stream.cc", CORE + "hg_stream_logic.h"]


def test_build_sh_applies_it_after_link_resilience_with_its_switch():
    sh = (BUILD / "build.sh").read_text()
    assert "--no-cam-udp-patch) cam_udp_patch=0 ;;" in sh and "--no-cam-udp-patch" in sh.splitlines()[4]
    assert sh.index('link-resilience.patch")') < sh.index('cam-udp.patch")')
    assert "$cam_udp_patch -eq 1 && $link_patch -eq 1" in sh
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


def test_both_sides_agree_on_the_datagram():
    logic = added(PATCH, CORE + "hg_stream_logic.h")
    assert re.search(r'^UDP_HEADER = struct\.Struct\(">4sIIBB"\)', SINK, re.M)
    assert 'UDP_MAGIC = b"HGV1"' in SINK and "out[0] = 'H'; out[1] = 'G'; out[2] = 'V'; out[3] = '1';" in logic
    part = int(re.search(r"^UDP_PART_BYTES = (\d+)", SINK, re.M).group(1))
    assert f"constexpr size_t kUdpPartBytes = {part};" in logic
    assert "UDP_TAG_BYTES = 16" in SINK and "constexpr size_t kUdpTagBytes = 16;" in logic
    port = int(re.search(r"^STREAM_UDP_PORT = (\d+)", SINK, re.M).group(1))
    assert port != 8443                                       # its own port; she takes it from the "U" line anyway
    assert 'header[4:] + b"\\0\\0"' in SINK                     # the Pi's nonce = header bytes 4..13 + two zeros


def test_she_keeps_the_key_in_psa_only_and_never_blocks_on_a_datagram():
    cc = added(PATCH, CORE + "hg_cam_stream.cc")
    assert "psa_import_key" in cc and "psa_destroy_key" in cc and "PSA_ALG_GCM" in cc and "psa_set_key_bits(&attr, 256)" in cc
    assert "MSG_DONTWAIT" in cc                               # a full Wi-Fi buffer drops a datagram, never stalls her
    assert "offer->Wipe();" in cc                              # the key from the reply line is wiped once imported
    assert "/*udp=*/true" in cc                               # she always asks; an older Pi just never answers "U"
    assert "within 2 s" not in cc                             # the stale message is gone


@pytest.mark.skipif(shutil.which("g++") is None or shutil.which("patch") is None, reason="needs g++ and patch")
def test_host_test_passes_and_its_bytes_match_the_pis_struct(tmp_path):
    camera = (BUILD / "camera-stream.patch").read_text(encoding="utf-8")
    timer = (BUILD / "focus-timer-overlay.patch").read_text(encoding="utf-8")
    link = (BUILD / "link-resilience.patch").read_text(encoding="utf-8")
    tree = tmp_path / "tree"
    (tree / CORE).mkdir(parents=True)
    (tree / CORE / "hg_stream_logic.h").write_text(new_file(camera, CORE + "hg_stream_logic.h"))
    for p in (link, PATCH):
        run = subprocess.run(["patch", "-p1", "--forward", "--no-backup-if-mismatch"], cwd=tree,
                             input=section(p, CORE + "hg_stream_logic.h"), capture_output=True, text=True)
        assert run.returncode == 0, run.stdout + run.stderr
    (tree / CORE / "hg_timer_logic.h").write_text(new_file(timer, CORE + "hg_timer_logic.h"))
    exe = tmp_path / "t"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-I", str(tree / CORE), str(BUILD / "host-tests" / "test_hg_cam_udp.cc"), "-o", str(exe)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    out = subprocess.run([str(exe)], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
    assert re.search(r"(\d+)/\1 checks passed", out.stdout)
    header = struct.pack(">4sIIBB", b"HGV1", 0x0BADF00D, 0x01020304, 2, 3)
    assert f"header {header.hex()}" in out.stdout
    assert f"nonce {(header[4:] + bytes(2)).hex()}" in out.stdout


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patch applies to pristine dj7")
def test_applies_cleanly_to_pristine_dj7_and_the_switch_leaves_it_out(tmp_path):
    env = {**os.environ, "IDF_PATH": str(tmp_path)}
    co = os.environ["NOUS_GIRL_CHECKOUT"]
    run = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / "w"), "--prepare-only"],
                         capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stdout + run.stderr
    core = tmp_path / "w" / "fw" / CORE
    assert "X-HG-Transport: udp" in (core / "hg_stream_logic.h").read_text()
    assert not list((tmp_path / "w" / "fw").rglob("*.rej")) and not list((tmp_path / "w" / "fw").rglob("*.orig"))
    run = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / "n"), "--prepare-only", "--no-cam-udp-patch"],
                         capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stderr
    assert "X-HG-Transport" not in (tmp_path / "n" / "fw" / CORE / "hg_stream_logic.h").read_text()
