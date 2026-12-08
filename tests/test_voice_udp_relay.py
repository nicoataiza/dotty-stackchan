"""Voice over UDP (2026-12-08): VOICE_TRANSPORT=udp points the robot at the MQTT+UDP relay (deploy/pi/mqtt-gateway).

Checked: the default stays WebSocket; udp adds exactly the two server keys the OTA handler reads; the relay always gets a
usable signing key (it lets anyone in without one); keys are generated once, never printed; the compose service publishes
only 1883 tcp/udp and mounts the config read-only; the relay source is pinned by commit and checksum.
AI-drafted (Claude Opus 5.5); human review pending.
"""
import importlib.util
import json
import os
import stat
from pathlib import Path

import shutil
import subprocess

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
PI = ROOT / "deploy" / "pi"
_spec = importlib.util.spec_from_file_location("render_config_udp", PI / "render_config.py")
rc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rc)

TEMPLATE = (PI / "config.template.yaml").read_text()
KEY = "Ab" + "x" * 30
VALUES = {"DOTTY_ADMIN_TOKEN": "t" * 40, "PI_IP": "pi-name.local", "API_SERVER_KEY": "k" * 20, "TZ_OFFSET": "+10",
          "TZ": "UTC", "LLM_PROVIDER": "HermesVoiceLLM", "DOTTY_KID_MODE": "false"}


def render(**extra):
    return yaml.safe_load(rc.render(TEMPLATE, {**VALUES, **extra}))


def test_default_is_websocket_and_adds_no_relay_keys():
    server = render(VOICE_TRANSPORT="websocket", MQTT_SIGNATURE_KEY=KEY)["server"]
    assert "mqtt_gateway" not in server and "mqtt_signature_key" not in server
    assert rc.DEFAULTS["VOICE_TRANSPORT"] == "websocket"


def test_udp_points_the_ota_reply_at_the_relay_by_name():
    server = render(VOICE_TRANSPORT="udp", MQTT_SIGNATURE_KEY=KEY)["server"]
    assert server["mqtt_gateway"] == "pi-name.local:1883"
    assert server["mqtt_signature_key"] == KEY
    assert server["websocket"] == "ws://pi-name.local:8000/xiaozhi/v1/"     # kept: the rollback is one setting


@pytest.mark.parametrize("bad", ["", "short1A", "a" * 40, "A" * 40, "Ab" + "x" * 20 + "admin", "Ab" + "x" * 30 + " "])
def test_udp_refuses_a_missing_or_weak_key(bad):
    with pytest.raises(rc.ConfigError) as err:
        render(VOICE_TRANSPORT="udp", MQTT_SIGNATURE_KEY=bad)
    assert bad not in str(err.value) or bad == ""


def test_unknown_transport_is_refused():
    with pytest.raises(rc.ConfigError):
        render(VOICE_TRANSPORT="tcp")


def test_relay_env_always_has_a_usable_key():
    env = rc.render_relay_env({**VALUES, "VOICE_TRANSPORT": "websocket"})       # no key yet: a throwaway one
    key = dict(ln.split("=", 1) for ln in env.splitlines())["MQTT_SIGNATURE_KEY"]
    assert rc.relay_key_ok(key)
    lines = dict(ln.split("=", 1) for ln in rc.render_relay_env({**VALUES, "MQTT_SIGNATURE_KEY": KEY}).splitlines())
    assert lines == {"MQTT_SIGNATURE_KEY": KEY, "PUBLIC_IP": "pi-name.local"}


def test_generated_keys_meet_the_relays_rules():
    for _ in range(200):
        key = rc.new_relay_key()
        assert rc.relay_key_ok(key)
        assert not any(w in key.lower() for w in ("test", "1234", "admin", "password", "qwerty", "xiaozhi"))


def test_init_env_adds_the_key_once_to_an_existing_env(tmp_path):
    env = tmp_path / ".env"
    env.write_text("DOTTY_ADMIN_TOKEN=" + "t" * 40 + "\nDOTTY_APPS_SECRET=" + "s" * 40 + "\nMQTT_SIGNATURE_KEY=\n")
    rc.init_env(env, PI / ".env.example")
    first = rc.parse_env_file(env)["MQTT_SIGNATURE_KEY"]
    assert rc.relay_key_ok(first) and env.read_text().count("MQTT_SIGNATURE_KEY=") == 1
    rc.init_env(env, PI / ".env.example")
    assert rc.parse_env_file(env)["MQTT_SIGNATURE_KEY"] == first
    assert stat.S_IMODE(os.stat(env).st_mode) == 0o600


def test_new_env_from_the_example_gets_a_key(tmp_path):
    env = tmp_path / ".env"
    rc.init_env(env, PI / ".env.example", detect=lambda: "pi-name.local")
    assert rc.relay_key_ok(rc.parse_env_file(env)["MQTT_SIGNATURE_KEY"])


