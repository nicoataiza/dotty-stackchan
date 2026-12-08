"""deploy/pi/: config rendering, compose/unit structure, health + admin-auth probes, tool capture,
and the OpenAICompat bench driver. Covers DW-2.1 (units/health wiring), 2.3 (capture), 2.5 (admin
auth fails closed), 2.6 (memory sampling) and 2.7 (bench driver); on-device runs are in the docs."""
import http.server
import importlib.util
import json
import os
import stat
import sys
import threading
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
PI = ROOT / "deploy" / "pi"
sys.path.insert(0, str(PI))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


rc = load("render_config", PI / "render_config.py")
verify = load("verify", PI / "verify.py")
cap = load("capture_tools", PI / "capture_tools.py")
sys.path.insert(0, str(ROOT / "scripts" / "pi-bench"))
bench = load("bench_openai_compat", PI / "bench_openai_compat.py")

TOKEN = "t" * 40
VALUES = {"DOTTY_ADMIN_TOKEN": TOKEN, "PI_IP": "192.0.2.10", "API_SERVER_KEY": "k" * 20,
          "TZ_OFFSET": "+10", "TZ": "UTC", "LLM_PROVIDER": "HermesVoiceLLM", "DOTTY_KID_MODE": "false"}


def mode(p):
    return stat.S_IMODE(p.stat().st_mode)


# ---- render_config -------------------------------------------------------------------

def test_templates_ship_the_thinking_filler_defaults():
    """Both templates carry the filler block, and it parses to exactly the module's defaults."""
    spec = importlib.util.spec_from_file_location("piper_filler_cfg", ROOT / "custom-providers" / "piper_local" / "filler.py")
    filler = importlib.util.module_from_spec(spec)
    sys.modules["piper_filler_cfg"] = filler
    spec.loader.exec_module(filler)
    rendered = yaml.safe_load(rc.render((PI / "config.template.yaml").read_text(), VALUES))
    root = yaml.safe_load((ROOT / ".config.yaml.template").read_text())
    for cfg in (rendered, root):
        raw = cfg["TTS"]["LocalPiper"]["filler"]
        assert raw == {"enabled": True, "delay_ms": 600, "phrases": list(filler.DEFAULT_PHRASES)}
        parsed = filler.parse_config(raw)
        assert (parsed.enabled, parsed.delay_s, parsed.phrases) == (True, 0.6, filler.DEFAULT_PHRASES)


def test_compose_files_mount_the_filler_helper_next_to_piper_local():
    mount = "custom-providers/piper_local/filler.py:/opt/xiaozhi-esp32-server/core/providers/tts/piper_filler.py:ro"
    for name in ("deploy/pi/compose.yml", "docker-compose.yml.template", "compose.all-in-one.yml"):
        assert mount in (ROOT / name).read_text(), name


def test_render_selects_the_pi_stack_and_fills_placeholders():
    cfg = yaml.safe_load(rc.render((PI / "config.template.yaml").read_text(), VALUES))
    sel = cfg["selected_module"]
    assert (sel["ASR"], sel["LLM"], sel["TTS"], sel["VAD"]) == ("SenseVoiceOnnx", "HermesVoiceLLM", "LocalPiper", "SileroVAD")
    assert cfg["ASR"]["SenseVoiceOnnx"]["num_threads"] == 4
    assert cfg["server"]["websocket"] == "ws://192.0.2.10:8000/xiaozhi/v1/"
    llm = cfg["LLM"]["OpenAICompat"]          # kept as the one-step rollback
    assert llm["url"] == "http://127.0.0.1:8650/v1" and llm["model"] == "hermes-agent"
    assert llm["api_key"] == "k" * 20
    hv = cfg["LLM"]["HermesVoiceLLM"]
    assert hv == {"type": "hermes_voice", "base_url": "http://127.0.0.1:8650/v1", "api_key_env": "API_SERVER_KEY",
                  "timeout_s": 60, "kid_mode_default": "false"}
    assert "k" * 20 not in str(hv)           # the provider reads its key from the environment
    assert "${" not in yaml.safe_dump(cfg)


def test_render_value_cannot_inject_yaml():
    evil = dict(VALUES, API_SERVER_KEY="x\nselected_module: {LLM: Evil}")
    cfg = yaml.safe_load(rc.render((PI / "config.template.yaml").read_text(), evil))
    assert cfg["selected_module"]["LLM"] == "HermesVoiceLLM"
    assert cfg["LLM"]["OpenAICompat"]["api_key"].startswith("x\n")


@pytest.mark.parametrize("key,bad", [
    ("DOTTY_ADMIN_TOKEN", ""), ("DOTTY_ADMIN_TOKEN", "short"), ("DOTTY_ADMIN_TOKEN", "a b " * 10),
    ("DOTTY_ADMIN_TOKEN", " " * 40), ("DOTTY_ADMIN_TOKEN", "\n" * 40), ("DOTTY_ADMIN_TOKEN", "t" * 30 + "\n"),
    ("MODELS_DIR", "<MODELS_DIR>"),
    ("API_SERVER_KEY", ""), ("PI_IP", "bad host!"), ("PI_IP", ""), ("TZ_OFFSET", "ten"), ("TZ_OFFSET", "99"), ("TZ_OFFSET", "10:30"),
])
def test_DW_2_5_render_refuses_missing_or_weak_secrets(key, bad):
    with pytest.raises(rc.ConfigError):
        rc.render("a: 1", dict(VALUES, **{key: bad}))


def test_render_unknown_placeholder_is_an_error():
    with pytest.raises(rc.ConfigError, match="NOPE"):
        rc.render("a: ${NOPE}", VALUES)


def test_substitute_walks_lists_and_keeps_non_strings():
    assert rc.substitute({"a": ["${PI_IP}", 3, None]}, VALUES) == {"a": ["192.0.2.10", 3, None]}


def test_parse_env_file(tmp_path):
    p = tmp_path / ".env"
    p.write_text("# c\n\nA=1\nB='two'\nC=\"three\"\nnoequals\nD=a=b\n")
    assert rc.parse_env_file(p) == {"A": "1", "B": "two", "C": "three", "D": "a=b"}
    assert rc.parse_env_file(tmp_path / "missing") == {}


def test_init_env_generates_token_once_with_mode_600(tmp_path):
    env = tmp_path / ".env"
    assert rc.init_env(env, PI / ".env.example", detect=lambda: "10.0.0.9") is True
    vals = rc.parse_env_file(env)
    assert len(vals["DOTTY_ADMIN_TOKEN"]) >= rc.MIN_TOKEN_LEN and vals["PI_IP"] == "10.0.0.9"
    assert mode(env) == 0o600
    first = env.read_text()
    env.chmod(0o644)
    assert rc.init_env(env, PI / ".env.example", detect=lambda: "x") is False  # never overwrites
    assert env.read_text() == first and mode(env) == 0o600


