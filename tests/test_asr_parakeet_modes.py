"""ASR_MODE (2026-12-09): SenseVoice, Parakeet, or SenseVoice with Parakeet in the background (shadow).

custom-providers/asr/sensevoice_onnx.py with a fake sherpa_onnx: which model answers in each mode, that the other one
runs only after the answer and logs one ASR-AB line, that a missing model or unknown mode falls back to SenseVoice, that
a failing comparison never reaches the conversation, and the render-time check of ASR_MODE.
AI-drafted (Claude Opus 5.5); human review pending.
"""
import asyncio
import importlib.util
import pathlib
import sys
import types
from contextlib import contextmanager
from unittest.mock import MagicMock

import numpy as np
import pytest
import yaml

ROOT = pathlib.Path(__file__).parent.parent
STUBS = ("sherpa_onnx", "config", "config.logger", "core", "core.providers", "core.providers.asr",
         "core.providers.asr.base", "core.providers.asr.dto", "core.providers.asr.dto.dto")


class FakeRec:
    def __init__(self, name, text):
        self.name, self.text, self.decodes, self.fail = name, text, 0, False

    def create_stream(self):
        return types.SimpleNamespace(accept_waveform=lambda sr, a: None, result=types.SimpleNamespace(text=""))

    def decode_stream(self, stream):
        if self.fail:
            raise RuntimeError("boom")
        self.decodes += 1
        stream.result.text = self.text


@contextmanager
def stubs(made):
    missing = object()
    previous = {n: sys.modules.get(n, missing) for n in STUBS}
    try:
        for n in STUBS:
            sys.modules[n] = types.ModuleType(n)

        class OfflineRecognizer:
            @staticmethod
            def from_sense_voice(**kw):
                made["sv"] = FakeRec("sv", "Oh N.")
                return made["sv"]

            @staticmethod
            def from_transducer(**kw):
                assert kw["model_type"] == "nemo_transducer"
                made["pk"] = FakeRec("pk", "O of n")
                return made["pk"]

        sys.modules["sherpa_onnx"].OfflineRecognizer = OfflineRecognizer
        sys.modules["config.logger"].setup_logging = lambda: MagicMock()
        sys.modules["core.providers.asr.base"].ASRProviderBase = type("ASRProviderBase", (), {"__init__": lambda s: None})
        sys.modules["core.providers.asr.dto.dto"].InterfaceType = types.SimpleNamespace(LOCAL="local")
        yield
    finally:
        for n, m in previous.items():
            if m is missing:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = m


def provider(tmp_path, mode, with_parakeet=True):
    sv = tmp_path / "sv"
    sv.mkdir(exist_ok=True)
    for f in ("model.int8.onnx", "tokens.txt"):
        (sv / f).write_text("x")
    pk = tmp_path / "pk"
    if with_parakeet:
        pk.mkdir(exist_ok=True)
        for f in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
            (pk / f).write_text("x")
    made = {}
    with stubs(made):
        spec = importlib.util.spec_from_file_location("sensevoice_modes_under_test",
                                                      ROOT / "custom-providers/asr/sensevoice_onnx.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        lines = []
        mod.logger = types.SimpleNamespace(bind=lambda **k: types.SimpleNamespace(
            info=lines.append, warning=lines.append, error=lines.append))
        p = mod.ASRProvider({"model_dir": str(sv), "mode": mode, "parakeet_dir": str(pk), "live_captions": False},
                            delete_audio_file=True)
    return p, made, lines, mod


def say(p):
    art = types.SimpleNamespace(pcm_bytes=np.zeros(32000, dtype=np.int16).tobytes(), file_path="f.wav")

    async def go():
        text, _ = await p.speech_to_text([], "s", artifacts=art)
        await asyncio.sleep(0.05)          # let the background comparison finish
        return text["content"]
    return asyncio.run(go())


def ab(lines):
    return [ln for ln in lines if isinstance(ln, str) and ln.startswith("ASR-AB")]


def test_default_is_sensevoice_alone(tmp_path):
    p, made, lines, _ = provider(tmp_path, "sensevoice")
    assert say(p) == "Oh N." and "pk" not in made and not ab(lines)


def test_shadow_answers_with_sensevoice_and_logs_parakeet_after(tmp_path):
    p, made, lines, _ = provider(tmp_path, "shadow")
    assert say(p) == "Oh N."
    [line] = ab(lines)
    assert "DIFF" in line and "answer[sensevoice]='Oh N.'" in line and "parakeet='O of n'" in line


def test_parakeet_mode_answers_with_parakeet(tmp_path):
    p, made, lines, _ = provider(tmp_path, "parakeet")
    assert say(p) == "O of n"
    [line] = ab(lines)
    assert "answer[parakeet]='O of n'" in line and "sensevoice='Oh N.'" in line


@pytest.mark.parametrize("mode,with_pk", [("parakeet", False), ("shadow", False), ("turbo", True)])
def test_missing_model_or_unknown_mode_falls_back_to_sensevoice(tmp_path, mode, with_pk):
    p, made, lines, _ = provider(tmp_path, mode, with_parakeet=with_pk)
    assert p.mode == "sensevoice" and p.parakeet is None and say(p) == "Oh N."


def test_a_failing_comparison_never_reaches_the_conversation(tmp_path):
    p, made, lines, _ = provider(tmp_path, "shadow")
    made["pk"].fail = True
    assert say(p) == "Oh N."
    assert any(isinstance(ln, str) and ln.startswith("ASR-AB skipped") for ln in lines)


def test_ab_line_ignores_case_and_end_punctuation(tmp_path):
    _, _, _, mod = provider(tmp_path, "sensevoice")
    assert mod.ab_line("sensevoice", "Goodbye.", "parakeet", "goodbye", 0.1, 1.0).startswith("ASR-AB same")
    assert mod.ab_line("sensevoice", "And plus N.", "parakeet", "m plus n.", 0.1, 1.0).startswith("ASR-AB DIFF")


def test_render_checks_asr_mode_and_fills_the_template():
    spec = importlib.util.spec_from_file_location("render_config_asr", ROOT / "deploy/pi/render_config.py")
    rc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rc)
    template = (ROOT / "deploy/pi/config.template.yaml").read_text()
    values = {"DOTTY_ADMIN_TOKEN": "t" * 40, "PI_IP": "pi.local", "API_SERVER_KEY": "k" * 20, "TZ_OFFSET": "+10",
              "TZ": "UTC", "LLM_PROVIDER": "HermesVoiceLLM", "DOTTY_KID_MODE": "false"}
    asr = yaml.safe_load(rc.render(template, {**values, "ASR_MODE": "shadow"}))["ASR"]["SenseVoiceOnnx"]
    assert asr["mode"] == "shadow" and asr["parakeet_dir"] == "models/parakeet"
    assert rc.DEFAULTS["ASR_MODE"] == "sensevoice"
    with pytest.raises(rc.ConfigError):
        rc.render(template, {**values, "ASR_MODE": "whisper"})
