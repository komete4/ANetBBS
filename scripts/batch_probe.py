"""One official-image batch, or the exact GNU batch listing; never patch tests."""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def cgroup_memory():
    result = {}
    for name in ('memory.events', 'memory.current', 'memory.peak', 'memory.max', 'cpu.stat', 'cpu.max', 'pids.current', 'pids.max',
                 'memory/memory.oom_control', 'memory/memory.max_usage_in_bytes', 'memory/memory.limit_in_bytes'):
        path = Path('/sys/fs/cgroup') / name
        try:
            result[name] = path.read_text().strip()
        except OSError:
            result[name] = None
    return result


def snapshot(expected):
    present, omitted = {}, []
    for name, digest in expected['files'].items():
        path = Path('/app') / name
        if path.is_file():
            observed = sha(path)
            if observed != digest:
                raise RuntimeError('Tracked source changed: ' + name)
            present[name] = observed
        else:
            omitted.append(name)
    assert present and 'tests/conftest.py' in present
    return {'revision': expected['revision'], 'included_files': present, 'dockerignored_or_absent': omitted}


def metadata():
    sys.path.insert(0, '/app')
    import anetbbs
    assert Path(anetbbs.__file__).resolve().is_relative_to(Path('/app/anetbbs'))
    check = subprocess.run(['python', '-m', 'pip', 'check'], capture_output=True, text=True, timeout=60)
    return {'python': platform.python_version(),
            'packages': {dist.metadata['Name'].lower().replace('_', '-').replace('.', '-'): dist.version
                         for dist in importlib.metadata.distributions()},
            'pip_freeze': subprocess.check_output(['python', '-m', 'pip', 'freeze'], text=True, timeout=60),
            'pip_check': {'returncode': check.returncode, 'stdout': check.stdout, 'stderr': check.stderr},
            'dpkg': subprocess.check_output(['dpkg-query', '-W', '-f=${Package}\t${Version}\n'], text=True, timeout=60),
            'anetbbs_distribution_version': importlib.metadata.version('anetbbs'),
            'anetbbs_direct_url': importlib.metadata.distribution('anetbbs').read_text('direct_url.json'),
            'source_path': anetbbs.__file__, 'uid': os.geteuid(), 'cwd': str(Path.cwd())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--list', action='store_true')
    parser.add_argument('--batch')
    args = parser.parse_args()
    assert Path.cwd() == Path('/app') and os.geteuid() == 0
    assert os.environ.get('FLASK_ENV') == 'testing' and not os.environ.get('PYTHONPATH')
    assert not os.environ.get('PYTEST_ADDOPTS'), 'Do not inherit hidden pytest fail-fast/deselection flags'
    assert sorted(p.name for p in Path('/sys/class/net').iterdir()) == ['lo']
    assert not Path('/var/run/docker.sock').exists() and not Path('/out').exists()
    evidence = Path('/evidence')
    expected = json.loads(Path('/lab/manifests/candidate-manifest.json').read_text())
    before = snapshot(expected)
    save(evidence / 'source-before.json', before)
    if args.list:
        command = ['bash', '-c', 'set -e; cd /app; ls tests/*.py > /tmp/tfiles.txt; split -n l/15 -d /tmp/tfiles.txt /tmp/tbatch_']
        subprocess.run(command, check=True)
        files = Path('/tmp/tfiles.txt').read_text().splitlines()
        batches = {path.name.rsplit('_', 1)[1]: path.read_text().splitlines()
                   for path in sorted(Path('/tmp').glob('tbatch_*'))}
        assert len(batches) == 15 and all(batches.values())
        assert [name for values in batches.values() for name in values] == files
        assert len(files) == len(set(files)) and all(name.startswith('tests/') and name.endswith('.py') for name in files)
        shutil.copyfile('/tmp/tfiles.txt', evidence / 'test-files.txt')
        save(evidence / 'batches.json', {'command': command, 'files': files, 'batches': batches})
        runtime = metadata()
        save(evidence / 'runtime-metadata.json', runtime)
        assert runtime['pip_check']['returncode'] == 0
        assert snapshot(expected) == before
        save(evidence / 'source-after.json', before)
        return
    assert args.batch is not None
    listing = json.loads(Path('/lab/batches.json').read_text())
    selections = listing['batches'][args.batch]
    command = ['timeout', '--kill-after=30s', '15m', 'python', '-m', 'pytest', *selections,
               '-vv', '-o', 'faulthandler_timeout=120', '--junitxml=/evidence/results.xml']
    memory_before = cgroup_memory()
    save(evidence / 'batch-start.json', {'batch': args.batch, 'selections': selections, 'command': command,
         'source_revision': expected['revision'], 'pytest_fail_fast_enabled': False,
         'out_mount_present': False, 'tmp_filesystem_device': Path('/tmp').stat().st_dev,
         'cgroup_memory_before': memory_before})
    started = time.monotonic()
    with (evidence / 'pytest.log').open('wb') as stream:
        completed = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT)
    elapsed = time.monotonic() - started
    post_errors = []
    try:
        after = snapshot(expected)
        assert after == before
        save(evidence / 'source-after.json', after)
    except Exception as error:
        post_errors.append({'check': 'tracked-source-after', 'type': type(error).__name__, 'message': str(error)})
    try:
        runtime = metadata()
        save(evidence / 'runtime-metadata.json', runtime)
        if runtime['pip_check']['returncode'] != 0:
            post_errors.append({'check': 'pip-check', 'message': runtime['pip_check']})
    except Exception as error:
        post_errors.append({'check': 'metadata-after', 'type': type(error).__name__, 'message': str(error)})
    timeout_exit = completed.returncode == 124 or (completed.returncode == 137 and elapsed >= 900)
    save(evidence / 'batch-receipt.json', {'batch': args.batch, 'revision': expected['revision'],
         'command': command, 'pytest_exit': completed.returncode, 'seconds': elapsed,
         'gnu_timeout_observed': timeout_exit, 'postcheck_errors': post_errors,
         'cgroup_memory_before': memory_before, 'cgroup_memory_after': cgroup_memory(),
         'tracked_source_unchanged': not any(row['check'] == 'tracked-source-after' for row in post_errors),
         'source_or_fixture_patched': False, 'production_contacted': False})
    # Preserve the real test/timeout code; a successful test run with a failed guard is not success.
    raise SystemExit(completed.returncode if completed.returncode else (2 if post_errors else 0))


if __name__ == '__main__':
    main()
