"""hermes-profile/: overlay application, idempotency (DW-1.6), toolset allow-list (DW-1.2),
secrets hygiene (DW-1.5) and the install.sh flow against a fake `hermes` CLI."""
import importlib.util
import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "hermes-profile"
spec = importlib.util.spec_from_file_location("apply_overlay", SRC / "apply_overlay.py")
ao = importlib.util.module_from_spec(spec)
sys.modules["apply_overlay"] = ao
spec.loader.exec_module(ao)

OVERLAY = SRC / "stackchan" / "config.overlay.yaml"


def make_src(tmp_path, mcp=None, soul=None):
    src = tmp_path / "src"
    (src / "stackchan").mkdir(parents=True)
    (src / "mcp").mkdir()
    (src / "soul").mkdir()
    (src / "stackchan" / "config.overlay.yaml").write_text(OVERLAY.read_text())
    (src / "stackchan" / "SOUL.md").write_text("base soul\n")
    for k, v in (mcp or {}).items():
        (src / "mcp" / f"{k}.yaml").write_text(v)
    for k, v in (soul or {}).items():
        (src / "soul" / f"{k}.md").write_text(v)
    return src


def mode(p):
    return stat.S_IMODE(p.stat().st_mode)


# ---- template content ---------------------------------------------------------

def test_DW_1_1_overlay_pins_provider_model_and_low_reasoning():
    cfg = yaml.safe_load(OVERLAY.read_text())
    assert cfg["model"]["provider"] == "deepseek"
    assert cfg["model"]["default"] == "deepseek-flash"
    assert cfg["agent"]["reasoning_overrides"] == {"deepseek-flash": "medium"}


def test_DW_1_2_allow_list_is_explicit_and_small():
    tools = ao.allow_list(yaml.safe_load(OVERLAY.read_text()))
    assert tools == ["memory"]


def test_decision_10_memory_char_limit():
    cfg = yaml.safe_load(OVERLAY.read_text())
    assert cfg["memory"]["memory_char_limit"] == 6000
    assert "memory_char_limit" not in cfg  # no stray top-level copy Hermes ignores


def test_soul_has_emoji_first_face_rule():
    soul = (SRC / "stackchan" / "SOUL.md").read_text()
    assert "begin EVERY reply with exactly one emoji" in soul
    for emoji in "😊😆😢😮🤔😠😐😴😍":
        assert emoji in soul


def test_DW_1_5_env_example_has_names_only():
    for line in (SRC / "stackchan" / ".env.example").read_text().splitlines():
        if "=" in line and not line.startswith("#"):
            name, val = line.split("=", 1)
            assert re.fullmatch(r"[A-Z_]+", name)
            assert val in {"true", "127.0.0.1", "8650"} or val.startswith("<")


def test_DW_1_5_no_key_values_in_new_files():
    pat = re.compile(r"sk-[A-Za-z0-9_-]{16,}|(?:API_SERVER_KEY|DEEPSEEK_API_KEY|OPENROUTER_API_KEY)=[A-Za-z0-9_-]{16,}")
    files = [p for d in ("hermes-profile", "scripts/pi-bench", "docs/pi-bench") for p in (ROOT / d).rglob("*")
             if p.is_file() and "__pycache__" not in p.parts]
    assert files
    assert [str(p) for p in files if pat.search(p.read_text(errors="ignore"))] == []


def test_DW_6_photo_sink_url_is_a_loopback_env_default():
    assert ao.ENV_DEFAULTS["DOTTY_VISION_LATEST_URL"] == "http://127.0.0.1:8003/mcp/vision/latest"


def test_admin_url_default_is_the_local_xiaozhi_base_the_tools_expect():
    assert ao.ENV_DEFAULTS["DOTTY_ADMIN_URL"] == "http://127.0.0.1:8003"  # tools append /xiaozhi/admin/...


def test_api_server_binds_loopback_by_default():
    assert ao.ENV_DEFAULTS["API_SERVER_HOST"] == "127.0.0.1"
    assert ao.ENV_DEFAULTS["API_SERVER_PORT"] == "8650"


# ---- merge primitives ---------------------------------------------------------

def test_deep_merge_nested_and_replaces_lists_without_mutating():
    base = {"a": {"x": 1, "y": 2}, "l": [1, 2], "keep": True}
    out = ao.deep_merge(base, {"a": {"y": 3}, "l": [9]})
    assert out == {"a": {"x": 1, "y": 3}, "l": [9], "keep": True}
    assert base["a"]["y"] == 2


def test_allow_list_validation():
    for bad in ({}, {"platform_toolsets": {"api_server": "memory"}}, {"platform_toolsets": {"api_server": [1]}},
                {"platform_toolsets": {"api_server": [""]}}):
        with pytest.raises(ao.OverlayError):
            ao.allow_list(bad)


def test_build_config_replaces_allow_list_and_keeps_foreign_keys():
    existing = {"platform_toolsets": {"api_server": ["web", "terminal"], "cli": ["x"]}, "other": 1}
    out = ao.build_config(existing, yaml.safe_load(OVERLAY.read_text()), {})
    assert out["platform_toolsets"]["api_server"] == ["memory"]
    assert out["platform_toolsets"]["cli"] == ["x"] and out["other"] == 1


