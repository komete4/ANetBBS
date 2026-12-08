"""Offline checks; no Docker, scanner, application or network execution."""
import argparse
import ast
import json
from pathlib import Path
import re


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True, type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    plan = json.loads((root / 'plan.json').read_text(encoding='utf-8'))
    assert plan['source_sha'] == 'CANDIDATE_PENDING' or re.fullmatch('[0-9a-f]{40}', plan['source_sha'])
    assert plan['source_repository'] == 'https://github.com/komete4/ANetBBS.git'
    assert plan['target'] == 'k4-web' and plan['platform'] == 'linux/amd64'
    assert plan['branch'] == 'codex/lab-gks-source-build-20261208'
    for file in (root / 'scripts').glob('*.py'):
        compile(file.read_text(encoding='utf-8'), str(file), 'exec')
    tree = ast.parse((root / 'scripts/build_source.py').read_text(encoding='utf-8'))
    constants = {n.targets[0].id: ast.literal_eval(n.value) for n in tree.body
                 if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                 and n.targets[0].id in {'ALLOWED_BASES', 'SOURCE_REPOSITORY', 'PROBE'}}
    assert constants['ALLOWED_BASES'] == {'python:3.12-slim-trixie', 'docker:29-cli'}
    compile(constants['PROBE'], '<container_probe>', 'exec')
    workflow = (root / '.github/workflows/gks-source-build.yml').read_text(encoding='utf-8')
    for pin in ['11bd71901bbe5b1630ceea73d27597364c9af683', 'ea165f8d65b6e75b540449e92b4886f43607fa02']:
        assert pin in workflow
    assert 'contents: read' in workflow and 'persist-credentials: false' in workflow
    assert 'github.repository == \'komete4/ANetBBS\'' in workflow
    assert '${{ secrets.' not in workflow and 'docker.sock' not in workflow
    print('PASS: offline Python/embedded probe/plan/workflow contracts; no build or runtime acceptance claim')


if __name__ == '__main__':
    main()
