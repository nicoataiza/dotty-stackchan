# Plan: microWakeWord "Hey Jenny" for the Nous-Girl firmware
**Created:** 2026-12-06
**Status:** ready
**Complexity:** complex
**Review cadence:** 2
**Check-ins:** quiet
---
## Context
**Problem:** Jenny detects "Hey Jenny" with Espressif MultiNet 7 (`mn7_en`), a general command recogniser: ~11 ms of CPU per 32 ms audio frame (~1/3 core), ~2.9 MB PSRAM, and loading it at boot drops free internal SRAM to ~620 bytes (0 seen once). A dedicated microWakeWord model should do the same job far cheaper.

**Success criteria (owner, 2026-12-06):** the new engine becomes the default only if it is measurably **lighter** (PSRAM, boot internal-SRAM low point, per-frame CPU) **and responds at least as well** (wake rate ≥ MultiNet in the same scripted test, false wakes ≤ ~1 in a few hours, detection latency after the phrase ends no worse, ideally better). Otherwise MultiNet stays default and the results are recorded.

## Constraints
- Firmware changes are new `*.patch` files in `deploy/robot/nous-girl-build/`, applied by `build.sh` to pristine dj7, each with a `--no-<x>-patch` switch; built into a new empty `work-*` dir; `sdkconfig`/`dependencies.lock` may change only via the patch, never during the build.
- ESP-IDF v6.1 at `~/esp/esp-idf-v6.1`, board `m5stack-core-s3`.
- Training on this workstation's CPU (Intel Arc, no NVIDIA), **synthetic samples only**; the owner's own recordings only if Phase 6 shows she misses their voice.
- Fallback: Settings > Wake words chooses microWakeWord or MultiNet (NVS, applies after restart); MultiNet is not loaded when microWakeWord is chosen.
- New engine implements `main/audio/wake_words/wake_word.h`; wake-word audio upload (`EncodeWakeWordData`/`GetWakeWordOpus`) and the `ww_on` master switch keep working.
- Big buffers in PSRAM; internal SRAM must not get worse.
- Licence: write the engine against TensorFlow Lite Micro (Apache-2.0) and the microWakeWord model format (Apache-2.0). Do **not** copy ESPHome's GPLv3 `micro_wake_word` C++ code.
- The robot is flashed only on the owner's explicit go in that session (`flash_firmware.py --update --backup-now`). Serial reads are fine (opening the port resets her).
- Conventions in `docs/code-standards.md` (pure logic headers + host tests under ASan/UBSan, Python patch tests, numbered docs section with hashes, AI attribution).

## Chosen Approach
**TFLite Micro engine (A)** -- `espressif/esp-tflite-micro` runs a microWakeWord streaming int8 model behind `WakeWord`; the exact runtime the model format targets, smallest runtime cost. A spike phase proves it builds on IDF 6.1 before training effort is spent. **Fallback:** ESP-DL runtime (already in firmware) on a non-streaming model.
## Rejected Approaches
- **ESP-DL engine (B):** no streaming ops, must re-scan 1 s windows (more CPU); kept only as the fallback if the spike fails.
- **Gate MultiNet by VAD (C):** saves some CPU but not PSRAM or the boot dip.

---
## Implementation Phases

### Phase 1: TFLite Micro spike
**Skills:** none -- build-system integration verified by a build, no routine design
**Model:** sonnet
**Gate:** Standard
**Depends on:** none | **Unlocks:** Phase 3
**File scope:** `deploy/robot/nous-girl-build/mww-*.patch`, `deploy/robot/nous-girl-build/build.sh`, `tests/test_mww_*.py`

**Goal:** Prove `esp-tflite-micro` (with its signal/micro-frontend ops) compiles and links into the dj7 firmware on IDF 6.1 and measure the cost.

**Scope:**
- IN: a dependency patch (`idf_component.yml` + regenerated `dependencies.lock`), a build in a fresh work dir, flash/RAM numbers from the build size report.
- OUT: any engine code; flashing.

**Edge cases:** component manager needs network; lock regeneration must be deterministic; app partition headroom (≥ 5% free).

**Produces:** `mww-tflm.patch` that `build.sh` applies; measured `xiaozhi.bin` growth and static RAM; a go/no-go for approach A.

**Done when:**
- [ ] DW-1.1: a clean `build.sh` run with the dependency patch builds with no new warnings, and `sdkconfig`/`dependencies.lock` do not change during the build.
- [ ] DW-1.2: the app still fits with ≥ 5% partition free; size delta recorded.