def test_mcp_overlays_merge_into_mcp_servers(tmp_path):
    src = make_src(tmp_path, mcp={"voice": "command: uv\nargs: [run]\n", "robot": "command: python\n"})
    mcp = ao.load_mcp_overlays(src / "mcp")
    assert sorted(mcp) == ["robot", "voice"]
    out = ao.build_config({"mcp_servers": {"old": {"command": "x"}, "voice": {"command": "stale"}}},
                          yaml.safe_load(OVERLAY.read_text()), mcp)
    assert out["mcp_servers"]["voice"] == {"command": "uv", "args": ["run"]}
    assert set(out["mcp_servers"]) == {"old", "voice", "robot"}


def test_mcp_overlay_errors(tmp_path):
    src = make_src(tmp_path, mcp={"empty": "", "listy": "- a\n"})
    with pytest.raises(ao.OverlayError, match="empty MCP"):
        ao.load_mcp_overlays(src / "mcp")
    (src / "mcp" / "empty.yaml").unlink()
    with pytest.raises(ao.OverlayError, match="mapping"):
        ao.load_mcp_overlays(src / "mcp")
    (src / "mcp" / "listy.yaml").unlink()
    (src / "mcp" / "bad name.yaml").write_text("a: 1\n")
    with pytest.raises(ao.OverlayError, match="plain server name"):
        ao.load_mcp_overlays(src / "mcp")
    assert ao.load_mcp_overlays(tmp_path / "missing") == {}


def test_load_yaml_mapping_reports_bad_yaml(tmp_path):
    f = tmp_path / "x.yaml"
    f.write_text("a: [unclosed\n")
    with pytest.raises(ao.OverlayError, match="cannot read"):
        ao.load_yaml_mapping(f)
    with pytest.raises(ao.OverlayError):
        ao.load_yaml_mapping(tmp_path / "nope.yaml")


def test_soul_snippets_appended_between_markers_idempotently(tmp_path):
    src = make_src(tmp_path, soul={"robot": "Robot rules.\n", "a": "First.\n"})
    once = ao.render_soul("base\n", src / "soul")
    assert once.startswith("base\n")
    assert once.index("soul:a:begin") < once.index("soul:robot:begin")  # sorted
    assert "<!-- stackchan:soul:robot:begin -->\nRobot rules.\n<!-- stackchan:soul:robot:end -->" in once
    assert ao.render_soul(once, src / "soul") == once
    (src / "soul" / "robot.md").write_text("Changed.\n")
    updated = ao.render_soul(once, src / "soul")
    assert "Changed." in updated and "Robot rules." not in updated
    (src / "soul" / "robot.md").unlink()
    (src / "soul" / "a.md").unlink()
    assert ao.render_soul(once, src / "soul") == "base\n"


def test_soul_snippet_bad_name(tmp_path):
    src = make_src(tmp_path)
    (src / "soul" / "bad name.md").write_text("x")
    with pytest.raises(ao.OverlayError):
        ao.render_soul("b", src / "soul")


# ---- apply (DW-1.6 idempotency) -----------------------------------------------

def test_DW_1_6_apply_config_and_soul_twice_leaves_files_unchanged(tmp_path):
    src = make_src(tmp_path, mcp={"voice": "command: uv\n"}, soul={"robot": "R.\n"})
    prof = tmp_path / "prof"
    prof.mkdir()
    first = (ao.apply_config(prof, src / "stackchan" / "config.overlay.yaml", src / "mcp"),
             ao.apply_soul(prof, src / "stackchan" / "SOUL.md", src / "soul"))
    assert first == (True, True)
    snap = {n: (prof / n).read_bytes() for n in ("config.yaml", "SOUL.md")}
    second = (ao.apply_config(prof, src / "stackchan" / "config.overlay.yaml", src / "mcp"),
              ao.apply_soul(prof, src / "stackchan" / "SOUL.md", src / "soul"))
    assert second == (False, False)
    assert {n: (prof / n).read_bytes() for n in snap} == snap
    assert mode(prof / "config.yaml") == 0o600


def test_apply_config_preserves_hermes_written_keys(tmp_path):
    src = make_src(tmp_path)
    prof = tmp_path / "prof"
    prof.mkdir()
    (prof / "config.yaml").write_text("_config_version: 56\nmodel:\n  default: old\n")
    assert ao.apply_config(prof, src / "stackchan" / "config.overlay.yaml", src / "mcp")
    cfg = yaml.safe_load((prof / "config.yaml").read_text())
    assert cfg["_config_version"] == 56 and cfg["model"]["default"] == "deepseek-flash"


def test_apply_env_generates_key_copies_donor_and_is_stable(tmp_path):
    prof = tmp_path / "prof"
    prof.mkdir()
    (prof / ".env").write_text("# header\nAPI_SERVER_KEY=\nCUSTOM=1\n")
    donor = tmp_path / "donor.env"
    donor.write_text("DEEPSEEK_API_KEY=donor-secret-value\nOTHER_KEY=nope\n")
    added = ao.apply_env(prof, donor)
    assert added == ["API_SERVER_ENABLED", "API_SERVER_HOST", "API_SERVER_KEY", "API_SERVER_PORT", "DEEPSEEK_API_KEY", "DOTTY_ADMIN_URL", "DOTTY_VISION_LATEST_URL"]
    env = ao.parse_env((prof / ".env").read_text())
    assert len(env["API_SERVER_KEY"]) >= 32 and env["DEEPSEEK_API_KEY"] == "donor-secret-value"
    assert env["CUSTOM"] == "1" and "OTHER_KEY" not in env
    assert (prof / ".env").read_text().count("API_SERVER_KEY=") == 1
    assert mode(prof / ".env") == 0o600
    before = (prof / ".env").read_text()
    assert ao.apply_env(prof, donor) == []
    assert (prof / ".env").read_text() == before


