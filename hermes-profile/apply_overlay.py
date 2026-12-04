"""Idempotently apply the StackChan overlay to a Hermes profile directory.

Called by ``install.sh`` on the Pi. Managed pieces:

* ``config.yaml``  = existing file deep-merged with ``stackchan/config.overlay.yaml``,
  plus every ``mcp/<name>.yaml`` as ``mcp_servers.<name>``. Written only when the
  parsed result differs, so a second run leaves the file byte-identical.
* Optional tools (Phase 7) are offered only while their secret is in the profile ``.env``:
  the built-in ``web`` toolset needs one search-provider key (``OPTIONAL_TOOLSETS``) or the explicit
  ``STACKCHAN_WEB_KEYLESS=1`` opt-in (Hermes's keyless free tier), and an MCP
  file may list ``stackchan_requires_env`` names (calendar: the ICS URLs; anki: the sync key written by
  ``deploy/pi/anki-login.sh``). Without them the
  toolset is not in the allow-list, the MCP server is removed from ``config.yaml`` and the
  matching SOUL block (``soul/web.md``, ``soul/calendar.md``, ``soul/anki.md``) is left out, so a rerun after the
  owner adds or removes a key is all it takes.
* ``SOUL.md``      = ``stackchan/SOUL.md`` followed by one marked block per
  ``soul/<name>.md`` (sorted by name).
* ``.env``         = required names present (API key generated, DeepSeek key copied
  from the default profile), mode 600. Values are never printed.

Needs PyYAML (present on the Pi's system Python).
"""
from __future__ import annotations

import argparse
import copy
import os
import re
import secrets
import sys
from pathlib import Path

import yaml

MARK_BEGIN = "<!-- stackchan:soul:{name}:begin -->"
MARK_END = "<!-- stackchan:soul:{name}:end -->"
_BLOCK_RE = re.compile(r"\n*<!-- stackchan:soul:([\w.-]+):begin -->.*?<!-- stackchan:soul:\1:end -->\n?", re.S)
_NAME_RE = re.compile(r"^[A-Za-z0-9][\w.-]*$")
_ENV_KEY_RE = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")

ENV_DEFAULTS = {
    "API_SERVER_ENABLED": "true",
    "API_SERVER_HOST": "127.0.0.1",  # loopback only; consumers use host networking
    "API_SERVER_PORT": "8650",
    # Phase 6 photo sink (xiaozhi, loopback only): robot_what_do_you_see polls it for the robot's photo.
    "DOTTY_VISION_LATEST_URL": "http://127.0.0.1:8003/mcp/vision/latest",
    # xiaozhi's admin base (the tools append /xiaozhi/admin/...); host networking puts it on loopback.
    "DOTTY_ADMIN_URL": "http://127.0.0.1:8003",
}
ADMIN_TOKEN_KEY = "DOTTY_ADMIN_TOKEN"
# deploy/pi/.env's one owner-facing firmware switch (stock | nous-girl); copied into the profile .env so the
# robot MCP server (robot.yaml) sees the same value as the xiaozhi container and the dashboard.
FIRMWARE_KEY = "STACKCHAN_FIRMWARE"
FIRMWARES = ("stock", "nous-girl")
# Built-in toolsets added to the allow-list only while one of these profile .env names holds a value.
# Names are the ones Hermes's web_tools.py reads; with none set there is no web backend to offer
# (and web.keyless_fallback is switched off in the overlay, so nothing goes out anonymously).
OPTIONAL_TOOLSETS = {
    "web": ("TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY", "EXA_API_KEY", "FIRECRAWL_API_KEY",
            "PERPLEXITY_API_KEY", "PARALLEL_API_KEY", "KEENABLE_API_KEY"),
}
# Explicit opt-in (value "1") to Hermes's keyless free-tier search ring: turns `web` on with no key and
# sets web.keyless_fallback true. A configured provider key still wins (Hermes's own order).
KEYLESS_OPT_IN = "STACKCHAN_WEB_KEYLESS"
MCP_REQUIRES_KEY = "stackchan_requires_env"  # marker inside mcp/<name>.yaml; never written to Hermes's config
# soul/<name>.md blocks that describe an optional feature: included only while the feature is on.
OPTIONAL_SOUL = ("web", "calendar", "anki")
_TOKEN_RE = re.compile(r"[\x21-\x7e]{24,}")  # printable, no spaces or newlines (same floor as render_config.py)
# Provider keys copied from the default profile's .env when the profile lacks them.
ENV_COPIED = ("DEEPSEEK_API_KEY",)


