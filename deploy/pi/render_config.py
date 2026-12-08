#!/usr/bin/env python3
"""Render deploy/pi/config.template.yaml into deploy/pi/data/.config.yaml, and bootstrap deploy/pi/.env.

Usage (on the Pi, from deploy/pi/):
    render_config.py --init-env                      # create .env (token generated) if missing
    render_config.py                                 # render data/.config.yaml, data/voice.env, data/mqtt-gateway.env
Values come from .env; API_SERVER_KEY and DEEPSEEK_API_KEY fall back to the Hermes `stackchan` profile
.env. data/voice.env carries only those two keys into the container. Secrets are never printed. Outputs
and .env are mode 600. VOICE_TRANSPORT=udp makes the OTA reply send the robot to the MQTT+UDP relay (compose service
mqtt-gateway) instead of the WebSocket; its signing key is generated once into .env. Placeholders are substituted in the parsed YAML (not
in text), so a value can never inject YAML. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import socket
import sys
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

HERE = Path(__file__).resolve().parent
MIN_TOKEN_LEN = 24
NUM_KEYS = {"TZ_OFFSET"}   # a field that is exactly "${TZ_OFFSET}" renders as a YAML number (hours), not a string
PLACEHOLDER = re.compile(r"\$\{([A-Z0-9_]+)\}")
FIRMWARES = ("stock", "nous-girl")   # STACKCHAN_FIRMWARE: which robot firmware the LED/head tools address
LLM_PROVIDERS = ("HermesVoiceLLM", "OpenAICompat")   # selected_module.LLM; OpenAICompat is the rollback
DEFAULTS = {"TZ": "UTC", "TZ_OFFSET": "auto", "LLM_PROVIDER": "HermesVoiceLLM", "DOTTY_KID_MODE": "false",
            "STACKCHAN_FIRMWARE": "stock", "VOICE_TRANSPORT": "websocket", "VOICE_TLS": "false", "ASR_MODE": "sensevoice"}
TZ_OFFSET_RE = re.compile(r"[+-]?\d{1,2}(\.\d+)?")
BOOL_WORDS = {"true", "false", "1", "0", "yes", "no", "on", "off"}
# Secrets handed to the xiaozhi container (and nothing else from the Hermes profile .env).
VOICE_ENV_KEYS = ("API_SERVER_KEY", "DEEPSEEK_API_KEY")
ENV_VALUE_RE = re.compile(r"[A-Za-z0-9_.~+/=:@-]+")
APPS_SECRET_KEY = "DOTTY_APPS_SECRET"   # server secret behind the robot's per-device focus-timer write keys; optional
MQTT_KEY = "MQTT_SIGNATURE_KEY"   # signs the robot's MQTT login to the relay; the relay accepts anyone without one
TRANSPORTS = ("websocket", "udp")   # VOICE_TRANSPORT: how the robot's voice reaches the server
MQTT_PORT = 1883                   # the relay's MQTT (tcp) and audio (udp) port, published by compose
MQTT_TLS_PORT = 8883               # the relay's MQTT over TLS (VOICE_TLS=true); the robot needs voice-tls.patch
RELAY_WEAK = ("test", "1234", "admin", "password", "qwerty", "xiaozhi")   # substrings the relay refuses in its key
HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")


class ConfigError(ValueError):
    """Bad or missing deployment input; message never contains a secret value."""


def parse_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE lines; `#` comments and blanks skipped; one layer of quotes stripped."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def validate(values: dict[str, str]) -> None:
    token = values.get("DOTTY_ADMIN_TOKEN", "")
    if len(token) < MIN_TOKEN_LEN or re.search(r"\s", token):
        raise ConfigError(f"DOTTY_ADMIN_TOKEN must be >= {MIN_TOKEN_LEN} chars with no whitespace")
    apps_secret = values.get(APPS_SECRET_KEY, "")
    if apps_secret and not (len(apps_secret) >= MIN_TOKEN_LEN + 8 and ENV_VALUE_RE.fullmatch(apps_secret)):
        raise ConfigError(f"{APPS_SECRET_KEY} must be >= {MIN_TOKEN_LEN + 8} chars of A-Za-z0-9_.~+/=:@- "
                          "(leave it empty to turn the robot's timer menu off)")
    if not values.get("API_SERVER_KEY"):
        raise ConfigError("API_SERVER_KEY missing (expected in the Hermes stackchan profile .env)")
    if "<" in values.get("MODELS_DIR", ""):
        raise ConfigError("MODELS_DIR in deploy/pi/.env is still the <MODELS_DIR> placeholder")
    pi_ip = values.get("PI_IP", "")
    if not HOST_RE.match(pi_ip):
        raise ConfigError("PI_IP must be an IPv4 address or hostname")
    if values.get("LLM_PROVIDER") not in LLM_PROVIDERS:
        raise ConfigError(f"LLM_PROVIDER must be one of {', '.join(LLM_PROVIDERS)}")
    if values.get("STACKCHAN_FIRMWARE", "stock") not in FIRMWARES:
        raise ConfigError(f"STACKCHAN_FIRMWARE must be one of {', '.join(FIRMWARES)}")
    if values.get("DOTTY_KID_MODE", "").lower() not in BOOL_WORDS:
        raise ConfigError("DOTTY_KID_MODE must be true or false")
    transport = values.get("VOICE_TRANSPORT", "websocket")
    if transport not in TRANSPORTS:
        raise ConfigError(f"VOICE_TRANSPORT must be one of {', '.join(TRANSPORTS)}")
    if values.get("ASR_MODE", "sensevoice") not in ("sensevoice", "shadow", "parakeet"):
        raise ConfigError("ASR_MODE must be sensevoice, shadow or parakeet")
    voice_tls = values.get("VOICE_TLS", "false")
    if voice_tls not in ("true", "false"):
        raise ConfigError("VOICE_TLS must be true or false")
    if voice_tls == "true" and transport != "udp":
        raise ConfigError("VOICE_TLS=true needs VOICE_TRANSPORT=udp (it encrypts the relay's MQTT link)")
    if transport == "udp" and not relay_key_ok(values.get(MQTT_KEY, "")):
        raise ConfigError(f"VOICE_TRANSPORT=udp needs {MQTT_KEY} in .env (run render_config.py --init-env to generate it)")
    tz = values.get("TZ_OFFSET", "")
    if tz == "auto":
        try:
            ZoneInfo(values.get("TZ", ""))
        except (ZoneInfoNotFoundError, ValueError):
            raise ConfigError("TZ must be an IANA timezone name such as Australia/Adelaide "
                              "(the OTA offset follows it, DST included)") from None
    elif not TZ_OFFSET_RE.fullmatch(tz) or abs(float(tz)) > 14:
        raise ConfigError("TZ_OFFSET must be hours like +10, -5 or 10.5 (or unset to follow TZ, DST included)")


def relay_key_ok(key: str) -> bool:
    """The relay's own key rules (upper and lower case, no weak substring) plus ours (length, safe characters)."""
    return (len(key) >= MIN_TOKEN_LEN and bool(ENV_VALUE_RE.fullmatch(key)) and bool(re.search(r"[A-Z]", key))
            and bool(re.search(r"[a-z]", key)) and not any(w in key.lower() for w in RELAY_WEAK))