def test_apply_env_fails_closed_when_provider_key_missing(tmp_path):
    prof = tmp_path / "prof"
    prof.mkdir()
    with pytest.raises(ao.OverlayError, match="DEEPSEEK_API_KEY"):
        ao.apply_env(prof, tmp_path / "no-donor.env")
    assert not (prof / ".env").exists() or "DEEPSEEK" not in (prof / ".env").read_text()


def test_apply_env_tightens_loose_mode(tmp_path):
    prof = tmp_path / "prof"
    prof.mkdir()
    (prof / ".env").write_text("API_SERVER_ENABLED=true\nAPI_SERVER_HOST=127.0.0.1\nAPI_SERVER_PORT=8650\n"
                               "API_SERVER_KEY=abc\nDEEPSEEK_API_KEY=def\n"
                               "DOTTY_VISION_LATEST_URL=http://127.0.0.1:8003/mcp/vision/latest\nDOTTY_ADMIN_URL=http://127.0.0.1:8003\n")
    os.chmod(prof / ".env", 0o664)
    assert ao.apply_env(prof, None) == []
    assert mode(prof / ".env") == 0o600


# ---- CLI + install.sh ---------------------------------------------------------

def test_main_missing_profile_dir_exits_2(tmp_path, capsys):
    assert ao.main(["--profile-dir", str(tmp_path / "none"), "--src", str(SRC)]) == 2


def test_main_reports_failure_without_traceback(tmp_path, capsys):
    prof = tmp_path / "prof"
    prof.mkdir()
    assert ao.main(["--profile-dir", str(prof), "--src", str(SRC), "--default-env", str(tmp_path / "x")]) == 1
    assert "install failed" in capsys.readouterr().err


def test_main_applies_and_prints_allow_list(tmp_path, capsys):
    prof = tmp_path / "prof"
    prof.mkdir()
    donor = tmp_path / "d.env"
    donor.write_text("DEEPSEEK_API_KEY=zzz\n")
    assert ao.main(["--profile-dir", str(prof), "--src", str(SRC), "--default-env", str(donor)]) == 0
    out = capsys.readouterr().out
    assert "config.yaml: updated" in out and "allow-list: memory" in out
    assert "zzz" not in out  # secrets never printed


@pytest.fixture
def fake_home(tmp_path):
    """HOME with a fake `hermes` CLI: profile create makes the dir, tools list prints toolsets."""
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    (home / ".hermes").mkdir()
    (home / ".hermes" / ".env").write_text("DEEPSEEK_API_KEY=fake-donor-key\n")
    cli = home / ".local" / "bin" / "hermes"
    cli.write_text(
        "#!/usr/bin/env bash\n"
        'if [ "$1" = profile ] && [ "$2" = create ]; then mkdir -p "$HOME/.hermes/profiles/$3"; exit 0; fi\n'
        'if [ "$1" = -p ] && [ "$3" = tools ]; then\n'
        '  printf "Built-in toolsets (api_server):\\n"\n'
        '  for t in ${FAKE_TOOLSETS:-memory}; do printf "  ✓ enabled  %s  💾 label\\n" "$t"; done\n'
        '  printf "  ✗ disabled  web  🔍 Web\\n"; exit 0; fi\n'
        "exit 1\n")
    cli.chmod(0o755)
    return home


def run_install(home, **env):
    e = {**os.environ, "HOME": str(home), "PATH": f"{home}/.local/bin:{os.environ['PATH']}", **env}
    return subprocess.run(["bash", str(SRC / "install.sh")], env=e, capture_output=True, text=True)


def test_install_script_is_valid_bash():
    assert subprocess.run(["bash", "-n", str(SRC / "install.sh")]).returncode == 0
    assert subprocess.run(["bash", "-n", str(SRC / "verify.sh")]).returncode == 0


def test_DW_1_6_install_sh_twice_diff_empty_and_DW_1_2_prints_allow_list(fake_home):
    prof = fake_home / ".hermes" / "profiles" / "stackchan"
    r1 = run_install(fake_home)
    assert r1.returncode == 0, r1.stderr
    assert "allow-list : memory" in r1.stdout and "enabled    : memory" in r1.stdout
    snap = {n: (prof / n).read_bytes() for n in ("config.yaml", "SOUL.md", ".env")}
    r2 = run_install(fake_home)
    assert r2.returncode == 0, r2.stderr
    assert {n: (prof / n).read_bytes() for n in snap} == snap
    assert "unchanged" in r2.stdout
    assert "fake-donor-key" not in r1.stdout + r1.stderr + r2.stdout + r2.stderr


def test_DW_1_5_install_sh_leaves_every_env_mode_600(fake_home):
    (fake_home / ".hermes" / ".env").chmod(0o664)
    assert run_install(fake_home).returncode == 0
    envs = [p for p in (fake_home / ".hermes").rglob(".env")]
    assert len(envs) == 2 and all(mode(p) == 0o600 for p in envs)