def test_DW_1_3_default_address_is_short_hostname_dot_local(monkeypatch):
    monkeypatch.setattr(rc.socket, "gethostname", lambda: "stackchan-pi.lan")
    assert rc.default_address() == "stackchan-pi.local" and rc.HOST_RE.match(rc.default_address())


def test_DW_1_3_default_address_plain_hostname(monkeypatch):
    monkeypatch.setattr(rc.socket, "gethostname", lambda: "stackchan-pi")
    assert rc.default_address() == "stackchan-pi.local"


@pytest.mark.parametrize("name", ["my_pi", "", "Pi Zero", "-bad", "bad-", "a" * 64, ".lan"])
def test_DW_1_3_invalid_hostname_falls_back_to_detected_ip(monkeypatch, name):
    monkeypatch.setattr(rc.socket, "gethostname", lambda: name)
    monkeypatch.setattr(rc, "detect_ip", lambda: "192.0.2.7")
    assert rc.default_address() == "192.0.2.7" and rc.HOST_RE.match(rc.default_address())


def test_DW_1_3_63_char_label_is_valid(monkeypatch):
    monkeypatch.setattr(rc.socket, "gethostname", lambda: "a" * 63)
    assert rc.default_address() == "a" * 63 + ".local" and rc.HOST_RE.match(rc.default_address())


def test_DW_1_3_invalid_hostname_and_no_ip_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.setattr(rc.socket, "gethostname", lambda: "my_pi")
    monkeypatch.setattr(rc, "detect_ip", lambda: "")
    with pytest.raises(rc.ConfigError, match="PI_IP"):
        rc.default_address()
    env = tmp_path / ".env"
    assert rc.main(["--env", str(env), "--init-env"]) == 2 and not env.exists()


def test_detect_ip_rejects_loopback_and_errors(monkeypatch):
    class S:
        def __init__(self, *a): pass
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def connect(self, addr): pass
        def getsockname(self): return ("127.0.0.1", 1)
    monkeypatch.setattr(rc.socket, "socket", S)
    assert rc.detect_ip() == ""
    monkeypatch.setattr(S, "connect", lambda self, a: (_ for _ in ()).throw(OSError("unreachable")))
    assert rc.detect_ip() == ""


def test_DW_1_3_init_env_without_an_address_writes_hostname_local(tmp_path, monkeypatch):
    monkeypatch.setattr(rc.socket, "gethostname", lambda: "stackchan-pi")
    env = tmp_path / ".env"
    rc.init_env(env, PI / ".env.example")
    vals = rc.parse_env_file(env)
    assert vals["PI_IP"] == "stackchan-pi.local"
    rc.validate({**VALUES, **vals, "MODELS_DIR": "/m"})


def test_DW_1_3_ip_address_still_validates():
    rc.validate({**VALUES, "PI_IP": "192.0.2.128"})


def test_build_values_falls_back_to_hermes_profile_key(tmp_path):
    env, hermes = tmp_path / ".env", tmp_path / "hermes.env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=1.2.3.4\n")
    hermes.write_text("API_SERVER_KEY=fromhermes\n")
    v = rc.build_values(env, hermes, environ={})
    assert v["API_SERVER_KEY"] == "fromhermes" and v["TZ_OFFSET"] == "auto"
    assert rc.build_values(env, hermes, environ={"PI_IP": "ignored"})["PI_IP"] == "1.2.3.4"
    env2 = tmp_path / "e2"
    env2.write_text("")
    assert rc.build_values(env2, hermes, environ={"DOTTY_ADMIN_TOKEN": "tok", "PI_IP": "9.9.9.9"})["PI_IP"] == "9.9.9.9"


def test_main_renders_mode_600_and_never_prints_secrets(tmp_path, capsys):
    env, hermes, out = tmp_path / ".env", tmp_path / "h.env", tmp_path / "data" / ".config.yaml"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=192.0.2.5\n")
    hermes.write_text("API_SERVER_KEY=supersecretkey123\n")
    argv = ["--env", str(env), "--hermes-env", str(hermes), "--out", str(out)]
    assert rc.main(argv) == 0
    assert mode(out) == 0o600 and "supersecretkey123" in out.read_text()
    shown = capsys.readouterr()
    assert "supersecretkey123" not in shown.out + shown.err and TOKEN not in shown.out + shown.err


def test_main_reports_config_errors_without_secrets(tmp_path, capsys):
    env = tmp_path / ".env"
    env.write_text("DOTTY_ADMIN_TOKEN=short\nPI_IP=1.2.3.4\n")
    assert rc.main(["--env", str(env), "--hermes-env", str(tmp_path / "none"), "--out", str(tmp_path / "o")]) == 2
    assert "DOTTY_ADMIN_TOKEN" in capsys.readouterr().err
    assert not (tmp_path / "o").exists()


def test_main_init_env(tmp_path, capsys):
    assert rc.main(["--init-env", "--env", str(tmp_path / ".env")]) == 0
    assert rc.main(["--init-env", "--env", str(tmp_path / ".env")]) == 0
    out = capsys.readouterr().out
    assert "created" in out and "kept" in out


# ---- compose + unit structure ---------------------------------------------------------

COMPOSE = yaml.safe_load((PI / "compose.yml").read_text())["services"]["xiaozhi"]


def test_DW_2_5_compose_refuses_to_start_without_admin_token():
    token_env = next(e for e in COMPOSE["environment"] if e.startswith("DOTTY_ADMIN_TOKEN="))
    assert token_env == "DOTTY_ADMIN_TOKEN=${DOTTY_ADMIN_TOKEN:?set DOTTY_ADMIN_TOKEN in deploy/pi/.env}"


def test_DW_2_1_compose_restart_health_and_host_network():
    assert COMPOSE["restart"] == "unless-stopped" and COMPOSE["network_mode"] == "host"
    assert "8003/xiaozhi/ota/" in COMPOSE["healthcheck"]["test"][-1]
    assert COMPOSE["healthcheck"]["start_period"]
    assert "no-new-privileges:true" in COMPOSE["security_opt"]


def test_compose_has_no_docker_socket_and_pins_image_via_dockerfile():
    mounts = " ".join(COMPOSE["volumes"])
    assert "docker.sock" not in mounts
    assert "../../custom-providers/pi_voice:/opt/stackchan/pi_voice:ro" in COMPOSE["volumes"]   # voice_intents.py only
    assert "piper_clause_chunker.py" in mounts
    assert "@sha256:3accd82a7d1a6c01c58f32f6199400a11655d607780b80219493123dedbb347e" in (PI / "Dockerfile").read_text()


