"""Unit tests for the /xiaozhi/admin/* auth middleware (http_server.py).

The middleware gates the admin surface behind X-Admin-Token when
DOTTY_ADMIN_TOKEN is set, and is a transparent no-op when it isn't (so the
patch is backward-compatible until a token is provisioned across all callers).
core.* imports are stubbed so the module loads without a container; aiohttp is
real.
"""
import asyncio
import importlib.util as _ilu
import os
import pathlib
import sys
import unittest
from unittest.mock import MagicMock

for _n in (
    "config", "config.logger", "core", "core.api", "core.api.ota_handler",
    "core.api.vision_handler", "core.api.robot_apps", "core.portal_bridge", "core.utils",
):
    sys.modules.setdefault(_n, MagicMock())
sys.modules["config.logger"].setup_logging = lambda: MagicMock()  # type: ignore[attr-defined]
sys.modules["core.portal_bridge"].active_connections = {}  # type: ignore[attr-defined]

# The DOTTY DeviceCommand seam is a real, dependency-free module — load it by
# path and install it at its container import path so http_server.py binds the
# real id/lock logic instead of a MagicMock attribute.
_DC_PY = (
    pathlib.Path(__file__).parent.parent
    / "custom-providers" / "xiaozhi-patches" / "device_command.py"
)
_dc_spec = _ilu.spec_from_file_location("core.utils.device_command", _DC_PY)
_dc_mod = _ilu.module_from_spec(_dc_spec)  # type: ignore[arg-type]
_dc_spec.loader.exec_module(_dc_mod)  # type: ignore[union-attr]
sys.modules["core.utils"].device_command = _dc_mod  # type: ignore[attr-defined]
sys.modules["core.utils.device_command"] = _dc_mod

_SERVER_PY = (
    pathlib.Path(__file__).parent.parent
    / "custom-providers" / "xiaozhi-patches" / "http_server.py"
)
_spec = _ilu.spec_from_file_location("http_server_auth_under_test", _SERVER_PY)
_mod = _ilu.module_from_spec(_spec)  # type: ignore[arg-type]
_spec.loader.exec_module(_mod)  # type: ignore[union-attr]

_mw = _mod._dotty_admin_auth_middleware
_SENTINEL = object()


async def _pass_handler(request):
    return _SENTINEL


class _Req:
    def __init__(self, path, token_header=None):
        self.path = path
        self.headers = {} if token_header is None else {"X-Admin-Token": token_header}


def _run(req):
    return asyncio.run(_mw(req, _pass_handler))


