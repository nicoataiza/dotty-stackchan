"""The dashboard's Pi profile switch and its startup login gate.

``DOTTY_DASHBOARD_PROFILE=pi`` turns the dashboard into the standalone-Pi page (stock-firmware cards
plus Hermes memory, ``bridge/pi_dashboard.py``). On that profile the process **refuses to start**
without a login: ``require_login`` is called by ``bridge.py`` before anything is served, so a
LAN-exposed dashboard can never come up open. Other deploys keep Basic auth opt-in.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import os
from typing import Mapping

MIN_PASSWORD_LEN = 12
_PLACEHOLDERS = ("changeme", "change-me", "change_me", "<password", "your-password", "your_password")


class LoginConfigError(RuntimeError):
    """The Pi dashboard's credentials are missing or too weak; the message never contains them."""


def is_pi_profile(environ: Mapping[str, str] = os.environ) -> bool:
    return environ.get("DOTTY_DASHBOARD_PROFILE", "").strip().lower() == "pi"


PI_PROFILE = is_pi_profile()


def api_docs_kwargs(pi: bool = PI_PROFILE) -> dict[str, None]:
    """FastAPI arguments that switch off ``/docs``, ``/redoc`` and ``/openapi.json`` on the Pi profile.

    They are served without a login and list every route (including the admin ones), so a LAN-exposed
    dashboard must not offer them. Other deploys keep FastAPI's defaults.
    """
    return {"docs_url": None, "redoc_url": None, "openapi_url": None} if pi else {}


def require_login(environ: Mapping[str, str] = os.environ) -> None:
    """Raise ``LoginConfigError`` unless DOTTY_DASHBOARD_USER and DOTTY_DASHBOARD_PASS are usable
    (deploy/pi/.env calls them DASHBOARD_USER / DASHBOARD_PASS; compose maps them)."""
    user = environ.get("DOTTY_DASHBOARD_USER", "")
    password = environ.get("DOTTY_DASHBOARD_PASS", "")
    if not user.strip() or not password:
        raise LoginConfigError(
            "set DASHBOARD_USER and DASHBOARD_PASS in deploy/pi/.env: the Pi dashboard does not start without a login")
    if len(password) < MIN_PASSWORD_LEN:
        raise LoginConfigError(f"DASHBOARD_PASS must be at least {MIN_PASSWORD_LEN} characters")
    if password != password.strip() or any(p in password.lower() for p in _PLACEHOLDERS):
        raise LoginConfigError("DASHBOARD_PASS is a placeholder or has leading/trailing spaces; choose a real password")