def test_compose_mount_sources_exist():
    for vol in COMPOSE["volumes"]:
        src = vol.split(":")[0]
        if src.startswith("../../"):
            assert (PI / src).exists(), src


def test_DW_2_1_gateway_service_comes_from_hermes_not_a_repo_unit():
    # The live unit is generated by `hermes gateway install` (Restart=always, supervised env); the repo must not
    # ship a competing copy, and install.sh must never overwrite or restart an installed one.
    assert not (PI / "systemd").exists()
    text = (PI / "install.sh").read_text()
    assert "hermes -p stackchan gateway install --start-on-login --start-now" in text
    assert 'systemctl --user cat "$UNIT"' in text and "leaving it as is" in text
    assert "install -m 644" not in text and "systemctl --user restart" not in text


def test_DW_2_5_compose_marks_admin_auth_required():
    assert "DOTTY_ADMIN_AUTH_REQUIRED=1" in COMPOSE["environment"]


def test_init_env_replaces_models_dir_placeholder(tmp_path):
    env = tmp_path / ".env"
    rc.init_env(env, PI / ".env.example", detect=lambda: "10.0.0.9")
    assert rc.parse_env_file(env)["MODELS_DIR"].endswith("/stackchan-models")
    assert "nic" not in (PI / ".env.example").read_text().split("MODELS_DIR")[1].splitlines()[0]


def test_install_script_is_valid_bash_and_checks_linger():
    import subprocess
    assert subprocess.run(["bash", "-n", str(PI / "install.sh")]).returncode == 0
    text = (PI / "install.sh").read_text()
    assert "enable-linger" in text and "set -euo pipefail" in text


def test_gitignore_covers_rendered_config_and_env():
    ignore = (ROOT / ".gitignore").read_text()
    assert "deploy/pi/data/" in ignore and ".env" in ignore.splitlines()


# ---- verify.py ---------------------------------------------------------------------

class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        ok = self.headers.get("X-Admin-Token") == "good"
        self.send_response(200 if ok else 401)
        self.end_headers()

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/xiaozhi/admin/devices"
    srv.shutdown()


def test_DW_2_5_probe_sees_401_without_or_with_wrong_token(server):
    res = verify.admin_auth_probe(server, "good")
    assert res == {"no_token": 401, "wrong_token": 401, "right_token": 200}


def test_http_status_unreachable_is_zero():
    assert verify.http_status("http://127.0.0.1:1/") == 0


def test_container_health_parses_docker_inspect():
    class R:
        def __init__(self, rc_, out): self.returncode, self.stdout = rc_, out
    assert verify.container_health(run=lambda *a, **k: R(0, "healthy\n")) == "healthy"
    assert verify.container_health(run=lambda *a, **k: R(1, "")) == "missing"


MEMINFO = "MemTotal: 4145152 kB\nMemAvailable: 3145728 kB\nSwapTotal: 2097152 kB\nSwapFree: 2097152 kB\n"


def test_DW_2_6_meminfo_and_sampling_report_peaks():
    assert verify.meminfo_mb(MEMINFO) == {"used": 976.0, "swap_used": 0.0}
    seen = iter([MEMINFO, MEMINFO.replace("3145728", "2097152"), MEMINFO])
    sleeps = []
    out = verify.sample_memory(60, 30, read=lambda: next(seen), sleep=sleeps.append)
    assert out == {"peak_used_mb": 2000.0, "peak_swap_mb": 0.0, "samples": 3} and sleeps == [30, 30]
    assert verify.sample_memory(0, 30, read=lambda: MEMINFO)["samples"] == 1


def _status(table):
    return lambda url, headers=None, timeout=5.0: table[(url, (headers or {}).get("X-Admin-Token"))]


def _good_status(token="tok" * 8):
    return _status({
        (verify.HERMES_HEALTH, None): 200, (verify.OTA_URL, None): 200,
        (verify.ADMIN_URL, None): 401, (verify.ADMIN_URL, "x" * len(token)): 401, (verify.ADMIN_URL, token): 200})


def mem(used, swap=0.0):
    return lambda s, i: {"peak_used_mb": used, "peak_swap_mb": swap, "samples": 1}


def test_run_checks_passes_when_everything_is_healthy():
    ok, rep = verify.run_checks("tok" * 8, status=_good_status(), health=lambda: "healthy", memory=mem(900))
    assert ok and rep["admin_auth"]["no_token"] == 401


@pytest.mark.parametrize("kw", [
    {"health": lambda: "starting"},
    {"memory": mem(3500)},
    {"memory": mem(900, 5)},
])
def test_run_checks_fails_on_unhealthy_container_high_ram_or_swap(kw):
    args = dict(status=_good_status(), health=lambda: "healthy", memory=mem(900))
    args.update(kw)
    assert verify.run_checks("tok" * 8, **args)[0] is False


def test_DW_2_5_run_checks_fails_if_admin_routes_are_open():
    table = {(verify.HERMES_HEALTH, None): 200, (verify.OTA_URL, None): 200}
    open_status = lambda url, headers=None, timeout=5.0: table.get((url, None), 200) if url != verify.ADMIN_URL else 200  # noqa: E731
    ok, rep = verify.run_checks("tok" * 8, status=open_status, health=lambda: "healthy", memory=mem(1))
    assert ok is False and rep["admin_auth"]["no_token"] == 200


def test_run_checks_without_token_fails():
    ok, rep = verify.run_checks("", status=_good_status(), health=lambda: "healthy", memory=mem(1))
    assert ok is False and rep["admin_auth"] == "no token available"


def test_read_token_prefers_env_then_file(tmp_path):
    f = tmp_path / ".env"
    f.write_text("OTHER=1\nDOTTY_ADMIN_TOKEN=\"abc\"\n")
    assert verify.read_token(f, environ={}) == "abc"
    assert verify.read_token(f, environ={"DOTTY_ADMIN_TOKEN": "envtok"}) == "envtok"
    assert verify.read_token(tmp_path / "none", environ={}) == ""


def test_thermal_collects_vcgencmd_and_tolerates_absence():
    class R:
        returncode, stdout = 0, "temp=50.0'C\n"
    assert verify.thermal(run=lambda *a, **k: R())["temp"] == "temp=50.0'C"

    def boom(*a, **k):
        raise FileNotFoundError
    assert verify.thermal(run=boom) == {}