**Difficulty:** MEDIUM
**Uncertainty:** IDF 6.1 vs the component's tested 6.0.

### Phase 2: Train "hey jenny" (synthetic)
**Skills:** code-foundations:cc-quality-practices
**Model:** sonnet
**Gate:** Standard
**Depends on:** none | **Unlocks:** Phase 5
**File scope:** `deploy/robot/mww-training/**`, `tests/test_mww_training*.py`

**Goal:** A reproducible CPU training pipeline (microWakeWord + piper-sample-generator + public negative/background sets) that yields a `hey_jenny` int8 streaming model and an offline evaluation.

**Scope:**
- IN: setup script, sample generation (many synthetic voices; "hey jenny" and "hey jeannie"), adversarial near-phrases, training, export, offline eval on held-out synthetic positives + negatives (false accepts/hour), detection latency.
- OUT: owner recordings (deferred); on-robot tests.

**Edge cases:** big downloads (resume, checksums), long CPU runs (resumable), data kept out of git.

**Produces:** `hey_jenny.tflite` + `hey_jenny.json` (microWakeWord v2 manifest: `probability_cutoff`, `sliding_window_size`, `feature_step_size`, `tensor_arena_size`) + eval report.

**Done when:**
- [ ] DW-2.1: pipeline script reruns end to end from a clean dir (data cached outside the repo).
- [ ] DW-2.2: offline eval reports recall on held-out synthetic positives and false accepts/hour on the negative set at the chosen cutoff; target recall ≥ 90% at ≤ 1 FA/h.
- [ ] DW-2.3: model + manifest committed under `deploy/robot/mww-training/models/` with sha256.

**Difficulty:** HIGH
**Uncertainty:** CPU training time; TF version compatibility.

### Phase 3: MicroWakeWord engine
**Skills:** code-foundations:aposd-designing-deep-modules, code-foundations:cc-defensive-programming
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 1 | **Unlocks:** Phase 4
**File scope:** `deploy/robot/nous-girl-build/mww-engine.patch`, `deploy/robot/nous-girl-build/host-tests/test_hg_mww*.cc`, `tests/test_mww_engine_patch.py`

**Goal:** `MicroWakeWord : WakeWord` that turns 16 kHz mono audio into micro-frontend features, runs the streaming model, and fires `OnWakeWordDetected("Hey Jenny")`, with detection rules in a pure, host-tested header.

**Scope:**
- IN: feature extraction, streaming inference with tensor arena in PSRAM, sliding-window probability + cutoff + refractory period (pure header `hg_mww_logic.h`), manifest parsing/validation, wake-audio cache reuse, per-frame timing log line.
- OUT: settings UI, engine selection (Phase 4).

**Edge cases:** wrong sample rate / stereo input, model/arena allocation failure (engine reports not ready, no crash), malformed manifest, detection storms (refractory), Stop() during Feed().

**Produces:** contract `class MicroWakeWord : public WakeWord` constructed with `(const uint8_t* model, size_t len, const MwwConfig&)`; logs `mww: frame N us, prob P`.

**Done when:**
- [ ] DW-3.1: host tests for `hg_mww_logic.h` (window, cutoff, refractory, manifest validation incl. bad values) pass under ASan/UBSan, extracted from the patch.
- [ ] DW-3.2: patch tests pin file scope, PSRAM arena, no ESPHome code, and that every allocation failure path returns false.
- [ ] DW-3.3: firmware builds with the engine (using the public `okay_nabu` model as stand-in).

**Difficulty:** HIGH
**Uncertainty:** TFLM op coverage for the streaming model on this component version.

### Phase 4: Engine switch and wiring
**Skills:** code-foundations:cc-defensive-programming
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 3 | **Unlocks:** Phase 5
**File scope:** `deploy/robot/nous-girl-build/mww-switch.patch`, `deploy/robot/nous-girl-build/build.sh`, `tests/test_mww_switch_patch.py`

**Goal:** Settings > Wake words gains an engine choice (NVS `hg`/`ww_eng`: 0 MultiNet, 1 microWakeWord) applied at the next boot; the AFE engine builds only the chosen detector.

**Scope:**
- IN: settings row, NVS read with safe default, construction in `afe_audio_engine.cc`, fallback to MultiNet if microWakeWord fails to initialise, `build.sh` `--no-mww-patch` option and apply order.
- OUT: changing the default before Phase 6 data (default stays MultiNet until the owner decides).

**Edge cases:** unknown NVS value → MultiNet; microWakeWord init failure → MultiNet + log; `ww_on` off → neither.