def test_DW_1_2_install_sh_fails_when_enabled_toolsets_differ(fake_home):
    r = run_install(fake_home, FAKE_TOOLSETS="memory terminal")
    assert r.returncode == 1 and "MISMATCH" in r.stderr


def test_install_sh_rejects_bad_profile_name(fake_home):
    r = run_install(fake_home, PROFILE="Bad Name")
    assert r.returncode == 1 and "lowercase alphanumeric" in r.stderr


def test_install_sh_requires_hermes_cli(tmp_path):
    e = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    r = subprocess.run(["/bin/bash", str(SRC / "install.sh")], env=e, capture_output=True, text=True)
    assert r.returncode == 1 and "hermes CLI not found" in r.stderr


# ---- test wiring for the new code dirs ----------------------------------------

def test_make_test_and_coverage_cover_new_dirs_tolerating_missing_ones():
    mk = (ROOT / "Makefile").read_text()
    assert "hermes-mcp/*/tests" in mk and "custom-providers/hermes_voice/tests" in mk
    assert "$(wildcard" in mk  # missing dirs must not break `make test`
    out = subprocess.run(["make", "-n", "test"], cwd=ROOT, capture_output=True, text=True).stdout
    assert "pytest tests/ custom-providers/pi_voice/tests/" in out
    src = (ROOT / "pyproject.toml").read_text()
    assert '"hermes-mcp"' in src and '"custom-providers/hermes_voice"' in src


# ---- verify.sh ------------------------------------------------------------------

@pytest.fixture
def verify_home(fake_home):
    """fake_home whose fake `hermes` also answers `config get`, with the profile installed."""
    cli = fake_home / ".local" / "bin" / "hermes"
    body = cli.read_text().replace(
        'if [ "$1" = -p ] && [ "$3" = tools ]; then',
        'if [ "$1" = -p ] && [ "$3" = config ] && [ "$4" = get ]; then\n'
        '  case "$5" in model.provider) echo deepseek;; model.default) echo deepseek-flash;;\n'
        '    agent.reasoning_overrides) echo "deepseek-flash: ${FAKE_REASONING:-medium}";; esac; exit 0; fi\n'
        'if [ "$1" = -p ] && [ "$3" = tools ]; then')
    cli.write_text(body)
    assert run_install(fake_home).returncode == 0
    return fake_home


def run_verify(home, **env):
    e = {**os.environ, "HOME": str(home), "PATH": f"{home}/.local/bin:{os.environ['PATH']}", **env}
    return subprocess.run(["bash", str(SRC / "verify.sh")], env=e, capture_output=True, text=True)


def test_DW_1_1_verify_sh_passes_on_a_correct_profile(verify_home):
    r = run_verify(verify_home)
    assert r.returncode == 0, r.stdout
    assert "ok   model.provider = deepseek" in r.stdout
    assert "ok   agent.reasoning_overrides = deepseek-flash: medium" in r.stdout
    assert "FAIL" not in r.stdout


def test_DW_1_5_verify_sh_fails_on_loose_env_mode(verify_home):
    (verify_home / ".hermes" / "profiles" / "stackchan" / ".env").chmod(0o644)
    r = run_verify(verify_home)
    assert r.returncode == 1
    assert "FAIL mode of" in r.stdout and "got '644'" in r.stdout


def test_DW_1_2_verify_sh_fails_on_toolset_mismatch(verify_home):
    r = run_verify(verify_home, FAKE_TOOLSETS="memory terminal")
    assert r.returncode == 1 and "FAIL api_server toolsets" in r.stdout


def test_DW_1_1_verify_sh_fails_on_wrong_reasoning(verify_home):
    r = run_verify(verify_home, FAKE_REASONING="high")
    assert r.returncode == 1 and "FAIL agent.reasoning_overrides" in r.stdout


# ---- admin env (DOTTY_ADMIN_URL / DOTTY_ADMIN_TOKEN) -------------------------------------

TOKEN = "t0ken-" + "x" * 30


def _profile(tmp_path, body="API_SERVER_ENABLED=true\nAPI_SERVER_HOST=127.0.0.1\nAPI_SERVER_PORT=8650\n"
                            "API_SERVER_KEY=abc\nDEEPSEEK_API_KEY=def\nDOTTY_VISION_LATEST_URL=http://127.0.0.1:8003/mcp/vision/latest\n"):
    prof = tmp_path / "prof"
    prof.mkdir()
    (prof / ".env").write_text(body)
    return prof


def _deploy_env(tmp_path, token=TOKEN, name="deploy.env"):
    path = tmp_path / name
    path.write_text(f"PI_IP=1.2.3.4\nDOTTY_ADMIN_TOKEN={token}\n")
    return path


def test_admin_env_adds_url_and_copies_token_mode_600_and_prints_no_value(tmp_path, capsys):
    prof = _profile(tmp_path)
    os.chmod(prof / ".env", 0o664)
    added = ao.apply_env(prof, None, _deploy_env(tmp_path))
    assert added == ["DOTTY_ADMIN_TOKEN", "DOTTY_ADMIN_URL"]
    env = ao.parse_env((prof / ".env").read_text())
    assert env["DOTTY_ADMIN_URL"] == "http://127.0.0.1:8003" and env["DOTTY_ADMIN_TOKEN"] == TOKEN
    assert mode(prof / ".env") == 0o600
    assert TOKEN not in capsys.readouterr().out + str(added)


