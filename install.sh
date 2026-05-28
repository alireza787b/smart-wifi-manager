#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="$SCRIPT_DIR"
CONFIG_PATH="/etc/smart-wifi-manager/config.json"
STATUS_PATH="/run/smart-wifi-manager/status.json"
STATE_DIR="/var/lib/smart-wifi-manager"
LOG_PATH="/var/log/smart-wifi-manager/smart-wifi-manager.log"
DASHBOARD_LISTEN="127.0.0.1:9080"
DASHBOARD_VERSION="latest"
SKIP_DASHBOARD=false
INSTALL_DASHBOARD_ONLY=false
DASHBOARD_BINARY_PATH="$INSTALL_DIR/build/smart-wifi-manager-dashboard"
DASHBOARD_SERVICE_FILE="/etc/systemd/system/smart-wifi-manager-dashboard.service"
DASHBOARD_ENV_FILE="/etc/smart-wifi-manager/dashboard.env"
DASHBOARD_AUTH_USER=""
DASHBOARD_AUTH_PASSWORD_FILE=""
DASHBOARD_AUTH_HASH=""
DASHBOARD_GENERATE_PASSWORD=false
DASHBOARD_DISABLE_AUTH=false
SERVICE_FILE="/etc/systemd/system/smart-wifi-manager.service"
RELEASES_URL="https://github.com/alireza787b/smart-wifi-manager/releases"

log_info() { echo "[INFO] $1"; }
log_warn() { echo "[WARN] $1"; }
log_error() { echo "[ERROR] $1" >&2; }
log_success() { echo "[OK] $1"; }

usage() {
    cat <<EOF
Smart Wi-Fi Manager installer

Usage: sudo ./install.sh [OPTIONS]

Options:
  --config PATH                Config file path (default: $CONFIG_PATH)
  --status-file PATH           Status file path (default: $STATUS_PATH)
  --state-dir PATH             State directory (default: $STATE_DIR)
  --log-file PATH              Log file path (default: $LOG_PATH)
  --dashboard-listen ADDR      Dashboard listen address (default: $DASHBOARD_LISTEN)
  --dashboard-version VERSION  Dashboard release version to download (default: $DASHBOARD_VERSION)
  --dashboard-auth-user USER   Browser login username for remote dashboard auth (default: admin when generated)
  --dashboard-auth-password-file PATH
                               Read dashboard login password from a root-readable file
  --dashboard-auth-hash HASH   Use an existing bcrypt password hash for dashboard login
  --dashboard-generate-password
                               Generate a dashboard password and print it once
  --dashboard-disable-auth     Do not configure browser auth even for a remote dashboard
  --skip-dashboard             Install core service only
  --install-dashboard-only     Build/install dashboard service only
  -h, --help                   Show this help text

Examples:
  sudo ./install.sh
  sudo ./install.sh --dashboard-listen 0.0.0.0:9080
  sudo ./install.sh --skip-dashboard
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --config) CONFIG_PATH="$2"; shift 2 ;;
        --status-file) STATUS_PATH="$2"; shift 2 ;;
        --state-dir) STATE_DIR="$2"; shift 2 ;;
        --log-file) LOG_PATH="$2"; shift 2 ;;
        --dashboard-listen) DASHBOARD_LISTEN="$2"; shift 2 ;;
        --dashboard-version) DASHBOARD_VERSION="$2"; shift 2 ;;
        --dashboard-auth-user) DASHBOARD_AUTH_USER="$2"; shift 2 ;;
        --dashboard-auth-password-file) DASHBOARD_AUTH_PASSWORD_FILE="$2"; shift 2 ;;
        --dashboard-auth-hash) DASHBOARD_AUTH_HASH="$2"; shift 2 ;;
        --dashboard-generate-password) DASHBOARD_GENERATE_PASSWORD=true; shift ;;
        --dashboard-disable-auth) DASHBOARD_DISABLE_AUTH=true; shift ;;
        --skip-dashboard) SKIP_DASHBOARD=true; shift ;;
        --install-dashboard-only) INSTALL_DASHBOARD_ONLY=true; shift ;;
        -h|--help) usage; exit 0 ;;
        *)
            log_error "Unknown option: $1"
            usage
            exit 1
            ;;
    esac
done

if [[ "$EUID" -ne 0 ]]; then
    log_error "Run this installer as root."
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    log_error "python3 is required."
    exit 1
fi

if ! command -v nmcli >/dev/null 2>&1; then
    log_warn "nmcli was not found. The service will install, but Wi-Fi management will not work until NetworkManager/nmcli is installed."
fi

