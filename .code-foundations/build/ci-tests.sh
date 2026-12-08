#!/usr/bin/env bash
# CI-equivalent gate (mirrors .github/workflows/ci.yml): ruff + both pytest runs, Python 3.12.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
D=(--python 3.12 --no-project --with pytest --with pytest-cov --with 'fastapi>=0.115,<1' --with 'uvicorn[standard]>=0.34,<1' --with 'pydantic>=2.9,<3' --with 'jinja2>=3.1,<4' --with 'python-multipart>=0.0.9,<1' --with 'prometheus-client>=0.20,<1' --with 'PyYAML>=6.0,<7' --with 'numpy>=1.24,<3' --with 'aiohttp>=3.9,<4' --with 'requests>=2.31,<3' --with 'httpx>=0.27,<1' --with 'icalendar>=6,<8' --with 'recurring-ical-events>=3,<4' --with 'anki>=25,<27' --with 'cryptography>=42,<47')
uvx ruff check .
if [[ $# -gt 0 ]]; then uv run "${D[@]}" pytest -q "$@"; exit; fi
uv run "${D[@]}" pytest tests/ custom-providers/pi_voice/tests/ custom-providers/hermes_voice/tests/ hermes-mcp/voice/tests/ hermes-mcp/robot/tests/ hermes-mcp/calendar/tests/ hermes-mcp/anki/tests/ -q --cov --cov-report=
uv run "${D[@]}" pytest dotty-behaviour/tests/ -q --cov --cov-append --cov-report=term --cov-fail-under=56