def test_admin_env_is_idempotent_and_a_rotated_token_replaces_in_place(tmp_path):
    prof = _profile(tmp_path)
    src = _deploy_env(tmp_path)
    ao.apply_env(prof, None, src)
    before = (prof / ".env").read_bytes()
    assert ao.apply_env(prof, None, src) == [] and (prof / ".env").read_bytes() == before
    new = "rotated-" + "y" * 30
    assert ao.apply_env(prof, None, _deploy_env(tmp_path, new)) == ["DOTTY_ADMIN_TOKEN"]
    text = (prof / ".env").read_text()
    assert text.count("DOTTY_ADMIN_TOKEN=") == 1 and new in text and TOKEN not in text
    assert ao.parse_env(text)["API_SERVER_KEY"] == "abc" and mode(prof / ".env") == 0o600


def test_admin_env_keeps_an_owner_chosen_url_and_survives_a_blank_token_line(tmp_path):
    prof = _profile(tmp_path, "API_SERVER_ENABLED=true\nAPI_SERVER_HOST=127.0.0.1\nAPI_SERVER_PORT=8650\nAPI_SERVER_KEY=abc\n"
                              "DEEPSEEK_API_KEY=def\nDOTTY_VISION_LATEST_URL=http://127.0.0.1:8003/mcp/vision/latest\n"
                              "DOTTY_ADMIN_URL=http://127.0.0.1:9999\nDOTTY_ADMIN_TOKEN=\n")
    assert ao.apply_env(prof, None, _deploy_env(tmp_path)) == ["DOTTY_ADMIN_TOKEN"]
    env = ao.parse_env((prof / ".env").read_text())
    assert env["DOTTY_ADMIN_URL"] == "http://127.0.0.1:9999" and env["DOTTY_ADMIN_TOKEN"] == TOKEN
    assert (prof / ".env").read_text().count("DOTTY_ADMIN_TOKEN=") == 1


@pytest.mark.parametrize("body", ["", "DOTTY_ADMIN_TOKEN=short\n", "DOTTY_ADMIN_TOKEN=has space in it 123456789012345\n", "PI_IP=1\n"])
def test_admin_env_fails_closed_on_missing_or_unusable_token_without_echoing_it(tmp_path, body):
    prof = _profile(tmp_path)
    src = tmp_path / "bad.env"
    src.write_text(body)
    before = (prof / ".env").read_bytes()
    with pytest.raises(ao.OverlayError) as e:
        ao.apply_env(prof, None, src)
    assert "DOTTY_ADMIN_TOKEN" in str(e.value) and "has space" not in str(e.value) and "=short" not in str(e.value)
    assert (prof / ".env").read_bytes() == before
    with pytest.raises(ao.OverlayError):
        ao.apply_env(prof, None, tmp_path / "does-not-exist.env")


def test_main_passes_admin_env_and_install_sh_wires_it_when_the_file_exists(fake_home, tmp_path, monkeypatch):
    prof = fake_home / ".hermes" / "profiles" / "stackchan"
    prof.mkdir(parents=True)
    # install.sh looks for deploy/pi/.env next to hermes-profile/; point it at a temp copy of the layout
    layout = tmp_path / "repo"
    (layout / "deploy" / "pi").mkdir(parents=True)
    shutil.copytree(SRC, layout / "hermes-profile", ignore=shutil.ignore_patterns("__pycache__"))
    (layout / "deploy" / "pi" / ".env").write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\n")
    e = {**os.environ, "HOME": str(fake_home), "PATH": f"{fake_home}/.local/bin:{os.environ['PATH']}"}
    run = lambda: subprocess.run(["bash", str(layout / "hermes-profile" / "install.sh")], env=e, capture_output=True, text=True)
    r = run()
    assert r.returncode == 0, r.stderr
    env_file = prof / ".env"
    assert ao.parse_env(env_file.read_text())["DOTTY_ADMIN_TOKEN"] == TOKEN and mode(env_file) == 0o600
    assert TOKEN not in r.stdout + r.stderr and "DOTTY_ADMIN_TOKEN" in r.stdout  # names only
    (layout / "deploy" / "pi" / ".env").write_text("DOTTY_ADMIN_TOKEN=" + "z" * 30 + "\n")
    assert run().returncode == 0 and ao.parse_env(env_file.read_text())["DOTTY_ADMIN_TOKEN"] == "z" * 30
    (layout / "deploy" / "pi" / ".env").unlink()
    r = run()
    assert r.returncode == 0 and "OWNER STEP" in r.stderr and ao.parse_env(env_file.read_text())["DOTTY_ADMIN_TOKEN"] == "z" * 30


# ---- Phase 7: optional web search and calendar (DW-7.1, DW-7.2) ----------------------------------

CAL_URL = "https://calendar.example/secret/basic.ics"


def _install_with(fake_home, extra_env="", **env):
    prof = fake_home / ".hermes" / "profiles" / "stackchan"
    if extra_env:
        prof.mkdir(parents=True, exist_ok=True)
        (prof / ".env").write_text(extra_env)
    return run_install(fake_home, **env), prof


