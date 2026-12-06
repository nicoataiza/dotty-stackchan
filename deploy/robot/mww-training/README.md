# "Hey Jenny" microWakeWord model

> AI-drafted (Claude Opus 5.5); human review pending.

The light wake-word detector for the Nous-Girl robot ("Jenny"): a microWakeWord streaming model that the firmware runs on TensorFlow Lite Micro instead of
MultiNet. The firmware side is `../nous-girl-build/mww-tflm.patch` + `mww-engine.patch` (see `docs/nous-girl-firmware.md`, section 16). MultiNet stays the
default: the light detector runs only when **Settings > Wake words > Light wake word** is on, and the robot falls back to MultiNet if the model does not start.

| File | What |
|---|---|
| `train_hey_jenny.py` | the whole training run, in resumable stages (`samples`, `augdata`, `features`, `train`, `eval`) |
| `eval_hey_jenny.py` | scores the streaming int8 model the way the robot does and picks the cutoff; writes `models/` |
| `models/hey_jenny.tflite` | the model the firmware embeds (`build.sh` installs it through `mww_model_header.py`) |
| `models/hey_jenny.json` | its manifest: cutoff, window, arena, sha256, and the offline scores |
| `models/hey_jenny-eval.txt` | the full cutoff sweep |

## Training data (synthetic only)

- **Positives:** Piper (`en_US-libritts_r-medium`, ~900 voices) saying "hey jenny" in six spellings and punctuations, 24,000 clips, at five speeds and three speaker
  blends.
- **Hard negatives:** 23 phrases that sound close ("hey Kenny", "hey Penny", "Jenny" on its own, "they envy"...), 500 clips each. They weigh double when wrong.
  "Hi Jenny" is left out on purpose: people may well say it to wake her.
- **Background and rooms:** MIT impulse responses, one AudioSet shard and FMA xs, mixed in at -5 to 10 dB SNR with reverb on half the clips.
- **Negatives and the false-wake test:** the microWakeWord negative sets (speech, dinner party, no speech) and the held-out dinner-party ambient audio.

The negative and background sets are licensed for **non-commercial** use, so the model is too: it is published here for personal use only (see `models/NOTICE.md`).

Fine-tuning on the owner's own voice is left for later, only if the robot test shows she misses them (decided 2026-12-06).

## Run it

Needs about 40 GB in the work dir and runs on the CPU (8 cores: about 1 h of data preparation plus the training run).

```bash
W=~/mww-train
git clone https://github.com/OHF-Voice/micro-wake-word $W/micro-wake-word
git clone https://github.com/rhasspy/piper-sample-generator $W/piper-sample-generator
wget -O $W/piper-sample-generator/models/en_US-libritts_r-medium.pt \
  https://github.com/rhasspy/piper-sample-generator/releases/download/v2.0.0/en_US-libritts_r-medium.pt
uv venv --python 3.11 $W/.venv && . $W/.venv/bin/activate
uv pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu
uv pip install 'git+https://github.com/whatsnowplaying/audio-metadata@d4ebb238e6a401bb1a5aaaac60c9e2b3cb30929f' \
  piper-phonemize-cross==1.2.1 piper-tts==1.3.0 'datasets>=3.6,<4' soundfile librosa scipy tqdm tensorboard -e $W/micro-wake-word
# negative sets: huggingface.co/datasets/kahrendt/microwakeword (dinner_party, dinner_party_eval, no_speech, speech), unzipped into $W/negative_datasets
python train_hey_jenny.py --work $W all
```

`datasets` is pinned below 4 because version 4 decodes audio through `torchcodec`, whose PyPI wheel is a CUDA build. AudioSet is read with pyarrow and soundfile
for the same reason.

## How the model is judged

`eval_hey_jenny.py` runs the exact `.tflite` file the firmware embeds over held-out data and applies a Python copy of the firmware's detector
(`tests/test_mww_training.py` proves it fires on exactly the same frames as the C++ one). It sweeps the cutoff and keeps the one with the best recall that stays at
or under **0.5 false wakes per hour** on the dinner-party audio. Offline scores are synthetic voices: the real test is the robot (section 16 of the firmware doc),
where it has to wake at least as reliably as MultiNet before it becomes her default.
