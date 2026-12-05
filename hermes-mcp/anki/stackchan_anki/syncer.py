"""Sync with AnkiWeb, download only for anything that replaces a whole collection.

The rule that protects the owner's online collection: **this module never uploads a collection.**

* A normal (incremental) sync is how review results reach AnkiWeb. It is allowed.
* When the server asks for a *full* sync, the only direction ever used is **download**: AnkiWeb overwrites
  the local copy. ``full_download`` has no ``upload`` parameter and passes the literal ``upload=False``;
  it is the only call to ``full_upload_or_download`` in the package (a test reads the source to prove it).
* ``required == FULL_UPLOAD`` (the server wants ours), or any value this code does not know, raises
  ``FullUploadRefused`` and nothing is sent. Reviews stay local until the owner sorts it out in Anki.

Errors are reduced to a short spoken reason; backend messages (which can carry URLs) are not passed on.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

log = logging.getLogger("stackchan_anki")

# anki.sync_pb2.SyncCollectionResponse.ChangesRequired (a test pins these to the installed library)
NO_CHANGES, NORMAL_SYNC, FULL_SYNC, FULL_DOWNLOAD, FULL_UPLOAD = 0, 1, 2, 3, 4
_DONE = frozenset({NO_CHANGES, NORMAL_SYNC})
_DOWNLOAD = frozenset({FULL_SYNC, FULL_DOWNLOAD})


class SyncRefused(Exception):
    """A sync was not done; the message is safe to say aloud. ``code`` is the short class the dashboard and the robot
    show (one of ``stackchan_apps.anki_study.SYNC_RESULTS``)."""
    code = "failed"


class FullUploadRefused(SyncRefused):
    """AnkiWeb asked for a full upload (or something unrecognised): refused by design."""
    code = "refused"


class SyncFailed(SyncRefused):
    """Network, login or server trouble."""

    def __init__(self, message: str, code: str = "failed") -> None:
        super().__init__(message)
        self.code = code


def full_download(col: Any, auth: Any) -> None:
    """Replace the local collection with AnkiWeb's. The ONLY full-sync call in this package."""
    col.close_for_full_sync()
    col.full_upload_or_download(auth=auth, server_usn=None, upload=False)
    col.reopen(after_full_sync=True)


def sync(col: Any, auth: Any, *, backup_dir: Path | None = None) -> tuple[str, str]:
    """Sync ``col``. Returns ``(result, new_endpoint)``: result is ``"synced"`` or ``"downloaded"``.

    ``new_endpoint`` is the server's redirect (empty when none). Raises ``FullUploadRefused`` / ``SyncFailed``.
    """
    try:
        out = col.sync_collection(auth, False)
    except Exception as exc:  # noqa: BLE001 - turned into a spoken reason, never the backend's text
        raise _failed(exc) from exc
    endpoint = getattr(out, "new_endpoint", "") or ""
    if endpoint:
        auth.endpoint = endpoint
    if out.required in _DONE:
        return "synced", endpoint
    if out.required not in _DOWNLOAD:  # FULL_UPLOAD, or a value from a newer library
        raise FullUploadRefused(
            "AnkiWeb wants a full upload of this collection. I refuse to do that, so nothing was changed "
            "online. Sync once from the Anki app on your phone or computer, then try again.")
    try:
        if backup_dir is not None:  # reviews not yet synced would be replaced: keep a restorable copy
            backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            col.create_backup(backup_folder=str(backup_dir), force=True, wait_for_completion=True)
        full_download(col, auth)
    except Exception as exc:  # noqa: BLE001
        raise _failed(exc) from exc
    return "downloaded", endpoint


def _failed(exc: Exception) -> SyncFailed:
    kind = str(getattr(getattr(exc, "kind", None), "name", getattr(exc, "kind", "")) or "").upper()
    name = type(exc).__name__
    log.warning("sync failed (%s)", name)  # the class only: backend messages can carry URLs
    if "AUTH" in kind:
        return SyncFailed("AnkiWeb did not accept the saved login. The owner needs to run the Anki login script again.", "auth")
    if name == "NetworkError" or "NETWORK" in kind or isinstance(exc, (OSError, TimeoutError)):
        return SyncFailed("I couldn't reach the sync server.", "network")
    return SyncFailed("The sync did not work.")
