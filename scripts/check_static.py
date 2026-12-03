"""Fail before setup if any frozen script or event boundary was changed."""
import ast
import hashlib
import json
from pathlib import Path
import re


def main():
    root = Path(__file__).resolve().parents[1]
    expected = json.loads((root / 'reference/frozen-scripts.json').read_text())
    assert set(expected) == {'app_phase.py', 'common.py', 'migration_phase.py', 'observe_clamscan.py'}
    for name, digest in expected.items():
        assert hashlib.sha256((root / 'lab' / name).read_bytes()).hexdigest() == digest, name
    for path in [*root.glob('lab/*.py'), *root.glob('scripts/*.py')]:
        ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    workflow = root / '.github/workflows/pr55-migration-clamav-lab.yml'
    assert list((root / '.github/workflows').iterdir()) == [workflow]
    text = workflow.read_text(encoding='utf-8')
    assert 'pull_request' not in text and 'workflow_dispatch' not in text
    assert '${{ secrets.' not in text and 'contents: read' in text
    assert 'timeout-minutes: 30' in text and 'cancel-in-progress: false' in text
    actions = re.findall(r'uses: ([^\s]+)', text)
    assert actions == ['actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683',
                       'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02']
    for kind, revision, count in [('base', '938c5b94d96d5541a7272b46de3edd31d417fa8d', 2584),
                                  ('candidate', '81440b7842d1ba53ca8ec78bf1632109e5fb360f', 2593)]:
        manifest = json.loads((root / 'lab' / (kind + '-manifest.json')).read_text())
        assert manifest['revision'] == revision and len(manifest['files']) == count
    controller = (root / 'scripts/controller.py').read_text(encoding='utf-8')
    assert "'--memory','3g','--memory-swap','3g'" in controller
    assert "'--scan-timeout','180'],1100)" in controller
    assert 'available>4*1024**3' in controller and 'total>=6*1024**3' in controller
    print(json.dumps({'status': 'STATIC_CHECKS_PASS', 'frozen_scripts': expected,
                      'app_runtime_executed': False, 'workflow_count': 1}))


if __name__ == '__main__':
    main()
