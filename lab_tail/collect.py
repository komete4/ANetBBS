"""Export only sanitized text evidence; never walk app/container runtime files."""
import base64
import gzip
import hashlib
import json
import re
import sys
import xml.etree.ElementTree as ET

PHASE_FILES = {'source-before.json', 'source-after.json', 'packages.json',
               'results.xml', 'phase-result.json', 'runtime-isolation.json', 'container.log'}


def sanitize(text):
    # Runtime only on the Linux runner, never evaluated by Windows static checks.
    assert sys.platform.startswith('linux')
    eicar = base64.b64decode('WDVPIVAlQEFQWzRcUFpYNTQoUF4pN0NDKTd9JEVJQ0FSLVNUQU5EQVJELUFOVElWSVJVUy1URVNULUZJTEUhJEgrSCo=').decode('ascii')
    text = text.replace(eicar, '[INERT_AV_TEST_VALUE_REDACTED]')
    text = re.sub(r'(?im)((?:SECRET_KEY|PASSWORD|AUTH_TOKEN|API_KEY)\s*[\"\x27]?\s*(?:=|:)\s*)[^\r\n<]+',
                  r'\1[REDACTED_SYNTHETIC_VALUE]', text)
    return text


def publish(source, destination):
    assert source.is_file() and not source.is_symlink() and source.stat().st_size <= 64 * 1024**2
    body = source.read_bytes()
    assert not body.startswith(b'SQLite format 3\0')
    text = body.decode('utf-8')
    if source.suffix == '.xml':
        tree = ET.fromstring(text)
        for node in tree.iter():
            if node.text:
                node.text = sanitize(node.text)
            if node.tail:
                node.tail = sanitize(node.tail)
            for key, value in list(node.attrib.items()):
                node.set(key, sanitize(value))
        text = ET.tostring(tree, encoding='unicode')
    elif source.suffix != '.json':
        text = sanitize(text)
    else:
        json.loads(text)
    destination.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode('utf-8')
    if source.name.endswith('.log'):
        destination = destination.with_suffix('.log.gz')
        data = gzip.compress(data, mtime=0)
    destination.write_bytes(data)
    return destination


def collect(scratch, output, phase_names):
    assert not any(output.iterdir())
    records = []
    for name in ('run-result.json', 'source-proof.json', 'source-manifest.json', 'base-manifest.json',
                 'plan.json', 'image-config.json', 'build.log'):
        path = scratch / name
        if path.exists():
            records.append(publish(path, output / name))
    for phase in phase_names:
        directory = scratch / 'evidence' / phase
        for name in sorted(PHASE_FILES):
            path = directory / name
            if path.exists():
                records.append(publish(path, output / phase / name))
    sums = ''.join(hashlib.sha256(p.read_bytes()).hexdigest() + '  ' + p.relative_to(output).as_posix() + '\n'
                   for p in sorted(records))
    (output / 'SHA256SUMS').write_text(sums)
    result = json.loads((scratch / 'run-result.json').read_text())
    (output / 'collection-receipt.json').write_text(json.dumps({
        'status': 'PASS_TEXT_ALLOWLIST', 'files': len(records), 'app_data_or_DB_exported': False,
        'partial': not result['completed_all_planned_phases'],
        'scope': 'Fixed files in evidence only, never application runtime; logs/XML sanitized before export'
    }, indent=2) + '\n')
