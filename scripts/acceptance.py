"""Actual production startup, HTTP/CSRF and native FTP against synthetic SQLite only."""
import eventlet
eventlet.monkey_patch()

import argparse
from datetime import datetime
import ftplib
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time

from common import DATABASE, STATE, bootstrap, database_snapshot, file_snapshot, guard, load, save, sha, source_guard

sys.dont_write_bytecode = True
PAYLOAD = b'Harmless PR55 review contribution, with no scanner dependency.\n'


def seed(app, auth):
    from anetbbs.models import db, User, FileArea, FileQueueEntry, FileUpload, UserActivity
    with app.app_context():
        assert 'published_upload_id' not in FileQueueEntry.__table__.columns
        normal = User(username='review_author', email='author@example.invalid', access_level=10,
                      is_admin=False, is_active=True, is_locked=False, is_verified=True)
        admin = User(username='review_sysop', email='sysop@example.invalid', access_level=255,
                     is_admin=True, is_active=True, is_locked=False, is_verified=True)
        for user in (normal, admin):
            user.set_password(auth['login'])
        area = FileArea(tag='REVIEW.USERS', name='Review users', storage_path=str(STATE / 'data/area'),
                        is_active=True, min_access_level=0, is_sysop_only=False, upload_permission='users')
        restricted = FileArea(tag='REVIEW.NONE', name='Review disabled', storage_path=str(STATE / 'data/none'),
                              is_active=True, min_access_level=0, is_sysop_only=False, upload_permission='none')
        db.session.add_all([normal, admin, area, restricted]); db.session.flush()
        for directory in ('area', 'none', 'uploads', 'file-queue'):
            (STATE / 'data' / directory).mkdir(parents=True, exist_ok=True)
        (STATE / 'data/file-queue').chmod(0o700)
        public = STATE / 'data/area/legacy-public.txt'; public.write_bytes(PAYLOAD)
        private = STATE / 'data/file-queue/legacy-pending.txt'; private.write_bytes(PAYLOAD + b'private\n')
        record = FileUpload(uploader_id=normal.id, filename=public.name, original_filename=public.name,
                            file_path=str(public), file_size=public.stat().st_size, mime_type='text/plain',
                            content_hash=sha(public), file_area_id=area.id, is_public=True)
        gallery = STATE / 'data/uploads/legacy-gallery.txt'; gallery.write_bytes(PAYLOAD + b'gallery\n')
        gallery_record = FileUpload(uploader_id=normal.id, filename=gallery.name, original_filename=gallery.name,
            file_path=str(gallery), file_size=gallery.stat().st_size, mime_type='text/plain',
            content_hash=sha(gallery), is_public=True)
        pending = FileQueueEntry(file_area_id=area.id, user_id=normal.id, filename=private.name,
                                 quarantine_path=str(private), description='Legacy private contribution',
                                 size_bytes=private.stat().st_size, status='pending')
        approved = FileQueueEntry(file_area_id=area.id, user_id=normal.id, filename=public.name,
                                  quarantine_path=str(STATE / 'data/file-queue/old-approved-missing'),
                                  description='Legacy approved history', size_bytes=len(PAYLOAD), status='approved',
                                  reviewed_by_id=admin.id, reviewed_at=datetime(2026, 12, 3, 10, 0))
        db.session.add_all([record, gallery_record, pending, approved, UserActivity(user_id=normal.id,
            activity_type='review_migration_marker', service='lab', details='Preserve synthetic unrelated state')])
        db.session.commit()
        identities = dict(normal=normal.id, admin=admin.id, area=area.id, restricted=restricted.id,
                          public=record.id, gallery=gallery_record.id, pending=pending.id, approved=approved.id)
        (STATE / '.identities.json').write_text(json.dumps(identities))
        db.session.remove(); db.engine.dispose()
    return identities


