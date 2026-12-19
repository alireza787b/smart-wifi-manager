#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="$SCRIPT_DIR"
CONFIG_PATH="/etc/smart-wifi-manager/config.json"
STATUS_PATH="/run/smart-wifi-manager/status.json"
STATE_DIR="/var/lib/smart-wifi-manager"
LOG_PATH="/var/log/smart-wifi-manager/smart-wifi-manager.log"
DASHBOARD_LISTEN="127.0.0.1:9080"
DASHBOARD_VERSION="$(tr -d '[:space:]' < "$INSTALL_DIR/VERSION")"
DASHBOARD_VERSION="v${DASHBOARD_VERSION#v}"
SKIP_DASHBOARD=false
INSTALL_DASHBOARD_ONLY=false
DASHBOARD_BINARY_PATH="$INSTALL_DIR/build/smart-wifi-manager-dashboard"
DASHBOARD_SERVICE_FILE="/etc/systemd/system/smart-wifi-manager-dashboard.service"
DASHBOARD_ENV_FILE="/etc/smart-wifi-manager/dashboard.env"
DASHBOARD_AUTH_USER=""
DASHBOARD_AUTH_PASSWORD=""
DASHBOARD_AUTH_PASSWORD_FILE=""
DASHBOARD_AUTH_PASSWORD_STDIN=false
DASHBOARD_AUTH_HASH=""
DASHBOARD_GENERATE_PASSWORD=false
DASHBOARD_AUTH_PROMPT=false
DASHBOARD_DISABLE_AUTH=false
DASHBOARD_OPEN_LAB_MODE=false
DASHBOARD_API_TOKEN=""
DASHBOARD_API_TOKEN_FILE=""
DASHBOARD_GENERATE_API_TOKEN=false
DASHBOARD_DISABLE_API_TOKEN=false
DASHBOARD_UFW_RULE=false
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
  --dashboard-auth-password PASSWORD
                               Read dashboard login password from this argument.
                               Not recommended: shell history/process listings can expose it.
  --dashboard-auth-password-file PATH
                               Read dashboard login password from a root-readable file
  --dashboard-auth-password-stdin
                               Read dashboard login password from stdin for headless installs
  --dashboard-auth-hash HASH   Use an existing bcrypt password hash for dashboard login
  --dashboard-auth-prompt      Prompt twice for a dashboard login password
  --dashboard-generate-password
                               Generate a dashboard password and print it once
  --dashboard-disable-auth     Do not configure browser auth even for a remote dashboard
  --dashboard-open-lab-mode    No browser login and no API token required for remote
                               dashboard mutations. Use only on isolated lab networks.
  --dashboard-api-token TOKEN  Configure machine API bearer token. Prefer file/generate
                               options to avoid shell history.
  --dashboard-api-token-file PATH
                               Read machine API bearer token from a root-readable file
  --dashboard-generate-api-token
                               Generate a machine API bearer token and print it once
  --dashboard-disable-api-token
                               Remove the machine API bearer token from dashboard env
  --dashboard-ufw-rule, --ufw-rule
                               If UFW is active and dashboard is remote, allow the dashboard TCP port
  --skip-dashboard             Install core service only
  --install-dashboard-only     Build/install dashboard service only
  -h, --help                   Show this help text

