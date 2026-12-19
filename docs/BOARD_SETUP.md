# New Board Setup

This is the shortest safe setup for a new Ubuntu or Raspberry Pi board.

## 1. Install requirements

```bash
sudo apt update
sudo apt install -y network-manager python3 curl
```

## 2. Install Smart Wi-Fi Manager

```bash
sudo mkdir -p /opt/smart-wifi-manager
sudo chown "$USER":"$USER" /opt/smart-wifi-manager
git clone https://github.com/alireza787b/smart-wifi-manager.git /opt/smart-wifi-manager
cd /opt/smart-wifi-manager
sudo ./install.sh
```

The installer downloads the dashboard binary for the checkout’s release and
the board’s architecture. If that asset is unavailable or reports a different
version, the installer can build the dashboard when Go is installed.

## 3. Add Wi-Fi

```bash
sudo swm wifi add "YOUR_WIFI_NAME"
sudo swm wifi list
```

Enter the password when asked. Do not put a Wi-Fi password directly on the
command line.

## 4. Choose dashboard access

Keep it local:

```bash
sudo swm dashboard on
```

Or allow access through a trusted LAN/VPN:

```bash
sudo swm dashboard expose
```

The first exposure prints a generated browser password once. Save it. If UFW
is active, also run:

```bash
sudo ufw allow 9080/tcp
```

Check everything:

```bash
sudo swm dashboard status
sudo systemctl status smart-wifi-manager --no-pager
```

## 5. Create an API token only if needed

Browser users do not need an API token. Create one only for a script or fleet
tool:

```bash
sudo swm dashboard token create
```

Store the printed token in your secret store. Rotate it with
`sudo swm dashboard token rotate` if it is lost or exposed.

## Multiple Wi-Fi adapters

Installation needs no adapter selection. Use the dashboard’s
[Preferred adapter](DASHBOARD.md#use-a-second-adapter) to opt in on this board.

Wi-Fi discovery uses NetworkManager’s `nmcli`. The optional hardware selector
reads the permanent address over system D-Bus using `busctl` (systemd), and
route status uses `ip` (iproute2). If the permanent address is unavailable,
Auto and existing fixed interface names remain available. When `ip` cannot
report the default route, the dashboard displays **Unknown**.

Release checks parsed a generated Wi-Fi profile with `nmcli --offline` 1.46.0
and exercised valid and missing permanent-address properties with `busctl`
255 on a private test bus. Check the actual board’s driver and adapter on the
ground before rollout.

- The empty `interface` setting means Auto. It favors a connected Wi-Fi radio
  on the IPv4 default route, then a still-connected selection. With idle radios,
  a visible enabled network takes priority. Adapter listing order and signal
  fluctuations do not trigger radio swaps.
- A dashboard preference stores `mac:` plus NetworkManager’s
  [permanent hardware address](https://networkmanager.pages.freedesktop.org/NetworkManager/NetworkManager/gdbus-org.freedesktop.NetworkManager.Device.Wireless.html).
  Missing, duplicate or unreported addresses cannot identify a preferred card.
  A legacy interface name remains a fixed selection. Choose Auto to clear it.
  The local helper also accepts `--interface auto`.
- In Manage mode, if the preferred radio is absent, unavailable, unable to
  see an enabled network while idle, or fails activation, the manager
  can use a connected backup or try another radio with a known network.
  After an activation failure it waits for the configured cooldown before
  retrying the preferred card when an alternative exists. Removal does not
  impose the previous card’s cooldown on the backup. Observe and Disabled
  never activate a connection.
- With multiple radios or a hardware preference, a supplied WPA-PSK or an
  explicitly allowed open network uses an in-memory NetworkManager profile
  matched to the physical radio. It uses automatic addressing. The manager
  activates it explicitly, so an old profile cannot autoconnect itself after
  a network is disabled. Pre-provision custom addressing or enterprise
  authentication locally and use a unique connection name without a supplied
  password. A profile active on another device cannot be borrowed. Each radio
  needs compatible credentials and addressing for fallback.
- Only a manager-created preferred activation sets IPv4 and IPv6 route
  metrics to 550. This favors it over [typical Wi-Fi defaults of 600](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/9/html/configuring_and_managing_networking/managing-the-default-gateway-setting_configuring-and-managing-networking)
  for comparable routes. Existing associations stay up with their current
  metrics until reactivation. Check Ethernet, custom metrics, VPN routes and
  the station path separately. An associated radio with a broken upstream
  path can still retain its route. Existing sessions can break during failover.

Merge, replacement, fleet-strict, fleet-merge and profile exports leave a
board’s adapter preference out of shared policy. For a private same-board
backup, protect the original config file including its credentials. A
guarded SSID update uses one NetworkManager device checkpoint. If the
candidate would change the managed radio, review it locally. A successful
station probe verifies station reachability over an available path.

Before remote use, test with local recovery access. Check `nmcli device status`,
`ip -4 route show default` and `ip route get STATION_IP` before and after a
cold boot, USB removal and reinsertion. Confirm the application reconnects
in both directions.

## Updating

```bash
cd /opt/smart-wifi-manager
git pull --ff-only
sudo ./install.sh
```

The installer keeps the existing Wi-Fi config and dashboard credentials unless
you explicitly replace them.
