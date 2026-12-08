"""TTS audio-lead build patch. AI-assisted: Claude (Opus 5.5)."""
import asyncio
import importlib.util
import sys
import time
import types
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "patch-audio-lead.py"
spec = importlib.util.spec_from_file_location("patch_audio_lead", SCRIPT)
patch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patch)

RATE_UPSTREAM = (
    "import time\n"
    "TAG = __name__\n"
    "class C:\n"
    "    def f(self, elapsed_ms, output_ms):\n"
    "                while True:\n"
    "                    if elapsed_ms < output_ms:\n"
    "                        return 'wait'\n"
    "                    return 'send'\n"
)
SEND_UPSTREAM = (
    "from core.utils.audioRateController import AudioRateController\n"
    "PRE_BUFFER_COUNT = 5\n"
    "def g(frame_duration_ms):\n"
    "        pre_buffer_playback_time = (PRE_BUFFER_COUNT + 2) * frame_duration_ms / 1000.0\n"
    "        return pre_buffer_playback_time\n"
)


def test_rate_controller_patched_once_and_idempotent():
    once = patch.patch_rate_controller(RATE_UPSTREAM)
    assert "AUDIO_LEAD_MS = 400" in once
    assert "if elapsed_ms + AUDIO_LEAD_MS < output_ms:" in once
    assert "if elapsed_ms < output_ms:" not in once
    assert patch.patch_rate_controller(once) == once


def test_rate_controller_releases_frames_up_to_the_lead_early():
    ns = {}
    exec(patch.patch_rate_controller(RATE_UPSTREAM), ns)
    c = ns["C"]()
    assert c.f(elapsed_ms=0, output_ms=399) == "send"     # inside the lead
    assert c.f(elapsed_ms=0, output_ms=401) == "wait"     # beyond it
    assert c.f(elapsed_ms=1000, output_ms=1400) == "send"  # boundary: due exactly at the lead


def test_send_audio_wait_includes_the_lead():
    once = patch.patch_send_audio(SEND_UPSTREAM)
    assert patch.patch_send_audio(once) == once
    fake = types.ModuleType("core.utils.audioRateController")
    fake.AudioRateController = object
    fake.AUDIO_LEAD_MS = 400
    pkgs = {n: types.ModuleType(n) for n in ("core", "core.utils")}
    saved = {n: sys.modules.get(n) for n in [*pkgs, fake.__name__]}
    sys.modules.update(pkgs)
    sys.modules[fake.__name__] = fake
    try:
        ns = {}
        exec(once, ns)
        assert ns["g"](60) == pytest.approx(7 * 0.06 + 0.4)
    finally:
        for n, m in saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


@pytest.mark.parametrize("fn,source", [
    (patch.patch_rate_controller, ""),
    (patch.patch_rate_controller, RATE_UPSTREAM.replace("TAG = __name__\n", "TAG = __name__\nTAG = __name__\n")),
    (patch.patch_send_audio, ""),
    (patch.patch_send_audio, SEND_UPSTREAM + SEND_UPSTREAM),
])
def test_missing_or_ambiguous_anchor_fails_the_build(fn, source):
    with pytest.raises(ValueError):
        fn(source)


def test_main_rewrites_both_files(tmp_path, capsys):
    rate, send = tmp_path / "audioRateController.py", tmp_path / "sendAudioHandle.py"
    rate.write_text(RATE_UPSTREAM)
    send.write_text(SEND_UPSTREAM)
    patch.main(rate, send)
    assert "elapsed_ms + AUDIO_LEAD_MS" in rate.read_text()
    assert "+ AUDIO_LEAD_MS / 1000.0" in send.read_text()
    patch.main(rate, send)                     # second run is a no-op
    assert capsys.readouterr().out.count("audio lead 400 ms") == 4


def test_main_exits_on_unpatched_upstream_drift(tmp_path):
    rate, send = tmp_path / "a.py", tmp_path / "s.py"
    rate.write_text("nothing here\n")
    send.write_text(SEND_UPSTREAM)
    with pytest.raises(SystemExit):
        patch.main(rate, send)


def test_patched_real_controller_sends_lead_ahead(tmp_path):
    """Run the patched upstream controller (fetched copy, if present) with a fake clock-free check."""
    real = Path(__file__).resolve().parent / "fixtures" / "audioRateController.upstream.py"
    if not real.exists():
        pytest.skip("upstream controller fixture not present")
    src = patch.patch_rate_controller(real.read_text())
    logger_mod = types.ModuleType("config.logger")

    class _L:
        def bind(self, **_):
            return self

        def debug(self, *_):
            pass

        error = debug

    logger_mod.setup_logging = lambda: _L()
    saved = {n: sys.modules.get(n) for n in ("config", "config.logger")}
    sys.modules["config"] = types.ModuleType("config")
    sys.modules["config.logger"] = logger_mod
    try:
        ns = {"__name__": "arc"}
        exec(src, ns)
        ctl = ns["AudioRateController"](60)
        sent = []

        async def run():
            for i in range(10):
                ctl.add_audio(i)

            async def cb(p):
                sent.append((p, time.monotonic()))
            t0 = time.monotonic()
            await ctl.check_queue(cb)
            return t0
        t0 = asyncio.run(run())
        # 400 ms lead / 60 ms frames: the first 7 frames (0..360 ms) go out immediately
        immediate = [p for p, t in sent if t - t0 < 0.03]
        assert immediate == list(range(7))
        assert len(sent) == 10
    finally:
        for n, m in saved.items():
            if m is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m
