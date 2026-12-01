"""Missing authorization and localization acceptance across all web intakes.

Every request uses the synthetic signed-CSRF fixture. Scans are mocked
clean, peers are mocked, and all SQLite/filesystem state is disposable.
"""
from pathlib import Path
import unittest

from tests import test_gks_file_upload_moderation as fixtures


class GKSFilePolicyMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.GKSFileUploadModerationTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        fixtures.GKSFileUploadModerationTests.tearDownClass()

    def setUp(self):
        self.lab = fixtures.GKSFileUploadModerationTests(
            'test_csrf_is_required_for_every_upload_entry')
        self.lab.setUp()

    def tearDown(self):
        self.lab.tearDown()

    def test_area_password_is_required_before_any_storage_on_all_intakes(self):
        from anetbbs.models import db, FileArea
        area = db.session.get(FileArea, self.lab.area_id)
        area.password = 'Synthetic-area-passphrase'
        db.session.commit()
        token = self.lab._csrf(self.lab.normal, '/auth/login')
        for route in ('gallery', 'area', 'smart'):
            for password in ('', 'Synthetic-wrong-passphrase'):
                with self.subTest(route=route, password=('missing' if not password else 'wrong')):
                    response = self.lab._post_upload(route, token=token,
                        extra={'password': password})
                    self.assertEqual(response.status_code, 403)
                    self.lab._assert_nothing_written()
        self.lab.scan_mock.assert_not_called()
        self.lab.hatch_mock.assert_not_called()

    def test_valid_password_supports_moderated_intake_and_sysop_approval(self):
        from anetbbs.models import db, FileArea, FileQueueEntry, FileUpload
        area = db.session.get(FileArea, self.lab.area_id)
        area.password = 'Synthetic-area-passphrase'
        db.session.commit()
        for route in ('gallery', 'area', 'smart'):
            with self.subTest(route=route):
                name = f'password-valid-{route}.txt'
                response = self.lab._post_upload(route, filename=name,
                    token=self.lab._csrf(self.lab.normal, '/auth/login'),
                    extra={'password': 'Synthetic-area-passphrase'})
                self.assertEqual(response.status_code, 302)
                entry = FileQueueEntry.query.filter_by(filename=name).one()
                entry_id = entry.id
                self.assertEqual(entry.status, 'pending')
                self.assertTrue(Path(entry.quarantine_path).is_file())
                self.assertFalse((self.lab.storage / name).exists())
                self.assertEqual(FileUpload.query.filter_by(original_filename=name).count(), 0)
                response = self.lab._review(entry_id, 'approve')
                self.assertEqual(response.status_code, 302)
                entry = db.session.get(FileQueueEntry, entry_id)
                self.assertEqual(entry.status, 'approved')
                self.assertEqual(entry.user_id, self.lab.users['lab_normal'])
                self.assertEqual(entry.published_upload.uploader_id, self.lab.users['lab_normal'])
                self.assertEqual(Path(entry.published_upload.file_path).read_bytes(),
                                 b'Synthetic contribution')

    def test_sysop_can_upload_to_sysop_area_without_numeric_level_regression(self):
        from anetbbs.models import db, FileArea, FileQueueEntry, FileUpload, User
        area = db.session.get(FileArea, self.lab.area_id)
        area.is_sysop_only = True
        area.min_access_level = 255
        area.min_write_level = 255
        area.upload_permission = 'sysop'
        sysop = db.session.get(User, self.lab.users['lab_sysop'])
        sysop.access_level = 0
        db.session.commit()
        self.lab.app.config['FILE_UPLOAD_MIN_ACCESS_LEVEL'] = 255
        try:
            for route in ('gallery', 'area', 'smart'):
                with self.subTest(route=route):
                    name = f'sysop-authorized-{route}.txt'
                    response = self.lab._post_upload(route, client=self.lab.sysop, filename=name)
                    self.assertEqual(response.status_code, 302)
                    record = FileUpload.query.filter_by(original_filename=name).one()
                    self.assertEqual(record.uploader_id, self.lab.users['lab_sysop'])
                    self.assertTrue(record.is_public)
                    self.assertEqual(Path(record.file_path).read_bytes(), b'Synthetic contribution')
                    self.assertEqual(FileQueueEntry.query.count(), 0)
        finally:
            self.lab.app.config['FILE_UPLOAD_MIN_ACCESS_LEVEL'] = 10

    def test_approval_rechecks_additional_revoked_author_and_area_permissions(self):
        from anetbbs.models import db, FileArea, FileQueueEntry, FileUpload, User, UserAccessFlags
        cases = ('higher_read_level', 'sysop_only', 'sysop_uploads', 'unknown_permission',
                 'inactive_author', 'suspended_author', 'lower_author_level', 'missing_storage')
        flags = UserAccessFlags(user_id=self.lab.users['lab_normal'], no_files=False)
        db.session.add(flags)
        db.session.commit()
        for route in ('gallery', 'area', 'smart'):
            for case in cases:
                with self.subTest(route=route, revoked=case):
                    # These are independent policy cases, not a burst of
                    # uploads. Reset only disposable rate-limit state;
                    # the real limiter remains installed on every request.
                    from anetbbs.features import rate_limit
                    rate_limit._buckets.clear()
                    area = db.session.get(FileArea, self.lab.area_id)
                    area.min_access_level, area.min_write_level = 0, None
                    area.is_active, area.is_sysop_only = True, False
                    area.upload_permission, area.storage_path = 'users', str(self.lab.storage)
                    author = db.session.get(User, self.lab.users['lab_normal'])
                    author.is_active, author.access_level = True, 10
                    flags = db.session.get(UserAccessFlags, self.lab.users['lab_normal'])
                    flags.no_files = False
                    db.session.commit()
                    # Restoring a disabled user intentionally does not
                    # resurrect a revoked session; issue a new real login.
                    self.lab.normal = self.lab._login('lab_normal')
                    name = f'{route}-{case}.txt'
                    response = self.lab._post_upload(route, filename=name,
                        token=self.lab._csrf(self.lab.normal, '/auth/login'))
                    self.assertEqual(response.status_code, 302)
                    entry = FileQueueEntry.query.filter_by(filename=name).one()
                    entry_id, private = entry.id, Path(entry.quarantine_path)
                    # The HTTP request ended the old SQLAlchemy context.
                    # Change the current rows rather than detached copies.
                    area = db.session.get(FileArea, self.lab.area_id)
                    author = db.session.get(User, self.lab.users['lab_normal'])
                    flags = db.session.get(UserAccessFlags, self.lab.users['lab_normal'])
                    if case == 'higher_read_level': area.min_access_level = 200
                    elif case == 'sysop_only': area.is_sysop_only = True
                    elif case == 'sysop_uploads': area.upload_permission = 'sysop'
                    elif case == 'unknown_permission': area.upload_permission = 'unknown'
                    elif case == 'inactive_author': author.is_active = False
                    elif case == 'suspended_author': flags.no_files = True
                    elif case == 'lower_author_level': author.access_level = 0
                    elif case == 'missing_storage': area.storage_path = ''
                    db.session.commit()
                    response = self.lab._review(entry_id, 'approve')
                    self.assertEqual(response.status_code, 302)
                    entry = db.session.get(FileQueueEntry, entry_id)
                    self.assertEqual(entry.status, 'pending')
                    self.assertIsNone(entry.published_upload_id)
                    self.assertIsNone(entry.reviewed_by_id)
                    self.assertEqual(private.read_bytes(), b'Synthetic contribution')
                    self.assertFalse((self.lab.storage / name).exists())
                    self.assertEqual(FileUpload.query.count(), 0)
        self.lab.hatch_mock.assert_not_called()

    def test_reviewer_role_and_account_are_rechecked_after_session_was_issued(self):
        from anetbbs.models import db, FileQueueEntry, FileUpload, User
        for route in ('gallery', 'area', 'smart'):
            for flag, value in (('is_admin', False), ('is_active', False), ('is_locked', True)):
                with self.subTest(route=route, revoked=flag):
                    from anetbbs.features import rate_limit
                    rate_limit._buckets.clear()
                    sysop = db.session.get(User, self.lab.users['lab_sysop'])
                    sysop.is_admin, sysop.is_active, sysop.is_locked = True, True, False
                    db.session.commit()
                    client = self.lab._login('lab_sysop')
                    token = self.lab._csrf(client, '/admin/file-queue/')
                    name = f'{route}-reviewer-{flag}.txt'
                    self.lab._post_upload(route, filename=name)
                    entry = FileQueueEntry.query.filter_by(filename=name).one()
                    entry_id, private = entry.id, Path(entry.quarantine_path)
                    sysop = db.session.get(User, self.lab.users['lab_sysop'])
                    setattr(sysop, flag, value)
                    db.session.commit()
                    response = self.lab._request(client, 'post',
                        f'/admin/file-queue/{entry_id}/approve', data={'csrf_token': token})
                    self.assertIn(response.status_code, (302, 403))
                    entry = db.session.get(FileQueueEntry, entry_id)
                    self.assertEqual(entry.status, 'pending')
                    self.assertIsNone(entry.published_upload_id)
                    self.assertIsNone(entry.reviewed_by_id)
                    self.assertEqual(private.read_bytes(), b'Synthetic contribution')
                    self.assertEqual(FileUpload.query.count(), 0)
        self.lab.scan_mock.assert_not_called()
        self.lab.hatch_mock.assert_not_called()

    def test_spanish_sysop_override_survives_seeding_and_all_intake_messages(self):
        from anetbbs.features.i18n import seed_default_translations
        from anetbbs.models import db, MenuTranslation, User
        override = 'Aportación {filename}: revisión privada configurada por el SysOp.'
        row = MenuTranslation(lang='es', key='transfer.notice.pending', text=override)
        db.session.add(row)
        db.session.commit()
        override_id = row.id
        seed_default_translations()
        seed_default_translations()
        self.assertEqual(db.session.get(MenuTranslation, override_id).text, override)
        for language in ('es', 'en'):
            author = db.session.get(User, self.lab.users['lab_normal'])
            author.language = language
            db.session.commit()
            for route in ('gallery', 'area', 'smart'):
                with self.subTest(language=language, route=route):
                    name = f'override-{language}-{route}.txt'
                    response = self.lab._post_upload(route, filename=name)
                    self.assertEqual(response.status_code, 302)
                    page = self.lab._request(self.lab.normal, 'get', response.location)
                    self.assertEqual(page.status_code, 200)
                    body = page.get_data(as_text=True)
                    self.assertRegex(body, rf'<html[^>]+lang="{language}"')
                    if language == 'es':
                        self.assertIn(override.format(filename=name), body)
                    else:
                        self.assertNotIn('revisión privada configurada', body)
                        self.assertIn('pending sysop approval', body)
                    self.assertEqual(db.session.get(MenuTranslation, override_id).text, override)
