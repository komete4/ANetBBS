"""Validate the frozen contrast boundaries without running app code or Docker."""
import ast
import json
from pathlib import Path
import re


def main():
    root = Path(__file__).resolve().parents[1]
    for path in root.glob('scripts/*.py'):
        ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    workflow = root / '.github/workflows/pr55-terminal-quota-contrast.yml'
    assert list((root / '.github/workflows').iterdir()) == [workflow]
    text = workflow.read_text(encoding='utf-8')
    assert 'pull_request' not in text and 'workflow_dispatch' not in text and '${{ secrets.' not in text
    assert 'contents: read' in text and 'timeout-minutes: 30' in text
    actions = re.findall(r'uses: ([^\s]+)', text)
    assert actions == ['actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683',
                       'actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02']
    manifests = {kind: json.loads((root / 'lab' / (kind + '-manifest.json')).read_text())
                 for kind in ('base', 'candidate')}
    assert manifests['base']['revision'] == '938c5b94d96d5541a7272b46de3edd31d417fa8d'
    assert manifests['candidate']['revision'] == '81440b7842d1ba53ca8ec78bf1632109e5fb360f'
    for name in ('tests/test_bbs_ui_file_quota.py', 'tests/test_petscii_file_download.py',
                 'tests/conftest.py', 'docker/Dockerfile', '.github/workflows/docker-build.yml',
                 '.dockerignore', 'setup.py', 'requirements.txt', 'requirements-docker.txt',
                 'deploy/sudoers.anetbbs'):
        assert manifests['base']['files'][name] == manifests['candidate']['files'][name], name
    expected = json.loads((root / 'reference/historical-ci-packages.json').read_text())
    assert len(expected['packages']) == 70 and expected['python'] == '3.12.16'
    print(json.dumps({'status': 'STATIC_CHECKS_PASS', 'single_workflow': True,
          'official_recipe_and_original_fixtures_identical': True,
          'historical_observed_package_versions': len(expected['packages']),
          'app_or_Docker_executed': False}))


if __name__ == '__main__':
    main()
