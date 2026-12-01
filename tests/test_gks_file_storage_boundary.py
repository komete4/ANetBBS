"""Synthetic storage-device and thumbnail-boundary acceptance.

These tests use private temporary SQLite/files and mocked scanner results.
Only the device number or symlink predicate is fault-injected; publication,
moderation, database decisions and thumbnail invalidation remain real.
"""
import io
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from werkzeug.datastructures import FileStorage

from tests import test_gks_file_terminal_controls as fixtures
from anetbbs.features import file_ingest as policy
from anetbbs.features.virus_scan import ScanResult
from anetbbs.models import db, FileArea, FileQueueEntry, FileUpload


class FileStorageBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.lab = fixtures.TerminalFileControlsTests(methodName='runTest')
        self.lab.setUp()
        self.addCleanup(self.lab.tearDown)
        self.context = self.lab.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.scan = patch('anetbbs.features.virus_scan.scan_path',
                          return_value=ScanResult(False, '', 'clean', True))
        self.scan.start()
        self.addCleanup(self.scan.stop)
        self.area = db.session.get(FileArea, self.lab.area_id)

    def _submit(self, name='boundary.txt', body=b'SYNTHETIC', admin=False):
        return policy.submit_upload(FileStorage(stream=io.BytesIO(body), filename=name),
            {'id': self.lab.admin_id if admin else self.lab.uid}, self.area)

    def _thumbnail(self, name='boundary.txt'):
        directory = self.lab.area_path / '.thumbs'
        directory.mkdir(exist_ok=True)
        target = directory / (name + '.png')
        target.write_bytes(b'SYNTHETIC OLD THUMBNAIL')
        return target

    def _different_device(self):
        original = os.stat
        target = os.path.normcase(os.path.abspath(self.lab.area_path))

        def stat(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if not isinstance(path, int) and os.path.normcase(os.path.abspath(path)) == target:
                values = list(result)
                values[2] += 1
                return os.stat_result(values)
            return result

        return patch('anetbbs.features.file_ingest.os.stat', side_effect=stat)

    def test_direct_publication_rejects_different_device_before_materializing(self):
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        thumbnail = self._thumbnail()
        with self._different_device(), self.assertRaises(policy.UploadError) as caught:
            self._submit()
        self.assertEqual(caught.exception.key, 'files.intake.private_storage')
        self.assertEqual(FileUpload.query.count(), 0)
        self.assertEqual(FileQueueEntry.query.count(), 0)
        self.assertFalse((self.lab.area_path / 'boundary.txt').exists())
        self.assertTrue(thumbnail.is_file())
        self.assertEqual((self.lab.area_path / 'trusted.txt').read_bytes(), b'TRUSTED')
        self.assertFalse(any(path.name.startswith('.intake-')
                             for path in (self.lab.root / 'data' / 'file-queue').iterdir()))

    def test_approval_on_different_device_retains_retryable_private_payload(self):
        entry = self._submit().entry
        entry_id, private = entry.id, Path(entry.quarantine_path)
        thumbnail = self._thumbnail()
        with self._different_device(), self.assertRaises(policy.UploadError) as caught:
            policy.approve_entry(entry, {'id': self.lab.admin_id})
        self.assertEqual(caught.exception.key, 'files.intake.private_storage')
        db.session.rollback()
        entry = db.session.get(FileQueueEntry, entry_id)
        self.assertEqual(entry.status, 'pending')
        self.assertIsNone(entry.published_upload_id)
        self.assertEqual(private.read_bytes(), b'SYNTHETIC')
        self.assertTrue(thumbnail.is_file())
        self.assertEqual(FileUpload.query.count(), 0)
        self.assertFalse((self.lab.area_path / 'boundary.txt').exists())

    def test_withdrawal_on_different_device_preserves_publication_and_thumbnail(self):
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        record = self._submit().upload
        record_id, source = record.id, Path(record.file_path)
        thumbnail = self._thumbnail()
        with self._different_device(), self.assertRaises(policy.UploadError) as caught:
            policy.withdraw_upload(record, {'id': self.lab.admin_id})
        self.assertEqual(caught.exception.key, 'files.intake.private_storage')
        db.session.rollback()
        record = db.session.get(FileUpload, record_id)
        self.assertTrue(record.is_public)
        self.assertEqual(record.file_path, str(source))
        self.assertEqual(source.read_bytes(), b'SYNTHETIC')
        self.assertTrue(thumbnail.is_file())
        self.assertFalse(any(path.name.startswith('.withdrawn-')
                             for path in (self.lab.root / 'data' / 'file-queue').iterdir()))

    def test_new_publication_invalidates_stale_thumbnail(self):
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        thumbnail = self._thumbnail()
        record = self._submit().upload
        self.assertTrue(record.is_public)
        self.assertEqual(Path(record.file_path).read_bytes(), b'SYNTHETIC')
        self.assertFalse(thumbnail.exists())

    def test_sysop_replacement_invalidates_previous_thumbnail_and_retains_original(self):
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        old = self._submit().upload
        old_id = old.id
        thumbnail = self._thumbnail()
        current = self._submit(body=b'SYNTHETIC REPLACEMENT', admin=True).upload
        db.session.refresh(old)
        self.assertNotEqual(old_id, current.id)
        self.assertFalse(thumbnail.exists())
        self.assertFalse(old.is_public)
        self.assertEqual(Path(old.file_path).read_bytes(), b'SYNTHETIC')
        self.assertEqual(Path(current.file_path).read_bytes(), b'SYNTHETIC REPLACEMENT')

    def test_withdrawal_invalidates_thumbnail(self):
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        record = self._submit().upload
        thumbnail = self._thumbnail()
        policy.withdraw_upload(record, {'id': self.lab.admin_id})
        self.assertFalse(thumbnail.exists())
        self.assertFalse(record.is_public)
        self.assertEqual(Path(record.file_path).read_bytes(), b'SYNTHETIC')

    def test_normal_collision_keeps_existing_thumbnail_and_publication(self):
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        record = self._submit().upload
        thumbnail = self._thumbnail()
        with self.assertRaises(policy.UploadError) as caught:
            self._submit(body=b'REJECTED NORMAL COLLISION')
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(thumbnail.read_bytes(), b'SYNTHETIC OLD THUMBNAIL')
        self.assertEqual(Path(record.file_path).read_bytes(), b'SYNTHETIC')
        self.assertEqual(FileUpload.query.count(), 1)

    def test_symlinked_thumbnail_directory_is_rejected_before_replacement(self):
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        record = self._submit().upload
        thumbnail = self._thumbnail()
        original = os.path.islink
        target = str(thumbnail.parent)
        with patch('anetbbs.features.file_ingest.os.path.islink',
                   side_effect=lambda path: str(path) == target or original(path)):
            with self.assertRaises(policy.UploadError) as caught:
                self._submit(body=b'REJECTED SYMLINK REPLACEMENT', admin=True)
        self.assertEqual(caught.exception.key, 'files.intake.invalid_private_path')
        db.session.rollback()
        self.assertTrue(db.session.get(FileUpload, record.id).is_public)
        self.assertEqual(Path(record.file_path).read_bytes(), b'SYNTHETIC')
        self.assertEqual(thumbnail.read_bytes(), b'SYNTHETIC OLD THUMBNAIL')
        self.assertEqual(FileUpload.query.count(), 1)

    def test_thumbnail_resolving_outside_cache_is_rejected_without_unlinking_target(self):
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        record = self._submit().upload
        thumbnail = self._thumbnail()
        outside = self.lab.root / 'unrelated-private.txt'
        outside.write_bytes(b'UNRELATED PRIVATE CONTENT')
        original = os.path.realpath

        def resolved(path, *args, **kwargs):
            # Inject the resolution of a symlink leaf without requiring
            # Windows symlink-creation privileges for this synthetic case.
            return str(outside) if str(path) == str(thumbnail) else original(path, *args, **kwargs)

        with patch('anetbbs.features.file_ingest.os.path.realpath', side_effect=resolved):
            with self.assertRaises(policy.UploadError) as caught:
                self._submit(body=b'REJECTED EXTERNAL THUMBNAIL', admin=True)
        self.assertEqual(caught.exception.key, 'files.intake.invalid_private_path')
        db.session.rollback()
        self.assertTrue(db.session.get(FileUpload, record.id).is_public)
        self.assertEqual(Path(record.file_path).read_bytes(), b'SYNTHETIC')
        self.assertEqual(outside.read_bytes(), b'UNRELATED PRIVATE CONTENT')
        self.assertEqual(thumbnail.read_bytes(), b'SYNTHETIC OLD THUMBNAIL')

    def test_thumbnail_unlink_error_does_not_remove_published_file(self):
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        record = self._submit().upload
        thumbnail = self._thumbnail()
        original = os.unlink

        def unlink(path, *args, **kwargs):
            if str(path) == str(thumbnail):
                raise PermissionError('Synthetic thumbnail cleanup denial')
            return original(path, *args, **kwargs)

        with patch('anetbbs.features.file_ingest.os.unlink', side_effect=unlink):
            with self.assertRaisesRegex(PermissionError, 'Synthetic thumbnail'):
                policy.withdraw_upload(record, {'id': self.lab.admin_id})
        db.session.rollback()
        self.assertTrue(db.session.get(FileUpload, record.id).is_public)
        self.assertEqual(Path(record.file_path).read_bytes(), b'SYNTHETIC')
        self.assertEqual(thumbnail.read_bytes(), b'SYNTHETIC OLD THUMBNAIL')


if __name__ == '__main__':
    unittest.main()