render_template() {
    local template_path="$1"
    local output_path="$2"

    sed \
        -e "s|__SWM_INSTALL_DIR__|$INSTALL_DIR|g" \
        -e "s|__SWM_CONFIG_PATH__|$CONFIG_PATH|g" \
        -e "s|__SWM_CONFIG_DIR__|$(dirname "$CONFIG_PATH")|g" \
        -e "s|__SWM_STATUS_PATH__|$STATUS_PATH|g" \
        -e "s|__SWM_STATE_DIR__|$STATE_DIR|g" \
        -e "s|__SWM_RUN_DIR__|$(dirname "$STATUS_PATH")|g" \
        -e "s|__SWM_LOG_PATH__|$LOG_PATH|g" \
        -e "s|__SWM_LOG_DIR__|$(dirname "$LOG_PATH")|g" \
        -e "s|__SWM_DASHBOARD_BINARY__|$DASHBOARD_BINARY_PATH|g" \
        -e "s|__SWM_DASHBOARD_LISTEN__|$DASHBOARD_LISTEN|g" \
        -e "s|__SWM_CONTROL_DIR__|$STATE_DIR/control|g" \
        "$template_path" > "$output_path"
}

dashboard_listen_is_loopback() {
    local listen_addr="$1"
    case "$listen_addr" in
        127.*:*|localhost:*|\[::1\]:*) return 0 ;;
        *) return 1 ;;
    esac
}

dashboard_env_has_auth() {
    [[ -f "$DASHBOARD_ENV_FILE" ]] && grep -q '^SMART_WIFI_MANAGER_DASHBOARD_PASSWORD_BCRYPT=' "$DASHBOARD_ENV_FILE"
}

env_quote() {
    printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}

generate_dashboard_password() {
    python3 - <<'PY'
import secrets
alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789-_."
print("".join(secrets.choice(alphabet) for _ in range(24)))
PY
}

hash_dashboard_password() {
    local password="$1"
    if ! "$DASHBOARD_BINARY_PATH" --help 2>&1 | grep -q -- '--hash-password'; then
        log_warn "Installed dashboard binary does not support password hashing; rebuilding from local source."
        build_dashboard_from_source || {
            log_error "Cannot configure dashboard auth because the dashboard binary cannot hash passwords."
            exit 1
        }
    fi
    printf '%s' "$password" | "$DASHBOARD_BINARY_PATH" --hash-password
}

dashboard_arch_suffix() {
    local arch
    arch="$(uname -m)"
    case "$arch" in
        aarch64|arm64) echo "linux-arm64" ;;
        armv7l|armhf|armv6l) echo "linux-arm6" ;;
        x86_64) echo "linux-amd64" ;;
        *)
            log_warn "Unsupported dashboard architecture: $arch"
            return 1
            ;;
    esac
}

download_dashboard_binary() {
    local suffix download_url tmp_file header

    if ! command -v curl >/dev/null 2>&1; then
        log_warn "curl is not installed. Skipping dashboard release download."
        return 1
    fi

    suffix="$(dashboard_arch_suffix)" || return 1
    if [[ "$DASHBOARD_VERSION" == "latest" ]]; then
        download_url="${RELEASES_URL}/latest/download/smart-wifi-manager-dashboard-${suffix}"
    else
        download_url="${RELEASES_URL}/download/${DASHBOARD_VERSION}/smart-wifi-manager-dashboard-${suffix}"
    fi

    tmp_file="$(mktemp /tmp/smart-wifi-manager-dashboard.XXXXXX)"
    log_info "Attempting dashboard release download: ${download_url}"
    if ! curl -fsSL --connect-timeout 15 --max-time 120 -o "$tmp_file" "$download_url"; then
        rm -f "$tmp_file"
        log_warn "Dashboard release download failed."
        return 1
    fi

    header="$(od -An -t x1 -N4 "$tmp_file" | tr -d '[:space:]')"
    if [[ "$header" != "7f454c46" ]]; then
        rm -f "$tmp_file"
        log_warn "Downloaded dashboard asset is not a valid ELF binary."
        return 1
    fi

    mkdir -p "$(dirname "$DASHBOARD_BINARY_PATH")"
    mv "$tmp_file" "$DASHBOARD_BINARY_PATH"
    chmod +x "$DASHBOARD_BINARY_PATH"
    log_success "Dashboard binary downloaded to $DASHBOARD_BINARY_PATH"
}

ensure_core_paths() {
    mkdir -p "$(dirname "$CONFIG_PATH")" "$(dirname "$STATUS_PATH")" "$STATE_DIR/control" "$(dirname "$LOG_PATH")"
    chmod 700 "$STATE_DIR" "$STATE_DIR/control"

    if [[ ! -f "$CONFIG_PATH" ]]; then
        install -m 600 "$INSTALL_DIR/templates/config.json.template" "$CONFIG_PATH"
        log_success "Created default config at $CONFIG_PATH"
    else
        log_info "Config already exists at $CONFIG_PATH"
    fi
}

build_dashboard_from_source() {
    if ! command -v go >/dev/null 2>&1; then
        log_warn "Go is not installed. Skipping dashboard source build."
        return 1
    fi

    mkdir -p "$INSTALL_DIR/build"
    log_info "Building dashboard from local source..."
    (
        cd "$INSTALL_DIR/dashboard"
        go build -o "$DASHBOARD_BINARY_PATH" ./cmd
    )
    chmod +x "$DASHBOARD_BINARY_PATH"
    log_success "Dashboard binary ready at $DASHBOARD_BINARY_PATH"
}

