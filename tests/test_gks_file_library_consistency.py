"""Synthetic publication history and transaction-failure acceptance.

Use the real signed-CSRF HTTP fixture, clean mocked scans and temporary
SQLite/filesystem state. No real scanner, peer, network or service is used.
"""
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from tests import test_gks_file_upload_moderation as fixtures


class GKSFileLibraryConsistencyTests(unittest.TestCase):
    OLD = b'Synthetic trusted original; attributed to the normal contributor.'
    NEW = b'Synthetic replacement; attributed to the reviewing SysOp.'

    @classmethod
    def setUpClass(cls):
        fixtures.GKSFileUploadModerationTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        fixtures.GKSFileUploadModerationTests.tearDownClass()

    def setUp(self):
        # Compose rather than inherit so the original thirty acceptance
        # methods are not silently collected again in this module.
        self.lab = fixtures.GKSFileUploadModerationTests(
            'test_csrf_is_required_for_every_upload_entry')
        self.lab.setUp()

    def tearDown(self):
        self.lab.tearDown()

    def _approved(self, name):
        from anetbbs.models import FileQueueEntry
        response = self.lab._post_upload('area', filename=name, content=self.OLD,
            extra={'description': 'Original contributor description'})
        self.assertEqual(response.status_code, 302)
        entry = FileQueueEntry.query.filter_by(filename=name).one()
        entry_id = entry.id
        response = self.lab._review(entry_id, 'approve')
        self.assertEqual(response.status_code, 302)
        entry = FileQueueEntry.query.filter_by(id=entry_id).one()
        self.assertEqual(entry.status, 'approved')
        return entry.id, entry.published_upload_id

    def _distribution(self, upload_id):
        from anetbbs.models import db, FileUpload, HatchQueue, SharedFileLink
        record = db.session.get(FileUpload, upload_id)
        rows = [HatchQueue(file_area_id=self.lab.area_id,
                          peer_address=f'1200:999/{index + 1}',
                          binary_path=record.file_path, filename=record.filename,
                          status=status)
                for index, status in enumerate(('pending', 'failed', 'sent'))]
        link = SharedFileLink(token=f'{upload_id:032x}',
                              created_by_id=self.lab.users['lab_normal'],
                              file_area_id=self.lab.area_id,
                              filename=record.filename, is_revoked=False)
        db.session.add_all(rows + [link])
        db.session.commit()
        return [row.id for row in rows], link.id

    def _assert_original(self, entry_id, upload_id, name):
        from anetbbs.models import db, FileUpload, FileQueueEntry
        record = db.session.get(FileUpload, upload_id)
        entry = db.session.get(FileQueueEntry, entry_id)
        self.assertTrue(record.is_public)
        self.assertEqual(record.uploader_id, self.lab.users['lab_normal'])
        self.assertEqual(record.file_path, str(self.lab.storage / name))
        self.assertEqual(record.description, 'Original contributor description')
        self.assertEqual(record.content_hash, hashlib.sha256(self.OLD).hexdigest())
        self.assertEqual(Path(record.file_path).read_bytes(), self.OLD)
        self.assertEqual(entry.status, 'approved')
        self.assertEqual(entry.user_id, self.lab.users['lab_normal'])
        self.assertEqual(entry.published_upload_id, upload_id)

    def test_clean_sysop_replacement_retains_private_original_and_authorship(self):
        from anetbbs.models import db, FileQueueEntry, FileUpload, HatchQueue, SharedFileLink
        for route in ('gallery', 'area', 'smart', 'manage'):
            with self.subTest(route=route):
                name = f'replace-{route}.txt'
                entry_id, old_id = self._approved(name)
                hatch_ids, link_id = self._distribution(old_id)
                response = self.lab._post_upload(route, client=self.lab.sysop,
                    filename=name, content=self.NEW,
                    extra={'description': 'Replacement SysOp description'})
                self.assertEqual(response.status_code, 302)
                old = db.session.get(FileUpload, old_id)
                self.assertFalse(old.is_public)
                self.assertEqual(old.uploader_id, self.lab.users['lab_normal'])
                self.assertEqual(old.description, 'Original contributor description')
                self.assertEqual(old.content_hash, hashlib.sha256(self.OLD).hexdigest())
                self.assertTrue(Path(old.file_path).is_relative_to(
                    self.lab.case / 'data' / 'file-queue'))
                self.assertEqual(Path(old.file_path).read_bytes(), self.OLD)
                reviewed = db.session.get(FileQueueEntry, entry_id)
                self.assertEqual(reviewed.status, 'withdrawn')
                self.assertEqual(reviewed.user_id, self.lab.users['lab_normal'])
                self.assertEqual(reviewed.reviewed_by_id, self.lab.users['lab_sysop'])
                self.assertEqual(reviewed.published_upload_id, old_id)
                new = FileUpload.query.filter_by(original_filename=name, is_public=True).one()
                self.assertNotEqual(new.id, old_id)
                self.assertEqual(new.uploader_id, self.lab.users['lab_sysop'])
                self.assertEqual(new.file_path, str(self.lab.storage / name))
                self.assertEqual(new.description, 'Replacement SysOp description')
                self.assertEqual(new.content_hash, hashlib.sha256(self.NEW).hexdigest())
                self.assertEqual(Path(new.file_path).read_bytes(), self.NEW)
                self.assertEqual([db.session.get(HatchQueue, item).status for item in hatch_ids],
                                 ['cancelled', 'cancelled', 'sent'])
                self.assertTrue(db.session.get(SharedFileLink, link_id).is_revoked)
                for client in (self.lab.anonymous, self.lab.normal, self.lab.sysop):
                    response = self.lab._request(client, 'get', f'/files/download/{old_id}')
                    self.assertEqual(response.status_code, 404)
                    response.close()
                    response = self.lab._request(client, 'get', f'/files/download/{new.id}')
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data, self.NEW)
                    response.close()
                self.assertEqual(len([item for item in self.lab.storage.iterdir()
                                      if item.name.startswith('.upload-')]), 0)

    def test_replacement_commit_failure_restores_binary_metadata_and_distribution(self):
        from anetbbs.models import db, FileQueueEntry, FileUpload, HatchQueue, SharedFileLink
        for route in ('area', 'manage'):
            with self.subTest(route=route):
                name = f'rollback-{route}.txt'
                entry_id, old_id = self._approved(name)
                hatch_ids, link_id = self._distribution(old_id)
                count = FileUpload.query.count()
                token = self.lab._csrf(self.lab.sysop)
                reached_commit = []

                def fail_after_publication():
                    # The injected failure must occur at the actual
                    # publication boundary, after the replacement exists.
                    self.assertEqual((self.lab.storage / name).read_bytes(), self.NEW)
                    self.assertEqual(FileUpload.query.count(), count + 1)
                    self.assertFalse(db.session.get(FileUpload, old_id).is_public)
                    reached_commit.append(True)
                    raise RuntimeError('Synthetic publication commit failure')

                with patch.object(db.session, 'commit', side_effect=fail_after_publication):
                    with self.assertRaisesRegex(RuntimeError, 'Synthetic publication commit failure'):
                        self.lab._post_upload(route, client=self.lab.sysop,
                            filename=name, content=self.NEW, token=token)
                self.assertEqual(reached_commit, [True])
                self._assert_original(entry_id, old_id, name)
                self.assertEqual(FileUpload.query.count(), count)
                self.assertEqual(db.session.get(FileQueueEntry, entry_id).reviewed_by_id,
                                 self.lab.users['lab_sysop'])
                self.assertEqual([db.session.get(HatchQueue, item).status for item in hatch_ids],
                                 ['pending', 'failed', 'sent'])
                self.assertFalse(db.session.get(SharedFileLink, link_id).is_revoked)
                self.assertEqual(self.lab._private_files(), [])
                self.assertFalse(any(item.name.startswith('.upload-')
                                     for item in self.lab.storage.iterdir()))

    def test_normal_clean_collisions_leave_original_bytes_and_history_intact(self):
        from anetbbs.models import FileUpload, FileQueueEntry
        entry_id, old_id = self._approved('normal-collision.txt')
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        self.lab.hatch_mock.reset_mock()
        for route in ('gallery', 'area', 'smart'):
            with self.subTest(route=route):
                response = self.lab._post_upload(route, filename='normal-collision.txt',
                                                content=self.NEW)
                self.assertEqual(response.status_code, 302)
                self._assert_original(entry_id, old_id, 'normal-collision.txt')
                self.assertEqual(FileUpload.query.count(), 1)
                self.assertEqual(FileQueueEntry.query.count(), 1)
                self.assertEqual(self.lab._private_files(), [])
        self.lab.hatch_mock.assert_not_called()

    def test_infected_sysop_collisions_do_not_remove_trusted_publication(self):
        from anetbbs.features.virus_scan import ScanResult
        from anetbbs.models import FileUpload
        entry_id, old_id = self._approved('infected-collision.txt')
        self.lab.scan_mock.return_value = ScanResult(True, 'Synthetic.Test', 'infected', True)
        self.lab.hatch_mock.reset_mock()
        for route in ('gallery', 'area', 'smart', 'manage'):
            with self.subTest(route=route):
                self.lab._post_upload(route, client=self.lab.sysop,
                    filename='infected-collision.txt', content=self.NEW)
                self._assert_original(entry_id, old_id, 'infected-collision.txt')
                self.assertEqual(FileUpload.query.count(), 1)
                self.assertEqual(self.lab._private_files(), [])
        self.lab.hatch_mock.assert_not_called()

    def test_unchecked_or_failing_scanner_cannot_replace_existing_file(self):
        from anetbbs.features.virus_scan import ScanResult
        from anetbbs.models import FileUpload
        entry_id, old_id = self._approved('unchecked-collision.txt')
        cases = [('missing', ScanResult(False, '', 'scanner missing', False)),
                 ('error', OSError('Synthetic scanner error')),
                 ('timeout', TimeoutError('Synthetic scanner timeout'))]
        self.lab.hatch_mock.reset_mock()
        for reason, result in cases:
            self.lab.scan_mock.side_effect = result if isinstance(result, Exception) else None
            if not isinstance(result, Exception):
                self.lab.scan_mock.return_value = result
            for route in ('gallery', 'area', 'smart', 'manage'):
                with self.subTest(reason=reason, route=route):
                    self.lab._post_upload(route, client=self.lab.sysop,
                        filename='unchecked-collision.txt', content=self.NEW)
                    self._assert_original(entry_id, old_id, 'unchecked-collision.txt')
                    self.assertEqual(FileUpload.query.count(), 1)
                    self.assertEqual(self.lab._private_files(), [])
        self.lab.hatch_mock.assert_not_called()

    def test_manage_delete_withdraws_both_models_and_revokes_distribution(self):
        from anetbbs.models import db, FileUpload, FileQueueEntry, HatchQueue, SharedFileLink
        entry_id, upload_id = self._approved('manage-withdraw.txt')
        hatch_ids, link_id = self._distribution(upload_id)
        path = f'/file-areas/{self.lab.area_id}/manage/delete'
        for client, status in ((self.lab.normal, 403), (self.lab.sysop, 302)):
            response = self.lab._request(client, 'post', path,
                data={'csrf_token': self.lab._csrf(client), 'filename': 'manage-withdraw.txt'})
            self.assertEqual(response.status_code, status)
            if client is self.lab.normal:
                self._assert_original(entry_id, upload_id, 'manage-withdraw.txt')
        record = db.session.get(FileUpload, upload_id)
        self.assertFalse(record.is_public)
        self.assertEqual(record.uploader_id, self.lab.users['lab_normal'])
        self.assertEqual(Path(record.file_path).read_bytes(), self.OLD)
        self.assertTrue(Path(record.file_path).is_relative_to(self.lab.case / 'data' / 'file-queue'))
        self.assertFalse((self.lab.storage / 'manage-withdraw.txt').exists())
        self.assertEqual(db.session.get(FileQueueEntry, entry_id).status, 'withdrawn')
        self.assertEqual([db.session.get(HatchQueue, item).status for item in hatch_ids],
                         ['cancelled', 'cancelled', 'sent'])
        self.assertTrue(db.session.get(SharedFileLink, link_id).is_revoked)
        for client in (self.lab.anonymous, self.lab.normal):
            for url in (f'/files/download/{upload_id}',
                        f'/file-areas/{self.lab.area_id}/manage-withdraw.txt',
                        f'/file-areas/shared/{upload_id:032x}'):
                response = self.lab._request(client, 'get', url)
                self.assertNotEqual(response.status_code, 200)
                response.close()

    def test_manage_description_updates_current_record_but_retains_private_history(self):
        from anetbbs.models import db, FileUpload
        from anetbbs.web.file_areas import _desc_cache_path
        entry_id, old_id = self._approved('description.txt')
        self.lab._post_upload('manage', client=self.lab.sysop,
                              filename='description.txt', content=self.NEW)
        current_id = FileUpload.query.filter_by(filename='description.txt', is_public=True).one().id
        description = 'Descripción del SysOp: café, niño y proyecto — keep this text.'
        path = f'/file-areas/{self.lab.area_id}/manage/desc'
        for client, status in ((self.lab.normal, 403), (self.lab.sysop, 302)):
            response = self.lab._request(client, 'post', path, data={
                'csrf_token': self.lab._csrf(client), 'filename': 'description.txt',
                'description': description})
            self.assertEqual(response.status_code, status)
        current = db.session.get(FileUpload, current_id)
        original = db.session.get(FileUpload, old_id)
        self.assertEqual(current.description, description)
        self.assertEqual(original.description, 'Original contributor description')
        self.assertEqual(Path(original.file_path).read_bytes(), self.OLD)
        self.assertEqual(Path(current.file_path).read_bytes(), self.NEW)
        cache = json.loads(Path(_desc_cache_path(current.file_area)).read_text(encoding='utf-8'))
        self.assertEqual(cache['description.txt']['description'], description)

    def test_reject_commit_failure_preserves_pending_payload_and_allows_retry(self):
        from anetbbs.models import db, FileQueueEntry, FileUpload
        self.lab._post_upload('area', filename='reject-rollback.txt', content=self.OLD)
        entry = FileQueueEntry.query.one()
        entry_id, private = entry.id, Path(entry.quarantine_path)
        token = self.lab._csrf(self.lab.sysop)
        reached_commit = []

        def fail_before_decision_is_saved():
            self.assertEqual(db.session.get(FileQueueEntry, entry_id).status, 'rejected')
            self.assertEqual(private.read_bytes(), self.OLD)
            reached_commit.append(True)
            raise RuntimeError('Synthetic rejection commit failure')

        with patch.object(db.session, 'commit', side_effect=fail_before_decision_is_saved):
            with self.assertRaisesRegex(RuntimeError, 'Synthetic rejection commit failure'):
                self.lab._review(entry_id, 'reject', csrf=False, csrf_token=token,
                                 reason='Synthetic retryable rejection')
        self.assertEqual(reached_commit, [True])
        entry = db.session.get(FileQueueEntry, entry_id)
        self.assertEqual(entry.status, 'pending')
        self.assertIsNone(entry.reviewed_by_id)
        self.assertIsNone(entry.reviewed_at)
        self.assertIsNone(entry.rejection_reason)
        self.assertEqual(private.read_bytes(), self.OLD)
        self.assertEqual(FileUpload.query.count(), 0)
        self.assertFalse((self.lab.storage / 'reject-rollback.txt').exists())
        response = self.lab._review(entry_id, 'reject', reason='Synthetic accepted retry')
        self.assertEqual(response.status_code, 302)
        entry = db.session.get(FileQueueEntry, entry_id)
        self.assertEqual(entry.status, 'rejected')
        self.assertEqual(entry.user_id, self.lab.users['lab_normal'])
        self.assertEqual(entry.reviewed_by_id, self.lab.users['lab_sysop'])
        self.assertEqual(entry.rejection_reason, 'Synthetic accepted retry')
        self.assertFalse(private.exists())
        self.assertEqual(FileUpload.query.count(), 0)
        self.assertEqual(self.lab._private_files(), [])
        self.lab.hatch_mock.assert_not_called()

    def test_owner_delete_preserves_history_and_old_share_stays_revoked_after_name_reuse(self):
        from anetbbs.models import db, FileUpload, FileQueueEntry, HatchQueue, SharedFileLink, UserActivity
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        self.lab._post_upload('area', filename='owner-delete.txt', content=self.OLD)
        original = FileUpload.query.one()
        old_id = original.id
        hatch_ids, link_id = self._distribution(old_id)
        share_url = f'/file-areas/shared/{old_id:032x}'
        response = self.lab._request(self.lab.anonymous, 'get', share_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, self.OLD)
        response.close()
        delete_url = f'/files/delete/{old_id}'
        # A missing real CSRF token cannot remove even the owner's file.
        response = self.lab._request(self.lab.normal, 'post', delete_url)
        self.assertEqual(response.status_code, 400)
        self.assertTrue((self.lab.storage / 'owner-delete.txt').exists())
        response = self.lab._request(self.lab.normal, 'post', delete_url,
            data={'csrf_token': self.lab._csrf(self.lab.normal)})
        self.assertEqual(response.status_code, 302)
        original = db.session.get(FileUpload, old_id)
        self.assertFalse(original.is_public)
        self.assertEqual(original.uploader_id, self.lab.users['lab_normal'])
        self.assertEqual(Path(original.file_path).read_bytes(), self.OLD)
        self.assertTrue(Path(original.file_path).is_relative_to(
            self.lab.case / 'data' / 'file-queue'))
        self.assertFalse((self.lab.storage / 'owner-delete.txt').exists())
        self.assertEqual(FileQueueEntry.query.count(), 0)
        self.assertEqual([db.session.get(HatchQueue, item).status for item in hatch_ids],
                         ['cancelled', 'cancelled', 'sent'])
        self.assertTrue(db.session.get(SharedFileLink, link_id).is_revoked)
        activity = UserActivity.query.filter_by(activity_type='file_review',
            details=f'file_upload_id={old_id}: withdrawn').one()
        self.assertEqual(activity.user_id, self.lab.users['lab_normal'])

        # Reusing a filename must not revive an older share of that path.
        response = self.lab._post_upload('area', filename='owner-delete.txt', content=self.NEW)
        self.assertEqual(response.status_code, 302)
        current = FileUpload.query.filter_by(filename='owner-delete.txt', is_public=True).one()
        current_id = current.id
        self.assertNotEqual(current_id, old_id)
        self.assertEqual(FileUpload.query.count(), 2)
        self.assertEqual(Path(db.session.get(FileUpload, old_id).file_path).read_bytes(), self.OLD)
        self.assertEqual((self.lab.storage / 'owner-delete.txt').read_bytes(), self.NEW)
        for url in (share_url, f'/files/download/{old_id}'):
            response = self.lab._request(self.lab.anonymous, 'get', url)
            self.assertEqual(response.status_code, 404)
            response.close()
        response = self.lab._request(self.lab.anonymous, 'get', f'/files/download/{current_id}')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, self.NEW)
        response.close()
        self.assertTrue(db.session.get(SharedFileLink, link_id).is_revoked)
        self.assertEqual([db.session.get(HatchQueue, item).status for item in hatch_ids],
                         ['cancelled', 'cancelled', 'sent'])

    def test_owner_delete_commit_failure_restores_publication_share_and_distribution(self):
        from anetbbs.models import db, FileUpload, HatchQueue, SharedFileLink, UserActivity
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        self.lab._post_upload('area', filename='owner-rollback.txt', content=self.OLD)
        original = FileUpload.query.one()
        old_id, public = original.id, Path(original.file_path)
        hatch_ids, link_id = self._distribution(old_id)
        token = self.lab._csrf(self.lab.normal)
        reached_commit = []

        def fail_after_withdrawal():
            record = db.session.get(FileUpload, old_id)
            self.assertFalse(record.is_public)
            self.assertFalse(public.exists())
            self.assertEqual(Path(record.file_path).read_bytes(), self.OLD)
            self.assertTrue(db.session.get(SharedFileLink, link_id).is_revoked)
            self.assertEqual([db.session.get(HatchQueue, item).status for item in hatch_ids],
                             ['cancelled', 'cancelled', 'sent'])
            reached_commit.append(True)
            raise RuntimeError('Synthetic owner withdrawal commit failure')

        with patch.object(db.session, 'commit', side_effect=fail_after_withdrawal):
            with self.assertRaisesRegex(RuntimeError, 'Synthetic owner withdrawal commit failure'):
                self.lab._request(self.lab.normal, 'post', f'/files/delete/{old_id}',
                                  data={'csrf_token': token})
        self.assertEqual(reached_commit, [True])
        original = db.session.get(FileUpload, old_id)
        self.assertTrue(original.is_public)
        self.assertEqual(original.uploader_id, self.lab.users['lab_normal'])
        self.assertEqual(original.file_path, str(public))
        self.assertEqual(public.read_bytes(), self.OLD)
        self.assertEqual(FileUpload.query.count(), 1)
        self.assertEqual(self.lab._private_files(), [])
        self.assertFalse(db.session.get(SharedFileLink, link_id).is_revoked)
        self.assertEqual([db.session.get(HatchQueue, item).status for item in hatch_ids],
                         ['pending', 'failed', 'sent'])
        self.assertEqual(UserActivity.query.filter_by(activity_type='file_review',
            details=f'file_upload_id={old_id}: withdrawn').count(), 0)
        response = self.lab._request(self.lab.anonymous, 'get',
                                     f'/file-areas/shared/{old_id:032x}')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, self.OLD)
        response.close()
        response = self.lab._request(self.lab.normal, 'post', f'/files/delete/{old_id}',
                                     data={'csrf_token': token})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(db.session.get(FileUpload, old_id).is_public)
        self.assertEqual(Path(db.session.get(FileUpload, old_id).file_path).read_bytes(), self.OLD)
        self.assertTrue(db.session.get(SharedFileLink, link_id).is_revoked)

    def test_reviewed_file_owner_cannot_bypass_sysop_withdrawal(self):
        from anetbbs.models import FileUpload
        entry_id, upload_id = self._approved('reviewed-owner.txt')
        response = self.lab._request(self.lab.normal, 'post', f'/files/delete/{upload_id}',
            data={'csrf_token': self.lab._csrf(self.lab.normal)})
        self.assertEqual(response.status_code, 403)
        self._assert_original(entry_id, upload_id, 'reviewed-owner.txt')
        self.assertEqual(FileUpload.query.count(), 1)
        self.assertEqual(self.lab._private_files(), [])

    def test_legacy_area_scoped_gallery_storage_can_be_withdrawn_by_owner_or_sysop(self):
        from anetbbs.models import db, FileUpload, FileQueueEntry
        uploads = Path(self.lab.app.config['UPLOADS_DIR'])
        uploads.mkdir(parents=True, exist_ok=True)
        for actor in ('owner', 'sysop'):
            with self.subTest(actor=actor):
                # Older gallery versions stored an area-scoped record in
                # UPLOADS_DIR rather than the area's own storage directory.
                name = f'legacy-gallery-{actor}.txt'
                legacy = uploads / name
                legacy.write_bytes(self.OLD)
                same_area_name = self.lab.storage / name
                same_area_name.write_bytes(b'Unrelated existing area file')
                record = FileUpload(uploader_id=self.lab.users['lab_normal'],
                    filename=name, original_filename=name, file_path=str(legacy),
                    file_area_id=self.lab.area_id, file_size=len(self.OLD),
                    content_hash=hashlib.sha256(self.OLD).hexdigest(),
                    mime_type='text/plain', description='Imported legacy attribution',
                    is_public=True)
                db.session.add(record)
                db.session.commit()
                upload_id = record.id
                entry_id = None
                if actor == 'sysop':
                    entry = FileQueueEntry(file_area_id=self.lab.area_id,
                        published_upload_id=upload_id,
                        user_id=self.lab.users['lab_normal'], filename=name,
                        quarantine_path=str(self.lab.case / 'data' / 'file-queue' / 'prior-intake'),
                        size_bytes=len(self.OLD), status='approved',
                        reviewed_by_id=self.lab.users['lab_sysop'])
                    db.session.add(entry)
                    db.session.commit()
                    entry_id = entry.id
                response = self.lab._request(self.lab.anonymous, 'get',
                                             f'/files/download/{upload_id}')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data, self.OLD)
                response.close()
                if actor == 'owner':
                    response = self.lab._request(self.lab.normal, 'post',
                        f'/files/delete/{upload_id}',
                        data={'csrf_token': self.lab._csrf(self.lab.normal)})
                else:
                    response = self.lab._review(entry_id, 'withdraw')
                self.assertEqual(response.status_code, 302)
                record = db.session.get(FileUpload, upload_id)
                self.assertFalse(record.is_public)
                self.assertEqual(record.uploader_id, self.lab.users['lab_normal'])
                self.assertEqual(record.description, 'Imported legacy attribution')
                self.assertEqual(Path(record.file_path).read_bytes(), self.OLD)
                self.assertTrue(Path(record.file_path).is_relative_to(
                    self.lab.case / 'data' / 'file-queue'))
                self.assertFalse(legacy.exists())
                self.assertEqual(same_area_name.read_bytes(), b'Unrelated existing area file')
                if entry_id is not None:
                    entry = db.session.get(FileQueueEntry, entry_id)
                    self.assertEqual(entry.status, 'withdrawn')
                    self.assertEqual(entry.published_upload_id, upload_id)
                    self.assertEqual(entry.user_id, self.lab.users['lab_normal'])
                    self.assertEqual(entry.reviewed_by_id, self.lab.users['lab_sysop'])
                response = self.lab._request(self.lab.anonymous, 'get',
                                             f'/files/download/{upload_id}')
                self.assertEqual(response.status_code, 404)
                response.close()
