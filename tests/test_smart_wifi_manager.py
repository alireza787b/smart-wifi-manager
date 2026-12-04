from __future__ import annotations

import json
import logging
import os
import subprocess
from argparse import Namespace
from io import StringIO
from pathlib import Path

import pytest

import private_files
import smart_wifi_manager
from smart_wifi_manager import choose_target_profile, connect_profile, load_config, main, redacted_config
from profile_control import dry_run_plan, profile_diff, profile_summary, validate_bundle


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_private_candidate_mode_and_cleanup_on_failed_replace(tmp_path, monkeypatch):
    config_path = tmp_path / "config.json"
    config_path.write_text("original")

    def fail_replace(candidate, destination):
        assert candidate.parent == destination.parent == tmp_path
        assert candidate.stat().st_mode & 0o777 == 0o600
        assert candidate.read_text() == "synthetic credential"
        assert destination.read_text() == "original"
        raise OSError("replace failed")

    monkeypatch.setattr(private_files.os, "replace", fail_replace)
    old_umask = os.umask(0)
    try:
        with pytest.raises(OSError, match="replace failed"):
            private_files.write_private_text(config_path, "synthetic credential")
    finally:
        os.umask(old_umask)

    assert list(tmp_path.iterdir()) == [config_path]
    assert config_path.read_text() == "original"


@pytest.mark.skipif(os.geteuid() != 0, reason="configuration helper requires root")
def test_configure_helper_saves_private_and_discards_invalid_config(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text('{"profiles":[{"ssid":"Synthetic","password":"sample-only"}]}')
    config_path.chmod(0o644)
    restart_log = tmp_path / "restart"
    systemctl = tmp_path / "systemctl"
    systemctl.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "$SWM_TEST_RESTART_LOG"\n')
    systemctl.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "SWM_TEST_RESTART_LOG": str(restart_log),
    }
    args = [
        "bash", str(REPO_ROOT / "configure_smart_wifi_manager.sh"),
        "--config", str(config_path), "--headless", "--mode",
    ]

    subprocess.run([*args, "observe"], check=True, env=env, umask=0)

    saved = config_path.read_bytes()
    assert json.loads(saved) == {
        "mode": "observe",
        "profiles": [{"ssid": "Synthetic", "password": "sample-only"}],
    }
    assert config_path.stat().st_mode & 0o777 == 0o600
    expected_restart = "restart smart-wifi-manager.service\n"
    assert restart_log.read_text() == expected_restart

    result = subprocess.run([*args, "invalid"], capture_output=True, env=env, umask=0)

    assert result.returncode != 0
    assert b"Unsupported mode" in result.stderr
    assert config_path.read_bytes() == saved
    assert config_path.stat().st_mode & 0o777 == 0o600
    assert restart_log.read_text() == expected_restart
    assert set(tmp_path.iterdir()) == {config_path, restart_log, systemctl}


def test_load_config_normalizes_and_sorts_profiles(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "mode": "manage",
                "profiles": [
                    {"id": "b", "ssid": "B", "priority": 20},
                    {"id": "a", "ssid": "A", "priority": 80},
                ],
            }
        ),
        encoding="utf-8",
    )

    config = load_config(config_path)

    assert config["mode"] == "manage"
    assert [profile["id"] for profile in config["profiles"]] == ["a", "b"]


def test_default_template_starts_without_fake_wifi_profiles():
    config = load_config(REPO_ROOT / "templates" / "config.json.template")

    assert config["profiles"] == []


def test_dashboard_service_template_uses_runtime_listener_setting():
    template = (REPO_ROOT / "templates" / "dashboard.service.template").read_text(encoding="utf-8")

    assert "EnvironmentFile=-/etc/smart-wifi-manager/dashboard.env" in template
    assert "--listen ${SMART_WIFI_MANAGER_DASHBOARD_LISTEN}" in template


def test_redacted_config_hides_inline_passwords(tmp_path):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "profiles": [
                    {"id": "home", "ssid": "Home", "priority": 100, "password": "secret"},
                ]
            }
        ),
        encoding="utf-8",
    )

    redacted = redacted_config(load_config(config_path))

    assert redacted["profiles"][0]["password"] == ""
    assert redacted["profiles"][0]["has_inline_password"] is True


