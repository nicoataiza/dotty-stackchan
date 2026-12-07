"""The robot half of the live camera stream: deploy/robot/nous-girl-build/camera-stream.patch (plan 2026-12-07).

Checked for shape (what it touches, that build.sh applies it last, that it is public-safe), for the design promises
(she pushes to the server and never listens on a port; plain http to the announced vision server only; the tool's
schema matches docs/nous-girl-firmware-tools.json), and its pure headers are pulled out of the patches themselves and
run through the C++ host test under ASan/UBSan, so the tested code is exactly the code that gets built.
AI-drafted (Claude Opus 5.5); human review pending.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "deploy" / "robot" / "nous-girl-build"
PATCH = (BUILD / "camera-stream.patch").read_text(encoding="utf-8")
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


def test_patch_touches_exactly_the_stream_files():
    files = re.findall(r"^diff --git a/(\S+) b/", PATCH, re.M)
    assert sorted(files) == sorted([
        "main/application.cc", "main/application.h", "main/hg_end_chat.h", "main/audio/engines/afe_audio_engine.cc",
        "main/audio/wake_words/hg_wake_engine.h", "main/boards/common/esp_video.cc", "main/boards/common/esp_video.h",
        CORE + "hg_cam_stream.cc", CORE + "hg_cam_stream.h", CORE + "hg_stream_logic.h", CORE + "m5stack_core_s3.cc",
        CORE + "hg_timer_overlay.cc"])


def test_build_sh_applies_it_last_with_the_mww_patches_unless_asked_not_to():
    sh = (BUILD / "build.sh").read_text(encoding="utf-8")
    assert sh.index('pmic-i2c.patch")') < sh.index('camera-stream.patch")')
    assert sh.index("mww_model_header.py") < sh.index('camera-stream.patch")')
    assert "--no-stream-patch) stream_patch=0" in sh and "sed -n '2,21p'" in sh
    usage = "\n".join(sh.splitlines()[1:21])
    assert "--no-stream-patch" in usage and "camera-stream.patch" in usage
    assert subprocess.run(["bash", "-n", str(BUILD / "build.sh")]).returncode == 0


def test_patch_is_public_safe():
    assert not re.search(r"/home/|/Users/|\b(?:\d{1,3}\.){3}\d{1,3}\b", PATCH)
    assert not re.search(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", PATCH)
    plus = "\n".join(ln for ln in PATCH.splitlines() if ln.startswith("+"))
    assert "AI-drafted (Claude Opus 5.5)" in plus


def test_she_pushes_and_never_listens_and_only_to_the_announced_plain_http_server():
    cc = new_file(PATCH, CORE + "hg_cam_stream.cc")
    for forbidden in ("bind(", "listen(", "accept(", "httpd_", "esp_http_server", "HttpClient", "CreateHttp"):
        assert forbidden not in cc, forbidden
    assert not re.search(r'"https?://', cc)
    assert "GetExplainEndpoint" in cc and "PickEndpoint" in cc and "SplitHttpUrl" in cc
    assert 'GetString("ota_url")' in cc and 'GetString("apps_tok")' in cc   # the server she polls + her own key
    logic = new_file(PATCH, CORE + "hg_stream_logic.h")
    assert "BaseFromOtaUrl" in logic and '"microWakeWord"' in logic and "StreamUrlFromExplain" in logic
    assert "#include <esp" not in logic and "freertos" not in logic   # pure: host-testable


def test_stream_task_parks_instead_of_deleting_itself_and_pauses_follow_faces():
    cc = new_file(PATCH, CORE + "hg_cam_stream.cc")
    assert "ulTaskNotifyTake" in cc and "vTaskDelete" not in cc
    assert "hg_cam_gate::PhotoScope gate;" in cc
    assert "ShouldStopForMemory" in cc and "ServerEnded" in cc and "EndStreamFrames" in cc


def test_tool_schema_matches_the_documented_manifest():
    cc = new_file(PATCH, CORE + "hg_cam_stream.cc")
    logic = new_file(PATCH, CORE + "hg_stream_logic.h")
    consts = {k: int(v) for k, v in re.findall(r"constexpr int (k\w+Seconds) = (\d+);", logic)}
    doc = {t["name"]: t for t in json.loads((ROOT / "docs" / "nous-girl-firmware-tools.json").read_text())}
    schema = doc["self.camera.stream"]["inputSchema"]
    assert schema["required"] == ["on"]
    assert schema["properties"]["seconds"] == {"type": "integer", "default": consts["kDefaultSeconds"],
                                               "minimum": consts["kMinSeconds"], "maximum": consts["kMaxSeconds"]}
    assert schema["properties"]["end_chat"] == {"type": "boolean", "default": False}
    assert '"self.camera.stream"' in cc
    assert 'Property("on", kPropertyTypeBoolean)' in cc and 'Property("end_chat", kPropertyTypeBoolean, false)' in cc
    described = re.search(r'"self\.camera\.stream",\s*((?:"[^"]*"\s*)+),', cc).group(1)
    text = "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', described)).replace("\\n", "\n")
    assert text == doc["self.camera.stream"]["description"]


def test_end_chat_closes_the_channel_only_from_the_tts_stop_handler():
    app = added(PATCH, "main/application.cc")
    assert "hg_end_chat::Get().Take(" in app and "protocol_->CloseAudioChannel();" in app
    assert '#include "hg_end_chat.h"' in app
    afe = added(PATCH, "main/audio/engines/afe_audio_engine.cc")
    assert "HgActiveWakeEngine().store(hg_ww_engine_)" in afe
    board = added(PATCH, CORE + "m5stack_core_s3.cc")
    assert "hg_cam_stream::Init(camera_" in board and '"#FF0000"' in board and '"normal"' in board


@pytest.mark.skipif(shutil.which("g++") is None, reason="needs g++")
def test_host_logic_test_passes_under_sanitizers(tmp_path):
    (tmp_path / "core").mkdir()
    (tmp_path / "main").mkdir()
    (tmp_path / "core" / "hg_stream_logic.h").write_text(new_file(PATCH, CORE + "hg_stream_logic.h"))
    timer = (BUILD / "focus-timer-overlay.patch").read_text(encoding="utf-8")
    (tmp_path / "core" / "hg_timer_logic.h").write_text(new_file(timer, CORE + "hg_timer_logic.h"))
    (tmp_path / "main" / "hg_end_chat.h").write_text(new_file(PATCH, "main/hg_end_chat.h"))
    exe = tmp_path / "test_hg_stream"
    build = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                            "-I", str(tmp_path / "core"), "-I", str(tmp_path / "main"),
                            str(BUILD / "host-tests" / "test_hg_stream.cc"), "-o", str(exe)],
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    run = subprocess.run([str(exe)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr
    assert re.search(r"(\d+)/\1 checks passed", run.stdout)


def test_idle_wake_rides_on_the_focus_timer_poll_once_per_id_on_the_main_task():
    """The Pi cannot reach an idle robot (no WebSocket, no listening port): the wake request is on her poll reply."""
    overlay = "\n".join(ln[1:] for ln in re.search(
        r"^diff --git a/main/boards/m5stack/core-s3/hg_timer_overlay.cc .*?(?=^diff --git |\Z)", PATCH, re.M | re.S
    ).group(0).splitlines() if ln.startswith("+"))
    assert "hg_stream::ParseWakeRequest(body, body_len, wake)" in overlay
    assert "cam_gate.Take(wake.id)" in overlay and "hg_cam_stream::StartFromPi(wake.seconds)" in overlay
    cc = new_file(PATCH, CORE + "hg_cam_stream.cc")
    start = cc[cc.index("void StartFromPi(int seconds)"):]
    assert "Application::GetInstance().Schedule(" in start[:400] and "Arm(seconds, false)" in start[:400]


def test_she_goes_to_sleep_when_the_camera_ends():
    """Exit (dashboard), "stop the camera" (voice) or time up: the conversation closes and she shows the sleepy face."""
    app = re.search(r"^diff --git a/main/application.cc .*?(?=^diff --git |\Z)", PATCH, re.M | re.S).group(0)
    plus = "\n".join(ln[1:] for ln in app.splitlines() if ln.startswith("+"))
    sleep = plus[plus.index("void Application::HgSleepAfterCamera()"):]
    assert sleep.index("Pending(now_ms)") < sleep.index("kDeviceStateSpeaking") < sleep.index("CloseAudioChannel()")
    assert 'SleepFace().exchange(false) ? "sleepy" : "neutral"' in plus
    cc = new_file(PATCH, CORE + "hg_cam_stream.cc")
    assert "if (g_streamed) Application::GetInstance().HgSleepAfterCamera();" in cc
    assert 'if (p["end_chat"].value<bool>()) hg_end_chat::Get().Arm(NowMs());' in cc