def new_relay_key() -> str:
    while True:
        key = secrets.token_urlsafe(32)
        if relay_key_ok(key):
            return key


def substitute(node, values: dict[str, str]):
    """Replace ${NAME} in every string of a parsed YAML tree; unknown names are an error."""
    if isinstance(node, dict):
        return {k: substitute(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [substitute(v, values) for v in node]
    if isinstance(node, str):
        whole = PLACEHOLDER.fullmatch(node)
        if whole and whole.group(1) in NUM_KEYS and values.get(whole.group(1)) not in (None, "auto"):
            hours = float(values[whole.group(1)])
            return int(hours) if hours.is_integer() else hours

        def repl(m):
            if m.group(1) not in values:
                raise ConfigError(f"template placeholder ${{{m.group(1)}}} has no value")
            return values[m.group(1)]
        return PLACEHOLDER.sub(repl, node)
    return node


def render(template_text: str, values: dict[str, str]) -> str:
    values = {**DEFAULTS, **values}   # a setting added later (e.g. ASR_MODE) has its default even if .env predates it
    validate(values)
    tree = substitute(yaml.safe_load(template_text), values)
    if values.get("VOICE_TRANSPORT") == "udp":
        port = MQTT_TLS_PORT if values.get("VOICE_TLS") == "true" else MQTT_PORT
        tree["server"]["mqtt_gateway"] = f"{values['PI_IP']}:{port}"
        tree["server"]["mqtt_signature_key"] = values[MQTT_KEY]
    return yaml.safe_dump(tree, sort_keys=False, allow_unicode=True, width=1000)


def render_voice_env(values: dict[str, str]) -> str:
    """KEY=VALUE lines for compose `env_file`: only the secrets the in-container voice code reads
    (the Hermes API key for the provider, the DeepSeek key for `think_hard`). A value that could
    break out of its line is refused without being printed."""
    lines = []
    for key in VOICE_ENV_KEYS:
        value = values.get(key, "")
        if not value:
            continue
        if not ENV_VALUE_RE.fullmatch(value):
            raise ConfigError(f"{key} contains characters that cannot be written to voice.env safely")
        lines.append(f"{key}={value}")
    return "\n".join(lines) + "\n"


def render_dashboard_env(values: dict[str, str], previous: dict[str, str]) -> str:
    """KEY=VALUE lines for the dashboard container: the Hermes API key (memory compress asks Hermes) and a
    CSRF secret generated once and kept, so form tokens survive a dashboard restart."""
    key = values.get("API_SERVER_KEY", "")
    if not key:
        raise ConfigError("API_SERVER_KEY missing (expected in the Hermes stackchan profile .env)")
    if not ENV_VALUE_RE.fullmatch(key):
        raise ConfigError("API_SERVER_KEY contains characters that cannot be written to dashboard.env safely")
    secret = previous.get("DOTTY_CSRF_SECRET", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,}", secret):
        secret = secrets.token_urlsafe(32)
    return f"API_SERVER_KEY={key}\nDOTTY_CSRF_SECRET={secret}\n"


def render_relay_env(values: dict[str, str]) -> str:
    """KEY=VALUE lines for the mqtt-gateway container. Always a key: without one the relay lets any client in. While the
    robot uses the WebSocket a missing key is replaced by a throwaway one (the relay is then unused)."""
    key = values.get(MQTT_KEY, "")
    if not relay_key_ok(key):
        if values.get("VOICE_TRANSPORT") == "udp":
            raise ConfigError(f"{MQTT_KEY} in .env is unusable: 24+ characters of A-Za-z0-9_.~+/=:@-, upper and lower "
                              f"case, none of {', '.join(RELAY_WEAK)}")
        key = new_relay_key()
    return f"{MQTT_KEY}={key}\nPUBLIC_IP={values['PI_IP']}\n"


def write_private(path: Path, text: str) -> None:
    """Atomic write with mode 600 from the first byte."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


LABEL_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")   # RFC 1123 label, 1-63 chars


def detect_ip() -> str:
    """First non-loopback IPv4 of this host (no packets are sent by a UDP connect); "" when there is none."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            ip = s.getsockname()[0]
    except OSError:
        return ""
    return "" if ip.startswith("127.") or ip == "0.0.0.0" else ip


def default_address() -> str:
    """The Pi's mDNS name (short hostname + .local), which survives a WiFi or DHCP change, unlike an IP. A hostname
    that is not a valid DNS label (`my_pi`, empty, `Pi Zero`) falls back to the detected IPv4; with neither, ConfigError."""
    label = socket.gethostname().split(".")[0]
    if LABEL_RE.fullmatch(label):
        return label + ".local"
    ip = detect_ip()
    if ip and HOST_RE.fullmatch(ip):
        return ip
    raise ConfigError(f"hostname {label!r} is not a valid DNS name and no IPv4 was detected; "
                      "set PI_IP in deploy/pi/.env to the Pi's IP or <name>.local")


def init_env(env_path: Path, example_path: Path, detect=default_address) -> bool:
    """Create .env from the example with a fresh token, a fresh apps secret and the Pi's <hostname>.local name. Never overwrites a
    value; an existing .env that predates the apps secret gets one appended (mode kept 600). True when created."""
    if env_path.exists():
        os.chmod(env_path, 0o600)
        text = env_path.read_text(encoding="utf-8")
        existing = parse_env_file(env_path)
        lines = text.splitlines()
        if not existing.get(APPS_SECRET_KEY):
            lines = [ln for ln in lines if ln.strip() != f"{APPS_SECRET_KEY}="]
            lines.append(f"{APPS_SECRET_KEY}={secrets.token_urlsafe(32)}")
        if not existing.get(MQTT_KEY):
            lines = [ln for ln in lines if ln.strip() != f"{MQTT_KEY}="]
            lines.append(f"{MQTT_KEY}={new_relay_key()}")
        if lines != text.splitlines():
            write_private(env_path, "\n".join(lines) + "\n")
        return False
    lines = []
    for line in example_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("DOTTY_ADMIN_TOKEN="):
            line = "DOTTY_ADMIN_TOKEN=" + secrets.token_urlsafe(32)
        elif line.startswith(f"{APPS_SECRET_KEY}="):
            line = f"{APPS_SECRET_KEY}=" + secrets.token_urlsafe(32)
        elif line.startswith(f"{MQTT_KEY}="):
            line = f"{MQTT_KEY}=" + new_relay_key()
        elif line.startswith("PI_IP="):
            line = "PI_IP=" + detect()
        elif line.startswith("MODELS_DIR="):
            line = f"MODELS_DIR={Path.home() / 'stackchan-models'}"
        lines.append(line)
    write_private(env_path, "\n".join(lines) + "\n")
    return True


def build_values(env_path: Path, hermes_env: Path, environ=os.environ) -> dict[str, str]:
    values = dict(DEFAULTS)
    values.update({k: v for k, v in parse_env_file(env_path).items() if v or k not in DEFAULTS})
    for key in ("DOTTY_ADMIN_TOKEN", "PI_IP"):
        if key in environ and key not in values:
            values[key] = environ[key]
    hermes = parse_env_file(hermes_env)
    for key in VOICE_ENV_KEYS:
        if not values.get(key) and hermes.get(key):
            values[key] = hermes[key]
    return values


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--env", type=Path, default=HERE / ".env")
    ap.add_argument("--template", type=Path, default=HERE / "config.template.yaml")
    ap.add_argument("--out", type=Path, default=HERE / "data" / ".config.yaml")
    ap.add_argument("--voice-env-out", type=Path, default=HERE / "data" / "voice.env")
    ap.add_argument("--dashboard-env-out", type=Path, default=HERE / "data" / "dashboard.env")
    ap.add_argument("--relay-env-out", type=Path, default=HERE / "data" / "mqtt-gateway.env")
    ap.add_argument("--hermes-env", type=Path,
                    default=Path.home() / ".hermes" / "profiles" / "stackchan" / ".env")
    ap.add_argument("--init-env", action="store_true", help="create .env if missing, then exit")
    args = ap.parse_args(argv)
    if args.init_env:
        try:
            created = init_env(args.env, HERE / ".env.example")
        except ConfigError as exc:
            print(f"render_config: {exc}", file=sys.stderr)
            return 2
        print(f"{'created' if created else 'kept'} {args.env} (mode 600)")
        return 0
    try:
        values = build_values(args.env, args.hermes_env)
        text = render(args.template.read_text(encoding="utf-8"), values)
        voice_env = render_voice_env(values)
        dashboard_env = render_dashboard_env(values, parse_env_file(args.dashboard_env_out))
        relay_env = render_relay_env(values)
    except ConfigError as exc:
        print(f"render_config: {exc}", file=sys.stderr)
        return 2
    write_private(args.out, text)
    write_private(args.voice_env_out, voice_env)
    write_private(args.dashboard_env_out, dashboard_env)
    write_private(args.relay_env_out, relay_env)
    if not values.get("DEEPSEEK_API_KEY"):
        print("render_config: DEEPSEEK_API_KEY not found; think_hard will say it cannot reason", file=sys.stderr)
    print(f"rendered {args.out} and {args.voice_env_out} (mode 600), LLM={values['LLM_PROVIDER']}, "
          f"voice={values['VOICE_TRANSPORT']}{' (control over TLS)' if values.get('VOICE_TLS') == 'true' else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