def test_command_logging_redacts_password_arguments():
    command = [
        "nmcli",
        "dev",
        "wifi",
        "connect",
        "FieldNet",
        "password",
        "secret-value",
        "802-11-wireless-security.psk",
        "another-secret",
    ]

    redacted = smart_wifi_manager.redact_command_args(command)

    assert "secret-value" not in redacted
    assert "another-secret" not in redacted
    assert redacted[6] == "REDACTED"
    assert redacted[8] == "REDACTED"


def test_choose_target_profile_prefers_higher_priority_then_signal():
    config = {
        "signal_switch_threshold": 20,
        "allow_open_networks": False,
        "profiles": [
            {"id": "home", "ssid": "Home", "priority": 100, "password": "secret", "password_file": "", "disabled": False},
            {"id": "backup", "ssid": "Backup", "priority": 50, "password": "secret", "password_file": "", "disabled": False},
        ],
    }
    current = {"connected": True, "ssid": "Backup", "signal": 90}
    visible = [
        {"ssid": "Home", "signal": 40, "security": "WPA2", "in_use": False},
        {"ssid": "Backup", "signal": 90, "security": "WPA2", "in_use": True},
    ]

    selection = choose_target_profile(config, current, visible)

    assert selection.profile is not None
    assert selection.profile["ssid"] == "Home"
    assert selection.reason == "better-network-available"


def test_choose_target_profile_respects_signal_threshold_for_same_priority():
    config = {
        "signal_switch_threshold": 20,
        "allow_open_networks": False,
        "profiles": [
            {"id": "home-a", "ssid": "Home-A", "priority": 100, "password": "secret", "password_file": "", "disabled": False},
            {"id": "home-b", "ssid": "Home-B", "priority": 100, "password": "secret", "password_file": "", "disabled": False},
        ],
    }
    current = {"connected": True, "ssid": "Home-A", "signal": 50}
    visible = [
        {"ssid": "Home-A", "signal": 50, "security": "WPA2", "in_use": True},
        {"ssid": "Home-B", "signal": 60, "security": "WPA2", "in_use": False},
    ]

    selection = choose_target_profile(config, current, visible)

    assert selection.profile is None
    assert selection.reason == "signal-gain-below-threshold"


def test_connect_profile_repairs_secured_networkmanager_connection(monkeypatch):
    calls = []

    def fake_run_command(command, logger, timeout=0):
        calls.append(command)
        if command[3:5] == ["connection", "modify"]:
            return 0, "modified", ""
        if command[3:5] == ["connection", "up"]:
            return 0, "activated", ""
        if command[3:5] == ["dev", "wifi"]:
            return 0, "connected", ""
        return 1, "", "unexpected"

    monkeypatch.setattr(smart_wifi_manager, "run_command", fake_run_command)

    ok, message = connect_profile(
        "wlan0",
        {"id": "field", "ssid": "FieldNet", "priority": 100, "password": "secret", "password_file": "", "connection_name": ""},
        {"connect_timeout_sec": 10},
        logging.getLogger("test"),
    )

    assert ok is True
    assert message == "activated"
    assert calls[0] == [
        "timeout",
        "10",
        "nmcli",
        "connection",
        "modify",
        "FieldNet",
        "802-11-wireless.ssid",
        "FieldNet",
        "802-11-wireless-security.key-mgmt",
        "wpa-psk",
        "802-11-wireless-security.psk",
        "secret",
        "connection.autoconnect",
        "yes",
    ]
    assert calls[1] == [
        "timeout",
        "10",
        "nmcli",
        "connection",
        "up",
        "id",
        "FieldNet",
        "ifname",
        "wlan0",
    ]
    assert calls[2] == [
        "timeout",
        "12",
        "nmcli",
        "connection",
        "modify",
        "FieldNet",
        "connection.user-data",
        "smart-wifi-manager.managed=true,smart-wifi-manager.profile-id=field",
    ]
    assert len(calls) == 3


