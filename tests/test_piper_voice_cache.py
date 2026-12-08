"""LocalPiper loads its PiperVoice once per process, at server start (hello-delay fix).

Measured on the Pi 5 (2026-12-05): PiperVoice.load takes ~1.2 s and holds the GIL, so loading it on a
worker thread for every connection froze the event loop; the robot's hello waited ~1 s for the
server's reply. These tests load piper_local.py against stubbed xiaozhi/piper modules and count loads.

AI-assisted (Claude Sonnet 5.5).
"""
import importlib.util
import queue
import sys
import threading
import types
from pathlib import Path

import pytest

PROVIDERS = Path(__file__).resolve().parent.parent / "custom-providers" / "piper_local"


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    return m


class _Base:
    def __init__(self, config, delete_audio_file):
        self.tts_text_queue = queue.Queue()


class _Enum:
    FIRST = TEXT = FILE = LAST = SINGLE_STREAM = "x"


class FakeVoice:
    loads = []

    def __init__(self, model_path, config_path):
        self.config = types.SimpleNamespace(sample_rate=22050)

    @classmethod
    def load(cls, model_path, config_path):
        cls.loads.append((model_path, config_path))
        return cls(model_path, config_path)


class FakeEncoder:
    def __init__(self, **kw):
        self.kw = kw


def _load_provider():
    FakeVoice.loads = []
    spec = importlib.util.spec_from_file_location("clause_chunker_c", PROVIDERS / "clause_chunker.py")
    chunker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chunker)
    spec = importlib.util.spec_from_file_location("piper_filler_c", PROVIDERS / "filler.py")
    filler = importlib.util.module_from_spec(spec)
    sys.modules["piper_filler_c"] = filler   # dataclasses look their module up here
    spec.loader.exec_module(filler)
    stubs = {
        "numpy": _mod("numpy"),
        "scipy": _mod("scipy", signal=_mod("scipy.signal")),
        "scipy.signal": _mod("scipy.signal"),
        "piper": _mod("piper"),
        "piper.voice": _mod("piper.voice", PiperVoice=FakeVoice, SynthesisConfig=lambda **kw: kw),
        "config": _mod("config"),
        "config.logger": _mod("config.logger", setup_logging=lambda: types.SimpleNamespace(
            bind=lambda **kw: types.SimpleNamespace(info=lambda *a: None, error=lambda *a: None))),
        "core": _mod("core"), "core.providers": _mod("core.providers"),
        "core.providers.tts": _mod("core.providers.tts"),
        "core.providers.tts.base": _mod("core.providers.tts.base", TTSProviderBase=_Base),
        "core.providers.tts.dto": _mod("core.providers.tts.dto"),
        "core.providers.tts.dto.dto": _mod(
            "core.providers.tts.dto.dto", ContentType=_Enum, InterfaceType=_Enum, SentenceType=_Enum),
        "core.providers.tts.piper_clause_chunker": chunker,
        "core.providers.tts.piper_filler": filler,
        "core.utils": _mod("core.utils", textUtils=object,
                           opus_encoder_utils=_mod("opus", OpusEncoderUtils=FakeEncoder)),
        "core.utils.tts": _mod("core.utils.tts", MarkdownCleaner=object),
    }
    saved = {k: sys.modules.get(k) for k in stubs}
    sys.modules.update(stubs)
    try:
        spec = importlib.util.spec_from_file_location("piper_local_c", PROVIDERS / "piper_local.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    return mod


@pytest.fixture
def files(tmp_path):
    model, cfg = tmp_path / "v.onnx", tmp_path / "v.onnx.json"
    model.write_text("m")
    cfg.write_text("{}")
    return {"model_path": str(model), "config_path": str(cfg)}


def test_load_voice_loads_once_per_model(files):
    mod = _load_provider()
    first = mod.load_voice(files["model_path"], files["config_path"])
    assert mod.load_voice(files["model_path"], files["config_path"]) is first
    assert FakeVoice.loads == [(files["model_path"], files["config_path"])]


def test_load_voice_keeps_separate_voices_per_model(files, tmp_path):
    mod = _load_provider()
    other = tmp_path / "o.onnx"
    other.write_text("m")
    a = mod.load_voice(files["model_path"], files["config_path"])
    b = mod.load_voice(str(other), files["config_path"])
    assert a is not b
    assert len(FakeVoice.loads) == 2


def test_load_voice_is_safe_under_concurrent_first_use(files):
    mod = _load_provider()
    seen = []
    threads = [threading.Thread(target=lambda: seen.append(
        mod.load_voice(files["model_path"], files["config_path"]))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(FakeVoice.loads) == 1
    assert len({id(v) for v in seen}) == 1


def test_connections_share_the_preloaded_voice(files):
    """Server start preloads; each connection's TTSProvider then reuses it without a load."""
    mod = _load_provider()
    mod.preload(files)
    assert len(FakeVoice.loads) == 1
    one = mod.TTSProvider(dict(files), True)
    two = mod.TTSProvider(dict(files), True)
    assert one.voice_obj is two.voice_obj
    assert len(FakeVoice.loads) == 1


def test_preload_skips_missing_files_and_leaves_the_error_to_the_connection(tmp_path):
    mod = _load_provider()
    mod.preload({"model_path": str(tmp_path / "nope.onnx"), "config_path": str(tmp_path / "nope.json")})
    mod.preload({})
    assert FakeVoice.loads == []
    with pytest.raises(ValueError, match="model_path missing"):
        mod.TTSProvider({"model_path": str(tmp_path / "nope.onnx")}, True)
