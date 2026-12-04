"""STACKCHAN_FIRMWARE reaches the Hermes profile .env from deploy/pi/.env (hermes-profile/apply_overlay.py)."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("apply_overlay_fw", ROOT / "hermes-profile" / "apply_overlay.py")
ao = importlib.util.module_from_spec(_spec)
sys.modules["apply_overlay_fw"] = ao
_spec.loader.exec_module(ao)

TOKEN = "t" * 40


def deploy_env(tmp_path, extra=""):
    path = tmp_path / "deploy.env"
    path.write_text(f"DOTTY_ADMIN_TOKEN={TOKEN}\n{extra}")
    return path


def profile(tmp_path):
    prof = tmp_path / "prof"
    prof.mkdir()
    (prof / ".env").write_text("DEEPSEEK_API_KEY=x\nAPI_SERVER_KEY=y\n")
    return prof


def test_firmware_is_copied_then_flipped_in_place_and_stable(tmp_path):
    prof = profile(tmp_path)
    added = ao.apply_env(prof, None, deploy_env(tmp_path, "STACKCHAN_FIRMWARE=nous-girl\n"))
    assert "STACKCHAN_FIRMWARE" in added
    assert (prof / ".env").read_text().count("STACKCHAN_FIRMWARE=nous-girl") == 1
    before = (prof / ".env").read_bytes()
    assert ao.apply_env(prof, None, deploy_env(tmp_path, "STACKCHAN_FIRMWARE=nous-girl\n")) == []
    assert (prof / ".env").read_bytes() == before
    assert ao.apply_env(prof, None, deploy_env(tmp_path, "STACKCHAN_FIRMWARE=stock\n")) == ["STACKCHAN_FIRMWARE"]
    text = (prof / ".env").read_text()
    assert text.count("STACKCHAN_FIRMWARE=") == 1 and "STACKCHAN_FIRMWARE=stock" in text


def test_absent_firmware_line_leaves_the_profile_alone(tmp_path):
    prof = profile(tmp_path)
    ao.apply_env(prof, None, deploy_env(tmp_path))
    assert "STACKCHAN_FIRMWARE" not in (prof / ".env").read_text()


@pytest.mark.parametrize("value", ["mystery", "Nous_Girl"])
def test_unknown_firmware_is_refused_and_the_profile_is_untouched(tmp_path, value):
    prof = profile(tmp_path)
    before = (prof / ".env").read_bytes()
    with pytest.raises(ao.OverlayError, match="STACKCHAN_FIRMWARE"):
        ao.apply_env(prof, None, deploy_env(tmp_path, f"STACKCHAN_FIRMWARE={value}\n"))
    assert (prof / ".env").read_bytes() == before


def test_read_firmware_accepts_quotes_and_case_and_a_missing_file(tmp_path):
    assert ao.read_firmware(deploy_env(tmp_path, 'STACKCHAN_FIRMWARE="Nous-Girl"\n')) == "nous-girl"
    assert ao.read_firmware(tmp_path / "missing.env") is None
