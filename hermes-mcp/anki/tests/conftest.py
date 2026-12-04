import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

pytest.importorskip("anki", reason="the anki package is not installed")

from anki_testkit import SyncServer  # noqa: E402


def _loopback(endpoint) -> bool:
    return str(endpoint or "").startswith("http://127.0.0.1:")


@pytest.fixture(autouse=True)
def never_reach_ankiweb(monkeypatch):
    """Safety net: any backend sync call in these tests must target a loopback server, never AnkiWeb."""
    from anki._backend import RustBackend

    def guard(name, endpoint_of):
        real = getattr(RustBackend, name)

        def wrapper(self, *args, **kwargs):
            endpoint = endpoint_of(args, kwargs)
            if not _loopback(endpoint):
                raise AssertionError(f"test tried {name} against {endpoint!r}: only the local test server is allowed")
            return real(self, *args, **kwargs)
        monkeypatch.setattr(RustBackend, name, wrapper)

    guard("sync_login", lambda a, k: (a[0] if a else k["input"]).endpoint)
    guard("sync_collection", lambda a, k: k.get("auth", a[0] if a else None).endpoint)
    guard("full_upload_or_download", lambda a, k: (a[0] if a else k["input"]).auth.endpoint)


@pytest.fixture()
def anki_server(tmp_path):
    server = SyncServer(tmp_path / "server")
    yield server
    server.stop()
