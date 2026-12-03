"""Fail closed until the exact final commit and complete manifests are locked."""
import argparse
import ast
import json
from pathlib import Path
import re


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--allow-pending', action='store_true', help='Design review only, never used in Actions')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    for path in root.glob('scripts/*.py'):
        ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    workflow = root / '.github/workflows/pr55-final-quota-moderation.yml'
    assert list((root / '.github/workflows').iterdir()) == [workflow]
    text = workflow.read_text(encoding='utf-8')
    assert 'pull_request' not in text and 'workflow_dispatch' not in text and '${{ secrets.' not in text
    assert 'contents: read' in text and 'timeout-minutes: 30' in text and '--allow-pending' not in text
    assert re.findall(r'uses: ([^\s]+)', text) == [
        'actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683',
        'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02']
    plan = json.loads((root / 'reference/plan.json').read_text())
    assert plan['base'] == '938c5b94d96d5541a7272b46de3edd31d417fa8d'
    assert len(plan['main_overlay_compatible_nodes']) == 3
    assert not any('allowed_under_quota' in value for value in plan['main_overlay_compatible_nodes'])
    assert plan['required_moderation_nodes'] == [
        'test_terminal_cannot_send_a_pending_private_payload[single]',
        'test_terminal_cannot_send_a_pending_private_payload[batch]',
        'test_cross_filesystem_approval_and_rollback_preserve_public_bytes']
    final = json.loads((root / 'lab/candidate-manifest.json').read_text())
    if not re.fullmatch(r'[0-9a-f]{40}', plan['candidate']):
        assert args.allow_pending and final['revision'] == 'PENDING_PARENT_FINAL_COMMIT' and not final['files']
        print(json.dumps({'status': 'DESIGN_ONLY_PENDING_FINAL_SHA', 'runnable': False}))
        return
    assert final['revision'] == plan['candidate'] and len(final['files']) == plan['candidate_blobs']
    old = json.loads((root / 'reference/pr55-814-manifest.json').read_text())
    assert old['revision'] == '81440b7842d1ba53ca8ec78bf1632109e5fb360f'
    assert set(final['files']) == set(old['files'])
    changed = sorted(name for name in old['files'] if old['files'][name] != final['files'][name])
    assert changed == sorted(plan['allowed_changes_since_814'])
    assert all(name.startswith('tests/') for name in changed)
    base = json.loads((root / 'lab/base-manifest.json').read_text())
    assert base['revision'] == plan['base'] and len(base['files']) == plan['base_blobs']
    for file in plan['candidate_focal_files'] + plan['candidate_moderation_files']:
        assert file in final['files']
    print(json.dumps({'status': 'STATIC_CHECKS_PASS', 'final_revision': plan['candidate'],
          'only_changes_since814': changed, 'non_test_blobs_equal814': True,
          'candidate_focal_files': len(plan['candidate_focal_files']),
          'candidate_moderation_files': len(plan['candidate_moderation_files']),
          'main_overlay_nodes': len(plan['main_overlay_compatible_nodes']), 'app_or_Docker_executed': False}))


if __name__ == '__main__':
    main()
