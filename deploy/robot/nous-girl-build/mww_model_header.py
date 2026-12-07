#!/usr/bin/env python3
"""Install a microWakeWord model into a firmware tree (build.sh runs this after mww-switch.patch).

    mww_model_header.py <manifest.json> <firmware dir>

Reads the v2 manifest (the "micro" block) and the .tflite it names (next to the manifest), checks both, and writes
  main/audio/wake_words/models/hg_mww_model.tflite      (embedded by main/CMakeLists.txt)
  main/audio/wake_words/models/hg_mww_model_config.h    (HG_MWW_* constants read by afe_audio_engine.cc)
Exits 2 with a reason on anything off, so a bad model fails the build instead of reaching the robot.
AI-drafted (Claude Opus 5.5); human review pending.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sys
from pathlib import Path

MIN_ARENA, MAX_ARENA = 4 * 1024, 256 * 1024   # as hg_mww::kMinArena / kMaxArena
MAX_WINDOW = 32                               # as hg_mww::kMaxWindow
MAX_MODEL_BYTES = 512 * 1024


class BadModel(ValueError):
    pass


def check(manifest: dict, tflite: bytes) -> dict:
    """The validated constants for the header; raises BadModel."""
    if manifest.get("type") != "micro" or manifest.get("version") != 2:
        raise BadModel("not a microWakeWord v2 manifest (type micro, version 2)")
    micro = manifest.get("micro")
    if not isinstance(micro, dict):
        raise BadModel("no micro block")
    cutoff = micro.get("probability_cutoff")
    window = micro.get("sliding_window_size")
    step = micro.get("feature_step_size")
    arena = micro.get("tensor_arena_size")
    if isinstance(cutoff, bool) or not isinstance(cutoff, (int, float)) or not math.isfinite(cutoff) \
            or not 0.0 < cutoff < 1.0:
        raise BadModel(f"probability_cutoff {cutoff!r} not in (0, 1)")
    if isinstance(window, bool) or not isinstance(window, int) or not 1 <= window <= MAX_WINDOW:
        raise BadModel(f"sliding_window_size {window!r} not in 1..{MAX_WINDOW}")
    if step != 10:
        raise BadModel(f"feature_step_size {step!r}: the firmware's front-end runs 10 ms steps only")
    if isinstance(arena, bool) or not isinstance(arena, int) or not MIN_ARENA <= arena <= MAX_ARENA:
        raise BadModel(f"tensor_arena_size {arena!r} not in {MIN_ARENA}..{MAX_ARENA}")
    if not 16 <= len(tflite) <= MAX_MODEL_BYTES or tflite[4:8] != b"TFL3":
        raise BadModel(f"not a TFLite flatbuffer of a sane size ({len(tflite)} bytes)")
    sha = hashlib.sha256(tflite).hexdigest()
    if "sha256" in manifest and manifest["sha256"] != sha:
        raise BadModel(f"sha256 mismatch: manifest {manifest['sha256']}, file {sha}")
    phrase = str(manifest.get("wake_word", ""))
    if not re.fullmatch(r"[A-Za-z0-9 '!?,.-]{1,40}", phrase):
        raise BadModel(f"wake_word {phrase!r}: 1-40 plain characters")
    return {"cutoff": float(cutoff), "window": window, "step": step, "arena": arena, "sha": sha, "phrase": phrase}


def header(v: dict, name: str) -> str:
    return (
        "// hg_mww_model_config.h: written by deploy/robot/nous-girl-build/mww_model_header.py from the model\n"
        f"// manifest; do not edit. Model {name}, sha256 {v['sha']}.\n"
        "#pragma once\n\n"
        f"#define HG_MWW_PHRASE \"{v['phrase']}\"\n"
        f"#define HG_MWW_PROBABILITY_CUTOFF {v['cutoff']:.4f}f\n"
        f"#define HG_MWW_SLIDING_WINDOW {v['window']}\n"
        f"#define HG_MWW_FEATURE_STEP_MS {v['step']}\n"
        f"#define HG_MWW_TENSOR_ARENA {v['arena']}\n"
        f"#define HG_MWW_MODEL_SHA256 \"{v['sha']}\"\n"
    )


def install(manifest_path: Path, fw: Path) -> dict:
    manifest = json.loads(manifest_path.read_text())
    model_name = manifest.get("model")
    if not isinstance(model_name, str) or "/" in model_name or not model_name.endswith(".tflite"):
        raise BadModel(f"model {model_name!r}: a .tflite file name next to the manifest")
    tflite = (manifest_path.parent / model_name).read_bytes()
    v = check(manifest, tflite)
    out = fw / "main" / "audio" / "wake_words" / "models"
    out.mkdir(parents=True, exist_ok=True)
    (out / "hg_mww_model.tflite").write_bytes(tflite)
    (out / "hg_mww_model_config.h").write_text(header(v, model_name))
    return v


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    try:
        v = install(Path(argv[1]), Path(argv[2]))
    except (BadModel, OSError, json.JSONDecodeError) as exc:
        print(f"mww_model_header: {exc}", file=sys.stderr)
        return 2
    print(f"installed wake model \"{v['phrase']}\" sha256 {v['sha'][:16]}... cutoff {v['cutoff']} "
          f"window {v['window']} arena {v['arena']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