**Produces:** a firmware tree with both engines selectable.

**Done when:**
- [ ] DW-4.1: patch tests cover the setting's default, unknown values and the init-failure fallback; full patch stack applies cleanly to pristine dj7.
- [ ] DW-4.2: `build.sh --no-mww-patch` reproduces the previous app (same source tree as `jenny-camfix-run1`).

**Difficulty:** MEDIUM

### Phase 5: Build the image and document it
**Skills:** code-foundations:code-clarity-and-docs
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 2, Phase 4 | **Unlocks:** Phase 6
**File scope:** `deploy/robot/nous-girl-build/**`, `docs/nous-girl-firmware.md`, `tests/**`

**Goal:** Embed the trained model, build `jenny-mww-run1` from a clean tree, and document it.

**Scope:**
- IN: model embedding, clean build, `collect.sh`, `make check`, docs section 16 (what changed, images + hashes, flash + rollback commands, what to look for in the serial log, the acceptance criteria).
- OUT: flashing.

**Done when:**
- [ ] DW-5.1: clean build, no new warnings, ≥ 5% app partition free; image set + SHA256SUMS hash recorded.
- [ ] DW-5.2: `make check` and all new host/patch tests pass.
- [ ] DW-5.3: docs section 16 written with the flash/rollback commands and the Phase 6 test script.

**Difficulty:** LOW

### Phase 6: On-robot evaluation (owner present)
**Skills:** code-foundations:cc-quality-practices
**Model:** sonnet
**Gate:** Standard
**Depends on:** Phase 5

**Goal:** With the owner's go, flash `jenny-mww-run1`, measure both engines on the robot, and choose the default by the success criteria.

**Scope:**
- IN: flash with backup; per engine: boot SRAM low point, PSRAM, per-frame CPU (serial log), 20 scripted "Hey Jenny" tries at desk distance, detection latency, false-wake soak of a few hours; results in docs; default changed only if criteria met.
- OUT: retraining (a follow-up only if she misses the owner's voice).

**Rollback:** `flash_firmware.py --update` with `jenny-camfix-run1`, or `--restore` the backup taken in the same run.

**Done when:**
- [ ] DW-6.1: a results table (both engines) in docs section 16.
- [ ] DW-6.2: default engine decided against the criteria and recorded.

**Difficulty:** MEDIUM

---
## Test Coverage
**Level:** 100%
## Test Plan
- [ ] Unit (host C++, ASan/UBSan): sliding window average; cutoff below/at/above; refractory blocks a second detection within the window and allows it after; manifest with missing/negative/oversized fields rejected (dirty).
- [ ] Unit (Python patch tests): file scope of each mww patch; arena allocated with `MALLOC_CAP_SPIRAM`; no ESPHome identifiers/licence text; settings default + unknown value → MultiNet (dirty); init failure → MultiNet (dirty); `build.sh` option parsing incl. unknown option (dirty).
- [ ] Unit (training): manifest writer emits the v2 schema; eval computes recall/FA-per-hour correctly on a tiny fixture; corrupted download is detected (dirty).
- [ ] Integration: full patch stack applies to pristine dj7; clean build with/without `--no-mww-patch`.
- [ ] Manual (Phase 6): on-robot measurements and wake tests.

## Assumptions
| Assumption | Confidence | Verify Before Phase | Fallback If Wrong |
|---|---|---|---|
| esp-tflite-micro builds on IDF 6.1 | MED | 1 | Approach B (ESP-DL) |
| microWakeWord trains on CPU in hours | MED | 2 | Fewer samples / smaller model; overnight runs |
| Synthetic-only model works for the owner | MED | 6 | Record owner samples and fine-tune |
| Arena in PSRAM is fast enough (< 10 ms/frame) | HIGH | 3 | Internal RAM arena, measured against the boot dip |

## Decision Log
| Decision | Alternatives Considered | Rationale | Phase |
|---|---|---|---|
| TFLite Micro runtime | ESP-DL, gated MultiNet | Native format, lowest cost | all |
| Synthetic-only training | + owner recordings | Owner: fine-tune only when needed | 2 |
| Settings switch fallback | Reflash only | Owner said "just choose one"; safer | 4 |
| Default stays MultiNet until measured | Switch default at build | Owner criteria: lighter AND responds better | 4, 6 |

---
## Notes
- Owner asleep during Phases 1-5 (2026-12-06); Phase 6 waits for them.
---
## Decided During Build
| # | Phase | Decision or question | Source | Status |
|---|---|---|---|---|
---
## Execution Log
_To be filled during build_
