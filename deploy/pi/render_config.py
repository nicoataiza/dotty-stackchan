#!/usr/bin/env python3
"""Render deploy/pi/config.template.yaml into deploy/pi/data/.config.yaml, and bootstrap deploy/pi/.env.

Usage (on the Pi, from deploy/pi/):
    render_config.py --init-env                      # create .env (token generated) if missing
    render_config.py                                 # render data/.config.yaml
Values come from .env; API_SERVER_KEY falls back to the Hermes `stackchan` profile .env. Secrets are
never printed. Output and .env are mode 600. Placeholders are substituted in the parsed YAML (not
in text), so a value can never inject YAML. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import os
import re
import secrets
import socket
import sys
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
MIN_TOKEN_LEN = 24
NUM_KEYS = {"TZ_OFFSET"}   # a field that is exactly "${TZ_OFFSET}" renders as a YAML number (hours), not a string
PLACEHOLDER = re.compile(r"\$\{([A-Z0-9_]+)\}")
DEFAULTS = {"TZ": "UTC"}
TZ_OFFSET_RE = re.compile(r"[+-]?\d{1,2}(\.\d+)?")


def local_tz_offset_hours() -> str:
    """Host's current UTC offset in hours (e.g. "10.5" for Adelaide in summer). Used when TZ_OFFSET is
    unset, so DST is followed at each render; fractional offsets are fine (the OTA handler converts to minutes)."""
    return f"{time.localtime().tm_gmtoff / 3600:g}"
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
    if not values.get("API_SERVER_KEY"):
        raise ConfigError("API_SERVER_KEY missing (expected in the Hermes stackchan profile .env)")
    if "<" in values.get("MODELS_DIR", ""):
        raise ConfigError("MODELS_DIR in deploy/pi/.env is still the <MODELS_DIR> placeholder")
    pi_ip = values.get("PI_IP", "")
    if not HOST_RE.match(pi_ip):
        raise ConfigError("PI_IP must be an IPv4 address or hostname")
    tz = values.get("TZ_OFFSET", "")
    if not TZ_OFFSET_RE.fullmatch(tz) or abs(float(tz)) > 14:
        raise ConfigError("TZ_OFFSET must be hours like +10, -5 or 10.5 (or unset to follow the host timezone)")


def substitute(node, values: dict[str, str]):
    """Replace ${NAME} in every string of a parsed YAML tree; unknown names are an error."""
    if isinstance(node, dict):
        return {k: substitute(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [substitute(v, values) for v in node]
    if isinstance(node, str):
        whole = PLACEHOLDER.fullmatch(node)
        if whole and whole.group(1) in NUM_KEYS and whole.group(1) in values:
            hours = float(values[whole.group(1)])
            return int(hours) if hours.is_integer() else hours

        def repl(m):
            if m.group(1) not in values:
                raise ConfigError(f"template placeholder ${{{m.group(1)}}} has no value")
            return values[m.group(1)]
        return PLACEHOLDER.sub(repl, node)
    return node


def render(template_text: str, values: dict[str, str]) -> str:
    validate(values)
    tree = substitute(yaml.safe_load(template_text), values)
    return yaml.safe_dump(tree, sort_keys=False, allow_unicode=True, width=1000)


def write_private(path: Path, text: str) -> None:
    """Atomic write with mode 600 from the first byte."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def detect_ip() -> str:
    """First non-loopback IPv4 of this host (no packets are sent by a UDP connect)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))
        return s.getsockname()[0]


def init_env(env_path: Path, example_path: Path, detect=detect_ip) -> bool:
    """Create .env from the example with a fresh token and detected IP. Never overwrites."""
    if env_path.exists():
        os.chmod(env_path, 0o600)
        return False
    lines = []
    for line in example_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("DOTTY_ADMIN_TOKEN="):
            line = "DOTTY_ADMIN_TOKEN=" + secrets.token_urlsafe(32)
        elif line.startswith("PI_IP="):
            line = "PI_IP=" + detect()
        elif line.startswith("MODELS_DIR="):
            line = f"MODELS_DIR={Path.home() / 'stackchan-models'}"
        lines.append(line)
    write_private(env_path, "\n".join(lines) + "\n")
    return True


def build_values(env_path: Path, hermes_env: Path, environ=os.environ) -> dict[str, str]:
    values = dict(DEFAULTS)
    values.update(parse_env_file(env_path))
    if not values.get("TZ_OFFSET"):
        values["TZ_OFFSET"] = local_tz_offset_hours()
    for key in ("DOTTY_ADMIN_TOKEN", "PI_IP"):
        if key in environ and key not in values:
            values[key] = environ[key]
    if not values.get("API_SERVER_KEY"):
        key = parse_env_file(hermes_env).get("API_SERVER_KEY")
        if key:
            values["API_SERVER_KEY"] = key
    return values


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--env", type=Path, default=HERE / ".env")
    ap.add_argument("--template", type=Path, default=HERE / "config.template.yaml")
    ap.add_argument("--out", type=Path, default=HERE / "data" / ".config.yaml")
    ap.add_argument("--hermes-env", type=Path,
                    default=Path.home() / ".hermes" / "profiles" / "stackchan" / ".env")
    ap.add_argument("--init-env", action="store_true", help="create .env if missing, then exit")
    args = ap.parse_args(argv)
    if args.init_env:
        created = init_env(args.env, HERE / ".env.example")
        print(f"{'created' if created else 'kept'} {args.env} (mode 600)")
        return 0
    try:
        text = render(args.template.read_text(encoding="utf-8"),
                      build_values(args.env, args.hermes_env))
    except ConfigError as exc:
        print(f"render_config: {exc}", file=sys.stderr)
        return 2
    write_private(args.out, text)
    print(f"rendered {args.out} (mode 600)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
