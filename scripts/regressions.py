"""One fresh pytest process, complete canonical source guards and synthetic outputs."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys

from common import guard, load, save, source_guard


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('selection')
    parser.add_argument('--kind', choices=['candidate', 'control'], default='candidate')
    args = parser.parse_args()
    guard()
    if load('/lab/plan.json').get('continuation_tmp_exec'):
        isolation = load('/evidence/runtime-isolation.json')
        assert any(row['target'] == '/tmp' and row['filesystem'] == 'tmpfs' and
                   'noexec' not in row['options'].split(',') for row in isolation['mounts'])
    from importlib.metadata import distributions
    save('runtime-packages.json', {item.metadata['Name']: item.version for item in distributions()})
    assert args.selection in load('/lab/plan.json')['regression_files']
    source = source_guard(args.kind)
    assert Path('/tmp').stat().st_dev != Path('/state').stat().st_dev
    worktree = Path('/state/worktree')
    shutil.copytree('/source', worktree)
    expected = load('/lab/' + args.kind + '-manifest.json')['files']
    from common import sha
    copied = {name: sha(worktree / name) for name in expected}
    assert copied == expected
    modes = load('/lab/' + args.kind + '-git-blobs.json')['files']
    assert all((worktree / name).stat().st_mode & 0o777 == int(row['mode'], 8) & 0o777 for name, row in modes.items())
    Path('/state/test-output').mkdir()
    environment = dict(os.environ, PYTHONPATH=str(worktree), PYTHONDONTWRITEBYTECODE='1',
                       FLASK_ENV='testing', ANETBBS_TEST_RUNTIME_DIR='/state/test-runtime',
                       ANETBBS_TEST_OUTPUT_DIR='/state/test-output', PYTEST_ADDOPTS='')
    command = [sys.executable, '-m', 'pytest', '-q', str(worktree / args.selection),
               '-o', 'faulthandler_timeout=120', '--junitxml=/evidence/results.xml']
    completed = subprocess.run(command, cwd=worktree, env=environment, timeout=180, check=False)
    assert {name: sha(worktree / name) for name in expected} == expected
    assert all((worktree / name).stat().st_mode & 0o777 == int(row['mode'], 8) & 0o777 for name, row in modes.items())
    unchanged = source_guard(args.kind) == source
    save('probe-receipt.json', {'status': 'PASS' if completed.returncode == 0 else 'FAIL',
         'source': source, 'source_unchanged': unchanged, 'pytest_exit': completed.returncode,
         'command': command, 'cross_filesystem_real': True, 'synthetic_private_worktree': True,
         'all_tracked_worktree_blobs_unchanged': True, 'read_only_master_source_unchanged': unchanged})
    raise SystemExit(completed.returncode)


if __name__ == '__main__':
    main()
