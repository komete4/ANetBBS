"""Offline grammar/contracts only; no app imports, Docker, tests or scanning."""
import argparse
import ast
import json
from pathlib import Path
import re

parser = argparse.ArgumentParser()
parser.add_argument('--root', type=Path, required=True)
args = parser.parse_args()
root = args.root.resolve()
plan = json.loads((root / 'tail-plan.json').read_text())
assert re.fullmatch('[0-9a-f]{40}', plan['source_sha'])
assert plan['source_sha'] == '17d06777bd1ab50bb1eb3a102d56a715fbfa0076'
assert plan['base_sha'] == '5d932efcbed89fa57fa42ce440afe12f3e633b41'
assert plan['candidate_letters'] == list('rstuvwxyz')
for path in (root / 'lab_tail').glob('*.py'):
    ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
probe = (root / 'lab_tail/probe.py').read_text()
assert '"-x"' not in probe and "'--maxfail=" not in probe
assert "'-x' not in command" in probe
runner = (root / 'lab_tail/run_tail.py').read_text()
assert "'-e', 'FLASK_ENV=testing'" in runner
assert 'docker.sock,dst' not in runner and '${{ secrets.' not in runner
assert 'No --target' in runner and 'docker/Dockerfile' in runner
workflow = (root / '.github/workflows/gks-tail-regressions.yml').read_text()
assert 'persist-credentials: false' in workflow and 'contents: read' in workflow
assert '${{ secrets.' not in workflow
assert 'komete4/ANetBBS' in workflow
print('PASS: offline grammar/source pins/no-x/default official recipe/public-only workflow')
