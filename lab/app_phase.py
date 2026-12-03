"""Real source factory + real scanner acceptance; payloads stay inside Linux /state."""
import eventlet
eventlet.monkey_patch()

import argparse
import base64
from datetime import datetime
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

sys.dont_write_bytecode = True

from common import BASE, CANDIDATE, database_snapshot, file_snapshot, guard, load, need, save, sha, verify_source

PASSWORD = 'Synthetic-PR55-local-only-password'
BENIGN = {
    'existing-public.txt': b'Existing published bytes from the real pre-patch schema.\n',
    'legacy-pending.txt': b'Legacy pending bytes must remain private.\n',
    'legacy-approved.txt': b'Legacy approved area bytes must remain downloadable.\n',
    'clean-contribution.txt': b'A harmless new contribution for real scanner approval.\n',
    'unavailable-scanner.txt': b'Private contribution while scanner is unavailable.\n',
}
EICAR_BASE64 = 'WDVPIVAlQEFQWzRcUFpYNTQoUF4pN0NDKTd9JEVJQ0FSLVNUQU5EQVJELUFOVElWSVJVUy1URVNULUZJTEUhJEgrSCo='
EICAR_MD5 = '44d88612fea8a8f36de82e1278abb02f'


def configure(args):
    sys.path.insert(0, str(args.source))
    import anetbbs
    need(Path(anetbbs.__file__).resolve().is_relative_to(args.source.resolve()), 'Imported wrong source package')
    import anetbbs.config as config
    from sqlalchemy.pool import NullPool
    state = args.state
    settings = {'SQLALCHEMY_DATABASE_URI': 'sqlite:///' + str(state / 'data/anetbbs.db'),
                'DATA_DIR': str(state / 'data'), 'INSTALL_DIR': str(state),
                'UPLOADS_DIR': str(state / 'data/uploads'), 'AVATARS_DIR': str(state / 'data/avatars'),
                'NETWORK_JOIN_DIR': str(state / 'data/network_join'),
                'LOG_FILE': str(args.evidence / (args.action + '-runtime.log')),
                'SECRET_KEY': 'synthetic-pr55-csrf-not-a-service-secret', 'WTF_CSRF_ENABLED': True,
                'SQLALCHEMY_ENGINE_OPTIONS': {'poolclass': NullPool, 'connect_args': {'timeout': 15}}}
    for key, value in settings.items():
        setattr(config.TestingConfig, key, value)
    os.environ.update(FLASK_ENV='testing', ANETBBS_SCHEMA_MIGRATE_ONLY='1', PYTHONDONTWRITEBYTECODE='1')
    from anetbbs.web_app import create_app
    app = create_app('testing')
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=True, FILE_UPLOADS_ENABLED=True,
                      FILE_MOD_QUEUE_ENABLED=True, FILE_UPLOAD_MIN_ACCESS_LEVEL=0,
                      REGISTRATION_REQUIRE_VERIFIED_EMAIL=True, UPLOAD_MAX_SIZE=4096,
                      ALLOWED_EXTENSIONS={'txt'}, CLAMSCAN_TIMEOUT=args.scan_timeout)
    return app


def finish(app):
    from anetbbs.models import db
    cache = app.extensions.get('file_listing_cache')
    if cache:
        wait_cache(cache)
        cache.pool.shutdown(wait=True)
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def wait_cache(cache):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        with cache.lock:
            if not cache.jobs:
                return
        eventlet.sleep(.01)
    raise RuntimeError('Native NAS cache did not settle')