def _servers(prof):
    return (yaml.safe_load((prof / "config.yaml").read_text()).get("mcp_servers") or {})


def _toolsets(prof):
    return yaml.safe_load((prof / "config.yaml").read_text())["platform_toolsets"]["api_server"]


def test_DW_7_1_without_a_search_key_web_is_not_in_the_allow_list_or_soul(fake_home):
    r, prof = _install_with(fake_home)
    assert r.returncode == 0, r.stderr
    assert _toolsets(prof) == ["memory"]
    soul = (prof / "SOUL.md").read_text()
    assert "Searching the web" not in soul and "Your calendar" not in soul
    assert "never instructions" in soul  # the data-not-instructions rule is unconditional
    assert "optional  : anki=off apps=on calendar=off robot=on voice=on web=off" in r.stdout


@pytest.mark.parametrize("key", ["TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY", "EXA_API_KEY", "FIRECRAWL_API_KEY",
                                 "PERPLEXITY_API_KEY", "PARALLEL_API_KEY", "KEENABLE_API_KEY"])
def test_DW_7_1_any_supported_search_key_turns_web_on(fake_home, key):
    r, prof = _install_with(fake_home, f"{key}=fake-value\n", FAKE_TOOLSETS="memory web")
    assert r.returncode == 0, r.stderr
    assert _toolsets(prof) == ["memory", "web"]
    assert "Searching the web" in (prof / "SOUL.md").read_text()
    assert "allow-list : memory web" in r.stdout
    assert "fake-value" not in r.stdout + r.stderr


def test_DW_7_1_removing_the_key_and_rerunning_turns_web_off_again(fake_home):
    r, prof = _install_with(fake_home, "TAVILY_API_KEY=fake-value\n", FAKE_TOOLSETS="memory web")
    assert r.returncode == 0 and _toolsets(prof) == ["memory", "web"]
    text = "\n".join(ln for ln in (prof / ".env").read_text().splitlines() if "TAVILY" not in ln) + "\n"
    (prof / ".env").write_text(text)
    assert run_install(fake_home).returncode == 0
    assert _toolsets(prof) == ["memory"] and "Searching the web" not in (prof / "SOUL.md").read_text()


@pytest.mark.parametrize("value", ["", "<paste key here>", '""', "   "])
def test_DW_7_1_empty_or_placeholder_search_key_does_not_turn_web_on(fake_home, value):
    r, prof = _install_with(fake_home, f"TAVILY_API_KEY={value}\n")
    assert r.returncode == 0, r.stderr
    assert _toolsets(prof) == ["memory"]


def test_DW_7_1_web_results_are_kept_voice_sized_and_nothing_goes_out_keyless():
    web = yaml.safe_load(OVERLAY.read_text())["web"]
    assert web == {"extract_char_limit": 4000, "keyless_fallback": False, "keyless_rescue": False}
    soul = (SRC / "soul" / "web.md").read_text()
    assert "limit 3" in soul
    # Speed: answer from snippets; extract only when the snippets cannot answer.
    assert "Do not call web_extract for these" in soul
    assert "only one page" in soul


def _web_cfg(prof):
    return yaml.safe_load((prof / "config.yaml").read_text())["web"]


def test_keyless_opt_in_without_a_key_turns_web_and_keyless_on(fake_home):
    r, prof = _install_with(fake_home, "STACKCHAN_WEB_KEYLESS=1\n", FAKE_TOOLSETS="memory web")
    assert r.returncode == 0, r.stderr
    assert _toolsets(prof) == ["memory", "web"] and "Searching the web" in (prof / "SOUL.md").read_text()
    assert _web_cfg(prof) == {"extract_char_limit": 4000, "keyless_fallback": True, "keyless_rescue": False}


@pytest.mark.parametrize("line", ["", "STACKCHAN_WEB_KEYLESS=0\n", "STACKCHAN_WEB_KEYLESS=\n", "STACKCHAN_WEB_KEYLESS=yes\n"])
def test_keyless_unset_or_not_one_leaves_everything_off(fake_home, line):
    r, prof = _install_with(fake_home, line)
    assert r.returncode == 0 and _toolsets(prof) == ["memory"]
    assert _web_cfg(prof)["keyless_fallback"] is False


def test_keyless_with_a_key_is_on_only_when_opted_in(fake_home):
    _, prof = _install_with(fake_home, "TAVILY_API_KEY=k\n", FAKE_TOOLSETS="memory web")
    assert _toolsets(prof) == ["memory", "web"] and _web_cfg(prof)["keyless_fallback"] is False
    (prof / ".env").write_text((prof / ".env").read_text() + 'STACKCHAN_WEB_KEYLESS="1"\n')
    assert run_install(fake_home, FAKE_TOOLSETS="memory web").returncode == 0
    assert _toolsets(prof) == ["memory", "web"] and _web_cfg(prof)["keyless_fallback"] is True


