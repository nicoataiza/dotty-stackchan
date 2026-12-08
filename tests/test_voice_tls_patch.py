"""deploy/robot/nous-girl-build/voice-tls.patch (2026-12-09): her voice-control MQTT link over TLS, pinned.

With VOICE_TLS=true the Pi's OTA reply sends her to the relay's port 8883; this patch makes her MQTT client trust ONLY
the certificate already pinned for the camera (NVS hg/stream_ca), so the audio key in the hello can no longer be read
on the Wi-Fi. Any other port is upstream's plain MQTT, unchanged. Checked here: the files it touches, that it only
swaps the board's network for one whose MQTT pins (no library or protocol file changed), build.sh's switch and order,
the host test of the transport rule under ASan/UBSan, and, with NOUS_GIRL_CHECKOUT set, the clean apply to pristine dj7.
AI-drafted (Claude Opus 5.5); human review pending.
"""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "voice-tls.patch").read_text(encoding="utf-8")
CORE = "main/boards/m5stack/core-s3/"


def section(path: str) -> str:
    m = re.search(r"^diff --git a/" + re.escape(path) + r" .*?(?=^diff --git |\Z)", PATCH, re.S | re.M)
    assert m, path
    return m.group(0)


def new_file(path: str) -> str:
    lines = section(path).split("\n@@", 1)[1].split("\n", 1)[1].splitlines()
    return "\n".join(ln[1:] for ln in lines if ln.startswith("+")) + "\n"


def test_touches_only_her_board_folder():
    files = sorted(re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M))
    assert files == sorted(CORE + f for f in ("hg_mqtt_tls_logic.h", "hg_pinned_mqtt.cc", "hg_pinned_mqtt.h",
                                              "m5stack_core_s3.cc"))


def test_board_change_is_only_the_include_and_the_network_override():
    d = [ln for ln in section(CORE + "m5stack_core_s3.cc").splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")]
    assert not [ln for ln in d if ln.startswith("-")]
    body = "\n".join(d)
    assert '#include "hg_pinned_mqtt.h"' in body and "static HgNetwork network;" in body
    assert "GetNetwork() override" in body


def test_pinned_tls_trusts_only_her_camera_certificate():
    cc = new_file(CORE + "hg_pinned_mqtt.cc")
    assert 'nvs_get_blob(h, "stream_ca"' in cc and "hg_stream::CertLooksDer" in cc
    pinned = cc.split("case hg_mqtt_tls::Transport::kPinned:", 1)[1].split("break;", 1)[0]
    assert "certificate_len = ca_der_.size()" in pinned and "crt_bundle_attach" not in pinned
    assert "skip_cert_common_name_check = true" in pinned
    h = new_file(CORE + "hg_pinned_mqtt.h")
    assert "std::string ca_der_;" in h and "Apache-2.0" in h        # the buffer outlives the client; attribution kept


@pytest.mark.skipif(shutil.which("g++") is None, reason="needs g++")
def test_host_test_passes_under_sanitizers(tmp_path):
    (tmp_path / "hg_mqtt_tls_logic.h").write_text(new_file(CORE + "hg_mqtt_tls_logic.h"))
    exe = tmp_path / "t"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-I",
                            str(tmp_path), str(BUILD / "host-tests" / "test_hg_mqtt_tls.cc"), "-o", str(exe)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0 and re.search(r"(\d+)/\1 checks passed", run.stdout), run.stdout


def test_build_sh_applies_it_last_with_its_switch():
    sh = (BUILD / "build.sh").read_text()
    assert "--no-voice-tls-patch) voice_tls_patch=0 ;;" in sh and "--no-voice-tls-patch" in sh.splitlines()[4]
    assert sh.index('cam-udp.patch")') < sh.index('voice-tls.patch")')
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


@pytest.mark.skipif(not os.environ.get("NOUS_GIRL_CHECKOUT"), reason="set NOUS_GIRL_CHECKOUT to prove the patch applies to pristine dj7")
def test_applies_cleanly_to_pristine_dj7_and_the_switch_leaves_it_out(tmp_path):
    env = {**os.environ, "IDF_PATH": str(tmp_path)}
    co = os.environ["NOUS_GIRL_CHECKOUT"]
    run = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / "w"), "--prepare-only"],
                         capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stdout + run.stderr
    assert (tmp_path / "w" / "fw" / CORE / "hg_pinned_mqtt.cc").exists()
    assert not list((tmp_path / "w" / "fw").rglob("*.rej")) and not list((tmp_path / "w" / "fw").rglob("*.orig"))
    run = subprocess.run(["bash", str(BUILD / "build.sh"), co, str(tmp_path / "n"), "--prepare-only", "--no-voice-tls-patch"],
                         capture_output=True, text=True, env=env)
    assert run.returncode == 0, run.stderr
    assert not (tmp_path / "n" / "fw" / CORE / "hg_pinned_mqtt.cc").exists()