def test_verify_main_prints_report_and_exit_code(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(verify, "run_checks", lambda *a, **k: (False, {"x": 1}))
    monkeypatch.setattr(verify, "thermal", lambda: {})
    assert verify.main(["--env", str(tmp_path / "e")]) == 1
    assert "FAIL" in capsys.readouterr().out
    monkeypatch.setattr(verify, "run_checks", lambda *a, **k: (True, {}))
    assert verify.main(["--env", str(tmp_path / "e")]) == 0


# ---- capture_tools.py ----------------------------------------------------------------

def frame(session, tools, pre="2026 x[core]-INFO-收到mcp消息："):
    return pre + json.dumps({"session_id": session, "type": "mcp",
                             "payload": {"jsonrpc": "2.0", "id": 2, "result": {"tools": tools}}})


T1 = {"name": "self.get_device_status", "description": "d", "inputSchema": {"type": "object", "properties": {}}, "extra": 1}
T2 = {"name": "self.robot.set_head_angles", "description": "h", "inputSchema": {"type": "object"}}


def test_DW_2_3_extract_takes_newest_session_and_trims_fields():
    log = "\n".join([frame("old", [T2]), "noise", "x收到mcp消息：{bad json", frame("new", [T1])])
    tools = cap.extract_tools(cap.parse_frames(log))
    assert tools == [{"name": "self.get_device_status", "description": "d",
                      "inputSchema": {"type": "object", "properties": {}}}]


def test_DW_2_3_extract_merges_pages_of_one_session_sorted_and_deduped():
    log = "\n".join([frame("s", [T2]), frame("s", [T1, T2])])
    assert [t["name"] for t in cap.extract_tools(cap.parse_frames(log))] == [
        "self.get_device_status", "self.robot.set_head_angles"]


def test_DW_2_3_extract_defaults_missing_fields_and_skips_nameless():
    log = frame("s", [{"name": "a"}, {"description": "no name"}, "junk"])
    assert cap.extract_tools(cap.parse_frames(log)) == [
        {"name": "a", "description": "", "inputSchema": {"type": "object", "properties": {}}}]


def test_extract_without_tools_or_with_empty_list_refuses():
    with pytest.raises(cap.CaptureError, match="no tools/list"):
        cap.extract_tools(cap.parse_frames("nothing here\n" + json.dumps([1])))
    with pytest.raises(cap.CaptureError, match="empty"):
        cap.extract_tools(cap.parse_frames(frame("s", [])))


def test_parse_frames_ignores_non_dict_json_and_frames_without_payload():
    log = "收到mcp消息：[1,2]\n收到mcp消息：" + json.dumps({"payload": 3})
    frames = cap.parse_frames(log)
    assert frames == [{"payload": 3}] and cap.tools_of(frames[0]) is None


def test_main_writes_manifest_from_log_file(tmp_path, capsys):
    log, out = tmp_path / "x.log", tmp_path / "tools.json"
    log.write_text(frame("s", [T1]))
    assert cap.main(["--log-file", str(log), "--out", str(out)]) == 0
    assert json.loads(out.read_text())[0]["name"] == "self.get_device_status"
    assert "wrote 1 tools" in capsys.readouterr().out


def test_main_does_not_write_when_no_tools(tmp_path, capsys):
    log, out = tmp_path / "x.log", tmp_path / "tools.json"
    log.write_text("nothing")
    assert cap.main(["--log-file", str(log), "--out", str(out)]) == 2
    assert not out.exists() and "capture_tools:" in capsys.readouterr().err


def test_read_log_from_stdin_and_docker(monkeypatch):
    class A:
        log_file, stdin, container = None, True, "c"
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("hello"))
    assert cap.read_log(A()) == "hello"

    class R:
        def __init__(self, rc_): self.returncode, self.stdout, self.stderr = rc_, "out", "err"
    A.stdin = False
    assert cap.read_log(A(), run=lambda *a, **k: R(0)) == "outerr"
    with pytest.raises(cap.CaptureError):
        cap.read_log(A(), run=lambda *a, **k: R(1))


def test_probe_admin_posts_token_header_and_body():
    seen = {}

    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, *a): return b'{"ok": true, "tool": "self.get_device_status", "request_id": 7}'

    def fake_open(req, timeout):
        seen["url"], seen["tok"], seen["body"] = req.full_url, req.get_header("X-admin-token"), json.loads(req.data)
        return Resp()
    out = cap.probe_admin("http://h:8003/", "secret", urlopen=fake_open)
    assert seen == {"url": "http://h:8003/xiaozhi/admin/mcp-call", "tok": "secret",
                    "body": {"tool": "self.get_device_status", "arguments": {}}}
    assert out["request_id"] == 7


def test_main_probe_uses_token_file(tmp_path, monkeypatch, capsys):
    log, out, env = tmp_path / "x.log", tmp_path / "t.json", tmp_path / ".env"
    log.write_text(frame("s", [T1]))
    env.write_text("DOTTY_ADMIN_TOKEN=probetok\n")
    monkeypatch.setattr(cap, "probe_admin", lambda url, tok: {"ok": True, "tool": "t", "request_id": tok and 1})
    monkeypatch.delenv("DOTTY_ADMIN_TOKEN", raising=False)
    assert cap.main(["--log-file", str(log), "--out", str(out), "--probe", str(env)]) == 0
    assert "admin mcp-call probe" in capsys.readouterr().out


# ---- bench_openai_compat.provider_stream ---------------------------------------------

class FakeProvider:
    def __init__(self, chunks): self.chunks, self.dialogue = chunks, None

    def response(self, sid, dialogue):
        self.dialogue = dialogue
        yield from self.chunks


class FakeChunker:
    @staticmethod
    def next_segment_end(text, first):
        marks = ",." if first else "."
        return next((i + 1 for i, c in enumerate(text) if c in marks), 0)


def test_DW_2_7_provider_stream_times_token_clause_sentence():
    ticks = iter([0.0, 0.5, 1.0, 1.5, 2.0, 2.5])
    p = FakeProvider(["😊", " Hello there,", " friend.", " Bye"])
    out = bench.provider_stream(p, FakeChunker, "Hi" + bench.SUFFIX, clock=lambda: next(ticks))
    assert out["t_token"] == 0.5 and out["t_clause"] == 1.0 and out["t_sentence"] == 1.5
    assert out["reply"] == "😊 Hello there, friend. Bye"
    assert p.dialogue[-1] == {"role": "user", "content": "Hi"} and p.dialogue[0]["role"] == "system"


def test_provider_stream_without_boundaries_uses_end_time():
    ticks = iter([0.0, 1.0, 2.0])
    out = bench.provider_stream(FakeProvider(["no boundary"]), FakeChunker, "Hi", clock=lambda: next(ticks))
    assert out["t_token"] == 1.0 and out["t_clause"] == out["t_sentence"] == 2.0


def test_provider_stream_runs_inside_voice_bench_loop():
    rows, _ = bench.vb.run_turns(
        ["one"], url="", key="k", vad_s=0.6, make_clip=lambda p: (16000, [0.0] * 16000),
        transcribe=lambda sr, a: "hello", synth_first=lambda t: 0.2,
        stream=lambda u, k, text: bench.provider_stream(FakeProvider(["Sure thing, friend."]), FakeChunker, text),
        log=lambda *a: None)
    assert len(rows) == 1 and rows[0]["first_audio_clause"] > 0.8