class AdminAuthMiddlewareTests(unittest.TestCase):

    def setUp(self):
        self._prev = os.environ.get("DOTTY_ADMIN_TOKEN")
        self._prev_req = os.environ.pop("DOTTY_ADMIN_AUTH_REQUIRED", None)

    def tearDown(self):
        if self._prev is None:
            os.environ.pop("DOTTY_ADMIN_TOKEN", None)
        else:
            os.environ["DOTTY_ADMIN_TOKEN"] = self._prev
        os.environ.pop("DOTTY_ADMIN_AUTH_REQUIRED", None)
        if self._prev_req is not None:
            os.environ["DOTTY_ADMIN_AUTH_REQUIRED"] = self._prev_req

    # ── token unset → enforcement off (backward compatible) ──────────────────

    def test_unset_token_passes_admin_route(self):
        os.environ.pop("DOTTY_ADMIN_TOKEN", None)
        self.assertIs(_run(_Req("/xiaozhi/admin/say")), _SENTINEL)

    def test_empty_token_without_required_flag_stays_permissive(self):
        # Legacy / non-Pi deploys: compose passes DOTTY_ADMIN_TOKEN= (empty) when no token is provisioned.
        os.environ["DOTTY_ADMIN_TOKEN"] = ""
        os.environ.pop("DOTTY_ADMIN_AUTH_REQUIRED", None)
        self.assertIs(_run(_Req("/xiaozhi/admin/say")), _SENTINEL)

    def test_whitespace_only_token_fails_closed_503(self):
        # Behaviour change: a whitespace-only secret used to strip to empty and open every admin route.
        for blank in ("   ", "\n", "\t "):
            os.environ["DOTTY_ADMIN_TOKEN"] = blank
            self.assertEqual(_run(_Req("/xiaozhi/admin/say")).status, 503)
            self.assertEqual(_run(_Req("/xiaozhi/admin/say", token_header="")).status, 503)

    def test_required_flag_fails_closed_for_unset_and_empty_token(self):
        os.environ["DOTTY_ADMIN_AUTH_REQUIRED"] = "1"
        os.environ.pop("DOTTY_ADMIN_TOKEN", None)
        self.assertEqual(_run(_Req("/xiaozhi/admin/say")).status, 503)
        os.environ["DOTTY_ADMIN_TOKEN"] = ""
        self.assertEqual(_run(_Req("/xiaozhi/admin/say", token_header="x")).status, 503)

    def test_required_flag_does_not_gate_non_admin_paths_or_a_valid_token(self):
        os.environ["DOTTY_ADMIN_AUTH_REQUIRED"] = "true"
        os.environ["DOTTY_ADMIN_TOKEN"] = "   "
        self.assertIs(_run(_Req("/xiaozhi/ota/")), _SENTINEL)
        os.environ["DOTTY_ADMIN_TOKEN"] = "s3cret"
        self.assertIs(_run(_Req("/xiaozhi/admin/say", token_header="s3cret")), _SENTINEL)
        self.assertEqual(_run(_Req("/xiaozhi/admin/say")).status, 401)

    # ── token set → enforced on admin routes ─────────────────────────────────

    def test_set_token_correct_header_passes(self):
        os.environ["DOTTY_ADMIN_TOKEN"] = "s3cret"
        self.assertIs(_run(_Req("/xiaozhi/admin/say", token_header="s3cret")), _SENTINEL)

    def test_set_token_missing_header_401(self):
        os.environ["DOTTY_ADMIN_TOKEN"] = "s3cret"
        resp = _run(_Req("/xiaozhi/admin/inject-text"))
        self.assertEqual(resp.status, 401)

    def test_set_token_wrong_header_401(self):
        os.environ["DOTTY_ADMIN_TOKEN"] = "s3cret"
        resp = _run(_Req("/xiaozhi/admin/set-state", token_header="nope"))
        self.assertEqual(resp.status, 401)

    def test_non_ascii_header_is_401_not_crash(self):
        # A latin-1 header byte (>0x7f) must not raise TypeError out of
        # compare_digest (→ 500); it's just a wrong token → clean 401.
        os.environ["DOTTY_ADMIN_TOKEN"] = "s3cret"
        resp = _run(_Req("/xiaozhi/admin/say", token_header="caf\xe9"))
        self.assertEqual(resp.status, 401)

    def test_whitespace_padded_token_matches_symmetrically(self):
        # Env token and header both carry incidental whitespace (e.g. a
        # trailing newline from an env file) → still matches after strip.
        os.environ["DOTTY_ADMIN_TOKEN"] = "  s3cret\n"
        self.assertIs(
            _run(_Req("/xiaozhi/admin/say", token_header="  s3cret\n")), _SENTINEL
        )

    # ── non-admin paths are never gated ──────────────────────────────────────

    def test_set_token_does_not_gate_ota(self):
        os.environ["DOTTY_ADMIN_TOKEN"] = "s3cret"
        self.assertIs(_run(_Req("/xiaozhi/ota/")), _SENTINEL)

    def test_set_token_does_not_gate_vision(self):
        os.environ["DOTTY_ADMIN_TOKEN"] = "s3cret"
        self.assertIs(_run(_Req("/mcp/vision/explain")), _SENTINEL)


if __name__ == "__main__":
    unittest.main()
