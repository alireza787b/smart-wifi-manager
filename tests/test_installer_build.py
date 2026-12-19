"""Exercise the installer's source fallback without installing host services."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]


def installer_functions(*names):
    source = (REPO_ROOT / 'install.sh').read_text()
    functions = []
    for name in names:
        start = source.index(name + '() {')
        end = source.index('\n', start) if name.startswith('log_') else source.index('\n}', start) + 2
        functions.append(source[start:end])
    return '\n'.join(functions)


def test_installer_defaults_to_the_checkout_dashboard_release():
    expected = (REPO_ROOT / 'VERSION').read_text().strip().removeprefix('v')
    help_text = subprocess.run(['bash', str(REPO_ROOT / 'install.sh'), '--help'],
                               check=True, capture_output=True, text=True, timeout=5).stdout
    assert f'Dashboard release version to download (default: v{expected})' in help_text


def test_source_fallback_reports_its_checkout_version(tmp_path):
    if shutil.which('go') is None:
        pytest.skip('Source build requires Go')
    (tmp_path / 'dashboard').symlink_to(REPO_ROOT / 'dashboard', target_is_directory=True)
    shutil.copyfile(REPO_ROOT / 'VERSION', tmp_path / 'VERSION')
    script = installer_functions('log_info', 'log_error', 'log_warn', 'log_success',
                                 'dashboard_binary_can_hash', 'build_dashboard_from_source')
    script += '\nINSTALL_DIR="$1"\nDASHBOARD_BINARY_PATH="$1/build/dashboard"\nbuild_dashboard_from_source\n'
    subprocess.run(['bash', '-euc', script, 'test-source-build', str(tmp_path)],
                   env=os.environ.copy(), check=True, capture_output=True, text=True, timeout=120)
    built = subprocess.run([str(tmp_path / 'build/dashboard'), '--version'],
                           check=True, capture_output=True, text=True, timeout=5).stdout
    expected = (REPO_ROOT / 'VERSION').read_text().strip().removeprefix('v')
    assert built.startswith(f'smart-wifi-manager dashboard v{expected} (built ')
    assert 'unknown' not in built


def test_dashboard_only_prepares_paths_for_service_namespace(tmp_path):
    (tmp_path / 'templates').mkdir()
    (tmp_path / 'templates/config.json.template').write_text('{"profiles":[]}')
    script = installer_functions('log_info', 'log_success', 'ensure_core_paths', 'install_dashboard_service')
    script += r'''
INSTALL_DIR="$1"
CONFIG_PATH="$1/etc/config.json"
STATUS_PATH="$1/run/status.json"
STATE_DIR="$1/state"
LOG_PATH="$1/log/manager.log"
DASHBOARD_SERVICE_FILE="$1/dashboard.service"
ensure_dashboard_binary() { :; }
install_dashboard_auth_env() { :; }
maybe_configure_dashboard_ufw() { :; }
systemctl() { :; }
render_template() {
    test -d "$STATE_DIR/control" && test -d "$(dirname "$STATUS_PATH")" && test -f "$CONFIG_PATH" || return 1
    : > "$2"
}
install_dashboard_service
'''
    subprocess.run(['bash', '-euc', script, 'test-service-paths', str(tmp_path)],
                   check=True, capture_output=True, text=True, timeout=5)
    assert (tmp_path / 'etc/config.json').stat().st_mode & 0o777 == 0o600
    assert (tmp_path / 'state/control').stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize('asset_version,accepted', [('v2.4.0', True), ('v2.3.0', False)])
def test_download_keeps_only_the_requested_dashboard_version(tmp_path, asset_version, accepted):
    script = installer_functions('log_info', 'log_warn', 'log_success', 'download_dashboard_binary')
    script += r'''
DASHBOARD_VERSION=v2.4.0
DASHBOARD_BINARY_PATH="$1/installed/dashboard"
RELEASES_URL=https://example.invalid/releases
export ASSET_VERSION="$2"
dashboard_arch_suffix() { printf 'linux-amd64'; }
dashboard_binary_can_hash() { :; }
od() { printf '7f454c46'; }
curl() {
    while [[ "$1" != -o ]]; do shift; done
    cat > "$2" <<'EOF'
#!/bin/bash
printf 'smart-wifi-manager dashboard %s (built test)\n' "$ASSET_VERSION"
EOF
}
root="$1"
mktemp() { printf '%s/asset\n' "$root"; }
download_dashboard_binary
'''
    run = subprocess.run(['bash', '-euc', script, 'test-download', str(tmp_path), asset_version],
                         capture_output=True, text=True, timeout=5)
    assert (run.returncode == 0) == accepted, run.stdout + run.stderr
    assert (tmp_path / 'installed/dashboard').exists() == accepted
    assert not (tmp_path / 'asset').exists()
