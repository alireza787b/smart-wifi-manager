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

The installer downloads the dashboard binary for the board when available. If
that download is unavailable, it can build the dashboard when Go is installed.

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

## Updating

```bash
cd /opt/smart-wifi-manager
git pull --ff-only
sudo ./install.sh
```

The installer keeps the existing Wi-Fi config and dashboard credentials unless
you explicitly replace them.