Examples:
  sudo ./install.sh
  sudo ./install.sh --dashboard-listen 0.0.0.0:9080
  sudo ./install.sh --dashboard-listen 0.0.0.0:9080 --dashboard-auth-user admin --dashboard-auth-prompt
  sudo ./install.sh --dashboard-listen 0.0.0.0:9080 --dashboard-open-lab-mode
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
        --dashboard-auth-password) DASHBOARD_AUTH_PASSWORD="$2"; shift 2 ;;
        --dashboard-auth-password-file) DASHBOARD_AUTH_PASSWORD_FILE="$2"; shift 2 ;;
        --dashboard-auth-password-stdin) DASHBOARD_AUTH_PASSWORD_STDIN=true; shift ;;
        --dashboard-auth-hash) DASHBOARD_AUTH_HASH="$2"; shift 2 ;;
        --dashboard-auth-prompt) DASHBOARD_AUTH_PROMPT=true; shift ;;
        --dashboard-generate-password) DASHBOARD_GENERATE_PASSWORD=true; shift ;;
        --dashboard-disable-auth) DASHBOARD_DISABLE_AUTH=true; shift ;;
        --dashboard-open-lab-mode) DASHBOARD_OPEN_LAB_MODE=true; shift ;;
        --dashboard-api-token) DASHBOARD_API_TOKEN="$2"; shift 2 ;;
        --dashboard-api-token-file) DASHBOARD_API_TOKEN_FILE="$2"; shift 2 ;;
        --dashboard-generate-api-token) DASHBOARD_GENERATE_API_TOKEN=true; shift ;;
        --dashboard-disable-api-token) DASHBOARD_DISABLE_API_TOKEN=true; shift ;;
        --dashboard-ufw-rule|--ufw-rule) DASHBOARD_UFW_RULE=true; shift ;;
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
    [[ -f "$DASHBOARD_ENV_FILE" ]] &&
        grep -q '^SMART_WIFI_MANAGER_DASHBOARD_USER=' "$DASHBOARD_ENV_FILE" &&
        grep -q '^SMART_WIFI_MANAGER_DASHBOARD_PASSWORD_BCRYPT=' "$DASHBOARD_ENV_FILE"
}

dashboard_env_line() {
    local name="$1"
    [[ -f "$DASHBOARD_ENV_FILE" ]] && grep -m1 "^${name}=" "$DASHBOARD_ENV_FILE" || true
}

dashboard_env_has_api_token() {
    [[ -f "$DASHBOARD_ENV_FILE" ]] && grep -q '^SMART_WIFI_MANAGER_API_TOKEN=' "$DASHBOARD_ENV_FILE"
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

generate_api_token() {
    python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(32))
PY
}

hash_dashboard_password() {
    local password="$1"
    if ! dashboard_binary_can_hash "$DASHBOARD_BINARY_PATH"; then
        log_warn "Installed dashboard binary cannot hash passwords on this host; rebuilding from local source." >&2
        build_dashboard_from_source >&2 || {
            log_error "Cannot configure dashboard auth because the dashboard binary cannot hash passwords on this host."
            exit 1
        }
    fi
    printf '%s' "$password" | "$DASHBOARD_BINARY_PATH" --hash-password
}

read_secret_file() {
    local file_path="$1"
    if [[ ! -r "$file_path" ]]; then
        log_error "Secret file is not readable: $file_path"
        exit 1
    fi
    tr -d '\r\n' < "$file_path"
}

read_secret_stdin() {
    if [[ -t 0 ]]; then
        log_error "--dashboard-auth-password-stdin expects the password on stdin. Use --dashboard-auth-prompt for interactive setup."
        exit 1
    fi
    tr -d '\r\n'
}

prompt_dashboard_password() {
    local password confirm
    if [[ ! -t 0 ]]; then
        log_error "--dashboard-auth-prompt requires an interactive terminal. Use --dashboard-auth-password-file for headless installs."
        exit 1
    fi
    read -r -s -p "Dashboard login password: " password
    printf '\n' >&2
    read -r -s -p "Confirm dashboard login password: " confirm
    printf '\n' >&2
    if [[ -z "$password" ]]; then
        log_error "Dashboard login password cannot be empty."
        exit 1
    fi
    if [[ "$password" != "$confirm" ]]; then
        log_error "Dashboard login password confirmation did not match."
        exit 1
    fi
    printf '%s' "$password"
}

dashboard_listen_port() {
    local listen_addr="$1"
    local port="${listen_addr##*:}"
    port="${port%\]}"
    if [[ ! "$port" =~ ^[0-9]+$ ]]; then
        log_error "Could not determine dashboard port from listen address: $listen_addr"
        return 1
    fi
    printf '%s' "$port"
}

