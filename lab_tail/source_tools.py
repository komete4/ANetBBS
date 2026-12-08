"""Canonical public-source export helpers reused from reviewed126e6c86. No app imports."""
import hashlib
import json
from pathlib import PurePosixPath
import subprocess

def sha256(data):
    return hashlib.sha256(data).hexdigest()


def file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024**2), b''):
            digest.update(block)
    return digest.hexdigest()


def run(command, *, cwd=None, input=None, timeout=120):
    return subprocess.run(command, cwd=cwd, input=input, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=True, timeout=timeout).stdout


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def object_data(process, object_id):
    process.stdin.write((object_id + '\n').encode())
    process.stdin.flush()
    header = process.stdout.readline().decode().strip().split()
    assert len(header) == 3 and header[:2] == [object_id, 'blob'], header
    size = int(header[2])
    data = process.stdout.read(size)
    assert len(data) == size and process.stdout.read(1) == b'\n'
    assert hashlib.sha1(f'blob {size}\0'.encode() + data).hexdigest() == object_id
    return data


def export_source(repository, revision, context):
    assert run(['git', 'cat-file', '-t', revision], cwd=repository).strip() == b'commit'
    assert run(['git', 'rev-parse', revision + '^{commit}'], cwd=repository).decode().strip() == revision
    context.mkdir()
    records = run(['git', 'ls-tree', '-rz', '--full-tree', revision], cwd=repository).split(b'\0')
    files = {}
    process = subprocess.Popen(['git', 'cat-file', '--batch'], cwd=repository,
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        for record in filter(None, records):
            fields, raw_path = record.split(b'\t', 1)
            mode, kind, object_id = fields.decode().split()
            path = raw_path.decode('utf-8')
            pure = PurePosixPath(path)
            assert not pure.is_absolute() and '..' not in pure.parts and '\\' not in path
            assert kind == 'blob' and mode in {'100644', '100755'}, (path, mode, kind)
            assert pure.parts[0] not in {'data', 'logs', 'instance', '.git'}
            assert pure.name != '.env' and not (pure.name.startswith('.env.') and not pure.name.endswith('.example'))
            assert path != 'mrc/bridge/config.json'
            data = object_data(process, object_id)
            assert not data.startswith(b'SQLite format 3\0'), path
            destination = context / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            destination.chmod(0o755 if mode == '100755' else 0o644)
            files[path] = {'git_blob_SHA1': object_id, 'SHA256': sha256(data), 'mode': mode, 'bytes': len(data)}
    finally:
        process.stdin.close()
        process.stdout.close()
        assert process.wait(timeout=30) == 0
    return {'revision': revision, 'tree': run(['git', 'rev-parse', revision + '^{tree}'], cwd=repository).decode().strip(),
            'file_count': len(files), 'files': files}


def guard_source(context, manifest):
    actual = {p.relative_to(context).as_posix() for p in context.rglob('*') if p.is_file()}
    assert actual == set(manifest['files'])
    for path, expected in manifest['files'].items():
        file = context / path
        assert not file.is_symlink() and sha256(file.read_bytes()) == expected['SHA256'], path
        assert file.stat().st_mode & 0o777 == (0o755 if expected['mode'] == '100755' else 0o644), path
    return {'status': 'PASS', 'file_count': len(actual), 'tracked_byte_or_mode_mutations': 0, 'untracked_files': 0}
