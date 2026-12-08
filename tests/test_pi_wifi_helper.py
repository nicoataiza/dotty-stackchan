"""deploy/pi/wifi-helper.sh with a fake nmcli on PATH: DW-4.1 (accept, update, refuse-current, the shared
credential vectors, malformed requests, nmcli failure, stale result, file hygiene, no password in argv/logs)."""
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HELPER = ROOT / "deploy/pi/wifi-helper.sh"
CASES = json.loads((ROOT / "tests/fixtures/wifi_credential_cases.json").read_text())
PW = "Sup3rSecret!pw"

FAKE_NMCLI = r'''#!/usr/bin/env python3
# Models nmcli 1.52 on trixie. State in $FAKE_NM/profiles.json. `--ask` add fails (it prompts for the interface
# name first and eats the password); `connection edit` parses the stdin script, `save` with autoconnect=yes asks
# for confirmation and consumes the next line as the answer (rc 10 and no save unless it is "yes").
import json, os, sys
d = os.environ["FAKE_NM"]
args = sys.argv[1:]
with open(d + "/argv.log", "a") as f:
    f.write(" ".join(args) + "\n")
P = json.load(open(d + "/profiles.json"))
if args[:1] == ["--ask"]:
    sys.stdin.read(); sys.exit(1)
secrets = False
if args[:1] == ["-s"]:
    secrets, args = True, args[1:]
if args[:2] == ["--escape", "no"]:
    args = args[2:]
if args[:3] == ["-t", "-f", "UUID,TYPE"]:
    for u, p in P.items():
        if p["type"] == "802-11-wireless" and (args[-1] != "--active" or p["active"]):
            print(u + ":" + p["type"])
elif args[:1] == ["-g"]:
    p = P[args[-1]]
    vals = {"802-11-wireless.ssid": p["ssid"], "connection.autoconnect-priority": str(p["prio"]),
            "connection.autoconnect": p["auto"], "802-11-wireless-security.psk": p["psk"] if secrets else ""}
    for k in args[1].split(","):
        print(vals[k])
elif args[:2] == ["connection", "edit"]:
    lines = sys.stdin.read().split("\n")
    with open(d + "/stdin.log", "a") as f:
        f.write("\n".join(lines))
    if os.environ.get("FAKE_NM_FAIL"):
        print("Error: boom " + "\n".join(lines), file=sys.stderr); sys.exit(1)
    if args[2] == "uuid":
        u = args[3]; p = dict(P[u])
    else:
        u = "new-" + str(len(P)); p = {"type": "802-11-wireless", "ssid": "", "active": 0, "prio": 0, "auto": "yes", "psk": ""}
    rc, i = 0, 0
    while i < len(lines):
        cmd = lines[i].strip(); i += 1
        if cmd.startswith("set "):
            k, v = (cmd[4:].split(None, 1) + [""])[:2]
            m = {"802-11-wireless.ssid": "ssid", "wifi-sec.psk": "psk", "connection.autoconnect": "auto",
                 "connection.autoconnect-priority": "prio"}
            if k in m:
                p[m[k]] = int(v) if k.endswith("priority") else v
        elif cmd == "remove wifi-sec":
            p["psk"] = ""
        elif cmd == "save":
            if p["auto"] == "yes" and not os.environ.get("FAKE_NM_NO_CONFIRM"):
                ans = lines[i].strip() if i < len(lines) else ""; i += 1
                if ans != "yes":
                    rc = 10; continue
            P[u] = p
        elif cmd == "quit":
            break
    json.dump(P, open(d + "/profiles.json", "w"))
    sys.exit(int(os.environ.get("FAKE_NM_RC", rc)))
else:
    sys.exit(2)
'''