def test_connect_profile_creates_named_connection_after_repair_misses(monkeypatch):
    calls = []

    def fake_run_command(command, logger, timeout=0):
        calls.append(command)
        if command[3:5] == ["connection", "modify"]:
            return 10, "", "unknown connection"
        if command[3:5] == ["connection", "up"]:
            return 10, "", "unknown connection"
        if command[3:5] == ["dev", "wifi"]:
            return 0, "connected", ""
        return 1, "", "unexpected"

    monkeypatch.setattr(smart_wifi_manager, "run_command", fake_run_command)

    ok, message = connect_profile(
        "wlan0",
        {"id": "field", "ssid": "FieldNet", "priority": 100, "password": "secret", "password_file": "", "connection_name": ""},
        {"connect_timeout_sec": 10},
        logging.getLogger("test"),
    )

    assert ok is True
    assert message == "connected"
    assert calls[-2] == [
        "timeout",
        "10",
        "nmcli",
        "dev",
        "wifi",
        "connect",
        "FieldNet",
        "ifname",
        "wlan0",
        "password",
        "secret",
        "name",
        "FieldNet",
    ]
    assert calls[-1] == [
        "timeout",
        "12",
        "nmcli",
        "connection",
        "modify",
        "FieldNet",
        "connection.user-data",
        "smart-wifi-manager.managed=true,smart-wifi-manager.profile-id=field",
    ]
    assert len(calls) == 4


def test_profile_summary_hash_redacts_inline_passwords():
    local = {
        "version": 1,
        "mode": "manage",
        "profiles": [{"id": "field", "ssid": "DemoField", "priority": 100, "password": "one"}],
    }
    other = {
        "version": 1,
        "mode": "manage",
        "profiles": [{"id": "field", "ssid": "DemoField", "priority": 100, "password": "two"}],
    }

    assert profile_summary(local)["hash"] == profile_summary(other)["hash"]
    assert profile_summary(local)["secret_status"] == "stored"


def test_profile_diff_fleet_merge_preserves_local_extra():
    local = {
        "profiles": [
            {"id": "fleet", "ssid": "Fleet", "priority": 100},
            {"id": "local", "ssid": "LocalEmergency", "priority": 10},
        ]
    }
    baseline = {"profiles": [{"id": "fleet", "ssid": "Fleet", "priority": 100}]}

    diff = profile_diff(local, baseline, mode="fleet-merge")

    assert diff["drift_state"] == "local_extra"
    assert diff["changes"]["preserve_local"] == ["local"]
    assert diff["changes"]["strict_prune"] == []


def test_profile_diff_fleet_merge_outdated_when_baseline_updates_and_local_extra():
    local = {
        "profiles": [
            {"id": "fleet", "ssid": "Fleet", "priority": 10},
            {"id": "local", "ssid": "LocalEmergency", "priority": 10},
        ]
    }
    baseline = {"profiles": [{"id": "fleet", "ssid": "Fleet", "priority": 100}]}

    diff = profile_diff(local, baseline, mode="fleet-merge")

    assert diff["drift_state"] == "outdated"
    assert diff["changes"]["preserve_local"] == ["local"]


def test_profile_diff_fleet_strict_marks_prune_candidates():
    local = {
        "profiles": [
            {"id": "fleet", "ssid": "Fleet", "priority": 100},
            {"id": "local", "ssid": "LocalEmergency", "priority": 10},
        ]
    }
    baseline = {"profiles": [{"id": "fleet", "ssid": "Fleet", "priority": 100}]}

    diff = profile_diff(local, baseline, mode="fleet-strict")

    assert diff["drift_state"] == "outdated"
    assert diff["changes"]["strict_prune"] == ["local"]
    assert "advanced confirmation" in diff["warnings"][0]


def test_validate_bundle_reports_duplicate_ids():
    result = validate_bundle(
        {
            "profiles": [
                {"id": "field", "ssid": "Field", "priority": 100},
                {"id": "field", "ssid": "Field2", "priority": 90},
            ]
        }
    )

    assert result["valid"] is False
    assert "duplicate profile id: field" in result["errors"]


def test_dry_run_plan_requires_confirmation_and_holds_candidate():
    local = {
        "profiles": [
            {"id": "fleet", "ssid": "Fleet", "priority": 100},
            {"id": "local", "ssid": "Local", "priority": 10},
        ]
    }
    baseline = {"profiles": [{"id": "fleet", "ssid": "Fleet", "priority": 100}]}

    plan = dry_run_plan(local, baseline, mode="fleet-merge", include_candidate=True)

    assert plan["requires_confirmation"] is True
    assert plan["diff"]["drift_state"] == "local_extra"
    assert {profile["id"] for profile in plan["candidate_config"]["profiles"]} == {"fleet", "local"}


