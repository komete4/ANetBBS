"""Run all fifteen CI batches, retain every failure, and never declare CI green."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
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
    assert re.fullmatch(r'pr55-full-audit-[0-9a-f]{8}', root.name) and not root.exists()
    plan = json.loads((harness / 'reference/plan.json').read_text())
    assert re.fullmatch(r'[0-9a-f]{40}', plan['candidate'])
    os.umask(0o077)
    root.mkdir(mode=0o700)
    evidence = root / 'evidence'
    evidence.mkdir()
    results, error, status = [], None, 'PREPARATION_NOT_COMPLETED'
    deadline = time.monotonic() + 55 * 60  # Leave five minutes for safe collection/upload.

    def capacity(label):
        text = Path('/proc/meminfo').read_text()
        total = int(re.search(r'^MemTotal:\s+(\d+)', text, re.M)[1]) * 1024
        available = int(re.search(r'^MemAvailable:\s+(\d+)', text, re.M)[1]) * 1024
        report = {'meminfo': text, 'total_bytes': total, 'available_bytes': available,
                  'disk_free_bytes': shutil.disk_usage(root).free}
        save(evidence / ('capacity-' + label + '.json'), report)
        return report

    def verify_sources(label):
        reports = {}
        for kind in ('base', 'candidate'):
            manifest = json.loads((root / 'lab/manifests' / (kind + '-manifest.json')).read_text())
            source = root / 'source' / kind
            actual = {path.relative_to(source).as_posix(): sha(path) for path in source.rglob('*') if path.is_file()}
            assert actual == manifest['files'], kind
            reports[kind] = {'revision': manifest['revision'], 'files': len(actual), 'actual': actual}
        save(evidence / ('canonical-source-' + label + '.json'), reports)

    def owned(info):
        assert info['Config']['Labels']['pr55.audit.owner'] == root.name

    def container(label, image, arguments, watchdog):
        output = evidence / label
        output.mkdir()
        name = root.name + '-' + label
        record = {'label': label, 'kind': 'listing' if label == 'listing' else 'batch',
                  'classification': 'INFRASTRUCTURE_ERROR', 'exit_code': None, 'oom': False,
                  'outer_timeout': False, 'error': None, 'started': False, 'global_collection_deadline': False}
        command = DOCKER + ['run', '-d', '--name', name, '--label', 'pr55.audit.owner=' + root.name,
             '--network', 'none', '--cpus', '1', '--memory', '3g', '--memory-swap', '3g', '--pids-limit', '512',
             '-e', 'FLASK_ENV=testing',
             '--mount', f'type=bind,src={root}/lab,dst=/lab,readonly',
             '--mount', f'type=bind,src={output},dst=/evidence',
             '--mount', f'type=bind,src={root}/source/candidate/deploy/sudoers.anetbbs,dst=/app/deploy/sudoers.anetbbs,readonly',
             image, 'python', '/lab/batch_probe.py', *arguments]
        record['command'] = command
        started = time.monotonic()
        if label != 'listing' and started >= deadline:
            record['classification'] = 'NOT_STARTED_GLOBAL_COLLECTION_DEADLINE'
            record['global_collection_deadline'] = True
            record['seconds'] = 0
            save(output / 'host-batch-receipt.json', record)
            return record
        print(json.dumps({'event': 'START', 'label': label}), flush=True)
        try:
            verify_sources('before-' + label)
            subprocess.run(command, check=True, capture_output=True, timeout=30)
            record['started'] = True
            initial = json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0]
            owned(initial)
            host = initial['HostConfig']
            assert initial['Image'] == image and initial['Config']['User'] == ''
            assert initial['Config']['Entrypoint'] == ['/usr/bin/tini', '--']
            assert host['NetworkMode'] == 'none' and host['Memory'] == host['MemorySwap'] == 3 * 1024**3
            assert host['NanoCpus'] == 10**9 and host['PidsLimit'] == 512
            assert not host['OomKillDisable']
            assert not host.get('Tmpfs') and not host['ReadonlyRootfs'] and not host['PortBindings']
            assert {mount['Destination']: mount['RW'] for mount in initial['Mounts']} == {
                '/lab': False, '/evidence': True, '/app/deploy/sudoers.anetbbs': False}
            save(output / 'container-initial-inspect.json', initial)
            try:
                waited = subprocess.run(DOCKER + ['wait', name], check=True, capture_output=True, text=True, timeout=max(1, min(watchdog, deadline - time.monotonic())))
                record['exit_code'] = int(waited.stdout.strip())
            except subprocess.TimeoutExpired:
                record['outer_timeout'] = True
                record['global_collection_deadline'] = time.monotonic() >= deadline - 1
                owned(json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0])
                subprocess.run(DOCKER + ['kill', '--signal', 'KILL', name], check=True, capture_output=True)
                record['exit_code'] = int(subprocess.check_output(DOCKER + ['wait', name], text=True).strip())
            final = json.loads(subprocess.check_output(DOCKER + ['inspect', name], text=True))[0]
            record['oom'] = final['State']['OOMKilled']
            save(output / 'container-final-inspect.json', final)
            with (output / 'container.log').open('wb') as stream:
                subprocess.run(DOCKER + ['logs', name], stdout=stream, stderr=subprocess.STDOUT, check=True)
            if label == 'listing':
                assert record['exit_code'] == 0 and not record['oom'] and not record['outer_timeout']
                record['classification'] = 'LISTING_OK'
            else:
                receipt_path = output / 'batch-receipt.json'
                receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else None
                record['native_batch_receipt'] = receipt
                def oom_kills(snapshot):
                    for field in ('memory.events', 'memory/memory.oom_control'):
                        value = snapshot.get(field)
                        if value:
                            counters = dict(line.split() for line in value.splitlines())
                            if 'oom_kill' in counters:
                                return int(counters['oom_kill'])
                    return 0
                record['cgroup_oom_kill_delta'] = max(0, oom_kills(receipt['cgroup_memory_after']) -
                    oom_kills(receipt['cgroup_memory_before'])) if receipt else 0
                xml = output / 'results.xml'
                failures, errors, skipped, cases = [], [], [], []
                if xml.exists():
                    parsed = ET.parse(xml)
                    for case in parsed.iter('testcase'):
                        item = {'classname': case.attrib.get('classname'), 'name': case.attrib.get('name'),
                                'file': case.attrib.get('file'), 'time': case.attrib.get('time')}
                        cases.append(item)
                        for tag, target in [('failure', failures), ('error', errors), ('skipped', skipped)]:
                            for node in case.findall(tag):
                                target.append({**item, 'type': node.attrib.get('type'),
                                               'message': node.attrib.get('message'), 'text': node.text})
                record['junit'] = {'testcase_count': len(cases), 'failures': failures, 'errors': errors,
                                   'skipped': skipped, 'xml_present': xml.exists()}
                if record['oom'] or record['cgroup_oom_kill_delta']:
                    record['classification'] = 'OOM_AT_3GIB_CAP'
                elif record['global_collection_deadline']:
                    record['classification'] = 'GLOBAL_COLLECTION_DEADLINE_INTERRUPTED'
                elif record['outer_timeout']:
                    record['classification'] = 'OUTER_WATCHDOG_TIMEOUT'
                elif receipt and receipt['gnu_timeout_observed']:
                    record['classification'] = 'PYTEST_15MIN_TIMEOUT'
                elif not receipt:
                    record['classification'] = 'MISSING_BATCH_RECEIPT_INFRASTRUCTURE'
                elif receipt['postcheck_errors']:
                    record['classification'] = 'POSTCHECK_ERROR_WITH_RECORDED_TEST_EXIT'
                elif record['exit_code'] == 0 and not failures and not errors and xml.exists():
                    record['classification'] = 'PASS_WITH_RECORDED_SKIPS'
                elif record['exit_code'] == 1 and (failures or errors):
                    record['classification'] = 'TEST_FAILURES'
                elif errors or record['exit_code'] in (2, 3, 4, 5):
                    record['classification'] = 'PYTEST_COLLECTION_OR_USAGE_ERROR'
                else:
                    record['classification'] = 'UNEXPLAINED_PYTEST_OR_SIGNAL_EXIT'
                save(output / 'junit-summary.json', record['junit'])
            verify_sources('after-' + label)
        except Exception as caught:
            record['error'] = {'type': type(caught).__name__, 'message': str(caught)}
            record['classification'] = 'HARNESS_OR_INFRASTRUCTURE_ERROR'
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
            record['seconds'] = time.monotonic() - started
            save(output / 'host-batch-receipt.json', record)
            print(json.dumps({'event': 'DONE', 'label': label, 'classification': record['classification'],
                              'exit': record['exit_code'], 'seconds': record['seconds']}), flush=True)
        return record

    try:
        initial = capacity('preparation')
        assert initial['available_bytes'] >= 4 * 1024**3 and initial['disk_free_bytes'] > 4 * 1024**3
        lab = root / 'lab'
        (lab / 'manifests').mkdir(parents=True)
        shutil.copyfile(harness / 'scripts/batch_probe.py', lab / 'batch_probe.py')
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
        save(evidence / 'runtime-scope.json', {'candidate': plan['candidate'], 'reference': old['revision'],
             'only_changed_test_files': changed, 'all_other_tracked_blobs_identical': True})
        source, tag = root / 'source/candidate', root.name + ':candidate'
        command = DOCKER + ['buildx', 'build', '--progress=plain', '--platform', 'linux/amd64', '--load',
                           '-f', str(source / 'docker/Dockerfile'), '-t', tag]
        for name, value in PINNED_CONTEXTS.items():
            command += ['--build-context', name + '=' + value]
        command.append(str(source))
        save(evidence / 'build-command.json', {'command': command, 'Dockerfile_modified': False})
        with (evidence / 'build.log').open('wb') as stream:
            built = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, timeout=720)
        assert built.returncode == 0
        image_info = json.loads(subprocess.check_output(DOCKER + ['image', 'inspect', tag], text=True))[0]
        image = image_info['Id']
        save(evidence / 'image-inspect.json', image_info)
        available = capacity('batch-preflight')
        if available['total_bytes'] >= 12 * 1024**3 and available['available_bytes'] >= 11 * 1024**3:
            workers = 3
        else:
            assert available['available_bytes'] >= 4 * 1024**3
            workers = 1
        save(evidence / 'parallelism.json', {'workers': workers, 'measured': available,
             'per_container_memory_bytes': 3 * 1024**3, 'per_container_swap_bytes': 3 * 1024**3,
             'per_container_cpus': 1, 'pids': 512, 'resource_limits_disabled': False})
        listing = container('listing', image, ['--list'], 300)
        assert listing['classification'] == 'LISTING_OK', listing
        shutil.copyfile(evidence / 'listing/batches.json', lab / 'batches.json')
        runtime = json.loads((evidence / 'listing/runtime-metadata.json').read_text())
        historical = json.loads((harness / 'reference/historical-ci-packages.json').read_text())
        mismatches = {name: {'historical': value, 'observed': runtime['packages'].get(name)}
                      for name, value in historical['packages'].items() if runtime['packages'].get(name) != value}
        save(evidence / 'environment-comparison.json', {'python': runtime['python'],
             'historical_python': historical['python'], 'historical_observed_package_mismatches': mismatches,
             'historical_complete_apt_pip_freeze_available': False,
             'scope': 'Recorded diagnostic environment, not a byte-identical historical CI image claim'})
        batches = json.loads((lab / 'batches.json').read_text())['batches']
        assert list(batches) == [str(index).zfill(2) for index in range(15)]
        status = 'BATCHES_IN_PROGRESS'
        save(evidence / 'audit-progress.json', {'status': status, 'candidate': plan['candidate'], 'planned_batches': 15,
             'workers': workers, 'completed_batches': [], 'official_CI_green_claimed': False})
        with ThreadPoolExecutor(max_workers=workers) as pool:
            jobs = {pool.submit(container, 'batch-' + number, image, ['--batch', number], 1050): number for number in batches}
            for future in as_completed(jobs):
                number = jobs[future]
                try:
                    record = future.result()
                except Exception as caught:
                    record = {'label': 'batch-' + number, 'classification': 'UNHANDLED_INFRASTRUCTURE_ERROR',
                              'error': {'type': type(caught).__name__, 'message': str(caught)}}
                results.append(record)
                save(evidence / 'audit-progress.json', {'status': status, 'candidate': plan['candidate'], 'planned_batches': 15,
                     'workers': workers, 'completed_batches': sorted(results, key=lambda value: value['label']),
                     'official_CI_green_claimed': False})
        results.sort(key=lambda value: value['label'])
        infra = [row for row in results if row['classification'] not in ('PASS_WITH_RECORDED_SKIPS', 'TEST_FAILURES')]
        failed = [row for row in results if row['classification'] == 'TEST_FAILURES']
        status = 'COMPLETED_WITH_INFRASTRUCTURE_OR_LIMIT_ERRORS' if infra else (
            'COMPLETED_WITH_TEST_FAILURES' if failed else 'ALL_BATCHES_DIAGNOSTIC_PASS')
        save(evidence / 'all-test-failures.json', [{'batch': row['label'], 'failures': row.get('junit', {}).get('failures', []),
             'errors': row.get('junit', {}).get('errors', []), 'classification': row['classification']}
             for row in results if row['classification'] != 'PASS_WITH_RECORDED_SKIPS'])
        verify_sources('final')
    except Exception as caught:
        error = {'type': type(caught).__name__, 'message': str(caught)}
        status = 'PREPARATION_OR_AUDIT_ERROR'
    finally:
        save(evidence / 'audit-receipt.json', {'status': status, 'error': error, 'plan': plan,
             'candidate_is_separate_diagnostic_branch_not_PR_head': True,
             'completed_batches': results, 'planned_batches': 15,
             'all_batches_attempted': len(results) == 15 and all(row.get('started') for row in results),
             'all_batches_completed': len(results) == 15 and all(row['classification'] in ('PASS_WITH_RECORDED_SKIPS', 'TEST_FAILURES') for row in results),
             'pytest_fail_fast_enabled': False, 'failures_hidden': False, 'official_CI_green_claimed': False,
             'new_real_AV_or_production_migration': False, 'production_contacted': False,
             'global_workflow_limit_minutes': 60, 'internal_collection_deadline_minutes': 55, 'partial_results_honest_if_global_limit_reached': True})
    raise SystemExit(0 if status == 'ALL_BATCHES_DIAGNOSTIC_PASS' else 1)


if __name__ == '__main__':
    main()