class OverlayError(ValueError):
    """Bad overlay input; the message names the file and the fix."""


def load_yaml_mapping(path: Path) -> dict:
    """Read a YAML file that must hold a mapping (empty file = {})."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise OverlayError(f"{path}: cannot read as YAML ({exc})") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise OverlayError(f"{path}: top level must be a mapping, got {type(data).__name__}")
    return data


def deep_merge(base: dict, overlay: dict) -> dict:
    """Return base with overlay merged in: dicts merge recursively, all else is replaced."""
    out = copy.deepcopy(base)
    for key, val in overlay.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


def env_is_set(env: dict, name: str) -> bool:
    """A real value: non-empty after trimming quotes, and not an ``<angle-bracket>`` placeholder."""
    value = str(env.get(name, "")).strip().strip("\"'").strip()
    return bool(value) and not value.startswith("<")


def keyless_opted_in(env: dict) -> bool:
    return str(env.get(KEYLESS_OPT_IN, "")).strip().strip("\"'").strip() == "1"


def mcp_requirements(cfg: dict, name: str = "?") -> list[str]:
    reqs = cfg.get(MCP_REQUIRES_KEY, [])
    if not isinstance(reqs, list) or not all(isinstance(r, str) and r for r in reqs):
        raise OverlayError(f"mcp/{name}.yaml: {MCP_REQUIRES_KEY} must be a list of env names")
    return reqs


def features(mcp: dict, env: dict) -> dict[str, bool]:
    """Which optional features the profile ``env`` switches on: ``web`` and each MCP server name."""
    out = {name: any(env_is_set(env, k) for k in keys) for name, keys in OPTIONAL_TOOLSETS.items()}
    out["web"] = out["web"] or keyless_opted_in(env)
    for name, cfg in mcp.items():
        out[name] = all(env_is_set(env, r) for r in mcp_requirements(cfg, name))
    return out


def load_mcp_overlays(mcp_dir: Path) -> dict:
    """``mcp/<name>.yaml`` -> ``{name: server_config}``; each file is one server's config."""
    servers = {}
    for path in sorted(mcp_dir.glob("*.yaml")) if mcp_dir.is_dir() else []:
        if not _NAME_RE.match(path.stem):
            raise OverlayError(f"{path}: file name must be a plain server name")
        cfg = load_yaml_mapping(path)
        if not cfg:
            raise OverlayError(f"{path}: empty MCP server config")
        servers[path.stem] = cfg
    return servers


def allow_list(overlay: dict) -> list[str]:
    """The api_server toolset allow-list from the overlay (validated)."""
    tools = ((overlay.get("platform_toolsets") or {}).get("api_server"))
    if not isinstance(tools, list) or not all(isinstance(t, str) and t for t in tools):
        raise OverlayError("overlay: platform_toolsets.api_server must be a list of toolset names")
    return list(tools)


def build_config(existing: dict, overlay: dict, mcp: dict, env: dict | None = None) -> dict:
    """Merge overlay and MCP server configs into the existing profile config.

    With ``env`` (the profile ``.env``) optional features are gated on it; without, everything is on.
    """
    base_tools = allow_list(overlay)  # fail early on a bad allow-list
    on = features(mcp, env) if env is not None else None
    merged = deep_merge(existing, overlay)
    if on is not None:
        # Overlaid lists replace (deep_merge), so the allow-list is exact, never a union.
        extra = [t for t in OPTIONAL_TOOLSETS if on[t] and t not in base_tools]
        merged["platform_toolsets"]["api_server"] = base_tools + extra
        if keyless_opted_in(env):
            merged["web"]["keyless_fallback"] = True  # rescue stays as the overlay has it (off)
    servers = dict(merged.get("mcp_servers") or {})
    for name, cfg in mcp.items():
        if on is not None and not on[name]:
            servers.pop(name, None)  # key removed: stop offering the server
            continue
        servers[name] = {k: copy.deepcopy(v) for k, v in cfg.items() if k != MCP_REQUIRES_KEY}
    if servers:
        merged["mcp_servers"] = servers
    return merged


