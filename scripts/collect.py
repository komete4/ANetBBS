"""Clean only owned containers; export validated evidence, never runtime state."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import zlib
import xml.etree.ElementTree as ET

from run_lab import redact_text, sanitized_logs


DOCKER = ['docker', '--host=unix:///var/run/docker.sock']
OWNER = 'pr55.review.owner'
SAFE_SUFFIXES = {'.json', '.jsonl', '.log', '.xml', '.png'}
PRIVATE_KEYS = {'secret_key', 'password', 'csrf_token', 'session_cookie', 'cookie',
                'authorization', 'set-cookie', 'storage_state', 'storagestate'}


def validate_json(value):
    if isinstance(value, dict):
        for key, child in value.items():
            assert str(key).lower() not in PRIVATE_KEYS, 'Private structured field'
            validate_json(child)
    elif isinstance(value, list):
        for child in value:
            validate_json(child)


def validate_png(data):
    assert data.startswith(b'\x89PNG\r\n\x1a\n'), 'Invalid PNG signature'
    offset, kinds = 8, []
    while offset < len(data):
        assert offset + 12 <= len(data), 'Truncated PNG chunk'
        size = struct.unpack('>I', data[offset:offset + 4])[0]
        kind = data[offset + 4:offset + 8]
        assert kind in {b'IHDR', b'IDAT', b'IEND', b'PLTE', b'tRNS', b'sRGB', b'gAMA', b'cHRM', b'pHYs'}, 'PNG metadata chunk excluded'
        end = offset + 12 + size
        assert end <= len(data), 'Truncated PNG data'
        assert zlib.crc32(data[offset + 4:end - 4]) & 0xffffffff == struct.unpack('>I', data[end - 4:end])[0], 'PNG CRC mismatch'
        if kind == b'IHDR':
            assert size == 13
            width, height = struct.unpack('>II', data[offset + 8:offset + 16])
            assert 0 < width <= 8192 and 0 < height <= 8192, 'PNG dimensions exceed evidence limit'
        kinds.append(kind)
        offset = end
    assert kinds[0] == b'IHDR' and kinds[-1] == b'IEND' and b'IDAT' in kinds, 'Invalid PNG structure'


def validate(relative, data):
    assert not relative.is_absolute() and '..' not in relative.parts
    assert relative.suffix in SAFE_SUFFIXES, 'Excluded extension'
    assert len(data) <= 32 * 1024**2, 'Evidence file too large'
    assert b'SQLite format 3\0' not in data, 'SQLite binary excluded'
    assert b'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!' not in data, 'Raw payload excluded'
    if relative.suffix == '.png':
        validate_png(data)
        return
    text = data.decode('utf-8')
    assert '\0' not in text, 'Binary text excluded'
    assert not re.search(r'(?im)^\s*(?:set-cookie|cookie|authorization)\s*:', text), 'Authentication header excluded'
    assert not re.search(r'(?i)\b(?:SECRET_KEY|CSRF_TOKEN|SESSION_COOKIE)\s*=', text), 'Secret assignment excluded'
    if relative.suffix == '.json':
        validate_json(json.loads(text))
    if relative.suffix == '.jsonl':
        for line in text.splitlines():
            if line.strip():
                validate_json(json.loads(line))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--destination', required=True, type=Path)
    args = parser.parse_args()
    root, destination = args.root.resolve(), args.destination.resolve()
    assert root.parent == Path('/var/tmp') and re.fullmatch(r'pr55-review-[0-9a-f]{8}', root.name)
    assert destination.name == 'artifacts' and not destination.is_symlink()
    destination.mkdir(parents=True, exist_ok=True)
    assert not any(destination.iterdir()), 'Use a fresh artifact directory'
    selected, rejected, cleanup_buffers, cleaned = [], [], [], []
    total = 0

    def publish(relative, data):
        nonlocal total
        relative = Path(relative)
        try:
            if relative.suffix == '.log':
                data = redact_text(data.decode('utf-8')).encode('utf-8')
            elif relative.suffix == '.xml':
                tree = ET.fromstring(data)
                for node in tree.iter():
                    if node.text:
                        node.text = redact_text(node.text)
                    if node.tail:
                        node.tail = redact_text(node.tail)
                    node.attrib.update({key: redact_text(value) for key, value in node.attrib.items()})
                data = ET.tostring(tree, encoding='utf-8', xml_declaration=True)
            validate(relative, data)
            assert total + len(data) <= 192 * 1024**2, 'Total evidence limit exceeded'
        except (AssertionError, UnicodeDecodeError, ValueError, struct.error, ET.ParseError) as error:
            rejected.append({'path': relative.as_posix(), 'reason': str(error)[:160]})
            return
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        total += len(data)
        selected.append({'path': relative.as_posix(), 'bytes': len(data),
                         'sha256': hashlib.sha256(data).hexdigest()})

    # Finish cleanup before validating or writing any possibly unsafe log bytes.
    query = subprocess.run(DOCKER + ['ps', '-aq', '--filter', 'label=' + OWNER + '=' + root.name],
                           capture_output=True, text=True, timeout=30, check=True)
    for identifier in query.stdout.split():
        info = json.loads(subprocess.check_output(DOCKER + ['inspect', identifier], text=True, timeout=30))[0]
        assert info['Config']['Labels'][OWNER] == root.name
        if info['State']['Running']:
            subprocess.run(DOCKER + ['kill', '--signal', 'KILL', identifier], check=True, capture_output=True, timeout=30)
            subprocess.run(DOCKER + ['wait', identifier], check=True, capture_output=True, timeout=30)
        logs = subprocess.run(DOCKER + ['logs', identifier], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, check=True, timeout=30).stdout
        states = [Path(mount['Source']) for mount in info['Mounts'] if mount['Destination'] == '/state']
        assert len(states) == 1 and not states[0].is_symlink()
        state = states[0].resolve()
        assert state.parent == root / 'runtime-state', 'Only this owned synthetic state may supply redactions'
        logs = sanitized_logs(logs, state)
        final = json.loads(subprocess.check_output(DOCKER + ['inspect', identifier], text=True, timeout=30))[0]
        subprocess.run(DOCKER + ['rm', identifier], check=True, capture_output=True, timeout=30)
        cleaned.append(identifier)
        cleanup_buffers.extend([(Path('cleanup-' + identifier[:12] + '.log'), logs),
                                (Path('cleanup-' + identifier[:12] + '.json'), (json.dumps(final, indent=2) + '\n').encode())])
    remaining = subprocess.check_output(DOCKER + ['ps', '-aq', '--filter', 'label=' + OWNER + '=' + root.name], text=True, timeout=30).strip()
    assert not remaining, remaining
    for relative, data in cleanup_buffers:
        publish(relative, data)
    for directory, label in ((root / 'setup-evidence', 'setup'), (root / 'evidence', 'evidence')):
        if not directory.exists():
            continue
        for path in sorted(directory.rglob('*')):
            relative = path.relative_to(directory)
            if path.is_symlink():
                rejected.append({'path': label + '/' + relative.as_posix(), 'reason': 'Symlink excluded'})
                continue
            if not path.is_file() or 'private' in relative.parts:
                continue
            publish(Path(label) / relative, path.read_bytes())
    receipt_path = root / 'evidence/lab-receipt.json'
    receipt = json.loads(receipt_path.read_text()) if receipt_path.is_file() else {}
    complete = receipt.get('result') == 'STARTUP_DEFAULT_POLICY_FTP_MODERATION_REGRESSIONS_PASS'
    collection = {'scratch': str(root), 'files': selected, 'bytes': total,
                  'cleaned_owned_containers': cleaned, 'remaining_owned_containers': [],
                  'rejected_files': rejected, 'partial': not complete,
                  'runtime_state_or_payloads_exported': False, 'safe_extensions_only': sorted(SAFE_SUFFIXES),
                  'scope': 'Only setup/evidence directories; never walks runtime-state, source, Git objects, browser profiles, cookies, DBs or private payloads'}
    (destination / 'collection-receipt.json').write_text(json.dumps(collection, indent=2) + '\n', encoding='utf-8')
    for path in [destination, *destination.rglob('*')]:
        path.chmod(0o755 if path.is_dir() else 0o644)
    print(json.dumps({'event': 'COLLECTED', 'files': len(selected), 'partial': not complete,
                      'rejected': len(rejected), 'cleaned': len(cleaned)}), flush=True)
    assert not rejected, 'Unsafe evidence rejected; see collection receipt'


if __name__ == '__main__':
    main()