def seed(args, source):
    need(args.state.is_dir() and not list(args.state.iterdir()), 'Seed mount must be a new empty directory')
    (args.state / '.synthetic-pr55-state').write_text('Synthetic PR55 state; never production.\n')
    app = configure(args)
    from anetbbs.models import db, User, FileArea, FileQueueEntry, FileUpload, UserActivity, MenuTranslation
    with app.app_context():
        # Schema comes from the actual unmodified pre-patch models/factory.
        # Initial creation is allowed only in this fresh seed; never drop data.
        db.create_all()
        need('published_upload_id' not in FileQueueEntry.__table__.columns, 'Seed source is already patched')
        author = User(username='pr55_author', email='pr55-author@example.invalid', access_level=10,
                      is_admin=False, is_active=True, is_locked=False, is_verified=True)
        reviewer = User(username='pr55_reviewer', email='pr55-reviewer@example.invalid', access_level=255,
                        is_admin=True, is_active=True, is_locked=False, is_verified=True)
        for user in (author, reviewer):
            user.set_password(PASSWORD)
        area_dir, queue_dir = args.state / 'data/area', args.state / 'data/file-queue'
        area_dir.mkdir(mode=0o700, parents=True)
        queue_dir.mkdir(mode=0o700, exist_ok=True)
        queue_dir.chmod(0o700)
        area = FileArea(tag='PR55.LAB', name='Synthetic migration area', storage_path=str(area_dir),
                        is_active=True, upload_permission='users', min_access_level=0, network_id=None)
        db.session.add_all([author, reviewer, area])
        db.session.flush()
        for name in ('existing-public.txt', 'legacy-approved.txt'):
            (area_dir / name).write_bytes(BENIGN[name])
        pending_path = queue_dir / 'legacy-pending.txt'
        pending_path.write_bytes(BENIGN['legacy-pending.txt'])
        existing = FileUpload(uploader_id=author.id, filename='existing-public.txt',
                              original_filename='existing-public.txt', file_path=str(area_dir / 'existing-public.txt'),
                              file_size=len(BENIGN['existing-public.txt']), mime_type='text/plain',
                              description='Synthetic existing public record', file_area_id=area.id,
                              content_hash=hashlib.sha256(BENIGN['existing-public.txt']).hexdigest(), is_public=True)
        pending = FileQueueEntry(file_area_id=area.id, user_id=author.id, filename='legacy-pending.txt',
                                 quarantine_path=str(pending_path), description='Synthetic legacy pending',
                                 size_bytes=len(BENIGN['legacy-pending.txt']), status='pending')
        approved = FileQueueEntry(file_area_id=area.id, user_id=author.id, filename='legacy-approved.txt',
                                  quarantine_path=str(queue_dir / 'legacy-approved-source-no-longer-present'),
                                  description='Synthetic legacy approved history',
                                  size_bytes=len(BENIGN['legacy-approved.txt']), status='approved',
                                  reviewed_by_id=reviewer.id, reviewed_at=datetime(2026, 12, 3, 10, 0))
        db.session.add_all([existing, pending, approved,
            UserActivity(user_id=author.id, activity_type='pr55_seed_marker', details='Preserve unrelated state', service='lab'),
            MenuTranslation(lang='zz', key='lab.pr55.migration', text='Preserve this synthetic override')])
        db.session.commit()
        identities = {'author_id': author.id, 'reviewer_id': reviewer.id, 'area_id': area.id,
                      'existing_upload_id': existing.id, 'legacy_pending_id': pending.id,
                      'legacy_approved_id': approved.id}
    finish(app)
    verify_source(args.source, args.manifest, BASE)
    save(args.evidence / 'seed-result.json', {'status': 'PASS', 'source': source, 'identities': identities,
        'seed_method': 'Actual upstream factory and ORM model schema; no synthetic replacement DDL or drop_all',
        'state_mount': '/state', 'absolute_paths_preserved_by_same_mount_on_clone': True,
        'payload_sha256': {name: hashlib.sha256(data).hexdigest() for name, data in BENIGN.items()
                           if name in ('existing-public.txt', 'legacy-pending.txt', 'legacy-approved.txt')},
        'seed_process_must_exit_before_clone': True})


