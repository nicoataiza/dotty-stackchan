"""docs/nous-girl-firmware-tools.json (read from the firmware source) and docs/nous-girl-firmware.md stay consistent.
AI-drafted (Claude Sonnet 5.5); human review pending."""
import json
import re
from pathlib import Path

DOCS = Path(__file__).resolve().parent.parent / "docs"
TOOLS = json.loads((DOCS / "nous-girl-firmware-tools.json").read_text(encoding="utf-8"))
BY_NAME = {t["name"]: t for t in TOOLS}
REPORT = (DOCS / "nous-girl-firmware.md").read_text(encoding="utf-8")


def test_DW_9_2_manifest_has_the_advertised_tools_in_the_stock_manifest_shape():
    assert len(TOOLS) == 51 and len(BY_NAME) == 51
    for tool in TOOLS:
        assert set(tool) == {"name", "description", "inputSchema"}
        assert tool["name"].startswith("self.") and tool["description"].strip()
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert set(schema.get("required", [])) <= set(schema["properties"])
        for prop in schema["properties"].values():
            assert prop["type"] in ("integer", "string", "boolean")


def test_manifest_excludes_user_only_and_unregistered_tools():
    for name in ("self.reboot", "self.upgrade_firmware", "self.get_system_info", "self.screen.snapshot",
                 "self.screen.preview_image", "self.assets.set_download_url", "self.screen.show_image"):
        assert name not in BY_NAME


def test_manifest_extraction_kept_defaults_ranges_and_comment_hidden_properties():
    angles = BY_NAME["self.servo.set_angles"]["inputSchema"]
    assert angles["required"] == ["yaw", "pitch"]
    assert angles["properties"]["yaw"] == {"type": "integer", "minimum": -128, "maximum": 128}
    assert angles["properties"]["speed"] == {"type": "integer", "default": 600, "minimum": 0, "maximum": 1000}
    color = BY_NAME["self.led.set_color"]["inputSchema"]["properties"]
    assert color["bright"] == {"type": "integer", "default": 100, "minimum": 0, "maximum": 100}
    assert BY_NAME["self.camera.follow_faces"]["inputSchema"]["required"] == ["enabled"]
    assert BY_NAME["self.camera.take_photo"]["inputSchema"]["required"] == ["question"]
    assert "::" not in json.dumps(TOOLS)


def test_DW_9_2_report_is_ai_marked_and_names_every_advertised_tool():
    assert "AI-drafted" in REPORT
    missing = [name for name in BY_NAME if f"`{name}`" not in REPORT]
    assert not missing, missing


def test_report_tool_count_matches_the_manifest():
    assert re.search(r"\b51 tools\b", REPORT)
