# Terminal Command Reference

Run these commands after `sudo ./install.sh`. Use `sudo` because the config and
dashboard settings are protected system files.

## Built-in help

```bash
swm help
swm help wifi
swm help wifi add
swm help wifi modify
swm help dashboard token
```

`swm help wifi` includes copy-paste examples for listing, adding, modifying,
changing passwords, enabling, disabling, and removing Wi-Fi networks.

## Wi-Fi networks

List saved networks without showing passwords:

```bash
sudo swm wifi list
```

Add a secured network. The command asks for a hidden password:

```bash
sudo swm wifi add "Office WiFi"
```

Add an open network or use a local password file:

```bash
sudo swm wifi add "Guest" --open
sudo swm wifi add "Field" --password-file /root/.wifi/field.pass
```

Optional add fields:

```text
--id ID
--priority NUMBER
--connection-name NAME
--notes TEXT
--open | --password-file PATH | --password-stdin
```

Edit fields directly:

```bash
sudo swm wifi edit field --ssid "Field WiFi"
sudo swm wifi edit field --priority 150
sudo swm wifi edit field --connection-name "Field connection"
sudo swm wifi edit field --password-file /root/.wifi/field.pass
sudo swm wifi edit field --notes "Primary field network"
sudo swm wifi edit field --clear-password
```

`modify` is an alias for `edit`:

```bash
sudo swm wifi modify field --priority 150
```

Change a password without putting it in command history:

```bash
sudo swm wifi password field
```

Enable, disable, or remove:

```bash
sudo swm wifi enable field
sudo swm wifi disable field
sudo swm wifi remove field
```

`wifi remove` asks for confirmation. Scripts may use `--yes`.

Every Wi-Fi change is validated, saved atomically, and reloaded by the running
manager. Profile IDs are created automatically from the SSID.

## Raw config

```bash
sudo swm config edit
sudo swm config check
sudo swm config show
```

`config edit` opens a temporary JSON copy in `$EDITOR`, validates it, and saves
only a valid config. `config show` always hides passwords.

Canonical config path:

```text
/etc/smart-wifi-manager/config.json
```

## Dashboard

```bash
sudo swm dashboard status
sudo swm dashboard on
sudo swm dashboard expose
sudo swm dashboard expose --listen 0.0.0.0:9090
sudo swm dashboard hide              # undo exposure
sudo swm dashboard unexpose          # alias for hide
sudo swm dashboard off
```

- `on`, `local`, and `hide` bind the dashboard to `127.0.0.1:9080`.
- `expose` binds to `0.0.0.0:9080` unless `--listen` is supplied.
- `off` stops the dashboard and disables it at boot. It does not stop Wi-Fi
  management.

Browser password:

```bash
sudo swm dashboard password --user admin
sudo swm dashboard reset-password --user admin
```

Machine API token:

```bash
sudo swm dashboard token create
sudo swm dashboard token status
sudo swm dashboard token rotate
sudo swm dashboard token remove
```

## Installer

Normal install:

```bash
sudo ./install.sh
```

Useful installer options:

```text
--skip-dashboard
--dashboard-listen ADDRESS
--dashboard-auth-user USER
--dashboard-auth-prompt
--dashboard-auth-password-file PATH
--dashboard-generate-api-token
--dashboard-api-token-file PATH
--dashboard-ufw-rule
--install-dashboard-only
```

The longer installer authentication options are mainly for unattended imaging
and upgrades. For daily use, prefer the shorter `swm dashboard` commands.

## Core service commands

These advanced commands are normally used by systemd:

```bash
swm run --config /etc/smart-wifi-manager/config.json
swm validate-config --config /etc/smart-wifi-manager/config.json
swm print-config --config /etc/smart-wifi-manager/config.json --redacted
swm version
```

## Fleet profile commands

Fleet operations are separate from normal local Wi-Fi editing:

```bash
sudo swm profile list
sudo swm profile export
sudo swm profile validate --file fleet-wifi.json
sudo swm profile diff --baseline fleet-wifi.json --mode fleet-merge
sudo swm profile import --file fleet-wifi.json --mode fleet-merge --dry-run
```

The installer keeps the saved Wi-Fi configuration readable and writable only by its owner (0600). Installation and settings edits preserve that protection.

A public export can be compared on another installation. The comparison uses the reported password storage method (stored, external file or missing). The export carries no usable password.


An import is always dry-run first. In `fleet-merge`, review the additions,
changes to existing profiles, and local profiles the plan preserves. Apply the
saved plan with the confirmation token printed by the dry run:

```bash
sudo swm profile apply \
  --plan /var/lib/smart-wifi-manager/profile-control/last-plan.json \
  --confirm CONFIRMATION_TOKEN
```

Policy modes are `observe`, `local`, `fleet-merge`, and `fleet-strict`.
`fleet-strict` may prune local profiles and is intended only for controlled
advanced rollouts.