@pytest.fixture
def rig(tmp_path):
    bindir, state, wifi = tmp_path / "bin", tmp_path / "nm", tmp_path / "wifi"
    bindir.mkdir(); state.mkdir()
    (bindir / "nmcli").write_text(FAKE_NMCLI)
    (bindir / "nmcli").chmod(0o755)
    prof = {"type": "802-11-wireless", "active": 0, "prio": 0, "auto": "yes", "psk": "oldpass123"}
    (state / "profiles.json").write_text(json.dumps({
        "u-home": {**prof, "ssid": "HomeNet", "active": 1}, "u-old": {**prof, "ssid": "OldCafe"},
        "u-eth": {**prof, "type": "802-3-ethernet", "ssid": "", "active": 1}}))

    def run(request=None, raw=None, env=None, preexisting_result=None):
        wifi.mkdir(exist_ok=True)
        if preexisting_result:
            (wifi / "result.json").write_text(preexisting_result)
        if raw is not None:
            (wifi / "request.json").write_bytes(raw)
        elif request is not None:
            (wifi / "request.json").write_text(json.dumps(request))
        e = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_NM": str(state), **(env or {})}
        p = subprocess.run(["bash", str(HELPER), str(wifi), "--once"], env=e, capture_output=True, text=True, timeout=30)
        res = json.loads((wifi / "result.json").read_text()) if (wifi / "result.json").exists() else None
        return p, res

    run.wifi, run.state = wifi, state
    run.profiles = lambda: json.loads((state / "profiles.json").read_text())
    run.argv = lambda: (state / "argv.log").read_text() if (state / "argv.log").exists() else ""
    run.stdin = lambda: (state / "stdin.log").read_text() if (state / "stdin.log").exists() else ""
    return run


def req(ssid="Venue", password=PW, **kw):
    return {"id": "r1", "ssid": ssid, "password": password, **kw}


def assert_hygiene(rig, p):
    d = rig.wifi
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    assert sorted(x.name for x in d.iterdir()) == ["result.json"]      # request and any temp file are gone
    assert stat.S_IMODE((d / "result.json").stat().st_mode) == 0o600
    assert PW not in p.stdout + p.stderr and PW not in rig.argv()


def saved(rig, ssid):
    return [p for p in rig.profiles().values() if p["ssid"] == ssid and p["type"] == "802-11-wireless"]


def test_DW_4_1_accept_new_network_password_on_stdin_only(rig):
    p, res = rig(req())
    assert res == {"id": "r1", "ok": True}
    assert "connection edit type wifi" in rig.argv() and "--ask" not in rig.argv()
    assert saved(rig, "Venue") == [{"type": "802-11-wireless", "ssid": "Venue", "active": 0, "prio": 0, "auto": "yes", "psk": PW}]
    assert f"set wifi-sec.psk {PW}\n" in rig.stdin() and "set wifi-sec.key-mgmt wpa-psk\n" in rig.stdin()
    assert "ssid=Venue outcome=ok" in p.stderr
    assert_hygiene(rig, p)


def test_DW_4_1_open_network_has_no_security(rig):
    p, res = rig(req(password=""))
    assert res == {"id": "r1", "ok": True}
    assert "wifi-sec" not in rig.stdin() and saved(rig, "Venue")[0]["psk"] == ""


def test_anchor_flag_saves_at_priority_minus_10(rig):
    _, res = rig(req(anchor=True))
    assert res["ok"] and saved(rig, "Venue")[0]["prio"] == -10
    assert rig(req(ssid="Other"))[1]["ok"] and saved(rig, "Other")[0]["prio"] == 0


def test_DW_4_1_update_existing_inactive_profile(rig):
    p, res = rig(req(ssid="OldCafe"))
    assert res == {"id": "r1", "ok": True}
    assert "connection edit uuid u-old" in rig.argv() and len(saved(rig, "OldCafe")) == 1
    assert saved(rig, "OldCafe")[0]["psk"] == PW and "u-old" in rig.profiles() and len(rig.profiles()) == 3
    assert_hygiene(rig, p)