def test_profile_cli_import_apply_roundtrip(tmp_path, capsys):
    config_path = tmp_path / "config.json"
    baseline_path = tmp_path / "baseline.json"
    plan_path = tmp_path / "plan.json"
    state_dir = tmp_path / "state"
    config_path.write_text(
        json.dumps({"version": 1, "mode": "manage", "profiles": [
            {"id": "local", "ssid": "Local", "priority": 10, "password": "sample-only"},
        ]}),
        encoding="utf-8",
    )
    config_path.chmod(0o644)
    baseline_path.write_text(
        json.dumps({"version": 1, "mode": "manage", "profiles": [{"id": "fleet", "ssid": "Fleet", "priority": 100}]}),
        encoding="utf-8",
    )

    assert main([
        "profile",
        "import",
        "--config",
        str(config_path),
        "--file",
        str(baseline_path),
        "--mode",
        "fleet-merge",
        "--dry-run",
        "--output-plan",
        str(plan_path),
        "--state-dir",
        str(state_dir),
    ]) == 0
    out = json.loads(capsys.readouterr().out)
    token = out["confirmation_token"]
    assert out["diff"]["changes"]["preserve_local"] == ["local"]
    assert plan_path.stat().st_mode & 0o777 == 0o600
    assert json.loads(plan_path.read_text())["candidate_config"]["profiles"][1]["password"] == "sample-only"

    assert main([
        "profile",
        "apply",
        "--config",
        str(config_path),
        "--plan",
        str(plan_path),
        "--confirm",
        token,
        "--state-dir",
        str(state_dir),
    ]) == 0
    applied = json.loads(capsys.readouterr().out)
    updated = load_config(config_path)
    assert applied["applied"] is True
    assert {profile["id"] for profile in updated["profiles"]} == {"fleet", "local"}
    assert config_path.stat().st_mode & 0o777 == 0o600
    assert (state_dir / "audit" / "profile-control.jsonl").exists()


def test_profile_cli_export_redacts_by_default(tmp_path, capsys):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps({"version": 1, "profiles": [{"id": "field", "ssid": "Field", "password": "secret-value"}]}),
        encoding="utf-8",
    )

    assert main(["profile", "export", "--config", str(config_path)]) == 0
    exported = json.loads(capsys.readouterr().out)

    assert exported["profiles"][0]["password"] == ""
    assert exported["profiles"][0]["secret_status"] == "stored"
    assert "secret-value" not in json.dumps(exported)


def test_profile_diff_reads_public_export_without_materializing_credentials(tmp_path, capsys):
    inline = {"password": "sample-only"}
    external = {"password_file": "/example/private-file"}
    for credentials in (inline, external, {**inline, **external}, {}):
        private = tmp_path / "source.json"
        public = tmp_path / "public.json"
        network = {"id": "demo", "ssid": "Demo", "priority": 20, "disabled": True}
        private.write_text(json.dumps({"profiles": [{**network, **credentials}]}))
        assert main(["profile", "export", "--config", str(private)]) == 0
        exported = capsys.readouterr().out
        assert all(value not in exported for value in credentials.values())
        public.write_text(exported)
        compare = ["profile", "diff", "--config", str(private), "--baseline", str(public)]
        assert main(compare) == 0
        same = json.loads(capsys.readouterr().out)
        assert same["drift_state"] == "in_sync"
        assert same["baseline_hash"] == same["local_hash"]
        # Loading the same export as installed settings still yields no credential.
        loaded = load_config(public)["profiles"][0]
        assert not loaded["password"] and not loaded["password_file"]
        assert "secret_status" not in loaded and "has_inline_password" not in loaded
        private.write_text(json.dumps({"profiles": [{**network, **credentials, "priority": 30}]}))
        assert main(compare) == 0
        assert json.loads(capsys.readouterr().out)["changes"]["update_from_baseline"] == ["demo"]


