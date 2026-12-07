"""deploy/pi/anki-login.sh with a fake uv: arguments, secrets hygiene and the enable step.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REAL = Path(__file__).resolve().parents[3] / "deploy" / "pi" / "anki-login.sh"


@pytest.fixture()
def rig(tmp_path):
    root = tmp_path / "repo"
    (root / "deploy" / "pi").mkdir(parents=True)
    (root / "hermes-profile").mkdir()
    script = root / "deploy" / "pi" / "anki-login.sh"
    shutil.copy(REAL, script)
    log = tmp_path / "calls.log"
    install = root / "hermes-profile" / "install.sh"
    install.write_text(f'#!/usr/bin/env bash\necho "install PROFILE=$PROFILE HERMES_HOME=$HERMES_HOME" >> {log}\n')
    install.chmod(0o755)
    home = tmp_path / "home"
    (home / ".hermes" / "profiles" / "stackchan").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("bash", "env", "dirname", "ls", "sort", "tail", "mkdir", "cat"):  # a PATH with no real uv on it
        (bin_dir / tool).symlink_to(shutil.which(tool))

    def fake(name, body):
        p = bin_dir / name
        p.write_text("#!/usr/bin/env bash\n" + body)
        p.chmod(0o755)

    fake("uv", f'echo "uv PYTHONPATH=$PYTHONPATH $*" >> {log}\nexit "${{FAKE_UV_EXIT:-0}}"\n')
    fake("systemctl", f'echo "systemctl $*" >> {log}\n')

    def run(*args, **env):
        e = {"PATH": str(bin_dir), "HOME": str(home), **env}
        return subprocess.run(["bash", str(script), *args], env=e, capture_output=True, text=True)

    return run, log, root, home


def test_script_is_valid_bash_and_executable():
    assert subprocess.run(["bash", "-n", str(REAL)]).returncode == 0
    assert os.access(REAL, os.X_OK)


def test_success_runs_the_login_program_then_installs_and_restarts(rig):
    run, log, root, home = rig
    r = run("--endpoint", "http://127.0.0.1:1/")
    assert r.returncode == 0, r.stderr
    lines = log.read_text().splitlines()
    assert lines[0].startswith(f"uv PYTHONPATH={root}/hermes-mcp/anki run --no-project --quiet --python 3.13 --with anki>=25,<27")
    assert f"-m stackchan_anki.login --env-file {home}/.hermes/profiles/stackchan/.env --endpoint http://127.0.0.1:1/" in lines[0]
    assert lines[1] == f"install PROFILE=stackchan HERMES_HOME={home}/.hermes"
    assert lines[2] == "systemctl --user restart hermes-gateway-stackchan"
    assert "Anki is on" in r.stdout


def test_a_failed_login_stops_before_anything_is_enabled(rig):
    run, log, *_ = rig
    r = run(FAKE_UV_EXIT="1")
    assert r.returncode == 1
    assert log.read_text().count("\n") == 1  # only the uv call


def test_no_enable_flag_skips_install_and_restart(rig):
    run, log, *_ = rig
    r = run(ANKI_LOGIN_NO_ENABLE="1")
    assert r.returncode == 0 and "Skipped enabling" in r.stdout
    assert log.read_text().count("\n") == 1


def test_uv_found_under_the_hermes_tools_dir_and_missing_profile_or_uv_fail_cleanly(rig, tmp_path):
    run, log, root, home = rig
    tools = home / ".hermes" / "tools" / "uv-0.13.5-linux-arm64"
    tools.mkdir(parents=True)
    (tools / "uv").write_text(f'#!/usr/bin/env bash\necho "hermes-uv $*" >> {log}\n')
    (tools / "uv").chmod(0o755)
    (tmp_path / "bin" / "uv").unlink()
    assert run(ANKI_LOGIN_NO_ENABLE="1").returncode == 0 and "hermes-uv run" in log.read_text()
    (tools / "uv").unlink()
    r = run()
    assert r.returncode == 1 and "uv not found" in r.stderr
    r = run(PROFILE="Bad Name")
    assert r.returncode == 1 and "lowercase alphanumeric" in r.stderr
    shutil.rmtree(home / ".hermes" / "profiles" / "stackchan")
    (tmp_path / "bin" / "uv").write_text("#!/usr/bin/env bash\n")
    (tmp_path / "bin" / "uv").chmod(0o755)
    r = run()
    assert r.returncode == 1 and "profile stackchan not found" in r.stderr


def test_the_login_module_runs_as_a_program_and_asks_for_credentials(tmp_path):
    """`python -m stackchan_anki.login` (what the script runs) prompts and refuses a blank answer."""
    import sys

    r = subprocess.run([sys.executable, "-m", "stackchan_anki.login", "--env-file", str(tmp_path / ".env")],
                       input="\n\n", capture_output=True, text=True, cwd=REAL.parents[2] / "hermes-mcp" / "anki",
                       env={**os.environ, "PYTHONPATH": str(REAL.parents[2] / "hermes-mcp" / "anki")})
    assert r.returncode == 2 and "both needed" in r.stderr and not (tmp_path / ".env").exists()
