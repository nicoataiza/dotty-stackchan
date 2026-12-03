"""deploy/pi/: config rendering, compose/unit structure, health + admin-auth probes, tool capture,
and the OpenAICompat bench driver. Covers DW-2.1 (units/health wiring), 2.3 (capture), 2.5 (admin
auth fails closed), 2.6 (memory sampling) and 2.7 (bench driver); on-device runs are in the docs."""
import http.server
import importlib.util
import json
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
          "TZ_OFFSET": "+10", "TZ": "UTC"}


def mode(p):
    return stat.S_IMODE(p.stat().st_mode)


# ---- render_config -------------------------------------------------------------------

def test_render_selects_the_pi_stack_and_fills_placeholders():
    cfg = yaml.safe_load(rc.render((PI / "config.template.yaml").read_text(), VALUES))
    sel = cfg["selected_module"]
    assert (sel["ASR"], sel["LLM"], sel["TTS"], sel["VAD"]) == ("SenseVoiceOnnx", "OpenAICompat", "LocalPiper", "SileroVAD")
    assert cfg["ASR"]["SenseVoiceOnnx"]["num_threads"] == 2
    assert cfg["server"]["websocket"] == "ws://192.0.2.10:8000/xiaozhi/v1/"
    llm = cfg["LLM"]["OpenAICompat"]
    assert llm["url"] == "http://127.0.0.1:8650/v1" and llm["model"] == "hermes-agent"
    assert llm["api_key"] == "k" * 20
    assert "${" not in yaml.safe_dump(cfg)


def test_render_value_cannot_inject_yaml():
    evil = dict(VALUES, API_SERVER_KEY="x\nselected_module: {LLM: Evil}")
    cfg = yaml.safe_load(rc.render((PI / "config.template.yaml").read_text(), evil))
    assert cfg["selected_module"]["LLM"] == "OpenAICompat"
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


def test_detect_ip_returns_an_ipv4():
    assert rc.HOST_RE.match(rc.detect_ip())


def test_build_values_falls_back_to_hermes_profile_key(tmp_path):
    env, hermes = tmp_path / ".env", tmp_path / "hermes.env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=1.2.3.4\n")
    hermes.write_text("API_SERVER_KEY=fromhermes\n")
    v = rc.build_values(env, hermes, environ={})
    assert v["API_SERVER_KEY"] == "fromhermes" and v["TZ_OFFSET"] == rc.local_tz_offset_hours()
    assert rc.build_values(env, hermes, environ={"PI_IP": "ignored"})["PI_IP"] == "1.2.3.4"
    env2 = tmp_path / "e2"
    env2.write_text("")
    assert rc.build_values(env2, hermes, environ={"DOTTY_ADMIN_TOKEN": "tok", "PI_IP": "9.9.9.9"})["PI_IP"] == "9.9.9.9"


def test_main_renders_mode_600_and_never_prints_secrets(tmp_path, capsys):
    env, hermes, out = tmp_path / ".env", tmp_path / "h.env", tmp_path / "data" / ".config.yaml"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=192.168.1.5\n")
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
    assert "docker.sock" not in mounts and "pi_voice" not in mounts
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


def test_unset_timezone_offset_follows_the_host_timezone(tmp_path, monkeypatch):
    import time
    import types
    env, hermes = tmp_path / ".env", tmp_path / "h.env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=1.2.3.4\nTZ_OFFSET=\n")
    hermes.write_text("API_SERVER_KEY=k\n")
    monkeypatch.setenv("TZ", "Australia/Adelaide")
    time.tzset()
    try:
        summer = time.mktime((2026, 12, 4, 12, 0, 0, 0, 0, -1))
        monkeypatch.setattr(rc, "time", types.SimpleNamespace(localtime=lambda: time.localtime(summer)))
        assert rc.build_values(env, hermes, environ={})["TZ_OFFSET"] == "10.5"
        winter = time.mktime((2026, 7, 4, 12, 0, 0, 0, 0, -1))
        monkeypatch.setattr(rc, "time", types.SimpleNamespace(localtime=lambda: time.localtime(winter)))
        assert rc.build_values(env, hermes, environ={})["TZ_OFFSET"] == "9.5"
        # an explicit value always wins over the host timezone
        env.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\nPI_IP=1.2.3.4\nTZ_OFFSET=-5\n")
        assert rc.build_values(env, hermes, environ={})["TZ_OFFSET"] == "-5"
    finally:
        monkeypatch.undo()
        time.tzset()
