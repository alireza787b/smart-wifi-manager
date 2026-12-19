#!/usr/bin/env python3
"""Smart Wi-Fi Manager core service.

This service keeps a Linux host connected to the best available known Wi-Fi
profile using NetworkManager (`nmcli`). It owns the canonical config and status
files used by the optional web dashboard.
"""

from __future__ import annotations

import argparse
import fcntl
import getpass
import hashlib
import ipaddress
import json
import logging
import os
import platform
import re
import secrets
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import wifi_adapters
from private_files import write_private_text
from profile_control import (
    apply_plan_file,
    dry_run_plan,
    profile_diff,
    profile_summary,
    promote_reference_draft,
    redacted_plan,
    save_plan,
    secret_status,
    validate_bundle,
    write_audit_entry,
)


def load_version() -> str:
    version_file = Path(__file__).with_name("VERSION")
    if version_file.exists():
        return version_file.read_text(encoding="utf-8").strip()
    return "2.1.0"


VERSION = load_version()
DEFAULT_CONFIG_PATH = Path("/etc/smart-wifi-manager/config.json")
DEFAULT_STATUS_PATH = Path("/run/smart-wifi-manager/status.json")
DEFAULT_STATE_DIR = Path("/var/lib/smart-wifi-manager")
DEFAULT_LOG_PATH = Path("/var/log/smart-wifi-manager/smart-wifi-manager.log")
DEFAULT_CONTROL_DIR_NAME = "control"
DEFAULT_SCAN_TRIGGER_FILE = "scan-now"
DEFAULT_RELOAD_TRIGGER_FILE = "reload"
DEFAULT_PROFILE_PLAN_PATH = DEFAULT_STATE_DIR / "profile-control" / "last-plan.json"
DEFAULT_DASHBOARD_ENV_PATH = Path("/etc/smart-wifi-manager/dashboard.env")
DEFAULT_DASHBOARD_SERVICE = "smart-wifi-manager-dashboard.service"
DEFAULT_DASHBOARD_SERVICE_PATH = Path("/etc/systemd/system/smart-wifi-manager-dashboard.service")
DEFAULT_DASHBOARD_LISTEN = "127.0.0.1:9080"
DEFAULT_DASHBOARD_REMOTE_LISTEN = "0.0.0.0:9080"
DEFAULT_DASHBOARD_BINARY_PATH = Path(__file__).with_name("build") / "smart-wifi-manager-dashboard"
DASHBOARD_LISTEN_ENV = "SMART_WIFI_MANAGER_DASHBOARD_LISTEN"
DASHBOARD_TOKEN_ENV = "SMART_WIFI_MANAGER_API_TOKEN"
DASHBOARD_USER_ENV = "SMART_WIFI_MANAGER_DASHBOARD_USER"
DASHBOARD_PASSWORD_ENV = "SMART_WIFI_MANAGER_DASHBOARD_PASSWORD_BCRYPT"
DASHBOARD_OPEN_ENV = "SMART_WIFI_MANAGER_ALLOW_UNAUTHENTICATED_MUTATIONS"
SECRET_FIELD_NAMES = {"password", "passphrase", "psk", "secret", "token", "api_key", "private_key"}
EXTERNAL_SECRET_FIELD_NAMES = {
    "password_file",
    "passphrase_file",
    "secret_file",
    "token_file",
    "api_key_file",
    "private_key_file",
}
SENSITIVE_COMMAND_ARG_KEYS = SECRET_FIELD_NAMES | {
    "802-11-wireless-security.psk",
    "wifi-sec.psk",
}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)


def normalize_mode(value: str | None) -> str:
    normalized = (value or "manage").strip().lower()
    if normalized in {"manage", "observe", "disabled"}:
        return normalized
    raise ValueError(f"Unsupported mode: {value!r}")


def normalize_interface(value: str | None) -> str:
    name = (value or "").strip()
    if name.lower().startswith("mac:"):
        return "mac:" + name[4:].upper()
    return name


def normalize_int(value: Any, default: int, minimum: int = 0) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(parsed, minimum)


def sanitize_profile(raw: dict[str, Any], index: int) -> dict[str, Any]:
    ssid = str(raw.get("ssid", "")).strip()
    if not ssid:
        raise ValueError(f"profiles[{index}] is missing ssid")

    priority = normalize_int(raw.get("priority", 100), 100, minimum=0)
    profile_id = str(raw.get("id") or ssid).strip()
    connection_name = str(raw.get("connection_name", "")).strip()
    password = str(raw.get("password", ""))
    password_file = str(raw.get("password_file", "")).strip()
    disabled = bool(raw.get("disabled", False))

    return {
        "id": profile_id,
        "ssid": ssid,
        "priority": priority,
        "connection_name": connection_name,
        "password": password,
        "password_file": password_file,
        "autoconnect": bool(raw.get("autoconnect", True)),
        "disabled": disabled,
        "notes": str(raw.get("notes", "")).strip(),
    }


def default_config() -> dict[str, Any]:
    return {
        "version": 1,
        "mode": "manage",
        "interface": "",
        "scan_interval_sec": 10,
        "signal_switch_threshold": 20,
        "connect_timeout_sec": 10,
        "cooldown_sec": 60,
        "allow_open_networks": False,
        "profiles": [],
    }


def load_config(path: Path, *, for_comparison: bool = False) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Configuration file not found: {path}")

    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Configuration file {path} must contain a JSON object")
    return normalize_config(payload, for_comparison=for_comparison)


def normalize_config(payload: dict[str, Any], *, for_comparison: bool = False) -> dict[str, Any]:
    config = default_config()
    config.update(payload)
    config["mode"] = normalize_mode(config.get("mode"))
    config["interface"] = normalize_interface(config.get("interface"))
    config["scan_interval_sec"] = normalize_int(config.get("scan_interval_sec"), 10, minimum=2)
    config["signal_switch_threshold"] = normalize_int(config.get("signal_switch_threshold"), 20, minimum=0)
    config["connect_timeout_sec"] = normalize_int(config.get("connect_timeout_sec"), 10, minimum=3)
    config["cooldown_sec"] = normalize_int(config.get("cooldown_sec"), 60, minimum=0)
    config["allow_open_networks"] = bool(config.get("allow_open_networks", False))

    raw_profiles = config.get("profiles", [])
    if not isinstance(raw_profiles, list):
        raise ValueError("profiles must be a list")

    seen_ids: set[str] = set()
    sanitized_profiles = []
    for index, raw_profile in enumerate(raw_profiles):
        if not isinstance(raw_profile, dict):
            raise ValueError(f"profiles[{index}] must be an object")
        profile = sanitize_profile(raw_profile, index)
        if for_comparison:
            # A public export describes credential storage without carrying the credential.
            profile["secret_status"] = secret_status(raw_profile)
        if profile["id"] in seen_ids:
            raise ValueError(f"Duplicate profile id: {profile['id']}")
        seen_ids.add(profile["id"])
        sanitized_profiles.append(profile)

    sanitized_profiles.sort(key=lambda item: (-item["priority"], item["ssid"].lower()))
    config["profiles"] = sanitized_profiles
    return config


def redacted_config(config: dict[str, Any]) -> dict[str, Any]:
    payload = json.loads(json.dumps(config))
    redact_secret_fields(payload)
    return payload


def redact_secret_fields(value: Any) -> str:
    states: list[str] = []
    if isinstance(value, dict):
        for key, raw_value in list(value.items()):
            normalized = key.lower().replace("-", "_")
            if normalized in EXTERNAL_SECRET_FIELD_NAMES:
                state = "external file" if str(raw_value or "").strip() else "missing"
                value[key] = ""
                states.append(state)
            elif normalized in SECRET_FIELD_NAMES:
                state = "stored" if str(raw_value or "").strip() else "missing"
                value[key] = ""
                states.append(state)
                if normalized == "password":
                    value["has_inline_password"] = state == "stored"
            else:
                states.append(redact_secret_fields(raw_value))
        if "profiles" not in value:
            value["secret_status"] = dominant_secret_status([state for state in states if state])
        if "clear_inline_password" in value:
            value["clear_inline_password"] = False
        return value.get("secret_status", dominant_secret_status([state for state in states if state]))
    if isinstance(value, list):
        for item in value:
            states.append(redact_secret_fields(item))
        return dominant_secret_status([state for state in states if state])
    return "missing"


def dominant_secret_status(states: list[str]) -> str:
    for candidate in ("external file", "stored", "redacted"):
        if candidate in states:
            return candidate
    return "missing"


