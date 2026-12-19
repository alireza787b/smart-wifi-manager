"""NetworkManager radio inventory and selection. No connection or route changes."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path


def _query(run, command):
    try:
        code, stdout, _ = run(command)
        return stdout if code == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def ipv4_default(run) -> str:
    """Only an unambiguous main-table IPv4 default, never a station route claim."""
    try:
        rows = json.loads(_query(run, ["ip", "-j", "-4", "route", "show", "default"]))
        best = min(int(row.get("metric", 0)) for row in rows)
        names = {row.get("dev", "") for row in rows if int(row.get("metric", 0)) == best}
        return names.pop() if len(names) == 1 else ""
    except (AttributeError, ValueError, TypeError):
        return ""


def _wireless_info(name, run):
    path = _query(run, ["nmcli", "-g", "GENERAL.DBUS-PATH", "device", "show", name])
    if not path.startswith("/org/freedesktop/NetworkManager/Devices/"):
        return "", None
    response = _query(run, [
        "busctl", "--json=short", "get-property", "org.freedesktop.NetworkManager", path,
        "org.freedesktop.NetworkManager.Device.Wireless", "PermHwAddress", "Mode",
    ])
    try:
        address, mode = (json.loads(row)["data"] for row in response.splitlines())
    except (ValueError, KeyError, TypeError):
        return "", None
    address = str(address).upper()
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", address) or (
        int(address[:2], 16) & 1 or address == "00:00:00:00:00:00"
    ):
        return "", mode
    return "mac:" + address, mode


def inventory(run) -> list[dict]:
    rows = _query(run, ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE,CONNECTION", "device", "status"])
    devices = []
    for row in rows.splitlines():
        fields = row.split(":", 3)
        if len(fields) < 3 or fields[1] != "wifi":
            continue
        name, _, state = fields[:3]
        selector, mode = _wireless_info(name, run)
        parts = (Path("/sys/class/net") / name / "device").resolve().parts
        devices.append({
            "name": name, "state": state, "selector": selector,
            "usb": any(re.fullmatch(r"usb[0-9]+", part) for part in parts),
            "eligible": state in {"connected", "disconnected"} and mode not in {1, 3, 4},
        })
    # Ambiguous identifiers must never select a specific physical card.
    keys = [d["selector"] for d in devices]
    for device in devices:
        if keys.count(device["selector"]) > 1:
            device["selector"] = ""
    return devices


def select(devices, requested, default, previous, avoid, known):
    """Use scan visibility only for idle cards. Never rank cards by signal."""
    eligible = [d for d in devices if d["eligible"]]
    if requested and not requested.startswith("mac:"):
        return next((d for d in eligible if d["name"] == requested), None)
    if len(eligible) > 1:
        eligible = [d for d in eligible if d["name"] != avoid]
    eligible.sort(key=lambda d: (d["name"] != previous, d["name"]))
    connected = [d for d in eligible if d["state"] == "connected"]
    preferred = next((d for d in eligible if requested and d["selector"] == requested), None)
    if preferred and (preferred in connected or known(preferred["name"])):
        return preferred
    if connected:
        return next((d for d in connected if d["name"] == default), connected[0])
    if len(eligible) > 1:
        for device in eligible:
            if device != preferred and known(device["name"]):
                return device
    return preferred or (eligible[0] if eligible else None)