maybe_configure_dashboard_ufw() {
    local port
    if [[ "$DASHBOARD_UFW_RULE" != "true" ]]; then
        return 0
    fi
    if dashboard_listen_is_loopback "$DASHBOARD_LISTEN"; then
        log_info "Skipping UFW dashboard rule because the dashboard listens on loopback only."
        return 0
    fi
    if ! command -v ufw >/dev/null 2>&1; then
        log_warn "--dashboard-ufw-rule requested but ufw is not installed."
        return 0
    fi
    if ! ufw status 2>/dev/null | grep -qi '^Status: active'; then
        log_info "UFW is not active; no dashboard firewall rule was added."
        return 0
    fi
    port="$(dashboard_listen_port "$DASHBOARD_LISTEN")" || return 1
    if ufw allow "${port}/tcp" >/dev/null; then
        log_success "UFW allows Smart Wi-Fi Manager dashboard TCP ${port}"
        return 0
    fi
    log_error "Failed to add UFW rule for dashboard TCP ${port}"
    return 1
}

write_dashboard_env_file() {
    local auth_user="$1"
    local auth_hash="$2"
    local preserve_auth="$3"
    local api_token="$4"
    local preserve_api_token="$5"
    local open_lab="$6"
    local tmp_file line

    tmp_file="$(mktemp /tmp/smart-wifi-manager-dashboard-env.XXXXXX)"

    {
        echo "# Smart Wi-Fi Manager dashboard environment"
        echo "# Generated by install.sh. Keep this root-readable."
        printf 'SMART_WIFI_MANAGER_DASHBOARD_LISTEN='
        env_quote "$DASHBOARD_LISTEN"
        printf '\n'
        if [[ "$open_lab" == "true" ]]; then
            echo "# Open lab mode: no browser login and no API token required for remote mutations."
            echo "# Use only on isolated lab networks."
            echo "SMART_WIFI_MANAGER_ALLOW_UNAUTHENTICATED_MUTATIONS='true'"
        fi
        if [[ "$preserve_auth" == "true" ]]; then
            line="$(dashboard_env_line SMART_WIFI_MANAGER_DASHBOARD_USER)"
            if [[ -n "$line" ]]; then echo "$line"; fi
            line="$(dashboard_env_line SMART_WIFI_MANAGER_DASHBOARD_PASSWORD_BCRYPT)"
            if [[ -n "$line" ]]; then echo "$line"; fi
        elif [[ -n "$auth_hash" ]]; then
            printf 'SMART_WIFI_MANAGER_DASHBOARD_USER='
            env_quote "$auth_user"
            printf '\nSMART_WIFI_MANAGER_DASHBOARD_PASSWORD_BCRYPT='
            env_quote "$auth_hash"
            printf '\n'
        fi
        if [[ "$preserve_api_token" == "true" ]]; then
            line="$(dashboard_env_line SMART_WIFI_MANAGER_API_TOKEN)"
            if [[ -n "$line" ]]; then echo "$line"; fi
        elif [[ -n "$api_token" ]]; then
            printf 'SMART_WIFI_MANAGER_API_TOKEN='
            env_quote "$api_token"
            printf '\n'
        fi
    } > "$tmp_file"

    mkdir -p "$(dirname "$DASHBOARD_ENV_FILE")"
    mv "$tmp_file" "$DASHBOARD_ENV_FILE"
    chmod 600 "$DASHBOARD_ENV_FILE"
    log_success "Dashboard environment configured in $DASHBOARD_ENV_FILE"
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

dashboard_binary_can_hash() {
    local binary_path="$1"
    local output
    [[ -x "$binary_path" ]] || return 1
    output="$(printf '%s' 'smart-wifi-manager-smoke-password' | "$binary_path" --hash-password 2>/dev/null || true)"
    [[ "$output" =~ ^\$2[aby]\$ ]]
}

download_dashboard_binary() {
    local suffix download_url tmp_file header actual_version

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

    chmod +x "$tmp_file"
    if ! dashboard_binary_can_hash "$tmp_file"; then
        rm -f "$tmp_file"
        log_warn "Downloaded dashboard asset cannot hash passwords on this host; falling back to local source build."
        return 1
    fi

    if [[ "$DASHBOARD_VERSION" != "latest" ]]; then
        actual_version="$("$tmp_file" --version 2>/dev/null | awk '{print $3}' || true)"
        if [[ "${actual_version#v}" != "${DASHBOARD_VERSION#v}" ]]; then
            rm -f "$tmp_file"
            log_warn "Downloaded dashboard version does not match ${DASHBOARD_VERSION}; falling back to local source build."
            return 1
        fi
    fi

    mkdir -p "$(dirname "$DASHBOARD_BINARY_PATH")"
    mv "$tmp_file" "$DASHBOARD_BINARY_PATH"
    log_success "Dashboard binary downloaded to $DASHBOARD_BINARY_PATH"
}

ensure_core_paths() {
    mkdir -p "$(dirname "$CONFIG_PATH")" "$(dirname "$STATUS_PATH")" "$STATE_DIR/control" "$(dirname "$LOG_PATH")"
    chmod 700 "$STATE_DIR" "$STATE_DIR/control"

    if [[ ! -f "$CONFIG_PATH" ]]; then
        install -m 600 "$INSTALL_DIR/templates/config.json.template" "$CONFIG_PATH"
        log_success "Created default config at $CONFIG_PATH"
    else
        chmod 600 "$CONFIG_PATH"
        log_info "Kept existing config at $CONFIG_PATH"
    fi
}

build_dashboard_from_source() {
    if ! command -v go >/dev/null 2>&1; then
        log_warn "Go is not installed. Skipping dashboard source build."
        return 1
    fi

    local source_version build_time
    source_version="$(tr -d '[:space:]' < "$INSTALL_DIR/VERSION")"
    source_version="${source_version#v}"
    build_time="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    mkdir -p "$INSTALL_DIR/build"
    log_info "Building dashboard from local source..."
    (
        cd "$INSTALL_DIR/dashboard"
        env CGO_ENABLED=0 go build -trimpath \
            -ldflags "-s -w -X main.Version=v${source_version} -X main.BuildTime=${build_time}" \
            -o "$DASHBOARD_BINARY_PATH" ./cmd
    ) || return 1
    chmod +x "$DASHBOARD_BINARY_PATH"
    if ! dashboard_binary_can_hash "$DASHBOARD_BINARY_PATH"; then
        log_error "Local dashboard build completed but password hashing failed."
        return 1
    fi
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
    ensure_core_paths || return 1
    ensure_dashboard_binary || return 1
    install_dashboard_auth_env || return 1

    render_template "$INSTALL_DIR/templates/dashboard.service.template" "$DASHBOARD_SERVICE_FILE" || return 1
    chmod 644 "$DASHBOARD_SERVICE_FILE" || return 1
    systemctl daemon-reload || return 1
    systemctl enable smart-wifi-manager-dashboard.service >/dev/null 2>&1 || return 1
    systemctl restart smart-wifi-manager-dashboard.service || return 1
    maybe_configure_dashboard_ufw || return 1
    log_success "smart-wifi-manager-dashboard.service installed and restarted"
}

install_dashboard_auth_env() {
    local auth_user auth_hash password should_generate remote_dashboard api_token preserve_auth preserve_api_token generated_password generated_api_token
    auth_user="${DASHBOARD_AUTH_USER:-admin}"
    auth_hash="$DASHBOARD_AUTH_HASH"
    password=""
    should_generate="$DASHBOARD_GENERATE_PASSWORD"
    remote_dashboard=false
    api_token="$DASHBOARD_API_TOKEN"
    preserve_auth=false
    preserve_api_token=true
    generated_password=false
    generated_api_token=""
    if ! dashboard_listen_is_loopback "$DASHBOARD_LISTEN"; then
        remote_dashboard=true
    fi

    if [[ "$DASHBOARD_OPEN_LAB_MODE" == "true" ]] && {
        [[ -n "$DASHBOARD_AUTH_USER" ]] ||
            [[ -n "$DASHBOARD_AUTH_PASSWORD" ]] ||
            [[ -n "$DASHBOARD_AUTH_PASSWORD_FILE" ]] ||
            [[ "$DASHBOARD_AUTH_PASSWORD_STDIN" == "true" ]] ||
            [[ -n "$DASHBOARD_AUTH_HASH" ]] ||
            [[ "$DASHBOARD_GENERATE_PASSWORD" == "true" ]] ||
            [[ "$DASHBOARD_AUTH_PROMPT" == "true" ]] ||
            [[ -n "$DASHBOARD_API_TOKEN" ]] ||
            [[ -n "$DASHBOARD_API_TOKEN_FILE" ]] ||
            [[ "$DASHBOARD_GENERATE_API_TOKEN" == "true" ]]
    }; then
        log_error "--dashboard-open-lab-mode cannot be combined with dashboard auth or API token options."
        exit 1
    fi
    if [[ "$DASHBOARD_OPEN_LAB_MODE" == "true" ]] && {
        dashboard_env_has_auth || dashboard_env_has_api_token
    }; then
        log_error "--dashboard-open-lab-mode would remove existing dashboard auth/API token. Re-run first with --dashboard-disable-auth --dashboard-disable-api-token if this is an intentional isolated lab downgrade."
        exit 1
    fi

    if [[ "$DASHBOARD_DISABLE_API_TOKEN" == "true" ]]; then
        preserve_api_token=false
        api_token=""
    elif [[ -n "$DASHBOARD_API_TOKEN_FILE" ]]; then
        api_token="$(read_secret_file "$DASHBOARD_API_TOKEN_FILE")"
        if [[ -z "$api_token" ]]; then
            log_error "Dashboard API token file is empty."
            exit 1
        fi
        preserve_api_token=false
    elif [[ "$DASHBOARD_GENERATE_API_TOKEN" == "true" ]]; then
        api_token="$(generate_api_token)"
        generated_api_token="$api_token"
        preserve_api_token=false
    elif [[ -n "$DASHBOARD_API_TOKEN" ]]; then
        preserve_api_token=false
    fi

    if [[ "$DASHBOARD_OPEN_LAB_MODE" == "true" ]]; then
        write_dashboard_env_file "" "" false "" false true
        log_warn "Dashboard open lab mode enabled. Remote browser users can mutate Wi-Fi profiles without login or API token."
        return 0
    fi

    if [[ "$DASHBOARD_DISABLE_AUTH" == "true" ]]; then
        write_dashboard_env_file "" "" false "$api_token" "$preserve_api_token" false
        log_warn "Dashboard browser auth explicitly disabled. Use only on an isolated trusted network."
        if [[ -n "$generated_api_token" ]]; then
            echo
            echo "Dashboard generated machine API token: $generated_api_token"
            echo "Store this token now; it is not recoverable from $DASHBOARD_ENV_FILE."
            echo
        fi
        return 0
    fi

    if [[ -z "$auth_hash" && "$DASHBOARD_AUTH_PROMPT" == "true" ]]; then
        password="$(prompt_dashboard_password)"
        auth_hash="$(hash_dashboard_password "$password")" || exit 1
    fi

    if [[ -z "$auth_hash" && "$DASHBOARD_AUTH_PASSWORD_STDIN" == "true" ]]; then
        password="$(read_secret_stdin)"
        if [[ -z "$password" ]]; then
            log_error "Dashboard password from stdin is empty."
            exit 1
        fi
        auth_hash="$(hash_dashboard_password "$password")" || exit 1
    fi

    if [[ -z "$auth_hash" && -n "$DASHBOARD_AUTH_PASSWORD_FILE" ]]; then
        if [[ ! -r "$DASHBOARD_AUTH_PASSWORD_FILE" ]]; then
            log_error "Dashboard password file is not readable: $DASHBOARD_AUTH_PASSWORD_FILE"
            exit 1
        fi
        password="$(read_secret_file "$DASHBOARD_AUTH_PASSWORD_FILE")"
        if [[ -z "$password" ]]; then
            log_error "Dashboard password file is empty."
            exit 1
        fi
        auth_hash="$(hash_dashboard_password "$password")" || exit 1
    fi

    if [[ -z "$auth_hash" && -n "$DASHBOARD_AUTH_PASSWORD" ]]; then
        log_warn "--dashboard-auth-password exposes secrets through shell history/process listings. Prefer --dashboard-auth-password-file, --dashboard-auth-password-stdin, or --dashboard-auth-prompt."
        password="$DASHBOARD_AUTH_PASSWORD"
        if [[ -z "$password" ]]; then
            log_error "Dashboard password argument is empty."
            exit 1
        fi
        auth_hash="$(hash_dashboard_password "$password")" || exit 1
    fi

    if [[ -z "$auth_hash" && "$should_generate" != "true" && "$remote_dashboard" == "true" && ! dashboard_env_has_auth ]]; then
        should_generate=true
    fi

    if [[ -z "$auth_hash" && "$should_generate" == "true" ]]; then
        password="$(generate_dashboard_password)"
        generated_password=true
        auth_hash="$(hash_dashboard_password "$password")" || exit 1
    fi

    if [[ -z "$auth_hash" ]]; then
        if dashboard_env_has_auth; then
            log_info "Dashboard browser auth already configured in $DASHBOARD_ENV_FILE"
            preserve_auth=true
        elif [[ "$remote_dashboard" == "true" ]]; then
            log_warn "Remote dashboard has no browser auth configured. Re-run with --dashboard-generate-password or --dashboard-auth-password-file."
        else
            log_info "Dashboard browser auth not configured for local-only listen address."
        fi
    fi

    write_dashboard_env_file "$auth_user" "$auth_hash" "$preserve_auth" "$api_token" "$preserve_api_token" false

    if [[ "$generated_password" == "true" ]]; then
        echo
        echo "Dashboard login username: $auth_user"
        echo "Dashboard generated password: $password"
        echo "Store this password now; it is not recoverable from $DASHBOARD_ENV_FILE."
        echo
    elif [[ -n "$auth_hash" || "$preserve_auth" == "true" ]]; then
        log_info "Dashboard login username: $auth_user"
    fi

    if [[ -n "$generated_api_token" ]]; then
        echo
        echo "Dashboard generated machine API token: $generated_api_token"
        echo "Store this token now; it is not recoverable from $DASHBOARD_ENV_FILE."
        echo
    fi
}

chmod +x "$INSTALL_DIR/smart-wifi-manager.sh" "$INSTALL_DIR/smart_wifi_manager.py"
mkdir -p /usr/local/bin
if [[ ! -e /usr/local/bin/swm || -L /usr/local/bin/swm ]]; then
    ln -sfn "$INSTALL_DIR/smart-wifi-manager.sh" /usr/local/bin/swm
    log_success "Installed operator command: /usr/local/bin/swm"
else
    log_warn "/usr/local/bin/swm already exists and was not replaced."
fi

if [[ "$INSTALL_DASHBOARD_ONLY" == "true" ]]; then
    install_dashboard_service
    exit 0
fi

ensure_core_paths
install_core_service

if [[ "$SKIP_DASHBOARD" != "true" ]]; then
    if ! install_dashboard_service; then
        log_warn "Core installed. Dashboard update incomplete. Retry with --install-dashboard-only."
        exit 0
    fi
fi

log_success "Installation complete."
echo
echo "Core service:      sudo systemctl status smart-wifi-manager.service"
if [[ "$SKIP_DASHBOARD" != "true" ]]; then
    echo "Dashboard:         http://$DASHBOARD_LISTEN"
fi
echo "Add Wi-Fi:         sudo swm wifi add \"YOUR_SSID\""
echo "Dashboard control: sudo swm dashboard status"