def test_hermes_bench_logs_tools_and_gives_each_turn_its_own_conversation():
    hb = load("bench_hermes_voice", PI / "bench_hermes_voice.py")

    class ToolProvider:
        sessions: list = []

        def response(self, sid, dialogue):
            self.sessions.append(sid)
            if "memory" in dialogue[-1]["content"]:
                self.on_tool_started(sid, "mcp__voice__memory_lookup", "colour")
            yield "Fine."

    provider, lines = ToolProvider(), []
    os.environ["BENCH_SESSION_PREFIX"] = "bench-test"
    try:
        stream = hb.tool_logging_stream(provider, FakeChunker, log=lines.append)
        stream("", "", "check your memory" + bench.SUFFIX)
        stream("", "", "what is two plus three")
    finally:
        del os.environ["BENCH_SESSION_PREFIX"]
    assert provider.sessions == ["bench-test-1", "bench-test-2"]
    # without a prefix every run gets its own (Hermes remembers a session id across restarts)
    first = hb.tool_logging_stream(ToolProvider(), FakeChunker, log=lambda *a: None)
    ToolProvider.sessions.clear()
    first("", "", "hello")
    assert ToolProvider.sessions[0].startswith("bench-") and ToolProvider.sessions[0].endswith("-1") and ToolProvider.sessions[0] != "bench-1"
    assert "mcp__voice__memory_lookup" in lines[0] and "tools=none" in lines[1]
    assert set(hb.PROMPT_FILES) == {"plain", "direct", "tool", "calendar", "search"} and all(p.is_file() for p in hb.PROMPT_FILES.values())


# ---- fake_device.py ------------------------------------------------------------------

fake = load("fake_device", PI / "fake_device.py")


def test_fake_device_mcp_replies():
    init = fake.mcp_reply({"session_id": "s", "payload": {"method": "initialize", "id": 1}})
    assert init["payload"]["id"] == 1 and "protocolVersion" in init["payload"]["result"]
    tl = fake.mcp_reply({"payload": {"method": "tools/list", "id": 2}})
    assert tl["payload"]["result"]["tools"] == fake.FAKE_TOOLS
    call = fake.mcp_reply({"payload": {"method": "tools/call", "id": 9}})
    assert call["payload"]["result"]["isError"] is False
    assert fake.mcp_reply({"payload": {"method": "ping", "id": 3}}) is None
    assert fake.mcp_reply({"payload": {"result": {}}}) is None and fake.mcp_reply({}) is None


class FakeWS:
    def __init__(self, script):
        self.script, self.sent = list(script), []

    async def send(self, m):
        self.sent.append(json.loads(m))

    async def recv(self):
        if not self.script:
            await __import__("asyncio").sleep(10)
        return self.script.pop(0)


class FakeConn:
    def __init__(self, ws): self.ws = ws
    async def __aenter__(self): return self.ws
    async def __aexit__(self, *a): return False


def test_fake_device_full_turn_reports_first_audio_and_tools():
    import asyncio
    ws = FakeWS([
        json.dumps({"type": "hello", "session_id": "sess1"}),
        "not json",
        json.dumps({"type": "mcp", "payload": {"method": "initialize", "id": 1}}),
        json.dumps({"type": "mcp", "payload": {"method": "tools/list", "id": 2}}),
        json.dumps({"type": "tts", "state": "sentence_start", "text": "Hello there"}),
        b"\x01\x02", b"\x03",
        json.dumps({"type": "tts", "state": "stop"}),
    ])
    stats = asyncio.run(fake.run(lambda: FakeConn(ws), "hi", timeout=5, log=lambda *a: None))
    assert stats["tools_listed"] and stats["tts_stop"] and stats["audio_frames"] == 2
    assert stats["session_id"] == "sess1" and stats["sentences"] == ["Hello there"]
    assert stats["t_first_audio"] is not None
    listens = [m for m in ws.sent if m.get("type") == "listen"]
    assert listens == [{"session_id": "sess1", "type": "listen", "state": "detect", "text": "hi"}]
    assert any(m.get("payload", {}).get("result", {}).get("tools") for m in ws.sent)


def test_DW_7_3_fake_device_traces_face_led_and_speech_frames_in_order():
    import asyncio
    ws = FakeWS([
        json.dumps({"type": "hello", "session_id": "sess1"}),
        json.dumps({"type": "mcp", "payload": {"method": "tools/list", "id": 2}}),
        json.dumps({"type": "llm", "text": "\U0001F914", "emotion": "thinking"}),
        json.dumps({"type": "mcp", "payload": {"method": "tools/call", "id": 3, "params": {
            "name": "self.robot.set_led_color", "arguments": {"red": 0, "green": 40, "blue": 140}}}}),
        json.dumps({"type": "mcp", "payload": {"method": "tools/call", "id": 4, "params": {"name": "self.get_device_status"}}}),
        json.dumps({"type": "mcp", "payload": {"result": {}}}),
        json.dumps({"type": "tts", "state": "sentence_start", "text": "Hi"}),
        json.dumps({"type": "tts", "state": "stop"}),
    ])
    stats = asyncio.run(fake.run(lambda: FakeConn(ws), "hi", timeout=5, log=lambda *a: None))
    notes = [{k: v for k, v in f.items() if k != "t"} for f in stats["frames"]]
    assert notes == [
        {"type": "llm", "emotion": "thinking", "text": "\U0001F914"},
        {"type": "mcp-call", "tool": "self.robot.set_led_color", "rgb": [0, 40, 140]},
        {"type": "mcp-call", "tool": "self.get_device_status"},
        {"type": "tts", "state": "sentence_start"},
        {"type": "tts", "state": "stop"},
    ]
    assert all(isinstance(f["t"], float) for f in stats["frames"])


def test_fake_device_times_out_without_audio():
    import asyncio
    ws = FakeWS([json.dumps({"type": "hello", "session_id": "s"})])
    stats = asyncio.run(fake.run(lambda: FakeConn(ws), "hi", timeout=0.3, log=lambda *a: None))
    assert stats["audio_frames"] == 0 and stats["tts_stop"] is False and stats["t_first_audio"] is None


# ---- timezone_offset regression (real robot: OTA returned "+10+10+10...") -------------------

def test_render_emits_timezone_offset_as_an_integer():
    cfg = yaml.safe_load(rc.render((PI / "config.template.yaml").read_text(), VALUES))
    assert cfg["server"]["timezone_offset"] == 10 and isinstance(cfg["server"]["timezone_offset"], int)
    neg = yaml.safe_load(rc.render((PI / "config.template.yaml").read_text(), dict(VALUES, TZ_OFFSET="-5")))
    assert neg["server"]["timezone_offset"] == -5


