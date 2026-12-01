"""Synthetic acceptance of upload authorization and SysOp moderation.

All storage and SQLite state live under TemporaryDirectory.  CSRF remains
enabled, including login, upload and review POSTs; no external scanners,
mail, peers or production data participate in these tests.
"""
import html
import gc
import io
import logging
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch


class GKSFileUploadModerationTests(unittest.TestCase):
    PASSWORD = 'Synthetic-upload-lab-password'

    @classmethod
    def setUpClass(cls):
        import anetbbs.config as cfg
        from sqlalchemy.pool import NullPool

        cls._temp = tempfile.TemporaryDirectory(prefix='gks-file-acceptance-')
        cls.root = Path(cls._temp.name)
        cls._config_original = {}
        changes = {
            'SQLALCHEMY_DATABASE_URI': 'sqlite:///' + str(cls.root / 'lab.sqlite3'),
            'DATA_DIR': str(cls.root / 'data'),
            'INSTALL_DIR': str(cls.root),
            'UPLOADS_DIR': str(cls.root / 'data' / 'uploads'),
            'AVATARS_DIR': str(cls.root / 'data' / 'avatars'),
            'NETWORK_JOIN_DIR': str(cls.root / 'data' / 'network_join'),
            'LOG_FILE': str(cls.root / 'lab.log'),
            'SECRET_KEY': 'synthetic-csrf-key-not-for-service-use',
            'WTF_CSRF_ENABLED': True,
            'SQLALCHEMY_ENGINE_OPTIONS': {
                'poolclass': NullPool, 'connect_args': {'timeout': 15}},
        }
        for key, value in changes.items():
            cls._config_original[key] = getattr(cfg.TestingConfig, key)
            setattr(cfg.TestingConfig, key, value)
        cls._environment = patch.dict(os.environ, {
            'FLASK_ENV': 'testing', 'ANETBBS_SCHEMA_MIGRATE_ONLY': '1',
        })
        cls._environment.start()
        from anetbbs.web_app import create_app
        cls.app = create_app('testing')
        cls.app.config.update(
            TESTING=True, WTF_CSRF_ENABLED=True,
            FILE_UPLOADS_ENABLED=True, FILE_MOD_QUEUE_ENABLED=True,
            UPLOAD_MAX_SIZE=1024, ALLOWED_EXTENSIONS={'txt', 'zip'},
            REGISTRATION_REQUIRE_VERIFIED_EMAIL=True,
            # Production GKS will require a completed clean scan.
            FILE_SCAN_REQUIRE_CLEAN=True,
        )
        from anetbbs.models import User
        user = User(username='hash-only')
        user.set_password(cls.PASSWORD)
        cls._password_hash = user.password_hash

    @classmethod
    def tearDownClass(cls):
        import anetbbs.config as cfg
        from anetbbs.models import db
        with cls.app.app_context():
            db.session.remove()
            db.engine.dispose()
        for key, value in cls._config_original.items():
            setattr(cfg.TestingConfig, key, value)
        cls._environment.stop()
        # Windows cannot unlink an open rotating log. Close only this
        # fixture's handlers, preserving handlers owned by other tests.
        loggers = [logging.getLogger()] + [
            value for value in logging.Logger.manager.loggerDict.values()
            if isinstance(value, logging.Logger)]
        for logger in loggers:
            for handler in logger.handlers[:]:
                if (isinstance(handler, logging.FileHandler)
                        and Path(handler.baseFilename).is_relative_to(cls.root)):
                    logger.removeHandler(handler)
                    handler.close()
        gc.collect()
        cls._temp.cleanup()

    def setUp(self):
        from anetbbs.models import db, FileArea, User
        from anetbbs.features import rate_limit
        rate_limit._buckets.clear()
        self.app.config.update(
            FILE_UPLOADS_ENABLED=True, FILE_MOD_QUEUE_ENABLED=True,
            FILE_SCAN_REQUIRE_CLEAN=True, UPLOAD_MAX_SIZE=1024,
            REGISTRATION_REQUIRE_VERIFIED_EMAIL=True,
        )
        self.case = Path(tempfile.mkdtemp(prefix='case-', dir=self.root))
        self.app.config['DATA_DIR'] = str(self.case / 'data')
        self.app.config['UPLOADS_DIR'] = str(self.case / 'data' / 'uploads')
        self.storage = self.case / 'published'
        self.storage.mkdir()
        self.context = self.app.app_context()
        self.context.push()
        db.session.remove()
        db.drop_all()
        db.create_all()
        users = [
            User(username='lab_normal', email='normal@example.invalid',
                 password_hash=self._password_hash, access_level=10,
                 is_admin=False, is_active=True, is_locked=False, is_verified=True),
            User(username='lab_restricted', email='restricted@example.invalid',
                 password_hash=self._password_hash, access_level=0,
                 is_admin=False, is_active=True, is_locked=False, is_verified=True),
            User(username='lab_sysop', email='sysop@example.invalid',
                 password_hash=self._password_hash, access_level=255,
                 is_admin=True, is_active=True, is_locked=False, is_verified=True),
        ]
        db.session.add_all(users)
        db.session.commit()
        self.users = {u.username: u.id for u in users}
        area = FileArea(tag='LAB.FILES', name='Synthetic files',
                        storage_path=str(self.storage), is_active=True,
                        min_access_level=0, upload_permission='users')
        db.session.add(area)
        db.session.commit()
        self.area_id = area.id
        self._csrf_tokens = {}
        self.normal = self._login('lab_normal')
        self.sysop = self._login('lab_sysop')
        self.anonymous = self.app.test_client()
        from anetbbs.features.virus_scan import ScanResult
        self.scan = patch('anetbbs.features.virus_scan.scan_path',
                          return_value=ScanResult(False, '', 'clean', True))
        self.scan_mock = self.scan.start()
        self.hatch = patch('anetbbs.echomail.tic.hatch_local_file')
        self.hatch_mock = self.hatch.start()

    def tearDown(self):
        from anetbbs.models import db
        self.hatch.stop()
        self.scan.stop()
        db.session.remove()
        self.context.pop()

    def _csrf(self, client, route='/files/upload'):
        key = (client, route)
        if key in self._csrf_tokens:
            return self._csrf_tokens[key]
        response = self._request(client, 'get', route)
        self.assertEqual(response.status_code, 200, response.location)
        match = re.search(rb'name="csrf_token"[^>]*value="([^"]+)"', response.data)
        self.assertIsNotNone(match, 'The real form must issue a CSRF token')
        token = html.unescape(match.group(1).decode())
        self._csrf_tokens[key] = token
        return token

    def _request(self, client, method, path, **kwargs):
        # Each real request gets its own application context. Keeping the
        # DB assertion context active here would leak Flask-Login's cached
        # current_user between different clients through flask.g.
        self.context.pop()
        try:
            return getattr(client, method)(path, **kwargs)
        finally:
            self.context = self.app.app_context()
            self.context.push()

    def _login(self, username):
        client = self.app.test_client()
        token = self._csrf(client, '/auth/login')
        with patch('anetbbs.echomail.interbbs_sync.post_lastcaller_to_interbbs'):
            response = self._request(client, 'post', '/auth/login', data={
                'username': username, 'password': self.PASSWORD,
                'csrf_token': token,
            })
        self.assertEqual(response.status_code, 302)
        with client.session_transaction() as session:
            self.assertEqual(int(session['_user_id'].split(':')[0]), self.users[username])
        return client

    def _post_upload(self, route='gallery', *, client=None, filename='sample.txt',
                     content=b'Synthetic contribution', csrf=True, area_id=None,
                     token=None, extra=None):
        client = client or self.normal
        area_id = self.area_id if area_id is None else area_id
        paths = {
            'gallery': '/files/upload',
            'area': f'/file-areas/{area_id}/upload',
            'smart': '/file-areas/smart-upload',
            'manage': f'/file-areas/{area_id}/manage/upload',
        }
        data = {'file': (io.BytesIO(content), filename),
                'description': 'Synthetic authorship test'}
        data['file_area_id' if route == 'gallery' else 'area_id'] = str(area_id)
        data.update(extra or {})
        if csrf:
            data['csrf_token'] = token or self._csrf(client)
        return self._request(client, 'post', paths[route], data=data,
                             content_type='multipart/form-data')

    def _all_upload_files(self):
        roots = [self.case / 'data', self.storage]
        return [p for root in roots if root.exists() for p in root.rglob('*')
                if p.is_file() and not p.name.startswith('.')]

    def _private_files(self):
        path = self.case / 'data' / 'file-queue'
        material = []
        for item in path.rglob('*') if path.exists() else []:
            if re.fullmatch(r'\.(?:publish-[0-9a-f]{64}|review-[1-9][0-9]*)\.lock', item.name):
                # Persistent lock inodes must survive release so a waiter
                # cannot lock an unlinked inode while a new caller replaces
                # it. This is coordination metadata, never retained content.
                self.assertIn(item.read_bytes(), (b'', b'\0'))
            else:
                material.append(item)
        return material

    def _review(self, entry_id, action, *, client=None, csrf=True, **data):
        client = client or self.sysop
        if csrf:
            data['csrf_token'] = self._csrf(client)
        return self._request(client, 'post',
                             f'/admin/file-queue/{entry_id}/{action}', data=data)

    def _assert_nothing_written(self):
        from anetbbs.models import FileQueueEntry, FileUpload
        self.assertEqual(FileUpload.query.count(), 0)
        self.assertEqual(FileQueueEntry.query.count(), 0)
        self.assertEqual(self._all_upload_files(), [])
        self.assertEqual(self._private_files(), [])

    def _assert_not_public(self, filename):
        from anetbbs.models import FileUpload
        self.assertEqual(FileUpload.query.count(), 0)
        self.assertFalse((self.storage / filename).exists())
        self.assertFalse(list((self.case / 'data' / 'uploads').glob('*')))
        for client in (self.anonymous, self.normal):
            for url in (f'/file-areas/{self.area_id}/{filename}', '/files/download/1'):
                self.assertNotEqual(self._request(client, 'get', url).status_code, 200)
            listing = self._request(client, 'get', '/files/').data
            self.assertNotRegex(listing, rb'href=["\']/files/download/')
        self.hatch_mock.assert_not_called()

    def test_legacy_gallery_denies_restricted_area_before_any_write(self):
        from anetbbs.models import db, FileArea, FileQueueEntry, FileUpload
        area = db.session.get(FileArea, self.area_id)
        area.is_sysop_only = True
        area.min_access_level = 200
        db.session.commit()
        self._post_upload()
        self.assertEqual(FileUpload.query.count(), 0)
        self.assertEqual(FileQueueEntry.query.count(), 0)
        self.assertEqual(self._all_upload_files(), [])
        self.scan_mock.assert_not_called()
        self.hatch_mock.assert_not_called()

    def test_legacy_gallery_stays_private_until_sysop_approval(self):
        from anetbbs.models import FileQueueEntry, FileUpload
        self._post_upload(filename='gallery-moderated.txt')
        self.assertEqual(FileUpload.query.count(), 0)
        entry = FileQueueEntry.query.one()
        self.assertEqual(entry.status, 'pending')
        self.assertEqual(entry.user_id, self.users['lab_normal'])
        self.assertTrue(Path(entry.quarantine_path).is_file())
        self.assertNotEqual(Path(entry.quarantine_path).parent, self.storage)
        self.assertEqual(self._request(self.anonymous, 'get',
                                      '/files/download/1').status_code, 404)
        self.assertEqual(self._request(self.normal, 'get',
            f'/file-areas/{self.area_id}/gallery-moderated.txt').status_code, 404)
        self.hatch_mock.assert_not_called()

    def test_csrf_is_required_for_every_upload_entry(self):
        from anetbbs.models import FileQueueEntry, FileUpload
        for route in ('gallery', 'area', 'smart', 'manage'):
            with self.subTest(route=route):
                response = self._post_upload(route, client=self.sysop, csrf=False)
                self.assertEqual(response.status_code, 400)
        self.assertEqual(FileUpload.query.count(), 0)
        self.assertEqual(FileQueueEntry.query.count(), 0)
        self.assertEqual(self._all_upload_files(), [])

    def _area_authorization_matrix(self, route):
        from anetbbs.models import db, FileArea
        restricted = self._login('lab_restricted')
        cases = (
            ('inactive', self.normal, {'is_active': False}),
            ('sysop_only', self.normal, {'is_sysop_only': True}),
            ('read_level', self.normal, {'min_access_level': 200}),
            ('write_level', self.normal, {'min_write_level': 20}),
            ('no_uploads', self.normal, {'upload_permission': 'none'}),
            ('sysop_uploads', self.normal, {'upload_permission': 'sysop'}),
            ('unknown_permission', self.normal, {'upload_permission': 'unknown'}),
            ('restricted_account', restricted, {'min_access_level': 10}),
            ('inactive_for_sysop', self.sysop, {'is_active': False}),
            ('disabled_for_sysop', self.sysop, {'upload_permission': 'none'}),
        )
        for label, client, changes in cases:
            with self.subTest(case=label, route=route):
                area = db.session.get(FileArea, self.area_id)
                area.is_active = True
                area.is_sysop_only = False
                area.min_access_level = 0
                area.min_write_level = None
                area.upload_permission = 'users'
                for key, value in changes.items():
                    setattr(area, key, value)
                db.session.commit()
                response = self._post_upload(route, client=client,
                                            token=self._csrf(client, '/auth/login'))
                self.assertNotEqual(response.status_code, 429,
                                    'Authorization must be exercised, not hidden by rate limiting')
                self._assert_nothing_written()
        self.scan_mock.assert_not_called()
        self.hatch_mock.assert_not_called()

    def test_gallery_area_authorization_precedes_storage(self):
        self._area_authorization_matrix('gallery')

    def test_area_upload_authorization_precedes_storage(self):
        self._area_authorization_matrix('area')

    def test_smart_upload_authorization_precedes_storage(self):
        self._area_authorization_matrix('smart')

    def _revoked_account(self, flag, value):
        from anetbbs.models import db, User
        for route in ('gallery', 'area', 'smart'):
            with self.subTest(flag=flag, route=route):
                user = db.session.get(User, self.users['lab_normal'])
                user.is_active, user.is_locked, user.is_verified = True, False, True
                db.session.commit()
                client = self._login('lab_normal')
                token = self._csrf(client)
                user = db.session.get(User, self.users['lab_normal'])
                setattr(user, flag, value)
                db.session.commit()
                response = self._post_upload(route, client=client, token=token)
                self.assertNotEqual(response.status_code, 429)
                self._assert_nothing_written()
        self.scan_mock.assert_not_called()

    def test_deactivated_account_cannot_use_existing_csrf_session(self):
        self._revoked_account('is_active', False)

    def test_locked_account_cannot_use_existing_csrf_session(self):
        self._revoked_account('is_locked', True)

    def test_unverified_account_cannot_use_existing_csrf_session(self):
        self._revoked_account('is_verified', False)

    def test_moderated_intake_is_private_on_every_read_path(self):
        from anetbbs.models import FileQueueEntry
        for route in ('gallery', 'area', 'smart'):
            name = route + '-private.txt'
            with self.subTest(route=route):
                self._post_upload(route, filename=name)
                entry = FileQueueEntry.query.filter_by(filename=name).one()
                self.assertEqual(entry.status, 'pending')
                self.assertEqual(entry.user_id, self.users['lab_normal'])
                self.assertTrue(Path(entry.quarantine_path).is_file())
                self._assert_not_public(name)
                self.assertEqual(self._request(self.normal, 'get',
                    f'/admin/file-queue/{entry.id}/download').status_code, 403)
                preview = self._request(self.sysop, 'get',
                    f'/admin/file-queue/{entry.id}/download')
                self.assertEqual(preview.status_code, 200)
                self.assertEqual(preview.data, b'Synthetic contribution')
                self.assertIn('attachment', preview.headers['Content-Disposition'])
                self.assertIn('no-store', preview.headers['Cache-Control'])
        self.assertEqual(FileQueueEntry.query.count(), 3)

    def test_approval_publishes_one_binary_one_record_and_retains_author(self):
        from anetbbs.models import db, EchomailNetwork, FileArea, FileQueueEntry, FileUpload
        network = EchomailNetwork(name='Synthetic no-network peer', network_type='binkp')
        db.session.add(network)
        db.session.commit()
        db.session.get(FileArea, self.area_id).network_id = network.id
        db.session.commit()
        for index, route in enumerate(('gallery', 'area', 'smart'), start=1):
            name = route + '-approved.txt'
            with self.subTest(route=route):
                self.hatch_mock.reset_mock()
                self._post_upload(route, filename=name)
                entry = FileQueueEntry.query.filter_by(filename=name).one()
                entry_id, private_path = entry.id, Path(entry.quarantine_path)
                self.hatch_mock.assert_not_called()
                self._review(entry_id, 'approve')
                entry = db.session.get(FileQueueEntry, entry_id)
                self.assertEqual(entry.status, 'approved')
                self.assertEqual(entry.user_id, self.users['lab_normal'])
                self.assertEqual(entry.reviewed_by_id, self.users['lab_sysop'])
                self.assertIsNotNone(entry.reviewed_at)
                record = db.session.get(FileUpload, entry.published_upload_id)
                self.assertEqual(record.uploader_id, self.users['lab_normal'])
                self.assertEqual(record.file_area_id, self.area_id)
                self.assertEqual(Path(record.file_path), self.storage / name)
                self.assertEqual(Path(record.file_path).read_bytes(), b'Synthetic contribution')
                self.assertFalse(private_path.exists())
                self.assertEqual(FileUpload.query.count(), index)
                self.hatch_mock.assert_called_once()
                for client in (self.anonymous, self.normal):
                    # Area browsing/download has always required login;
                    # the public gallery is the anonymous download route.
                    area_response = self._request(client, 'get',
                        f'/file-areas/{self.area_id}/{name}')
                    if client is self.anonymous:
                        self.assertEqual(area_response.status_code, 302)
                        self.assertIn('/auth/login', area_response.location)
                    else:
                        self.assertEqual(area_response.status_code, 200)
                        self.assertEqual(area_response.data, b'Synthetic contribution')
                    for url in (f'/files/download/{record.id}',):
                        response = self._request(client, 'get', url)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.data, b'Synthetic contribution')
                self._review(entry_id, 'approve')
                self.assertEqual(FileUpload.query.count(), index)
                self.hatch_mock.assert_called_once()

    def test_clean_unmoderated_and_sysop_uploads_remain_supported(self):
        from anetbbs.models import FileQueueEntry, FileUpload
        for queue, client, actor in ((False, self.normal, 'lab_normal'),
                                      (True, self.sysop, 'lab_sysop')):
            self.app.config['FILE_MOD_QUEUE_ENABLED'] = queue
            for route in ('gallery', 'area', 'smart'):
                name = f'{actor}-{route}.txt'
                with self.subTest(queue=queue, route=route):
                    self._post_upload(route, client=client, filename=name)
                    record = FileUpload.query.filter_by(original_filename=name).one()
                    self.assertEqual(record.uploader_id, self.users[actor])
                    self.assertEqual(record.file_area_id, self.area_id)
                    self.assertTrue(record.is_public)
                    self.assertEqual(Path(record.file_path).read_bytes(), b'Synthetic contribution')
                    self.assertEqual(FileQueueEntry.query.count(), 0)

    def test_top_level_gallery_is_moderated_and_downloadable_only_after_review(self):
        from anetbbs.models import db, FileQueueEntry, FileUpload
        self._post_upload(area_id=0, filename='top-level.txt')
        entry = FileQueueEntry.query.one()
        self.assertIsNone(entry.file_area_id)
        self.assertEqual(FileUpload.query.count(), 0)
        self._assert_not_public('top-level.txt')
        self._review(entry.id, 'approve')
        entry = db.session.get(FileQueueEntry, entry.id)
        record = db.session.get(FileUpload, entry.published_upload_id)
        self.assertIsNone(record.file_area_id)
        self.assertEqual(record.uploader_id, self.users['lab_normal'])
        self.assertEqual(self._request(self.anonymous, 'get',
                                      f'/files/download/{record.id}').status_code, 200)

    def test_review_requires_sysop_and_real_csrf(self):
        from anetbbs.models import db, FileQueueEntry, FileUpload
        self._post_upload('area')
        entry_id = FileQueueEntry.query.one().id
        for action in ('approve', 'reject', 'withdraw', 'delete'):
            with self.subTest(action=action):
                self.assertEqual(self._review(entry_id, action, client=self.normal).status_code, 403)
                self.assertEqual(self._review(entry_id, action, csrf=False).status_code, 400)
                self.assertEqual(db.session.get(FileQueueEntry, entry_id).status, 'pending')
                self.assertEqual(FileUpload.query.count(), 0)

    def test_rejection_deletes_only_private_material_and_records_reason(self):
        from anetbbs.models import db, FileQueueEntry, FileUpload
        for route in ('gallery', 'area', 'smart'):
            name = route + '-rejected.txt'
            with self.subTest(route=route):
                self._post_upload(route, filename=name)
                entry = FileQueueEntry.query.filter_by(filename=name).one()
                entry_id, path = entry.id, Path(entry.quarantine_path)
                self._review(entry_id, 'reject', reason='Synthetic review reason')
                entry = db.session.get(FileQueueEntry, entry_id)
                self.assertEqual(entry.status, 'rejected')
                self.assertEqual(entry.rejection_reason, 'Synthetic review reason')
                self.assertEqual(entry.user_id, self.users['lab_normal'])
                self.assertEqual(entry.reviewed_by_id, self.users['lab_sysop'])
                self.assertFalse(path.exists())
                self.assertEqual(FileUpload.query.count(), 0)
                self.assertEqual(self._all_upload_files(), [])
        self.assertEqual(self._private_files(), [])
        self.hatch_mock.assert_not_called()

    def _approval_recheck(self, case):
        from anetbbs.models import db, FileArea, FileQueueEntry, FileUpload, User
        name = case + '.txt'
        self._post_upload('area', filename=name)
        entry_id = FileQueueEntry.query.filter_by(filename=name).one().id
        area = db.session.get(FileArea, self.area_id)
        author = db.session.get(User, self.users['lab_normal'])
        if case == 'inactive_area': area.is_active = False
        elif case == 'disabled_uploads': area.upload_permission = 'none'
        elif case == 'higher_level': area.min_write_level = 200
        elif case == 'locked_author': author.is_locked = True
        elif case == 'unverified_author': author.is_verified = False
        elif case == 'global_uploads_off': self.app.config['FILE_UPLOADS_ENABLED'] = False
        db.session.commit()
        # A real session token is independent of the now-disabled upload form.
        token = self._csrf(self.sysop, '/admin/file-queue/')
        self._request(self.sysop, 'post',
                      f'/admin/file-queue/{entry_id}/approve',
                      data={'csrf_token': token})
        entry = db.session.get(FileQueueEntry, entry_id)
        self.assertEqual(entry.status, 'pending')
        self.assertTrue(Path(entry.quarantine_path).exists())
        self.assertFalse((self.storage / name).exists())
        self.assertEqual(FileUpload.query.count(), 0)
        self.hatch_mock.assert_not_called()

    def test_approval_denies_inactive_area(self):
        self._approval_recheck('inactive_area')

    def test_approval_denies_disabled_area_uploads(self):
        self._approval_recheck('disabled_uploads')

    def test_approval_rechecks_increased_write_level(self):
        self._approval_recheck('higher_level')

    def test_approval_rechecks_locked_author(self):
        self._approval_recheck('locked_author')

    def test_approval_rechecks_unverified_author(self):
        self._approval_recheck('unverified_author')

    def test_approval_denies_global_uploads_off(self):
        self._approval_recheck('global_uploads_off')

    def test_unclean_direct_intake_is_rejected_without_files_or_records(self):
        from anetbbs.features.virus_scan import ScanResult
        self.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        outcomes = (
            ScanResult(False, '', 'scanner not installed', False),
            ScanResult(False, '', 'scan timed out', True),
            ScanResult(False, '', 'clamscan returned 2', True),
            ScanResult(True, 'Synthetic.Signature', 'infected: Synthetic.Signature', True),
            RuntimeError('Synthetic scanner exception'),
        )
        for index, outcome in enumerate(outcomes):
            for route in ('gallery', 'area', 'smart'):
                with self.subTest(outcome=index, route=route):
                    self.scan_mock.side_effect = outcome if isinstance(outcome, Exception) else None
                    self.scan_mock.return_value = outcome
                    self._post_upload(route, filename=f'{route}-{index}.txt')
                    self._assert_nothing_written()
        self.hatch_mock.assert_not_called()

    def test_unchecked_approval_remains_private_until_successful_rescan(self):
        from anetbbs.features.virus_scan import ScanResult
        from anetbbs.models import db, FileQueueEntry, FileUpload
        self._post_upload('area', filename='needs-scan.txt')
        entry_id = FileQueueEntry.query.one().id
        outcomes = (
            ScanResult(False, '', 'scanner not installed', False),
            ScanResult(False, '', 'scan timed out', True),
            ScanResult(False, '', 'clamscan returned 2', True),
            RuntimeError('Synthetic scanner exception'),
        )
        for index, outcome in enumerate(outcomes):
            with self.subTest(outcome=index):
                self.scan_mock.side_effect = outcome if isinstance(outcome, Exception) else None
                self.scan_mock.return_value = outcome
                self._review(entry_id, 'approve')
                entry = db.session.get(FileQueueEntry, entry_id)
                self.assertEqual(entry.status, 'pending')
                self.assertTrue(Path(entry.quarantine_path).is_file())
                self._assert_not_public('needs-scan.txt')
        self.scan_mock.side_effect = None
        self.scan_mock.return_value = ScanResult(False, '', 'clean', True)
        self._review(entry_id, 'approve')
        self.assertEqual(db.session.get(FileQueueEntry, entry_id).status, 'approved')
        self.assertEqual(FileUpload.query.count(), 1)

    def test_collisions_and_rejected_files_preserve_existing_material(self):
        from anetbbs.features.virus_scan import ScanResult
        from anetbbs.models import db, FileQueueEntry, FileUpload
        trusted = self.storage / 'trusted.txt'
        trusted.write_bytes(b'Trusted published bytes')
        record = FileUpload(uploader_id=self.users['lab_sysop'], filename='trusted.txt',
                            original_filename='trusted.txt', file_path=str(trusted),
                            file_area_id=self.area_id, file_size=trusted.stat().st_size,
                            is_public=True)
        db.session.add(record)
        db.session.commit()
        original_id = record.id
        for queue in (False, True):
            self.app.config['FILE_MOD_QUEUE_ENABLED'] = queue
            for route in ('gallery', 'area', 'smart'):
                with self.subTest(queue=queue, route=route):
                    self.scan_mock.return_value = ScanResult(False, '', 'clean', True)
                    self._post_upload(route, filename='trusted.txt', content=b'Untrusted replacement')
                    for entry in FileQueueEntry.query.filter_by(status='pending').all():
                        self._review(entry.id, 'approve')
                        self.assertEqual(db.session.get(FileQueueEntry, entry.id).status, 'pending')
                        self._review(entry.id, 'reject', reason='Synthetic collision rejection')
                    self.assertEqual(trusted.read_bytes(), b'Trusted published bytes')
                    self.assertEqual(FileUpload.query.count(), 1)
                    self.assertEqual(db.session.get(FileUpload, original_id).file_path, str(trusted))
        self.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        self.scan_mock.return_value = ScanResult(True, 'Synthetic.Signature', 'infected', True)
        for route in ('gallery', 'area', 'smart'):
            with self.subTest(rejected=route):
                self._post_upload(route, filename='trusted.txt', content=b'Innocuous test bytes')
                self.assertEqual(trusted.read_bytes(), b'Trusted published bytes')
                self.assertEqual(FileUpload.query.count(), 1)
        self.assertEqual(self._private_files(), [])
        self.hatch_mock.assert_not_called()

    def test_size_and_archive_rejection_clean_all_temporaries(self):
        from types import SimpleNamespace
        for route in ('gallery', 'area', 'smart'):
            with self.subTest(oversize=route):
                self._post_upload(route, content=b'x' * 1025)
                self._assert_nothing_written()
        self.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        with patch('anetbbs.features.archive_meta.test_archive_integrity',
                   return_value=SimpleNamespace(ok=False, message='Synthetic corrupt archive')):
            for route in ('gallery', 'area', 'smart'):
                with self.subTest(archive=route):
                    self._post_upload(route, filename='broken.zip')
                    self._assert_nothing_written()

    def test_withdrawal_removes_both_download_paths_and_keeps_audit_history(self):
        from anetbbs.models import db, FileQueueEntry, FileUpload, HatchQueue
        self._post_upload('area', filename='withdrawn.txt')
        entry_id = FileQueueEntry.query.one().id
        self._review(entry_id, 'approve')
        record_id = db.session.get(FileQueueEntry, entry_id).published_upload_id
        original = db.session.get(FileUpload, record_id)
        pending = HatchQueue(file_area_id=self.area_id, peer_address='1200:999/1',
                             binary_path=original.file_path, filename=original.filename,
                             status='pending')
        sent = HatchQueue(file_area_id=self.area_id, peer_address='1200:999/2',
                          binary_path=original.file_path, filename=original.filename,
                          status='sent')
        other = HatchQueue(file_area_id=self.area_id, peer_address='1200:999/3',
                           binary_path=str(self.storage / 'other.txt'), filename='other.txt',
                           status='pending')
        db.session.add_all([pending, sent, other])
        db.session.commit()
        pending_id, sent_id, other_id = pending.id, sent.id, other.id
        self._review(entry_id, 'withdraw', reason='Synthetic withdrawal')
        entry = db.session.get(FileQueueEntry, entry_id)
        record = db.session.get(FileUpload, record_id)
        self.assertEqual(entry.status, 'withdrawn')
        self.assertEqual(entry.user_id, self.users['lab_normal'])
        self.assertEqual(entry.reviewed_by_id, self.users['lab_sysop'])
        self.assertFalse(record.is_public)
        self.assertEqual(record.uploader_id, self.users['lab_normal'])
        self.assertFalse((self.storage / 'withdrawn.txt').exists())
        for client in (self.anonymous, self.normal):
            for url in (f'/file-areas/{self.area_id}/withdrawn.txt',
                        f'/files/download/{record_id}'):
                self.assertNotEqual(self._request(client, 'get', url).status_code, 200)
        self.assertTrue(Path(record.file_path).is_file())
        self.assertEqual(Path(record.file_path).read_bytes(), b'Synthetic contribution')
        self.assertEqual(db.session.get(HatchQueue, pending_id).status, 'cancelled')
        self.assertEqual(db.session.get(HatchQueue, sent_id).status, 'sent')
        self.assertEqual(db.session.get(HatchQueue, other_id).status, 'pending')

    def test_disabled_uploads_reject_valid_csrf_without_writing(self):
        token = self._csrf(self.normal)
        self.app.config['FILE_UPLOADS_ENABLED'] = False
        for route in ('gallery', 'area', 'smart'):
            with self.subTest(route=route):
                response = self._post_upload(route, token=token)
                self.assertEqual(response.status_code, 404)
                self._assert_nothing_written()
        self.scan_mock.assert_not_called()

    def test_english_spanish_pages_and_user_description_are_preserved(self):
        from anetbbs.models import db, FileQueueEntry, FileUpload, User
        for language in ('en', 'es'):
            with self.subTest(language=language):
                user = db.session.get(User, self.users['lab_normal'])
                user.language = language
                db.session.commit()
                client = self._login('lab_normal')
                for route in ('/files/', '/files/upload', '/file-areas/smart-upload'):
                    response = self._request(client, 'get', route)
                    self.assertEqual(response.status_code, 200)
                    self.assertRegex(response.data.decode(), rf'<html[^>]+lang="{language}"')
                name = f'language-{language}.txt'
                description = 'Descripción propia: niño, café y proyecto — keep my text'
                self._post_upload('gallery', client=client, filename=name,
                                  extra={'description': description})
                entry = FileQueueEntry.query.filter_by(filename=name).one()
                self.assertEqual(entry.description, description)
                self._review(entry.id, 'approve')
                record = FileUpload.query.filter_by(original_filename=name).one()
                self.assertEqual(record.description, description)

    def test_unchecked_sysop_upload_cannot_bypass_scanning(self):
        from anetbbs.features.virus_scan import ScanResult
        self.scan_mock.return_value = ScanResult(False, '', 'scanner not installed', False)
        for route in ('gallery', 'area', 'smart', 'manage'):
            with self.subTest(route=route):
                self._post_upload(route, client=self.sysop)
                self._assert_nothing_written()
        self.hatch_mock.assert_not_called()

    def test_file_suspension_denies_all_upload_routes_before_storage(self):
        from anetbbs.models import db, UserAccessFlags
        token = self._csrf(self.normal)
        flags = UserAccessFlags(user_id=self.users['lab_normal'], no_files=True)
        db.session.add(flags)
        db.session.commit()
        for route in ('gallery', 'area', 'smart'):
            with self.subTest(route=route):
                self._post_upload(route, token=token)
                self._assert_nothing_written()
        self.scan_mock.assert_not_called()


if __name__ == '__main__':
    unittest.main()