ensure_dashboard_binary() {
    # Reinstall intentionally refreshes the dashboard binary. Otherwise a repo
    # checkout can move to a newer tag while the old binary remains in build/.
    download_dashboard_binary && return 0
    log_info "Falling back to local dashboard build from source..."
    build_dashboard_from_source
}

install_core_service() {
    render_template "$INSTALL_DIR/smart-wifi-manager.service" "$SERVICE_FILE"
    chmod 644 "$SERVICE_FILE"
    systemctl daemon-reload
    systemctl enable smart-wifi-manager.service >/dev/null 2>&1
    systemctl restart smart-wifi-manager.service
    log_success "smart-wifi-manager.service installed and restarted"
}

install_dashboard_service() {
    ensure_dashboard_binary || return 1
    install_dashboard_auth_env

    render_template "$INSTALL_DIR/templates/dashboard.service.template" "$DASHBOARD_SERVICE_FILE"
    chmod 644 "$DASHBOARD_SERVICE_FILE"
    systemctl daemon-reload
    systemctl enable smart-wifi-manager-dashboard.service >/dev/null 2>&1
    systemctl restart smart-wifi-manager-dashboard.service
    log_success "smart-wifi-manager-dashboard.service installed and restarted"
}

install_dashboard_auth_env() {
    local auth_user auth_hash password should_generate remote_dashboard
    auth_user="${DASHBOARD_AUTH_USER:-admin}"
    auth_hash="$DASHBOARD_AUTH_HASH"
    password=""
    should_generate="$DASHBOARD_GENERATE_PASSWORD"
    remote_dashboard=false
    if ! dashboard_listen_is_loopback "$DASHBOARD_LISTEN"; then
        remote_dashboard=true
    fi

    if [[ "$DASHBOARD_DISABLE_AUTH" == "true" ]]; then
        log_warn "Dashboard browser auth explicitly disabled. Use only on an isolated trusted network."
        return 0
    fi

    if [[ -z "$auth_hash" && -n "$DASHBOARD_AUTH_PASSWORD_FILE" ]]; then
        if [[ ! -r "$DASHBOARD_AUTH_PASSWORD_FILE" ]]; then
            log_error "Dashboard password file is not readable: $DASHBOARD_AUTH_PASSWORD_FILE"
            exit 1
        fi
        password="$(tr -d '\r\n' < "$DASHBOARD_AUTH_PASSWORD_FILE")"
        if [[ -z "$password" ]]; then
            log_error "Dashboard password file is empty."
            exit 1
        fi
        auth_hash="$(hash_dashboard_password "$password")"
    fi

    if [[ -z "$auth_hash" && "$should_generate" != "true" && "$remote_dashboard" == "true" && ! dashboard_env_has_auth ]]; then
        should_generate=true
    fi

    if [[ -z "$auth_hash" && "$should_generate" == "true" ]]; then
        password="$(generate_dashboard_password)"
        auth_hash="$(hash_dashboard_password "$password")"
    fi

    if [[ -z "$auth_hash" ]]; then
        if dashboard_env_has_auth; then
            log_info "Dashboard browser auth already configured in $DASHBOARD_ENV_FILE"
        elif [[ "$remote_dashboard" == "true" ]]; then
            log_warn "Remote dashboard has no browser auth configured. Re-run with --dashboard-generate-password or --dashboard-auth-password-file."
        else
            log_info "Dashboard browser auth not configured for local-only listen address."
        fi
        return 0
    fi

    mkdir -p "$(dirname "$DASHBOARD_ENV_FILE")"
    {
        echo "# Smart Wi-Fi Manager dashboard browser auth"
        echo "# Generated by install.sh. Store only password hashes here."
        printf 'SMART_WIFI_MANAGER_DASHBOARD_USER='
        env_quote "$auth_user"
        printf '\nSMART_WIFI_MANAGER_DASHBOARD_PASSWORD_BCRYPT='
        env_quote "$auth_hash"
        printf '\n'
    } > "$DASHBOARD_ENV_FILE"
    chmod 600 "$DASHBOARD_ENV_FILE"
    log_success "Dashboard browser auth configured in $DASHBOARD_ENV_FILE"

    if [[ -n "$password" ]]; then
        echo
        echo "Dashboard login username: $auth_user"
        echo "Dashboard generated password: $password"
        echo "Store this password now; it is not recoverable from $DASHBOARD_ENV_FILE."
        echo
    else
        log_info "Dashboard login username: $auth_user"
    fi
}

if [[ "$INSTALL_DASHBOARD_ONLY" == "true" ]]; then
    install_dashboard_service
    exit 0
fi

chmod +x "$INSTALL_DIR/smart-wifi-manager.sh" "$INSTALL_DIR/smart_wifi_manager.py"
ensure_core_paths
install_core_service

if [[ "$SKIP_DASHBOARD" != "true" ]]; then
    install_dashboard_service || log_warn "Dashboard installation skipped."
fi

log_success "Installation complete."
echo
echo "Core service:      sudo systemctl status smart-wifi-manager.service"
if [[ "$SKIP_DASHBOARD" != "true" ]]; then
    echo "Dashboard:         http://$DASHBOARD_LISTEN"
fi
echo "Configure profiles: sudo ./configure_smart_wifi_manager.sh"
