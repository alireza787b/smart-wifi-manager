"""Exercise the installer's source fallback without installing host services."""

import os
from pathlib import Path
import shutil
import subprocess

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_source_fallback_reports_its_checkout_version(tmp_path):
    if shutil.which('go') is None:
        pytest.skip('Source build requires Go')
    (tmp_path / 'dashboard').symlink_to(REPO_ROOT / 'dashboard', target_is_directory=True)
    shutil.copyfile(REPO_ROOT / 'VERSION', tmp_path / 'VERSION')
    source = (REPO_ROOT / 'install.sh').read_text()
    functions = []
    for name in ('log_info', 'log_error', 'log_warn', 'log_success',
                 'dashboard_binary_can_hash', 'build_dashboard_from_source'):
        start = source.index(name + '() {')
        end = source.index('\n', start) if name.startswith('log_') else source.index('\n}', start) + 2
        functions.append(source[start:end])
    script = '\n'.join(functions) + '\nINSTALL_DIR="$1"\nDASHBOARD_BINARY_PATH="$1/build/dashboard"\nbuild_dashboard_from_source\n'
    subprocess.run(['bash', '-euc', script, 'test-source-build', str(tmp_path)],
                   env=os.environ.copy(), check=True, capture_output=True, text=True, timeout=120)
    built = subprocess.run([str(tmp_path / 'build/dashboard'), '--version'],
                           check=True, capture_output=True, text=True, timeout=5).stdout
    expected = (REPO_ROOT / 'VERSION').read_text().strip().removeprefix('v')
    assert built.startswith(f'smart-wifi-manager dashboard v{expected} (built ')
    assert 'unknown' not in built
