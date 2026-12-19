"""Radio policy tests use recorded command shapes, never the host network."""
import hashlib
import json
import logging
import subprocess
from pathlib import Path

import pytest

import profile_control as fleet
import smart_wifi_manager as swm

LOG = logging.getLogger(__name__)
USB = "mac:00:11:22:33:44:55"
BOARD = "mac:00:11:22:33:44:66"


def config(requested=USB):
    return swm.normalize_config({"interface": requested, "profiles": [
        {"id": "field", "ssid": "Field", "password": "test-secret", "connection_name": "Board"}
    ]})


def fixture(monkeypatch, states, default="eth0", visible=("usb", "board"), fail=()):
    calls = []
    monkeypatch.setattr(swm, "nmcli_present", lambda: True)
    monkeypatch.setattr(swm, "network_manager_active", lambda _: True)
    monkeypatch.setattr(swm, "scan_networks", lambda name, *args, **kw: (
        [{"ssid": "Field", "signal": 42, "security": "WPA2"}] if name in visible else [], []))
    monkeypatch.setattr(swm, "current_connection", lambda name, _: {
        "connected": states.get(name) == "connected", "interface": name,
        "ssid": "Field" if states.get(name) == "connected" else ""})

    def run(cmd, logger, timeout=1):
        calls.append(cmd)
        if cmd[-2:] == ["device", "status"]:
            return 0, "\n".join(f"{n}:wifi:{s}:example" for n, s in states.items()), ""
        if cmd[0] == "ip":
            return 0, json.dumps([{"dev": default, "metric": 100}]), ""
        if "GENERAL.DBUS-PATH" in cmd:
            return 0, "/org/freedesktop/NetworkManager/Devices/" + cmd[-1], ""
        if "get-property" in cmd:
            name = next(arg.rsplit("/", 1)[-1] for arg in cmd if arg.startswith("/org/"))
            addr = {"usb": USB, "renamed": USB, "duplicate": USB, "unknown": ""}.get(name, BOARD)
            return 0, "\n".join(json.dumps({"data": v}) for v in (addr[4:], 3 if name == "ap" else 2)), ""
        if "show" in cmd and "connection" in cmd:
            return 0, "abcd:board:Board", ""
        if "up" in cmd:
            if cmd[-1] in fail:
                return 4, "", "activation failed"
            states[cmd[-1]] = "connected"
            return 0, "success", ""
        if "add" in cmd:
            return 0, "ok", ""
        raise AssertionError(swm.redact_command_args(cmd))

    monkeypatch.setattr(swm, "run_command", run)
    return calls


def observe(tmp_path, cfg, **options):
    (tmp_path / "cfg").write_text(json.dumps(cfg))
    swm.monitor_wifi(tmp_path / "cfg", tmp_path / "status", tmp_path, tmp_path / "log", LOG, once=True, **options)
    return json.loads((tmp_path / "status").read_text())


def test_auto_connected_default_and_stable_without_wifi_default(tmp_path, monkeypatch):
    states = {"usb": "connected", "board": "connected"}
    fixture(monkeypatch, states, default="board")
    data = observe(tmp_path, config(""))
    assert data["interface"]["active"] == "board"
    assert data["interface"]["default_ipv4"] == "board"
    fixture(monkeypatch, states)
    assert swm.resolve_adapter(config(""), LOG, previous="usb")["active"] == "usb"
    assert swm.resolve_adapter(config(""), LOG, previous="board")["active"] == "board"


@pytest.mark.parametrize("reason", ["missing", "unavailable", "unmanaged", "disconnected"])
def test_preference_falls_back_to_connected_when_unusable(tmp_path, monkeypatch, reason):
    states = {"board": "connected"}
    if reason != "missing":
        states["usb"] = reason
    calls = fixture(monkeypatch, states, visible=("board",))
    data = observe(tmp_path, config())
    assert data["interface"]["fallback"] and data["interface"]["active"] == "board"
    assert data["current_connection"]["connected"]
    assert not any("up" in cmd for cmd in calls)