def test_main_writes_the_relay_env_private_and_prints_no_key(tmp_path, capsys):
    env, hermes = tmp_path / ".env", tmp_path / "h.env"
    env.write_text(f"DOTTY_ADMIN_TOKEN={'t' * 40}\nPI_IP=pi-name.local\nVOICE_TRANSPORT=udp\nMQTT_SIGNATURE_KEY={KEY}\n")
    hermes.write_text("API_SERVER_KEY=" + "k" * 20 + "\n")
    relay = tmp_path / "data" / "mqtt-gateway.env"
    argv = ["--env", str(env), "--hermes-env", str(hermes), "--out", str(tmp_path / "data" / ".config.yaml"),
            "--voice-env-out", str(tmp_path / "data" / "voice.env"),
            "--dashboard-env-out", str(tmp_path / "data" / "dashboard.env"), "--relay-env-out", str(relay)]
    assert rc.main(argv) == 0
    assert stat.S_IMODE(os.stat(relay).st_mode) == 0o600 and KEY in relay.read_text()
    shown = capsys.readouterr()
    assert KEY not in shown.out + shown.err and "voice=udp" in shown.out


def test_compose_service_publishes_only_the_robot_ports():
    svc = yaml.safe_load((PI / "compose.yml").read_text())["services"]["mqtt-gateway"]
    assert sorted(svc["ports"]) == ["1883:1883/tcp", "1883:1883/udp", "8883:8883/tcp"]   # admin API 8007 stays inside
    assert "network_mode" not in svc
    assert svc["env_file"] == ["./data/mqtt-gateway.env"]
    assert svc["volumes"] == ["./mqtt-gateway/mqtt.json:/app/config/mqtt.json:ro", "./data/stream-tls:/app/tls:ro"]
    assert "MQTT_TLS_PORT=8883" in svc["environment"]
    assert "host.docker.internal:host-gateway" in svc["extra_hosts"]
    assert svc["restart"] == "unless-stopped"
    assert svc["logging"]["options"] == {"max-size": "10m", "max-file": "3"}   # the SD card never fills


def test_per_packet_log_line_is_demoted_to_debug():
    df = (PI / "mqtt-gateway" / "Dockerfile").read_text()
    assert "sed -i 's/console.log(`收到UDP音频数据/debug(`收到UDP音频数据/' app.js" in df


def test_relay_config_reaches_the_voice_server_as_the_gateway_and_lists_all_tools():
    cfg = json.loads((PI / "mqtt-gateway" / "mqtt.json").read_text())
    for env in ("production", "development"):
        assert cfg[env]["chat_servers"] == ["ws://host.docker.internal:8000/xiaozhi/v1/?from=mqtt_gateway"]
    assert cfg["mcp_client"]["max_tools_count"] >= 64        # she has ~29 tools; the relay's default cap is 32


def test_relay_source_is_pinned_by_commit_and_checksum():
    df = (PI / "mqtt-gateway" / "Dockerfile").read_text()
    assert "ARG GW_COMMIT=a6562e7cd31f962c4b0db05dabaaeedbf5566cd1" in df
    assert "ADD --checksum=sha256:9e6f9a91dce972745c810f484e14dc4b7fcb3c6ef77f7107fcf6ff886408dd2c" in df
    assert "npm ci --omit=dev" in df and "USER node" in df
    lock = json.loads((PI / "mqtt-gateway" / "package-lock.json").read_text())
    assert lock["lockfileVersion"] >= 2 and "node_modules/ws" in lock["packages"]


def test_voice_tls_sends_the_robot_to_the_tls_port_only_when_asked():
    assert render(VOICE_TRANSPORT="udp", MQTT_SIGNATURE_KEY=KEY)["server"]["mqtt_gateway"] == "pi-name.local:1883"
    server = render(VOICE_TRANSPORT="udp", VOICE_TLS="true", MQTT_SIGNATURE_KEY=KEY)["server"]
    assert server["mqtt_gateway"] == "pi-name.local:8883"
    assert rc.DEFAULTS["VOICE_TLS"] == "false"


@pytest.mark.parametrize("extra", [{"VOICE_TLS": "yes", "VOICE_TRANSPORT": "udp"}, {"VOICE_TLS": "true"}])
def test_voice_tls_refuses_a_bad_value_or_websocket(extra):
    with pytest.raises(rc.ConfigError):
        render(MQTT_SIGNATURE_KEY=KEY, **extra)


FAKE_APP = """// header
class MQTTServer {
    start() {
        this.mqttServer = net.createServer((socket) => {
            const connectionId = this.generateNewConnectionId();
            new MQTTConnection(socket, connectionId, this);
        });

        this.mqttServer.listen(this.mqttPort, () => {
            console.warn('x');
        });
    }
}
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_tls_listener_build_step_patches_once_and_refuses_moved_code(tmp_path):
    script = PI / "mqtt-gateway" / "add-tls-listener.js"
    app = tmp_path / "app.js"
    app.write_text(FAKE_APP)
    assert subprocess.run(["node", str(script), str(app)], capture_output=True).returncode == 0
    out = app.read_text()
    assert out.startswith("const fs = require('fs');") and "require('tls').createServer" in out
    assert "minVersion: 'TLSv1.2'" in out and out.count("new MQTTConnection(socket, connectionId, this);") == 2
    assert subprocess.run(["node", "--check", str(app)], capture_output=True).returncode == 0
    assert subprocess.run(["node", str(script), str(app)], capture_output=True).returncode != 0   # anchor now twice
    app.write_text("// upstream moved\n")
    assert subprocess.run(["node", str(script), str(app)], capture_output=True).returncode != 0
    df = (PI / "mqtt-gateway" / "Dockerfile").read_text()
    assert "RUN node /tmp/add-tls-listener.js app.js" in df