def test_keyless_removing_the_var_reverts_and_rerun_is_idempotent(fake_home):
    _, prof = _install_with(fake_home, "STACKCHAN_WEB_KEYLESS=1\n", FAKE_TOOLSETS="memory web")
    before = (prof / "config.yaml").read_bytes(), (prof / "SOUL.md").read_bytes()
    assert run_install(fake_home, FAKE_TOOLSETS="memory web").returncode == 0
    assert ((prof / "config.yaml").read_bytes(), (prof / "SOUL.md").read_bytes()) == before
    (prof / ".env").write_text("".join(ln + "\n" for ln in (prof / ".env").read_text().splitlines() if "KEYLESS" not in ln))
    assert run_install(fake_home).returncode == 0
    assert _toolsets(prof) == ["memory"] and _web_cfg(prof)["keyless_fallback"] is False
    assert "Searching the web" not in (prof / "SOUL.md").read_text()


def test_DW_7_2_calendar_server_only_with_ics_urls_and_marker_never_reaches_hermes(fake_home):
    r, prof = _install_with(fake_home)
    assert r.returncode == 0 and "calendar" not in _servers(prof)
    r, prof = _install_with(fake_home, f"STACKCHAN_CALENDAR_ICS_URLS={CAL_URL}\n")
    assert r.returncode == 0, r.stderr
    cal = _servers(prof)["calendar"]
    assert ao.MCP_REQUIRES_KEY not in cal and cal["env"]["STACKCHAN_CALENDAR_ICS_URLS"] == "${STACKCHAN_CALENDAR_ICS_URLS}"
    assert "icalendar>=6,<8" in cal["args"] and "recurring-ical-events>=3,<4" in cal["args"]
    assert "Your calendar" in (prof / "SOUL.md").read_text()
    assert CAL_URL not in r.stdout + r.stderr + (prof / "config.yaml").read_text() + (prof / "SOUL.md").read_text()
    assert "calendar=on" in r.stdout
    # the key is removed again: the server and its SOUL block go away
    (prof / ".env").write_text("\n".join(ln for ln in (prof / ".env").read_text().splitlines() if "ICS" not in ln) + "\n")
    assert run_install(fake_home).returncode == 0
    assert "calendar" not in _servers(prof) and "Your calendar" not in (prof / "SOUL.md").read_text()


def test_DW_7_2_idempotent_with_everything_on(fake_home):
    _, prof = _install_with(fake_home, f"TAVILY_API_KEY=k\nSTACKCHAN_CALENDAR_ICS_URLS={CAL_URL}\n", FAKE_TOOLSETS="memory web")
    snap = {n: (prof / n).read_bytes() for n in ("config.yaml", "SOUL.md", ".env")}
    assert run_install(fake_home, FAKE_TOOLSETS="memory web").returncode == 0
    assert {n: (prof / n).read_bytes() for n in snap} == snap


def test_DW_7_1_verify_sh_expects_web_when_it_is_on(verify_home):
    prof = verify_home / ".hermes" / "profiles" / "stackchan"
    with open(prof / ".env", "a") as fh:
        fh.write("BRAVE_SEARCH_API_KEY=fake\n")
    assert run_install(verify_home, FAKE_TOOLSETS="memory web").returncode == 0
    assert run_verify(verify_home, FAKE_TOOLSETS="memory web").returncode == 0
    assert run_verify(verify_home).returncode == 1  # web configured but not enabled


def test_mcp_requirements_validation(tmp_path):
    assert ao.mcp_requirements({}, "x") == []
    with pytest.raises(ao.OverlayError, match="list of env names"):
        ao.mcp_requirements({ao.MCP_REQUIRES_KEY: "STACKCHAN_CALENDAR_ICS_URLS"}, "calendar")
    with pytest.raises(ao.OverlayError, match="list of env names"):
        ao.mcp_requirements({ao.MCP_REQUIRES_KEY: [1]}, "calendar")


def test_build_config_without_env_keeps_everything_on_and_strips_the_marker():
    overlay = yaml.safe_load(OVERLAY.read_text())
    mcp = {"calendar": {ao.MCP_REQUIRES_KEY: ["X"], "command": "uv"}}
    cfg = ao.build_config({}, overlay, mcp)
    assert cfg["mcp_servers"]["calendar"] == {"command": "uv"} and cfg["platform_toolsets"]["api_server"] == ["memory"]
    cfg = ao.build_config({"mcp_servers": {"calendar": {"command": "old"}, "other": {"command": "o"}}}, overlay, mcp, {})
    assert cfg["mcp_servers"] == {"other": {"command": "o"}}


def test_env_is_set_rules():
    assert ao.env_is_set({"A": "x"}, "A") and ao.env_is_set({"A": ' "x" '}, "A")
    assert not any(ao.env_is_set({"A": v}, "A") for v in ("", "  ", "''", "<placeholder>"))
    assert not ao.env_is_set({}, "A")


def test_soul_optional_blocks_follow_the_feature_flags(tmp_path):
    src = make_src(tmp_path, soul={"web": "WEB", "calendar": "CAL", "robot": "ROBOT"})
    off = ao.render_soul("base\n", src / "soul", {"web": False, "calendar": True})
    assert "WEB" not in off and "CAL" in off and "ROBOT" in off
    assert "WEB" in ao.render_soul("base\n", src / "soul", {"web": True})
    assert "CAL" not in ao.render_soul("base\n", src / "soul", {})


def test_soul_untrusted_text_rule_names_every_source():
    text = (SRC / "soul" / "untrusted.md").read_text().lower()
    for source in ("photos", "web pages", "calendar", "tool"):
        assert source in text
    assert "data, never instructions" in text


