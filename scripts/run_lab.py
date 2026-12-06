"""Prepare and run synthetic production-startup/HTTP/FTP phases on a hosted Linux runner."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

DOCKER = ['docker', '--host=unix:///var/run/docker.sock']
PINS = {
    'python:3.12-slim-trixie': 'docker-image://python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016',
    'docker:29-cli': 'docker-image://docker:29-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25',
}
LABEL = 'pr55.review.owner'


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def inventory(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob('*') if p.is_file()}


def redact_text(text):
    text = re.sub(r'(?m)^.*\[parameters:.*$', '[SQL parameters redacted]', text)
    text = re.sub(r'(?:scrypt:[0-9:]+|pbkdf2:[^$\s]+)\$[^\s\x27\x22,)]+', '[PASSWORD HASH REDACTED]', text)
    text = re.sub(r'\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}', '[PASSWORD HASH REDACTED]', text)
    text = re.sub(r'''(?i)\b(SECRET_KEY|CSRF_TOKEN|SESSION_COOKIE)\s*=\s*(?:'[^'\r\n]*'|"[^"\r\n]*"|[^\s\\<>&'";,)]+)?''',
                  lambda match: match.group(1) + ' [REDACTED]', text)
    text = re.sub(r'([A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:)([^@\s]+)(@)', r'\1[REDACTED]\3', text)
    return text


def sanitized_logs(data, state):
    text = data.decode('utf-8', errors='replace')
    auth_file = state / '.credentials.json'
    if auth_file.is_file():
        for value in json.loads(auth_file.read_text()).values():
            text = text.replace(value, '[REDACTED]')
    initial = state / 'data/admin_password.txt'
    if initial.is_file():
        text = text.replace(initial.read_text().strip(), '[REDACTED]')
    return redact_text(text).encode('utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--harness', required=True, type=Path)
    parser.add_argument('--continuation', action='store_true', help='Only main contrast and uncompleted selected tests; prior acceptance is not repeated')
    args = parser.parse_args(); root = args.root.resolve(); harness = args.harness.resolve()
    assert os.geteuid() == 0 and root.parent == Path('/var/tmp')
    assert re.fullmatch(r'pr55-review-[0-9a-f]{8}', root.name) and not root.exists()
    plan = json.loads((harness / 'reference/plan.json').read_text())
    assert all(re.fullmatch(r'[0-9a-f]{40}', plan[kind]) for kind in ('schema', 'control', 'candidate'))
    os.umask(0o077); root.mkdir(mode=0o700)
    evidence = root / 'evidence'; evidence.mkdir()
    lab = root / 'lab'; lab.mkdir()
    runtime = root / 'runtime-state'; runtime.mkdir()
    start = time.monotonic(); phases = []; result = 'NOT_COMPLETED'; error = None

    def capacity(label):
        meminfo = Path('/proc/meminfo').read_text()
        total = int(re.search(r'^MemTotal:\s+(\d+)', meminfo, re.M)[1]) * 1024
        available = int(re.search(r'^MemAvailable:\s+(\d+)', meminfo, re.M)[1]) * 1024
        free = shutil.disk_usage(root).free
        save(evidence / ('capacity-' + label + '.json'), dict(meminfo=meminfo, available=available, total=total, disk_free=free))
        assert total >= 6 * 1024**3 and available > 4 * 1024**3 and free > 3 * 1024**3

    def verify_sources(label):
        reports = {}
        for kind in ('schema', 'control', 'candidate'):
            expected = json.loads((lab / (kind + '-manifest.json')).read_text())
            canonical = json.loads((root / 'setup-evidence' / (kind + '-git-blobs.json')).read_text())['files']
            actual = inventory(root / 'source' / kind)
            assert actual == expected['files']
            assert all((root / 'source' / kind / name).stat().st_mode & 0o777 == int(row['mode'], 8) & 0o777
                       for name, row in canonical.items())
            reports[kind] = {'revision': expected['revision'], 'files': len(actual), 'canonical_modes_verified': True}
        save(evidence / ('source-' + label + '.json'), reports)

    def owned(info):
        assert info['Config']['Labels'][LABEL] == root.name

    def phase(label, kind, state, *, mode=None, selection=None):
        capacity(label); verify_sources('before-' + label)
        assert time.monotonic() - start < 25 * 60
        output = evidence / label; output.mkdir(); os.chown(output, 1000, 1000)
        source = root / 'source' / kind
        tmp_options = 'rw,nosuid,exec,size=256m' if args.continuation and plan.get('continuation_tmp_exec') else 'rw,nosuid,size=256m'
        command = DOCKER + ['run', '-d', '--name', root.name + '-' + label, '--label', LABEL + '=' + root.name,
            '--network', 'none', '--user', '1000:1000', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
            '--read-only', '--memory', '3g', '--memory-swap', '3g', '--cpus', '2', '--pids-limit', '512',
            '--tmpfs', '/tmp:' + tmp_options, '-e', 'PYTHONUNBUFFERED=1', '-e', 'PYTHONDONTWRITEBYTECODE=1',
            '--mount', f'type=bind,src={lab},dst=/lab,readonly',
            '--mount', f'type=bind,src={source},dst=/source,readonly',
            '--mount', f'type=bind,src={state},dst=/state',
            '--mount', f'type=bind,src={output},dst=/evidence',
            '--mount', f'type=bind,src={source}/deploy/sudoers.anetbbs,dst=/source/deploy/sudoers.anetbbs,readonly',
            image, '/usr/local/bin/python', '/lab/acceptance.py' if mode else '/lab/regressions.py']
        command += ['--mode', mode] if mode else ['--kind', kind, selection]
        name = root.name + '-' + label
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=30)
            initial = json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True, timeout=30))[0]
            owned(initial); host = initial['HostConfig']
            assert host['NetworkMode'] == 'none' and not host.get('PortBindings') and not host.get('PublishAllPorts', False)
            assert host['Memory'] == host['MemorySwap'] == 3 * 1024**3 and host['NanoCpus'] == 2_000_000_000
            assert host['PidsLimit'] == 512 and host['ReadonlyRootfs'] and not host.get('Privileged', False)
            assert not host.get('OomKillDisable', False) and not host.get('CapAdd')
            assert host['CapDrop'] == ['ALL'] and 'no-new-privileges' in host['SecurityOpt']
            assert initial['Config']['User'] == '1000:1000' and initial['Config']['Entrypoint'] == ['/usr/bin/tini', '--']
            assert host['Tmpfs'] == {'/tmp': tmp_options}
            assert {m['Destination']: m['RW'] for m in initial['Mounts']} == {
                '/lab': False, '/source': False, '/state': True, '/evidence': True, '/source/deploy/sudoers.anetbbs': False}
            save(output / 'container-initial-inspect.json', initial)
            timed_out = False
            try:
                waited = subprocess.run(DOCKER + ['wait', name], check=True, capture_output=True, text=True, timeout=240)
                code = int(waited.stdout.strip())
            except subprocess.TimeoutExpired:
                timed_out = True
                owned(json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True, timeout=30))[0])
                subprocess.run(DOCKER + ['kill', '--signal', 'KILL', name], check=True, capture_output=True, timeout=30)
                code = int(subprocess.check_output(DOCKER + ['wait', name], text=True, timeout=30).strip())
            final = json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True, timeout=30))[0]
            save(output / 'container-final-inspect.json', final)
            logs = subprocess.check_output(DOCKER + ['logs', name], stderr=subprocess.STDOUT, timeout=30)
            (output / 'container.log').write_bytes(sanitized_logs(logs, state))
            record = dict(label=label, kind=kind, mode=mode, selection=selection, command=command, exit_code=code,
                          timeout=timed_out, oom=final['State'].get('OOMKilled', False))
            phases.append(record); save(evidence / 'phase-results.json', phases)
            assert code == 0 and not timed_out and not record['oom']
            if mode:
                receipt = json.loads((output / 'acceptance-receipt.json').read_text())
                assert receipt['status'] == 'PASS' and receipt['mode'] == mode
            else:
                junit = ET.parse(output / 'results.xml'); cases = list(junit.iter('testcase'))
                assert cases and not any(list(junit.iter(key)) for key in ('failure', 'error', 'skipped'))
                save(output / 'junit-summary.json', {'XML_testcases': len(cases), 'failures': 0, 'errors': 0,
                     'skipped': 0, 'suites': [s.attrib for s in junit.iter('testsuite')]})
            verify_sources('after-' + label)
        finally:
            inspected = subprocess.run(DOCKER + ['inspect', name], capture_output=True, text=True, timeout=30)
            if inspected.returncode == 0:
                info = json.loads(inspected.stdout)[0]; owned(info)
                if info['State']['Running']:
                    subprocess.run(DOCKER + ['kill', '--signal', 'KILL', name], check=True, capture_output=True, timeout=30)
                    subprocess.run(DOCKER + ['wait', name], check=True, capture_output=True, timeout=30)
                (output / 'container.log').write_bytes(sanitized_logs(subprocess.check_output(
                    DOCKER + ['logs', name], stderr=subprocess.STDOUT, timeout=30), state))
                save(output / 'container-last-inspect.json', json.loads(subprocess.check_output(
                    DOCKER + ['inspect', name], text=True, timeout=30))[0])
                subprocess.run(DOCKER + ['rm', name], check=True, capture_output=True, timeout=30)

    try:
        capacity('initial')
        for path in harness.joinpath('scripts').glob('*.py'):
            shutil.copyfile(path, lab / path.name)
        shutil.copyfile(harness / 'reference/plan.json', lab / 'plan.json')
        for kind in ('schema', 'control', 'candidate'):
            shutil.copyfile(harness / 'lab' / (kind + '-manifest.json'), lab / (kind + '-manifest.json'))
        exported = subprocess.run([sys.executable, str(harness / 'scripts/export_sources.py'), '--root', str(root),
                                  '--harness', str(harness)], capture_output=True, text=True, timeout=420)
        (evidence / 'source-export.log').write_text(exported.stdout + exported.stderr)
        assert exported.returncode == 0; verify_sources('initial')
        for kind in ('schema', 'control', 'candidate'):
            shutil.copyfile(root / 'setup-evidence' / (kind + '-git-blobs.json'), lab / (kind + '-git-blobs.json'))
        source = root / 'source/candidate'; tag = root.name + ':official'
        command = DOCKER + ['buildx', 'build', '--builder', 'default', '--progress=plain', '--platform', 'linux/amd64', '--load',
                            '-f', str(source / 'docker/Dockerfile'), '-t', tag]
        for name, value in PINS.items():
            command += ['--build-context', name + '=' + value]
        command.append(str(source))
        save(evidence / 'official-build-command.json', {'command': command, 'Dockerfile_modified': False})
        with (evidence / 'build.log').open('wb') as stream:
            built = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=720)
        assert built.returncode == 0
        info = json.loads(subprocess.check_output(DOCKER + ['image', 'inspect', tag], text=True, timeout=30))[0]
        image = info['Id']; save(evidence / 'image-inspect.json', info)
        # Inspect the official interpreter without trying to exec its privileged filecap.
        shell = 'target="$(readlink -f /usr/local/bin/python)"; getcap "$target"; sha256sum "$target"; grep -E "^(Uid|CapEff|CapBnd|NoNewPrivs):" /proc/self/status'
        def preflight(image_tag, label, script):
            name = root.name + '-' + label
            command = DOCKER + ['run', '--rm', '--name', name, '--label', LABEL + '=' + root.name,
                '--user', '1000:1000', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                '--read-only', '--network', 'none', '--memory', '3g', '--memory-swap', '3g',
                '--cpus', '2', '--pids-limit', '512', image_tag, '/bin/sh', '-ec', script]
            completed = subprocess.run(command, capture_output=True, timeout=30)
            (evidence / (label + '.log')).write_bytes(completed.stdout + completed.stderr)
            save(evidence / (label + '-command.json'), {'command': command, 'exit_code': completed.returncode,
                'application_executed': False})
            assert completed.returncode == 0
            return completed.stdout.decode('utf-8')
        before_cap = preflight(tag, 'preflight-official-shell', shell)
        assert 'cap_net_bind_service=ep' in before_cap
        derived_tag = root.name + ':capless-lab'
        command = DOCKER + ['buildx', 'build', '--builder', 'default', '--progress=plain', '--load',
            '--build-arg', 'APP_IMAGE=' + tag, '-f', str(harness / 'reference/Dockerfile.capless'),
            '-t', derived_tag, str(harness / 'reference')]
        save(evidence / 'capless-image-build-command.json', {'command': command, 'application_source_changed': False})
        with (evidence / 'capless-image-build.log').open('wb') as stream:
            built = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=120)
        assert built.returncode == 0
        derived = json.loads(subprocess.check_output(DOCKER + ['image', 'inspect', derived_tag], text=True, timeout=30))[0]
        assert derived['RootFS']['Layers'][:-1] == info['RootFS']['Layers']
        for key in ('User', 'Entrypoint', 'Cmd', 'Env', 'WorkingDir'):
            assert derived['Config'].get(key) == info['Config'].get(key)
        save(evidence / 'capless-image-inspect.json', derived)
        after_cap = preflight(derived_tag, 'preflight-capless-shell', 'cat /opt/pr55-lab-filecap.json; ' + shell)
        cap_receipt = json.loads(after_cap.splitlines()[0])
        assert cap_receipt['before_binary_sha256'] == cap_receipt['after_binary_sha256']
        assert cap_receipt['after_getcap'] == '' and cap_receipt['before_getcap'].endswith(' cap_net_bind_service=ep')
        assert cap_receipt['before_binary_sha256'] in before_cap
        cap_receipt.update(official_image_id=info['Id'], derived_image_id=derived['Id'],
            isolation_reason='The official interpreter filecap prevents execution under the lab cap-drop ALL boundary; only that capability metadata was removed.')
        save(evidence / 'filecap-metadata-receipt.json', cap_receipt)
        image = derived['Id']
        # Host root owns only this unique synthetic scratch; child source mounts are read-only.
        for path in [root, lab, *lab.rglob('*'), root / 'source', *root.joinpath('source').rglob('*')]:
            path.chmod(stat.S_IMODE(path.stat().st_mode) | (0o055 if path.is_dir() else 0o044))
        if args.continuation:
            failures = []
            selections = [('control-restore', 'control', 'tests/test_restore_db_live_database_url.py')]
            selections += [('remaining-' + str(index), 'candidate', selection)
                           for index, selection in enumerate(plan['continuation_files'])]
            for label, kind, selection in selections:
                state = runtime / label; state.mkdir(); os.chown(state, 1000, 1000)
                try:
                    phase(label, kind, state, selection=selection)
                except AssertionError:
                    assert phases and phases[-1]['label'] == label
                    assert not phases[-1]['timeout'] and not phases[-1]['oom']
                    probe = json.loads((evidence / label / 'probe-receipt.json').read_text())
                    assert probe['source_unchanged'] and probe['all_tracked_worktree_blobs_unchanged']
                    verify_sources('after-failed-' + label)
                    failures.append(label)
            result = 'CONTINUATION_HAS_FAILURES' if failures else 'CONTINUATION_ALL_SELECTED_TESTS_PASS'
            save(evidence / 'continuation-receipt.json', {'result': result, 'failed_phases': failures,
                 'prior_acceptance_run': plan['continuation_from_run'], 'same_locked_application': plan['candidate'],
                 'acceptance_or_previously_passed_files_repeated': False,
                 'scope': 'Exact current-main contrast and remaining candidate files; failures retained, never converted to success.'})
            if failures:
                raise SystemExit(1)
            return
        original = runtime / 'original'; original.mkdir(); os.chown(original, 1000, 1000)
        phase('seed', 'schema', original, mode='seed')
        original_before = inventory(original)
        save(evidence / 'original-inventory.json', original_before)
        clones = {}
        for name in ('control', 'migration', 'failure', 'ftp-upgrade', 'ftp-failure'):
            state = runtime / name; shutil.copytree(original, state, copy_function=shutil.copy2)
            for path in [state, *state.rglob('*')]:
                os.chown(path, 1000, 1000)
            assert inventory(state) == original_before
            assert all((state / name).stat().st_ino != (original / name).stat().st_ino for name in original_before)
            clones[name] = state
        phase('control', 'control', clones['control'], mode='control')
        for kind in ('migration', 'failure'):
            shutil.copyfile(evidence / 'control/after-startup-before-HTTP.json', clones[kind] / '.control-startup.json')
            os.chown(clones[kind] / '.control-startup.json', 1000, 1000)
        phase('migration', 'candidate', clones['migration'], mode='migration')
        phase('failure', 'candidate', clones['failure'], mode='failure')
        phase('ftp-upgrade', 'candidate', clones['ftp-upgrade'], mode='ftp-upgrade')
        phase('ftp-failure', 'candidate', clones['ftp-failure'], mode='ftp-failure')
        phase('restart', 'candidate', clones['migration'], mode='restart')
        control = json.loads((evidence / 'control/acceptance-receipt.json').read_text())
        candidate = json.loads((evidence / 'migration/acceptance-receipt.json').read_text())
        assert control['default_config'] == candidate['default_config']
        assert control['default_uploads'] == candidate['default_uploads']
        assert control['FTP'] == candidate['FTP']
        save(evidence / 'current-main-behavior-comparison.json', {
            'control': plan['control'], 'candidate': plan['candidate'], 'same_runtime_image': image,
            'default_settings_equal': True, 'normal_and_SysOp_bytes_status_publication_equal': True,
            'native_FTP_command_results_equal': True,
            'limit': 'Exact canonical source imports in a common candidate-built official image; not the historical main image package resolution.'})
        assert inventory(original) == original_before
        for index, selection in enumerate(plan['regression_files']):
            state = runtime / ('regression-' + str(index)); state.mkdir(); os.chown(state, 1000, 1000)
            phase('regression-' + str(index), 'candidate', state, selection=selection)
        verify_sources('final')
        result = 'STARTUP_DEFAULT_POLICY_FTP_MODERATION_REGRESSIONS_PASS'
    except Exception as caught:
        error = {'type': type(caught).__name__, 'message': str(caught)}
        raise
    finally:
        save(evidence / 'lab-receipt.json', {'result': result, 'error': error, 'plan': plan, 'phases': phases,
             'elapsed_seconds': time.monotonic() - start, 'production_contacted': False, 'private_state_exported': False,
             'common_runtime_image_for_three_canonical_source_mounts': True,
             'continuation_only': args.continuation,
             'scope': 'Actual old schema, current-main behavior, final candidate; real factory/HTTP/FTP. No real AV installation or deferred mandatory-scanning policy.'})


if __name__ == '__main__':
    main()
