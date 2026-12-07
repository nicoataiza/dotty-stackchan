"""Pi dashboard deploy files: compose service, Dockerfile, rendered dashboard.env, install wiring.
AI-drafted (Claude Sonnet 5.5); human review pending."""
import importlib.util
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
PI = ROOT / "deploy" / "pi"
sys.path.insert(0, str(PI))
_spec = importlib.util.spec_from_file_location("render_config_dash", PI / "render_config.py")
rc = importlib.util.module_from_spec(_spec)
sys.modules["render_config_dash"] = rc
_spec.loader.exec_module(rc)

SERVICES = yaml.safe_load((PI / "compose.yml").read_text())["services"]
DASH, XZ = SERVICES["dashboard"], SERVICES["xiaozhi"]


def test_dashboard_is_a_profiled_hardened_uid_1000_container_on_8081():
    assert DASH["profiles"] == ["dashboard"]  # a plain `docker compose up -d` never starts it without a login
    assert DASH["user"] == "1000:1000" and DASH["read_only"] is True and DASH["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in DASH["security_opt"] and DASH["network_mode"] == "host"
    assert DASH["restart"] == "unless-stopped"  # no mem_limit: no memory cgroup on Pi OS
    assert not any("docker.sock" in v for v in DASH["volumes"]) and "privileged" not in DASH
    assert "DOTTY_DASHBOARD_PROFILE=pi" in DASH["environment"]
    assert "DOTTY_DASHBOARD_PASS=${DASHBOARD_PASS:-}" in DASH["environment"]  # soft default: the app refuses to start
    assert "DOTTY_BEHAVIOUR_URL=" in DASH["environment"]


def test_dashboard_mounts_memory_rw_and_the_rest_read_only():
    vols = {v.split(":/data/", 1)[1].split(":")[0]: v for v in DASH["volumes"]}
    assert not vols["hermes-memories"].endswith(":ro") and not vols["state"].endswith(":ro")
    for ro in ("hermes-logs", "health", "avatar"):
        assert vols[ro].endswith(":ro"), ro
    assert any(v.startswith("${HERMES_MEMORY_DIR") for v in DASH["volumes"])


def test_kid_mode_state_and_photo_sink_reach_the_voice_server():
    assert "DOTTY_KID_MODE_STATE=/data/state/kid-mode" in XZ["environment"] and "DOTTY_VISION_SINK=1" in XZ["environment"]
    assert "./data/state:/data/state" in XZ["volumes"]
    sink = "../../custom-providers/xiaozhi-patches/vision_sink.py:/opt/xiaozhi-esp32-server/core/api/vision_sink.py:ro"
    assert sink in XZ["volumes"] and (PI / sink.split(":")[0]).exists()
    assert "DOTTY_KID_MODE_STATE=/data/state/kid-mode" in DASH["environment"]


def test_dockerfile_copies_only_what_the_dashboard_needs_and_runs_as_1000():
    text = (PI / "Dockerfile.dashboard").read_text()
    copies = [ln.split()[1] for ln in text.splitlines() if ln.startswith("COPY")]
    for src in copies:
        assert (ROOT / src).exists(), src
    assert "USER 1000:1000" in text and not any(c.startswith("firmware") for c in copies)
    assert "DOTTY_DASHBOARD_PROFILE=pi" in text
    assert "firmware" in (PI / "Dockerfile.dashboard.dockerignore").read_text()


def test_render_dashboard_env_keeps_the_csrf_secret_between_runs():
    values = {"API_SERVER_KEY": "k" * 20}
    first = rc.render_dashboard_env(values, {})
    parsed = dict(ln.split("=", 1) for ln in first.splitlines())
    assert parsed["API_SERVER_KEY"] == "k" * 20 and len(parsed["DOTTY_CSRF_SECRET"]) >= 32
    assert rc.render_dashboard_env(values, parsed) == first
    assert rc.render_dashboard_env(values, {"DOTTY_CSRF_SECRET": "short"}) != first  # a weak old secret is replaced


def test_render_dashboard_env_refuses_missing_or_unsafe_keys_without_echoing_them():
    with pytest.raises(rc.ConfigError, match="API_SERVER_KEY missing"):
        rc.render_dashboard_env({}, {})
    with pytest.raises(rc.ConfigError) as e:
        rc.render_dashboard_env({"API_SERVER_KEY": "bad\nINJECT=1"}, {})
    assert "INJECT" not in str(e.value)


def test_main_writes_dashboard_env_mode_600(tmp_path, capsys):
    env, hermes = tmp_path / ".env", tmp_path / "h.env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={'t' * 40}\nPI_IP=192.168.1.5\n")
    hermes.write_text("API_SERVER_KEY=supersecretkey123\n")
    out = tmp_path / "data" / "dashboard.env"
    argv = ["--env", str(env), "--hermes-env", str(hermes), "--out", str(tmp_path / "c.yaml"),
            "--voice-env-out", str(tmp_path / "v.env"), "--dashboard-env-out", str(out)]
    assert rc.main(argv) == 0
    first = out.read_text()
    assert stat.S_IMODE(out.stat().st_mode) == 0o600 and "API_SERVER_KEY=supersecretkey123" in first
    assert rc.main(argv) == 0 and out.read_text() == first  # secret persisted
    assert "supersecretkey123" not in capsys.readouterr().out