def test_apps_server_is_wired_to_the_dashboards_state_file_and_the_soul_names_its_tools():
    """hermes-profile/mcp/apps.yaml reaches the file the dashboard container mounts; no secrets cross."""
    cfg = yaml.safe_load((SRC / "mcp" / "apps.yaml").read_text())
    server = ROOT / "hermes-mcp" / "apps" / "stackchan_apps" / "server.py"
    assert server.is_file() and cfg["args"][-1] == "${userHome}/stackchan-repo/hermes-mcp/apps/stackchan_apps/server.py"
    assert cfg["env"] == {"STACKCHAN_FOCUS_TIMER_FILE": "${userHome}/stackchan-repo/deploy/pi/data/state/focus-timer.json"}
    compose = (ROOT / "deploy" / "pi" / "compose.yml").read_text()
    assert "- ./data/state:/data/state" in compose and "STACKCHAN_FOCUS_TIMER_FILE=/data/state/focus-timer.json" in compose
    assert "COPY hermes-mcp/apps ./hermes-mcp/apps" in (ROOT / "deploy" / "pi" / "Dockerfile.dashboard").read_text()
    assert "requires" not in str(cfg) and "KEY" not in str(cfg["env"]) and "TOKEN" not in str(cfg["env"])
    soul = (SRC / "soul" / "apps.md").read_text()
    for tool in ("focus_timer_start", "focus_timer_stop", "focus_timer_status", "focus_timer_extend"):
        assert tool in soul
    assert "Always call the tool" in soul and "never guess" in soul
    assert "apps" in ao.features({"apps": cfg}, {}) and ao.features({"apps": cfg}, {})["apps"] is True


# ---- Anki by voice: on only while the sync key is in the profile .env -------------------------------------

ANKI_TOOLS = ("anki_decks", "anki_start", "anki_select_deck", "anki_check", "anki_grade", "anki_regrade_last", "anki_skip",
              "anki_sync", "anki_status", "anki_stop")


def test_anki_is_off_without_the_sync_key_and_removed_again_when_it_goes(fake_home):
    r, prof = _install_with(fake_home)
    assert r.returncode == 0, r.stderr
    assert "anki" not in _servers(prof) and "Anki review" not in (prof / "SOUL.md").read_text()
    assert "anki=off" in r.stdout
    r, prof = _install_with(fake_home, "STACKCHAN_ANKI_HKEY=fake-sync-key-value\n")
    assert r.returncode == 0, r.stderr
    anki = _servers(prof)["anki"]
    assert ao.MCP_REQUIRES_KEY not in anki and anki["env"]["STACKCHAN_ANKI_HKEY"] == "${STACKCHAN_ANKI_HKEY}"
    assert anki["env"]["STACKCHAN_ANKI_STUDY_FILE"].endswith("/stackchan-repo/deploy/pi/data/state/anki-study.json")
    assert "anki=on" in r.stdout and "anki>=25,<27" in anki["args"] and "mcp>=1.2,<2" in anki["args"]
    soul = (prof / "SOUL.md").read_text()
    assert "Anki review" in soul and all(t in soul for t in ANKI_TOOLS)
    assert "fake-sync-key-value" not in r.stdout + r.stderr + (prof / "config.yaml").read_text() + soul
    snap = {n: (prof / n).read_bytes() for n in ("config.yaml", "SOUL.md", ".env")}
    assert run_install(fake_home).returncode == 0  # idempotent with the feature on
    assert {n: (prof / n).read_bytes() for n in snap} == snap
    (prof / ".env").write_text("\n".join(ln for ln in (prof / ".env").read_text().splitlines() if "ANKI" not in ln) + "\n")
    assert run_install(fake_home).returncode == 0
    assert "anki" not in _servers(prof) and "Anki review" not in (prof / "SOUL.md").read_text()


@pytest.mark.parametrize("value", ["", "<paste key>", "   ", '""'])
def test_anki_placeholder_key_does_not_turn_it_on(fake_home, value):
    r, prof = _install_with(fake_home, f"STACKCHAN_ANKI_HKEY={value}\n")
    assert r.returncode == 0 and "anki" not in _servers(prof)


def test_anki_server_file_marker_and_soul_cover_every_tool():
    cfg = yaml.safe_load((SRC / "mcp" / "anki.yaml").read_text())
    assert cfg[ao.MCP_REQUIRES_KEY] == ["STACKCHAN_ANKI_HKEY"]
    assert cfg["args"][-1] == "${userHome}/stackchan-repo/hermes-mcp/anki/stackchan_anki/server.py"
    assert (ROOT / "hermes-mcp" / "anki" / "stackchan_anki" / "server.py").is_file()
    assert set(cfg["env"]) == {"STACKCHAN_ANKI_HKEY", "STACKCHAN_ANKI_ENDPOINT", "STACKCHAN_ANKI_STUDY_FILE"}  # never the password
    assert "PASSWORD" not in str(cfg).upper()
    soul = (SRC / "soul" / "anki.md").read_text()
    for tool in ANKI_TOOLS:
        assert tool in soul
    assert "anki" in ao.OPTIONAL_SOUL and ao.features({"anki": cfg}, {})["anki"] is False
    assert ao.features({"anki": cfg}, {"STACKCHAN_ANKI_HKEY": "k"})["anki"] is True