def test_render_accepts_fractional_timezone_offset_as_a_number():
    tpl = (PI / "config.template.yaml").read_text()
    for raw, want in [("10.5", 10.5), ("+9.5", 9.5), ("-3.5", -3.5), ("5.75", 5.75), ("10", 10)]:
        got = yaml.safe_load(rc.render(tpl, dict(VALUES, TZ_OFFSET=raw)))["server"]["timezone_offset"]
        assert got == want


# ---- DST: the OTA offset follows the container's TZ per request (decision #26a) ----------------

def test_unset_timezone_offset_renders_auto_and_validates_the_zone(tmp_path):
    env, hermes = tmp_path / ".env", tmp_path / "h.env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=1.2.3.4\nTZ=Australia/Adelaide\nTZ_OFFSET=\n")
    hermes.write_text("API_SERVER_KEY=k\n")
    values = rc.build_values(env, hermes, environ={})
    assert values["TZ_OFFSET"] == "auto"
    cfg = yaml.safe_load(rc.render((PI / "config.template.yaml").read_text(), values))
    assert cfg["server"]["timezone_offset"] == "auto"
    # an explicit number still wins, and is still a number
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=1.2.3.4\nTZ_OFFSET=-5\n")
    assert rc.build_values(env, hermes, environ={})["TZ_OFFSET"] == "-5"


@pytest.mark.parametrize("tz", ["Australia/Brisbane", "Australia/Adelaide", "UTC"])
def test_auto_offset_accepts_real_zone_names(tz):
    rc.validate(dict(VALUES, TZ_OFFSET="auto", TZ=tz))


@pytest.mark.parametrize("tz", ["Australia/Atlantis", "", "../etc/passwd", "Adelaide time"])
def test_auto_offset_refuses_unknown_zone_names(tz):
    with pytest.raises(rc.ConfigError, match="TZ must be an IANA timezone"):
        rc.validate(dict(VALUES, TZ_OFFSET="auto", TZ=tz))


# ---- HermesVoiceLLM deployment wiring -----------------------------------------------------

def test_compose_mounts_the_provider_router_tools_and_memory_and_sets_the_paths():
    vols = COMPOSE["volumes"]
    assert "../../custom-providers/hermes_voice:/opt/xiaozhi-esp32-server/core/providers/llm/hermes_voice:ro" in vols
    assert "../../custom-providers/pi_voice:/opt/stackchan/pi_voice:ro" in vols
    assert "../../hermes-mcp/voice:/opt/stackchan/voice:ro" in vols
    memory = next(v for v in vols if v.endswith(":/data/hermes-memories"))
    assert ".hermes/profiles/stackchan/memories" in memory and not memory.endswith(":ro")
    env = COMPOSE["environment"]
    assert "PYTHONPATH=/opt/stackchan/pi_voice:/opt/stackchan/voice:/opt/stackchan/robot:/opt/stackchan/apps" in env
    assert "../../hermes-mcp/apps:/opt/stackchan/apps:ro" in vols                 # FocusTimer, for the robot's POST
    assert "../../custom-providers/xiaozhi-patches/robot_apps.py:/opt/xiaozhi-esp32-server/core/api/robot_apps.py:ro" in vols
    assert "DOTTY_APPS_SECRET=${DOTTY_APPS_SECRET:-}" in env                       # soft: unset turns the write path off
    assert "STACKCHAN_MEMORY_DIR=/data/hermes-memories" in env
    assert "STACKCHAN_MEMORY_CHAR_LIMIT=6000" in env      # owner decision #10
    assert "DOTTY_ADMIN_URL=http://127.0.0.1:8003" in env
    assert COMPOSE["env_file"] == ["./data/voice.env"]


def test_DW_7_3_compose_wires_the_tool_indicator_to_the_dashboard_chip_and_the_led_helper():
    """xiaozhi writes the chip file into the shared state dir (rw) that the dashboard reads, and has the
    robot library (set_led) on its path; both containers name the same file."""
    vols, env = COMPOSE["volumes"], COMPOSE["environment"]
    assert "../../hermes-mcp/robot:/opt/stackchan/robot:ro" in vols
    assert "./data/state:/data/state" in vols                       # read-write: the chip file and Kid Mode
    assert "STACKCHAN_ACTIVE_TOOL_FILE=/data/state/active-tool.json" in env
    dashboard = yaml.safe_load((ROOT / "deploy" / "pi" / "compose.yml").read_text())["services"]["dashboard"]
    assert any(e.startswith("STACKCHAN_ACTIVE_TOOL_FILE=/data/state/active-tool.json") for e in dashboard["environment"])
    assert "./data/state:/data/state" in dashboard["volumes"]


def test_provider_package_is_importable_where_compose_mounts_it():
    assert (ROOT / "custom-providers" / "hermes_voice" / "hermes_voice.py").is_file()
    assert (ROOT / "custom-providers" / "hermes_voice" / "__init__.py").is_file()


def test_render_voice_env_carries_only_the_two_container_secrets():
    text = rc.render_voice_env(dict(VALUES, DEEPSEEK_API_KEY="sk-abc_123", OTHER_SECRET="nope"))
    assert text == "API_SERVER_KEY=" + "k" * 20 + "\nDEEPSEEK_API_KEY=sk-abc_123\n"
    assert rc.render_voice_env({"API_SERVER_KEY": "x"}) == "API_SERVER_KEY=x\n"


@pytest.mark.parametrize("bad", ["a b", "a\nb", "a'b", 'a"b', "a$b", "a#b"])
def test_render_voice_env_refuses_values_that_could_break_the_file(bad):
    with pytest.raises(rc.ConfigError) as err:
        rc.render_voice_env({"API_SERVER_KEY": bad})
    assert bad not in str(err.value)


@pytest.mark.parametrize("key,bad", [("LLM_PROVIDER", "Evil"), ("DOTTY_KID_MODE", "maybe"), ("LLM_PROVIDER", "")])
def test_render_refuses_bad_provider_and_kid_mode(key, bad):
    with pytest.raises(rc.ConfigError):
        rc.validate(dict(VALUES, **{key: bad}))


def test_build_values_defaults_and_hermes_fallback_for_both_secrets(tmp_path):
    env, hermes = tmp_path / ".env", tmp_path / "h.env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=1.2.3.4\nLLM_PROVIDER=\nDOTTY_KID_MODE=\n")
    hermes.write_text("API_SERVER_KEY=a\nDEEPSEEK_API_KEY=b\nTELEGRAM_BOT_TOKEN=never\n")
    v = rc.build_values(env, hermes, environ={})
    assert (v["LLM_PROVIDER"], v["DOTTY_KID_MODE"], v["DEEPSEEK_API_KEY"]) == ("HermesVoiceLLM", "false", "b")
    assert "TELEGRAM_BOT_TOKEN" not in v