def render_soul(base: str, soul_dir: Path, on: dict[str, bool] | None = None) -> str:
    """Base SOUL text plus one marked block per soul/*.md; stable under repeated runs.

    ``on`` (feature -> enabled) drops the blocks of switched-off optional features.
    """
    text = _BLOCK_RE.sub("", base).rstrip("\n") + "\n"
    for path in sorted(soul_dir.glob("*.md")) if soul_dir.is_dir() else []:
        if not _NAME_RE.match(path.stem):
            raise OverlayError(f"{path}: file name must be a plain snippet name")
        if on is not None and path.stem in OPTIONAL_SOUL and not on.get(path.stem, False):
            continue
        body = path.read_text(encoding="utf-8").strip("\n")
        text += f"\n{MARK_BEGIN.format(name=path.stem)}\n{body}\n{MARK_END.format(name=path.stem)}\n"
    return text


def _write_private(path: Path, text: str) -> None:
    """Atomic write with mode 600 (config and .env may reference secrets)."""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def write_if_changed(path: Path, text: str) -> bool:
    """Write text unless the file already holds it. Returns True when written."""
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    _write_private(path, text)
    return True


def apply_config(profile_dir: Path, overlay_file: Path, mcp_dir: Path, env: dict | None = None) -> bool:
    cfg_path = profile_dir / "config.yaml"
    existing = load_yaml_mapping(cfg_path) if cfg_path.exists() else {}
    merged = build_config(existing, load_yaml_mapping(overlay_file), load_mcp_overlays(mcp_dir), env)
    if merged == existing and cfg_path.exists():
        return False  # semantically identical: keep Hermes's own formatting/comments
    return write_if_changed(cfg_path, yaml.safe_dump(merged, sort_keys=False, default_flow_style=False))


def apply_soul(profile_dir: Path, soul_file: Path, soul_dir: Path, on: dict[str, bool] | None = None) -> bool:
    return write_if_changed(profile_dir / "SOUL.md", render_soul(soul_file.read_text(encoding="utf-8"), soul_dir, on))