def test_install_scripts_are_valid_bash_and_start_the_dashboard_only_with_a_login():
    for name in ("install.sh", "pi-health.sh", "install-avatar.sh"):
        assert subprocess.run(["bash", "-n", str(PI / name)]).returncode == 0, name
    text = (PI / "install.sh").read_text()
    assert "--profile dashboard up -d --build dashboard" in text and "DASHBOARD_PASS" in text and "OWNER STEP" in text
    assert "DASHBOARD_PASS=" not in (PI / ".env.example").read_text().replace("# DASHBOARD_PASS=", "")  # no value shipped


def test_install_avatar_copies_to_the_gitignored_data_dir(tmp_path):
    pi = tmp_path / "pi"
    pi.mkdir()
    script = pi / "install-avatar.sh"
    script.write_text((PI / "install-avatar.sh").read_text())
    pic = tmp_path / "me.GIF"
    pic.write_bytes(b"GIF89a")
    assert subprocess.run(["bash", str(script), str(pic)], capture_output=True).returncode == 0
    assert (pi / "data" / "avatar" / "robot.gif").read_bytes() == b"GIF89a"
    bad = subprocess.run(["bash", str(script), str(tmp_path / "x.txt")], capture_output=True, text=True)
    assert bad.returncode == 1 and "use a .gif" in bad.stderr
    missing = subprocess.run(["bash", str(script), str(tmp_path / "nope.png")], capture_output=True, text=True)
    assert missing.returncode == 1 and "not found" in missing.stderr


def test_pi_health_helper_writes_only_valid_words(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "vcgencmd").write_text("#!/bin/sh\necho throttled=0x50005\n")
    (bin_dir / "vcgencmd").chmod(0o755)
    (bin_dir / "sleep").write_text("#!/bin/sh\nexit 1\n")  # ends the loop after one pass (set -e)
    (bin_dir / "sleep").chmod(0o755)
    out = tmp_path / "health"
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin"}
    subprocess.run(["bash", str(PI / "pi-health.sh"), str(out)], env=env, capture_output=True, timeout=20)
    assert (out / "throttled").read_text() == "throttled=0x50005\n"
    (bin_dir / "vcgencmd").write_text("#!/bin/sh\necho 'garbage; rm -rf /'\n")
    (out / "throttled").unlink()
    subprocess.run(["bash", str(PI / "pi-health.sh"), str(out)], env=env, capture_output=True, timeout=20)
    assert not (out / "throttled").exists()