def test_update_existing_to_open_removes_security(rig):
    _, res = rig(req(ssid="OldCafe", password="", anchor=True))
    assert res["ok"] and saved(rig, "OldCafe")[0]["psk"] == "" and saved(rig, "OldCafe")[0]["prio"] == -10


@pytest.mark.parametrize("ssid,pw", [
    ("my cafe wifi", "pa ss\"wo'rd\\x $1 %s `id` ;&|"), ('quo"te', "\\" * 8), ("it's", "a b  c d e f g"), ("-flag", "--ask --ask")])
def test_special_characters_are_carried_literally(rig, ssid, pw):
    p, res = rig(req(ssid=ssid, password=pw))
    assert res["ok"] is True, p.stderr
    assert saved(rig, ssid)[0]["psk"] == pw
    assert pw not in rig.argv() and pw not in p.stderr


@pytest.mark.parametrize("ssid,pw,err", [
    (" lead", PW, "invalid_ssid"), ("trail ", PW, "invalid_ssid"), ("a\nb", PW, "invalid_ssid"), ("a\rb", PW, "invalid_ssid"),
    ("tab\t", PW, "invalid_ssid"), ("ok", " leadpass1", "invalid_password"), ("ok", "trailpass1 ", "invalid_password")])
def test_values_nmcli_editor_cannot_carry_are_refused(rig, ssid, pw, err):
    _, res = rig(req(ssid=ssid, password=pw))
    assert res == {"id": "r1", "ok": False, "error": err} and "connection edit" not in rig.argv()


def test_success_is_decided_by_read_back_not_exit_code(rig):
    _, res = rig(req(), env={"FAKE_NM_RC": "7"})        # nmcli exits non-zero but the profile was saved
    assert res == {"id": "r1", "ok": True}
    _, res = rig(req(ssid="Other"), env={"FAKE_NM_NO_CONFIRM": "1"})   # no confirm prompt: `yes` is just an unknown command
    assert res == {"id": "r1", "ok": True} and saved(rig, "Other")


def test_edit_script_answers_the_save_confirmation(rig):
    rig(req())
    assert rig.stdin().endswith("save\nyes\nquit\n")


def test_DW_4_1_refuse_current_network(rig):
    p, res = rig(req(ssid="HomeNet"))
    assert res == {"id": "r1", "ok": False, "error": "current_network"}
    assert "connection edit" not in rig.argv()
    assert_hygiene(rig, p)


@pytest.mark.parametrize("c", CASES["ssid"], ids=lambda c: f"ssid{c['len']}")
def test_DW_4_1_shared_ssid_vectors(rig, c):
    _, res = rig(req(ssid="s" * c["len"]))
    assert res["ok"] is c["valid"]
    if not c["valid"]:
        assert res["error"] == "invalid_ssid" and "connection edit" not in rig.argv()


@pytest.mark.parametrize("c", CASES["password"], ids=lambda c: f"pw{c.get('len', 'ctrl')}")
def test_DW_4_1_shared_password_vectors(rig, c):
    pw = c["value"] if "value" in c else "p" * c["len"]
    _, res = rig(req(password=pw))
    assert res["ok"] is c["valid"]
    if not c["valid"]:
        assert res["error"] == "invalid_password" and "connection edit" not in rig.argv()


@pytest.mark.parametrize("pw", ["pass\x7fword", "pass\nword", "péssword1", "pass\x00word"])
def test_password_character_rules(rig, pw):
    _, res = rig(req(password=pw))
    assert res == {"id": "r1", "ok": False, "error": "invalid_password"}


def test_ssid_counted_in_bytes_nul_rejected(rig):
    assert rig(req(ssid="café wifi"))[1]["ok"]            # UTF-8, 10 bytes
    assert not rig(req(ssid="é" * 17))[1]["ok"]            # 34 bytes
    assert rig(req(ssid="a\x00b"))[1]["error"] == "invalid_ssid"


