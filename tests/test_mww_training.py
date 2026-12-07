"""The "Hey Jenny" training side (deploy/robot/mww-training): the offline evaluation must score a model the way the robot
does, so its Python detector is run against the firmware's own C++ detector (hg_mww_logic.h, pulled out of mww-engine.patch)
on the same random probability streams, and both must fire on exactly the same frames. Also checks the committed model, if
there is one, against its manifest. AI-drafted (Claude Opus 5.5); human review pending.
"""
import hashlib
import json
import random
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_focus_timer_firmware_patch import new_file

ROOT = Path(__file__).resolve().parent.parent
TRAIN = ROOT / "deploy" / "robot" / "mww-training"
ENGINE = (ROOT / "deploy" / "robot" / "nous-girl-build" / "mww-engine.patch").read_text(encoding="utf-8")

np = pytest.importorskip("numpy")
sys.path.insert(0, str(TRAIN))
import eval_hey_jenny  # noqa: E402

HARNESS = r"""
#include "hg_mww_logic.h"
#include <cstdio>
int main() {
    float cutoff; int window, refractory, n;
    while (std::scanf("%f %d %d %d", &cutoff, &window, &refractory, &n) == 4) {
        hg_mww::Config c; c.probability_cutoff = cutoff; c.sliding_window_size = window;
        hg_mww::Detector d(c, 0, refractory);
        for (int i = 0; i < n; ++i) { int p; std::scanf("%d", &p); if (d.Push((uint8_t)p)) std::printf("%d ", i); }
        std::printf("\n");
    }
    return 0;
}
"""


def streams(seed: int = 7):
    rng = random.Random(seed)
    for _ in range(300):
        cutoff = rng.choice([0.5, 0.7, 0.85, 0.9, 0.93, 0.97, 0.99])
        window = rng.choice([1, 2, 3, 5, 8])
        n = rng.randint(20, 200)
        # mostly low with bursts near the threshold, where off-by-one errors live
        probs = [rng.choice([rng.randint(0, 80), rng.randint(200, 255), int(cutoff * 255) + rng.randint(-2, 2)]) for _ in range(n)]
        yield cutoff, window, [max(0, min(255, p)) for p in probs]


@pytest.mark.skipif(shutil.which("g++") is None, reason="g++ not installed")
def test_python_detector_fires_exactly_where_the_firmware_does(tmp_path):
    (tmp_path / "hg_mww_logic.h").write_text(new_file(ENGINE, "main/audio/wake_words/hg_mww_logic.h"), encoding="utf-8")
    (tmp_path / "h.cc").write_text(HARNESS, encoding="utf-8")
    exe = tmp_path / "h"
    b = subprocess.run(["g++", "-std=c++17", "-I", str(tmp_path), str(tmp_path / "h.cc"), "-o", str(exe)],
                       capture_output=True, text=True)
    assert b.returncode == 0, b.stderr
    cases = list(streams())
    stdin = "".join(f"{c} {w} {eval_hey_jenny.REFRACTORY} {len(p)} {' '.join(map(str, p))}\n" for c, w, p in cases)
    out = subprocess.run([str(exe)], input=stdin, capture_output=True, text=True, check=True).stdout.splitlines()
    assert len(out) == len(cases)
    fired_somewhere = 0
    for (cutoff, window, probs), line in zip(cases, out):
        d = eval_hey_jenny.Detector(cutoff, window)
        py = [i for i, p in enumerate(probs) if d.push(p)]
        assert py == [int(x) for x in line.split()], (cutoff, window)
        fired_somewhere += bool(py)
    assert 30 < fired_somewhere < len(cases)          # the streams exercise both outcomes


def test_committed_model_matches_its_manifest():
    man_path = TRAIN / "models" / "hey_jenny.json"
    if not man_path.exists():
        pytest.skip("no trained model committed yet")
    man = json.loads(man_path.read_text())
    data = (man_path.parent / man["model"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == man["sha256"]
    sys.path.insert(0, str(ROOT / "deploy" / "robot" / "nous-girl-build"))
    import mww_model_header
    mww_model_header.check(man, data)                   # the same gate build.sh applies
    assert man["offline_eval"]["fa_per_hour"] <= man["offline_eval"]["fa_budget_per_hour"]


def test_log_summary_times_the_engine_load_on_the_log_clock(tmp_path):
    # The "N ms since boot" inside the engine line is another clock than the log tick in brackets; mixing them gave -75 ms.
    sys.path.insert(0, str(ROOT / "deploy" / "robot" / "mww-training"))
    import wake_log_summary

    log = tmp_path / "boot.log"
    log.write_text(
        "13:23:02 I (7174) AfeAudioEngine: Model 0: mn7_en\n"
        "13:23:02 W (7204) AfeAudioEngine: wake engine microWakeWord: internal free=68303 min=39812, "
        "PSRAM free=5090448 min=4881612, 7100 ms since boot\n"
        "13:23:21 I (26000) MicroWakeWord: mww: wake \"Hey Jenny\", frame 4205 us, prob 240/255\n", encoding="utf-8")
    s = wake_log_summary.summarise(log)
    assert (s["engine"], s["engine_load_ms"], s["internal_min"], s["wakes"]) == ("microWakeWord", 30, 39812, ["13:23:21"])
