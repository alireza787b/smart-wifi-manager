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
