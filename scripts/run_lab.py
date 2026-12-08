"""Run exact-source PR58 browser acceptance and native regression containers."""
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET


DOCKER = ['docker', '--host=unix:///var/run/docker.sock']
OWNER = 'pr58.watchdog.owner'
PINNED_CONTEXTS = {
    'python:3.12-slim-trixie': 'docker-image://python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016',
    'docker:29-cli': 'docker-image://docker:29-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25',
}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def probe():
    parser = argparse.ArgumentParser()
    parser.add_argument('--probe', action='store_true')
    parser.add_argument('--kind', choices=['base', 'candidate'], required=True)
    parser.add_argument('--label', required=True)
    parser.add_argument('--browser-mode', choices=['baseline', 'candidate'])
    parser.add_argument('--selection')
    args = parser.parse_args()
    assert Path.cwd() == Path('/app') and os.geteuid() == 0
    assert sorted(p.name for p in Path('/sys/class/net').iterdir()) == ['lo']
    assert not Path('/var/run/docker.sock').exists()
    assert bool(args.browser_mode) != bool(args.selection)
    evidence = Path('/evidence')
    manifest = json.loads((Path('/lab/manifests') / (args.kind + '-manifest.json')).read_text())
    plan = json.loads(Path('/lab/plan.json').read_text())
    assert manifest['revision'] == plan[args.kind]

    def snapshot():
        included, absent = {}, []
        for name, digest in manifest['files'].items():
            path = Path('/app') / name
            if path.is_file():
                assert sha(path) == digest, name
                included[name] = digest
            else:
                absent.append(name)
        required = ['deploy/serve.py', 'anetbbs/web_shutdown.py', 'anetbbs/config.py',
                    'anetbbs/mail/smtp_server.py', 'tests/conftest.py']
        if args.selection:
            required.append(args.selection)
        assert all(name in included for name in required), required
        return {'application_revision': manifest['revision'], 'included_files': included,
                'not_in_runtime_image': absent, 'test_or_application_overlay': False}

    before = snapshot()
    save(evidence / 'source-before.json', before)
    assets = json.loads(Path('/lab/assets-manifest.json').read_text())
    observed_assets = {}
    for record in assets['assets'].values():
        path = Path('/lab/assets') / record['file']
        assert path.stat().st_size == record['bytes'] and sha(path) == record['sha256']
        observed_assets[record['file']] = record['sha256']
    save(evidence / 'assets-before.json', observed_assets)
    check = subprocess.run(['/usr/local/bin/python', '-m', 'pip', 'check'], capture_output=True, text=True)
    metadata = {'python': platform.python_version(), 'executable': sys.executable,
                'packages': {dist.metadata['Name'].lower().replace('_', '-').replace('.', '-'): dist.version
                             for dist in importlib.metadata.distributions()},
                'pip_freeze': subprocess.check_output(['/usr/local/bin/python', '-m', 'pip', 'freeze'], text=True),
                'pip_check': {'returncode': check.returncode, 'stdout': check.stdout, 'stderr': check.stderr},
                'dpkg': subprocess.check_output(['dpkg-query', '-W', '-f=${Package}\t${Version}\n'], text=True),
                'uid': os.geteuid(), 'cwd': str(Path.cwd()),
                'playwright_environment': json.loads(subprocess.check_output([
                    '/opt/playwright/bin/python', '-c',
                    'import importlib.metadata as m,json,sys; print(json.dumps({"executable":sys.executable,"packages":{d.metadata["Name"]:d.version for d in m.distributions()}}))'
                ], text=True))}
    process_status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    mounts = [{'target': row.split()[1], 'filesystem': row.split()[2], 'options': row.split()[3]}
              for row in Path('/proc/self/mounts').read_text().splitlines() if row.split()[1] in ('/', '/tmp', '/lab', '/state', '/evidence')]
    metadata['runtime_isolation'] = {'uid': os.geteuid(), 'gid': os.getegid(),
        'CapEff': process_status['CapEff'].strip(), 'CapBnd': process_status['CapBnd'].strip(),
        'NoNewPrivs': process_status['NoNewPrivs'].strip(), 'mounts': mounts}
    actual_tmp = next(row for row in mounts if row['target'] == '/tmp')
    assert actual_tmp['filesystem'] == 'tmpfs' and 'noexec' not in actual_tmp['options'].split(',')
    save(evidence / 'runtime-metadata.json', metadata)
    assert check.returncode == 0
    assert metadata['playwright_environment']['packages']['playwright'] == plan['playwright_version']
    if args.browser_mode:
        assert (args.kind, args.browser_mode) in (('base', 'baseline'), ('candidate', 'candidate'))
        command = ['/opt/playwright/bin/python', '/lab/browser_trial.py', '--mode', args.browser_mode]
    else:
        assert args.kind == 'candidate' and args.selection in plan['regression_files']
        assert os.environ.get('FLASK_ENV') == 'testing'
        command = ['/usr/local/bin/python', '-m', 'pytest', args.selection, '-x', '-vv',
                   '-o', 'faulthandler_timeout=120', '--junitxml=/evidence/results.xml']
    started = time.monotonic()
    with (evidence / 'driver.log').open('wb') as stream:
        completed = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT)
    save(evidence / 'driver-exit.json', {'command': command, 'exit_code': completed.returncode,
         'elapsed_seconds': time.monotonic() - started, 'application_revision': manifest['revision'],
         'browser_mode': args.browser_mode, 'selection': args.selection})
    after = snapshot()
    assert after == before, 'Tracked source changed in runtime image'
    save(evidence / 'source-after.json', after)
    for record in assets['assets'].values():
        assert sha(Path('/lab/assets') / record['file']) == record['sha256']
    save(evidence / 'assets-after.json', observed_assets)
    save(evidence / 'probe-receipt.json', {'status': 'PASS' if completed.returncode == 0 else 'FAIL',
         'source_tracked_unchanged': True, 'assets_unchanged': True, 'exit_code': completed.returncode,
         'application_revision': manifest['revision'], 'application_source_patched': False,
         'runtime_state_exported': False})
    raise SystemExit(completed.returncode)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--harness', required=True, type=Path)
    args = parser.parse_args()
    root, harness = args.root.resolve(), args.harness.resolve()
    assert os.geteuid() == 0 and root.parent == Path('/var/tmp')
    assert re.fullmatch(r'pr58-watchdog-current-main-[0-9a-f]{8}', root.name) and not root.exists()
    plan = json.loads((harness / 'reference/plan.json').read_text())
    assert plan['base'] == '5d932efcbed89fa57fa42ce440afe12f3e633b41'
    assert plan['candidate'] == 'f93afe6167eec833ec8774285c694a5b95b2e5a1'
    assert re.fullmatch(r'[0-9a-f]{40}', plan['candidate'])
    assert plan['graceful_deadline_seconds'] == 15 and plan['maximum_exit_elapsed_seconds'] == 15
    assert plan['watchdog_seconds'] == 20 and plan['forced_deadline_expected_exit'] == 1
    assert plan['run_baseline_functional_control'] is True
    assert len(set(plan['regression_files'])) == len(plan['regression_files'])
    os.umask(0o077)
    root.mkdir(mode=0o700)
    evidence, runtime = root / 'evidence', root / 'runtime-state'
    evidence.mkdir()
    runtime.mkdir()
    started = time.monotonic()
    phases, error, result = [], None, 'NOT_COMPLETED'
    lab_expected = None

    def timeout(limit):
        left = 1500 - (time.monotonic() - started)
        assert left > 20, '25-minute internal budget exhausted; collection remains separate'
        return min(limit, left - 10)

    def capacity(label):
        info = Path('/proc/meminfo').read_text()
        total = int(re.search(r'^MemTotal:\s+(\d+)', info, re.M)[1]) * 1024
        available = int(re.search(r'^MemAvailable:\s+(\d+)', info, re.M)[1]) * 1024
        free = shutil.disk_usage(root).free
        save(evidence / ('capacity-' + label + '.json'), {'total_bytes': total,
             'available_bytes': available, 'disk_free_bytes': free})
        assert total >= 6 * 1024**3 and available > 4 * 1024**3 and free > 3 * 1024**3

    def verify_sources(label):
        reports = {}
        for kind in ('base', 'candidate'):
            manifest = json.loads((root / 'lab/manifests' / (kind + '-manifest.json')).read_text())
            actual = {p.relative_to(root / 'source' / kind).as_posix(): sha(p)
                      for p in (root / 'source' / kind).rglob('*') if p.is_file()}
            assert actual == manifest['files'], kind
            reports[kind] = {'revision': manifest['revision'], 'file_count': len(actual), 'files': actual}
        save(evidence / ('canonical-source-' + label + '.json'), reports)
        actual_lab = {p.relative_to(root / 'lab').as_posix(): sha(p)
                      for p in (root / 'lab').rglob('*') if p.is_file()}
        assert actual_lab == lab_expected, 'Harness, source manifests or public assets changed'
        save(evidence / ('lab-files-' + label + '.json'), actual_lab)

    def owned(info):
        assert info['Config']['Labels'][OWNER] == root.name

    def phase(label, kind, image, browser=None, selection=None):
        capacity(label)
        verify_sources('before-' + label)
        output, data = evidence / label, runtime / label
        output.mkdir()
        data.mkdir()
        name = root.name + '-' + label
        command = DOCKER + ['run', '-d', '--name', name, '--label', OWNER + '=' + root.name,
             '--network', 'none', '--cpus', '2', '--memory', '3g', '--memory-swap', '3g', '--pids-limit', '512',
             '--tmpfs', '/tmp:rw,nosuid,exec,size=256m', '-e', 'PYTHONUNBUFFERED=1', '-e', 'PYTEST_ADDOPTS=',
             '--mount', f'type=bind,src={root}/lab,dst=/lab,readonly',
             '--mount', f'type=bind,src={output},dst=/evidence',
             '--mount', f'type=bind,src={data},dst=/state',
             '--mount', f'type=bind,src={root}/source/{kind}/deploy/sudoers.anetbbs,dst=/app/deploy/sudoers.anetbbs,readonly']
        if selection:
            command += ['-e', 'FLASK_ENV=testing', '-e', 'ANETBBS_TEST_RUNTIME_DIR=/state/test-runtime']
        if browser:
            # Only external read-only stack attribution needs this capability.
            command += ['--cap-add', 'SYS_PTRACE']
        command += [image, '/usr/local/bin/python', '/lab/run_lab.py', '--probe', '--kind', kind, '--label', label]
        command += ['--browser-mode', browser] if browser else ['--selection', selection]
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=timeout(30))
            initial = json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True, timeout=30))[0]
            owned(initial)
            host = initial['HostConfig']
            assert initial['Image'] == image and host['NetworkMode'] == 'none' and not host.get('PortBindings')
            assert not host.get('PublishAllPorts', False)
            assert initial['Config'].get('User', '') == '' and initial['Config']['Entrypoint'] == ['/usr/bin/tini', '--']
            assert host['Memory'] == 3 * 1024**3 and host['MemorySwap'] == 3 * 1024**3
            assert host['NanoCpus'] == 2_000_000_000 and host['PidsLimit'] == 512
            assert not host.get('Privileged', False) and not host.get('OomKillDisable', False)
            assert {value.removeprefix('CAP_') for value in (host.get('CapAdd') or [])} == ({'SYS_PTRACE'} if browser else set())
            assert not host.get('SecurityOpt') and not host.get('CapDrop')
            mounts = {m['Destination']: m['RW'] for m in initial['Mounts']}
            assert mounts == {'/lab': False, '/evidence': True, '/state': True, '/app/deploy/sudoers.anetbbs': False}
            assert host['Tmpfs'] == {'/tmp': 'rw,nosuid,exec,size=256m'}
            save(output / 'container-initial-inspect.json', initial)
            timed_out = False
            try:
                waited = subprocess.run(DOCKER + ['wait', name], check=True, capture_output=True, text=True,
                                        timeout=timeout(180 if browser else 300))
                code = int(waited.stdout.strip())
            except subprocess.TimeoutExpired:
                timed_out = True
                owned(json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True, timeout=30))[0])
                subprocess.run(DOCKER + ['kill', '--signal', 'KILL', name], check=True, capture_output=True, timeout=30)
                code = int(subprocess.check_output(DOCKER + ['wait', name], text=True, timeout=30).strip())
            final = json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True, timeout=30))[0]
            save(output / 'container-final-inspect.json', final)
            logs = subprocess.run(DOCKER + ['logs', name], stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, check=True, timeout=30).stdout
            (output / 'container.log').write_bytes(logs)
            record = {'label': label, 'kind': kind, 'image': image, 'command': command,
                      'exit_code': code, 'timeout': timed_out, 'oom': final['State']['OOMKilled'],
                      'browser_mode': browser, 'selection': selection}
            phases.append(record)
            save(evidence / 'phase-results.json', phases)
            assert code == 0 and not timed_out and not final['State']['OOMKilled'], record
            receipt = json.loads((output / 'probe-receipt.json').read_text())
            assert receipt['status'] == 'PASS' and receipt['source_tracked_unchanged'] and receipt['assets_unchanged']
            if selection:
                junit = ET.parse(output / 'results.xml')
                cases = list(junit.iter('testcase'))
                assert cases and not list(junit.iter('failure')) and not list(junit.iter('error'))
                assert not list(junit.iter('skipped')), 'Selected tests must run without skips'
                save(output / 'junit-summary.json', {'testcase_count': len(cases),
                     'testsuite_attributes': [node.attrib for node in junit.iter('testsuite')],
                     'node_names': [node.attrib['name'] for node in cases], 'failures': 0, 'errors': 0, 'skipped': 0})
            else:
                trial = json.loads((output / 'browser-receipt.json').read_text())
                assert trial['status'] == 'PASS' and trial['mode'] == browser
                if browser == 'baseline':
                    assert trial['result'] == 'CURRENT_MAIN_FUNCTIONAL_POLLING_CONTROL_PASS'
                else:
                    assert trial['result'] == 'EVENT_WAIT_BROWSER_DRAIN_RECONNECT_AND_DEADLINE_PASS'
            verify_sources('after-' + label)
        finally:
            query = subprocess.run(DOCKER + ['inspect', name], capture_output=True, text=True, timeout=30)
            if query.returncode == 0:
                current = json.loads(query.stdout)[0]
                owned(current)
                if current['State']['Running']:
                    subprocess.run(DOCKER + ['kill', '--signal', 'KILL', name], check=True, capture_output=True, timeout=30)
                    subprocess.run(DOCKER + ['wait', name], check=True, capture_output=True, timeout=30)
                if not (output / 'container.log').exists():
                    logs = subprocess.run(DOCKER + ['logs', name], stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, check=True, timeout=30).stdout
                    (output / 'container.log').write_bytes(logs)
                if not (output / 'container-final-inspect.json').exists():
                    save(output / 'container-aborted-inspect.json', json.loads(
                        subprocess.check_output(DOCKER + ['inspect', name], text=True, timeout=30))[0])
                subprocess.run(DOCKER + ['rm', name], check=True, capture_output=True, timeout=30)

    try:
        capacity('initial')
        lab = root / 'lab'
        (lab / 'manifests').mkdir(parents=True)
        for filename in ('run_lab.py', 'browser_trial.py', 'fixture_seed.py', 'native_control.py'):
            shutil.copyfile(harness / 'scripts' / filename, lab / filename)
        shutil.copyfile(harness / 'reference/plan.json', lab / 'plan.json')
        shutil.copyfile(harness / 'reference/offline-assets.json', lab / 'assets-manifest.json')
        shutil.copytree(harness / 'lab/assets', lab / 'assets')
        for kind in ('base', 'candidate'):
            shutil.copyfile(harness / 'lab' / (kind + '-manifest.json'), lab / 'manifests' / (kind + '-manifest.json'))
        lab_expected = {p.relative_to(lab).as_posix(): sha(p) for p in lab.rglob('*') if p.is_file()}
        exported = subprocess.run([sys.executable, str(harness / 'scripts/export_sources.py'), '--root', str(root),
                                  '--harness', str(harness)], capture_output=True, text=True, timeout=timeout(420))
        (evidence / 'source-export.log').write_text(exported.stdout + exported.stderr, encoding='utf-8')
        assert exported.returncode == 0
        verify_sources('initial')
        same_recipe = ['docker/Dockerfile', '.dockerignore', 'setup.py', 'requirements.txt',
                       'requirements-docker.txt', '.github/workflows/docker-build.yml', 'deploy/sudoers.anetbbs', 'tests/conftest.py']
        comparison = {name: {kind: sha(root / 'source' / kind / name) for kind in ('base', 'candidate')} for name in same_recipe}
        assert all(value['base'] == value['candidate'] for value in comparison.values())
        save(evidence / 'same-official-recipe.json', comparison)
        save(evidence / 'runner-context.json', {key: os.environ.get(key) for key in
             ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'GITHUB_SHA', 'GITHUB_REPOSITORY', 'GITHUB_REF')})
        for filename in ('plan.json', 'offline-assets.json'):
            shutil.copyfile(harness / 'reference' / filename, evidence / filename)
        save(evidence / 'infrastructure-hashes.json', {name: sha(harness / name) for name in (
            'scripts/run_lab.py', 'scripts/collect.py', 'reference/Dockerfile.lab',
            '.github/workflows/pr58-watchdog-current-main-lab.yml', 'README.md')})
        builder = subprocess.check_output(DOCKER + ['buildx', 'inspect', 'default'], text=True, timeout=30)
        (evidence / 'builder-inspect.log').write_text(builder, encoding='utf-8')
        assert re.search(r'^Driver:\s+docker\s*$', builder, re.M), 'Local loaded images require the default docker driver'
        images = {}
        for kind in ('base', 'candidate'):
            capacity('build-' + kind)
            source, official_tag, lab_tag = root / 'source' / kind, root.name + ':official-' + kind, root.name + ':lab-' + kind
            command = DOCKER + ['buildx', 'build', '--builder', 'default', '--progress=plain', '--platform', 'linux/amd64', '--load',
                               '-f', str(source / 'docker/Dockerfile'), '-t', official_tag]
            for name, value in PINNED_CONTEXTS.items():
                command += ['--build-context', name + '=' + value]
            command.append(str(source))
            save(evidence / ('build-' + kind + '-command.json'), {'command': command, 'official_Dockerfile_modified': False})
            with (evidence / ('build-' + kind + '.log')).open('wb') as stream:
                built = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout(720))
            assert built.returncode == 0
            info = json.loads(subprocess.check_output(DOCKER + ['image', 'inspect', official_tag], text=True, timeout=30))[0]
            save(evidence / ('official-image-' + kind + '-inspect.json'), info)
            capacity('build-browser-' + kind)
            command = DOCKER + ['buildx', 'build', '--builder', 'default', '--progress=plain', '--platform', 'linux/amd64', '--load',
                               '--build-arg', 'APP_IMAGE=' + official_tag, '-f', str(harness / 'reference/Dockerfile.lab'),
                               '-t', lab_tag, str(harness / 'reference')]
            with (evidence / ('build-browser-' + kind + '.log')).open('wb') as stream:
                built = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout(720))
            assert built.returncode == 0
            final = json.loads(subprocess.check_output(DOCKER + ['image', 'inspect', lab_tag], text=True, timeout=30))[0]
            assert final['Config']['Entrypoint'] == info['Config']['Entrypoint']
            assert final['Config'].get('User', '') == info['Config'].get('User', '') == ''
            images[kind] = final['Id']
            save(evidence / ('lab-image-' + kind + '-inspect.json'), final)
            verify_sources('after-build-' + kind)
        phase('browser-baseline', 'base', images['base'], browser='baseline')
        phase('browser-candidate', 'candidate', images['candidate'], browser='candidate')
        for index, selection in enumerate(plan['regression_files']):
            phase('regression-' + str(index), 'candidate', images['candidate'], selection=selection)
        metadata = {kind: json.loads((evidence / ('browser-' + mode) / 'runtime-metadata.json').read_text())
                    for kind, mode in (('base', 'baseline'), ('candidate', 'candidate'))}
        for field in ('python', 'packages', 'pip_freeze', 'dpkg', 'playwright_environment'):
            assert metadata['base'][field] == metadata['candidate'][field], 'Runtime pair drift: ' + field
        save(evidence / 'environment-comparison.json', {'pair_runtime_metadata_identical': True,
             'fields': ['python', 'packages', 'pip_freeze', 'dpkg', 'playwright_environment'],
             'browser_dependencies_isolated_from_application': True})
        verify_sources('final')
        assert len(phases) == 2 + len(plan['regression_files'])
        result = 'CURRENT_MAIN_POLLING_AND_CANDIDATE_EVENT_WAIT_BROWSER_REGRESSIONS_PASS'
    except Exception as caught:
        error = {'type': type(caught).__name__, 'message': str(caught)}
        raise
    finally:
        save(evidence / 'lab-receipt.json', {'result': result, 'error': error, 'plan': plan, 'phases': phases,
             'candidate_revision': plan['candidate'], 'baseline_revision': plan['base'],
             'elapsed_seconds': time.monotonic() - started, 'production_contacted': False,
             'official_CI_green_claimed': False, 'private_state_exported': False,
             'baseline_scope': 'Current upstream functional baseline with externally measured periodic watchdog wakeups; no old WebSocket-hang control',
             'external_timeout_is_success': False})


if __name__ == '__main__':
    probe() if '--probe' in sys.argv else main()