def test_main_writes_voice_env_mode_600_and_selects_the_provider(tmp_path, capsys):
    env, hermes = tmp_path / ".env", tmp_path / "h.env"
    out, venv = tmp_path / "data" / ".config.yaml", tmp_path / "data" / "voice.env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=192.0.2.5\nTZ=Australia/Adelaide\nLLM_PROVIDER=OpenAICompat\n")
    hermes.write_text("API_SERVER_KEY=hermeskey123\nDEEPSEEK_API_KEY=dsk-secret-456\n")
    argv = ["--env", str(env), "--hermes-env", str(hermes), "--out", str(out), "--voice-env-out", str(venv)]
    assert rc.main(argv) == 0
    assert mode(venv) == 0o600 and venv.read_text() == "API_SERVER_KEY=hermeskey123\nDEEPSEEK_API_KEY=dsk-secret-456\n"
    assert yaml.safe_load(out.read_text())["selected_module"]["LLM"] == "OpenAICompat"
    shown = capsys.readouterr()
    assert "dsk-secret-456" not in shown.out + shown.err and "LLM=OpenAICompat" in shown.out


def test_main_warns_when_there_is_no_deepseek_key(tmp_path, capsys):
    env, hermes = tmp_path / ".env", tmp_path / "h.env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=192.0.2.5\n")
    hermes.write_text("API_SERVER_KEY=hermeskey123\n")
    argv = ["--env", str(env), "--hermes-env", str(hermes), "--out", str(tmp_path / "c"),
            "--voice-env-out", str(tmp_path / "v")]
    assert rc.main(argv) == 0 and "DEEPSEEK_API_KEY not found" in capsys.readouterr().err


def test_main_refuses_an_unwritable_voice_secret_without_printing_it(tmp_path, capsys):
    env, hermes = tmp_path / ".env", tmp_path / "h.env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=192.0.2.5\n")
    hermes.write_text("API_SERVER_KEY=bad value with spaces\n")
    argv = ["--env", str(env), "--hermes-env", str(hermes), "--out", str(tmp_path / "c"),
            "--voice-env-out", str(tmp_path / "v")]
    assert rc.main(argv) == 2 and "bad value" not in capsys.readouterr().err
    assert not (tmp_path / "v").exists()


# ---- one-step rollback: switch-llm.sh ------------------------------------------------------

