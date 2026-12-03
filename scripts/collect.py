"""Collect only safe text evidence, never SQLite/state/payloads, even on failure."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

DOCKER = ['docker', '--host=unix:///var/run/docker.sock']
SAFE_SUFFIXES = {'.json', '.jsonl', '.log', '.txt'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--destination', required=True, type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    destination = args.destination.resolve()
    assert root.parent == Path('/var/tmp') and re.fullmatch(r'gks-pr55-av-[0-9a-f]{8}', root.name)
    assert destination.name == 'artifacts' and not destination.is_symlink()
    destination.mkdir(parents=True, exist_ok=True)
    selected = []

    def publish(relative, data):
        relative = Path(relative)
        assert not relative.is_absolute() and '..' not in relative.parts
        assert relative.suffix in SAFE_SUFFIXES, str(relative)
        assert not data.startswith(b'SQLite format 3\0'), str(relative)
        assert b'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!' not in data, str(relative)
        data.decode('utf-8')
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        selected.append({'path': relative.as_posix(), 'bytes': len(data),
                         'sha256': hashlib.sha256(data).hexdigest()})

    cleaned = []
    query = subprocess.run(DOCKER + ['ps', '-aq', '--filter', 'label=gks.pr55.environment=' + root.name],
                           capture_output=True, text=True, timeout=30, check=True)
    for identifier in query.stdout.split():
        info = json.loads(subprocess.check_output(DOCKER + ['inspect', identifier], text=True))[0]
        assert info['Config']['Labels']['gks.pr55.environment'] == root.name
        if info['State']['Running']:
            subprocess.run(DOCKER + ['kill', '--signal', 'KILL', identifier], check=True, capture_output=True)
            subprocess.run(DOCKER + ['wait', identifier], check=True, capture_output=True, timeout=30)
        logs = subprocess.run(DOCKER + ['logs', identifier], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, check=True).stdout
        final = json.loads(subprocess.check_output(DOCKER + ['inspect', identifier], text=True))[0]
        subprocess.run(DOCKER + ['rm', identifier], check=True, capture_output=True)
        cleaned.append(identifier)
        # Validate in memory before any bytes enter the artifact directory.
        publish('cleanup-' + identifier[:12] + '.log', logs)
        publish('cleanup-' + identifier[:12] + '.json', (json.dumps(final, indent=2) + '\n').encode('utf-8'))
    if root.exists():
        # Do not walk state, git objects, sources, signatures, or raw execution tar files.
        locations = [(root / 'setup-evidence', 'setup')]
        execution = root / 'execution'
        if execution.exists():
            for attempt in sorted(execution.iterdir()):
                assert attempt.is_dir() and re.fullmatch(r'attempt-[0-9a-f]{8}', attempt.name)
                locations.append((attempt / 'out', attempt.name))
        for directory, label in locations:
            if not directory.exists():
                continue
            for path in sorted(directory.rglob('*')):
                relative = path.relative_to(directory)
                assert not path.is_symlink(), str(path)
                if not path.is_file() or 'private' in relative.parts:
                    continue
                data = path.read_bytes()
                publish(Path(label) / relative, data)
    remaining = subprocess.check_output(DOCKER + ['ps', '-aq', '--filter',
                       'label=gks.pr55.environment=' + root.name], text=True).strip()
    assert not remaining, remaining
    (destination / 'collection-receipt.json').write_text(json.dumps({
        'scratch': str(root), 'files': selected, 'cleaned_owned_containers': cleaned,
        'remaining_owned_containers': [], 'state_or_payloads_exported': False,
        'safe_extensions_only': sorted(SAFE_SUFFIXES),
        'scope': 'Synthetic SQL row/schema snapshots, hashes, runtime metadata, and logs only; no SQLite binaries, backups, sample files, quarantine, app source, or signatures'}, indent=2) + '\n')
    for path in [destination, *destination.rglob('*')]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    print(json.dumps({'event': 'COLLECTED', 'files': len(selected), 'cleaned': len(cleaned)}), flush=True)


if __name__ == '__main__':
    main()
