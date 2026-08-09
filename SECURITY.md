# Security Policy

Smart Wi-Fi Manager is intended to run on trusted companion-computer networks.
The dashboard binds to `127.0.0.1:9080` by default. Expose it to a LAN/VPN only
when the surrounding network is trusted.

## Current Posture

- Wi-Fi passwords must not be committed to public repositories.
- Dashboard access should be limited by loopback, VPN, firewall, SSH tunnel, or
  dashboard browser auth.
- Remote browser access uses HTTP Basic Auth when
  `SMART_WIFI_MANAGER_DASHBOARD_USER` and
  `SMART_WIFI_MANAGER_DASHBOARD_PASSWORD_BCRYPT` are configured. The installer
  stores only the bcrypt password hash in `/etc/smart-wifi-manager/dashboard.env`.
- Browser-authenticated mutating requests must come from the dashboard JavaScript
  and include `X-Sidecar-CSRF`; bearer-token machine clients are exempt.
- Remote machine mutations use `SMART_WIFI_MANAGER_API_TOKEN` with
  `Authorization: Bearer ...` or `X-SWM-Profile-Token`.
- `SMART_WIFI_MANAGER_ALLOW_UNAUTHENTICATED_MUTATIONS=true` is an explicit
  open-lab override and is ignored when dashboard auth or an API token is also
  configured.
- Logs and APIs should expose password state such as `stored` or `missing`, not
  raw passwords.

## Credential Operations

- Set or rotate the browser password with `sudo swm dashboard password --user
  USER`.
- Create, inspect, rotate, or remove the machine API token with `sudo swm
  dashboard token create|status|rotate|remove`. Only one token is active at a
  time.
- Stop remote exposure quickly with `sudo swm dashboard hide`, or stop the
  dashboard with `sudo swm dashboard off`.
- Headless installs should use `--dashboard-auth-password-file PATH` with a
  root-readable file or `--dashboard-auth-password-stdin`, not a command-line
  password. `--dashboard-auth-password PASSWORD` is available only as a
  non-recommended lab/automation escape hatch.
- If an operator is locked out, SSH to the node and run `sudo swm dashboard
  password --user USER`.
- Store API tokens in a password manager or orchestrator secret store, not in
  git.

## Deferred Hardening

Future work should add:

- CIDR allowlists for GCS, NetBird, admin LAN, and field laptop subnets
- Caddy/reverse-proxy guidance for serving Smart Wi-Fi Manager beside MDS

Report security issues privately to `p30planets@gmail.com`.
