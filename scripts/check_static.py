"""Check locked source/browser/budget contracts without importing application code."""
import ast
import argparse
import hashlib
import json
from pathlib import Path
import re


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--allow-pending', action='store_true', help='Preparation only; execution never uses this option')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    for path in root.glob('scripts/*.py'):
        ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    plan = json.loads((root / 'reference/plan.json').read_text())
    assert plan['base'] == '5d932efcbed89fa57fa42ce440afe12f3e633b41'
    pending = plan['candidate'] == 'PENDING_FINAL_CANDIDATE_SHA'
    assert re.fullmatch(r'[0-9a-f]{40}', plan['candidate']) or (pending and args.allow_pending)
    assert pending or plan['candidate'] == 'f93afe6167eec833ec8774285c694a5b95b2e5a1'
    assert plan['baseline_idle_poll_seconds'] == .25
    assert plan['graceful_deadline_seconds'] == 15 and plan['maximum_exit_elapsed_seconds'] == 15.0
    assert plan['watchdog_seconds'] == plan['baseline_watchdog_seconds'] == 20
    assert plan['force_alive_check_seconds'] == 10 and plan['forced_deadline_expected_exit'] == 1
    assert plan['drain_log_marker'] == 'Web drain started; total budget 15s from signal'
    assert plan['warning_log_marker'] == 'Web drain deadline reached (15s total budget); forcing exit'
    assert plan['playwright_version'] == '1.65.0'
    assert plan['run_baseline_functional_control'] is True
    assert plan['idle_observation_seconds'] == 2.0 and plan['repeat_signal'] == 'SIGINT'
    manifests = {kind: json.loads((root / 'lab' / (kind + '-manifest.json')).read_text())
                 for kind in ('base', 'candidate')}
    for kind in manifests:
        assert manifests[kind]['revision'] == plan[kind]
        assert len(manifests[kind]['files']) == plan[kind + '_blobs']
    if not pending:
        assert all(value in manifests['candidate']['files'] for value in plan['regression_files'])
    assert len(set(plan['regression_files'])) == len(plan['regression_files'])
    for name in ('deploy/serve.py', 'docker/Dockerfile', '.dockerignore', 'requirements.txt', 'requirements-docker.txt'):
        if not pending:
            assert manifests['base']['files'][name] == manifests['candidate']['files'][name], name
    assets = json.loads((root / 'reference/offline-assets.json').read_text())
    assert assets['socket_io_client']['CDN_bytes_equal_official_npm_distribution'] is True
    for value in assets['assets'].values():
        data = (root / 'lab/assets' / value['file']).read_bytes()
        assert len(data) == value['bytes'] and hashlib.sha256(data).hexdigest() == value['sha256']
    workflow = root / '.github/workflows/pr58-watchdog-current-main-lab.yml'
    assert list((root / '.github/workflows').iterdir()) == [workflow]
    text = workflow.read_text()
    assert 'pull_request' not in text and 'workflow_dispatch' not in text and '${{ secrets.' not in text
    assert 'contents: read' in text and 'timeout-minutes: 30' in text
    assert re.findall(r'uses: ([^\s]+)', text) == [
        'actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683',
        'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02']
    for filename in ('browser_trial.py', 'native_control.py'):
        parsed = ast.parse((root / 'scripts' / filename).read_text())
        imports = [node.module for node in ast.walk(parsed) if isinstance(node, ast.ImportFrom)]
        assert not any(name and name.startswith(('anetbbs', 'eventlet')) for name in imports), filename
        imports = [alias.name for node in ast.walk(parsed) if isinstance(node, ast.Import) for alias in node.names]
        assert not any(name.startswith(('anetbbs', 'eventlet')) for name in imports), filename
    browser = (root / 'scripts/browser_trial.py').read_text()
    native = (root / 'scripts/native_control.py').read_text()
    assert 'EXPECTED_HANG' not in browser and "report['status'] = 'FAIL'" in browser
    assert 'CURRENT_MAIN_FUNCTIONAL_POLLING_CONTROL_PASS' in browser
    assert 'EVENT_WAIT_BROWSER_DRAIN_RECONNECT_AND_DEADLINE_PASS' in browser
    assert 'observe_idle' in browser and 'observe_signal_wakeup' in browser
    assert 'server.repeat_signal(signal.SIGINT)' in browser
    assert 'Cannot attribute watchdog' in native and "delta == 0" in native
    assert 'bounds[0] <= delta <= bounds[1]' in native
    assert "'_start_deadline_watchdog.<locals>.watch'" in native
    assert "value.removeprefix('CAP_')" in (root / 'scripts/run_lab.py').read_text()
    assert "prefix'] == '41'" in browser and 'file_in_progress' in browser
    assert "self.signal_time = now()" in native and "os.kill(self.process.pid, signal.SIGTERM)" in native
    assert "['/usr/local/bin/python', 'deploy/serve.py']" in native
    assert "getattr(ProductionConfig,'WTF_CSRF_ENABLED',True)" in browser
    print(json.dumps({'status': 'PREPARATION_ONLY_CANDIDATE_PENDING' if pending else 'STATIC_CHECKS_PASS', 'base': plan['base'], 'candidate': plan['candidate'],
          'source_blobs': {kind: len(value['files']) for kind, value in manifests.items()},
          'strict_signal_to_real_exit_budget': 15.0, 'regression_files': len(plan['regression_files']),
          'offline_socketio_CDN_equals_npm': True, 'app_browser_or_Docker_executed': False}))


if __name__ == '__main__':
    main()
