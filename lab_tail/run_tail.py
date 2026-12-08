"""Public-code-only diagnostic tail: unchanged official Dockerfile/tests, no -x."""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time

from collect import collect
from source_tools import export_source, guard_source, run, write_json

OWNER = 'io.gks.tail-lab'


def command_log(command, path, timeout):
    with path.open('wb') as stream:
        result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
    return result.returncode


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--harness', type=Path, required=True)
    args = parser.parse_args()
    harness = args.harness.resolve()
    plan = json.loads((harness / 'tail-plan.json').read_text())
    assert plan['repository'] == 'https://github.com/komete4/ANetBBS.git'
    assert os.environ['GITHUB_REF'] == 'refs/heads/' + plan['branch']
    assert run(['git', 'rev-parse', 'HEAD'], cwd=harness).decode().strip() == os.environ['GITHUB_SHA']
    assert not run(['git', 'diff', '--name-only', 'HEAD'], cwd=harness).strip()
    assert re.fullmatch('[0-9a-f]{40}', plan['source_sha'])
    assert plan['candidate_letters'] == list('rstuvwxyz')
    assert shutil.disk_usage(harness).free > 16 * 1024**3
    memory = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
    assert int(memory['MemAvailable'].split()[0]) >= 4 * 1024**2
    token = secrets.token_hex(4)
    scratch = Path(os.environ['RUNNER_TEMP']).resolve() / ('gks-tail-' + token)
    scratch.mkdir(mode=0o700)
    output = harness / 'tail-artifacts'
    output.mkdir()
    lab = scratch / 'lab'
    lab.mkdir()
    (scratch / 'evidence').mkdir()
    shutil.copyfile(harness / 'lab_tail/probe.py', lab / 'probe.py')
    write_json(scratch / 'plan.json', plan)
    manifests, contexts, tags = {}, {}, {}
    phases = []
    result = {'status': 'FAIL_INFRA', 'source_revision': plan['source_sha'],
              'base_revision': plan['base_sha'], 'harness_revision': os.environ['GITHUB_SHA'],
              'production_inputs_acquired': False, 'test_fixture_overlays': False,
              'phases': [], 'completed_all_planned_phases': False}
    started = time.monotonic()
    try:
        default = run(['docker', 'buildx', 'inspect', 'default']).decode()
        assert re.search(r'^Driver:\s+docker\s*$', default, re.M)
        repository = scratch / 'git'
        run(['git', 'init', str(repository)])
        for role, revision in [('candidate', plan['source_sha']), ('main', plan['base_sha'])]:
            run(['git', 'fetch', '--depth=1', '--no-tags', plan['repository'], revision], cwd=repository, timeout=180)
            context = scratch / role
            manifest = export_source(repository, revision, context)
            manifests[role], contexts[role] = manifest, context
            write_json(scratch / ('source-manifest.json' if role == 'candidate' else 'base-manifest.json'), manifest)
            guard_source(context, manifest)
            tag = 'gks-tail-' + token + ':' + role
            tags[role] = tag
            command = ['docker', 'buildx', 'build', '--builder', 'default', '--platform', 'linux/amd64',
                '--load', '--provenance=false', '--progress=plain', '--label', OWNER + '=' + token,
                '--label', 'org.opencontainers.image.revision=' + revision, '-t', tag,
                '-f', str(context / 'docker/Dockerfile')]
            for name, reference in plan['base_images'].items():
                command += ['--build-context', name + '=docker-image://' + reference]
            command.append(str(context))
            # No --target: exactly the official CI's default runtime/standard stage.
            with (scratch / 'build.log').open('ab') as stream:
                built = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=900)
            assert built.returncode == 0
            image = json.loads(run(['docker', 'image', 'inspect', tag]))[0]
            assert image['Config'].get('User', '') in ('', '0', 'root')
            assert image['Config']['Entrypoint'] == ['/usr/bin/tini', '--']
            assert image['Config']['Labels']['org.opencontainers.image.revision'] == revision
            images = json.loads((scratch / 'image-config.json').read_text()) if (scratch / 'image-config.json').exists() else {}
            images[role] = image
            write_json(scratch / 'image-config.json', images)
        jobs = []
        for letter in plan['candidate_letters']:
            selection = sorted(name for name in manifests['candidate']['files']
                               if re.fullmatch('tests/test_' + letter + '[^/]*\\.py', name))
            if selection:
                jobs.append(('candidate-' + letter, 'candidate', selection))
        jobs.append(('main-rlogin-control', 'main', plan['main_control_nodes']))
        result['planned_phases'] = [name for name, _, _ in jobs]
        for name, role, selection in jobs:
            # Leave a complete660s phase plus90s for owned cleanup/collection.
            assert time.monotonic() - started < 1800 - 750, 'Insufficient internal deadline budget; partial evidence only'
            directory = scratch / 'evidence' / name
            directory.mkdir()
            phases.append(name)
            write_json(lab / 'active-manifest.json', manifests[role])
            write_json(lab / 'active-selection.json', selection)
            container = 'gks-tail-' + token + '-' + name
            command = ['docker', 'run', '--name', container, '--label', OWNER + '=' + token,
                '--network', 'none', '--memory', '3g', '--memory-swap', '3g', '--cpus', '2', '--pids-limit', '512',
                '--mount', 'type=bind,src=' + str(lab) + ',dst=/lab,readonly',
                '--mount', 'type=bind,src=' + str(directory) + ',dst=/evidence',
                '--mount', 'type=bind,src=' + str(contexts[role] / 'deploy/sudoers.anetbbs')
                    + ',dst=/app/deploy/sudoers.anetbbs,readonly',
                '-e', 'FLASK_ENV=testing', tags[role], 'python', '-B', '/lab/probe.py']
            code, outer_timeout = None, False
            try:
                code = command_log(command, directory / 'container.log', 660)
            except subprocess.TimeoutExpired:
                outer_timeout = True
            inspection = json.loads(run(['docker', 'inspect', container]))[0]
            host = inspection['HostConfig']
            assert host['NetworkMode'] == 'none' and host['Memory'] == host['MemorySwap'] == 3 * 1024**3
            assert host['NanoCpus'] == 2 * 10**9 and host['PidsLimit'] == 512
            assert not host.get('Privileged') and not host.get('CapAdd') and not host.get('PortBindings')
            assert not host['ReadonlyRootfs'], 'Official CI uses a writable disposable container layer'
            assert inspection['Config'].get('User', '') in ('', '0', 'root')
            assert inspection['Config']['Entrypoint'] == ['/usr/bin/tini', '--']
            assert {row['Destination']: row['RW'] for row in inspection['Mounts']} == {
                '/lab': False, '/evidence': True, '/app/deploy/sudoers.anetbbs': False}
            write_json(directory / 'runtime-isolation.json', inspection)
            packet = json.loads((directory / 'phase-result.json').read_text()) if (directory / 'phase-result.json').exists() else {}
            result['phases'].append({'phase': name, 'role': role, 'container_exit_code': code,
                'external_timeout': outer_timeout, 'OOMKilled': inspection['State']['OOMKilled'],
                'probe_result': packet, 'selection': selection})
            run(['docker', 'rm', '-f', container])
        result['completed_all_planned_phases'] = True
        result['status'] = 'PASS_TAIL_DIAGNOSTIC_ONLY' if all(
            row['container_exit_code'] == 0 and not row['external_timeout'] and not row['OOMKilled']
            and row['probe_result'].get('status') == 'PASS' for row in result['phases']) else 'COMPLETE_WITH_TEST_FAILURES'
    finally:
        remaining = run(['docker', 'ps', '-aq', '--filter', 'label=' + OWNER + '=' + token]).decode().split()
        for container in remaining:
            info = json.loads(run(['docker', 'inspect', container]))[0]
            assert info['Name'].startswith('/gks-tail-' + token + '-') and info['Config']['Labels'][OWNER] == token
            run(['docker', 'rm', '-f', container])
        assert not run(['docker', 'ps', '-aq', '--filter', 'label=' + OWNER + '=' + token]).strip()
        for tag in tags.values():
            info = subprocess.run(['docker', 'image', 'inspect', tag], capture_output=True)
            if info.returncode == 0:
                assert json.loads(info.stdout)[0]['Config']['Labels'][OWNER] == token
                run(['docker', 'image', 'rm', tag])
        result['cleanup_remaining_owned_containers'] = []
        result['elapsed_seconds'] = time.monotonic() - started
        proofs = {role: guard_source(contexts[role], manifest) for role, manifest in manifests.items()}
        write_json(scratch / 'source-proof.json', proofs)
        write_json(scratch / 'run-result.json', result)
        collect(scratch, output, phases)
    print(json.dumps({'status': result['status'], 'completed_all_planned_phases': result['completed_all_planned_phases'],
                      'phases_completed': len(result['phases']), 'cleanup_remaining_owned_containers': []}))
    return 0 if result['status'] == 'PASS_TAIL_DIAGNOSTIC_ONLY' else 1


if __name__ == '__main__':
    raise SystemExit(main())