class Web:
    def __init__(self, app, auth):
        import eventlet.wsgi
        import requests
        self.requests, self.auth, self.observations, self.login_tokens = requests, auth, [], {}
        self.socket = eventlet.listen(('127.0.0.1', 0))
        self.base = 'http://127.0.0.1:' + str(self.socket.getsockname()[1])
        self.worker = eventlet.spawn(eventlet.wsgi.server, self.socket, app, log_output=False)
        self.normal = self.login('review_author')
        self.admin = self.login('review_sysop')
        self.anonymous = requests.Session()

    def request(self, client, method, path, **kwargs):
        result = client.request(method, self.base + path, timeout=15, allow_redirects=False, **kwargs)
        self.observations.append({'method': method, 'path': path, 'status': result.status_code,
            'bytes': len(result.content), 'body_sha256': hashlib.sha256(result.content).hexdigest()})
        save('HTTP-observations.json', self.observations)
        return result

    def token(self, client, path):
        response = self.request(client, 'GET', path)
        assert response.status_code == 200
        match = re.search(rb'name="csrf_token"[^>]*value="([^"]+)"', response.content)
        assert match, 'Real CSRF form required'
        return html.unescape(match.group(1).decode())

    def login(self, name):
        session = self.requests.Session()
        token = self.token(session, '/auth/login')
        bad = self.request(session, 'POST', '/auth/login', data={'username': name})
        assert bad.status_code == 400
        response = self.request(session, 'POST', '/auth/login', data={
            'username': name, 'password': self.auth['login'], 'csrf_token': token})
        assert response.status_code in (302, 303)
        self.login_tokens[session] = token
        return session

    def upload(self, client, name, area):
        token = self.token(client, '/files/upload')
        return self.request(client, 'POST', '/files/upload', data={
            'csrf_token': token, 'file_area_id': area, 'description': 'Synthetic review contribution'},
            files={'file': (name, PAYLOAD, 'text/plain')})

    def decide(self, entry, action):
        token = self.token(self.admin, '/admin/file-queue/')
        response = self.request(self.admin, 'POST', '/admin/file-queue/' + str(entry) + '/' + action,
                                data={'csrf_token': token})
        assert response.status_code in (302, 303)

    def close(self):
        self.socket.close(); self.worker.kill()
        for client in (self.normal, self.admin, self.anonymous):
            client.close()


def settle(app):
    cache = app.extensions.get('file_listing_cache')
    if not cache:
        return
    end = time.monotonic() + 20
    while time.monotonic() < end:
        with cache.lock:
            if not cache.jobs:
                return
        eventlet.sleep(.01)
    raise AssertionError('Native listing cache did not settle')


def publication(app, name):
    from anetbbs.models import db, FileUpload
    with app.app_context():
        db.session.expire_all()
        records = FileUpload.query.filter_by(original_filename=name).all()
        return [dict(id=row.id, filename=row.filename, path=row.file_path, public=row.is_public,
                     uploader=row.uploader_id, bytes=row.file_size) for row in records]