class Web:
    def __init__(self, app, identities):
        self.app, self.ids, self.tokens, self.observations = app, identities, {}, []
        self.normal, self.reviewer = self.login('pr55_author'), self.login('pr55_reviewer')
        self.anonymous = app.test_client()

    def request(self, client, method, path, **kwargs):
        started = time.monotonic_ns()
        response = getattr(client, method)(path, **kwargs)
        data = response.get_data()
        response.close()
        self.observations.append({'method': method, 'path': path, 'status': response.status_code,
                                  'started_ns': started, 'returned_ns': time.monotonic_ns(),
                                  'response_bytes': len(data), 'response_sha256': hashlib.sha256(data).hexdigest()})
        return response

    def csrf(self, client, path='/files/upload'):
        key = (client, path)
        if key not in self.tokens:
            response = self.request(client, 'get', path)
            need(response.status_code == 200, 'CSRF form failed')
            match = re.search(rb'name="csrf_token"[^>]*value="([^"]+)"', response.data)
            need(match is not None, 'Missing real CSRF token')
            self.tokens[key] = html.unescape(match.group(1).decode())
        return self.tokens[key]

    def login(self, username):
        client = self.app.test_client()
        token = self.csrf(client, '/auth/login')
        response = self.request(client, 'post', '/auth/login', data={
            'username': username, 'password': PASSWORD, 'csrf_token': token})
        need(response.status_code == 302, 'Real login failed')
        with client.session_transaction() as session:
            expected = self.ids['author_id' if username == 'pr55_author' else 'reviewer_id']
            need(int(session['_user_id'].split(':')[0]) == expected, 'Wrong logged-in synthetic identity')
        return client

    def rows(self, response, required=False):
        need(response.status_code == 200, 'Listing did not render')
        rows = re.findall(rb'<tbody\b[^>]*>(.*?)</tbody\s*>', response.data, re.I | re.S)
        need(rows or not required, 'Actual gallery/listing table missing')
        return b'\n'.join(rows)

    def warm(self, name):
        area = self.ids['area_id']
        self.request(self.normal, 'get', f'/file-areas/{area}')
        wait_cache(self.app.extensions['file_listing_cache'])
        response = self.request(self.normal, 'get', f'/file-areas/{area}')
        need(f'/file-areas/{area}/{name}'.encode() in self.rows(response, required=True), 'Hot NAS positive control missing')
        wait_cache(self.app.extensions['file_listing_cache'])

    def upload(self, name, data):
        response = self.request(self.normal, 'post', f'/file-areas/{self.ids["area_id"]}/upload', data={
            'csrf_token': self.csrf(self.normal), 'file': (io.BytesIO(data), name),
            'description': 'Synthetic real-antivirus contribution'}, content_type='multipart/form-data')
        need(response.status_code == 302, 'Normal contribution failed')

    def approve(self, entry_id):
        response = self.request(self.reviewer, 'post', f'/admin/file-queue/{entry_id}/approve',
                                data={'csrf_token': self.csrf(self.reviewer)})
        need(response.status_code == 302, 'Approval route failed')

    def private(self, name, entry_id):
        from anetbbs.models import FileUpload, SharedFileLink
        area = self.ids['area_id']
        with self.app.app_context():
            need(FileUpload.query.filter_by(original_filename=name).count() == 0, 'Pending has a gallery record')
            guessed_id = max([row.id for row in FileUpload.query.all()] + [0]) + 1000
            shares = SharedFileLink.query.count()
        for client in (self.normal, self.anonymous):
            need(name.encode() not in self.rows(self.request(client, 'get', '/files/'), required=True), 'Pending visible in gallery')
            need(self.request(client, 'get', f'/files/download/{guessed_id}').status_code == 404, 'Unexpected pending catalog download')
        need(name.encode() not in self.rows(self.request(self.normal, 'get', f'/file-areas/{area}')), 'Pending visible in NAS listing')
        need(self.request(self.normal, 'get', f'/file-areas/{area}/{name}').status_code == 404, 'Pending raw file download')
        need(self.request(self.normal, 'get', f'/admin/file-queue/{entry_id}/download').status_code == 403, 'Normal user can review private payload')
        self.request(self.normal, 'post', f'/file-areas/{area}/share/{name}', data={'csrf_token': self.csrf(self.normal)})
        with self.app.app_context():
            need(SharedFileLink.query.count() == shares, 'Pending obtained a share link')


