"""Verify a saved image's complete primary OCI chain without Docker."""
import gzip
import hashlib
import io
import json
from pathlib import PurePosixPath
import re
import tarfile

INDEX_TYPES = {'application/vnd.oci.image.index.v1+json', 'application/vnd.docker.distribution.manifest.list.v2+json'}
MANIFEST_TYPES = {'application/vnd.oci.image.manifest.v1+json', 'application/vnd.docker.distribution.manifest.v2+json'}
CONFIG_TYPES = {'application/vnd.oci.image.config.v1+json', 'application/vnd.docker.container.image.v1+json'}
GZIP_LAYERS = {'application/vnd.oci.image.layer.v1.tar+gzip', 'application/vnd.docker.image.rootfs.diff.tar.gzip'}
TAR_LAYERS = {'application/vnd.oci.image.layer.v1.tar', 'application/vnd.docker.image.rootfs.diff.tar'}


class HashReader:
    def __init__(self, stream, prefix):
        self.stream, self.prefix = stream, prefix
        self.hash, self.size = hashlib.sha256(), 0

    def read(self, size=-1):
        if size < 0:
            data, self.prefix = self.prefix + self.stream.read(), b''
        else:
            data, self.prefix = self.prefix[:size], self.prefix[size:]
            if len(data) < size:
                data += self.stream.read(size - len(data))
        self.hash.update(data)
        self.size += len(data)
        return data


def archive_records(archive):
    records, count, stored, expanded = {}, 0, 0, 0
    with tarfile.open(archive, mode='r|gz') as tar:
        for member in tar:
            count += 1
            assert count <= 2000
            name = member.name.rstrip('/')
            path = PurePosixPath(name)
            assert not path.is_absolute() and '..' not in path.parts and '\\' not in name
            assert member.isfile() or member.isdir()
            if member.isdir():
                continue
            assert name not in records
            stored += member.size
            assert stored <= 20 * 1024**3
            stream = tar.extractfile(member)
            reader = HashReader(stream, stream.read(4))
            prefix = reader.prefix
            parsed = None
            if prefix[:2] == b'\x1f\x8b':
                diff = hashlib.sha256()
                size = 0
                with gzip.GzipFile(fileobj=reader) as decoded:
                    while block := decoded.read(1024**2):
                        size += len(block)
                        assert size <= 10 * 1024**3
                        diff.update(block)
                assert not reader.read(1)
                compression, diff_id = 'gzip', 'sha256:' + diff.hexdigest()
                expanded += size
                assert expanded <= 20 * 1024**3
            else:
                data = [] if member.size <= 4 * 1024**2 else None
                while block := reader.read(1024**2):
                    if data is not None:
                        data.append(block)
                compression, diff_id = 'none', 'sha256:' + reader.hash.hexdigest()
                if data is not None:
                    raw = b''.join(data)
                    if raw.lstrip()[:1] in (b'{', b'['):
                        try:
                            parsed = json.loads(raw)
                        except (json.JSONDecodeError, UnicodeDecodeError):
                            pass
            assert reader.size == member.size
            digest = 'sha256:' + reader.hash.hexdigest()
            if name.startswith('blobs/sha256/'):
                assert name == 'blobs/sha256/' + digest[7:]
            records[name] = {'digest': digest, 'size': member.size, 'json': parsed,
                             'compression': compression, 'diff_id': diff_id}
    return records


