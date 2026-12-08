"""One public-code test group in the unchanged official default image."""
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

sys.dont_write_bytecode = True
ROOT = Path('/app')
EVIDENCE = Path('/evidence')


def write(name, value):
    (EVIDENCE / name).write_text(json.dumps(value, indent=2) + '\n')


def ignored(path, patterns):
    parts = path.split('/')
    return any(len(pattern.split('/')) <= len(parts) and all(fnmatch.fnmatchcase(a, b)
        for a, b in zip(parts, pattern.split('/'))) for pattern in patterns)


def snapshot(manifest, verify_git):
    patterns = [p.strip().rstrip('/') for p in (ROOT / '.dockerignore').read_text().splitlines()
                if p.strip() and not p.lstrip().startswith('#')]
    assert not any(p.startswith('!') or '**' in p for p in patterns)
    state = {}
    for name, item in manifest['files'].items():
        file = ROOT / name
        if ignored(name, patterns):
            # The official CI supplies this one excluded template read-only.
            if name != 'deploy/sudoers.anetbbs':
                assert not file.exists(), name
                continue
        assert file.is_file() and not file.is_symlink(), name
        digest = hashlib.sha256(file.read_bytes()).hexdigest()
        if verify_git:
            assert digest == item['SHA256'], name
        state[name] = {'sha256': digest, 'mode': stat.S_IMODE(file.stat().st_mode)}
    return state


def main():
    manifest = json.loads(Path('/lab/active-manifest.json').read_text())
    selection = json.loads(Path('/lab/active-selection.json').read_text())
    assert os.geteuid() == 0, 'Match the official CI image default root user'
    assert os.environ.get('FLASK_ENV') == 'testing'
    assert not (ROOT / '.env').exists() and not any((ROOT / 'data').iterdir())
    assert not Path('/var/run/docker.sock').exists()
    assert selection and all(value.startswith('tests/test_') for value in selection)
    before = snapshot(manifest, True)
    write('source-before.json', before)
    packages = {'python': sys.version,
        'pip': subprocess.check_output([sys.executable, '-m', 'pip', 'freeze', '--all'], text=True).splitlines(),
        'dpkg': subprocess.check_output(['dpkg-query', '-W', '-f', '${Package}\t${Version}\n'], text=True).splitlines()}
    write('packages.json', packages)
    command = [sys.executable, '-m', 'pytest', *selection, '-vv', '-o', 'faulthandler_timeout=120',
               '--junitxml=/evidence/results.xml']
    assert '-x' not in command and '--maxfail' not in ' '.join(command)
    start = time.monotonic()
    result = {'status': 'FAIL_INFRA', 'selection': selection, 'command': command,
              'source_revision': manifest['revision'], 'external_timeout': False}
    try:
        completed = subprocess.run(command, cwd=ROOT, timeout=600)
        result['pytest_exit_code'] = completed.returncode
        result['status'] = 'PASS' if completed.returncode == 0 else 'TEST_FAILURES'
    except subprocess.TimeoutExpired:
        result.update(status='FAIL_TIMEOUT', external_timeout=True)
    finally:
        after = snapshot(manifest, False)
        write('source-after.json', after)
        assert before == after, 'A tracked source byte/mode changed during tests'
        result['tracked_source_bytes_and_modes_unchanged'] = True
        result['elapsed_seconds'] = time.monotonic() - start
        write('phase-result.json', result)
    return 0 if result['status'] == 'PASS' else 1


if __name__ == '__main__':
    raise SystemExit(main())