def test_matching_permanent_address_survives_rename_and_keeps_route_honest(tmp_path, monkeypatch):
    calls = fixture(monkeypatch, {"board": "connected", "renamed": "connected"}, default="board")
    data = observe(tmp_path, config())["interface"]
    assert data["active"] == "renamed" and data["default_ipv4"] == "board"
    assert not data["fallback"]
    assert not any("up" in cmd for cmd in calls)


def test_unmanaged_hotspot_unknown_and_duplicate_identity_not_preferred(tmp_path, monkeypatch):
    fixture(monkeypatch, {"ap": "connected", "bad": "unmanaged", "unknown": "connected",
                          "usb": "disconnected", "duplicate": "disconnected"})
    data = observe(tmp_path, config())["interface"]
    assert data["active"] == "unknown" and data["fallback"]
    assert not any(d["selector"] for d in data["detected"])
    assert not swm.resolve_adapter(config("wlan9"), LOG)["active"]


def test_preferred_own_profile_and_route_bias_no_modification_of_active_backup(tmp_path, monkeypatch):
    calls = fixture(monkeypatch, {"board": "connected", "usb": "disconnected"}, default="board")
    status = observe(tmp_path, config())
    add, = [cmd for cmd in calls if "add" in cmd]
    assert add[add.index("802-11-wireless.mac-address") + 1] == USB[4:]
    assert "cloned-mac-address" not in str(add) and "Board" not in add
    assert add[add.index("save") + 1] == "no"
    assert add[add.index("connection.autoconnect") + 1] == "no"
    assert add[add.index("ipv4.route-metric") + 1] == add[add.index("ipv6.route-metric") + 1] == "550"
    assert "test-secret" not in str(swm.redact_command_args(add))
    up, = [cmd for cmd in calls if "up" in cmd]
    assert up[-4:] == ["uuid", add[add.index("connection.uuid") + 1], "ifname", "usb"]
    assert status["interface"]["active"] == "usb"
    assert status["interface"]["default_ipv4"] == "board"


def test_failed_preference_reports_real_backup_and_does_not_move_its_profile(tmp_path, monkeypatch):
    calls = fixture(monkeypatch, {"board": "connected", "usb": "disconnected"}, fail=("usb",))
    status = observe(tmp_path, config())
    assert status["interface"]["active"] == "board" and status["interface"]["fallback"]
    assert status["current_connection"]["connected"]
    assert len([cmd for cmd in calls if "up" in cmd]) == 1


def test_auto_disconnected_uses_known_network_no_writes_in_observe(tmp_path, monkeypatch):
    calls = fixture(monkeypatch, {"board": "disconnected", "usb": "disconnected"}, visible=("usb",))
    status = observe(tmp_path, {**config(""), "mode": "observe"})
    assert status["interface"]["active"] == "usb"
    assert not any("up" in cmd or "add" in cmd for cmd in calls)


@pytest.mark.parametrize("mode", ["fleet-strict", "fleet-merge"])
def test_portable_policy_never_imports_or_exports_board_choice(tmp_path, mode):
    here, other = config(), config(BOARD)
    assert fleet.merge_for_mode(here, other, mode=mode)["interface"] == USB
    assert fleet.sanitized_hash(here) == fleet.sanitized_hash(other)
    assert fleet.promote_reference_draft(here, redacted=False)["profile"]["interface"] == ""
    assert USB not in str(fleet.redacted_plan({"candidate_config": here}))
    path, plan = tmp_path / "local", tmp_path / "plan"
    path.write_text(json.dumps(here))
    plan.write_text(json.dumps({"mode": mode, "confirmation_token": "ok", "candidate_config": other}))
    fleet.apply_plan_file(plan, path, confirm="ok")
    assert json.loads(path.read_text())["interface"] == USB