def load_status(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def redact_command_args(command: list[str]) -> list[str]:
    redacted: list[str] = []
    redact_next = False
    for raw_part in command:
        part = str(raw_part)
        normalized = part.strip().lower().lstrip("-")
        if redact_next:
            redacted.append("REDACTED")
            redact_next = False
            continue
        redacted.append(part)
        if (
            normalized in SENSITIVE_COMMAND_ARG_KEYS
            or normalized.endswith(".psk")
            or normalized.endswith("password")
        ):
            redact_next = True
    return redacted


def run_command(command: list[str], logger: logging.Logger, timeout: int = 15) -> tuple[int, str, str]:
    safe_command = redact_command_args(command)
    logger.debug("Executing command: %s", " ".join(shlex.quote(part) for part in safe_command))
    proc = subprocess.run(
        command,
        env={**os.environ, "LC_ALL": "C"},
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def nmcli_present() -> bool:
    return shutil_which("nmcli") is not None


def systemctl_present() -> bool:
    return shutil_which("systemctl") is not None


def shutil_which(binary: str) -> str | None:
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        candidate = Path(directory) / binary
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def network_manager_active(logger: logging.Logger) -> bool | None:
    if not systemctl_present():
        return None
    code, _, _ = run_command(["systemctl", "is-active", "NetworkManager"], logger, timeout=5)
    if code == 0:
        return True
    if code in {1, 3}:
        return False
    return None


def resolve_adapter(config: dict, logger: logging.Logger, previous: str = "", avoid: str = "") -> dict:
    def run(command):
        return run_command(command, logger, timeout=3)

    requested = config["interface"]
    devices = wifi_adapters.inventory(run) if nmcli_present() else []
    default = wifi_adapters.ipv4_default(run)

    def known(name):
        if config["mode"] == "disabled":
            return False
        try:
            networks, _ = scan_networks(name, logger, rescan=False)
        except (OSError, subprocess.SubprocessError):
            return False
        return choose_target_profile(config, {}, networks).profile is not None

    selected = wifi_adapters.select(devices, requested, default, previous, avoid, known)
    return {
        "requested": requested, "active": selected["name"] if selected else "",
        "default_ipv4": default, "detected": devices,
        "fallback": bool(selected and requested.startswith("mac:") and selected["selector"] != requested),
    }


def detect_wifi_interface(requested: str, logger: logging.Logger) -> tuple[str | None, list[str]]:
    adapter = resolve_adapter({**default_config(), "interface": requested}, logger)
    name = adapter["active"]
    return (name, []) if name else (None, ["No eligible Wi-Fi interface"])


def current_connection(interface: str | None, logger: logging.Logger) -> dict[str, Any]:
    payload = {
        "interface": interface or "",
        "ssid": "",
        "connection_name": "",
        "signal": 0,
        "connected": False,
    }
    if not interface or not nmcli_present():
        return payload

    code, stdout, _ = run_command(
        ["nmcli", "-t", "-e", "no", "-f", "IN-USE,SSID,SIGNAL,SECURITY",
         "dev", "wifi", "list", "ifname", interface, "--rescan", "no"],
        logger,
        timeout=10,
    )
    if code != 0:
        return payload

    for line in stdout.splitlines():
        parts = line.rsplit(":", 2)
        if len(parts) != 3:
            continue
        access_point, signal, _security = parts
        in_use, _, ssid = access_point.partition(":")
        if in_use == "*":
            payload["ssid"] = ssid
            payload["signal"] = normalize_int(signal, 0, minimum=0)
            payload["connected"] = True
            break

    code, stdout, _ = run_command(
        ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"],
        logger,
        timeout=10,
    )
    if code == 0:
        for line in stdout.splitlines():
            parts = line.split(":", 3)
            if len(parts) < 4:
                continue
            device, dev_type, state, connection_name = parts
            if device == interface and dev_type == "wifi" and state == "connected":
                payload["connection_name"] = connection_name
                payload["connected"] = True
                break

    return payload


def scan_networks(
    interface: str | None, logger: logging.Logger, *, rescan: bool = True,
) -> tuple[list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    if not interface:
        warnings.append("No Wi-Fi interface available for scanning")
        return [], warnings
    if not nmcli_present():
        warnings.append("nmcli is not installed")
        return [], warnings

    code, stdout, stderr = run_command(
        ["nmcli", "-t", "-e", "no", "-f", "IN-USE,SSID,SIGNAL,SECURITY",
         "dev", "wifi", "list", "ifname", interface, "--rescan", "yes" if rescan else "no"],
        logger,
        timeout=20 if rescan else 4,
    )
    if code != 0:
        warnings.append(f"Failed to scan Wi-Fi networks: {stderr or stdout or 'unknown error'}")
        return [], warnings

    networks: list[dict[str, Any]] = []
    for line in stdout.splitlines():
        parts = line.rsplit(":", 2)
        if len(parts) != 3:
            continue
        access_point, signal, security = parts
        in_use, _, ssid = access_point.partition(":")
        ssid = ssid.strip()
        if not ssid:
            continue
        networks.append(
            {
                "ssid": ssid,
                "signal": normalize_int(signal, 0, minimum=0),
                "security": security.strip(),
                "in_use": in_use == "*",
            }
        )

    best_by_ssid: dict[str, dict[str, Any]] = {}
    for network in networks:
        current = best_by_ssid.get(network["ssid"])
        if current is None or network["signal"] > current["signal"]:
            best_by_ssid[network["ssid"]] = network

    deduped = sorted(best_by_ssid.values(), key=lambda item: (-item["signal"], item["ssid"].lower()))
    return deduped, warnings


@dataclass
class SelectionResult:
    profile: dict[str, Any] | None
    reason: str


def choose_target_profile(
    config: dict[str, Any],
    current: dict[str, Any],
    available_networks: list[dict[str, Any]],
) -> SelectionResult:
    visible = {network["ssid"]: network for network in available_networks}

    candidates: list[dict[str, Any]] = []
    for profile in config["profiles"]:
        if profile["disabled"]:
            continue
        network = visible.get(profile["ssid"])
        if network is None:
            continue
        if not config["allow_open_networks"] and not network["security"] and not profile["password"] and not profile["password_file"]:
            continue
        candidate = dict(profile)
        candidate["signal"] = network["signal"]
        candidate["security"] = network["security"]
        candidate["current"] = current.get("ssid") == profile["ssid"]
        candidates.append(candidate)

    if not candidates:
        return SelectionResult(profile=None, reason="no-known-network-visible")

    candidates.sort(key=lambda item: (-item["priority"], -item["signal"], item["ssid"].lower()))
    best = candidates[0]

    if current.get("connected") and current.get("ssid") == best["ssid"]:
        return SelectionResult(profile=None, reason="already-on-best-network")

    if current.get("connected"):
        current_candidate = next((item for item in candidates if item["ssid"] == current.get("ssid")), None)
        if current_candidate is not None:
            if best["priority"] < current_candidate["priority"]:
                return SelectionResult(profile=None, reason="current-network-higher-priority")
            if best["priority"] == current_candidate["priority"]:
                gain = best["signal"] - current_candidate["signal"]
                if gain < config["signal_switch_threshold"]:
                    return SelectionResult(profile=None, reason="signal-gain-below-threshold")

    return SelectionResult(profile=best, reason="better-network-available")


def profile_password(profile: dict[str, Any]) -> str:
    password_file = profile.get("password_file", "")
    if password_file:
        return Path(password_file).read_text(encoding="utf-8").strip()
    return profile.get("password", "")


def mark_managed_connection(
    connection_name: str,
    profile: dict[str, Any],
    config: dict[str, Any],
    logger: logging.Logger,
) -> None:
    """Best-effort NetworkManager ownership metadata for strict-prune safety."""
    timeout = int(config.get("connect_timeout_sec", 10)) + 2
    profile_id = str(profile.get("id") or profile.get("ssid") or connection_name)
    command = [
        "timeout",
        str(timeout),
        "nmcli",
        "connection",
        "modify",
        connection_name,
        "connection.user-data",
        f"smart-wifi-manager.managed=true,smart-wifi-manager.profile-id={profile_id}",
    ]
    code, stdout, stderr = run_command(command, logger, timeout=timeout)
    if code != 0:
        logger.debug(
            "NetworkManager managed metadata not applied for %s: %s",
            connection_name,
            stderr or stdout,
        )


def connect_on_adapter(adapter: dict, profile: dict, config: dict, logger: logging.Logger):
    """Keep simultaneous radios independent, including during a guarded trial."""
    name = adapter["active"]
    if len(adapter["detected"]) <= 1 and not adapter["requested"].startswith("mac:"):
        return connect_profile(name, profile, config, logger)
    radio = next((d for d in adapter["detected"] if d["name"] == name), None)
    if not radio or not radio["selector"]:
        return False, "A unique adapter identity is required for dual Wi-Fi."
    timeout = config["connect_timeout_sec"]

    def nm(*args):
        return run_command(["nmcli", *args], logger, timeout=timeout + 2)

    code, rows, _ = nm("-t", "-e", "no", "-f", "UUID,DEVICE,NAME", "connection", "show")
    if code:
        return False, "Could not verify Wi-Fi profiles."
    saved = [line.split(":", 2) for line in rows.splitlines() if line.count(":") >= 2]
    password = profile_password(profile)
    if not password and (profile.get("connection_name") or profile.get("security") or not config["allow_open_networks"]):
        # A pre-provisioned connection may be bound to the other radio.
        cid = profile.get("connection_name") or profile["ssid"]
        matches = [(u, dev) for u, dev, label in saved if label == cid]
        if len(matches) != 1 or matches[0][1] not in {"", "--", name}:
            return False, "The saved connection is unavailable on this adapter."
        uid = matches[0][0]
    else:
        # A MAC match selects hardware without cloning it. Never migrate an
        # active connection from a different device, or rewrite its settings.
        selector = radio["selector"]
        key = json.dumps([selector, profile["id"], bool(password)])
        uid = str(uuid.uuid5(uuid.NAMESPACE_URL, "smart-wifi-manager:" + key))
        label = "swm-" + uid
        # Prefer this connection to ordinary Wi-Fi (600). Other routes and
        # profiles retain their own metrics. -1 asks NM for its default.
        metric = "550" if selector == adapter["requested"] else "-1"
        settings = [
            "802-11-wireless.ssid", profile["ssid"], "802-11-wireless.mac-address", selector[4:],
            "connection.autoconnect", "no", "ipv4.route-metric", metric, "ipv6.route-metric", metric,
        ]
        if password:
            settings += ["802-11-wireless-security.key-mgmt", "wpa-psk", "802-11-wireless-security.psk", password]
        existing = [(dev, cid) for u, dev, cid in saved if u == uid]
        if existing:
            if len(existing) != 1 or existing[0][1] != label or existing[0][0] not in {"", "--", name}:
                return False, "The adapter profile is already in use."
            code, _, _ = nm("connection", "modify", "--temporary", "uuid", uid, *settings)
        else:
            code, _, _ = nm("connection", "add", "save", "no", "type", "wifi", "ifname", "*",
                            "con-name", label, "connection.uuid", uid, *settings)
        if code:
            return False, "Could not prepare the adapter profile."
    code, _, _ = nm("--wait", str(timeout), "connection", "up", "uuid", uid, "ifname", name)
    return (False, "Could not activate this adapter.") if code else (True, "Connected")


def connect_profile(interface: str | None, profile: dict[str, Any], config: dict[str, Any], logger: logging.Logger) -> tuple[bool, str]:
    if not interface:
        return False, "No Wi-Fi interface available"

    ssid = profile["ssid"]
    connection_name = profile.get("connection_name") or ssid
    password = profile_password(profile)
    timeout = str(config["connect_timeout_sec"])

    commands: list[tuple[list[str], bool]] = []
    if password:
        commands.append(
            (
                [
                    "timeout",
                    timeout,
                    "nmcli",
                    "connection",
                    "modify",
                    connection_name,
                    "802-11-wireless.ssid",
                    ssid,
                    "802-11-wireless-security.key-mgmt",
                    "wpa-psk",
                    "802-11-wireless-security.psk",
                    password,
                    "connection.autoconnect",
                    "yes",
                ],
                False,
            )
        )
    if password or profile.get("connection_name"):
        commands.append((["timeout", timeout, "nmcli", "connection", "up", "id", connection_name, "ifname", interface], True))

    connect_cmd = ["timeout", timeout, "nmcli", "dev", "wifi", "connect", ssid, "ifname", interface]
    if password:
        connect_cmd.extend(["password", password])
    connect_cmd.extend(["name", connection_name])
    commands.append((connect_cmd, True))

    last_message = ""
    for command, activates_connection in commands:
        code, stdout, stderr = run_command(command, logger, timeout=config["connect_timeout_sec"] + 2)
        if code == 0:
            if activates_connection:
                mark_managed_connection(connection_name, profile, config, logger)
                return True, stdout or f"Connected to {ssid}"
            continue
        last_message = stderr or stdout
        logger.warning("Wi-Fi connection attempt failed for %s via %s: %s", ssid, command[2], stderr or stdout)

    return False, last_message or f"Failed to connect to {ssid}"


def checkpoint_call(method: str, signature: str, *args: str) -> list:
    manager = "org.freedesktop.NetworkManager"
    result = subprocess.run(
        ["busctl", "--json=short", "call", manager, "/org/freedesktop/NetworkManager",
         manager, method, signature, *args],
        capture_output=True, text=True, timeout=4, check=True,
    )
    return json.loads(result.stdout)["data"] if result.stdout else []


def gateway_reachable(interface: str, logger: logging.Logger) -> bool:
    for family in ("IP4", "IP6"):
        code, address, _ = run_command(
            ["nmcli", "-e", "no", "-g", f"{family}.GATEWAY", "device", "show", interface], logger, timeout=3,
        )
        try:
            gateway = ipaddress.ip_address(address)
        except ValueError:
            continue
        if code == 0 and not gateway.is_unspecified:
            code, _, _ = run_command(
                ["ping", "-n", "-I", interface, "-c", "1", "-W", "2", str(gateway)], logger, timeout=3,
            )
            if code == 0:
                return True
    return False


def wifi_profile_target(previous: dict, candidate: dict, current: dict, networks: list) -> dict | None:
    if candidate["mode"] != "manage":
        return None
    ssid = current["ssid"]
    new_active = next((p for p in candidate["profiles"] if p["ssid"] == ssid and not p["disabled"]), None)
    old_active = next((p for p in previous["profiles"] if p["ssid"] == ssid and not p["disabled"]), None)
    keys = ("connection_name", "password", "password_file")
    if new_active and any(new_active[key] != (old_active or {}).get(key, "") for key in keys):
        return new_active
    return choose_target_profile(candidate, current, networks).profile


def reachable_peer(station: tuple[str, int]) -> tuple[str, int] | None:
    try:
        with socket.create_connection(station, timeout=2) as connection:
            return connection.getpeername()[:2]
    except OSError:
        return None


def wait_for_wifi_link(
    interface: str, ssid: str, logger: logging.Logger, station: tuple[str, int] | None,
) -> bool:
    deadline = time.monotonic() + 7
    while True:
        if current_connection(interface, logger)["ssid"] == ssid:
            reached = reachable_peer(station) if station else gateway_reachable(interface, logger)
            if reached:
                return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def apply_reviewed_wifi_config(
    config_path: Path, revision: str, desired: dict, logger: logging.Logger, station: dict | None = None,
    managed: str = "",
) -> dict:
    previous_bytes = config_path.read_bytes()
    if hashlib.sha256(previous_bytes).hexdigest() != revision:
        return {"applied": False, "error": "Wi-Fi settings changed. Review again."}
    previous = normalize_config(json.loads(previous_bytes))
    candidate = normalize_config(desired)
    if previous["interface"] != candidate["interface"]:
        return {"applied": False, "error": "Change the Wi-Fi interface locally before applying this profile."}

    def save_candidate() -> None:
        if config_path.read_bytes() != previous_bytes:
            raise ValueError("config changed during review")
        write_private_text(config_path, json.dumps(candidate, indent=2, sort_keys=True) + "\n")

    adapter = resolve_adapter(previous, logger, managed)
    interface = adapter["active"]
    # A different SSID list can make another radio eligible even without a
    # preference change. The trial checkpoint protects exactly one device.
    if (managed and interface != managed) or resolve_adapter(candidate, logger, interface)["active"] != interface:
        return {"applied": False, "error": "The active adapter changed. Review Wi-Fi locally."}
    current = current_connection(interface, logger)
    networks, _ = scan_networks(interface, logger, rescan=False) if interface else ([], [])
    target = wifi_profile_target(previous, candidate, current, networks)
    if target is None:
        save_candidate()
        return {"applied": True, "link_verified": False}

    peer = reachable_peer((station["host"], station["port"])) if station else None
    if station and not peer:
        return {"applied": False, "error": "The station link could not be verified before changing Wi-Fi."}
    if not interface or (not peer and not gateway_reachable(interface, logger)):
        return {"applied": False, "error": "The current Wi-Fi gateway cannot be verified."}
    _, device, _ = run_command(["nmcli", "-g", "GENERAL.DBUS-PATH", "device", "show", interface], logger, timeout=3)
    if not device.startswith("/org/freedesktop/NetworkManager/Devices/"):
        return {"applied": False, "error": "Could not protect this Wi-Fi interface."}
    # Delete trial connections created after the checkpoint on rollback.
    checkpoint, = checkpoint_call("CheckpointCreate", "aouu", "1", device, "45", "2")
    saved = False
    try:
        trial = {**candidate, "connect_timeout_sec": min(candidate["connect_timeout_sec"], 6)}
        connected, _ = connect_on_adapter(adapter, target, trial, logger)
        if not connected or not wait_for_wifi_link(interface, target["ssid"], logger, peer):
            raise ValueError("association or link probe failed")
        save_candidate()
        saved = True
        checkpoint_call("CheckpointDestroy", "o", checkpoint)
        result = {"applied": True, "link_verified": True}
        if peer:
            result["management_verified"] = True
        return result
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("Wi-Fi profile trial failed (%s). Restoring the previous connection.", type(exc).__name__)
        try:
            if saved:
                write_private_text(config_path, previous_bytes.decode("utf-8"))
            results, = checkpoint_call("CheckpointRollback", "o", checkpoint)
            restored = results.get(device) == 0 and wait_for_wifi_link(interface, current["ssid"], logger, peer)
        except (OSError, ValueError, subprocess.SubprocessError):
            restored = False
        if restored:
            return {"applied": False, "outcome": "rolled_back", "error": "Previous Wi-Fi connection restored."}
        return {"applied": False, "outcome": "unknown", "error": "Wi-Fi recovery could not be confirmed."}


def configure_logger(log_path: Path, verbose: bool = False) -> logging.Logger:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("smart_wifi_manager")
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    file_handler = RotatingFileHandler(log_path, maxBytes=5 * 1024 * 1024, backupCount=3)
    file_handler.setFormatter(formatter)
    file_handler.setLevel(logging.DEBUG)
    logger.addHandler(file_handler)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    stream_handler.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.addHandler(stream_handler)

    return logger


def consume_control_file(path: Path) -> bool:
    if not path.exists():
        return False
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


def wait_for_profile_apply(
    listener: socket.socket | None, seconds: int, config_path: Path, logger: logging.Logger, managed: str = "",
) -> None:
    if listener is None:
        time.sleep(seconds)
        return
    listener.settimeout(seconds)
    try:
        connection, _ = listener.accept()
    except TimeoutError:
        return
    with connection:
        connection.settimeout(3)
        try:
            with connection.makefile("rb") as request:
                body = request.readline((4 << 20) + 1)
            if not body.endswith(b"\n") or len(body) > 4 << 20:
                return
            payload = json.loads(body)
            if time.time() > payload["expires_at"]:
                outcome = {"applied": False, "error": "The Wi-Fi manager is busy. Review again."}
            else:
                outcome = apply_reviewed_wifi_config(
                    config_path, payload["revision"], payload["config"], logger, payload.get("station"), managed,
                )
        except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
            logger.warning("Wi-Fi profile apply failed (%s).", type(exc).__name__)
            outcome = {"applied": False, "error": "The Wi-Fi manager could not apply the settings."}
        try:
            connection.sendall(json.dumps(outcome).encode("utf-8") + b"\n")
        except OSError:
            logger.info("Wi-Fi profile caller disconnected. Apply outcome: %s", outcome.get("outcome", outcome["applied"]))


def service_loop(config_path: Path, status_path: Path, state_dir: Path, log_path: Path, once: bool, verbose: bool) -> int:
    logger = configure_logger(log_path, verbose=verbose)
    control_dir = state_dir / DEFAULT_CONTROL_DIR_NAME
    control_dir.mkdir(parents=True, exist_ok=True)
    if once:
        return monitor_wifi(config_path, status_path, state_dir, log_path, logger, once=True)
    socket_path = control_dir / "apply.sock"
    lock_fd = os.open(control_dir / "apply.lock", os.O_CREAT | os.O_WRONLY, 0o600)
    with os.fdopen(lock_fd, "w") as lock, socket.socket(socket.AF_UNIX) as listener:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        socket_path.unlink(missing_ok=True)
        listener.bind(str(socket_path))
        try:
            socket_path.chmod(0o600)
            listener.listen(1)
            return monitor_wifi(config_path, status_path, state_dir, log_path, logger, listener=listener)
        finally:
            socket_path.unlink(missing_ok=True)


def monitor_wifi(
    config_path: Path, status_path: Path, state_dir: Path, log_path: Path,
    logger: logging.Logger, *, once: bool = False, listener: socket.socket | None = None,
) -> int:
    control_dir = state_dir / DEFAULT_CONTROL_DIR_NAME
    previous_adapter = ""
    failed_adapter = ""
    retry_at = 0.0
    last_switch_at = 0.0
    last_switch_reason = ""
    last_switch_target = ""
    logger.info("smart-wifi-manager %s starting", VERSION)

    while True:
        warnings: list[str] = []
        try:
            config = load_config(config_path)
        except Exception as exc:
            logger.error("Failed to load config %s: %s", config_path, exc)
            atomic_write_json(
                status_path,
                {
                    "version": VERSION,
                    "timestamp": utc_now(),
                    "error": str(exc),
                    "config_path": str(config_path),
                    "warnings": [str(exc)],
                    "service": {"mode": "error"},
                },
            )
            if once:
                return 1
            wait_for_profile_apply(listener, 5, config_path, logger)
            continue

        requested_scan = consume_control_file(control_dir / DEFAULT_SCAN_TRIGGER_FILE)
        consume_control_file(control_dir / DEFAULT_RELOAD_TRIGGER_FILE)

        avoid = failed_adapter if time.monotonic() < retry_at else ""
        adapter = resolve_adapter(config, logger, previous_adapter, avoid)
        interface = adapter["active"]
        if not interface:
            warnings.append("No eligible Wi-Fi interface")
        current = current_connection(interface, logger)

        available_networks: list[dict[str, Any]] = []
        scan_warnings: list[str] = []
        if config["mode"] in {"manage", "observe"} or requested_scan:
            available_networks, scan_warnings = scan_networks(interface, logger)
            warnings.extend(scan_warnings)

        selected = choose_target_profile(config, current, available_networks)
        switch_attempted = False
        switch_result = "not-attempted"

        if config["mode"] == "manage" and selected.profile is not None:
            now = time.time()
            if requested_scan or interface != previous_adapter or (now - last_switch_at) >= config["cooldown_sec"]:
                switch_attempted = True
                try:
                    ok, message = connect_on_adapter(adapter, selected.profile, config, logger)
                except (OSError, subprocess.SubprocessError):
                    ok, message = False, "Wi-Fi activation did not complete."
                switch_result = message
                if ok:
                    last_switch_at = now
                    last_switch_reason = selected.reason
                    last_switch_target = selected.profile["ssid"]
                    logger.info("Switched Wi-Fi to %s (%s)", selected.profile["ssid"], selected.reason)
                    current = current_connection(interface, logger)
                else:
                    warnings.append(message)
                    failed_adapter = interface
                    retry_at = time.monotonic() + config["cooldown_sec"]
                    alternate = resolve_adapter(config, logger, previous_adapter, interface)
                    if alternate["active"] != interface:
                        adapter = alternate
                        interface = adapter["active"]
                        current = current_connection(interface, logger)
                        available_networks, _ = scan_networks(interface, logger, rescan=False)
                def query(command):
                    return run_command(command, logger, timeout=3)

                adapter["detected"] = wifi_adapters.inventory(query)
                adapter["default_ipv4"] = wifi_adapters.ipv4_default(query)
            else:
                switch_result = "cooldown-active"

        previous_adapter = interface
        status_payload = {
            "version": VERSION,
            "timestamp": utc_now(),
            "hostname": socket.gethostname(),
            "service": {
                "mode": config["mode"],
                "config_path": str(config_path),
                "status_path": str(status_path),
                "state_dir": str(state_dir),
                "log_path": str(log_path),
                "requested_scan": requested_scan,
            },
            "system": {
                "platform": platform.platform(),
                "python": platform.python_version(),
                "nmcli_present": nmcli_present(),
                "network_manager_active": network_manager_active(logger),
            },
            "interface": adapter,
            "current_connection": current,
            "selection": {
                "reason": selected.reason,
                "target_ssid": selected.profile["ssid"] if selected.profile else "",
                "switch_attempted": switch_attempted,
                "switch_result": switch_result,
                "last_switch_at": datetime.fromtimestamp(last_switch_at, timezone.utc).replace(microsecond=0).isoformat()
                if last_switch_at
                else "",
                "last_switch_reason": last_switch_reason,
                "last_switch_target": last_switch_target,
            },
            "scan": {
                "available_networks": available_networks,
                "available_count": len(available_networks),
            },
            "profiles": [
                {
                    "id": profile["id"],
                    "ssid": profile["ssid"],
                    "priority": profile["priority"],
                    "connection_name": profile["connection_name"],
                    "password_file": profile["password_file"],
                    "has_inline_password": bool(profile["password"]),
                    "disabled": profile["disabled"],
                    "current": current.get("ssid") == profile["ssid"],
                    "visible": any(network["ssid"] == profile["ssid"] for network in available_networks),
                    "signal": next((network["signal"] for network in available_networks if network["ssid"] == profile["ssid"]), 0),
                }
                for profile in config["profiles"]
            ],
            "warnings": warnings,
        }
        atomic_write_json(status_path, status_payload)

        if once:
            return 0

        wait_for_profile_apply(listener, config["scan_interval_sec"], config_path, logger, interface)


def print_json(path: Path, redacted: bool = False) -> int:
    if redacted:
        payload = redacted_config(load_config(path))
    else:
        payload = load_config(path)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def save_config(config_path: Path, config: dict[str, Any], state_dir: Path = DEFAULT_STATE_DIR) -> None:
    """Validate and atomically save an operator-edited config."""
    normalized = normalize_config(config)
    write_private_text(config_path, json.dumps(normalized, indent=2, sort_keys=True) + "\n")
    control_dir = state_dir / DEFAULT_CONTROL_DIR_NAME
    control_dir.mkdir(parents=True, exist_ok=True)
    (control_dir / DEFAULT_RELOAD_TRIGGER_FILE).touch(mode=0o600, exist_ok=True)


def profile_id_from_ssid(ssid: str) -> str:
    profile_id = re.sub(r"[^a-z0-9]+", "-", ssid.strip().lower()).strip("-")
    return profile_id[:48] or "network"


def unique_profile_id(config: dict[str, Any], requested: str) -> str:
    used = {str(profile.get("id", "")).lower() for profile in config.get("profiles", [])}
    base = profile_id_from_ssid(requested)
    if base.lower() not in used:
        return base
    for suffix in range(2, 1000):
        candidate = f"{base}-{suffix}"
        if candidate.lower() not in used:
            return candidate
    raise ValueError("Could not create a unique profile id")


def find_profile_index(config: dict[str, Any], selector: str) -> int:
    selector_lower = selector.strip().lower()
    id_matches = [
        index
        for index, profile in enumerate(config.get("profiles", []))
        if str(profile.get("id", "")).lower() == selector_lower
    ]
    if id_matches:
        return id_matches[0]
    ssid_matches = [
        index
        for index, profile in enumerate(config.get("profiles", []))
        if str(profile.get("ssid", "")).lower() == selector_lower
    ]
    if len(ssid_matches) == 1:
        return ssid_matches[0]
    if len(ssid_matches) > 1:
        raise ValueError(f"More than one profile uses SSID {selector!r}; use the profile id")
    raise ValueError(f"Wi-Fi profile not found: {selector}")


def read_secret_from_stdin(label: str) -> str:
    value = sys.stdin.read().rstrip("\r\n")
    if not value:
        raise ValueError(f"{label} from stdin is empty")
    return value


def prompt_wifi_password() -> str:
    if not sys.stdin.isatty():
        raise ValueError("An interactive terminal is required; use --password-stdin or --password-file")
    return getpass.getpass("Wi-Fi password (hidden): ")


def wifi_list_command(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config))
    profiles = config.get("profiles", [])
    if args.json:
        return _print_payload(redacted_config(config))
    if not profiles:
        print("No saved Wi-Fi networks.")
        return 0
    print(f"{'ID':<22} {'SSID':<30} {'PRIORITY':<8} {'STATE':<8} PASSWORD")
    for profile in profiles:
        secret_state = "file" if profile["password_file"] else "stored" if profile["password"] else "none"
        state = "disabled" if profile["disabled"] else "enabled"
        print(
            f"{profile['id'][:22]:<22} {profile['ssid'][:30]:<30} "
            f"{profile['priority']:<8} {state:<8} {secret_state}"
        )
    return 0


def wifi_add_command(args: argparse.Namespace) -> int:
    config_path = Path(args.config)
    config = load_config(config_path)
    if any(str(profile.get("ssid", "")).lower() == args.ssid.strip().lower() for profile in config["profiles"]):
        raise ValueError(f"SSID {args.ssid!r} is already saved; use 'swm wifi edit {shlex.quote(args.ssid)}'")

    password = ""
    password_file = args.password_file or ""
    if args.password_stdin:
        password = read_secret_from_stdin("Wi-Fi password")
    elif not args.open and not password_file:
        password = prompt_wifi_password()
        if not password and not args.connection_name:
            raise ValueError("Password cannot be empty. Use --open for Wi-Fi without a password.")

    if args.open:
        config["allow_open_networks"] = True

    profile_id = args.id or unique_profile_id(config, args.ssid)
    config["profiles"].append(
        {
            "id": profile_id,
            "ssid": args.ssid.strip(),
            "priority": args.priority,
            "connection_name": args.connection_name or "",
            "password": password,
            "password_file": password_file,
            "autoconnect": True,
            "disabled": False,
            "notes": args.notes or "",
        }
    )
    save_config(config_path, config, Path(args.state_dir))
    print(f"Saved Wi-Fi network {args.ssid!r} as {profile_id!r}.")
    return 0


def wifi_edit_command(args: argparse.Namespace) -> int:
    config_path = Path(args.config)
    config = load_config(config_path)
    index = find_profile_index(config, args.profile)
    profile = config["profiles"][index]
    changed = False
    for arg_name, field_name in (
        ("ssid", "ssid"),
        ("priority", "priority"),
        ("connection_name", "connection_name"),
        ("password_file", "password_file"),
        ("notes", "notes"),
    ):
        value = getattr(args, arg_name)
        if value is not None:
            profile[field_name] = value.strip() if isinstance(value, str) else value
            changed = True
    if args.disabled is not None:
        profile["disabled"] = args.disabled
        changed = True
    if args.ssid is not None and any(
        other_index != index and str(other.get("ssid", "")).lower() == args.ssid.strip().lower()
        for other_index, other in enumerate(config["profiles"])
    ):
        raise ValueError(f"SSID {args.ssid!r} is already saved")
    if args.password_file:
        profile["password"] = ""
    if args.clear_password:
        profile["password"] = ""
        profile["password_file"] = ""
        changed = True
    if not changed:
        raise ValueError("No changes supplied. Example: swm wifi edit home --ssid 'New name' --priority 120")
    save_config(config_path, config, Path(args.state_dir))
    print(f"Updated Wi-Fi network {profile['ssid']!r}.")
    return 0


def wifi_password_command(args: argparse.Namespace) -> int:
    config_path = Path(args.config)
    config = load_config(config_path)
    index = find_profile_index(config, args.profile)
    password = read_secret_from_stdin("Wi-Fi password") if args.password_stdin else prompt_wifi_password()
    if not password:
        raise ValueError("Wi-Fi password cannot be empty")
    config["profiles"][index]["password"] = password
    config["profiles"][index]["password_file"] = ""
    save_config(config_path, config, Path(args.state_dir))
    print(f"Updated the password for {config['profiles'][index]['ssid']!r}.")
    return 0


def wifi_state_command(args: argparse.Namespace, disabled: bool) -> int:
    config_path = Path(args.config)
    config = load_config(config_path)
    index = find_profile_index(config, args.profile)
    config["profiles"][index]["disabled"] = disabled
    save_config(config_path, config, Path(args.state_dir))
    verb = "Disabled" if disabled else "Enabled"
    print(f"{verb} Wi-Fi network {config['profiles'][index]['ssid']!r}.")
    return 0


def wifi_remove_command(args: argparse.Namespace) -> int:
    config_path = Path(args.config)
    config = load_config(config_path)
    index = find_profile_index(config, args.profile)
    profile = config["profiles"][index]
    if not args.yes:
        if not sys.stdin.isatty():
            raise ValueError("Use --yes for non-interactive removal")
        answer = input(f"Remove saved Wi-Fi network {profile['ssid']!r}? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("No changes made.")
            return 0
    del config["profiles"][index]
    save_config(config_path, config, Path(args.state_dir))
    print(f"Removed Wi-Fi network {profile['ssid']!r}.")
    return 0


def config_edit_command(args: argparse.Namespace) -> int:
    config_path = Path(args.config)
    load_config(config_path)
    editor_value = os.environ.get("EDITOR", "").strip()
    if editor_value:
        editor = shlex.split(editor_value)
    else:
        editor_name = next((name for name in ("nano", "vi") if shutil_which(name)), None)
        if not editor_name:
            raise ValueError("No editor found. Set EDITOR, for example: export EDITOR=nano")
        editor = [editor_name]

    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as handle:
        edit_path = Path(handle.name)
        handle.write(config_path.read_text(encoding="utf-8"))
    try:
        result = subprocess.run([*editor, str(edit_path)], check=False)
        if result.returncode != 0:
            raise ValueError(f"Editor exited with status {result.returncode}; no changes were saved")
        raw = json.loads(edit_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("Config must contain one JSON object; no changes were saved")
        load_config(edit_path)
        save_config(config_path, raw, Path(args.state_dir))
    finally:
        edit_path.unlink(missing_ok=True)
    print(f"Saved and validated {config_path}.")
    return 0


def parse_dashboard_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        try:
            parts = shlex.split(line, comments=True, posix=True)
        except ValueError as exc:
            raise ValueError(f"Invalid dashboard environment line: {raw_line}") from exc
        if len(parts) != 1 or "=" not in parts[0]:
            raise ValueError(f"Invalid dashboard environment line: {raw_line}")
        key, value = parts[0].split("=", 1)
        values[key] = value
    return values


def dashboard_env_quote(value: str) -> str:
    if "'" in value or "\n" in value or "\r" in value:
        raise ValueError("Dashboard environment values cannot contain quotes or newlines")
    return f"'{value}'"


def write_dashboard_env(path: Path, values: dict[str, str]) -> None:
    preferred_order = (
        DASHBOARD_LISTEN_ENV,
        DASHBOARD_USER_ENV,
        DASHBOARD_PASSWORD_ENV,
        DASHBOARD_TOKEN_ENV,
        DASHBOARD_OPEN_ENV,
    )
    ordered_keys = [key for key in preferred_order if values.get(key) is not None]
    ordered_keys.extend(sorted(key for key in values if key not in preferred_order))
    lines = [
        "# Smart Wi-Fi Manager dashboard settings",
        "# Managed by install.sh and the swm command.",
    ]
    lines.extend(f"{key}={dashboard_env_quote(values[key])}" for key in ordered_keys if values[key] != "")
    write_private_text(path, "\n".join(lines) + "\n")


def dashboard_listen_is_loopback(listen: str) -> bool:
    host = listen.rsplit(":", 1)[0].strip("[]").lower()
    return host == "localhost" or host == "::1" or host.startswith("127.")


def validate_dashboard_listen(listen: str) -> str:
    value = listen.strip()
    if ":" not in value:
        raise ValueError("Dashboard address must include a port, for example 0.0.0.0:9080")
    port_text = value.rsplit(":", 1)[1]
    try:
        port = int(port_text)
    except ValueError as exc:
        raise ValueError("Dashboard port must be a number") from exc
    if not 1 <= port <= 65535:
        raise ValueError("Dashboard port must be between 1 and 65535")
    return value


def hash_dashboard_password(password: str, binary_path: Path = DEFAULT_DASHBOARD_BINARY_PATH) -> str:
    if not binary_path.is_file() or not os.access(binary_path, os.X_OK):
        raise ValueError(
            f"Dashboard binary not found at {binary_path}. Run 'sudo ./install.sh --install-dashboard-only' first."
        )
    proc = subprocess.run(
        [str(binary_path), "--hash-password"],
        input=password,
        capture_output=True,
        text=True,
        check=False,
    )
    password_hash = proc.stdout.strip()
    if proc.returncode != 0 or not password_hash.startswith(("$2a$", "$2b$", "$2y$")):
        raise ValueError(proc.stderr.strip() or "Dashboard password hashing failed")
    return password_hash


def run_systemctl(*arguments: str) -> None:
    proc = subprocess.run(["systemctl", *arguments], capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise ValueError(proc.stderr.strip() or proc.stdout.strip() or "systemctl command failed")


def restart_dashboard(service: str = DEFAULT_DASHBOARD_SERVICE) -> None:
    active = subprocess.run(
        ["systemctl", "is-active", service], capture_output=True, text=True, check=False
    ).returncode == 0
    if active:
        run_systemctl("restart", service)


def ensure_dynamic_dashboard_service(service_path: Path = DEFAULT_DASHBOARD_SERVICE_PATH) -> None:
    if not service_path.exists():
        raise ValueError("Dashboard is not installed. Run 'sudo ./install.sh' first.")
    payload = service_path.read_text(encoding="utf-8")
    if DASHBOARD_LISTEN_ENV not in payload:
        raise ValueError("Dashboard service needs updating. Run 'sudo ./install.sh --install-dashboard-only' once.")


def ensure_dashboard_login(values: dict[str, str], binary_path: Path) -> tuple[dict[str, str], str | None]:
    if values.get(DASHBOARD_USER_ENV) and values.get(DASHBOARD_PASSWORD_ENV):
        return values, None
    password = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789-_.") for _ in range(24))
    values[DASHBOARD_USER_ENV] = "admin"
    values[DASHBOARD_PASSWORD_ENV] = hash_dashboard_password(password, binary_path)
    return values, password


def dashboard_status_command(args: argparse.Namespace) -> int:
    if not Path(args.service_file).exists():
        print("Dashboard is not installed. Run: sudo ./install.sh")
        return 0
    values = parse_dashboard_env(Path(args.env_file))
    listen = values.get(DASHBOARD_LISTEN_ENV, DEFAULT_DASHBOARD_LISTEN)
    active = subprocess.run(
        ["systemctl", "is-active", args.service], capture_output=True, text=True, check=False
    ).returncode == 0
    enabled = subprocess.run(
        ["systemctl", "is-enabled", args.service], capture_output=True, text=True, check=False
    ).returncode == 0
    print(f"Dashboard: {'running' if active else 'stopped'} ({'starts at boot' if enabled else 'disabled at boot'})")
    print(f"Listening: {listen}")
    print(f"Exposure:  {'LAN/VPN' if not dashboard_listen_is_loopback(listen) else 'this computer only'}")
    print(f"Login:     {'configured' if values.get(DASHBOARD_USER_ENV) and values.get(DASHBOARD_PASSWORD_ENV) else 'not configured'}")
    print(f"API token: {'configured' if values.get(DASHBOARD_TOKEN_ENV) else 'not configured'}")
    return 0


def dashboard_listen_command(args: argparse.Namespace, listen: str) -> int:
    ensure_dynamic_dashboard_service(Path(args.service_file))
    values = parse_dashboard_env(Path(args.env_file))
    listen = validate_dashboard_listen(listen)
    values[DASHBOARD_LISTEN_ENV] = listen
    values.pop(DASHBOARD_OPEN_ENV, None)
    generated_password: str | None = None
    if not dashboard_listen_is_loopback(listen):
        values, generated_password = ensure_dashboard_login(values, Path(args.dashboard_binary))
    write_dashboard_env(Path(args.env_file), values)
    run_systemctl("enable", args.service)
    run_systemctl("restart", args.service)
    if dashboard_listen_is_loopback(listen):
        print(f"Dashboard is available only on this computer: http://{listen}")
    else:
        port = listen.rsplit(":", 1)[1]
        print(f"Dashboard is exposed to your LAN/VPN. Open: http://DEVICE_IP:{port}")
        if generated_password:
            print("Login username: admin")
            print(f"Login password: {generated_password}")
            print("Save this password now. It cannot be displayed again.")
        else:
            print(f"Login username: {values.get(DASHBOARD_USER_ENV, 'admin')}")
    return 0


def dashboard_off_command(args: argparse.Namespace) -> int:
    run_systemctl("disable", "--now", args.service)
    print("Dashboard stopped and disabled at boot. Wi-Fi management is still running.")
    return 0


def dashboard_token_command(args: argparse.Namespace) -> int:
    env_path = Path(args.env_file)
    values = parse_dashboard_env(env_path)
    if args.token_command == "status":
        print("API token is configured." if values.get(DASHBOARD_TOKEN_ENV) else "No API token is configured.")
        return 0
    ensure_dynamic_dashboard_service(Path(args.service_file))
    if args.token_command == "remove":
        listen = values.get(DASHBOARD_LISTEN_ENV, DEFAULT_DASHBOARD_LISTEN)
        has_login = values.get(DASHBOARD_USER_ENV) and values.get(DASHBOARD_PASSWORD_ENV)
        if not dashboard_listen_is_loopback(listen) and not has_login:
            raise ValueError("Set a dashboard password or run 'swm dashboard hide' before removing the API token.")
        values.pop(DASHBOARD_TOKEN_ENV, None)
        values.pop(DASHBOARD_OPEN_ENV, None)
        write_dashboard_env(env_path, values)
        restart_dashboard(args.service)
        print("API token removed.")
        return 0
    if args.token_command == "create" and values.get(DASHBOARD_TOKEN_ENV):
        raise ValueError("An API token already exists. Use 'swm dashboard token rotate' to replace it.")
    token = secrets.token_urlsafe(32)
    values[DASHBOARD_TOKEN_ENV] = token
    values.pop(DASHBOARD_OPEN_ENV, None)
    values.setdefault(DASHBOARD_LISTEN_ENV, DEFAULT_DASHBOARD_LISTEN)
    write_dashboard_env(env_path, values)
    restart_dashboard(args.service)
    verb = "rotated" if args.token_command == "rotate" else "created"
    print(f"API token {verb}: {token}")
    print("Save this token now. It cannot be displayed again.")
    return 0


def dashboard_password_command(args: argparse.Namespace) -> int:
    ensure_dynamic_dashboard_service(Path(args.service_file))
    env_path = Path(args.env_file)
    values = parse_dashboard_env(env_path)
    if args.password_stdin:
        password = read_secret_from_stdin("Dashboard password")
    else:
        if not sys.stdin.isatty():
            raise ValueError("An interactive terminal is required; use --password-stdin")
        password = getpass.getpass("New dashboard password (hidden): ")
        confirmation = getpass.getpass("Repeat dashboard password: ")
        if password != confirmation:
            raise ValueError("Passwords did not match")
        if not password:
            raise ValueError("Dashboard password cannot be empty")
    if len(password) < 8:
        raise ValueError("Dashboard password must be at least 8 characters")
    values[DASHBOARD_USER_ENV] = args.user
    values[DASHBOARD_PASSWORD_ENV] = hash_dashboard_password(password, Path(args.dashboard_binary))
    values.pop(DASHBOARD_OPEN_ENV, None)
    values.setdefault(DASHBOARD_LISTEN_ENV, DEFAULT_DASHBOARD_LISTEN)
    write_dashboard_env(env_path, values)
    restart_dashboard(args.service)
    print(f"Dashboard login updated for user {args.user!r}.")
    return 0


def print_command_help(parser: argparse.ArgumentParser, path: list[str]) -> int:
    current = parser
    for part in path:
        subparser_action = next(
            (action for action in current._actions if isinstance(action, argparse._SubParsersAction)),
            None,
        )
        if subparser_action is None or part not in subparser_action.choices:
            location = " ".join(path[: path.index(part)]) or "swm"
            choices = sorted(set(subparser_action.choices)) if subparser_action else []
            suffix = f" Available commands: {', '.join(choices)}" if choices else ""
            raise ValueError(f"Unknown help topic {part!r} after {location}.{suffix}")
        current = subparser_action.choices[part]
    current.print_help()
    return 0


def _print_payload(payload: dict[str, Any]) -> int:
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def profile_list_command(args: argparse.Namespace) -> int:
    config_path = Path(args.config)
    status_path = Path(args.status_file)
    payload = profile_summary(
        load_config(config_path),
        path=str(config_path),
        status=load_status(status_path),
    )
    return _print_payload(payload)


def profile_export_command(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config))
    config["interface"] = ""
    payload = config if args.include_secrets else redacted_config(config)
    return _print_payload(payload)


def profile_validate_command(args: argparse.Namespace) -> int:
    bundle_path = Path(args.file)
    payload = json.loads(bundle_path.read_text(encoding="utf-8"))
    result = validate_bundle(payload)
    _print_payload(result)
    return 0 if result["valid"] else 1


def profile_diff_command(args: argparse.Namespace) -> int:
    local_config = load_config(Path(args.config))
    baseline_config = load_config(Path(args.baseline), for_comparison=True)
    return _print_payload(profile_diff(local_config, baseline_config, mode=args.mode))


def profile_import_command(args: argparse.Namespace) -> int:
    if not args.dry_run:
        raise ValueError("profile import requires --dry-run; use profile apply with the confirmation token")
    local_config = load_config(Path(args.config))
    baseline_config = load_config(Path(args.file))
    plan = dry_run_plan(
        local_config,
        baseline_config,
        mode=args.mode,
        include_candidate=bool(args.output_plan),
    )
    if args.output_plan:
        plan_path = Path(args.output_plan)
        save_plan(plan_path, plan)
        write_audit_entry(
            Path(args.state_dir),
            "profile-import-dry-run",
            {"mode": args.mode, "dry_run_id": plan["dry_run_id"], "plan_path": str(plan_path)},
        )
    return _print_payload(redacted_plan(plan))


def profile_apply_command(args: argparse.Namespace) -> int:
    result = apply_plan_file(Path(args.plan), Path(args.config), confirm=args.confirm)
    write_audit_entry(
        Path(args.state_dir),
        "profile-apply",
        {
            "mode": result["mode"],
            "dry_run_id": result["dry_run_id"],
            "candidate_hash": result["candidate_hash"],
        },
    )
    return _print_payload(result)


def profile_promote_command(args: argparse.Namespace) -> int:
    config = load_config(Path(args.config))
    draft = promote_reference_draft(config, redacted=args.redacted)
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(draft, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        write_audit_entry(
            Path(args.state_dir),
            "profile-promote-reference-draft",
            {"output": str(output_path), "hash": draft["summary"]["hash"]},
        )
    return _print_payload(draft)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="swm",
        description="Smart Wi-Fi Manager",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Get detailed help:
  swm help wifi
  swm help wifi add
  swm help dashboard
  swm help dashboard token""",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    wifi_parser = subparsers.add_parser(
        "wifi",
        help="Add and manage saved Wi-Fi networks",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Common examples:
  sudo swm wifi list
  sudo swm wifi add "Office WiFi"
  sudo swm wifi add "Guest" --open
  sudo swm wifi edit "Office WiFi" --ssid "Office New"
  sudo swm wifi modify "Office New" --priority 120
  sudo swm wifi password "Office New"
  sudo swm wifi disable "Office New"
  sudo swm wifi enable "Office New"
  sudo swm wifi remove "Office New"

Use a profile ID or exact Wi-Fi name wherever PROFILE is requested.
Passwords are requested in a hidden prompt and are never shown by `wifi list`.""",
    )
    wifi_subparsers = wifi_parser.add_subparsers(dest="wifi_command", required=True)

    wifi_list_parser = wifi_subparsers.add_parser("list", help="List saved Wi-Fi networks")
    wifi_list_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    wifi_list_parser.add_argument("--json", action="store_true", help="Print redacted JSON")

    wifi_add_parser = wifi_subparsers.add_parser("add", help="Add a saved Wi-Fi network")
    wifi_add_parser.add_argument("ssid", help="Wi-Fi network name")
    wifi_add_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    wifi_add_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    wifi_add_parser.add_argument("--id")
    wifi_add_parser.add_argument("--priority", type=int, default=100)
    wifi_add_parser.add_argument("--connection-name")
    wifi_add_parser.add_argument("--notes")
    wifi_add_secret_group = wifi_add_parser.add_mutually_exclusive_group()
    wifi_add_secret_group.add_argument("--open", action="store_true", help="The network has no password")
    wifi_add_secret_group.add_argument("--password-file", help="Read the password from this file at runtime")
    wifi_add_secret_group.add_argument("--password-stdin", action="store_true", help="Read the password from stdin")

    wifi_edit_parser = wifi_subparsers.add_parser(
        "edit",
        aliases=["modify"],
        help="Edit or modify a saved Wi-Fi network",
    )
    wifi_edit_parser.add_argument("profile", help="Profile id or SSID")
    wifi_edit_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    wifi_edit_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    wifi_edit_parser.add_argument("--ssid")
    wifi_edit_parser.add_argument("--priority", type=int)
    wifi_edit_parser.add_argument("--connection-name")
    wifi_edit_parser.add_argument("--password-file")
    wifi_edit_parser.add_argument("--notes")
    wifi_edit_parser.add_argument("--clear-password", action="store_true")
    wifi_edit_state_group = wifi_edit_parser.add_mutually_exclusive_group()
    wifi_edit_state_group.add_argument("--enable", dest="disabled", action="store_false")
    wifi_edit_state_group.add_argument("--disable", dest="disabled", action="store_true")
    wifi_edit_parser.set_defaults(disabled=None)

    wifi_password_parser = wifi_subparsers.add_parser("password", help="Change a Wi-Fi password safely")
    wifi_password_parser.add_argument("profile", help="Profile id or SSID")
    wifi_password_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    wifi_password_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    wifi_password_parser.add_argument("--password-stdin", action="store_true", help="Read the password from stdin")

    for command_name in ("enable", "disable"):
        state_parser = wifi_subparsers.add_parser(command_name, help=f"{command_name.title()} a saved Wi-Fi network")
        state_parser.add_argument("profile", help="Profile id or SSID")
        state_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
        state_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))

    wifi_remove_parser = wifi_subparsers.add_parser("remove", help="Remove a saved Wi-Fi network")
    wifi_remove_parser.add_argument("profile", help="Profile id or SSID")
    wifi_remove_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    wifi_remove_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    wifi_remove_parser.add_argument("--yes", action="store_true", help="Skip confirmation")

    config_parser = subparsers.add_parser("config", help="Inspect or edit the raw JSON config")
    config_subparsers = config_parser.add_subparsers(dest="config_command", required=True)
    config_edit_parser = config_subparsers.add_parser("edit", help="Edit raw JSON in your terminal editor")
    config_edit_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    config_edit_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    config_check_parser = config_subparsers.add_parser("check", help="Check that the config is valid")
    config_check_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    config_show_parser = config_subparsers.add_parser("show", help="Show config with passwords hidden")
    config_show_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))

    dashboard_parser = subparsers.add_parser(
        "dashboard",
        help="Control dashboard access and API tokens",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""Most common commands:
  sudo swm dashboard status
  sudo swm dashboard expose          Allow access from your LAN or VPN
  sudo swm dashboard hide            Undo exposure; return to local-only
  sudo swm dashboard password        Set or reset the browser password
  sudo swm dashboard off             Stop the dashboard completely

Easy-to-remember aliases:
  sudo swm dashboard unexpose        Same as `hide`
  sudo swm dashboard reset-password  Same as `password`

The Wi-Fi manager keeps running when the dashboard is hidden or stopped.""",
    )
    dashboard_parser.add_argument("--env-file", default=str(DEFAULT_DASHBOARD_ENV_PATH), help=argparse.SUPPRESS)
    dashboard_parser.add_argument("--service", default=DEFAULT_DASHBOARD_SERVICE, help=argparse.SUPPRESS)
    dashboard_parser.add_argument("--service-file", default=str(DEFAULT_DASHBOARD_SERVICE_PATH), help=argparse.SUPPRESS)
    dashboard_parser.add_argument("--dashboard-binary", default=str(DEFAULT_DASHBOARD_BINARY_PATH), help=argparse.SUPPRESS)
    dashboard_subparsers = dashboard_parser.add_subparsers(dest="dashboard_command", required=True)
    dashboard_subparsers.add_parser("status", help="Show dashboard access status")
    dashboard_subparsers.add_parser("on", help="Start the dashboard for this computer only")
    dashboard_subparsers.add_parser("local", help="Allow dashboard access from this computer only")
    dashboard_subparsers.add_parser(
        "hide",
        aliases=["unexpose"],
        help="Undo LAN/VPN exposure and return to local-only access",
    )
    dashboard_subparsers.add_parser("off", help="Stop and disable the dashboard")
    dashboard_expose_parser = dashboard_subparsers.add_parser("expose", help="Expose the dashboard to your LAN or VPN")
    dashboard_expose_parser.add_argument("--listen", default=DEFAULT_DASHBOARD_REMOTE_LISTEN)

    dashboard_token_parser = dashboard_subparsers.add_parser("token", help="Manage the machine API token")
    dashboard_token_subparsers = dashboard_token_parser.add_subparsers(dest="token_command", required=True)
    dashboard_token_subparsers.add_parser("create", help="Create and show a new token")
    dashboard_token_subparsers.add_parser("rotate", help="Replace and show the token")
    dashboard_token_subparsers.add_parser("status", help="Check whether a token exists")
    dashboard_token_subparsers.add_parser("remove", help="Remove the token")

    dashboard_password_parser = dashboard_subparsers.add_parser(
        "password",
        aliases=["reset-password"],
        help="Set or reset the browser login password",
    )
    dashboard_password_parser.add_argument("--user", default="admin")
    dashboard_password_parser.add_argument("--password-stdin", action="store_true", help="Read the password from stdin")

    help_parser = subparsers.add_parser("help", help="Show help for any command")
    help_parser.add_argument("path", nargs="*", metavar="COMMAND", help="Command path, for example: wifi add")

    run_parser = subparsers.add_parser("run", help="Internal: run the Wi-Fi manager service")
    run_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    run_parser.add_argument("--status-file", default=str(DEFAULT_STATUS_PATH))
    run_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    run_parser.add_argument("--log-file", default=str(DEFAULT_LOG_PATH))
    run_parser.add_argument("--once", action="store_true")
    run_parser.add_argument("--verbose", action="store_true")

    validate_parser = subparsers.add_parser("validate-config", help="Advanced: validate a config file")
    validate_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))

    print_parser = subparsers.add_parser("print-config", help="Advanced: print a config file")
    print_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    print_parser.add_argument("--redacted", action="store_true")

    profile_parser = subparsers.add_parser("profile", help="Advanced fleet profile commands")
    profile_subparsers = profile_parser.add_subparsers(dest="profile_command", required=True)

    profile_list_parser = profile_subparsers.add_parser("list", help="List redacted profile summary")
    profile_list_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    profile_list_parser.add_argument("--status-file", default=str(DEFAULT_STATUS_PATH))

    profile_export_parser = profile_subparsers.add_parser("export", help="Export profile bundle")
    profile_export_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    profile_export_parser.add_argument("--redacted", action="store_true", help="Deprecated; profile export is redacted by default")
    profile_export_parser.add_argument("--include-secrets", action="store_true", help="Include raw secrets for local private backup only")

    profile_validate_parser = profile_subparsers.add_parser("validate", help="Validate profile bundle")
    profile_validate_parser.add_argument("--file", required=True)

    profile_diff_parser = profile_subparsers.add_parser("diff", help="Diff baseline against local profile")
    profile_diff_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    profile_diff_parser.add_argument("--baseline", required=True)
    profile_diff_parser.add_argument("--mode", default="fleet-merge")

    profile_import_parser = profile_subparsers.add_parser("import", help="Dry-run a profile import")
    profile_import_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    profile_import_parser.add_argument("--file", required=True)
    profile_import_parser.add_argument("--mode", default="fleet-merge")
    profile_import_parser.add_argument("--dry-run", action="store_true")
    profile_import_parser.add_argument("--output-plan", default=str(DEFAULT_PROFILE_PLAN_PATH))
    profile_import_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))

    profile_apply_parser = profile_subparsers.add_parser("apply", help="Apply a confirmed dry-run plan")
    profile_apply_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    profile_apply_parser.add_argument("--plan", required=True)
    profile_apply_parser.add_argument("--confirm", required=True)
    profile_apply_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))

    profile_promote_parser = profile_subparsers.add_parser("promote", help="Promote local profile as reference draft")
    profile_promote_parser.add_argument("--config", default=str(DEFAULT_CONFIG_PATH))
    profile_promote_parser.add_argument("--redacted", action="store_true", default=True)
    profile_promote_parser.add_argument("--output")
    profile_promote_parser.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))

    version_parser = subparsers.add_parser("version", help="Print version")
    version_parser.set_defaults(version=True)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "version":
        print(f"smart-wifi-manager {VERSION}")
        return 0

    if args.command == "help":
        return print_command_help(parser, args.path)

    config_path = Path(getattr(args, "config", DEFAULT_CONFIG_PATH))

    if args.command == "validate-config":
        load_config(config_path)
        print(f"Config valid: {config_path}")
        return 0

    if args.command == "print-config":
        return print_json(config_path, redacted=bool(args.redacted))

    if args.command == "wifi":
        if args.wifi_command == "list":
            return wifi_list_command(args)
        if args.wifi_command == "add":
            return wifi_add_command(args)
        if args.wifi_command in {"edit", "modify"}:
            return wifi_edit_command(args)
        if args.wifi_command == "password":
            return wifi_password_command(args)
        if args.wifi_command == "enable":
            return wifi_state_command(args, disabled=False)
        if args.wifi_command == "disable":
            return wifi_state_command(args, disabled=True)
        if args.wifi_command == "remove":
            return wifi_remove_command(args)

    if args.command == "config":
        if args.config_command == "edit":
            return config_edit_command(args)
        if args.config_command == "check":
            load_config(config_path)
            print(f"Config is valid: {config_path}")
            return 0
        if args.config_command == "show":
            return print_json(config_path, redacted=True)

    if args.command == "dashboard":
        if args.dashboard_command == "status":
            return dashboard_status_command(args)
        if args.dashboard_command in {"on", "local", "hide", "unexpose"}:
            return dashboard_listen_command(args, DEFAULT_DASHBOARD_LISTEN)
        if args.dashboard_command == "expose":
            return dashboard_listen_command(args, args.listen)
        if args.dashboard_command == "off":
            return dashboard_off_command(args)
        if args.dashboard_command == "token":
            return dashboard_token_command(args)
        if args.dashboard_command in {"password", "reset-password"}:
            return dashboard_password_command(args)

    if args.command == "profile":
        if args.profile_command == "list":
            return profile_list_command(args)
        if args.profile_command == "export":
            return profile_export_command(args)
        if args.profile_command == "validate":
            return profile_validate_command(args)
        if args.profile_command == "diff":
            return profile_diff_command(args)
        if args.profile_command == "import":
            return profile_import_command(args)
        if args.profile_command == "apply":
            return profile_apply_command(args)
        if args.profile_command == "promote":
            return profile_promote_command(args)

    if args.command == "run":
        return service_loop(
            config_path=config_path,
            status_path=Path(args.status_file),
            state_dir=Path(args.state_dir),
            log_path=Path(args.log_file),
            once=bool(args.once),
            verbose=bool(args.verbose),
        )

    parser.print_help()
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (FileNotFoundError, json.JSONDecodeError, PermissionError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
