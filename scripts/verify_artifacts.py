"""Publish only the named public source image and its build metadata."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import tarfile

from build_source import cleanup_owned


ALLOWED = {'source-manifest.json', 'source-proof.json', 'base-lock.json', 'tool-versions.json',
           'recipe.original.Dockerfile', 'recipe.lock.Dockerfile', 'image-config.json',
           'runtime-isolation.json', 'packages.json', 'runtime-check.json', 'build.log.gz',
           'source-build-result.json', 'gks-k4-web-amd64.docker.tar.gz'}
ALLOWED.add('ownership.json')
ARCHIVE = 'gks-k4-web-amd64.docker.tar.gz'


def digest(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024**2), b''):
            value.update(block)
    return value.hexdigest()


def read_json(root, name):
    return json.loads((root / name).read_text(encoding='utf-8'))


def verify_image(root, result):
    assert result['status'] == 'PASS_SOURCE_BUILD_ONLY'
    assert result['cleanup_remaining_owned_containers'] == []
    assert result['cleanup_owned_tag_absent'] is True
    assert result['target'] == 'k4-web' and result['platform'] == 'linux/amd64'
    assert re.fullmatch('[0-9a-f]{40}', result['source_revision'])
    assert read_json(root, 'source-manifest.json')['revision'] == result['source_revision']
    assert read_json(root, 'source-proof.json')['source_context_unchanged'] is True
    probe = read_json(root, 'runtime-check.json')
    assert probe['status'] == 'PASS' and probe['data_empty'] and probe['runtime_config_and_git_absent'] and probe['signatures_absent']
    assert probe['uid'] == probe['gid'] == 1000 and probe['python_getcap'] == ''
    assert int(probe['CapEff'], 16) == int(probe['CapBnd'], 16) == 0 and probe['NoNewPrivs'] == '1'
    image = read_json(root, 'image-config.json')
    assert image['Id'] == result['image_id'] and image['Architecture'] == 'amd64' and image['Os'] == 'linux'
    assert image['Config']['Labels']['org.opencontainers.image.revision'] == result['source_revision']
    assert image['Config']['User'] == '1000:1000'
    archive = root / ARCHIVE
    assert 0 < archive.stat().st_size <= 6 * 1024**3
    assert digest(archive) == result['archive_SHA256'] and archive.stat().st_size == result['archive_bytes']
    with tarfile.open(archive, mode='r:gz') as tar:
        members = tar.getmembers()
        assert 0 < len(members) <= 2000 and sum(m.size for m in members) <= 20 * 1024**3
        assert len({m.name for m in members}) == len(members)
        for member in members:
            path = PurePosixPath(member.name)
            assert not path.is_absolute() and '..' not in path.parts and not member.issym() and not member.islnk()
            assert member.isfile() or member.isdir()
        manifest_member = tar.getmember('manifest.json')
        assert manifest_member.size < 1024**2
        manifest = json.load(tar.extractfile(manifest_member))
        assert len(manifest) == 1
        config_member = tar.getmember(manifest[0]['Config'])
        assert config_member.size < 4 * 1024**2
        config_data = tar.extractfile(config_member).read()
        assert 'sha256:' + hashlib.sha256(config_data).hexdigest() == result['image_id']
        config = json.loads(config_data)
        assert config['config']['Labels']['org.opencontainers.image.revision'] == result['source_revision']
        assert config['config']['User'] == '1000:1000'
    return {'docker_save_single_image': True, 'config_digest_matches_image_id': True,
            'OCI_revision_matches_source': True, 'outer_tar_paths_safe': True}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True, type=Path)
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(exist_ok=True)
    paths = list(root.iterdir())
    assert all(p.is_file() and not p.is_symlink() and p.name in ALLOWED for p in paths)
    cleanup = None
    if (root / 'ownership.json').exists():
        cleanup = cleanup_owned(read_json(root, 'ownership.json')['label_id'])
    result = read_json(root, 'source-build-result.json') if (root / 'source-build-result.json').exists() else {'status': 'NO_BUILD_RESULT'}
    checks, rejected = {}, []
    if result['status'] == 'PASS_SOURCE_BUILD_ONLY' and not (root / ARCHIVE).exists():
        rejected.append('MISSING_EXPECTED_IMAGE')
    if (root / ARCHIVE).exists():
        try:
            checks = verify_image(root, result)
        except Exception:
            # This is a new, owned, unsealed runner artifact. Withhold an
            # incomplete/unverified image; retain public diagnostic metadata.
            (root / ARCHIVE).unlink()
            rejected.append(ARCHIVE)
    for path in root.iterdir():
        if path.name == ARCHIVE:
            continue
        assert path.stat().st_size <= 64 * 1024**2, path.name
        if path.name == 'build.log.gz':
            with gzip.open(path, 'rb') as stream:
                data = stream.read(256 * 1024**2 + 1)
            assert len(data) <= 256 * 1024**2
        else:
            data = path.read_bytes()
        assert not data.startswith(b'SQLite format 3\0')
        data.decode('utf-8')
    receipt = {'status': 'PASS_PUBLIC_ALLOWLIST' if not rejected else 'FAIL_IMAGE_WITHHELD',
               'build_status': result['status'], 'image_checks': checks, 'rejected': rejected,
               'partial': result['status'] != 'PASS_SOURCE_BUILD_ONLY' or bool(rejected),
               'cleanup_rechecked': cleanup,
               'production_data_or_secret_inputs': False,
               'scope': 'Only public Git source image and build metadata. No runtime, signature database, user payload, DB, credential or production config acquisition.'}
    (root / 'collection-receipt.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
    entries = [f'{digest(path)}  {path.name}' for path in sorted(root.iterdir()) if path.is_file()]
    (root / 'SHA256SUMS').write_text('\n'.join(entries) + '\n', encoding='utf-8')
    print(json.dumps(receipt))
    assert not rejected


if __name__ == '__main__':
    main()
