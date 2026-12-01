"""Synthetic terminal ingress and FREQ visibility acceptance for GKS Hito 1.

No live accounts, directories, networks or production SQLite are used.
The terminal adapter calls the same real ingestion policy as the web.
"""
import asyncio
import os
import re
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from flask import Flask

from anetbbs.models import db, FileArea, FileQueueEntry, FileUpload, HatchQueue, User, UserAccessFlags
from anetbbs.features.bbs_ui import BBSMenuUI
from anetbbs.features.virus_scan import ScanResult


class FakeSession:
    def __init__(self, user_id, answers=('Z', '', ''), language='en'):
        self.user = {'id': user_id, 'language': language}
        self.answers = iter(answers)
        self.written = []

    async def read_line(self, prompt=''):
        return next(self.answers, '')

    async def write(self, text):
        self.written.append(text)


class TerminalFileControlsTests(unittest.TestCase):
    def setUp(self):
        self.private = tempfile.TemporaryDirectory(prefix='gks-terminal-files-')
        self.root = Path(self.private.name)
        self.app = Flask(__name__)
        self.app.config.update(
            TESTING=True, SECRET_KEY='synthetic-only',
            SQLALCHEMY_DATABASE_URI='sqlite:///' + str(self.root / 'test.sqlite3'),
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            DATA_DIR=str(self.root / 'data'), UPLOADS_DIR=str(self.root / 'uploads'),
            FILE_UPLOADS_ENABLED=True, FILE_MOD_QUEUE_ENABLED=True,
            FILE_SCAN_REQUIRE_CLEAN=True, REGISTRATION_REQUIRE_VERIFIED_EMAIL=True,
            UPLOAD_MAX_SIZE=64,
        )
        db.init_app(self.app)
        self.area_path = self.root / 'published'
        self.area_path.mkdir()
        (self.area_path / 'trusted.txt').write_bytes(b'TRUSTED')
        with self.app.app_context():
            db.create_all()
            user = User(username='normal', email='normal@example.test', is_active=True,
                        is_verified=True, access_level=10, password_hash='synthetic')
            admin = User(username='reviewer', email='reviewer@example.test', is_active=True,
                         is_verified=True, is_admin=True, access_level=255,
                         password_hash='synthetic')
            area = FileArea(tag='LAB', name='Synthetic laboratory', is_active=True,
                            storage_path=str(self.area_path), upload_permission='users',
                            min_access_level=0, min_write_level=10)
            db.session.add_all([user, admin, area]); db.session.commit()
            self.uid, self.admin_id, self.area_id = user.id, admin.id, area.id
        self.session = FakeSession(self.uid)
        self.ui = object.__new__(BBSMenuUI)
        self.ui.session = self.session

    def tearDown(self):
        with self.app.app_context():
            db.session.remove(); db.engine.dispose()
        self.private.cleanup()

    def received(self, name='contribution.txt', body=b'SYNTHETIC'):
        directory = self.root / 'receive'
        directory.mkdir(exist_ok=True)
        target = directory / 'payload'
        target.write_bytes(body)
        return [(name, str(target))]

    def run_upload(self, receiver, area_id='default'):
        async def fake_receive(session, protocol):
            return receiver()
        with mock.patch('anetbbs.features.bbs_ui._app', return_value=self.app), \
             mock.patch('anetbbs.features.xfer.recv_file', side_effect=fake_receive) as received, \
             mock.patch('anetbbs.features.bbs_ui.asyncio.sleep', new_callable=mock.AsyncMock):
            asyncio.run(self.ui._upload_terminal_file(
                self.area_id if area_id == 'default' else area_id,
                str(self.root / 'caller-directory-must-not-be-used'), ['zmodem'],
                storage_path=str(self.root / 'caller-area-must-not-be-used')))
        return received

    def assert_unpublished(self):
        with self.app.app_context():
            self.assertEqual(FileUpload.query.count(), 0)
        self.assertEqual((self.area_path / 'trusted.txt').read_bytes(), b'TRUSTED')
        self.assertEqual(sorted(p.name for p in self.area_path.iterdir()), ['trusted.txt'])

    def test_account_suspension_denied_before_receive(self):
        with self.app.app_context():
            db.session.add(UserAccessFlags(user_id=self.uid, no_files=True)); db.session.commit()
        receive = self.run_upload(lambda: self.received())
        receive.assert_not_called(); self.assert_unpublished()
        self.assertFalse((self.root / 'receive').exists())

    def test_area_gates_denied_before_receive(self):
        for field, value in (('is_active', False), ('min_write_level', 100),
                             ('is_sysop_only', True), ('upload_permission', 'none'),
                             ('upload_permission', 'sysop')):
            with self.subTest(field=field, value=value):
                with self.app.app_context():
                    area = db.session.get(FileArea, self.area_id)
                    original = getattr(area, field); setattr(area, field, value); db.session.commit()
                receive = self.run_upload(lambda: self.received())
                receive.assert_not_called(); self.assert_unpublished()
                with self.app.app_context():
                    setattr(db.session.get(FileArea, self.area_id), field, original); db.session.commit()

    def test_missing_area_denied_before_receive(self):
        receive = self.run_upload(lambda: self.received(), area_id=99999)
        receive.assert_not_called(); self.assert_unpublished()

    def test_area_password_is_checked_before_receive(self):
        with self.app.app_context():
            db.session.get(FileArea, self.area_id).password = 'synthetic-password'
            db.session.commit()
        self.session.answers = iter(('wrong-password',))
        receive = self.run_upload(lambda: self.received())
        receive.assert_not_called(); self.assert_unpublished()
        self.session.answers = iter(('synthetic-password', 'Z', '', ''))
        self.run_upload(lambda: self.received()).assert_called_once()
        with self.app.app_context():
            self.assertEqual(FileQueueEntry.query.one().status, 'pending')

    def test_account_lock_or_deactivation_denied_before_receive(self):
        for field, value in (('is_locked', True), ('is_active', False), ('is_verified', False)):
            with self.subTest(field=field):
                with self.app.app_context():
                    user = db.session.get(User, self.uid)
                    original = getattr(user, field); setattr(user, field, value); db.session.commit()
                receive = self.run_upload(lambda: self.received())
                receive.assert_not_called(); self.assert_unpublished()
                with self.app.app_context():
                    setattr(db.session.get(User, self.uid), field, original); db.session.commit()

    def test_permission_revocation_during_receive_blocks_ingestion_and_cleans_source(self):
        def receiver():
            received = self.received()
            with self.app.app_context():
                db.session.add(UserAccessFlags(user_id=self.uid, no_files=True)); db.session.commit()
            return received
        self.run_upload(receiver).assert_called_once()
        self.assert_unpublished()
        self.assertFalse((self.root / 'receive').exists())
        with self.app.app_context():self.assertEqual(FileQueueEntry.query.count(), 0)

    def test_moderated_receive_remains_private_and_keeps_author(self):
        self.run_upload(lambda: self.received()).assert_called_once()
        self.assert_unpublished()
        with self.app.app_context():
            entry = FileQueueEntry.query.one()
            self.assertEqual((entry.user_id, entry.file_area_id, entry.status),
                             (self.uid, self.area_id, 'pending'))
            self.assertEqual(Path(entry.quarantine_path).read_bytes(), b'SYNTHETIC')
            self.assertEqual(Path(entry.quarantine_path).parent,
                             self.root / 'data' / 'file-queue')
        self.assertFalse((self.root / 'receive').exists())
        self.assertIn('pending sysop approval', ''.join(self.session.written))

    def test_disconnected_batch_cleans_remaining_receive_sources_only(self):
        def receiver():
            directory = self.root / 'receive'; directory.mkdir()
            received = []
            for name in ('first.txt', 'second.txt'):
                target = directory / name; target.write_bytes(name.encode())
                received.append((name, str(target)))
            return received
        original_write = self.session.write
        async def disconnect_on_pending(text):
            if 'pending sysop approval' in text:
                raise asyncio.CancelledError()
            await original_write(text)
        self.session.write = disconnect_on_pending
        with self.assertRaises(asyncio.CancelledError):
            self.run_upload(receiver)
        self.assertFalse((self.root / 'receive').exists())
        self.assert_unpublished()
        with self.app.app_context():
            entry = FileQueueEntry.query.one()
            self.assertEqual(Path(entry.quarantine_path).read_bytes(), b'first.txt')

    def test_oversized_receive_is_rejected_and_source_is_cleaned(self):
        self.run_upload(lambda: self.received(body=b'x' * 65))
        self.assert_unpublished()
        self.assertFalse((self.root / 'receive').exists())
        with self.app.app_context():self.assertEqual(FileQueueEntry.query.count(), 0)

    def test_unmoderated_collision_preserves_trusted_file(self):
        self.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        clean = ScanResult(False, '', 'clean', True)
        with mock.patch('anetbbs.features.virus_scan.scan_path', return_value=clean):
            self.run_upload(lambda: self.received(name='trusted.txt'))
        self.assert_unpublished()
        self.assertFalse((self.root / 'receive').exists())
        private = self.root / 'data' / 'file-queue'
        material = []
        for item in private.iterdir() if private.exists() else []:
            if re.fullmatch(r'\.(?:publish-[0-9a-f]{64}|review-[1-9][0-9]*)\.lock', item.name):
                self.assertIn(item.read_bytes(), (b'', b'\0'))
            else:
                material.append(item)
        self.assertEqual(material, [])

    def test_unchecked_scan_cannot_publish_top_level(self):
        self.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        unchecked = ScanResult(False, '', 'scanner not installed', False)
        with mock.patch('anetbbs.features.virus_scan.scan_path', return_value=unchecked):
            self.run_upload(lambda: self.received(), area_id=None)
        self.assert_unpublished()
        self.assertFalse((self.root / 'receive').exists())

    def test_top_level_clean_upload_uses_configured_store_and_safe_name(self):
        self.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        clean = ScanResult(False, '', 'clean', True)
        with mock.patch('anetbbs.features.virus_scan.scan_path', return_value=clean):
            self.run_upload(lambda: self.received(name='note\x1b[2J.txt'), area_id=None)
        with self.app.app_context():
            row = FileUpload.query.one()
            self.assertEqual(row.uploader_id, self.uid)
            self.assertTrue(row.is_public)
            self.assertEqual(Path(row.file_path).parent, self.root / 'uploads')
            self.assertNotIn('\x1b', row.original_filename)
        self.assertNotIn('\x1b', ''.join(self.session.written))
        self.assertFalse((self.root / 'receive').exists())

    def test_freq_does_not_distribute_private_upload_records(self):
        from anetbbs.echomail.freq import process_inbound_req
        payload = self.root / 'withheld.txt'; payload.write_bytes(b'PRIVATE')
        with self.app.app_context():
            area = db.session.get(FileArea, self.area_id); area.freq_enabled = True
            record = FileUpload(uploader_id=self.uid, filename='withheld.txt',
                                original_filename='withheld.txt', file_path=str(payload),
                                file_size=7, file_area_id=self.area_id, is_public=False)
            public = FileUpload(uploader_id=self.uid, filename='trusted.txt',
                                original_filename='trusted.txt',
                                file_path=str(self.area_path / 'trusted.txt'),
                                file_size=7, file_area_id=self.area_id, is_public=True)
            db.session.add_all([record, public]); db.session.commit()
            self.assertEqual(len(process_inbound_req('*', '1:999/1')), 1)
            self.assertEqual(HatchQueue.query.one().filename, 'trusted.txt')
            self.assertEqual(payload.read_bytes(), b'PRIVATE')

    def test_terminal_approval_uses_shared_policy_and_keeps_original_author(self):
        from anetbbs.features.bbs_ui import _sysop_file_queue
        self.run_upload(lambda: self.received(), area_id=None)
        with self.app.app_context():entry_id = FileQueueEntry.query.one().id
        self.ui.session = FakeSession(self.admin_id, answers=('',))
        async def record_list(*args, actions, **kwargs):
            await actions['A'](self.ui, (entry_id,))
        self.ui._sysop_record_list = record_list
        clean = ScanResult(False, '', 'clean', True)
        with mock.patch('anetbbs.features.bbs_ui._app', return_value=self.app), \
             mock.patch('anetbbs.features.virus_scan.scan_path', return_value=clean):
            asyncio.run(_sysop_file_queue(self.ui))
        with self.app.app_context():
            entry = db.session.get(FileQueueEntry, entry_id)
            record = FileUpload.query.one()
            self.assertEqual((entry.status, entry.reviewed_by_id), ('approved', self.admin_id))
            self.assertEqual(record.uploader_id, self.uid)
            self.assertEqual(Path(record.file_path).read_bytes(), b'SYNTHETIC')

    def test_terminal_rejection_uses_shared_policy_and_cleans_only_quarantine(self):
        from anetbbs.features.bbs_ui import _sysop_file_queue
        self.run_upload(lambda: self.received())
        with self.app.app_context():
            entry = FileQueueEntry.query.one(); entry_id = entry.id
            quarantine = Path(entry.quarantine_path)
        self.ui.session = FakeSession(self.admin_id, answers=('synthetic rejection',))
        async def record_list(*args, actions, **kwargs):
            await actions['X'](self.ui, (entry_id,))
        self.ui._sysop_record_list = record_list
        with mock.patch('anetbbs.features.bbs_ui._app', return_value=self.app):
            asyncio.run(_sysop_file_queue(self.ui))
        self.assertFalse(quarantine.exists()); self.assert_unpublished()
        with self.app.app_context():
            entry = db.session.get(FileQueueEntry, entry_id)
            self.assertEqual((entry.status, entry.reviewed_by_id, entry.rejection_reason),
                             ('rejected', self.admin_id, 'synthetic rejection'))


if __name__ == '__main__':
    unittest.main()