def parse_env(text: str) -> dict:
    out = {}
    for line in text.splitlines():
        m = _ENV_KEY_RE.match(line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


def read_admin_token(admin_env: Path) -> str:
    """The admin token from deploy/pi/.env; refuses a missing or unsafe one without echoing it."""
    token = parse_env(admin_env.read_text(encoding="utf-8")).get(ADMIN_TOKEN_KEY, "").strip() if admin_env.is_file() else ""
    if not _TOKEN_RE.fullmatch(token):
        raise OverlayError(f"{ADMIN_TOKEN_KEY} missing or unusable in {admin_env} (24+ printable characters, no spaces)")
    return token


def read_firmware(admin_env: Path) -> str | None:
    """STACKCHAN_FIRMWARE from deploy/pi/.env, or None when the file does not set it; refuses unknown names."""
    value = parse_env(admin_env.read_text(encoding="utf-8")).get(FIRMWARE_KEY, "").strip().strip("\"'").lower() if admin_env.is_file() else ""
    if value and value not in FIRMWARES:
        raise OverlayError(f"{FIRMWARE_KEY} in {admin_env} must be one of {', '.join(FIRMWARES)}")
    return value or None


def apply_env(profile_dir: Path, default_env: Path | None, admin_env: Path | None = None) -> list[str]:
    """Ensure required .env names exist. Returns the names added or changed (never values).

    With ``admin_env`` (deploy/pi/.env) the profile's ``DOTTY_ADMIN_TOKEN`` (and ``STACKCHAN_FIRMWARE``, when set
    there) is kept equal to the one there, so a rotated token or a firmware flip reaches the MCP servers on the
    next install run.
    """
    env_path = profile_dir / ".env"
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    have = {k for k, v in parse_env(text).items() if v}
    donor = parse_env(default_env.read_text(encoding="utf-8")) if default_env and default_env.is_file() else {}
    add: dict[str, str] = {}
    for key, val in ENV_DEFAULTS.items():
        if key not in have:
            add[key] = val
    if "API_SERVER_KEY" not in have:
        add["API_SERVER_KEY"] = secrets.token_urlsafe(32)
    for key in ENV_COPIED:
        if key not in have:
            val = donor.get(key, "")
            if not val or "\n" in val:
                raise OverlayError(f"{key} missing: set it in {env_path} (not found in the default profile .env)")
            add[key] = val
    changed: set[str] = set()
    if admin_env is not None:
        wanted = {ADMIN_TOKEN_KEY: read_admin_token(admin_env)}
        firmware = read_firmware(admin_env)
        if firmware:
            wanted[FIRMWARE_KEY] = firmware
        for key, value in wanted.items():
            current = parse_env(text).get(key, "")
            if current == value:
                continue
            if current:  # rotated or flipped: replace the line in place
                text = "\n".join(f"{key}={value}" if ln.strip().startswith(key + "=") else ln
                                 for ln in text.splitlines()) + "\n"
                changed.add(key)
            else:
                add[key] = value
    if add or changed:
        # drop empty placeholders for names we are about to define, then append
        kept = [ln for ln in text.splitlines() if not (_ENV_KEY_RE.match(ln.strip()) and ln.strip().split("=", 1)[0] in add)]
        text = "\n".join(kept).rstrip("\n") + "\n" + "".join(f"{k}={v}\n" for k, v in add.items())
        _write_private(env_path, text.lstrip("\n"))
    os.chmod(env_path, 0o600) if env_path.exists() else None
    return sorted(set(add) | changed)


def main(argv: list[str] | None = None) -> int:
    here = Path(__file__).resolve().parent
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--profile-dir", required=True, type=Path)
    ap.add_argument("--src", type=Path, default=here, help="hermes-profile/ directory")
    ap.add_argument("--admin-env", type=Path, default=None, help="deploy/pi/.env to copy DOTTY_ADMIN_TOKEN from")
    ap.add_argument("--default-env", type=Path, default=None, help="default profile .env to copy provider keys from")
    args = ap.parse_args(argv)
    if not args.profile_dir.is_dir():
        print(f"profile dir {args.profile_dir} does not exist; create it with `hermes profile create`", file=sys.stderr)
        return 2
    try:
        overlay_file = args.src / "stackchan" / "config.overlay.yaml"
        overlay = load_yaml_mapping(overlay_file)
        mcp = load_mcp_overlays(args.src / "mcp")
        added = apply_env(args.profile_dir, args.default_env, args.admin_env)
        env_path = args.profile_dir / ".env"
        env = parse_env(env_path.read_text(encoding="utf-8")) if env_path.exists() else {}
        on = features(mcp, env)
        changed = {
            "config.yaml": apply_config(args.profile_dir, overlay_file, args.src / "mcp", env),
            "SOUL.md": apply_soul(args.profile_dir, args.src / "stackchan" / "SOUL.md", args.src / "soul", on),
        }
        tools = allow_list(overlay) + [t for t in OPTIONAL_TOOLSETS if on[t]]
    except (OverlayError, OSError) as exc:
        print(f"install failed: {exc}", file=sys.stderr)
        return 1
    for name, did in changed.items():
        print(f"{name}: {'updated' if did else 'unchanged'}")
    print(f".env: {'added ' + ', '.join(added) if added else 'unchanged'}")
    print("allow-list: " + " ".join(tools))
    print("optional  : " + " ".join(f"{k}={'on' if v else 'off'}" for k, v in sorted(on.items())))
    return 0


if __name__ == "__main__":
    sys.exit(main())
