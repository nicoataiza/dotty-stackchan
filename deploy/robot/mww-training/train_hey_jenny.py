#!/usr/bin/env python3
"""Train the "Hey Jenny" microWakeWord model on synthetic speech, on the CPU, in resumable stages.

    python train_hey_jenny.py --work ~/mww-train all          # every stage, skipping those already done
    python train_hey_jenny.py --work ~/mww-train train eval   # just these stages

Stages (each writes a ``.done-<stage>`` marker in --work and is skipped when it exists; delete it to redo):
  samples   piper-sample-generator: positive "Hey Jenny" clips (several spellings and voices) and hard
            negatives (names and phrases that sound close: "hey Kenny", "hey Penny", "Jenny" alone...)
  augdata   background audio and room impulse responses (MIT RIRs, an AudioSet shard, FMA xs)
  features  augmented spectrogram features (RaggedMmap), the same front-end the robot runs
  train     microwakeword.model_train_eval, the upstream MixedNet recipe, CPU
  eval      eval_hey_jenny.py: recall, false accepts per hour and detection delay of the streaming int8 model,
            with the firmware's own detector (cutoff + sliding window), and picks the cutoff

The work dir needs: micro-wake-word/ and piper-sample-generator/ (git clones, installed in .venv),
piper-sample-generator/models/en_US-libritts_r-medium.pt, and negative_datasets/{speech,dinner_party,
no_speech,dinner_party_eval} (huggingface.co/datasets/kahrendt/microwakeword). The negative and background
datasets are licensed for non-commercial use: this model is for this one robot, not for redistribution.

AI-drafted (Claude Opus 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Spellings piper says differently; all mean the wake phrase. Phonetic variants widen the pronunciation spread.
POSITIVE_TEXTS = ["hey jenny", "hey jenny!", "hey, jenny", "hey jenny?", "hey jennie", "hey, jenny!"]
# Close-sounding phrases that must NOT wake her. "Hi Jenny" is left out on purpose (people may well say it to wake her).
HARD_NEGATIVE_TEXTS = [
    "hey kenny", "hey penny", "hey benny", "hey jimmy", "hey ginny", "hey johnny", "hey jen", "hey jerry",
    "hey genie", "hey jelly", "hey any", "hey many", "jenny", "jenny's here", "a penny", "hey journey",
    "hey jeremy", "hey sydney", "hey, any news", "hey city", "they envy", "hey there", "hey ready",
]
POSITIVES_PER_TEXT = 4000
NEGATIVES_PER_TEXT = 500
SPLITS = (("training", "train", 2, 10), ("validation", "validation", 1, 10), ("testing", "test", 1, 1))


def sh(cmd: list[str], cwd: Path | None = None) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=cwd, check=True)


def stage_samples(work: Path) -> None:
    psg = work / "piper-sample-generator"
    model = psg / "models" / "en_US-libritts_r-medium.pt"
    for kind, texts, count in (("positive", POSITIVE_TEXTS, POSITIVES_PER_TEXT),
                               ("hard_negative", HARD_NEGATIVE_TEXTS, NEGATIVES_PER_TEXT)):
        for i, text in enumerate(texts):
            out = work / "samples" / kind / f"{i:02d}"
            if out.exists() and len(list(out.glob("*.wav"))) >= count:
                continue
            sh([sys.executable, "-m", "piper_sample_generator", text, "--model", str(model),
                "--max-samples", str(count), "--batch-size", "100",
                "--slerp-weights", "0.25", "0.5", "0.75",
                "--length-scales", "0.8", "0.9", "1.0", "1.1", "1.25",
                "--output-dir", str(out)], cwd=psg)


def stage_augdata(work: Path) -> None:
    import datasets
    import numpy as np
    import scipy.io.wavfile
    from tqdm import tqdm

    def save(path: Path, array) -> None:
        scipy.io.wavfile.write(path, 16000, (np.clip(array, -1, 1) * 32767).astype(np.int16))

    rirs = work / "mit_rirs"
    if not rirs.exists():
        rirs.mkdir()
        for row in tqdm(datasets.load_dataset("davidscripka/MIT_environmental_impulse_responses",
                                              split="train", streaming=True), desc="rirs"):
            save(rirs / row["audio"]["path"].split("/")[-1], row["audio"]["array"])

    aset = work / "audioset_16k"
    if not aset.exists():
        # One shard of the balanced AudioSet split (the dataset moved from tar files to parquet in 2025).
        raw = work / "audioset"
        raw.mkdir(exist_ok=True)
        shard = raw / "bal_train_09.parquet"
        sh(["wget", "-q", "-c", "-O", str(shard),
            "https://huggingface.co/datasets/agkphysics/AudioSet/resolve/main/data/bal_train/09.parquet"])
        tmp = work / "audioset_16k.partial"
        tmp.mkdir(exist_ok=True)
        # Read with pyarrow + soundfile: the shard's schema metadata is datasets-4 only (datasets 3 cannot load it,
        # and datasets 4 needs torchcodec, whose wheel is a CUDA build).
        import io

        import librosa
        import pyarrow.parquet as pq
        import soundfile

        pf = pq.ParquetFile(shard)
        i = 0
        for g in tqdm(range(pf.num_row_groups), desc="audioset"):
            for cell in pf.read_row_group(g, columns=["audio"]).column("audio").to_pylist():
                try:
                    data, sr = soundfile.read(io.BytesIO(cell["bytes"]), dtype="float32", always_2d=True)
                    save(tmp / f"audioset_{i:05d}.wav", librosa.resample(data.mean(axis=1), orig_sr=sr, target_sr=16000))
                except Exception as exc:  # a clip that does not decode; skip it
                    print("skip", exc)
                i += 1
        tmp.rename(aset)

    fma = work / "fma_16k"
    if not fma.exists():
        raw = work / "fma"
        raw.mkdir(exist_ok=True)
        sh(["wget", "-q", "-c", "-O", str(raw / "fma_xs.zip"),
            "https://huggingface.co/datasets/mchl914/fma_xsmall/resolve/main/fma_xs.zip"])
        sh(["unzip", "-q", "-o", "fma_xs.zip"], cwd=raw)
        tmp = work / "fma_16k.partial"
        tmp.mkdir(exist_ok=True)
        ds = datasets.Dataset.from_dict({"audio": [str(p) for p in (raw / "fma_small").glob("**/*.mp3")]})
        for row in tqdm(ds.cast_column("audio", datasets.Audio(sampling_rate=16000)), desc="fma"):
            try:
                save(tmp / Path(row["audio"]["path"]).name.replace(".mp3", ".wav"), row["audio"]["array"])
            except Exception as exc:  # a few FMA files do not decode; skip them
                print("skip", exc)
        tmp.rename(fma)


def stage_features(work: Path) -> None:
    from mmap_ninja.ragged import RaggedMmap
    from microwakeword.audio.augmentation import Augmentation
    from microwakeword.audio.clips import Clips
    from microwakeword.audio.spectrograms import SpectrogramGeneration

    augmenter = Augmentation(
        augmentation_duration_s=3.2,
        augmentation_probabilities={
            "SevenBandParametricEQ": 0.1, "TanhDistortion": 0.1, "PitchShift": 0.1, "BandStopFilter": 0.1,
            "AddColorNoise": 0.1, "AddBackgroundNoise": 0.75, "Gain": 1.0, "RIR": 0.5,
        },
        impulse_paths=[str(work / "mit_rirs")],
        background_paths=[str(work / "fma_16k"), str(work / "audioset_16k")],
        background_min_snr_db=-5, background_max_snr_db=10,
        min_jitter_s=0.195, max_jitter_s=0.205,
    )
    for kind in ("positive", "hard_negative"):
        clips = Clips(input_directory=str(work / "samples" / kind), file_pattern="**/*.wav",
                      max_clip_duration_s=None, remove_silence=False, random_split_seed=10, split_count=0.1)
        for split, split_name, repeat, slide in SPLITS:
            out = work / "features" / kind / split / "wakeword_mmap"
            if out.exists():
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            spectrograms = SpectrogramGeneration(clips=clips, augmenter=augmenter, slide_frames=slide, step_ms=10)
            RaggedMmap.from_generator(out_dir=str(out),
                                      sample_generator=spectrograms.spectrogram_generator(split=split_name,
                                                                                          repeat=repeat),
                                      batch_size=100, verbose=True)


def training_config(work: Path, steps: list[int], rates: list[float], run: str) -> Path:
    import yaml

    neg = work / "negative_datasets"
    feats = [
        {"features_dir": str(work / "features" / "positive"), "sampling_weight": 2.0, "penalty_weight": 1.0,
         "truth": True, "truncation_strategy": "truncate_start", "type": "mmap"},
        # the close-sounding phrases weigh more when wrong: they are exactly the false wakes to avoid
        {"features_dir": str(work / "features" / "hard_negative"), "sampling_weight": 3.0, "penalty_weight": 2.0,
         "truth": False, "truncation_strategy": "truncate_start", "type": "mmap"},
        {"features_dir": str(neg / "speech"), "sampling_weight": 10.0, "penalty_weight": 1.0,
         "truth": False, "truncation_strategy": "random", "type": "mmap"},
        {"features_dir": str(neg / "dinner_party"), "sampling_weight": 10.0, "penalty_weight": 1.0,
         "truth": False, "truncation_strategy": "random", "type": "mmap"},
        {"features_dir": str(neg / "no_speech"), "sampling_weight": 5.0, "penalty_weight": 1.0,
         "truth": False, "truncation_strategy": "random", "type": "mmap"},
        {"features_dir": str(neg / "dinner_party_eval"), "sampling_weight": 0.0, "penalty_weight": 1.0,
         "truth": False, "truncation_strategy": "split", "type": "mmap"},
    ]
    config = {
        "window_step_ms": 10,
        "train_dir": str(work / "trained_models" / run),
        "features": feats,
        "training_steps": steps,
        "positive_class_weight": [1] * len(steps),
        "negative_class_weight": [20] * len(steps),
        "learning_rates": rates,
        "batch_size": 128,
        "time_mask_max_size": [0] * len(steps), "time_mask_count": [0] * len(steps),
        "freq_mask_max_size": [0] * len(steps), "freq_mask_count": [0] * len(steps),
        "eval_step_interval": 500,
        "clip_duration_ms": 1500,
        "target_minimization": 0.9,
        "minimization_metric": None,
        "maximization_metric": "average_viable_recall",
    }
    path = work / f"training_parameters-{run}.yaml"
    path.write_text(yaml.dump(config))
    return path


def stage_train(work: Path, steps: list[int], rates: list[float], run: str) -> None:
    cfg = training_config(work, steps, rates, run)
    sh([sys.executable, "-m", "microwakeword.model_train_eval", f"--training_config={cfg}",
        "--train", "1", "--restore_checkpoint", "1",
        "--test_tf_nonstreaming", "0", "--test_tflite_nonstreaming", "0",
        "--test_tflite_nonstreaming_quantized", "0", "--test_tflite_streaming", "0",
        "--test_tflite_streaming_quantized", "1", "--use_weights", "best_weights",
        "mixednet", "--pointwise_filters", "64,64,64,64", "--repeat_in_block", "1, 1, 1, 1",
        "--mixconv_kernel_sizes", "[5], [7,11], [9,15], [23]", "--residual_connection", "0,0,0,0",
        "--first_conv_filters", "32", "--first_conv_kernel_size", "5", "--stride", "3"], cwd=work)


def stage_eval(work: Path, run: str) -> None:
    sh([sys.executable, str(HERE / "eval_hey_jenny.py"), "--work", str(work), "--run", run])


STAGES = ("samples", "augdata", "features", "train", "eval")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--work", type=Path, required=True)
    ap.add_argument("--steps", default="20000,10000", help="steps per training stage (default 20000,10000)")
    ap.add_argument("--rates", default="0.001,0.0002", help="learning rate per stage (default 0.001,0.0002)")
    ap.add_argument("--run", default="hey_jenny", help="name of the run (trained_models/<run>)")
    ap.add_argument("stages", nargs="+", choices=STAGES + ("all",))
    args = ap.parse_args()
    work = args.work.expanduser().resolve()
    os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
    wanted = STAGES if "all" in args.stages else tuple(s for s in STAGES if s in args.stages)
    for stage in wanted:
        marker = work / (f".done-{stage}-{args.run}" if stage in ("train", "eval") else f".done-{stage}")
        if marker.exists() and "all" in args.stages:
            print(f"== {stage}: done already ({marker.name})")
            continue
        print(f"== {stage}", flush=True)
        if stage == "train":
            steps = [int(x) for x in args.steps.split(",")]
            rates = [float(x) for x in args.rates.split(",")]
            if len(steps) != len(rates):
                ap.error("--steps and --rates need the same number of stages")
            stage_train(work, steps, rates, args.run)
        elif stage == "eval":
            stage_eval(work, args.run)
        else:
            globals()[f"stage_{stage}"](work)
        marker.touch()
    return 0


if __name__ == "__main__":
    sys.exit(main())