def ftp_trial(app, auth, identities, *, failure=False):
    from eventlet.patcher import original
    from anetbbs.ftp.server import build_server
    server = build_server(app, '127.0.0.1', 0, root_dir=str(STATE / 'ftp'), pasv_ports_range='40100-40120')
    thread = original('threading').Thread(target=server.serve_forever,
        kwargs=dict(timeout=.02, blocking=True, handle_exit=False), daemon=True)
    thread.start(); observations = []
    try:
        for username, admin in (('review_author', False), ('review_sysop', True)):
            client = ftplib.FTP(); client.connect('127.0.0.1', server.socket.getsockname()[1], timeout=10)
            client.login(username, auth['login']); client.cwd('REVIEW.USERS')
            for command in ('STOR', 'APPE', 'STOU'):
                name = ('admin-' if admin else 'normal-') + command.lower() + '.txt'
                try:
                    response = client.storbinary(command + ' ' + name, io.BytesIO(PAYLOAD))
                    accepted = True
                except ftplib.error_perm as error:
                    response = str(error); accepted = False
                client.voidcmd('NOOP')  # The native receive callback must finish before inspecting DB/files.
                if failure:
                    assert not accepted and response.startswith('550')
                    assert not list((STATE / 'data/area').glob(name + '*'))
                else:
                    assert accepted and response.startswith('226')
                    paths = list((STATE / 'data/area').glob(name + '*'))
                    assert len(paths) == 1 and paths[0].read_bytes() == PAYLOAD
                    from anetbbs.models import db, FileUpload
                    with app.app_context():
                        db.session.expire_all()
                        tracked = FileUpload.query.filter_by(filename=paths[0].name, file_area_id=identities['area']).all()
                        assert len(tracked) == 1 and tracked[0].is_public
                        assert Path(tracked[0].file_path).resolve() == paths[0].resolve()
                        assert tracked[0].file_size == len(PAYLOAD)
                        assert tracked[0].uploader_id == identities['admin' if admin else 'normal']
                observations.append({'user_is_admin': admin, 'command': command, 'accepted': accepted,
                                     'reply_code': response[:3]})
            if not failure:
                if admin:
                    assert client.storbinary('APPE admin-stor.txt', io.BytesIO(b'append\n')).startswith('226')
                    client.voidcmd('NOOP')
                    assert (STATE / 'data/area/admin-stor.txt').read_bytes() == PAYLOAD + b'append\n'
                else:
                    try:
                        client.storbinary('STOR legacy-public.txt', io.BytesIO(b'not permitted'))
                    except ftplib.error_perm as error:
                        assert str(error).startswith('550')
                    else:
                        raise AssertionError('Normal user replaced existing public file')
                client.cwd('/REVIEW.NONE')
                try:
                    client.storbinary('STOR forbidden.txt', io.BytesIO(PAYLOAD))
                except ftplib.error_perm:
                    pass
                client.voidcmd('NOOP')
                assert not (STATE / 'data/none/forbidden.txt').exists()
            client.quit()
        anonymous = ftplib.FTP(); anonymous.connect('127.0.0.1', server.socket.getsockname()[1], timeout=10)
        anonymous.login(); anonymous.cwd('REVIEW.USERS')
        try:
            anonymous.storbinary('STOR anonymous.txt', io.BytesIO(PAYLOAD))
        except ftplib.error_perm as error:
            assert str(error).startswith('550')
        else:
            raise AssertionError('Anonymous FTP write accepted')
        anonymous.quit()
        assert (STATE / 'data/area/legacy-public.txt').read_bytes() == PAYLOAD
        return observations
    finally:
        server.close_all(); thread.join(timeout=3)
        assert not thread.is_alive()


