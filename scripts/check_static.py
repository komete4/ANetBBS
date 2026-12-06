"""Check only harness syntax and locked contracts; never import the application."""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--allow-pending', action='store_true', help='Preparation check only, never workload authorization')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    for path in root.joinpath('scripts').glob('*.py'):
        ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    plan = json.loads((root / 'reference/plan.json').read_text())
    assert plan['schema'] == '938c5b94d96d5541a7272b46de3edd31d417fa8d'
    assert plan['control'] == '2f0920199550d20ff5a57df0f74e5466eb193a82'
    kinds = ['schema', 'control']
    if plan['candidate'] == 'PENDING':
        assert args.allow_pending, 'Final committed source required before running any workload'
        assert not (root / 'lab/candidate-manifest.json').exists()
    else:
        assert re.fullmatch(r'[0-9a-f]{40}', plan['candidate'])
        kinds.append('candidate')
    for kind in kinds:
        manifest = json.loads((root / 'lab' / (kind + '-manifest.json')).read_text())
        assert manifest['revision'] == plan[kind] and len(manifest['files']) == plan[kind + '_blobs']
        assert all(re.fullmatch(r'[0-9a-f]{64}', value) for value in manifest['files'].values())
        if kind == 'candidate':
            assert all(name in manifest['files'] for name in plan['regression_files'])
    assert len(set(plan['regression_files'])) == len(plan['regression_files'])
    assert plan['install_ClamAV'] is False and plan['strict_ClamAV_required'] is False
    acceptance = (root / 'scripts/acceptance.py').read_text()
    common = (root / 'scripts/common.py').read_text()
    assert 'drop_all(' not in acceptance + common
    assert "app = create_app('production')" in common
    assert 'sqlite3.SQLITE_CREATE_TABLE' in common and "first == '_anetbbs_file_queue_migration'" in common
    assert "assert 'CLAMSCAN_PATH' not in os.environ" in acceptance
    assert "shutil.which('clamscan') is None" in acceptance
    assert 'scan_path(str(' in acceptance and 'scanner.scanner_available is False' in acceptance
    workflow = root / '.github/workflows/pr55-review-linux.yml'
    assert list(root.joinpath('.github/workflows').iterdir()) == [workflow]
    text = workflow.read_text()
    assert 'pull_request' not in text and 'workflow_dispatch' not in text and '${{ secrets.' not in text
    assert 'contents: read' in text and 'timeout-minutes: 30' in text
    assert re.findall(r'uses: ([^\s]+)', text) == [
        'actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683',
        'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02']
    hashes = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
              for directory in ('scripts', 'reference', '.github') for p in (root / directory).rglob('*') if p.is_file()}
    print(json.dumps({'status': 'PREPARATION_ONLY_PASS' if plan['candidate'] == 'PENDING' else 'STATIC_CHECKS_PASS',
                     'candidate': plan['candidate'], 'regression_files': len(plan['regression_files']),
                     'application_or_Docker_executed': False, 'files': hashes}))


if __name__ == '__main__':
    main()