def _switch_sandbox(tmp_path, monkeypatch):
    import shutil
    deploy = tmp_path / "deploy"
    deploy.mkdir()
    for name in ("render_config.py", "config.template.yaml", "switch-llm.sh"):
        shutil.copy(PI / name, deploy / name)
    (deploy / "switch-llm.sh").chmod(0o755)
    (deploy / ".env").write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=192.0.2.5\nTZ=Australia/Adelaide\n"
                                 "LLM_PROVIDER=HermesVoiceLLM\nDOTTY_KID_MODE=false\n")
    (deploy / ".env").chmod(0o600)
    home = tmp_path / "home"
    (home / ".hermes" / "profiles" / "stackchan").mkdir(parents=True)
    (home / ".hermes" / "profiles" / "stackchan" / ".env").write_text("API_SERVER_KEY=hermeskey123\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker-calls.txt"
    (bin_dir / "docker").write_text(f"#!/bin/sh\necho \"$@\" >> {log}\n[ \"$1\" = logs ] && echo 'server log line'\nexit 0\n")
    (bin_dir / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("STACKCHAN_EVIDENCE_DIR", str(tmp_path / "evidence"))
    return deploy, log


def test_switch_llm_rolls_back_to_openai_compat_in_one_step(tmp_path, monkeypatch):
    import subprocess
    deploy, log = _switch_sandbox(tmp_path, monkeypatch)
    done = subprocess.run([str(deploy / "switch-llm.sh"), "OpenAICompat"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert yaml.safe_load((deploy / "data" / ".config.yaml").read_text())["selected_module"]["LLM"] == "OpenAICompat"
    assert mode(deploy / ".env") == 0o600
    assert (deploy / ".env").read_text().count("LLM_PROVIDER=") == 1 and "LLM_PROVIDER=OpenAICompat" in (deploy / ".env").read_text()
    calls = log.read_text().splitlines()
    assert calls[-1] == "compose up -d --force-recreate"
    saved = list((tmp_path / "evidence").glob("xiaozhi-*.log"))
    assert len(saved) == 1 and mode(saved[0]) == 0o600 and "server log line" in saved[0].read_text()
    assert "hermeskey123" not in done.stdout + done.stderr
    # and back again
    again = subprocess.run([str(deploy / "switch-llm.sh"), "HermesVoiceLLM"], capture_output=True, text=True)
    assert again.returncode == 0
    assert yaml.safe_load((deploy / "data" / ".config.yaml").read_text())["selected_module"]["LLM"] == "HermesVoiceLLM"


def test_switch_llm_refuses_unknown_names_and_a_missing_env(tmp_path, monkeypatch):
    import subprocess
    deploy, log = _switch_sandbox(tmp_path, monkeypatch)
    assert subprocess.run([str(deploy / "switch-llm.sh"), "Nope"], capture_output=True).returncode == 2
    assert subprocess.run([str(deploy / "switch-llm.sh")], capture_output=True).returncode == 2
    (deploy / ".env").unlink()
    assert subprocess.run([str(deploy / "switch-llm.sh"), "OpenAICompat"], capture_output=True).returncode == 1
    assert not log.exists()


def test_switch_llm_skips_the_log_when_there_is_no_container(tmp_path, monkeypatch):
    import subprocess
    deploy, log = _switch_sandbox(tmp_path, monkeypatch)
    (tmp_path / "bin" / "docker").write_text(f"#!/bin/sh\necho \"$@\" >> {log}\n[ \"$1\" = inspect ] && exit 1\nexit 0\n")
    done = subprocess.run([str(deploy / "switch-llm.sh"), "OpenAICompat"], capture_output=True, text=True)
    assert done.returncode == 0 and not (tmp_path / "evidence").exists()


def test_install_creates_the_memory_dir_before_compose_and_switch_script_is_valid_bash():
    import subprocess
    text = (PI / "install.sh").read_text()
    assert text.index("mkdir -p -m 700") < text.index("docker compose up -d --build")
    assert subprocess.run(["bash", "-n", str(PI / "switch-llm.sh")]).returncode == 0
    assert (PI / "switch-llm.sh").stat().st_mode & 0o111


# ---- one switch for the robot firmware: set-firmware.sh + STACKCHAN_FIRMWARE wiring ----------------

def test_firmware_value_is_validated_defaulted_and_wired_to_both_containers():
    assert rc.build_values(Path("/nonexistent.env"), Path("/nonexistent.env"))["STACKCHAN_FIRMWARE"] == "stock"
    rc.validate({**VALUES, "STACKCHAN_FIRMWARE": "nous-girl"})
    with pytest.raises(rc.ConfigError, match="STACKCHAN_FIRMWARE"):
        rc.validate({**VALUES, "STACKCHAN_FIRMWARE": "mystery"})
    compose = yaml.safe_load((PI / "compose.yml").read_text())["services"]
    for name in ("xiaozhi", "dashboard"):
        assert "STACKCHAN_FIRMWARE=${STACKCHAN_FIRMWARE:-stock}" in compose[name]["environment"]
    assert "STACKCHAN_FIRMWARE=stock" in (PI / ".env.example").read_text().splitlines()
    assert "${STACKCHAN_FIRMWARE}" in (ROOT / "hermes-profile" / "mcp" / "robot.yaml").read_text()


def _firmware_sandbox(tmp_path, monkeypatch):
    import shutil
    deploy, docker_log = _switch_sandbox(tmp_path, monkeypatch)
    shutil.copy(PI / "set-firmware.sh", deploy / "set-firmware.sh")
    (deploy / "set-firmware.sh").chmod(0o755)
    # the script calls ../../hermes-profile/install.sh relative to itself: give it a recording stand-in
    root = deploy.parent / "repo"
    (root / "deploy").mkdir(parents=True)
    (root / "hermes-profile").mkdir()
    shutil.move(str(deploy), str(root / "deploy" / "pi"))
    deploy = root / "deploy" / "pi"
    calls = tmp_path / "calls.txt"
    (root / "hermes-profile" / "install.sh").write_text(f"#!/bin/sh\necho \"profile-install $(grep '^STACKCHAN_FIRMWARE=' {deploy}/.env)\" >> {calls}\n")
    (root / "hermes-profile" / "install.sh").chmod(0o755)
    (tmp_path / "bin" / "systemctl").write_text(f"#!/bin/sh\necho \"systemctl $@\" >> {calls}\n")
    (tmp_path / "bin" / "systemctl").chmod(0o755)
    return deploy, docker_log, calls


def test_set_firmware_flips_env_profile_gateway_and_containers_in_order(tmp_path, monkeypatch):
    import subprocess
    deploy, docker_log, calls = _firmware_sandbox(tmp_path, monkeypatch)
    done = subprocess.run([str(deploy / "set-firmware.sh"), "nous-girl"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    env = (deploy / ".env").read_text()
    assert env.count("STACKCHAN_FIRMWARE=") == 1 and "STACKCHAN_FIRMWARE=nous-girl" in env and mode(deploy / ".env") == 0o600
    assert calls.read_text().splitlines() == ["profile-install STACKCHAN_FIRMWARE=nous-girl",
                                              "systemctl --user restart hermes-gateway-stackchan.service"]
    assert [c for c in docker_log.read_text().splitlines() if c.startswith("compose")] == ["compose up -d --force-recreate",
                                                        "compose --profile dashboard up -d --force-recreate dashboard"]
    assert len(list((tmp_path / "evidence").glob("xiaozhi-*.log"))) == 1
    back = subprocess.run([str(deploy / "set-firmware.sh"), "stock"], capture_output=True, text=True)
    assert back.returncode == 0 and "STACKCHAN_FIRMWARE=stock" in (deploy / ".env").read_text()


def test_set_firmware_refuses_unknown_names_and_a_missing_env_before_touching_anything(tmp_path, monkeypatch):
    import subprocess
    deploy, docker_log, calls = _firmware_sandbox(tmp_path, monkeypatch)
    assert subprocess.run([str(deploy / "set-firmware.sh"), "nope"], capture_output=True).returncode == 2
    assert subprocess.run([str(deploy / "set-firmware.sh")], capture_output=True).returncode == 2
    (deploy / ".env").unlink()
    assert subprocess.run([str(deploy / "set-firmware.sh"), "stock"], capture_output=True).returncode == 1
    assert not calls.exists() and not docker_log.exists()


# ---- DOTTY_APPS_SECRET (the robot's focus-timer write keys) --------------------------------------
def test_init_env_generates_a_distinct_apps_secret_in_a_new_env(tmp_path):
    env = tmp_path / ".env"
    rc.init_env(env, PI / ".env.example", detect=lambda: "10.0.0.9")
    vals = rc.parse_env_file(env)
    assert len(vals["DOTTY_APPS_SECRET"]) >= 32 and vals["DOTTY_APPS_SECRET"] != vals["DOTTY_ADMIN_TOKEN"]
    rc.validate({**VALUES, **vals, "MODELS_DIR": "/m"})                     # and it passes validation
    assert (env.stat().st_mode & 0o777) == 0o600


def test_init_env_adds_the_apps_secret_to_an_older_env_once_and_keeps_everything_else(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=1.2.3.4\nDOTTY_APPS_SECRET=\n")
    env.chmod(0o644)
    assert rc.init_env(env, PI / ".env.example") is False
    vals = rc.parse_env_file(env)
    assert vals["DOTTY_ADMIN_TOKEN"] == TOKEN and vals["PI_IP"] == "1.2.3.4" and len(vals["DOTTY_APPS_SECRET"]) >= 32
    assert env.read_text().count("DOTTY_APPS_SECRET=") == 1 and (env.stat().st_mode & 0o777) == 0o600
    first = vals["DOTTY_APPS_SECRET"]
    rc.init_env(env, PI / ".env.example")                                    # a second run keeps the secret
    assert rc.parse_env_file(env)["DOTTY_APPS_SECRET"] == first


@pytest.mark.parametrize("bad", ["short", "x" * 31, "a b " * 20, "has$dollar" + "x" * 30, "new\nline" + "x" * 30])
def test_a_malformed_apps_secret_is_refused_without_printing_it(bad):
    with pytest.raises(rc.ConfigError) as exc:
        rc.validate({**VALUES, "DOTTY_APPS_SECRET": bad})
    assert bad.strip() not in str(exc.value)


def test_an_empty_apps_secret_is_allowed_and_means_the_feature_is_off():
    rc.validate({**VALUES, "DOTTY_APPS_SECRET": ""})
    rc.validate(dict(VALUES))


def test_the_apps_secret_never_reaches_the_container_env_files():
    values = {**VALUES, "DOTTY_APPS_SECRET": "s" * 40}
    assert "s" * 40 not in rc.render_voice_env(values) and "s" * 40 not in rc.render_dashboard_env(values, {})