def test_guard_rejects_policy_change_even_when_same_resolved_radio(tmp_path, monkeypatch):
    fixture(monkeypatch, {"board": "connected"})
    path = tmp_path / "config"
    path.write_text(json.dumps(config()))
    revision = hashlib.sha256(path.read_bytes()).hexdigest()
    result = swm.apply_reviewed_wifi_config(path, revision, config(BOARD), LOG)
    assert not result["applied"] and json.loads(path.read_text())["interface"] == USB


def test_unplug_activates_idle_backup_without_usb_cooldown(tmp_path, monkeypatch):
    states = {"usb": "disconnected", "board": "disconnected"}
    calls = fixture(monkeypatch, states)
    statuses = []

    def next_cycle(*args, **kwargs):
        statuses.append(json.loads((tmp_path / "status").read_text()))
        if len(statuses) == 1:
            del states["usb"]
        else:
            raise StopIteration

    monkeypatch.setattr(swm, "wait_for_profile_apply", next_cycle)
    (tmp_path / "cfg").write_text(json.dumps(config()))
    with pytest.raises(StopIteration):
        swm.monitor_wifi(tmp_path / "cfg", tmp_path / "status", tmp_path, tmp_path / "log", LOG)
    assert [cmd[-1] for cmd in calls if "up" in cmd] == ["usb", "board"]
    assert statuses[-1]["interface"]["fallback"] and statuses[-1]["current_connection"]["connected"]
    adds = [cmd for cmd in calls if "add" in cmd]
    assert adds[-1][adds[-1].index("ipv4.route-metric") + 1] == "-1"


def test_connection_name_without_password_cannot_take_active_backup(tmp_path, monkeypatch):
    calls = fixture(monkeypatch, {"board": "connected", "usb": "disconnected"})
    cfg = config()
    cfg["profiles"][0]["password"] = ""
    status = observe(tmp_path, cfg)
    assert status["interface"]["active"] == "board" and status["interface"]["fallback"]
    assert not any("up" in cmd or "modify" in cmd or "add" in cmd for cmd in calls)


@pytest.mark.parametrize("linked", [True, False])
def test_guard_keeps_one_device_checkpoint_during_password_edit(tmp_path, monkeypatch, linked):
    calls = fixture(monkeypatch, {"board": "connected", "usb": "connected"})
    path = tmp_path / "cfg"
    path.write_text(json.dumps(config()))
    revision = hashlib.sha256(path.read_bytes()).hexdigest()
    changes = config()
    changes["profiles"][0]["password"] = "only-a-test"
    checkpoints = []

    def checkpoint(method, *args):
        checkpoints.append((method, *args))
        if method == "CheckpointCreate":
            return ["/checkpoint"]
        if method == "CheckpointRollback":
            return [{checkpoints[0][3]: 0}]
        return []

    links = iter([linked, True])
    monkeypatch.setattr(swm, "checkpoint_call", checkpoint)
    monkeypatch.setattr(swm, "reachable_peer", lambda peer: peer)
    monkeypatch.setattr(swm, "wait_for_wifi_link", lambda *args: next(links))
    result = swm.apply_reviewed_wifi_config(path, revision, changes, LOG, {"host": "station", "port": 80})
    assert result["applied"] == linked
    assert checkpoints[0][2:] == ("1", "/org/freedesktop/NetworkManager/Devices/usb", "45", "2")
    assert checkpoints[1][0] == ("CheckpointDestroy" if linked else "CheckpointRollback")
    assert [cmd[-1] for cmd in calls if "up" in cmd] == ["usb"]
    assert json.loads(path.read_text()) == (changes if linked else config())


