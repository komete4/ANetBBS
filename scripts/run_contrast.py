"""Build unchanged official CI recipes and compare the unchanged quota fixture."""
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
import xml.etree.ElementTree as ET

DOCKER = ['docker', '--host=unix:///var/run/docker.sock']
PINNED_CONTEXTS = {
    'python:3.12-slim-trixie': 'docker-image://python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016',
    'docker:29-cli': 'docker-image://docker:29-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25',
}
KIND_EXPECTED_EXIT = {'base': 0, 'candidate': 1}
NODE = 'test_terminal_download_allowed_under_quota_and_consumes'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--harness', required=True, type=Path)
    args = parser.parse_args()
    root, harness = args.root.resolve(), args.harness.resolve()
    assert os.geteuid() == 0 and root.parent == Path('/var/tmp')
    assert re.fullmatch(r'pr55-quota-ci-[0-9a-f]{8}', root.name) and not root.exists()
    os.umask(0o077)
    root.mkdir(mode=0o700)
    evidence = root / 'evidence'
    evidence.mkdir()
    result, error, phases = 'NOT_COMPLETED', None, []

    def capacity(label):
        info = Path('/proc/meminfo').read_text()
        total = int(re.search(r'^MemTotal:\s+(\d+)', info, re.M)[1]) * 1024
        available = int(re.search(r'^MemAvailable:\s+(\d+)', info, re.M)[1]) * 1024
        free = shutil.disk_usage(root).free
        save(evidence / ('capacity-' + label + '.json'), {'meminfo': info, 'total_bytes': total,
             'available_bytes': available, 'disk_free_bytes': free})
        assert total >= 6 * 1024**3 and available > 4 * 1024**3 and free > 3 * 1024**3

    def verify_sources(label):
        reports = {}
        for kind in KIND_EXPECTED_EXIT:
            manifest = json.loads((root / 'lab/manifests' / (kind + '-manifest.json')).read_text())
            source = root / 'source' / kind
            actual = {p.relative_to(source).as_posix(): sha(p) for p in source.rglob('*') if p.is_file()}
            assert actual == manifest['files'], kind
            reports[kind] = {'revision': manifest['revision'], 'files': len(actual), 'actual': actual}
        save(evidence / ('canonical-source-' + label + '.json'), reports)

    def owned(info):
        assert info['Config']['Labels']['pr55.quota.owner'] == root.name

    def probe(kind, image, diagnostic=False, suite='quota'):
        label = kind + '-' + suite + ('-diagnostic' if diagnostic else '-plain')
        capacity(label)
        verify_sources('before-' + label)
        out = evidence / label
        out.mkdir()
        name = root.name + '-' + label
        command = DOCKER + ['run', '-d', '--name', name, '--label', 'pr55.quota.owner=' + root.name,
             '--network', 'none', '-e', 'FLASK_ENV=testing',
             '--mount', f'type=bind,src={root}/lab,dst=/lab,readonly',
             '--mount', f'type=bind,src={out},dst=/out',
             '--mount', f'type=bind,src={root}/source/{kind}/deploy/sudoers.anetbbs,dst=/app/deploy/sudoers.anetbbs,readonly',
             image, 'python', '/lab/container_probe.py', '--kind', kind, '--label', label, '--suite', suite]
        if diagnostic:
            command.append('--diagnostic')
        timed_out = False
        started = time.monotonic()
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=30)
            initial = json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0]
            owned(initial)
            assert initial['Image'] == image and initial['HostConfig']['NetworkMode'] == 'none'
            assert initial['Config']['User'] == '' and initial['Config']['Entrypoint'] == ['/usr/bin/tini', '--']
            assert {m['Destination']: m['RW'] for m in initial['Mounts']} == {'/lab': False, '/out': True, '/app/deploy/sudoers.anetbbs': False}
            assert not initial['HostConfig']['PortBindings']
            save(out / 'container-initial-inspect.json', initial)
            try:
                process = subprocess.run(DOCKER + ['wait', name], check=True, capture_output=True, text=True, timeout=300)
                code = int(process.stdout.strip())
            except subprocess.TimeoutExpired:
                timed_out = True
                owned(json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0])
                subprocess.run(DOCKER + ['kill', '--signal', 'KILL', name], check=True, capture_output=True)
                code = int(subprocess.check_output(DOCKER + ['wait', name], text=True).strip())
            final = json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0]
            owned(final)
            save(out / 'container-final-inspect.json', final)
            with (out / 'container.log').open('wb') as stream:
                subprocess.run(DOCKER + ['logs', name], stdout=stream, stderr=subprocess.STDOUT, check=True)
            phase = {'kind': kind, 'label': label, 'command': command, 'image': image,
                     'exit_code': code, 'expected_pytest_exit': KIND_EXPECTED_EXIT[kind],
                     'timeout': timed_out, 'oom': final['State']['OOMKilled'],
                     'seconds': time.monotonic() - started, 'diagnostic': diagnostic}
            phases.append(phase)
            save(evidence / 'phase-results.json', phases)
            assert not timed_out and not final['State']['OOMKilled']
            assert code == KIND_EXPECTED_EXIT[kind], phase
            receipt = json.loads((out / 'probe-receipt.json').read_text())
            assert receipt['pytest_exit'] == code and receipt['source_tracked_unchanged']
            junit = ET.parse(out / 'focal.xml')
            cases = list(junit.iter('testcase'))
            if kind == 'base':
                assert len(cases) == (2 if suite == 'quota' else 1)
                assert not list(junit.iter('failure')) and not list(junit.iter('error'))
            else:
                expected_node = NODE if suite == 'quota' else 'test_downloading_a_real_file_calls_send_file_with_xmodem'
                assert len(cases) == 1 and cases[0].attrib['name'] == expected_node
                failures = list(junit.iter('failure'))
                assert len(failures) == 1 and not list(junit.iter('error'))
                assert "Expected 'send_file' to have been called once. Called 0 times." in failures[0].attrib['message']
            verify_sources('after-' + label)
        finally:
            query = subprocess.run(DOCKER + ['inspect', name], capture_output=True, text=True)
            if query.returncode == 0:
                current = json.loads(query.stdout)[0]
                owned(current)
                if current['State']['Running']:
                    subprocess.run(DOCKER + ['kill', '--signal', 'KILL', name], check=True, capture_output=True)
                    subprocess.run(DOCKER + ['wait', name], check=True, capture_output=True, timeout=30)
                if not (out / 'container.log').exists():
                    with (out / 'container.log').open('wb') as stream:
                        subprocess.run(DOCKER + ['logs', name], stdout=stream, stderr=subprocess.STDOUT, check=True)
                if not (out / 'container-final-inspect.json').exists():
                    save(out / 'container-aborted-inspect.json', json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0])
                subprocess.run(DOCKER + ['rm', name], check=True, capture_output=True)

    try:
        capacity('initial')
        lab = root / 'lab'
        (lab / 'manifests').mkdir(parents=True)
        for name in ('container_probe.py', 'quota_observe.py'):
            shutil.copyfile(harness / 'scripts' / name, lab / name)
        for kind in KIND_EXPECTED_EXIT:
            shutil.copyfile(harness / 'lab' / (kind + '-manifest.json'), lab / 'manifests' / (kind + '-manifest.json'))
        source_export = subprocess.run([sys.executable, str(harness / 'scripts/export_sources.py'), '--root', str(root),
                                      '--harness', str(harness)], capture_output=True, text=True, timeout=420)
        (evidence / 'source-export.log').write_text(source_export.stdout + source_export.stderr)
        assert source_export.returncode == 0
        verify_sources('initial')
        immutable_inputs = ['docker/Dockerfile', '.dockerignore', 'setup.py', 'requirements.txt',
                            'requirements-docker.txt', '.github/workflows/docker-build.yml',
                            'tests/test_bbs_ui_file_quota.py', 'tests/test_petscii_file_download.py',
                            'tests/conftest.py', 'deploy/sudoers.anetbbs']
        recipe = {name: {kind: sha(root / 'source' / kind / name) for kind in KIND_EXPECTED_EXIT} for name in immutable_inputs}
        assert all(value['base'] == value['candidate'] for value in recipe.values())
        save(evidence / 'same-official-recipe-and-fixture.json', recipe)
        save(evidence / 'runner-context.json', {key: os.environ.get(key) for key in ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'GITHUB_SHA', 'GITHUB_REPOSITORY', 'GITHUB_REF')})
        buildx = subprocess.check_output(DOCKER + ['buildx', 'version'], text=True)
        (evidence / 'buildx-version.txt').write_text(buildx)
        images = {}
        for kind in KIND_EXPECTED_EXIT:
            capacity('build-' + kind)
            source = root / 'source' / kind
            tag = root.name + ':' + kind
            command = DOCKER + ['buildx', 'build', '--progress=plain', '--platform', 'linux/amd64', '--load',
                               '-f', str(source / 'docker/Dockerfile'), '-t', tag]
            for name, value in PINNED_CONTEXTS.items():
                command += ['--build-context', name + '=' + value]
            command += [str(source)]
            save(evidence / ('build-' + kind + '-command.json'), {'command': command, 'Dockerfile_modified': False, 'pinned_contexts': PINNED_CONTEXTS})
            with (evidence / ('build-' + kind + '.log')).open('wb') as stream:
                built = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=720)
            assert built.returncode == 0, kind
            info = json.loads(subprocess.check_output(DOCKER + ['image', 'inspect', tag], text=True))[0]
            images[kind] = info['Id']
            save(evidence / ('image-' + kind + '-inspect.json'), info)
            verify_sources('after-build-' + kind)
        # Plain executions come first, with no report plugin or app path override.
        for kind, image in images.items():
            probe(kind, image)
        pair = {kind: json.loads((evidence / (kind + '-quota-plain/runtime-metadata.json')).read_text()) for kind in images}
        for key in ('python', 'packages', 'pip_freeze', 'dpkg', 'anetbbs_distribution_version', 'anetbbs_direct_url'):
            assert pair['base'][key] == pair['candidate'][key], 'Different runtime: ' + key
        historical = json.loads((harness / 'reference/historical-ci-packages.json').read_text())
        differences = {name: {'historical': value, 'observed': pair['base']['packages'].get(name)}
                       for name, value in historical['packages'].items() if pair['base']['packages'].get(name) != value}
        save(evidence / 'environment-comparison.json', {'pair_versions_identical': True,
             'historical_observed_package_mismatches': differences,
             'historical_python': historical['python'], 'observed_python': pair['base']['python'],
             'historical_complete_freeze_available': False,
             'scope': 'Exact current pair versions; original CI 70 observed install versions checked, not a reconstruction of every historical apt/pip build tool'})
        assert not differences and pair['base']['python'] == historical['python'], 'Historical version drift; evidence preserved'
        for kind, image in images.items():
            probe(kind, image, suite='petscii')
        # Separate fresh-container diagnostic repetitions keep the original first results intact.
        for kind, image in images.items():
            probe(kind, image, diagnostic=True)
        observation = json.loads((evidence / 'candidate-quota-diagnostic' / ('observation-' + NODE + '.json')).read_text())
        assert observation['original_fixture_send_file_mock_call_count'] == 0
        assert observation['file']['bytes'] == 100 and not observation['file']['under_app_uploads_root']
        assert not observation['matching_published_uploads'] and not observation['matching_area_storage_roots']
        assert not any(observation['file_argument'].get(key) for key in ('id', 'upload_id', 'area_id', 'file_area_id'))
        save(evidence / 'root-cause-observation.json', {'observed': observation,
             'source_guard': 'anetbbs/features/bbs_ui.py _file_download_snapshot requires a public allowed root/catalog/area before transfer',
             'classification': 'Original positive fixture supplies a raw temp file outside allowed public roots with no associated FileArea/FileUpload; candidate denies it before mocked send_file',
             'guard_bypassed': False, 'fixture_or_source_modified': False,
             'candidate_CI_failure_reproduced': True, 'main_original_fixture_passed': True})
        verify_sources('final')
        result = 'EXPECTED_MAIN_PASS_CANDIDATE_FAILURE_REPRODUCED'
    except Exception as caught:
        error = {'type': type(caught).__name__, 'message': str(caught)}
        raise
    finally:
        save(evidence / 'contrast-receipt.json', {'result': result, 'error': error, 'phases': phases,
             'candidate': '81440b7842d1ba53ca8ec78bf1632109e5fb360f',
             'base': '938c5b94d96d5541a7272b46de3edd31d417fa8d',
             'fixture_modified': False, 'app_source_modified': False,
             'CI55_success_claimed': False, 'production_contacted': False,
             'differences_from_original_CI': ['Original quota test file and original PETSCII positive node selected, plus JUnit output',
               'Network none replaces bridge; no ports or Docker socket',
               'Second diagnostic executions add a reporting-only pytest hook; plain executions do not',
               'Build inputs pinned to the exact original CI resolved image digests using named contexts',
               'Fresh apt/pip resolution recorded and compared; complete historical freeze unavailable']})


if __name__ == '__main__':
    main()
