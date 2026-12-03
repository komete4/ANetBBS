"""Run selected untouched final tests; isolate cross-FS payloads from evidence."""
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--kind', choices=['base', 'candidate'], required=True)
    parser.add_argument('--label', required=True)
    parser.add_argument('--main-overlay', action='store_true')
    parser.add_argument('selection', nargs='+')
    args = parser.parse_args()
    assert Path.cwd() == Path('/app') and os.geteuid() == 0
    assert sorted(p.name for p in Path('/sys/class/net').iterdir()) == ['lo']
    assert not Path('/var/run/docker.sock').exists() and os.environ.get('FLASK_ENV') == 'testing'
    evidence = Path('/evidence')
    plan = json.loads(Path('/lab/plan.json').read_text())
    manifest = json.loads((Path('/lab/manifests') / (args.kind + '-manifest.json')).read_text())
    expected = dict(manifest['files'])
    overlay = None
    if args.main_overlay:
        assert args.kind == 'base' and args.selection == plan['main_overlay_compatible_nodes']
        name = 'tests/test_bbs_ui_file_quota.py'
        final = json.loads(Path('/lab/manifests/candidate-manifest.json').read_text())
        overlay = {'file': name, 'base_sha256': expected[name], 'overlay_sha256': final['files'][name],
                   'scope': 'Only the final quota test file over original main; three compatible nodes, positive private-snapshot test excluded'}
        expected[name] = overlay['overlay_sha256']
    else:
        assert args.kind == 'candidate'

    def snapshot():
        included, absent = {}, []
        for name, digest in expected.items():
            path = Path('/app') / name
            if path.is_file():
                assert sha(path) == digest, name
                included[name] = digest
            else:
                absent.append(name)
        assert included and all(selection.split('::')[0] in included for selection in args.selection)
        return {'application_revision': manifest['revision'], 'included_files': included,
                'not_in_runtime_image': absent, 'documented_test_overlay': overlay}

    before = snapshot()
    save(evidence / 'source-before.json', before)
    devices = {'tmp': Path('/tmp').stat().st_dev, 'out': Path('/out').stat().st_dev,
               'evidence': evidence.stat().st_dev, 'output_writable': os.access('/out', os.W_OK)}
    save(evidence / 'filesystem-devices.json', devices)
    assert devices['tmp'] != devices['out'] and devices['output_writable']
    fixtures = {name: {'sha256': sha(Path('/app') / name), 'source': (Path('/app') / name).read_text()}
                for name in sorted({value.split('::')[0] for value in args.selection})}
    save(evidence / 'test-inputs.json', {'fixtures': fixtures, 'conftest_sha256': sha(Path('/app/tests/conftest.py')),
         'sudoers_sha256': sha(Path('/app/deploy/sudoers.anetbbs')), 'main_overlay': overlay})
    command = ['python', '-m', 'pytest', *args.selection, '-x', '-vv', '-o', 'faulthandler_timeout=120',
               '--junitxml=/evidence/results.xml']
    started = time.monotonic()
    with (evidence / 'pytest.log').open('wb') as stream:
        completed = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT)
    save(evidence / 'pytest-exit.json', {'command': command, 'exit_code': completed.returncode,
         'seconds': time.monotonic() - started, 'FLASK_ENV': os.environ['FLASK_ENV'],
         'PYTHONPATH': os.environ.get('PYTHONPATH'), 'ANETBBS_TEST_OUTPUT_DIR': os.environ.get('ANETBBS_TEST_OUTPUT_DIR')})
    # Metadata imports occur after the native pytest subprocess; no app-path override enters tests.
    sys.path.insert(0, '/app')
    import anetbbs
    import anetbbs.features.bbs_ui
    assert Path(anetbbs.__file__).resolve().is_relative_to(Path('/app/anetbbs'))
    assert Path(anetbbs.features.bbs_ui.__file__).resolve().is_relative_to(Path('/app/anetbbs'))
    check = subprocess.run(['python', '-m', 'pip', 'check'], capture_output=True, text=True)
    metadata = {'python': platform.python_version(),
                'packages': {dist.metadata['Name'].lower().replace('_', '-').replace('.', '-'): dist.version
                             for dist in importlib.metadata.distributions()},
                'pip_freeze': subprocess.check_output(['python', '-m', 'pip', 'freeze'], text=True),
                'pip_check': {'returncode': check.returncode, 'stdout': check.stdout, 'stderr': check.stderr},
                'dpkg': subprocess.check_output(['dpkg-query', '-W', '-f=${Package}\t${Version}\n'], text=True),
                'anetbbs_distribution_version': importlib.metadata.version('anetbbs'),
                'anetbbs_direct_url': importlib.metadata.distribution('anetbbs').read_text('direct_url.json'),
                'source_paths': {'anetbbs': anetbbs.__file__, 'bbs_ui': anetbbs.features.bbs_ui.__file__},
                'uid': os.geteuid(), 'cwd': str(Path.cwd())}
    save(evidence / 'runtime-metadata.json', metadata)
    assert check.returncode == 0
    after = snapshot()
    assert after == before, 'Tracked application/test source changed'
    save(evidence / 'source-after.json', after)
    save(evidence / 'probe-receipt.json', {'label': args.label, 'kind': args.kind,
         'application_revision': manifest['revision'], 'pytest_exit': completed.returncode,
         'source_tracked_unchanged': True, 'documented_main_test_overlay': overlay,
         'application_source_patched': False, 'payloads_exported': False,
         'cross_filesystem_precondition_verified': True})
    raise SystemExit(completed.returncode)


if __name__ == '__main__':
    main()
