# Board Setup And Dashboard Auth

This guide is for a new Linux companion computer that should run Smart Wi-Fi
Manager with the optional dashboard.

## Recommended Field Setup

1. Create or verify the operator SSH user and sudo policy.
2. Install NetworkManager, `nmcli`, Python 3, `curl`, and `systemd`.
3. Clone the repo under a persistent path such as `/opt/smart-wifi-manager`.
4. Run the installer with browser auth:

```bash
cd /opt/smart-wifi-manager
sudo git fetch --tags origin
sudo git checkout -f v2.1.14
sudo ./install.sh \
  --dashboard-listen 0.0.0.0:9080 \
  --dashboard-auth-user admin \
  --dashboard-auth-prompt \
  --dashboard-ufw-rule
```

Use a non-default username for shared or production deployments. Supply the
actual password out of band; do not paste it into chat, Git, shell history, or
reports.

For noninteractive automation, prefer stdin or a root-readable file:

```bash
printf '%s' "$SWM_DASHBOARD_PASSWORD" | sudo ./install.sh \
  --dashboard-listen 0.0.0.0:9080 \
  --dashboard-auth-user admin \
  --dashboard-auth-password-stdin \
  --dashboard-ufw-rule
```

`--dashboard-auth-password PASSWORD` also exists for constrained lab automation,
but it can leak through shell history and process listings. Prefer prompt,
stdin, file, or bcrypt hash.

## Firewall

The installer does not change firewall policy unless requested. Add
`--dashboard-ufw-rule` or `--ufw-rule` to allow the dashboard TCP port when UFW
is active and the dashboard listens on a non-loopback address.

Without that flag, use:

```bash
sudo ufw allow 9080/tcp
```

## Release Binaries And Go

Published dashboard binaries are static Go binaries and do not require Go on the
board. Password hashing uses Go's pure-Go bcrypt implementation and does not
require CGO at runtime.

The installer falls back to building from local source only when the release
asset is unavailable or invalid. If you rely on that fallback, install Go in a
persistent path such as `/opt/go` or through the OS package manager. Do not
depend on a toolchain under `/tmp`; many boards mount `/tmp` as tmpfs.

Release maintainers should build assets with:

```bash
./scripts/build_release_assets.sh
```

The build script uses `CGO_ENABLED=0` and smoke-tests password hashing on the
host architecture.

## Verify

```bash
systemctl is-active smart-wifi-manager smart-wifi-manager-dashboard
/opt/smart-wifi-manager/build/smart-wifi-manager-dashboard --version
curl -u admin http://127.0.0.1:9080/api/meta
./scripts/check_dashboard_version.sh
```

Remote mutation from the browser requires dashboard login plus the bundled
CSRF header. Machine clients should use `SMART_WIFI_MANAGER_API_TOKEN`.

## Drift Checks

Run the version check locally, from cron, or from fleet orchestration:

```bash
/opt/smart-wifi-manager/scripts/check_dashboard_version.sh 2.1.14
```

MDS Fleet Ops also reports installed sidecar versions and sidecar profile drift
for enrolled boards.