def test_guard_declines_when_new_network_would_transfer_management(tmp_path, monkeypatch):
    calls = fixture(monkeypatch, {"board": "connected", "usb": "disconnected"})
    monkeypatch.setattr(swm, "scan_networks", lambda name, *args, **kw: (
        [{"ssid": "OnlyOnUSB" if name == "usb" else "Field", "security": "WPA2", "signal": 50}], []))
    path = tmp_path / "cfg"
    path.write_text(json.dumps(config()))
    revision = hashlib.sha256(path.read_bytes()).hexdigest()
    candidate = config()
    candidate["profiles"].append({**candidate["profiles"][0], "ssid": "OnlyOnUSB", "id": "usb"})
    result = swm.apply_reviewed_wifi_config(path, revision, candidate, LOG)
    assert not result["applied"] and json.loads(path.read_text()) == config()
    assert not any("up" in cmd or "modify" in cmd for cmd in calls)


def test_native_nmcli_offline_accepts_mac_match_and_metric(tmp_path, monkeypatch):
    import shutil
    if not shutil.which("nmcli") or subprocess.run(["nmcli", "--offline", "--version"], capture_output=True).returncode:
        pytest.skip("nmcli offline mode is unavailable")
    calls = fixture(monkeypatch, {"board": "connected", "usb": "disconnected"})
    observe(tmp_path, config())
    add, = [cmd for cmd in calls if "add" in cmd]
    result = subprocess.run(["nmcli", "--offline", *add[1:]], capture_output=True, text=True, check=True)
    assert "mac-address=" + USB[4:] in result.stdout
    assert result.stdout.count("route-metric=550") == 2
    assert "interface-name=" not in result.stdout and "cloned-mac-address" not in result.stdout


@pytest.mark.parametrize("mode", ["merge", "replace"])
def test_shell_import_body_preserves_local_preference(tmp_path, mode):
    import sys
    root = Path(__file__).resolve().parents[1]
    helper = (root / "configure_smart_wifi_manager.sh").read_text()
    body = helper.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    local, incoming = tmp_path / "here", tmp_path / "incoming"
    local.write_text(json.dumps(config()))
    incoming.write_text(json.dumps(config(BOARD)))
    subprocess.run([sys.executable, "-", str(root), str(local), str(incoming), mode, *([""] * 7)],
                   input=body, text=True, check=True, capture_output=True)
    assert json.loads(local.read_text())["interface"] == USB


def test_raw_snapshot_and_portable_exports_are_distinct(tmp_path, capsys):
    from argparse import Namespace
    path = tmp_path / "config"
    path.write_text(json.dumps(config()))
    for secrets in (False, True):
        swm.profile_export_command(Namespace(config=path, include_secrets=secrets))
        exported = json.loads(capsys.readouterr().out)
        assert exported["interface"] == ""
        assert swm.load_config(path)["interface"] == USB


def test_ambiguous_routes_never_report_an_arbitrary_default():
    import wifi_adapters
    for payload in ("[]", "bad data", '[{"dev":"a","metric":5},{"dev":"b","metric":5}]'):
        assert wifi_adapters.ipv4_default(lambda cmd: (0, payload, "")) == ""


def test_reactivation_updates_only_own_temporary_uuid(tmp_path, monkeypatch):
    states = {"board": "connected", "usb": "disconnected"}
    calls = fixture(monkeypatch, states)
    observe(tmp_path, config())
    add, = [cmd for cmd in calls if "add" in cmd]
    uid = add[add.index("connection.uuid") + 1]
    states["usb"] = "disconnected"
    base = swm.run_command

    def run(cmd, logger, timeout=1):
        if "show" in cmd and "connection" in cmd:
            return 0, f"{uid}::swm-{uid}\nabcd:board:Board", ""
        if "modify" in cmd:
            calls.append(cmd)
            return 0, "ok", ""
        return base(cmd, logger, timeout)

    monkeypatch.setattr(swm, "run_command", run)
    observe(tmp_path, config())
    change, = [cmd for cmd in calls if "modify" in cmd]
    assert change[2:6] == ["modify", "--temporary", "uuid", uid]
    assert "Board" not in change