def verify_saved_image(archive, image, revision):
    records = archive_records(archive)
    assert 'manifest.json' in records
    compat = records['manifest.json']['json']
    assert isinstance(compat, list) and len(compat) == 1
    compat = compat[0]
    assert compat['RepoTags'] == ['gks-source-build:' + image['Config']['Labels']['io.gks.source-build']]
    config_path, layer_paths = compat['Config'], compat['Layers']
    assert config_path in records and len(set(layer_paths)) == len(layer_paths)
    indexes, manifest_digest, reachable = [], None, set()

    def descriptor(record):
        digest = record['digest']
        assert re.fullmatch('sha256:[0-9a-f]{64}', digest)
        path = 'blobs/sha256/' + digest[7:]
        assert path in records and records[path]['size'] == record['size']
        assert records[path]['digest'] == digest
        if 'platform' in record:
            assert record['platform']['os'] == 'linux' and record['platform']['architecture'] == 'amd64'
        reachable.add(path)
        return records[path], path

    if 'index.json' in records:
        assert records['oci-layout']['json'] == {'imageLayoutVersion': '1.0.0'}
        index = records['index.json']['json']
        indexes.append(records['index.json']['digest'])
        for _ in range(4):
            assert index['schemaVersion'] == 2 and len(index['manifests']) == 1
            assert index.get('mediaType', 'application/vnd.oci.image.index.v1+json') in INDEX_TYPES
            record = index['manifests'][0]
            value, _path = descriptor(record)
            if record['mediaType'] in INDEX_TYPES:
                assert record['digest'] not in indexes
                indexes.append(record['digest'])
                index = value['json']
                continue
            assert record['mediaType'] in MANIFEST_TYPES
            manifest_digest = record['digest']
            manifest = value['json']
            break
        else:
            raise AssertionError('Too many primary image indexes')
        assert manifest['schemaVersion'] == 2 and manifest['config']['mediaType'] in CONFIG_TYPES
        assert manifest.get('mediaType', record['mediaType']) == record['mediaType']
        config_record, selected_config = descriptor(manifest['config'])
        assert selected_config == config_path
        assert len(manifest['layers']) == len(layer_paths)
        for layer, expected_path in zip(manifest['layers'], layer_paths):
            value, selected_path = descriptor(layer)
            assert selected_path == expected_path
            if layer['mediaType'] in GZIP_LAYERS:
                assert value['compression'] == 'gzip'
            else:
                assert layer['mediaType'] in TAR_LAYERS and value['compression'] == 'none'
        assert {p for p in records if p.startswith('blobs/')} == reachable
        assert set(records) <= reachable | {'oci-layout', 'index.json', 'manifest.json', 'repositories'}
        archive_format = 'OCI-layout'
    else:
        # Older Docker stores export config+uncompressed layer.tar directly.
        config_record = records[config_path]
        allowed = {config_path, 'manifest.json', 'repositories'} | set(layer_paths)
        for path in layer_paths:
            assert path.endswith('/layer.tar') and records[path]['compression'] == 'none'
            parent = path.rsplit('/', 1)[0]
            allowed.update({parent + '/json', parent + '/VERSION'})
        assert set(records) <= allowed
        archive_format = 'Docker-legacy'
    config = config_record['json']
    assert config['architecture'] == 'amd64' and config['os'] == 'linux'
    assert config['rootfs']['type'] == 'layers'
    diff_ids = config['rootfs']['diff_ids']
    assert diff_ids == [records[p]['diff_id'] for p in layer_paths]
    assert image['RootFS']['Type'] == 'layers' and image['RootFS']['Layers'] == diff_ids
    expected_config = image['Config']
    for field in ('User', 'Entrypoint', 'Cmd', 'Env', 'Labels'):
        assert config['config'].get(field) == expected_config.get(field), field
    assert expected_config['User'] == '1000:1000'
    assert expected_config['Labels']['org.opencontainers.image.revision'] == revision
    config_digest = config_record['digest']
    chain = set(indexes) | {config_digest}
    if manifest_digest:
        chain.add(manifest_digest)
    runtime_id = image['Id']
    assert runtime_id in chain
    kind = ('config' if runtime_id == config_digest else 'manifest' if runtime_id == manifest_digest else 'index')
    return {'archive_format': archive_format, 'image_id_runtime': runtime_id, 'image_id_runtime_kind': kind,
            'primary_index_digests': indexes, 'image_manifest_digest': manifest_digest,
            'image_config_digest': config_digest, 'layer_digests': [records[p]['digest'] for p in layer_paths],
            'layer_diff_ids': diff_ids, 'all_descriptor_sizes_and_SHA256_verified': True,
            'all_layers_decompressed_diff_ids_verified': True, 'single_linux_amd64_primary_image': True,
            'runtime_ID_belongs_to_validated_primary_chain': True, 'OCI_revision_matches_source': True}