def test_profile_cli_export_redacts_extra_secret_fields(tmp_path, capsys):
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "version": 1,
                "profiles": [
                    {"id": "field", "ssid": "Field", "password_file": "/run/private/pass", "metadata": {"token": "abc"}}
                ],
            }
        ),
        encoding="utf-8",
    )

    assert main(["profile", "export", "--config", str(config_path)]) == 0
    exported_text = capsys.readouterr().out
    exported = json.loads(exported_text)

    assert exported["profiles"][0]["password_file"] == ""
    assert exported["profiles"][0]["secret_status"] == "external file"
    assert "abc" not in exported_text
    assert "/run/private/pass" not in exported_text


def test_wifi_cli_add_edit_password_and_disable(tmp_path, monkeypatch, capsys):
    config_path = tmp_path / "config.json"
    state_dir = tmp_path / "state"
    config_path.write_text(json.dumps(smart_wifi_manager.default_config()), encoding="utf-8")

    monkeypatch.setattr(smart_wifi_manager.sys, "stdin", StringIO("first-secret"))
    assert main([
        "wifi", "add", "Lab WiFi", "--password-stdin",
        "--config", str(config_path), "--state-dir", str(state_dir),
    ]) == 0
    assert "first-secret" not in capsys.readouterr().out

    assert main([
        "wifi", "edit", "lab-wifi", "--ssid", "Lab Renamed", "--priority", "140", "--disable",
        "--config", str(config_path), "--state-dir", str(state_dir),
    ]) == 0
    capsys.readouterr()

    monkeypatch.setattr(smart_wifi_manager.sys, "stdin", StringIO("second-secret"))
    assert main([
        "wifi", "password", "lab-wifi", "--password-stdin",
        "--config", str(config_path), "--state-dir", str(state_dir),
    ]) == 0
    assert "second-secret" not in capsys.readouterr().out

    config = load_config(config_path)
    assert config["profiles"][0]["id"] == "lab-wifi"
    assert config["profiles"][0]["ssid"] == "Lab Renamed"
    assert config["profiles"][0]["priority"] == 140
    assert config["profiles"][0]["disabled"] is True
    assert config["profiles"][0]["password"] == "second-secret"
    assert (state_dir / "control" / "reload").exists()
    assert config_path.stat().st_mode & 0o777 == 0o600


def test_wifi_cli_open_network_and_remove(tmp_path, capsys):
    config_path = tmp_path / "config.json"
    state_dir = tmp_path / "state"
    config_path.write_text(json.dumps(smart_wifi_manager.default_config()), encoding="utf-8")

    assert main([
        "wifi", "add", "Guest", "--open",
        "--config", str(config_path), "--state-dir", str(state_dir),
    ]) == 0
    capsys.readouterr()
    assert load_config(config_path)["allow_open_networks"] is True

    assert main([
        "wifi", "remove", "guest", "--yes",
        "--config", str(config_path), "--state-dir", str(state_dir),
    ]) == 0
    assert load_config(config_path)["profiles"] == []


def test_swm_help_lists_wifi_workflows(capsys):
    assert main(["help", "wifi"]) == 0

    output = capsys.readouterr().out
    for command in ("wifi list", "wifi add", "wifi edit", "wifi modify", "wifi password", "wifi disable", "wifi enable", "wifi remove"):
        assert command in output


def test_swm_nested_help_shows_add_options(capsys):
    assert main(["help", "wifi", "add"]) == 0

    output = capsys.readouterr().out
    assert "--open" in output
    assert "--password-file" in output
    assert "--password-stdin" in output


def test_swm_dashboard_help_explains_unexpose_and_password_reset(capsys):
    assert main(["help", "dashboard"]) == 0

    output = capsys.readouterr().out
    assert "sudo swm dashboard hide" in output
    assert "Undo exposure" in output
    assert "sudo swm dashboard password" in output
    assert "Set or reset" in output
    assert "sudo swm dashboard unexpose" in output
    assert "sudo swm dashboard reset-password" in output


def test_dashboard_beginner_aliases_parse():
    parser = smart_wifi_manager.build_parser()

    assert parser.parse_args(["dashboard", "unexpose"]).dashboard_command == "unexpose"
    assert parser.parse_args(["dashboard", "reset-password"]).dashboard_command == "reset-password"


