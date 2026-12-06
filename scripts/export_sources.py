"""Export canonical Git blob bytes; no checkout filters or app imports."""
import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess



def export(repository, revision, target, expected):
    """Verify tree/blob identities and materialize an exact complete file set."""
    assert not target.exists(), target
    actual_commit = subprocess.check_output(
        ['git', '-C', str(repository), 'rev-parse', revision + '^{commit}'], text=True).strip()
    assert actual_commit == revision
    tree = subprocess.check_output(['git', '-C', str(repository), 'ls-tree', '-rz', '--full-tree', revision])
    entries = []
    for row in tree.split(b'\0'):
        if not row:
            continue
        metadata, raw_name = row.split(b'\t', 1)
        mode, kind, oid = metadata.decode('ascii').split()
        name = raw_name.decode('utf-8')
        path = PurePosixPath(name)
        assert mode in ('100644', '100755') and kind == 'blob', (name, mode, kind)
        assert not path.is_absolute() and '..' not in path.parts and '\\' not in name
        entries.append((name, mode, oid))
    assert {name for name, _, _ in entries} == set(expected['files'])
    target.mkdir(parents=True)
    blobs, actual = {}, {}
    reader = subprocess.Popen(['git', '-C', str(repository), 'cat-file', '--batch'],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        for name, mode, oid in entries:
            reader.stdin.write((oid + '\n').encode('ascii'))
            reader.stdin.flush()
            header = reader.stdout.readline().decode('ascii').strip().split()
            assert header[:2] == [oid, 'blob'], header
            size = int(header[2])
            data = reader.stdout.read(size)
            assert len(data) == size and reader.stdout.read(1) == b'\n'
            assert hashlib.sha1(b'blob ' + str(size).encode('ascii') + b'\0' + data).hexdigest() == oid
            digest = hashlib.sha256(data).hexdigest()
            assert digest == expected['files'][name], name
            destination = target / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            destination.chmod(0o755 if mode == '100755' else 0o644)
            actual[name] = digest
            blobs[name] = {'git_blob_sha1': oid, 'sha256': digest, 'mode': mode, 'bytes': size}
        reader.stdin.close()
        assert reader.wait(timeout=30) == 0
    finally:
        if reader.poll() is None:
            reader.kill()
            reader.wait(timeout=30)
    assert actual == expected['files']
    return {'revision': revision, 'files': blobs, 'file_count': len(blobs),
            'method': 'git ls-tree + cat-file --batch; Git blob SHA1 and canonical SHA256 per file'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--harness', required=True, type=Path)
    parser.add_argument('--local-repository', type=Path, help='Read-only local validation, no fetch')
    args = parser.parse_args()
    plan = json.loads((args.harness / 'reference/plan.json').read_text())
    assert plan['schema'] == '938c5b94d96d5541a7272b46de3edd31d417fa8d'
    assert re.fullmatch(r'[0-9a-f]{40}', plan['candidate']), 'Final candidate SHA not supplied'
    revisions = {kind: (plan[kind], 'komete4/ANetBBS' if kind == 'candidate' else 'anetonline/ANetBBS', plan[kind + '_blobs'])
                 for kind in ('schema', 'control', 'candidate')}
    root = args.root.resolve()
    evidence = root / 'setup-evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    repository = args.local_repository
    if repository is None:
        repository = root / 'git-objects'
        repository.mkdir()
        subprocess.run(['git', 'init', '--bare', str(repository)], check=True, capture_output=True)
        for kind, (revision, remote, _) in revisions.items():
            requested = plan['candidate_ref'] if kind == 'candidate' else revision
            command = ['git', '-C', str(repository), '-c', 'credential.helper=', 'fetch',
                       '--depth=1', '--no-tags', 'https://github.com/' + remote + '.git', requested]
            report = {'kind': kind, 'locked_revision': revision, 'requested_ref': requested, 'command': command}
            try:
                process = subprocess.run(command, timeout=180, capture_output=True)
                report.update(exit_code=process.returncode, stdout=process.stdout.decode('utf-8', errors='replace'),
                              stderr=process.stderr.decode('utf-8', errors='replace'))
                if process.returncode == 0:
                    actual = subprocess.check_output(['git', '-C', str(repository), 'rev-parse', 'FETCH_HEAD^{commit}'],
                                                     text=True, timeout=30).strip()
                    report['FETCH_HEAD'] = actual
                    report['locked_revision_equal'] = actual == revision
            except subprocess.TimeoutExpired as error:
                report.update(exit_code=None, timeout=True,
                              stdout=(error.stdout or b'').decode('utf-8', errors='replace'),
                              stderr=(error.stderr or b'').decode('utf-8', errors='replace'))
                raise
            finally:
                (evidence / ('fetch-' + kind + '.json')).write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
            assert report['exit_code'] == 0, 'Source fetch failed; exact Git stdout/stderr retained in setup evidence'
            assert report['locked_revision_equal'], 'Advertised branch moved; refusing any source other than the locked SHA'
    for kind, (revision, _, count) in revisions.items():
        manifest_path = args.harness / 'lab' / (kind + '-manifest.json')
        expected = json.loads(manifest_path.read_text(encoding='utf-8'))
        assert expected['revision'] == revision and len(expected['files']) == count
        report = export(repository, revision, root / 'source' / kind, expected)
        (evidence / (kind + '-git-blobs.json')).write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        print(json.dumps({'source': kind, 'revision': revision, 'blobs_verified': count}), flush=True)


if __name__ == '__main__':
    main()
