#!/usr/bin/env python3
"""Offline evaluation of a trained "Hey Jenny" model, scored the way the robot scores it.

Runs the streaming int8 .tflite (the exact file the firmware embeds) over held-out features and applies a Python
mirror of the firmware's detector (hg_mww_logic.h: mean of the last N uint8 outputs > round(cutoff*255)), then:

  recall       on held-out synthetic "Hey Jenny" clips (features/positive/testing), with background noise and
               reverb mixed in
  hard FA      the share of close-sounding phrases ("hey Kenny", "Jenny" alone...) that wake her
  FA/h         false wakes per hour on the dinner-party ambient recordings (negative_datasets/dinner_party_eval)
  delay        median time from the end of "Hey Jenny" to the wake (the clips end ~0.2 s after the word)

It sweeps the cutoff, picks the one that keeps FA/h <= the budget with the best recall, and writes
models/hey_jenny.json (manifest for build.sh) plus a report. AI-drafted (Claude Opus 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import statistics
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
STEP_S = 0.010
JITTER_TAIL_S = 0.2          # the augmenter puts the word end ~0.195-0.205 s before the clip end
WINDOW = 5
REFRACTORY = 33              # inferences, as kRefractoryInferences in the firmware
CUTOFFS = [round(x, 2) for x in np.arange(0.50, 0.995, 0.01)]


class Detector:
    """Mirror of hg_mww::Detector (warm-up 0: each clip starts from a reset model)."""

    def __init__(self, cutoff: float, window: int, refractory: int = REFRACTORY) -> None:
        self.window, self.refractory = window, refractory
        self.threshold_sum = int(np.floor(cutoff * 255.0 + 0.5)) * window   # lround for positive values
        self.reset()

    def reset(self) -> None:
        self.ring, self.hold = [], 0

    def push(self, p: int) -> bool:
        if self.hold > 0:
            self.hold -= 1
            return False
        self.ring.append(p)
        if len(self.ring) > self.window:
            self.ring.pop(0)
        if len(self.ring) == self.window and sum(self.ring) > self.threshold_sum:
            self.ring, self.hold = [], self.refractory
            return True
        return False


class StreamingModel:
    """The streaming int8 model. A fresh interpreter per clip: reset_all_variables() does not clear the streaming
    state (the model keeps it in resource variables), and the robot's clips do not share history either.
    The default XNNPACK delegate is off, so the int8 maths are the reference kernels, as close to TFLM as possible."""

    def __init__(self, path: Path) -> None:
        self.content = Path(path).read_bytes()
        interp = self._fresh()
        self.inp = interp.get_input_details()[0]
        self.out = interp.get_output_details()[0]
        self.stride = int(self.inp["shape"][1])
        self.scale, self.zero = self.inp["quantization"]

    def _fresh(self):
        from ai_edge_litert.interpreter import Interpreter, OpResolverType

        interp = Interpreter(model_content=self.content,
                             experimental_op_resolver_type=OpResolverType.BUILTIN_WITHOUT_DEFAULT_DELEGATES)
        interp.allocate_tensors()
        return interp

    def probabilities(self, spectrogram: np.ndarray) -> np.ndarray:
        """uint8 outputs (0..255) for every complete stride of the spectrogram, from an empty state."""
        interp = self._fresh()
        q = np.clip(np.round(spectrogram.astype(np.float32) / self.scale) + self.zero, -128, 127).astype(np.int8)
        n = (len(q) // self.stride) * self.stride
        outs = np.empty(n // self.stride, dtype=np.int32)
        for k, i in enumerate(range(0, n, self.stride)):
            interp.set_tensor(self.inp["index"], q[i:i + self.stride].reshape(self.inp["shape"]))
            interp.invoke()
            v = int(interp.get_tensor(self.out["index"]).reshape(-1)[0])
            outs[k] = v if self.out["dtype"] == np.uint8 else v + 128
        return outs


def load_mmaps(directory: Path) -> list[np.ndarray]:
    from mmap_ninja.ragged import RaggedMmap

    clips: list[np.ndarray] = []
    for m in sorted(directory.glob("**/*_mmap")):
        for x in RaggedMmap(str(m)):
            x = np.asarray(x)
            # The microWakeWord negative sets store raw front-end values (uint16); the model wants them scaled, exactly
            # as the firmware's QuantizeFeature does (raw * 0.0390625). Our own features are float32, already scaled.
            clips.append(x.astype(np.float32) * 0.0390625 if x.dtype == np.uint16 else x.astype(np.float32))
    return clips


def first_wake(probs: np.ndarray, cutoff: float, window: int) -> int | None:
    d = Detector(cutoff, window)
    for k, p in enumerate(probs):
        if d.push(int(p)):
            return k
    return None


def count_wakes(probs: np.ndarray, cutoff: float, window: int) -> int:
    d = Detector(cutoff, window)
    return sum(d.push(int(p)) for p in probs)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--run", default="hey_jenny", help="the training run (trained_models/<run>)")
    ap.add_argument("--model", type=Path, help="default: the run's streaming int8 model")
    ap.add_argument("--fa-budget", type=float, default=0.5, help="max false wakes per hour (default 0.5)")
    ap.add_argument("--max-positives", type=int, default=3000)
    ap.add_argument("--out", type=Path, default=HERE / "models")
    args = ap.parse_args()
    work = args.work.expanduser().resolve()
    model_path = args.model or (work / "trained_models" / args.run / "tflite_stream_state_internal_quant" /
                                "stream_state_internal_quant.tflite")
    model = StreamingModel(model_path)
    stride_s = model.stride * STEP_S

    positives = load_mmaps(work / "features" / "positive" / "testing")[: args.max_positives]
    hard = load_mmaps(work / "features" / "hard_negative" / "testing")
    ambient = load_mmaps(work / "negative_datasets" / "dinner_party_eval" / "testing_ambient")
    print(f"positives {len(positives)}, hard negatives {len(hard)}, ambient clips {len(ambient)}", flush=True)

    pos_probs = [model.probabilities(c) for c in positives]
    hard_probs = [model.probabilities(c) for c in hard]
    amb_probs = [model.probabilities(c) for c in ambient]
    hours = sum(len(c) for c in ambient) * STEP_S / 3600.0

    rows = []
    for cutoff in CUTOFFS:
        hits = [first_wake(p, cutoff, WINDOW) for p in pos_probs]
        delays = [k * stride_s + stride_s - (len(c) * STEP_S - JITTER_TAIL_S)
                  for k, c in zip(hits, positives) if k is not None]
        rows.append({
            "cutoff": cutoff,
            "recall": sum(h is not None for h in hits) / max(1, len(hits)),
            "hard_fa": sum(first_wake(p, cutoff, WINDOW) is not None for p in hard_probs) / max(1, len(hard_probs)),
            "fa_per_hour": sum(count_wakes(p, cutoff, WINDOW) for p in amb_probs) / hours if hours else float("nan"),
            "delay_median_s": statistics.median(delays) if delays else None,
        })

    viable = [r for r in rows if r["fa_per_hour"] <= args.fa_budget]
    best = max(viable, key=lambda r: (r["recall"], -r["hard_fa"], -r["cutoff"])) if viable else rows[-1]

    args.out.mkdir(parents=True, exist_ok=True)
    tflite_out = args.out / "hey_jenny.tflite"
    if model_path.resolve() != tflite_out.resolve():
        shutil.copyfile(model_path, tflite_out)
    sha = hashlib.sha256(tflite_out.read_bytes()).hexdigest()
    manifest = {
        "type": "micro", "wake_word": "Hey Jenny", "model": "hey_jenny.tflite", "sha256": sha,
        "trained_languages": ["en"], "version": 2,
        "micro": {
            "probability_cutoff": best["cutoff"], "feature_step_size": 10, "sliding_window_size": WINDOW,
            # Same MixedNet shape as the stock v2 models (their manifests say 26080); margin for this TFLM build.
            # The firmware logs the real figure ("arena used N of M") and falls back to MultiNet if it is short.
            "tensor_arena_size": 30000,
        },
        "offline_eval": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in best.items()}
                        | {"ambient_hours": round(hours, 2), "positives": len(positives), "hard_negatives": len(hard),
                           "fa_budget_per_hour": args.fa_budget},
    }
    (args.out / "hey_jenny.json").write_text(json.dumps(manifest, indent=2) + "\n")

    lines = ["cutoff  recall  hard_FA  FA/h   delay_s"]
    for r in rows:
        mark = "  <- chosen" if r is best else ""
        d = f"{r['delay_median_s']:.2f}" if r["delay_median_s"] is not None else "  - "
        lines.append(f"{r['cutoff']:.2f}   {r['recall']:.3f}   {r['hard_fa']:.3f}   {r['fa_per_hour']:5.2f}  {d}{mark}")
    report = "\n".join(lines)
    (args.out / "hey_jenny-eval.txt").write_text(
        f"model {tflite_out.name} sha256 {sha}\nambient {hours:.2f} h, positives {len(positives)}, "
        f"hard negatives {len(hard)}, window {WINDOW}\n\n{report}\n")
    print(report)
    print(f"\nchosen: {json.dumps(manifest['offline_eval'])}")
    if not viable:
        print(f"WARNING: no cutoff meets {args.fa_budget} false wakes per hour", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
