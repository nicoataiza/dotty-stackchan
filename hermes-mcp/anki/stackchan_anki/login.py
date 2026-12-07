"""Owner-run AnkiWeb login: ask for the account, keep only the sync key, do the first (download-only) sync.

Run through ``deploy/pi/anki-login.sh``. The steps:

1. Prompt for the username and (hidden) password. The password goes to the anki library and nowhere else:
   not to disk, not to a log, not to the environment.
2. The library returns a sync key (hkey). Only that key (and the endpoint, when it is not AnkiWeb) is written
   to the Hermes profile ``.env`` (mode 600), replacing any earlier value, so a rerun is idempotent.
   The key is never printed.
3. The first sync runs through ``Reviewer``, i.e. ``syncer``: download only. Deck names and due counts are printed.

Nothing here can upload a collection.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import argparse
import getpass
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable

from .config import DIR_ENV, ENDPOINT_ENV, HKEY_ENV, Config

DEFAULT_ENV_FILE = "~/.hermes/profiles/stackchan/.env"
_KEYS = (HKEY_ENV, ENDPOINT_ENV)
_SAFE_VALUE = re.compile(r"^[\x21-\x7e]+$")  # printable ASCII, no spaces or newlines: safe on one .env line


class LoginError(Exception):
    """Something the owner can fix; the message is safe to print."""


def obtain_hkey(username: str, password: str, endpoint: str) -> str:
    """Exchange the account for a sync key through the anki library (no collection needed)."""
    from anki._backend import RustBackend
    from anki.sync_pb2 import SyncLoginRequest

    try:
        auth = RustBackend(langs=["en"]).sync_login(
            SyncLoginRequest(username=username, password=password, endpoint=endpoint or None))
    except Exception as exc:  # noqa: BLE001 - the library's text can carry the server's wording; say only what matters
        kind = str(getattr(getattr(exc, "kind", None), "name", ""))
        raise LoginError("AnkiWeb rejected that username or password." if kind == "AUTH"
                         else f"Login failed ({type(exc).__name__}); check the network.") from exc
    return auth.hkey


def store_credentials(env_file: Path, hkey: str, endpoint: str = "") -> None:
    """Write the hkey (and endpoint, or drop a stale one) into ``env_file``, mode 600; other lines are kept."""
    if not _SAFE_VALUE.match(hkey) or (endpoint and not _SAFE_VALUE.match(endpoint)):
        raise LoginError("the sync key or endpoint has characters that cannot go in a .env file")
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    lines = [ln for ln in lines if ln.split("=", 1)[0].strip() not in _KEYS]
    lines.append(f"{HKEY_ENV}={hkey}")
    if endpoint:
        lines.append(f"{ENDPOINT_ENV}={endpoint}")
    env_file.parent.mkdir(parents=True, exist_ok=True)
    tmp = env_file.with_name(env_file.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    os.replace(tmp, env_file)
    os.chmod(env_file, 0o600)


def first_sync(cfg: Config, out: Callable[[str], Any] = print) -> bool:
    """Download-only sync, then list the decks. Returns False (after saying why) when it did not work."""
    from .session import Busy, Reviewer

    reviewer = Reviewer(cfg)
    try:
        synced = reviewer.sync_now()
        if not synced["ok"]:
            out(synced["say"])
            return False
        listing = reviewer.decks()
    except Busy as exc:
        out(str(exc))
        return False
    finally:
        reviewer.shutdown()
    for row in listing["decks"]:
        out(f"  {row['name']}: {row['due']} due")
    out(f"{len(listing['decks'])} deck(s) on this Pi. Reviews will sync back to AnkiWeb.")
    return True


def main(argv: list[str] | None = None, *, ask_user: Callable[[str], str] = input,
         ask_secret: Callable[[str], str] = getpass.getpass) -> int:
    ap = argparse.ArgumentParser(description="Log in to AnkiWeb and do the first download-only sync.")
    ap.add_argument("--env-file", type=Path, default=Path(DEFAULT_ENV_FILE).expanduser(),
                    help="Hermes profile .env that receives the sync key")
    ap.add_argument("--data-dir", type=Path, default=None, help=f"local profile directory (else ${DIR_ENV} or the default)")
    ap.add_argument("--endpoint", default="", help="sync server URL; leave out for AnkiWeb")
    args = ap.parse_args(argv)
    username = ask_user("AnkiWeb email: ").strip()
    password = ask_secret("AnkiWeb password (hidden): ")
    if not username or not password:
        print("A username and password are both needed.", file=sys.stderr)
        return 2
    try:
        hkey = obtain_hkey(username, password, args.endpoint.strip())
        store_credentials(args.env_file, hkey, args.endpoint.strip())
    except LoginError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Saved the sync key to {args.env_file} (mode 600). The password was not stored.")
    env = dict(os.environ) | {HKEY_ENV: hkey, ENDPOINT_ENV: args.endpoint.strip()}
    if args.data_dir:
        env[DIR_ENV] = str(args.data_dir)
    return 0 if first_sync(Config.from_env(env)) else 1


if __name__ == "__main__":
    sys.exit(main())
