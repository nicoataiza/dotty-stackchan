"""The link from the Anki server to the deck-picker state shared with the dashboard and the robot.

The state class lives in ``hermes-mcp/apps/stackchan_apps/anki_study.py`` (one implementation for all three writers).
This server is started by file path, so ``stackchan_apps`` is found next to ``stackchan_anki`` in the repo when it is
not already importable. No state file configured, or the module missing, means the picker is simply off.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

from .config import Config

log = logging.getLogger("stackchan_anki")
APPS_DIR = Path(__file__).resolve().parents[2] / "apps"


def open_study(cfg: Config) -> Any:
    """An ``AnkiStudy`` for ``cfg.study_file`` or None (no file configured, or the module is not there)."""
    if cfg.study_file is None:
        return None
    try:
        from stackchan_apps.anki_study import AnkiStudy
    except ImportError:
        if str(APPS_DIR) not in sys.path:
            sys.path.append(str(APPS_DIR))
        try:
            from stackchan_apps.anki_study import AnkiStudy
        except ImportError:
            log.warning("deck picker off: stackchan_apps is not importable")
            return None
    return AnkiStudy(cfg.study_file)
