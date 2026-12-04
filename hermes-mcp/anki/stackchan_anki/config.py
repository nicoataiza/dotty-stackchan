"""Where the Anki profile lives and which credentials the server was started with.

Everything comes from the environment (set by ``hermes-profile/mcp/anki.yaml`` from the profile ``.env``):

* ``STACKCHAN_ANKI_HKEY``      the sync key from the owner's login (never the password); absent = feature off
* ``STACKCHAN_ANKI_ENDPOINT``  optional sync server URL (a local test server); empty = AnkiWeb
* ``STACKCHAN_ANKI_DIR``       the local profile directory, default ``~/.local/share/stackchan-anki``

``Config`` never prints or logs the hkey: ``repr`` hides it.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

HKEY_ENV = "STACKCHAN_ANKI_HKEY"
ENDPOINT_ENV = "STACKCHAN_ANKI_ENDPOINT"
DIR_ENV = "STACKCHAN_ANKI_DIR"
DEFAULT_DIR = "~/.local/share/stackchan-anki"


def env_value(env: Mapping[str, str], name: str) -> str:
    """A real value: trimmed, unquoted, and not an unexpanded ``${NAME}`` or ``<placeholder>``."""
    value = str(env.get(name, "")).strip().strip("\"'").strip()
    return "" if value.startswith(("${", "<")) else value


@dataclass(frozen=True)
class Config:
    data_dir: Path
    hkey: str = field(default="", repr=False)  # a secret: kept out of repr and logs
    endpoint: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Config":
        env = os.environ if env is None else env
        data_dir = env_value(env, DIR_ENV) or DEFAULT_DIR
        return cls(Path(data_dir).expanduser(), env_value(env, HKEY_ENV), env_value(env, ENDPOINT_ENV))

    @property
    def enabled(self) -> bool:
        return bool(self.hkey)

    @property
    def collection_path(self) -> Path:
        return self.data_dir / "collection.anki2"

    @property
    def state_path(self) -> Path:
        return self.data_dir / "state.json"

    @property
    def log_path(self) -> Path:
        return self.data_dir / "session-log.jsonl"

    @property
    def lock_path(self) -> Path:
        return self.data_dir / "collection.lock"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"