def test_wifi_modify_alias_updates_profile(tmp_path, capsys):
    config_path = tmp_path / "config.json"
    state_dir = tmp_path / "state"
    config = smart_wifi_manager.default_config()
    config["profiles"] = [{"id": "field", "ssid": "Field", "priority": 100}]
    config_path.write_text(json.dumps(config), encoding="utf-8")

    assert main([
        "wifi", "modify", "field", "--priority", "130",
        "--config", str(config_path), "--state-dir", str(state_dir),
    ]) == 0
    capsys.readouterr()

    assert load_config(config_path)["profiles"][0]["priority"] == 130


def test_dashboard_env_round_trip_keeps_secrets_private(tmp_path):
    env_path = tmp_path / "dashboard.env"
    values = {
        smart_wifi_manager.DASHBOARD_LISTEN_ENV: "0.0.0.0:9080",
        smart_wifi_manager.DASHBOARD_USER_ENV: "admin",
        smart_wifi_manager.DASHBOARD_PASSWORD_ENV: "$2b$12$hash-value",
        smart_wifi_manager.DASHBOARD_TOKEN_ENV: "token-value",
    }

    smart_wifi_manager.write_dashboard_env(env_path, values)

    assert smart_wifi_manager.parse_dashboard_env(env_path) == values
    assert env_path.stat().st_mode & 0o777 == 0o600


def test_dashboard_token_create_and_remove(tmp_path, monkeypatch, capsys):
    env_path = tmp_path / "dashboard.env"
    service_path = tmp_path / "dashboard.service"
    service_path.write_text(
        "ExecStart=/tmp/dashboard --listen ${SMART_WIFI_MANAGER_DASHBOARD_LISTEN}\n",
        encoding="utf-8",
    )
    restarts = []
    monkeypatch.setattr(smart_wifi_manager, "restart_dashboard", lambda service: restarts.append(service))
    base_args = {
        "env_file": str(env_path),
        "service": "dashboard-test.service",
        "service_file": str(service_path),
    }

    assert smart_wifi_manager.dashboard_token_command(Namespace(**base_args, token_command="create")) == 0
    created_output = capsys.readouterr().out
    values = smart_wifi_manager.parse_dashboard_env(env_path)
    assert values[smart_wifi_manager.DASHBOARD_TOKEN_ENV] in created_output
    assert values[smart_wifi_manager.DASHBOARD_LISTEN_ENV] == smart_wifi_manager.DEFAULT_DASHBOARD_LISTEN

    assert smart_wifi_manager.dashboard_token_command(Namespace(**base_args, token_command="remove")) == 0
    capsys.readouterr()
    assert smart_wifi_manager.DASHBOARD_TOKEN_ENV not in smart_wifi_manager.parse_dashboard_env(env_path)
    assert restarts == ["dashboard-test.service", "dashboard-test.service"]


def test_dashboard_expose_generates_login_and_updates_listener(tmp_path, monkeypatch, capsys):
    env_path = tmp_path / "dashboard.env"
    service_path = tmp_path / "dashboard.service"
    service_path.write_text(
        "ExecStart=/tmp/dashboard --listen ${SMART_WIFI_MANAGER_DASHBOARD_LISTEN}\n",
        encoding="utf-8",
    )
    systemctl_calls = []
    monkeypatch.setattr(
        smart_wifi_manager,
        "hash_dashboard_password",
        lambda password, binary_path: "$2b$12$generated-hash",
    )
    monkeypatch.setattr(
        smart_wifi_manager,
        "run_systemctl",
        lambda *arguments: systemctl_calls.append(arguments),
    )
    args = Namespace(
        env_file=str(env_path),
        service="dashboard-test.service",
        service_file=str(service_path),
        dashboard_binary=str(tmp_path / "dashboard"),
    )

    assert smart_wifi_manager.dashboard_listen_command(args, "0.0.0.0:9080") == 0

    output = capsys.readouterr().out
    values = smart_wifi_manager.parse_dashboard_env(env_path)
    assert values[smart_wifi_manager.DASHBOARD_LISTEN_ENV] == "0.0.0.0:9080"
    assert values[smart_wifi_manager.DASHBOARD_USER_ENV] == "admin"
    assert values[smart_wifi_manager.DASHBOARD_PASSWORD_ENV] == "$2b$12$generated-hash"
    assert "http://DEVICE_IP:9080" in output
    assert "Login password:" in output
    assert systemctl_calls == [
        ("enable", "dashboard-test.service"),
        ("restart", "dashboard-test.service"),
    ]