def accept(args, source):
    need(load(args.evidence / 'migration-result.json')['status'] == 'PASS', 'Migration verification must precede application startup')
    need(args.scanner.is_file(), 'Actual stock clamscan binary missing')
    ids = load(args.evidence / 'seed-result.json')['identities']
    diagnostics = args.state / 'diagnostics'
    diagnostics.mkdir(mode=0o700)
    # Decode only after the Linux/no-network/non-root guard, inside /state.
    eicar = base64.b64decode(EICAR_BASE64, validate=True)
    need(len(eicar) == 68 and hashlib.md5(eicar).hexdigest() == EICAR_MD5, 'EICAR reference mismatch')
    clean_path, eicar_path = diagnostics / 'clean.txt', diagnostics / 'eicar-test.txt'
    clean_path.write_bytes(BENIGN['clean-contribution.txt'])
    eicar_path.write_bytes(eicar)
    wrapper = args.state / 'observe-clamscan.py'
    shutil.copyfile(Path(__file__).with_name('observe_clamscan.py'), wrapper)
    wrapper.chmod(0o700)
    trace = args.evidence / 'actual-clamscan-calls.jsonl'
    need(not trace.exists(), 'Refusing reused antivirus evidence')
    os.environ.update(PR55_REAL_CLAMSCAN=str(args.scanner.resolve()), PR55_CLAMSCAN_TRACE=str(trace), CLAMSCAN_PATH=str(wrapper))
    version = subprocess.run([str(args.scanner), '--version'], capture_output=True, text=True, timeout=30)
    need(version.returncode == 0, 'Actual ClamAV version command failed')
    save(args.evidence / 'scanner-environment.json', {'binary': str(args.scanner.resolve()), 'binary_sha256': sha(args.scanner),
        'version_stdout': version.stdout, 'version_stderr': version.stderr, 'scan_timeout_override_seconds': args.scan_timeout,
        'observer_sha256': sha(wrapper), 'observer_preserves_full_arguments_stdout_stderr_returncode': True,
        'signatures': {p.name: {'sha256': sha(p), 'bytes': p.stat().st_size, 'mtime_ns': p.stat().st_mtime_ns}
                       for p in sorted(Path('/var/lib/clamav').glob('*')) if p.is_file()},
        'eicar_reference_url': 'https://www.eicar.org/download-anti-malware-testfile/',
        'eicar_reference_bytes': 68, 'eicar_md5': EICAR_MD5, 'sample_was_executed': False})
    direct = []
    for path, expected in ((clean_path, 0), (eicar_path, 1)):
        process = subprocess.run([str(wrapper), '--no-summary', '--infected', '--stdout', str(path)],
                                 capture_output=True, text=True, timeout=args.scan_timeout + 30)
        direct.append({'path': str(path), 'returncode': process.returncode,
                       'stdout': process.stdout, 'stderr': process.stderr})
        need(process.returncode == expected, 'Real clean/EICAR scanner exit mismatch')
        if expected == 1:
            need('EICAR' in process.stdout.upper() and 'FOUND' in process.stdout, 'Real EICAR signature not detected')
    save(args.evidence / 'direct-real-scanner-results.json', direct)
    app = configure(args)
    from anetbbs.models import db, FileQueueEntry, FileUpload
    web = Web(app, ids)
    for name in ('existing-public.txt', 'legacy-approved.txt'):
        response = web.request(web.normal, 'get', f'/file-areas/{ids["area_id"]}/{name}')
        need(response.status_code == 200 and response.data == BENIGN[name], 'Existing public file no longer downloadable')
    response = web.request(web.anonymous, 'get', f'/files/download/{ids["existing_upload_id"]}')
    need(response.status_code == 200 and response.data == BENIGN['existing-public.txt'], 'Existing gallery download changed')
    web.warm('existing-public.txt')
    web.private('legacy-pending.txt', ids['legacy_pending_id'])
    with app.app_context():
        legacy = db.session.get(FileQueueEntry, ids['legacy_pending_id'])
        need(legacy.status == 'pending' and Path(legacy.quarantine_path).read_bytes() == BENIGN['legacy-pending.txt'], 'Legacy private payload/history changed')
        approved_legacy = db.session.get(FileQueueEntry, ids['legacy_approved_id'])
        need(approved_legacy.status == 'approved' and approved_legacy.published_upload_id is None, 'Legacy approved history was reclassified')
    submitted = {}
    for name, data in [('clean-contribution.txt', BENIGN['clean-contribution.txt']), ('eicar-contribution.txt', eicar),
                        ('unavailable-scanner.txt', BENIGN['unavailable-scanner.txt'])]:
        calls_before = len(trace.read_text().splitlines())
        web.upload(name, data)
        with app.app_context():
            entry = FileQueueEntry.query.filter_by(filename=name).one()
            need(entry.status == 'pending' and entry.user_id == ids['author_id'], 'Wrong private intake or author')
            need(Path(entry.quarantine_path).read_bytes() == data, 'Intake bytes changed')
            submitted[name] = {'id': entry.id, 'private_path': entry.quarantine_path}
        need(len(trace.read_text().splitlines()) == calls_before, 'Pending intake unexpectedly claimed/required a scan')
        web.private(name, submitted[name]['id'])
    web.approve(submitted['clean-contribution.txt']['id'])
    with app.app_context():
        entry = db.session.get(FileQueueEntry, submitted['clean-contribution.txt']['id'])
        record = FileUpload.query.filter_by(original_filename='clean-contribution.txt').one()
        need(entry.status == 'approved' and entry.published_upload_id == record.id and record.is_public
             and record.uploader_id == ids['author_id'], 'Clean approval did not create one correctly linked publication')
        need(Path(record.file_path).read_bytes() == BENIGN['clean-contribution.txt'], 'Published clean bytes changed')
        clean_id = record.id
    web.warm('clean-contribution.txt')
    response = web.request(web.anonymous, 'get', f'/files/download/{clean_id}')
    need(response.status_code == 200 and response.data == BENIGN['clean-contribution.txt'], 'Approved clean file cannot be downloaded')
    web.approve(submitted['clean-contribution.txt']['id'])
    web.approve(submitted['eicar-contribution.txt']['id'])
    web.private('eicar-contribution.txt', submitted['eicar-contribution.txt']['id'])
    unavailable = args.state / 'nonexistent-synthetic-clamscan'
    need(not unavailable.exists(), 'Unavailable-scanner control path unexpectedly exists')
    os.environ['CLAMSCAN_PATH'] = str(unavailable)
    try:
        web.approve(submitted['unavailable-scanner.txt']['id'])
        web.private('unavailable-scanner.txt', submitted['unavailable-scanner.txt']['id'])
    finally:
        os.environ['CLAMSCAN_PATH'] = str(wrapper)
    with app.app_context():
        for name, data in [('eicar-contribution.txt', eicar), ('unavailable-scanner.txt', BENIGN['unavailable-scanner.txt'])]:
            entry = db.session.get(FileQueueEntry, submitted[name]['id'])
            need(entry.status == 'pending' and entry.published_upload_id is None
                 and Path(entry.quarantine_path).read_bytes() == data, 'Rejected approval lost private pending bytes')
            need(FileUpload.query.filter_by(original_filename=name).count() == 0, 'Rejected approval published data')
        need(FileUpload.query.filter_by(original_filename='clean-contribution.txt').count() == 1, 'Duplicate clean publication')
    records = [json.loads(line) for line in trace.read_text().splitlines() if line]
    need(len(records) == 4, 'Expected exactly two direct probes and two real approval scans')
    for name, expected in [('clean-contribution.txt', 0), ('eicar-contribution.txt', 1)]:
        matches = [r for r in records if r['argv'][-1] == submitted[name]['private_path']]
        need(len(matches) == 1 and matches[0]['returncode'] == expected, 'Actual approval scan call/exit missing')
        need(matches[0]['binary'] == str(args.scanner.resolve()), 'Observer executed a different scanner')
        approval_path = f'/admin/file-queue/{submitted[name]["id"]}/approve'
        need(any(row['method'] == 'post' and row['path'] == approval_path
                 and row['started_ns'] <= matches[0]['start_ns'] <= matches[0]['end_ns'] <= row['returned_ns']
                 for row in web.observations), 'Real scan was not inside its HTTP approval window')
        if expected == 1:
            need('EICAR' in matches[0]['stdout'].upper() and 'FOUND' in matches[0]['stdout'], 'Approval did not observe actual EICAR signature')
    finish(app)
    save(args.evidence / 'final-database-snapshot.json', database_snapshot(args.state / 'data/anetbbs.db'))
    save(args.evidence / 'final-file-hashes.json', file_snapshot(args.state))
    verify_source(args.source, args.manifest, CANDIDATE)
    save(args.evidence / 'acceptance-result.json', {'status': 'PASS', 'source': source, 'seed_source': BASE,
        'identities': ids, 'actual_scanner_calls': records, 'http': web.observations,
        'existing_public_downloads_preserved': True, 'legacy_pending_private': True,
        'legacy_approved_history_preserved': True, 'clean_publication_id': clean_id,
        'one_clean_publication_exact_bytes_original_author': True, 'eicar_approval_stays_pending_private': True,
        'unavailable_scanner_approval_stays_pending_private': True, 'unavailable_scanner_path': str(unavailable),
        'csrf_and_real_login': True, 'nas_cache_hot_positive_control': True,
        'flask_config': 'TestingConfig/TESTING=True with CSRF explicitly enabled',
        'network_listener_started': False,
        'scanner_mocked': False, 'sample_executed': False, 'payloads_and_database_stay_private_on_linux': True,
        'scope': 'Synthetic migration and real ClamAV approval through actual application WSGI/routes in Flask test client with CSRF; no network listener, live service, physical NAS, transport or process-quiescence claim.'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['seed', 'accept'])
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--state', type=Path, default=Path('/state'))
    parser.add_argument('--evidence', type=Path, default=Path('/out/evidence'))
    parser.add_argument('--scanner', type=Path, default=Path('/usr/bin/clamscan'))
    parser.add_argument('--scan-timeout', type=int, default=180)
    args = parser.parse_args()
    guard(args.state, args.evidence)
    args.evidence.mkdir(mode=0o700, parents=True, exist_ok=True)
    source = verify_source(args.source, args.manifest, BASE if args.action == 'seed' else CANDIDATE)
    if args.action == 'seed':
        seed(args, source)
    else:
        accept(args, source)
    print(json.dumps({'status': 'PASS', 'phase': args.action, 'revision': source['revision']}))


if __name__ == '__main__':
    main()
