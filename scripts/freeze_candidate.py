"""Freeze exact source manifests locally; no checkout/app import or network."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

BASE = '2f0920199550d20ff5a57df0f74e5466eb193a82'
PENDING = 'PENDING_FINAL_CANDIDATE_SHA'


def manifest(repository, revision):
    tree = subprocess.check_output(['git', '-C', str(repository), 'ls-tree', '-rz', '--full-tree', revision])
    files = {}
    reader = subprocess.Popen(['git', '-C', str(repository), 'cat-file', '--batch'],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        for row in tree.split(b'\0'):
            if not row:
                continue
            meta, name = row.split(b'\t', 1)
            mode, kind, oid = meta.decode().split()
            assert kind == 'blob' and mode in ('100644', '100755')
            reader.stdin.write((oid + '\n').encode()); reader.stdin.flush()
            header = reader.stdout.readline().decode().split()
            assert header[:2] == [oid, 'blob']
            size = int(header[2]); data = reader.stdout.read(size)
            assert len(data) == size and reader.stdout.read(1) == b'\n'
            assert hashlib.sha1(b'blob ' + str(size).encode() + b'\0' + data).hexdigest() == oid
            files[name.decode('utf-8')] = hashlib.sha256(data).hexdigest()
        reader.stdin.close(); assert reader.wait(timeout=30) == 0
    finally:
        if reader.poll() is None:
            reader.kill(); reader.wait(timeout=30)
    return {'revision': revision, 'files': files}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', type=Path, required=True)
    parser.add_argument('--candidate')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    plan = json.loads((root / 'reference/plan.json').read_text(encoding='utf-8'))
    base = manifest(args.repository, BASE)
    candidate = {'revision': PENDING, 'files': {}}
    if args.candidate:
        assert re.fullmatch(r'[0-9a-f]{40}', args.candidate)
        actual = subprocess.check_output(['git', '-C', str(args.repository), 'rev-parse', args.candidate + '^{commit}'], text=True).strip()
        assert actual == args.candidate
        subprocess.run(['git', '-C', str(args.repository), 'merge-base', '--is-ancestor', BASE, actual], check=True)
        changed = subprocess.check_output(['git', '-C', str(args.repository), 'diff', '--name-only', BASE, actual], text=True).splitlines()
        assert changed and set(changed) <= {'anetbbs/web_shutdown.py', 'tests/test_web_shutdown.py', 'docs/44-graceful-shutdown.md'}, changed
        candidate = manifest(args.repository, actual)
    plan.update(base=BASE, candidate=candidate['revision'], base_blobs=len(base['files']),
                candidate_blobs=len(candidate['files']))
    for kind, value in [('base', base), ('candidate', candidate)]:
        (root / 'lab' / (kind + '-manifest.json')).write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    (root / 'reference/plan.json').write_text(json.dumps(plan, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({'base': BASE, 'candidate': candidate['revision'], 'base_blobs': len(base['files']),
                      'candidate_blobs': len(candidate['files']), 'source_or_app_executed': False}))


if __name__ == '__main__':
    main()
