"""Run the untouched CI fixture; capture metadata without patching app/test code."""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def tracked_snapshot(expected):
    actual, excluded = {}, []
    for name, digest in expected['files'].items():
        path = Path('/app') / name
        if path.is_file():
            observed = sha(path)
            assert observed == digest, name
            actual[name] = observed
        else:
            excluded.append(name)
    assert actual and 'tests/test_bbs_ui_file_quota.py' in actual
    return {'revision': expected['revision'], 'included_files': actual,
            'not_in_runtime_image': excluded,
            'scope': 'Every canonical tracked file present in the official Docker image; .dockerignore exclusions listed explicitly'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kind', choices=['base', 'candidate'], required=True)
    parser.add_argument('--label', required=True)
    parser.add_argument('--suite', choices=['quota', 'petscii'], default='quota')
    parser.add_argument('--diagnostic', action='store_true')
    args = parser.parse_args()
    assert Path.cwd() == Path('/app') and os.geteuid() == 0
    assert sorted(p.name for p in Path('/sys/class/net').iterdir()) == ['lo']
    assert not Path('/var/run/docker.sock').exists()
    assert os.environ.get('FLASK_ENV') == 'testing'
    expected = json.loads((Path('/lab/manifests') / (args.kind + '-manifest.json')).read_text())
    out = Path('/out')
    before = tracked_snapshot(expected)
    save(out / 'source-before.json', before)
    filename = 'test_bbs_ui_file_quota.py' if args.suite == 'quota' else 'test_petscii_file_download.py'
    selection = 'tests/' + filename
    if args.suite == 'petscii':
        selection += '::PetsciiFileDownloadTests::test_downloading_a_real_file_calls_send_file_with_xmodem'
    fixture = Path('/app/tests') / filename
    save(out / 'fixture-snapshot.json', {'sha256': sha(fixture), 'source': fixture.read_text(),
         'conftest_sha256': sha(Path('/app/tests/conftest.py')),
         'sudoers_sha256': sha(Path('/app/deploy/sudoers.anetbbs')),
         'original_fixture_modified': False, 'synthetic_payload_exported': False})
    command = ['python', '-m', 'pytest', selection, '-x', '-vv',
               '-o', 'faulthandler_timeout=120', '--junitxml=/out/focal.xml']
    environment = dict(os.environ)
    if args.diagnostic:
        command += ['-p', 'quota_observe']
        environment['PYTHONPATH'] = '/lab'
    started = time.monotonic()
    # First execution has no observer/plugin or PYTHONPATH override.
    with (out / 'pytest.log').open('wb') as stream:
        process = subprocess.run(command, env=environment, stdout=stream, stderr=subprocess.STDOUT)
    save(out / 'pytest-exit.json', {'exit_code': process.returncode, 'seconds': time.monotonic() - started,
         'command': command, 'diagnostic_observer': args.diagnostic,
         'FLASK_ENV': environment['FLASK_ENV'], 'PYTHONPATH': environment.get('PYTHONPATH')})
    # Metadata is collected in the parent after the real pytest subprocess has exited.
    sys.path.insert(0, '/app')
    import anetbbs
    import anetbbs.config
    import anetbbs.features.bbs_ui
    assert Path(anetbbs.__file__).resolve().is_relative_to(Path('/app/anetbbs'))
    assert Path(anetbbs.features.bbs_ui.__file__).resolve().is_relative_to(Path('/app/anetbbs'))
    packages = {dist.metadata['Name'].lower().replace('_', '-').replace('.', '-'): dist.version
                for dist in importlib.metadata.distributions()}
    metadata = {'python': platform.python_version(), 'packages': packages,
                'pip_freeze': subprocess.check_output(['python', '-m', 'pip', 'freeze'], text=True),
                'pip_check': subprocess.run(['python', '-m', 'pip', 'check'], capture_output=True, text=True).__dict__,
                'dpkg': subprocess.check_output(['dpkg-query', '-W', '-f=${Package}\t${Version}\n'], text=True),
                'source_paths': {'anetbbs': anetbbs.__file__, 'config': anetbbs.config.__file__,
                                 'bbs_ui': anetbbs.features.bbs_ui.__file__},
                'anetbbs_distribution_version': importlib.metadata.version('anetbbs'),
                'anetbbs_direct_url': importlib.metadata.distribution('anetbbs').read_text('direct_url.json'),
                'uid': os.geteuid(), 'cwd': str(Path.cwd()),
                'environment': {key: os.environ.get(key) for key in ('FLASK_ENV', 'ANETBBS_RUNTIME', 'PYTHONPATH', 'PYTHONUNBUFFERED')}}
    assert metadata['pip_check']['returncode'] == 0
    save(out / 'runtime-metadata.json', metadata)
    after = tracked_snapshot(expected)
    assert after == before, 'Tracked application/test source changed'
    save(out / 'source-after.json', after)
    save(out / 'probe-receipt.json', {'label': args.label, 'kind': args.kind,
         'revision': expected['revision'], 'pytest_exit': process.returncode,
         'source_tracked_unchanged': True, 'diagnostic_observer': args.diagnostic,
         'application_or_fixture_patched': False, 'production_contacted': False})
    raise SystemExit(process.returncode)


if __name__ == '__main__':
    main()