def verify_upgrade(before, after, control):
    from anetbbs.models import User, FileUpload, UserActivity
    assert before['user_version'] == after['user_version']
    assert [r for r in control['schema'] if r[2] != 'file_queue'] == [r for r in after['schema'] if r[2] != 'file_queue']
    assert set(control['tables']) == set(after['tables'])
    for name in control['tables']:
        if name != 'file_queue':
            assert control['tables'][name] == after['tables'][name], 'Unexpected nonqueue state change versus current-main startup: ' + name
    for model in (User, FileUpload, UserActivity):
        name = model.__tablename__
        assert before['tables'][name] == after['tables'][name], 'Original synthetic account/public/marker state changed: ' + name
    old, new = before['tables']['file_queue'], after['tables']['file_queue']
    assert old['legacy_rows_sha256'] == new['legacy_rows_sha256']
    assert [r[1] for r in new['columns']] == [r[1] for r in old['columns']] + ['published_upload_id']
    assert next(r for r in new['columns'] if r[1] == 'file_area_id')[3] == 0
    assert any(r[2:5] == ['file_uploads', 'published_upload_id', 'id'] for r in new['foreign_keys'])
    assert any(row['definition'][2] == 1 and [r[2] for r in row['columns']] == ['published_upload_id']
               for row in new['indexes'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['seed', 'control', 'migration', 'failure', 'restart',
                                         'ftp-upgrade', 'ftp-failure'], required=True)
    args = parser.parse_args(); guard()
    kind = 'schema' if args.mode == 'seed' else 'control' if args.mode == 'control' else 'candidate'
    source = source_guard(kind)
    assert 'CLAMSCAN_PATH' not in os.environ, 'The normal default scanner configuration must remain unset'
    assert shutil.which('clamscan') is None, 'Default policy lab must have no installed ClamAV'
    (STATE / 'data').mkdir(exist_ok=True)
    before = database_snapshot() if DATABASE.exists() else None
    files_before = file_snapshot()
    backups_before = {path.name: sha(path) for path in (STATE / 'data/.file-queue-migration-backups').glob('*.bak')}
    minimal_ftp = args.mode.startswith('ftp-')
    app, auth, denied = bootstrap(Path('/source'), failure=args.mode in ('failure', 'ftp-failure'), minimal_ftp=minimal_ftp)
    report = {'mode': args.mode, 'source': source, 'status': 'NOT_COMPLETED',
              'real_ClamAV_absent': True, 'normal_production_factory': not minimal_ftp, 'TESTING': app.testing,
              'actual_factory': 'anetbbs.ftp.server.build_minimal_app' if minimal_ftp else 'anetbbs.web_app.create_app',
              'migration_only_environment_flag': False, 'payloads_or_database_exported': False}
    from anetbbs.models import db, FileQueueEntry, User, FileUpload, UserActivity
    from anetbbs.features.virus_scan import scan_path
    from importlib.metadata import distributions
    save('runtime-packages.json', {d.metadata['Name']: d.version for d in distributions()})
    web = None
    try:
        if args.mode == 'seed':
            assert before is None
            identities = seed(app, auth)
            save('legacy-snapshot.json', database_snapshot())
            save('legacy-files.json', file_snapshot())
            report.update(identities=identities, schema_from_real_previous_models=True, drop_all_called=False)
        else:
            identities = load(STATE / '.identities.json')
            with app.app_context():
                db.session.remove(); db.engine.dispose()
            after = database_snapshot()
            save('before-startup.json', before); save('after-startup-before-HTTP.json', after)
            if args.mode in ('migration', 'ftp-upgrade'):
                control = load(STATE / '.control-startup.json') if args.mode == 'migration' else before
                verify_upgrade(before, after, control)
                report['unrelated_current_main_startup_table_changes'] = [name for name in before['tables']
                    if name != 'file_queue' and before['tables'][name] != control['tables'].get(name)]
                report['all_nonqueue_tables_match_current_main_startup'] = True
                assert not app.config.get('FILE_QUEUE_MIGRATION_FAILED')
                assert app.config.get('FILE_QUEUE_MIGRATION_WARNING') is None
                assert files_before == file_snapshot()
                backups = list((STATE / 'data/.file-queue-migration-backups').glob('*.bak'))
                assert len(backups) == 1 and database_snapshot(backups[0]) == before
                report['verified_backup'] = {'sha256': sha(backups[0]), 'logical_snapshot_equals_original': True}
            elif args.mode in ('failure', 'ftp-failure'):
                assert denied and app.config['FILE_QUEUE_MIGRATION_FAILED'] is True
                assert app.config['FILE_UPLOADS_ENABLED'] is False
                assert app.config['FILE_QUEUE_MIGRATION_WARNING'] == load('/lab/plan.json')['migration_warning']
                control = load(STATE / '.control-startup.json') if args.mode == 'failure' else before
                assert after == control, 'Failed upgrade changed state beyond normal current-main startup'
                assert before['tables']['file_queue'] == after['tables']['file_queue']
                for model in (User, FileUpload, UserActivity):
                    name = model.__tablename__
                    assert before['tables'][name] == after['tables'][name]
                assert files_before == file_snapshot()
                report['actual_SQLite_authorizer_denials'] = denied
                report['all_database_state_matches_current_main_startup'] = True
            elif args.mode == 'restart':
                # This restart follows real logins/downloads; unrelated startup housekeeping
                # may update session rows. Migration idempotence means no schema/queue/backup change.
                assert before['schema'] == after['schema']
                assert before['tables']['file_queue'] == after['tables']['file_queue']
                assert files_before == file_snapshot()
                assert backups_before == {path.name: sha(path) for path in
                    (STATE / 'data/.file-queue-migration-backups').glob('*.bak')}
                assert not app.config.get('FILE_QUEUE_MIGRATION_FAILED')
                report.update(idempotent_queue_schema_rows_and_backup=True,
                    unrelated_startup_table_changes=[name for name in before['tables']
                        if before['tables'][name] != after['tables'][name]], status='PASS')
                save('acceptance-receipt.json', report)
                return
            if minimal_ftp:
                assert (args.mode == 'ftp-failure') is bool(app.config['FILE_QUEUE_MIGRATION_FAILED'])
                report['FTP'] = ftp_trial(app, auth, identities, failure=args.mode == 'ftp-failure')
                report.update(status='PASS', full_web_factory_not_called=True)
                assert source_guard(kind) == source
                save('acceptance-receipt.json', report)
                return
            web = Web(app, auth)
            scanner = scan_path(str(STATE / 'data/area/legacy-public.txt'))
            assert scanner.infected is False and scanner.scanner_available is False
            report['real_optional_scanner_result'] = dict(scanner._asdict())
            public = web.request(web.normal, 'GET', '/file-areas/' + str(identities['area']) + '/legacy-public.txt')
            assert public.status_code == 200 and public.content == PAYLOAD
            gallery_public = web.request(web.anonymous, 'GET', '/files/download/' + str(identities['gallery']))
            assert gallery_public.status_code == 200 and gallery_public.content == PAYLOAD + b'gallery\n'
            report['legacy_public_HTTP_routes'] = {'area_raw_status': public.status_code,
                'area_bytes': len(public.content), 'gallery_file_id_status': gallery_public.status_code,
                'gallery_bytes': len(gallery_public.content), 'both_exact_expected_bytes': True}
            gallery = web.request(web.normal, 'GET', '/files/')
            area_listing = web.request(web.normal, 'GET', '/file-areas/' + str(identities['area']))
            assert gallery.status_code == area_listing.status_code == 200
            assert b'legacy-pending.txt' not in gallery.content and b'legacy-pending.txt' not in area_listing.content
            raw_private = web.request(web.normal, 'GET', '/file-areas/' + str(identities['area']) + '/legacy-pending.txt')
            preview = web.request(web.normal, 'GET', '/admin/file-queue/' + str(identities['pending']) + '/download')
            queue_index = web.request(web.normal, 'GET', '/admin/file-queue/')
            assert raw_private.status_code == 404 and queue_index.status_code == 403
            preview_exists = 'file_queue.download' in app.view_functions
            if args.mode == 'control':
                assert not preview_exists and preview.status_code == 404
            else:
                assert preview_exists and preview.status_code == 403
            report['legacy_pending_HTTP_privacy'] = {'gallery_not_listed': True, 'area_not_listed': True,
                'raw_area_download_status': raw_private.status_code, 'nonadmin_preview_status': preview.status_code,
                'preview_route_exists': preview_exists, 'nonadmin_queue_index_status': queue_index.status_code}
            if args.mode == 'failure':
                warning = load('/lab/plan.json')['migration_warning'].encode()
                for _ in range(2):
                    assert warning in web.request(web.admin, 'GET', '/').content
                    assert warning not in web.request(web.normal, 'GET', '/').content
                assert web.request(web.admin, 'GET', '/admin/file-queue/').status_code == 503
                assert web.request(web.normal, 'POST', '/files/delete/' + str(identities['gallery']),
                    data={'csrf_token': web.login_tokens[web.normal]}).status_code == 503
                assert web.request(web.admin, 'POST', '/file-areas/' + str(identities['area']) + '/manage/delete',
                    data={'csrf_token': web.login_tokens[web.admin], 'filename': 'legacy-public.txt'}).status_code == 503
                assert (STATE / 'data/area/legacy-public.txt').read_bytes() == PAYLOAD
                for client in (web.normal, web.admin):
                    assert web.request(client, 'GET', '/files/upload').status_code >= 400
                    response = web.request(client, 'POST', '/files/upload', data={
                        'csrf_token': web.login_tokens[client], 'file_area_id': identities['area']},
                        files={'file': ('denied.txt', PAYLOAD, 'text/plain')})
                    assert response.status_code in (404, 503), 'Failure gate must reject a valid-CSRF upload'
                    assert publication(app, 'denied.txt') == []
                report['FTP'] = ftp_trial(app, auth, identities, failure=True)
                final = database_snapshot()
                assert final['tables']['file_uploads']['row_count'] == before['tables']['file_uploads']['row_count']
                assert final['tables']['file_queue']['legacy_rows_sha256'] == before['tables']['file_queue']['legacy_rows_sha256']
                report['HTTP_alive_public_download_and_admin_persistent_warning'] = True
            else:
                defaults = dict(FILE_UPLOADS_ENABLED=True, FILE_MOD_QUEUE_ENABLED=False,
                                FILE_UPLOAD_MIN_ACCESS_LEVEL=0, CLAMSCAN_TIMEOUT=60)
                report['default_config_raw'] = {key: {'present': key in app.config, 'value': app.config.get(key)}
                                                for key in defaults}
                report['default_config'] = {key: app.config.get(key, default) for key, default in defaults.items()}
                assert app.config.get('FILE_MOD_QUEUE_ENABLED', False) is False
                report['default_uploads'] = []
                for client, name, uid in ((web.normal, 'normal-default.txt', identities['normal']),
                                          (web.admin, 'sysop-default.txt', identities['admin'])):
                    response = web.upload(client, name, identities['area'])
                    assert response.status_code in (302, 303)
                    rows = publication(app, name); assert len(rows) == 1 and rows[0]['public'] and rows[0]['uploader'] == uid
                    downloaded = web.request(web.anonymous, 'GET', '/files/download/' + str(rows[0]['id']))
                    assert downloaded.status_code == 200 and downloaded.content == PAYLOAD
                    report['default_uploads'].append({'actor_is_admin': uid == identities['admin'],
                        'upload_status': response.status_code, 'published_rows': 1, 'download_status': downloaded.status_code,
                        'bytes': len(downloaded.content), 'content_sha256': hashlib.sha256(downloaded.content).hexdigest(),
                        'original_author_preserved': rows[0]['uploader'] == uid})
                report['FTP'] = ftp_trial(app, auth, identities)
                if args.mode == 'migration':
                    app.config['FILE_MOD_QUEUE_ENABLED'] = True
                    listing = '/file-areas/' + str(identities['area'])
                    assert web.request(web.normal, 'GET', listing).status_code == 200
                    settle(app)
                    pending_response = web.upload(web.normal, 'pending-new.txt', identities['area'])
                    assert pending_response.status_code in (302, 303)
                    acknowledgement = web.request(web.normal, 'GET', pending_response.headers['Location'])
                    assert b'pending-new.txt' in acknowledgement.content and b'pending sysop approval' in acknowledgement.content
                    report['own_submission_acknowledgement_consumed_before_catalog_check'] = True
                    with app.app_context():
                        pending = FileQueueEntry.query.filter_by(filename='pending-new.txt').one()
                        pending_id = pending.id; private = Path(pending.quarantine_path)
                        assert pending.status == 'pending' and private.is_file()
                    assert publication(app, 'pending-new.txt') == []
                    assert b'pending-new.txt' not in web.request(web.normal, 'GET', listing).content
                    assert web.request(web.normal, 'GET', '/admin/file-queue/' + str(pending_id) + '/download').status_code == 403
                    assert web.request(web.admin, 'GET', '/admin/file-queue/' + str(pending_id) + '/download').content == PAYLOAD
                    web.decide(pending_id, 'approve')
                    rows = publication(app, 'pending-new.txt'); assert len(rows) == 1 and rows[0]['public']
                    assert web.request(web.anonymous, 'GET', '/files/download/' + str(rows[0]['id'])).content == PAYLOAD
                    web.request(web.normal, 'GET', listing); settle(app)
                    assert b'pending-new.txt' in web.request(web.normal, 'GET', listing).content
                    web.decide(pending_id, 'withdraw')
                    assert web.request(web.anonymous, 'GET', '/files/download/' + str(rows[0]['id'])).status_code == 404
                    assert b'pending-new.txt' not in web.request(web.normal, 'GET', listing).content
                    report['pending_private_approve_public_withdraw_cache_hot'] = True
            report['HTTP_observations'] = web.observations
        report['status'] = 'PASS'
        assert source_guard(kind) == source
        save('acceptance-receipt.json', report)
    finally:
        if web:
            web.close()
        settle(app)
        cache = app.extensions.get('file_listing_cache')
        if cache:
            cache.pool.shutdown(wait=True)
        with app.app_context():
            db.session.remove(); db.engine.dispose()


if __name__ == '__main__':
    main()
