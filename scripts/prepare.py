"""Prepare one new GitHub-hosted-runner lab; no application phase is run here."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

BASE_IMAGE = 'python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64'
DOCKER = ['docker', '--host=unix:///var/run/docker.sock']


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--harness', required=True, type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    harness = args.harness.resolve()
    assert os.geteuid() == 0 and root.parent == Path('/var/tmp')
    assert re.fullmatch(r'gks-pr55-av-[0-9a-f]{8}', root.name) and not root.exists()
    os.umask(0o077)
    root.mkdir(mode=0o700)
    evidence = root / 'setup-evidence'
    evidence.mkdir()
    failure = None
    started = time.monotonic()

    def run(label, command, timeout):
        with (evidence / (label + '.log')).open('wb') as stream:
            print(json.dumps({'event': 'SETUP_START', 'step': label}), flush=True)
            result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
        print(json.dumps({'event': 'SETUP_DONE', 'step': label, 'exit': result.returncode}), flush=True)
        assert result.returncode == 0, label

    try:
        meminfo = Path('/proc/meminfo').read_text()
        total = int(re.search(r'^MemTotal:\s+(\d+)', meminfo, re.M)[1]) * 1024
        available = int(re.search(r'^MemAvailable:\s+(\d+)', meminfo, re.M)[1]) * 1024
        save(evidence / 'runner-capacity.json', {'meminfo': meminfo, 'memory_total_bytes': total,
             'memory_available_bytes': available, 'minimum_total_bytes': 6 * 1024**3,
             'runtime_cap_bytes': 3 * 1024**3, 'minimum_reserve_bytes': 1024**3,
             'disk_free_bytes': shutil.disk_usage(root).free,
             'runner_os': os.uname()._asdict() if hasattr(os.uname(), '_asdict') else list(os.uname()),
             'github': {key: os.environ.get(key) for key in ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT',
                        'GITHUB_SHA', 'GITHUB_REPOSITORY', 'GITHUB_REF', 'RUNNER_OS', 'RUNNER_ARCH')}})
        assert total >= 6 * 1024**3 and available > 4 * 1024**3
        assert shutil.disk_usage(root).free > 4 * 1024**3
        frozen = json.loads((harness / 'reference/frozen-scripts.json').read_text())
        lab = root / 'lab'
        lab.mkdir()
        for name, digest in frozen.items():
            assert sha(harness / 'lab' / name) == digest, name
            shutil.copyfile(harness / 'lab' / name, lab / name)
        for kind in ('base', 'candidate'):
            shutil.copyfile(harness / 'lab' / (kind + '-manifest.json'), lab / (kind + '-manifest.json'))
        shutil.copyfile(harness / 'scripts/controller.py', lab / 'controller.py')
        run('canonical-source-export', [sys.executable, str(harness / 'scripts/export_sources.py'),
             '--root', str(root), '--harness', str(harness)], 420)
        build = root / 'build'
        build.mkdir()
        for name in ('requirements.txt', 'requirements-dev.txt'):
            shutil.copyfile(root / 'source/candidate' / name, build / name)
        for name in ('Dockerfile', 'python-requirements-frozen.txt'):
            shutil.copyfile(harness / 'reference' / name, build / name)
        tag = root.name + ':runtime'
        run('image-build', DOCKER + ['build', '--progress=plain', '--build-arg', 'BASE_IMAGE=' + BASE_IMAGE,
             '--label', 'gks.pr55.environment=' + root.name, '-t', tag, str(build)], 720)
        image_info = json.loads(subprocess.check_output(DOCKER + ['image', 'inspect', tag], text=True))[0]
        image = image_info['Id']
        assert re.fullmatch(r'sha256:[0-9a-f]{64}', image)
        save(evidence / 'image-inspect.json', image_info)
        save(evidence / 'image-build-inputs.json', {'base_image': BASE_IMAGE,
             'inputs': {path.name: sha(path) for path in build.iterdir()},
             'new_image': image, 'historical_maia_image_reused': False,
             'python_dependency_lock': 'Historical 74-package freeze, checked against exact candidate requirements-dev.txt'})
        signatures = root / 'signatures'
        signatures.mkdir(mode=0o755)
        signatures.chmod(0o755)  # Host umask is 077; UID1000 verification needs traversal.
        config = root / 'freshclam.conf'
        shutil.copyfile(harness / 'reference/freshclam.conf', config)
        config.chmod(0o644)
        updater = root.name + '-official-update'
        try:
            run('official-freshclam', DOCKER + ['run', '--name', updater,
                 '--label', 'gks.pr55.environment=' + root.name,
                 '--network', 'bridge', '--read-only', '--memory', '3g', '--memory-swap', '3g',
                 '--cpus', '1', '--pids-limit', '128', '--cap-drop', 'ALL', '--cap-add', 'SETGID',
                 '--security-opt', 'no-new-privileges', '--tmpfs', '/tmp:rw,noexec,nosuid,size=128m',
                 '--mount', f'type=bind,src={signatures},dst=/var/lib/clamav',
                 '--mount', f'type=bind,src={config},dst=/etc/clamav/lab-freshclam.conf,readonly',
                 '--entrypoint', 'freshclam', image, '--config-file=/etc/clamav/lab-freshclam.conf',
                 '--stdout', '--verbose'], 480)
        finally:
            query = subprocess.run(DOCKER + ['inspect', updater], capture_output=True, text=True)
            if query.returncode == 0:
                info = json.loads(query.stdout)[0]
                assert info['Config']['Labels']['gks.pr55.environment'] == root.name
                if info['State']['Running']:
                    subprocess.run(DOCKER + ['kill', '--signal', 'KILL', updater], check=True, capture_output=True)
                    subprocess.run(DOCKER + ['wait', updater], check=True, capture_output=True, timeout=30)
                info = json.loads(subprocess.check_output(DOCKER + ['inspect', updater], text=True))[0]
                save(evidence / 'official-freshclam-inspect.json', info)
                subprocess.run(DOCKER + ['rm', updater], check=True, capture_output=True)
        databases = {}
        allowed = {'main.cvd', 'daily.cvd', 'bytecode.cvd'}
        assert {p.name for p in signatures.iterdir() if p.name != 'freshclam.dat'} == allowed
        for path in signatures.iterdir():
            assert path.is_file() and not path.is_symlink()
            path.chmod(0o644)
            if path.name in allowed:
                databases[path.name] = {'sha256': sha(path), 'bytes': path.stat().st_size}
        common = DOCKER + ['run', '--rm', '--label', 'gks.pr55.environment=' + root.name,
                 '--network', 'none', '--user', '1000:1000', '--read-only',
                 '--memory', '3g', '--memory-swap', '3g', '--cpus', '1', '--pids-limit', '128',
                 '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                 '--tmpfs', '/tmp:rw,noexec,nosuid,size=128m,uid=1000,gid=1000',
                 '--mount', f'type=bind,src={signatures},dst=/var/lib/clamav,readonly']
        run('stock-database-verification', common + ['--entrypoint', 'python', image, '-c',
             "import json,subprocess; from pathlib import Path; "
             "rows={p.name:subprocess.check_output(['sigtool','--info',str(p)],text=True) "
             "for p in sorted(Path('/var/lib/clamav').glob('*.cvd'))}; "
             "assert all('Verification OK' in value for value in rows.values()); print(json.dumps(rows,indent=2))"], 180)
        run('runtime-versions', common + ['--entrypoint', 'python', image, '-c',
             "import hashlib,json,platform,subprocess; from pathlib import Path; "
             "print(json.dumps({'python':platform.python_version(),'clamscan_sha256':hashlib.sha256(Path('/usr/bin/clamscan').read_bytes()).hexdigest()})); "
             "subprocess.run(['clamscan','--version'],check=True); "
             "subprocess.run(['dpkg-query','-W','clamav','clamav-base','clamav-freshclam','libclamav12'],check=True); "
             "subprocess.run(['python','-m','pip','freeze'],check=True); "
             "subprocess.run(['python','-m','pip','check'],check=True)"], 90)
        scripts = {path.name: sha(path) for path in lab.iterdir() if path.is_file()}
        plan = {'candidate': '81440b7842d1ba53ca8ec78bf1632109e5fb360f',
                'base': '938c5b94d96d5541a7272b46de3edd31d417fa8d', 'image': image,
                'scratch': str(root), 'prefix': root.name, 'attempt': 'attempt-' + os.urandom(4).hex(),
                'scripts': scripts, 'stock_databases': databases, 'runtime_memory_bytes': 3 * 1024**3,
                'runtime_difference': 'New GitHub-hosted image and 3GiB cap; exact app sources and four lab scripts unchanged',
                'scanner_timeout_seconds': 180, 'accept_phase_timeout_seconds': 1100}
        save(lab / 'execution-plan.json', plan)
        save(evidence / 'execution-plan.json', plan)
        save(evidence / 'frozen-scripts.json', frozen)
    except Exception as error:
        failure = {'type': type(error).__name__, 'message': str(error)}
        raise
    finally:
        save(evidence / 'preparation-receipt.json', {'result': 'FAIL' if failure else 'PREPARED',
             'error': failure, 'seconds': time.monotonic() - started, 'application_phases_started': False,
             'production_contacted': False})


if __name__ == '__main__':
    main()
