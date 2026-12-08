"""Build public Git source only; never acquires/mounts production state."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import signal
import subprocess
import time


SHA = re.compile(r'[0-9a-f]{40}\Z')
DIGEST = re.compile(r'sha256:[0-9a-f]{64}\Z')
ALLOWED_BASES = {'python:3.12-slim-trixie', 'docker:29-cli'}
SOURCE_REPOSITORY = 'https://github.com/komete4/ANetBBS.git'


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


def cleanup_owned(token):
    assert re.fullmatch('[0-9a-f]{8}', token)
    owner = 'io.gks.source-build=' + token
    name = 'gks-source-probe-' + token
    tag = 'gks-source-build:' + token
    own = run(['docker', 'ps', '-aq', '--filter', 'label=' + owner]).decode().split()
    for container_id in own:
        inspected = json.loads(run(['docker', 'inspect', container_id]))[0]
        assert inspected['Name'] == '/' + name and inspected['Config']['Labels']['io.gks.source-build'] == token
    if own:
        run(['docker', 'rm', '-f', *own])
    remaining = run(['docker', 'ps', '-aq', '--filter', 'label=' + owner]).decode().split()
    assert not remaining
    images = run(['docker', 'image', 'ls', '-q', tag]).decode().split()
    if images:
        image = json.loads(run(['docker', 'image', 'inspect', tag]))[0]
        assert image['Config']['Labels']['io.gks.source-build'] == token
        run(['docker', 'image', 'rm', tag])
    assert not run(['docker', 'image', 'ls', '-q', tag]).strip()
    return {'remaining_owned_containers': remaining, 'owned_temporary_tag_absent': True,
            'scope': 'Only exact label/name-owned probe containers and unique temporary image tag; ordinary runner build cache is retained.'}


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


def lock_recipe(context, output):
    original = (context / 'docker/Dockerfile').read_bytes()
    lines = original.decode('utf-8').splitlines(keepends=True)
    stages, bases, changed = set(), {}, []
    assert any(re.match(r'FROM\s+runtime\s+AS\s+k4-web\s*$', line, re.I) for line in lines)
    for line in lines:
        match = re.match(r'(?P<prefix>FROM\s+)(?P<base>\S+)(?P<suffix>\s+AS\s+(?P<stage>\S+)\s*)$', line, re.I)
        if not match:
            assert not re.match(r'\s*FROM\b', line, re.I), line
            changed.append(line)
            continue
        base = match['base']
        if base not in stages:
            assert base in ALLOWED_BASES, base
            if base not in bases:
                text = run(['docker', 'buildx', 'imagetools', 'inspect', base]).decode()
                found = re.findall(r'^Digest:\s+(sha256:[0-9a-f]{64})\s*$', text, re.M)
                assert len(found) == 1 and DIGEST.fullmatch(found[0]), text
                repository = base.rsplit(':', 1)[0]
                bases[base] = {'digest': found[0], 'reference': repository + '@' + found[0],
                               'registry_inspect_SHA256': sha256(text.encode())}
            line = match['prefix'] + bases[base]['reference'] + match['suffix']
        stages.add(match['stage'])
        changed.append(line)
    assert set(bases) == ALLOWED_BASES
    locked = ''.join(changed).encode()
    (output / 'recipe.original.Dockerfile').write_bytes(original)
    (output / 'recipe.lock.Dockerfile').write_bytes(locked)
    lock = {'external_bases': bases, 'original_SHA256': sha256(original), 'locked_SHA256': sha256(locked),
            'delta': 'External FROM references resolved by digest only; source Dockerfile and COPY/dependency/runtime instructions unchanged.',
            'platform': 'linux/amd64', 'target': 'k4-web'}
    write_json(output / 'base-lock.json', lock)
    return lock


PROBE = r'''
import fnmatch,hashlib,json,os,pathlib,subprocess,sys
manifest=json.load(sys.stdin)
root=pathlib.Path('/app')
status=dict(line.split(':',1) for line in pathlib.Path('/proc/self/status').read_text().splitlines() if ':' in line)
assert os.geteuid()==1000 and os.getegid()==1000
assert int(status['CapEff'].strip(),16)==0 and int(status['CapBnd'].strip(),16)==0 and status['NoNewPrivs'].strip()=='1'
assert not list((root/'data').iterdir())
for path in ['.git','.env','logs','instance','mrc/bridge/config.json']:
 assert not (root/path).exists(),path
assert not list(pathlib.Path('/var/lib/clamav').iterdir())
patterns=[p.strip().rstrip('/') for p in (root/'.dockerignore').read_text().splitlines() if p.strip() and not p.lstrip().startswith('#')]
assert not any(p.startswith('!') for p in patterns)
def ignored(path):
 parts=path.split('/')
 for pattern in patterns:
  if '/' in pattern:
   if fnmatch.fnmatch(path,pattern) or path.startswith(pattern+'/'):return True
  elif any(fnmatch.fnmatch(part,pattern) for part in parts):return True
 return False
checked=[];excluded=[]
for path,expected in manifest['files'].items():
 if ignored(path):
  assert not (root/path).exists(),path
  excluded.append(path);continue
 file=root/path
 assert file.is_file() and not file.is_symlink(),path
 assert hashlib.sha256(file.read_bytes()).hexdigest()==expected['SHA256'],path
 checked.append(path)
python=pathlib.Path(sys.executable).resolve()
caps=subprocess.run(['getcap',str(python)],capture_output=True,text=True,check=True).stdout.strip()
assert caps=='',caps
scanner=subprocess.run(['/usr/bin/clamscan','--version'],capture_output=True,text=True,timeout=30,check=True)
assert scanner.stdout.startswith('ClamAV 1.4.7'),scanner.stdout
packages={'python':sys.version,'pip_freeze':subprocess.run([sys.executable,'-m','pip','freeze','--all'],capture_output=True,text=True,check=True).stdout.splitlines(),
          'dpkg':subprocess.run(['dpkg-query','-W','-f','${Package}\t${Version}\n'],capture_output=True,text=True,check=True).stdout.splitlines()}
print(json.dumps({'status':'PASS','uid':os.geteuid(),'gid':os.getegid(),'CapEff':status['CapEff'].strip(),'CapBnd':status['CapBnd'].strip(),
 'NoNewPrivs':status['NoNewPrivs'].strip(),'python_resolved':str(python),'python_getcap':caps,'scanner_version':scanner.stdout.strip(),
 'scanner_claim':'Engine version only; no signatures, EICAR or scan acceptance performed.',
 'image_source_files_checked':len(checked),'dockerignored_source_files_absent':len(excluded),'data_empty':True,
 'runtime_config_and_git_absent':True,'signatures_absent':True,'packages':packages}))
'''


def bounded_build(command, log):
    started = time.monotonic()
    with log.open('wb') as stream:
        process = subprocess.Popen(command, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = process.wait(timeout=1800)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=30)
            raise RuntimeError('Owned build process exceeded 1800 seconds')
    assert code == 0, f'Build exited {code}; public build log retained'
    return time.monotonic() - started


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--harness', type=Path, required=True)
    parser.add_argument('--source-sha', default='')
    parser.add_argument('--target', default='k4-web')
    args = parser.parse_args()
    harness = args.harness.resolve()
    plan = json.loads((harness / 'plan.json').read_text())
    revision = args.source_sha or plan['source_sha']
    assert SHA.fullmatch(revision) and args.target == 'k4-web'
    assert plan['source_repository'] == SOURCE_REPOSITORY and plan['platform'] == 'linux/amd64'
    assert os.environ.get('GITHUB_REPOSITORY') == 'komete4/ANetBBS'
    assert os.environ.get('GITHUB_REF') == 'refs/heads/' + plan['branch']
    assert run(['git', 'rev-parse', 'HEAD'], cwd=harness).decode().strip() == os.environ['GITHUB_SHA']
    assert not run(['git', 'diff', '--name-only', 'HEAD'], cwd=harness).strip()
    output = harness / 'artifacts'
    output.mkdir(exist_ok=True)
    assert not any(output.iterdir())
    available = shutil.disk_usage(harness).free
    assert available >= 12 * 1024**3, 'At least 12 GiB free disk required before building'
    memory = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
    assert int(memory['MemAvailable'].split()[0]) >= 3 * 1024**2, 'At least 3 GiB MemAvailable required'
    token = secrets.token_hex(4)
    scratch = Path(os.environ['RUNNER_TEMP']).resolve() / ('gks-source-build-' + token)
    assert scratch.parent == Path(os.environ['RUNNER_TEMP']).resolve() and not scratch.exists()
    scratch.mkdir(mode=0o700)
    tag = 'gks-source-build:' + token
    name = 'gks-source-probe-' + token
    owner = 'io.gks.source-build=' + token
    log = scratch / 'build.log'
    result = {'status': 'FAIL', 'source_revision': revision, 'target': args.target,
              'platform': 'linux/amd64', 'harness_revision': os.environ['GITHUB_SHA'],
              'preflight_free_bytes': available, 'production_state_acquired': False,
              'application_factory_or_server_started': False}
    write_json(output / 'ownership.json', {'label_id': token, 'purpose': 'Public non-authenticating ownership label for cleanup only.'})
    try:
        repository = scratch / 'git'
        run(['git', 'init', str(repository)])
        run(['git', 'fetch', '--depth=1', '--no-tags', SOURCE_REPOSITORY, revision], cwd=repository, timeout=180)
        context = scratch / 'source'
        manifest = export_source(repository, revision, context)
        write_json(output / 'source-manifest.json', manifest)
        before = guard_source(context, manifest)
        lock_recipe(context, output)
        versions = {'docker': run(['docker', 'version', '--format', '{{json .}}']).decode(),
                    'buildx': run(['docker', 'buildx', 'version']).decode(),
                    'default_builder': run(['docker', 'buildx', 'inspect', 'default']).decode()}
        assert re.search(r'^Driver:\s+docker\s*$', versions['default_builder'], re.M)
        write_json(output / 'tool-versions.json', versions)
        result['build_elapsed_seconds'] = bounded_build([
            'docker', 'buildx', 'build', '--builder', 'default', '--platform', 'linux/amd64',
            '--target', args.target, '--provenance=false', '--progress=plain', '--load',
            '--label', 'org.opencontainers.image.revision=' + revision,
            '--label', 'org.opencontainers.image.source=' + SOURCE_REPOSITORY.removesuffix('.git'),
            '--label', owner, '--tag', tag, '-f', str(output / 'recipe.lock.Dockerfile'), str(context)], log)
        image = json.loads(run(['docker', 'image', 'inspect', tag]))[0]
        assert image['Os'] == 'linux' and image['Architecture'] == 'amd64'
        assert image['Config'].get('User', '') == '1000:1000'
        assert image['Config']['Labels']['org.opencontainers.image.revision'] == revision
        assert image['Config']['Labels']['io.gks.source-build'] == token
        assert not any(re.search(r'(^|_)(SECRET|PASSWORD|TOKEN|API_KEY)(_|$)', item.split('=', 1)[0])
                       for item in image['Config'].get('Env', []))
        assert image['Config']['Entrypoint'] == ['/usr/bin/tini', '--']
        assert image['Config']['Cmd'] == ['python', 'deploy/serve.py']
        write_json(output / 'image-config.json', {k: image[k] for k in ['Id', 'Architecture', 'Os', 'Size', 'RootFS', 'Config']})
        probe = json.loads(run(['docker', 'run', '--name', name, '--label', owner, '--network', 'none',
            '--read-only', '--user', '1000:1000', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
            '--memory', '512m', '--memory-swap', '512m', '--cpus', '1', '--pids-limit', '128',
            '--tmpfs', '/tmp:rw,noexec,nosuid,size=64m', '--entrypoint', '/usr/local/bin/python',
            '-i', tag, '-c', PROBE], input=json.dumps(manifest).encode(), timeout=180))
        inspected = json.loads(run(['docker', 'inspect', name]))[0]
        host = inspected['HostConfig']
        assert host['NetworkMode'] == 'none' and host['ReadonlyRootfs'] is True
        assert host['CapDrop'] == ['ALL'] and not host.get('CapAdd') and not host.get('Privileged', False)
        assert host['Memory'] == host['MemorySwap'] == 512 * 1024**2 and host['NanoCpus'] == 10**9
        assert host['PidsLimit'] == 128 and host['Tmpfs'] == {'/tmp': 'rw,noexec,nosuid,size=64m'}
        assert not inspected['Mounts'] and not host.get('PortBindings')
        assert inspected['State']['ExitCode'] == 0 and not inspected['State']['OOMKilled']
        write_json(output / 'runtime-isolation.json', {'HostConfig': host, 'Mounts': inspected['Mounts'],
                                                     'State': inspected['State'], 'Config': {'User': inspected['Config'].get('User', '')}})
        packages = probe.pop('packages')
        write_json(output / 'packages.json', packages)
        write_json(output / 'runtime-check.json', probe)
        after = guard_source(context, manifest)
        write_json(output / 'source-proof.json', {'before': before, 'after': after, 'source_context_unchanged': True})
        archive = output / 'gks-k4-web-amd64.docker.tar.gz'
        with archive.open('wb') as destination:
            with gzip.GzipFile(filename='', mode='wb', fileobj=destination, mtime=0) as compressed:
                process = subprocess.Popen(['docker', 'save', tag], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                shutil.copyfileobj(process.stdout, compressed, length=1024**2)
                process.stdout.close()
                error = process.stderr.read()
                assert process.wait(timeout=120) == 0, error.decode(errors='replace')
        result.update(status='PASS_SOURCE_BUILD_ONLY', image_id=image['Id'], archive=archive.name,
                      archive_bytes=archive.stat().st_size, archive_SHA256=file_hash(archive),
                      limitations=['No production data, configuration, signatures or credentials acquired.',
                                   'No application/server/migration/real AV scan acceptance; tests remain in the image as public Git source.',
                                   'Dependencies are recorded from the actual build; this is not a historical package-freeze identity claim.'])
    except Exception as error:
        result['error_type'] = type(error).__name__
        result['error'] = str(error)[:2000]
        if isinstance(error, subprocess.CalledProcessError):
            result['public_command_failure'] = {'operation': error.cmd[:2], 'exit_code': error.returncode,
                'stderr': (error.stderr or b'').decode('utf-8', errors='replace')[:16000]}
        raise
    finally:
        cleanup_error = None
        try:
            cleanup = cleanup_owned(token)
            result['cleanup_remaining_owned_containers'] = cleanup['remaining_owned_containers']
            result['cleanup_owned_tag_absent'] = cleanup['owned_temporary_tag_absent']
        except Exception as error:
            cleanup_error = error
            result.update(status='FAIL_CLEANUP_UNVERIFIED', cleanup_error_type=type(error).__name__)
        if log.exists():
            assert log.stat().st_size <= 256 * 1024**2
            with (output / 'build.log.gz').open('wb') as destination:
                with gzip.GzipFile(filename='', mode='wb', fileobj=destination, mtime=0) as compressed:
                    with log.open('rb') as original:
                        shutil.copyfileobj(original, compressed)
        write_json(output / 'source-build-result.json', result)
        print(json.dumps({k: result.get(k) for k in ['status', 'source_revision', 'harness_revision', 'cleanup_remaining_owned_containers']}))
        if cleanup_error:
            raise RuntimeError('Owned container/tag cleanup was not verified') from cleanup_error


if __name__ == '__main__':
    main()
