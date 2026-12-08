"""deploy/robot/provision_stream_tls.py: the robot's encrypted-stream certificate + key, written over USB.
AI-drafted (Claude Opus 5.5); human review pending."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "deploy" / "robot"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nvs_image as nvs  # noqa: E402
import provision_stream_tls as prov  # noqa: E402
from test_robot_nvs_cli import ITEMS, NVS_OFF, NVS_SIZE, FakeFlash  # noqa: E402

pytest.importorskip("esp_idf_nvs_partition_gen")
MAC = "7c:4f:ad:af:85:28"
KEY = "ab" * 32


@pytest.fixture(scope="module")
def cert_pem(tmp_path_factory):
    d = tmp_path_factory.mktemp("tls")
    subprocess.run(["bash", str(ROOT / "deploy" / "pi" / "stream-tls.sh"), str(d)], check=True, capture_output=True)
    return (d / "cert.pem").read_text()


class Robot(FakeFlash):
    def read_mac(self):
        return MAC


def run(argv, flash, tmp_path, cert_pem, key=KEY, seen=None):
    lines = []

    def fetch(pi, device, repo):
        if seen is not None:
            seen.append((pi, device, repo))
        return prov.pem_to_der(cert_pem), key
    rc = prov.main(["--port", "/dev/fake"] + argv, flash_factory=lambda p, b: flash, fetch=fetch,
                   out=lines.append, root=tmp_path / "bk")
    return rc, "\n".join(lines)


def nvs_items(flash):
    return nvs.parse(flash.read(NVS_OFF, NVS_SIZE))[0]


def test_plan_is_read_only_and_never_shows_the_key(tmp_path, cert_pem):
    robot, seen = Robot(), []
    rc, out = run(["--pi", "nic@raspberrypi.local"], robot, tmp_path, cert_pem, seen=seen)
    assert rc == 0 and robot.writes == [] and robot.resets == 0
    assert seen == [("nic@raspberrypi.local", MAC, "~/stackchan-repo")]      # her id, as the firmware sends it
    assert "+ hg.stream_ca = <hidden>" in out and "+ hg.stream_key = <hidden>" in out and KEY not in out
    assert "wifi.password0 (unchanged)" in out and "nothing written" in out


def test_write_adds_exactly_the_two_entries_and_keeps_the_rest(tmp_path, cert_pem):
    robot = Robot()
    assert run(["--backup"], robot, tmp_path, cert_pem)[0] == 0
    backup = next((tmp_path / "bk").iterdir()) / "full-flash.bin"
    rc, out = run(["--pi", "nic@pi", "--write", "--confirm-backup", str(backup)], robot, tmp_path, cert_pem)
    assert rc == 0 and robot.writes == [(NVS_OFF, NVS_SIZE)] and robot.resets == 1 and KEY not in out
    items = {(i.ns, i.key): i for i in nvs_items(robot)}
    assert items[("hg", "stream_key")] == nvs.Item("hg", "stream_key", "string", KEY)
    assert items[("hg", "stream_ca")].type == "blob" and items[("hg", "stream_ca")].value == prov.pem_to_der(cert_pem)
    for it in ITEMS:                                                      # Wi-Fi and settings untouched
        assert items[(it.ns, it.key)] == it
    # again with the same certificate and key: nothing to write
    rc, out = run(["--pi", "nic@pi", "--write", "--confirm-backup", str(backup)], robot, tmp_path, cert_pem)
    assert rc == 0 and "nothing to write" in out and robot.writes == [(NVS_OFF, NVS_SIZE)]
    # a new key (the Pi's secret changed) replaces the old one
    rc, _ = run(["--pi", "nic@pi", "--write", "--confirm-backup", str(backup)], robot, tmp_path, cert_pem, key="cd" * 32)
    assert rc == 0 and {(i.ns, i.key): i.value for i in nvs_items(robot)}[("hg", "stream_key")] == "cd" * 32


def test_refusals(tmp_path, cert_pem, capsys):
    robot = Robot()
    assert run(["--write"], robot, tmp_path, cert_pem)[0] == 2                         # no backup named
    assert run([], robot, tmp_path, cert_pem)[0] == 2                                  # no --pi
    assert run(["--pi", "nic@pi", "--write", "--confirm-backup", str(tmp_path / "none.bin")], robot, tmp_path,
               cert_pem)[0] == 2
    assert robot.writes == [] and "REFUSED" in capsys.readouterr().err
    with pytest.raises(prov.Refusal):
        prov.pem_to_der(cert_pem + cert_pem)                                            # one certificate only
    with pytest.raises(prov.Refusal):
        prov.pem_to_der("-----BEGIN CERTIFICATE-----\nnot base64!\n-----END CERTIFICATE-----\n")
    assert prov.parse_mac("Detecting chip type... ESP32-S3\nMAC: 7C:4F:AD:AF:85:28\n") == MAC
    with pytest.raises(prov.Refusal):
        prov.parse_mac("no mac here")


class Proc:
    def __init__(self, rc=0, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_fetch_from_pi_reads_the_certificate_and_asks_xiaozhi_for_the_key(cert_pem):
    calls = []

    def fake(cmd, **kw):
        calls.append(cmd)
        return Proc(out=cert_pem) if " cat " in f" {cmd[-1]}" else Proc(out=KEY + "\n")
    der, key = prov.fetch_from_pi("nic@raspberrypi.local", MAC, "~/stackchan-repo", run=fake)
    assert der == prov.pem_to_der(cert_pem) and key == KEY
    assert calls[0][:4] == ["ssh", "-o", "BatchMode=yes", "nic@raspberrypi.local"]
    assert calls[0][-1] == 'cat "$HOME"/stackchan-repo/deploy/pi/data/stream-tls/cert.pem'   # ~ is the Pi's home
    assert prov.remote_path("/srv/my repo") == "'/srv/my repo'" and prov.remote_path("~") == '"$HOME"'
    assert calls[1][-1].startswith("docker exec xiaozhi-esp32-server python -c ") and calls[1][-1].endswith(MAC)
    with pytest.raises(prov.Refusal, match="did not give a stream key"):
        prov.fetch_from_pi("nic@pi", MAC, "~/r", run=lambda cmd, **kw: Proc(out=cert_pem if " cat " in f" {cmd[-1]}" else "\n"))
    with pytest.raises(prov.Refusal, match="user@host"):
        prov.fetch_from_pi("nic@pi; rm -rf /", MAC, "~/r", run=fake)
