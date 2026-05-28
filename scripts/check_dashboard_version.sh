#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXPECTED="${1:-$(tr -d '[:space:]' < "$ROOT_DIR/VERSION")}"
EXPECTED="${EXPECTED#v}"
URL="${SMART_WIFI_MANAGER_DASHBOARD_URL:-http://127.0.0.1:9080/api/meta}"
BIN="${SMART_WIFI_MANAGER_DASHBOARD_BINARY:-/opt/smart-wifi-manager/build/smart-wifi-manager-dashboard}"

version_from_api() {
    curl -fsS --max-time 3 "$URL" 2>/dev/null | python3 -c 'import json,sys
try:
    print(str(json.load(sys.stdin).get("version","")).lstrip("v"))
except Exception:
    raise SystemExit(1)'
}

version_from_binary() {
    "$BIN" --version 2>/dev/null | awk '{print $3}' | sed 's/^v//'
}

actual=""
if command -v curl >/dev/null 2>&1 && command -v python3 >/dev/null 2>&1; then
    actual="$(version_from_api || true)"
fi
if [[ -z "$actual" && -x "$BIN" ]]; then
    actual="$(version_from_binary || true)"
fi
if [[ -z "$actual" ]]; then
    echo "Smart Wi-Fi Manager dashboard version: unknown" >&2
    exit 1
fi

if [[ "$actual" != "$EXPECTED" ]]; then
    echo "Smart Wi-Fi Manager dashboard version drift: expected ${EXPECTED}, got ${actual}" >&2
    exit 2
fi

echo "Smart Wi-Fi Manager dashboard version ok: ${actual}"
