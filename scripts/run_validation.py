"""Final focused CI-recipe validation; original main gets one explicit test overlay."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

DOCKER = ['docker', '--host=unix:///var/run/docker.sock']
PINNED_CONTEXTS = {
    'python:3.12-slim-trixie': 'docker-image://python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016',
    'docker:29-cli': 'docker-image://docker:29-cli@sha256:4e60c31615e83523afbb59773b25d055c0da9edcd5f80a4c6a6eebad49de1a25',
}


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
    assert re.fullmatch(r'pr55-quota-final-[0-9a-f]{8}', root.name) and not root.exists()
    plan = json.loads((harness / 'reference/plan.json').read_text())
    assert re.fullmatch(r'[0-9a-f]{40}', plan['candidate'])
    assert plan['base'] == '938c5b94d96d5541a7272b46de3edd31d417fa8d'
    os.umask(0o077)
    root.mkdir(mode=0o700)
    evidence = root / 'evidence'
    evidence.mkdir()
    runtime = root / 'runtime-output'
    runtime.mkdir()
    phases, error, result = [], None, 'NOT_COMPLETED'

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
        for kind in ('base', 'candidate'):
            manifest = json.loads((root / 'lab/manifests' / (kind + '-manifest.json')).read_text())
            actual = {p.relative_to(root / 'source' / kind).as_posix(): sha(p)
                      for p in (root / 'source' / kind).rglob('*') if p.is_file()}
            assert actual == manifest['files'], kind
            reports[kind] = {'revision': manifest['revision'], 'files': len(actual), 'actual': actual}
        save(evidence / ('canonical-source-' + label + '.json'), reports)

    def owned(info):
        assert info['Config']['Labels']['pr55.final.owner'] == root.name

    def phase(label, kind, image, selections, overlay=False):
        capacity(label)
        verify_sources('before-' + label)
        output, data = evidence / label, runtime / label
        output.mkdir()
        data.mkdir()
        name = root.name + '-' + label
        command = DOCKER + ['run', '-d', '--name', name, '--label', 'pr55.final.owner=' + root.name,
             '--network', 'none', '-e', 'FLASK_ENV=testing', '-e', 'ANETBBS_TEST_OUTPUT_DIR=/out',
             '--tmpfs', '/tmp:rw,nosuid,size=256m',
             '--mount', f'type=bind,src={root}/lab,dst=/lab,readonly',
             '--mount', f'type=bind,src={output},dst=/evidence',
             '--mount', f'type=bind,src={data},dst=/out',
             '--mount', f'type=bind,src={root}/source/{kind}/deploy/sudoers.anetbbs,dst=/app/deploy/sudoers.anetbbs,readonly']
        if overlay:
            command += ['--mount', f'type=bind,src={root}/source/candidate/tests/test_bbs_ui_file_quota.py,dst=/app/tests/test_bbs_ui_file_quota.py,readonly']
        command += [image, 'python', '/lab/container_probe.py', '--kind', kind, '--label', label]
        if overlay:
            command.append('--main-overlay')
        command += selections
        try:
            subprocess.run(command, check=True, capture_output=True, timeout=30)
            initial = json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0]
            owned(initial)
            assert initial['Image'] == image and initial['HostConfig']['NetworkMode'] == 'none'
            assert initial['Config']['User'] == '' and initial['Config']['Entrypoint'] == ['/usr/bin/tini', '--']
            mounts = {m['Destination']: m['RW'] for m in initial['Mounts']}
            expected_mounts = {'/lab': False, '/evidence': True, '/out': True, '/app/deploy/sudoers.anetbbs': False}
            if overlay:
                expected_mounts['/app/tests/test_bbs_ui_file_quota.py'] = False
            assert mounts == expected_mounts and initial['HostConfig']['Tmpfs'] == {'/tmp': 'rw,nosuid,size=256m'}
            assert not initial['HostConfig']['PortBindings']
            save(output / 'container-initial-inspect.json', initial)
            timed_out = False
            try:
                waited = subprocess.run(DOCKER + ['wait', name], check=True, capture_output=True, text=True, timeout=300)
                code = int(waited.stdout.strip())
            except subprocess.TimeoutExpired:
                timed_out = True
                owned(json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0])
                subprocess.run(DOCKER + ['kill', '--signal', 'KILL', name], check=True, capture_output=True)
                code = int(subprocess.check_output(DOCKER + ['wait', name], text=True).strip())
            final = json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0]
            save(output / 'container-final-inspect.json', final)
            with (output / 'container.log').open('wb') as stream:
                subprocess.run(DOCKER + ['logs', name], stdout=stream, stderr=subprocess.STDOUT, check=True)
            record = {'label': label, 'kind': kind, 'image': image, 'command': command,
                      'exit_code': code, 'timeout': timed_out, 'oom': final['State']['OOMKilled'],
                      'main_overlay': overlay, 'selections': selections}
            phases.append(record)
            save(evidence / 'phase-results.json', phases)
            assert code == 0 and not timed_out and not final['State']['OOMKilled'], record
            receipt = json.loads((output / 'probe-receipt.json').read_text())
            assert receipt['pytest_exit'] == 0 and receipt['source_tracked_unchanged']
            junit = ET.parse(output / 'results.xml')
            cases = list(junit.iter('testcase'))
            assert cases and not list(junit.iter('failure')) and not list(junit.iter('error'))
            assert not list(junit.iter('skipped')), 'Selected tests must run without skips'
            names = [case.attrib['name'] for case in cases]
            if overlay:
                methods = [value.rsplit('::', 1)[1] for value in plan['main_overlay_compatible_nodes']]
                assert all(any(name.startswith(method) for name in names) for method in methods)
                assert all(any(name.startswith(method) for method in methods) for name in names)
            if selections == ['tests/test_file_upload_moderation.py']:
                assert all(value in names for value in plan['required_moderation_nodes'])
            save(output / 'junit-summary.json', {'testcase_count': len(cases), 'node_names': names,
                 'testsuite_attributes': [node.attrib for node in junit.iter('testsuite')],
                 'failures': 0, 'errors': 0, 'skipped': 0, 'main_overlay': overlay,
                 'count_source': 'Actual JUnit including native subtest reporting; no hardcoded total'})
            verify_sources('after-' + label)
        finally:
            query = subprocess.run(DOCKER + ['inspect', name], capture_output=True, text=True)
            if query.returncode == 0:
                current = json.loads(query.stdout)[0]
                owned(current)
                if current['State']['Running']:
                    subprocess.run(DOCKER + ['kill', '--signal', 'KILL', name], check=True, capture_output=True)
                    subprocess.run(DOCKER + ['wait', name], check=True, capture_output=True, timeout=30)
                if not (output / 'container.log').exists():
                    with (output / 'container.log').open('wb') as stream:
                        subprocess.run(DOCKER + ['logs', name], stdout=stream, stderr=subprocess.STDOUT, check=True)
                if not (output / 'container-final-inspect.json').exists():
                    save(output / 'container-aborted-inspect.json', json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0])
                subprocess.run(DOCKER + ['rm', name], check=True, capture_output=True)

    try:
        capacity('initial')
        lab = root / 'lab'
        (lab / 'manifests').mkdir(parents=True)
        shutil.copyfile(harness / 'scripts/container_probe.py', lab / 'container_probe.py')
        shutil.copyfile(harness / 'reference/plan.json', lab / 'plan.json')
        for kind in ('base', 'candidate'):
            shutil.copyfile(harness / 'lab' / (kind + '-manifest.json'), lab / 'manifests' / (kind + '-manifest.json'))
        exported = subprocess.run([sys.executable, str(harness / 'scripts/export_sources.py'), '--root', str(root),
                                  '--harness', str(harness)], capture_output=True, text=True, timeout=420)
        (evidence / 'source-export.log').write_text(exported.stdout + exported.stderr)
        assert exported.returncode == 0
        verify_sources('initial')
        old = json.loads((harness / 'reference/pr55-814-manifest.json').read_text())
        final = json.loads((lab / 'manifests/candidate-manifest.json').read_text())
        assert set(old['files']) == set(final['files'])
        changed = sorted(name for name in old['files'] if old['files'][name] != final['files'][name])
        assert changed == sorted(plan['allowed_changes_since_814'])
        save(evidence / 'non-test-source-equal-814.json', {'previous_revision': old['revision'],
             'final_revision': final['revision'], 'only_changed_files': changed,
             'all_other_tracked_blobs_identical': True, 'new_real_AV_or_full_migration_trial': False})
        same_recipe = ['docker/Dockerfile', '.dockerignore', 'setup.py', 'requirements.txt',
                       'requirements-docker.txt', '.github/workflows/docker-build.yml', 'deploy/sudoers.anetbbs', 'tests/conftest.py']
        comparison = {name: {kind: sha(root / 'source' / kind / name) for kind in ('base', 'candidate')} for name in same_recipe}
        assert all(value['base'] == value['candidate'] for value in comparison.values())
        save(evidence / 'same-official-recipe.json', comparison)
        save(evidence / 'runner-context.json', {key: os.environ.get(key) for key in ('GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'GITHUB_SHA', 'GITHUB_REPOSITORY', 'GITHUB_REF')})
        images = {}
        for kind in ('base', 'candidate'):
            capacity('build-' + kind)
            source, tag = root / 'source' / kind, root.name + ':' + kind
            command = DOCKER + ['buildx', 'build', '--progress=plain', '--platform', 'linux/amd64', '--load',
                               '-f', str(source / 'docker/Dockerfile'), '-t', tag]
            for name, value in PINNED_CONTEXTS.items():
                command += ['--build-context', name + '=' + value]
            command.append(str(source))
            save(evidence / ('build-' + kind + '-command.json'), {'command': command, 'Dockerfile_modified': False})
            with (evidence / ('build-' + kind + '.log')).open('wb') as stream:
                built = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=720)
            assert built.returncode == 0
            info = json.loads(subprocess.check_output(DOCKER + ['image', 'inspect', tag], text=True))[0]
            images[kind] = info['Id']
            save(evidence / ('image-' + kind + '-inspect.json'), info)
            verify_sources('after-build-' + kind)
        for index, file in enumerate(plan['candidate_focal_files']):
            phase('focal-' + str(index), 'candidate', images['candidate'], [file])
        phase('main-overlay', 'base', images['base'], plan['main_overlay_compatible_nodes'], overlay=True)
        for index, file in enumerate(plan['candidate_moderation_files']):
            phase('moderation-' + str(index), 'candidate', images['candidate'], [file])
        pair = {'base': json.loads((evidence / 'main-overlay/runtime-metadata.json').read_text()),
                'candidate': json.loads((evidence / 'focal-0/runtime-metadata.json').read_text())}
        for key in ('python', 'packages', 'pip_freeze', 'dpkg', 'anetbbs_distribution_version', 'anetbbs_direct_url'):
            assert pair['base'][key] == pair['candidate'][key], 'Different runtime: ' + key
        historical = json.loads((harness / 'reference/historical-ci-packages.json').read_text())
        differences = {name: {'historical': value, 'observed': pair['base']['packages'].get(name)}
                       for name, value in historical['packages'].items() if pair['base']['packages'].get(name) != value}
        save(evidence / 'environment-comparison.json', {'pair_versions_identical': True,
             'historical_observed_package_mismatches': differences, 'historical_complete_freeze_available': False})
        assert not differences and pair['base']['python'] == historical['python']
        verify_sources('final')
        result = 'FINAL_FOCAL_AND_MODERATION_PASS_WITH_EXPLICIT_MAIN_OVERLAY_CONTROLS'
    except Exception as caught:
        error = {'type': type(caught).__name__, 'message': str(caught)}
        raise
    finally:
        save(evidence / 'validation-receipt.json', {'result': result, 'error': error, 'plan': plan, 'phases': phases,
             'candidate_revision': plan['candidate'], 'base_application_revision': plan['base'],
             'main_result_scope': 'Original main app with only the final quota test file overlaid; three compatible nodes, not original-main fixture result',
             'official_build_and_test_result_claimed': False, 'production_contacted': False,
             'new_real_AV_or_full_migration_trial': False, 'payloads_exported': False,
             'runtime_output_excluded_from_evidence': str(runtime)})


if __name__ == '__main__':
    main()
