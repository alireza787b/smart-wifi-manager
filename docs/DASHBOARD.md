# Dashboard Guide

The dashboard shows the current connection, nearby Wi-Fi networks, and saved
networks. It uses the same config as the terminal commands.

The connection's signal is a dash when Wi-Fi is disconnected. **Unknown**
means the dashboard has no signal reading. A reported 0% remains visible.

## Open the dashboard locally

The default address is:

```text
http://127.0.0.1:9080
```

Start it or check it:

```bash
sudo swm dashboard on
sudo swm dashboard status
```

Dashboard-only installation also prepares its config and runtime directories,
including on a fresh machine. It does not install or start the Wi-Fi manager.

If installation reports **Dashboard update incomplete**, the previous dashboard may still be serving.
From the same release checkout, retry the dashboard install with the same version and access options:

```bash
sudo ./install.sh --install-dashboard-only --dashboard-version YOUR_RELEASE_TAG
```

## Allow access from your LAN or VPN

```bash
sudo swm dashboard expose
```

Then open `http://DEVICE_IP:9080` from another computer. If no browser login
exists, the command creates one and prints the password once.

## Undo dashboard exposure

Return to local-only access at any time:

```bash
sudo swm dashboard hide
```

You may also use the easy-to-remember alias:

```bash
sudo swm dashboard unexpose
```

Both commands immediately stop LAN/VPN access and keep the dashboard available
only at `http://127.0.0.1:9080`.

Stop the dashboard completely:

```bash
sudo swm dashboard off
```

The Wi-Fi manager continues running when the dashboard is off.

To use another port:

```bash
sudo swm dashboard expose --listen 0.0.0.0:9090
```

If UFW is active, allow the selected port yourself:

```bash
sudo ufw allow 9080/tcp
```

Do not expose the dashboard directly to the public internet. Use a trusted LAN
or VPN and a firewall.

## Reset the browser password

Set or reset the browser password safely:

```bash
sudo swm dashboard password --user admin
```

The alias below does the same thing:

```bash
sudo swm dashboard reset-password --user admin
```

Type the new password twice when asked. It is hidden while you type. Only its bcrypt hash is stored in
`/etc/smart-wifi-manager/dashboard.env`.

Browser login and API tokens are different:

- Browser login is for people opening the dashboard.
- An API token is for scripts and fleet tools.

## API token commands

```bash
sudo swm dashboard token create
sudo swm dashboard token status
sudo swm dashboard token rotate
sudo swm dashboard token remove
```

`create` and `rotate` print the token once. Store it in a password manager or a
secret store. The token cannot be recovered later; rotate it if it is lost.
Only one API token is active at a time.

Use a token without placing it directly in shell history:

```bash
read -rsp "API token: " SWM_API_TOKEN; echo
curl -H "Authorization: Bearer $SWM_API_TOKEN" \
  http://DEVICE_IP:9080/api/v1/profiles/summary
unset SWM_API_TOKEN
```

## Add a Wi-Fi network

From a scan:

1. Select **Scan for Wi-Fi**.
2. Select **Add** beside the network.
3. Enter the password.
4. Select **Save and scan**.

If the network is not visible, select **Add a network manually** and type its
exact name.

## Change or remove a saved network

Each saved network has these actions:

- **Edit** changes its name, password, priority, or enabled state.
- **Use first** gives it the highest priority and starts a scan.
- **More** contains small priority changes and **Remove**.

Disabling is safer than removing when you might need the network again. Be
careful when changing the Wi-Fi connection currently used for remote access.

## Advanced settings

The normal screen keeps only common actions visible. Open **Advanced settings
and tools** for:

- manager mode, scan timing, preferred adapter, and switching policy;
- system paths and runtime information;
- config import/export;
- recent logs.

An exported config hides passwords by default. When you compare a saved network with a public CLI export using `swm profile diff`, the result compares the network settings and the reported password storage method. Matching storage methods cannot confirm that two passwords are identical.

## Use a second adapter

Leave **Preferred adapter** on **Auto** for normal use. To prefer a USB radio,
plug it in, open **Advanced settings and tools**, choose its USB entry and
save. The preference stays on this board. A missing or unusable preferred
radio allows a working alternative, shown as **fallback**. Reconnecting the
preferred radio makes it eligible again. A disabled entry has no unique
permanent address or is currently unavailable.

**Managed adapter** identifies the radio being monitored or configured.
**IPv4 default route** shows the best unambiguous default route in the main table.
It can show Ethernet or another radio. A VPN or more specific route can take
traffic elsewhere. Check the actual station path before relying on it.

Profile exports and imports, including replacement, keep adapter selection
local. See [board setup](BOARD_SETUP.md#multiple-wi-fi-adapters) for routing,
compatibility and recovery.

## API endpoints

Common endpoints:

| Endpoint | Method | Purpose |
|---|---:|---|
| `/api/meta` | GET | Version and paths |
| `/api/status` | GET | Current manager status |
| `/api/config` | GET | Local config with passwords hidden and an edit `ETag` |
| `/api/config` | PUT | Save local config. Send `If-Match` with the last edit `ETag` to reject a stale save. |
| `/api/actions/scan` | POST | Start a scan |
| `/api/logs` | GET | Recent logs |
| `/api/v1/profiles/summary` | GET | Safe profile summary |
| `/api/v1/profiles/export` | GET | Safe profile export |
| `/api/v1/profiles/import` | POST | Review a profile with `dry_run=true` |
| `/api/v1/profiles/guarded-apply` | POST | Apply a reviewed profile with connection recovery |

Remote API changes require `Authorization: Bearer TOKEN`. Remote browser
changes use browser login and the dashboard's built-in request protection.

The complete fleet profile API remains available under `/api/v1/profiles/*`.
Use `swm profile --help` and the [CLI reference](CLI-REFERENCE.md) for advanced
fleet workflows.


### Guarded fleet changes (2.3.0)

The local companion supplies its installed station host/port to
`guarded-apply`; remote clients cannot select that management endpoint.
A review expires after five minutes, binds to the exact saved config and is
consumed once. Changed settings require a new review. The dashboard delegates
the write to the running Wi-Fi manager over its local control socket.

For a live connection change, the manager creates a NetworkManager checkpoint,
tries the candidate, and verifies both Wi-Fi association and TCP reachability to
the station before committing. A failed trial restores the previous config and
connection. The operation continues if the HTTP caller disconnects.
`applied=true` confirms the change; `outcome=rolled_back` confirms recovery;
`outcome=unknown` requires checking the current connection before a new review.
Do not automatically resubmit an unconfirmed apply.

The installer uses the checkout’s `VERSION` to select the matching dashboard
release. Its local source build uses the same version. **Refresh** the
dashboard and review your changes again if another edit saved newer settings.