def self_test(directory):
    """Tiny synthetic OCI graph: no Docker, app, signatures or user data."""
    revision = 'a' * 40
    layer = b'synthetic public layer bytes'
    compressed = gzip.compress(layer, mtime=0)
    diff_id = 'sha256:' + hashlib.sha256(layer).hexdigest()
    config = {'architecture': 'amd64', 'os': 'linux', 'rootfs': {'type': 'layers', 'diff_ids': [diff_id]},
              'config': {'User': '1000:1000', 'Env': [], 'Labels': {'io.gks.source-build': 'synthetic',
                  'org.opencontainers.image.revision': revision}, 'Cmd': ['python'], 'Entrypoint': ['/usr/bin/tini', '--']}}
    def raw(value):
        return json.dumps(value, separators=(',', ':')).encode()
    def digest(data):
        return 'sha256:' + hashlib.sha256(data).hexdigest()
    def desc(data, kind):
        return {'mediaType': kind, 'digest': digest(data), 'size': len(data)}
    config_raw = raw(config)
    manifest = {'schemaVersion': 2, 'mediaType': next(t for t in MANIFEST_TYPES if 'oci.' in t),
                'config': desc(config_raw, 'application/vnd.oci.image.config.v1+json'),
                'layers': [desc(compressed, 'application/vnd.oci.image.layer.v1.tar+gzip')]}
    manifest_raw = raw(manifest)
    index = {'schemaVersion': 2, 'manifests': [desc(manifest_raw, manifest['mediaType'])]}
    index_raw = raw(index)
    config_path = 'blobs/sha256/' + digest(config_raw)[7:]
    layer_path = 'blobs/sha256/' + digest(compressed)[7:]
    members = {'oci-layout': raw({'imageLayoutVersion': '1.0.0'}), 'index.json': index_raw,
               'manifest.json': raw([{'Config': config_path, 'Layers': [layer_path], 'RepoTags': ['gks-source-build:synthetic']}]),
               config_path: config_raw, layer_path: compressed,
               'blobs/sha256/' + digest(manifest_raw)[7:]: manifest_raw}
    archive = directory / 'synthetic-image.tar.gz'
    def save(values):
        with tarfile.open(archive, 'w:gz') as tar:
            for name, data in values.items():
                item = tarfile.TarInfo(name); item.size = len(data)
                tar.addfile(item, io.BytesIO(data))
    save(members)
    image = {'Id': digest(config_raw), 'Config': config['config'], 'RootFS': {'Type': 'layers', 'Layers': [diff_id]}}
    for image_id in (digest(config_raw), digest(manifest_raw), digest(index_raw)):
        image['Id'] = image_id
        verify_saved_image(archive, image, revision)
    image['Id'] = 'sha256:' + 'b' * 64
    try:
        verify_saved_image(archive, image, revision)
    except AssertionError:
        pass
    else:
        raise AssertionError('Unrelated image ID accepted')
    image['Id'] = digest(manifest_raw)
    bad = dict(members)
    bad[layer_path] = compressed + b'extra'
    save(bad)
    try:
        verify_saved_image(archive, image, revision)
    except (AssertionError, gzip.BadGzipFile):
        pass
    else:
        raise AssertionError('Changed layer descriptor bytes accepted')
    save(members)
    try:
        verify_saved_image(archive, image, 'c' * 40)
    except AssertionError:
        pass
    else:
        raise AssertionError('Wrong source revision accepted')
    return {'positive_primary_ID_kinds': 3, 'negative_controls': 3}
