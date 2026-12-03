"""Validate complete diagnostic scope before any source build or test run."""
import ast
import json
from pathlib import Path
import re


def main():
    root = Path(__file__).resolve().parents[1]
    for path in root.glob('scripts/*.py'):
        ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    plan = json.loads((root / 'reference/plan.json').read_text())
    assert re.fullmatch(r'[0-9a-f]{40}', plan['candidate'])
    assert plan['base'] == '938c5b94d96d5541a7272b46de3edd31d417fa8d'
    old = json.loads((root / 'reference/pr55-814-manifest.json').read_text())
    final = json.loads((root / 'lab/candidate-manifest.json').read_text())
    assert final['revision'] == plan['candidate'] and len(final['files']) == plan['candidate_blobs']
    assert set(final['files']) == set(old['files'])
    changed = sorted(name for name in old['files'] if old['files'][name] != final['files'][name])
    assert changed == sorted(plan['allowed_changes_since_814']) and len(changed) == 6
    assert all(name.startswith('tests/') for name in changed)
    workflow = root / '.github/workflows/pr55-full-regression-audit.yml'
    assert list((root / '.github/workflows').iterdir()) == [workflow]
    text = workflow.read_text()
    assert 'pull_request' not in text and 'workflow_dispatch' not in text and '${{ secrets.' not in text
    assert 'contents: read' in text and 'timeout-minutes: 60' in text
    assert re.findall(r'uses: ([^\s]+)', text) == [
        'actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683',
        'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02']
    probe = (root / 'scripts/batch_probe.py').read_text()
    assert 'split -n l/15 -d /tmp/tfiles.txt /tmp/tbatch_' in probe
    assert "'timeout', '--kill-after=30s', '15m', 'python', '-m', 'pytest'" in probe
    assert "'-x'" not in probe and "'--maxfail'" not in probe
    runner = (root / 'scripts/run_audit.py').read_text()
    assert "'--cpus', '1', '--memory', '3g', '--memory-swap', '3g', '--pids-limit', '512'" in runner
    assert 'ThreadPoolExecutor(max_workers=workers)' in runner
    assert "'resource_limits_disabled': False" in runner
    assert '12 * 1024**3' in runner and '11 * 1024**3' in runner and '4 * 1024**3' in runner
    print(json.dumps({'status': 'STATIC_CHECKS_PASS', 'candidate': plan['candidate'],
          'only_changed_test_files': changed, 'non_test_blobs_equal814': True,
          'all15_batches_without_fail_fast': True, 'app_or_Docker_executed': False}))


if __name__ == '__main__':
    main()