@pytest.mark.parametrize("raw", [b"{not json", b"", b"[]", b'"str"', b"\xff\xfe", b'{"id":"x"}'])
def test_DW_4_1_malformed_json_is_invalid_request(rig, raw):
    p, res = rig(raw=raw)
    assert res["ok"] is False and res["error"] == "invalid_request" and "connection edit" not in rig.argv()
    assert_hygiene(rig, p)


@pytest.mark.parametrize("bad", [
    {"id": 1, "ssid": "a", "password": PW}, {"id": "r", "ssid": 5, "password": PW},
    {"id": "r", "ssid": "a", "password": None}, {"id": "r", "ssid": "a", "password": PW, "anchor": "yes"},
    {"id": "r" * 129, "ssid": "a", "password": PW}, {"ssid": "a", "password": PW},
])
def test_DW_4_1_wrong_types_are_invalid_request(rig, bad):
    _, res = rig(bad)
    assert res["ok"] is False and res["error"] == "invalid_request" and "connection edit" not in rig.argv()


def test_id_is_echoed_when_usable_even_on_error(rig):
    _, res = rig({"id": "keep", "ssid": 3, "password": PW})
    assert res == {"id": "keep", "ok": False, "error": "invalid_request"}


def test_oversized_request_is_invalid(rig):
    _, res = rig(raw=b'{"id":"r","ssid":"a","password":"' + b"p" * 5000 + b'"}')
    assert res["error"] == "invalid_request"


@pytest.mark.parametrize("ssid", ["Venue", "OldCafe"])
def test_DW_4_1_nmcli_failure_reports_without_leaking_password(rig, ssid):
    p, res = rig(req(ssid=ssid), env={"FAKE_NM_FAIL": "1"})
    assert res == {"id": "r1", "ok": False, "error": "nmcli_failed"}
    assert_hygiene(rig, p)


def test_DW_4_1_stale_result_is_overwritten(rig):
    _, res = rig(req(), preexisting_result='{"id":"old","ok":false,"error":"nmcli_failed"}')
    assert res == {"id": "r1", "ok": True}


def test_no_request_leaves_result_alone_and_folder_is_made_700(rig, tmp_path):
    p, res = rig(preexisting_result='{"id":"old","ok":true}')
    assert res == {"id": "old", "ok": True} and p.returncode == 0
    rig.wifi.chmod(0o755)
    rig(preexisting_result='{"id":"old","ok":true}')
    assert stat.S_IMODE(rig.wifi.stat().st_mode) == 0o700


def test_symlinked_request_is_removed_not_followed(rig, tmp_path):
    rig.wifi.mkdir(exist_ok=True)
    secret = tmp_path / "other.json"
    secret.write_text(json.dumps(req()))
    (rig.wifi / "request.json").symlink_to(secret)
    p, _ = rig(preexisting_result="{}")
    assert not (rig.wifi / "request.json").exists() and "connection edit" not in rig.argv()


def test_hostile_ssid_is_quoted_in_log(rig):
    p, _ = rig(req(ssid="a\nwifi-helper: fake line"))
    assert "\nwifi-helper: fake" not in p.stderr


def test_polkit_rule_grants_only_system_profile_modify_to_nic():
    rule = (ROOT / "deploy/pi/wifi-polkit.rules").read_text()
    assert 'subject.user == "nic"' in rule
    assert rule.count("action.id ==") == 1 and "org.freedesktop.NetworkManager.settings.modify.system" in rule
    assert "network-control" not in rule.replace("//", "")


def test_install_and_compose_wire_the_helper():
    install = (ROOT / "deploy/pi/install.sh").read_text()
    assert "stackchan-pi-wifi.service" in install and "ExecStart=$HERE/wifi-helper.sh $HERE/data/wifi" in install
    assert "mkdir -p -m 700 data/wifi" in install and "50-stackchan-wifi.rules" in install
    compose = (ROOT / "deploy/pi/compose.yml").read_text()
    assert "./data/wifi:/data/wifi" in compose and "/data/wifi:ro" not in compose
