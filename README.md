# Smart Wi-Fi Manager

**Field-ready Wi-Fi profile management for Linux drones, robots, and companion computers.**

![Smart Wi-Fi Manager logo](assets/brand/smart-wifi-logo.svg)

[![License](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-2.1.14-blue.svg)](VERSION)
[![Linux](https://img.shields.io/badge/Linux-NetworkManager-36D399.svg)](https://networkmanager.dev/)
[![Dashboard](https://img.shields.io/badge/dashboard-9080-20D6FF.svg)](docs/DASHBOARD.md)

Smart Wi-Fi Manager keeps a Linux companion computer connected to the best
available known Wi-Fi profile using NetworkManager (`nmcli`). It is designed for
field robots and PX4/MAVLink companion computers where network priority,
fallback, and operator recovery must be explicit.

It is built as a standalone product:

- generic Linux companion-computer utility
- structured JSON config
- optional lightweight web dashboard on port `9080`
- install/configure scripts for operators
- file-based status and control surfaces for AI agents and automation
- release-built dashboard binaries with local source-build fallback

This repo is intentionally **not MDS-specific**. MDS can integrate it as an
optional connectivity backend, but the tool stands on its own for Raspberry Pi,
Ubuntu, and other NetworkManager-based Linux systems.

## Ecosystem Fit

| Tool | Role |
|------|------|
| **Smart Wi-Fi Manager** | Wi-Fi scanning, known-profile priority, dashboard/CLI repair |
| **[MDS](https://github.com/alireza787b/mavsdk_drone_show)** | fleet operations, SITL, real drone dashboard, sidecar profile status |
| **[MAVLink Anywhere](https://github.com/alireza787b/mavlink-anywhere)** | MAVLink telemetry routing over Wi-Fi/LTE/VPN/serial |

## Dashboard Preview

![Smart Wi-Fi Manager dashboard](docs/images/dashboard-overview.png)

The preview uses synthetic SSIDs and status data. Do not publish screenshots
from a customer fleet unless SSIDs, hostnames, addresses, and logs are
sanitized.

## What It Does

- watches Wi-Fi availability through NetworkManager
- tracks the current connection and visible candidate networks
- chooses the best known profile using priority + signal policy
- repairs stale secured NetworkManager profiles before connecting
- switches only when policy says it should
- writes live status to a predictable JSON file
- exposes config/status/logs through a local dashboard/API

## Runtime Model

Canonical files:

- config: `/etc/smart-wifi-manager/config.json`
- status: `/run/smart-wifi-manager/status.json`
- state/control: `/var/lib/smart-wifi-manager`
- logs: `/var/log/smart-wifi-manager/smart-wifi-manager.log`

Modes:

- `manage`: scan and switch
- `observe`: scan/report only, no switching
- `disabled`: stay installed but inactive

## Quick Start

### 1. Clone

```bash
git clone https://github.com/alireza787b/smart-wifi-manager.git
cd smart-wifi-manager
```

### 2. Install

```bash
sudo ./install.sh
```

This installs:

- `smart-wifi-manager.service`
- default config at `/etc/smart-wifi-manager/config.json`
- optional dashboard service on `127.0.0.1:9080`

Dashboard install behavior:

- first tries the published dashboard release asset for the current CPU arch
- falls back to local Go source build if a release asset is unavailable
- can skip the dashboard entirely for minimal installs

Skip the dashboard if you only want the core service:

```bash
sudo ./install.sh --skip-dashboard
```

Expose the dashboard on the LAN or VPN only if you actually want remote access:

```bash
sudo ./install.sh --dashboard-listen 0.0.0.0:9080
```

When the dashboard is exposed on a non-loopback address and no dashboard auth is
already configured, the installer generates browser login credentials, stores
only a bcrypt password hash in `/etc/smart-wifi-manager/dashboard.env`, and
prints the generated password once. The default generated username is `admin`.

You can provide a specific operator password through a root-readable file:

```bash
sudo ./install.sh \
  --dashboard-listen 0.0.0.0:9080 \
  --dashboard-auth-user operator \
  --dashboard-auth-password-file /root/swm-dashboard-password
```

For interactive setup or password rotation, use `--dashboard-auth-prompt`
instead of putting a password on the command line. For MDS/Fleet Ops or other
machine clients, also configure a bearer token with
`--dashboard-generate-api-token` or `--dashboard-api-token-file`.

For headless automation, use `--dashboard-auth-password-stdin` or
`--dashboard-auth-password-file`. `--dashboard-auth-password PASSWORD` exists
for constrained lab automation, but it is not recommended because shell history
and process listings can expose it.

If UFW is active, add `--dashboard-ufw-rule` to allow TCP `9080`
automatically when the dashboard listens on a non-loopback address.

An unauthenticated remote dashboard is still available for isolated lab demos:
use `--dashboard-open-lab-mode`. Do not use that mode on a shared LAN, VPN, or
field network.

Do not expose the dashboard to a public network without VPN, firewall, reverse
proxy, and dashboard browser auth.

### 3. Configure

```bash
sudo ./configure_smart_wifi_manager.sh
```

Or headless:

```bash
sudo ./configure_smart_wifi_manager.sh --headless \
  --mode manage \
  --scan-interval 10 \
  --signal-threshold 20 \
  --cooldown 60
```

Import a prepared config bundle:

```bash
sudo ./configure_smart_wifi_manager.sh --headless \
  --import ./my-wifi-config.json \
  --import-mode replace
```

### 4. Verify

```bash
sudo systemctl status smart-wifi-manager.service
cat /run/smart-wifi-manager/status.json
```

If dashboard is installed:

```text
http://127.0.0.1:9080
```

## Config Model

The canonical config is structured JSON. Example:

```json
{
  "version": 1,
  "mode": "manage",
  "interface": "",
  "scan_interval_sec": 10,
  "signal_switch_threshold": 20,
  "connect_timeout_sec": 10,
  "cooldown_sec": 60,
  "allow_open_networks": false,
  "profiles": [
    {
      "id": "home",
      "ssid": "MyHomeNetwork",
      "priority": 100,
      "connection_name": "",
      "password": "",
      "password_file": "/root/.wifi/home.pass",
      "autoconnect": true,
      "disabled": false,
      "notes": "Primary network"
    }
  ]
}
```

### Profile Guidance

Preferred order:

1. use an existing NetworkManager connection name
2. use `password_file`
3. use inline `password` only if you accept that tradeoff

For larger fleets, keep policy in version control and keep secrets out of git by
default.

## Fleet And Profile Bundle Workflow

This tool is intentionally local-first:

- it manages one host
- it reads one canonical config file
- it can import, merge, replace, and export profile bundles
- it does not update itself or other hosts from the dashboard

It does **not** perform multi-node rollout by itself.

For fleet use, the recommended pattern is:

1. keep the non-secret policy bundle in version control
2. keep secrets in local `password_file` paths where possible
3. use an external orchestrator to distribute and apply the bundle
4. use `merge` for additive rollout and `replace` only when you want
   authoritative replacement

### Fleet Default Versus Node Override

For larger fleets, separate the two:

- fleet default bundle:
  - common SSIDs
  - priority order
  - scan policy
  - observe/manage/disabled mode
- node override:
  - one-off local interface differences
  - site-specific emergency profile
  - local password file path if a node cannot share the normal path layout

If a node needs a local override, keep that explicit. Do not silently let local
drift become the new default bundle.

### Import Mode Guidance

- `merge`
  - add or update profiles/settings without treating the imported file as a
    complete replacement
  - preferred for gradual rollout
- `replace`
  - overwrite the full config with the imported bundle
  - use for authoritative resets, image seeding, or known-clean reprovisioning

### Secrets Guidance

For repeatable fleet operations:

- prefer `password_file`
- keep file paths stable when rotating secrets
- avoid inline `password` for long-lived fleet policy bundles
- if you export a config for version control, review it before committing

## Dashboard and API

The dashboard is a thin local UI over the same config/status files.

Main actions:

- inspect service state
- inspect visible networks
- add/edit/remove profiles
- change priorities with immediate-save `Up`, `Down`, and `Prefer` actions
- change runtime policy separately
- import/merge/replace config bundles
- export redacted config
- trigger an immediate scan
- read recent logs

If you use this tool as part of a larger fleet system, the dashboard is still a
single-host control surface. Fleet-wide rollout should come from your external
orchestrator, not by manually editing every node one by one.

When adding a scanned secured SSID, the dashboard opens a profile dialog with a
password field instead of silently creating an unusable blank profile. Stored
inline passwords remain redacted; leave the password field blank while editing
to keep the existing stored secret.

Known profile cards are intentionally read-only. Use `Edit`, `Prefer`, `Up`,
`Down`, or `Remove` so every profile mutation is explicit, saved immediately,
and less likely to be confused with unsaved form state.

Documentation:

- [Dashboard Guide](docs/DASHBOARD.md)
- [Board Setup And Dashboard Auth](docs/BOARD_SETUP.md)
- [CLI Reference](docs/CLI-REFERENCE.md)
- [Troubleshooting](docs/TROUBLESHOOTING.md)

For field operators, the dashboard guide includes exact steps for adding a new
SSID, changing priority, updating a password, disabling a profile, and removing
a profile safely.

The dashboard can also turn a scanned SSID into a known profile. The manager
will only join known profiles, so this keeps Wi-Fi changes auditable instead of
creating one-off manual connections.

## Operator Notes

- This tool assumes `NetworkManager`/`nmcli`.
- It is valid to run it in `observe` mode for diagnostics only.
- If your deployment does not use Wi-Fi, do not install it.
- Do not assume that changing the Wi-Fi that carries your management channel can
  be rolled out safely in one blind step across a fleet. Stage it.
- Exported bundles are useful as fleet-default policy artifacts, but the
  runtime secrets should still be handled separately.

## Development

### Core Validation

```bash
python3 smart_wifi_manager.py validate-config --config templates/config.json.template
python3 -m pytest tests -q
```

### Dashboard Build

```bash
cd dashboard
go build -o smart-wifi-manager-dashboard ./cmd
```

### Installer Validation

```bash
bash -n install.sh configure_smart_wifi_manager.sh smart-wifi-manager.sh
(cd dashboard && go test ./...)
```

## License

Apache License 2.0
