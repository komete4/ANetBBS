"""Publication readers share the writer's boundary; all data is synthetic."""
import asyncio
import io
import json
from pathlib import Path
import sys
import textwrap
import unittest
from unittest.mock import patch


class FileReadBoundaryWebTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.test_gks_file_upload_moderation import GKSFileUploadModerationTests
        cls.fixture = GKSFileUploadModerationTests
        cls.fixture.setUpClass()

    @classmethod
    def tearDownClass(cls):
        cls.fixture.tearDownClass()

    def setUp(self):
        self.lab = self.fixture('runTest')
        self.lab.setUp()

    def tearDown(self):
        self.lab.tearDown()

    def _image(self, color):
        from PIL import Image
        data = io.BytesIO()
        Image.new('RGB', (2, 2), color).save(data, 'PNG')
        return data.getvalue()

    def _approved_image(self, name='image.png'):
        from anetbbs.models import FileQueueEntry
        response = self.lab._post_upload('area', filename=name, content=self._image((20, 30, 40)))
        self.assertEqual(response.status_code, 302)
        entry = FileQueueEntry.query.one()
        entry_id = entry.id
        self.lab._review(entry_id, 'approve')
        return entry_id

    def _get(self, url, status):
        response = self.lab._request(self.lab.normal, 'get', url)
        try:
            self.assertEqual(response.status_code, status)
            return response.data
        finally:
            response.close()

    def test_retirement_blocks_hidden_thumbnail_raw_and_shared_paths(self):
        from anetbbs.models import db, SharedFileLink
        entry_id = self._approved_image()
        area = self.lab.area_id
        self._get(f'/file-areas/{area}/thumb/image.png', 200)
        thumb = self.lab.storage / '.thumbs' / 'image.png.png'
        self.assertTrue(thumb.exists())
        hidden = '.thumbs/image.png.png'
        self._get(f'/file-areas/{area}/{hidden}', 404)
        response = self.lab._request(self.lab.normal, 'post',
            f'/file-areas/{area}/share/{hidden}',
            data={'csrf_token': self.lab._csrf(self.lab.normal)})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(SharedFileLink.query.count(), 0)
        db.session.add(SharedFileLink(token='h' * 32,
            created_by_id=self.lab.users['lab_normal'], file_area_id=area, filename=hidden))
        db.session.commit()
        response = self.lab._request(self.lab.anonymous, 'get', '/file-areas/shared/' + 'h' * 32)
        self.assertEqual(response.status_code, 404)
        response.close()
        self.lab._review(entry_id, 'withdraw')
        self.assertFalse(thumb.exists())
        self._get(f'/file-areas/{area}/thumb/image.png', 404)
        self._get(f'/file-areas/{area}/{hidden}', 404)

    def test_replacement_invalidates_the_old_thumbnail(self):
        from PIL import Image
        self._approved_image()
        url = f'/file-areas/{self.lab.area_id}/thumb/image.png'
        self._get(url, 200)
        thumb = self.lab.storage / '.thumbs' / 'image.png.png'
        self.assertTrue(thumb.exists())
        self.lab._post_upload('manage', client=self.lab.sysop,
                              filename='image.png', content=self._image((100, 110, 120)))
        self.assertFalse(thumb.exists())
        image = Image.open(io.BytesIO(self._get(url, 200)))
        self.assertEqual(image.getpixel((0, 0)), (100, 110, 120))
        image.close()

    def test_hidden_installation_prefix_does_not_hide_ordinary_public_files(self):
        from anetbbs.models import db, FileArea
        storage = self.lab.case / '.private-install-prefix' / 'public'
        storage.mkdir(parents=True)
        db.session.get(FileArea, self.lab.area_id).storage_path = str(storage)
        db.session.commit()
        self.lab.storage = storage
        self._approved_image()
        self._get(f'/file-areas/{self.lab.area_id}/image.png', 200)
        self._get(f'/file-areas/{self.lab.area_id}/thumb/image.png', 200)


class FileReadBoundaryRaceTests(unittest.TestCase):
    def _scenario(self, source):
        from tests.test_gks_file_publication_crash import _run_isolated, _native_subprocess
        try:
            result = _run_isolated([sys.executable, '-c', textwrap.dedent(source)],
                cwd=str(Path(__file__).resolve().parents[1]),
                timeout=20)
        except _native_subprocess.TimeoutExpired:
            self.fail('Publication readers deadlocked beyond the external process deadline')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_thumbnail_waits_for_commit_and_does_not_leak_a_rolled_back_upload(self):
        result = self._scenario('''
            import warnings
            warnings.filterwarnings('ignore')
            from anetbbs import web_app
            import eventlet, io, json
            from eventlet.event import Event
            from PIL import Image
            from unittest.mock import patch
            from tests.test_gks_file_upload_moderation import GKSFileUploadModerationTests as Fixture
            from anetbbs.models import db, FileQueueEntry, FileUpload
            Fixture.setUpClass(); lab = Fixture('runTest'); lab.setUp()
            try:
                image = io.BytesIO(); Image.new('RGB', (2, 2), (30, 40, 50)).save(image, 'PNG')
                lab._post_upload('area', filename='uncommitted.png', content=image.getvalue())
                entry_id = FileQueueEntry.query.one().id
                token = lab._csrf(lab.sysop)
                committing, release, reading = Event(), Event(), Event()
                outcomes = {}
                def fail_commit():
                    assert (lab.storage / 'uncommitted.png').is_file()
                    committing.send(True)
                    release.wait()
                    raise RuntimeError('Synthetic final commit failure')
                def approve():
                    with lab.app.app_context():
                        try:
                            lab.sysop.post(f'/admin/file-queue/{entry_id}/approve',
                                           data={'csrf_token': token})
                        except RuntimeError:
                            outcomes['rollback'] = True
                def read():
                    with lab.app.app_context():
                        reading.send(True)
                        response = lab.normal.get(f'/file-areas/{lab.area_id}/thumb/uncommitted.png')
                        outcomes['reader_status'] = response.status_code
                        outcomes['reader_got_png'] = response.data.startswith(b'\\x89PNG')
                        response.close()
                with patch.object(db.session, 'commit', side_effect=fail_commit):
                    writer = eventlet.spawn(approve)
                    with eventlet.Timeout(5):
                        committing.wait()
                        reader = eventlet.spawn(read)
                        reading.wait(); eventlet.sleep(.1)
                        outcomes['reader_waited'] = not reader.dead
                        release.send(True)
                        writer.wait(); reader.wait()
                db.session.expire_all()
                outcomes.update(queue=FileQueueEntry.query.one().status,
                    published=FileUpload.query.count(),
                    public_source=(lab.storage / 'uncommitted.png').exists(),
                    cached_thumbnail=(lab.storage / '.thumbs' / 'uncommitted.png.png').exists())
                print(json.dumps(outcomes))
            finally:
                lab.tearDown(); Fixture.tearDownClass()
        ''')
        self.assertTrue(result['reader_waited'])
        self.assertTrue(result['rollback'])
        self.assertEqual(result['reader_status'], 404)
        self.assertFalse(result['reader_got_png'])
        self.assertEqual(result['queue'], 'pending')
        self.assertEqual(result['published'], 0)
        self.assertFalse(result['public_source'])
        self.assertFalse(result['cached_thumbnail'])

    def test_freq_finishes_its_queue_before_withdrawal_cancels_it(self):
        result = self._scenario('''
            import warnings
            warnings.filterwarnings('ignore')
            import eventlet
            eventlet.monkey_patch()
            import io, json
            from eventlet.event import Event
            from unittest.mock import patch
            from werkzeug.datastructures import FileStorage
            from tests.test_gks_file_terminal_controls import TerminalFileControlsTests as Fixture
            from anetbbs.models import db, FileArea, FileUpload, HatchQueue, User
            from anetbbs.features.file_ingest import submit_upload, withdraw_upload
            from anetbbs.features.virus_scan import ScanResult
            from anetbbs.echomail.freq import process_inbound_req
            from anetbbs.echomail.tic import _crc32_file
            lab = Fixture('runTest'); lab.setUp()
            try:
                with lab.app.app_context():
                    lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
                    area = db.session.get(FileArea, lab.area_id)
                    area.freq_enabled = True; db.session.commit()
                    with patch('anetbbs.features.virus_scan.scan_path',
                               return_value=ScanResult(False, '', 'clean', True)), \\
                         patch('anetbbs.features.file_ingest._after_publish'):
                        upload = submit_upload(FileStorage(stream=io.BytesIO(b'SYNTHETIC'),
                            filename='freq.txt'), db.session.get(User, lab.uid), area).upload
                    upload_id = upload.id
                reached_crc, release_crc, withdrawal_started = Event(), Event(), Event()
                outcomes = {}
                def crc(path):
                    result = _crc32_file(path)
                    reached_crc.send(True); release_crc.wait()
                    return result
                def freq():
                    with lab.app.app_context():
                        outcomes['queued'] = process_inbound_req('freq.txt', '1200:999/1')
                def withdraw():
                    with lab.app.app_context():
                        withdrawal_started.send(True)
                        withdraw_upload(db.session.get(FileUpload, upload_id),
                                        db.session.get(User, lab.admin_id))
                with patch('anetbbs.echomail.tic._crc32_file', side_effect=crc):
                    worker = eventlet.spawn(freq)
                    with eventlet.Timeout(5):
                        reached_crc.wait()
                        reviewer = eventlet.spawn(withdraw)
                        withdrawal_started.wait(); eventlet.sleep(.1)
                        outcomes['withdrawal_waited'] = not reviewer.dead
                        release_crc.send(True)
                        worker.wait(); reviewer.wait()
                with lab.app.app_context():
                    outcomes['states'] = [row.status for row in HatchQueue.query.all()]
                    outcomes['private'] = not db.session.get(FileUpload, upload_id).is_public
                print(json.dumps(outcomes))
            finally:
                lab.tearDown()
        ''')
        self.assertTrue(result['withdrawal_waited'])
        self.assertEqual(len(result['queued']), 1)
        self.assertEqual(result['states'], ['cancelled'])
        self.assertTrue(result['private'])

    def test_waiting_download_and_share_recheck_revoked_file_access(self):
        result = self._scenario('''
            import warnings
            warnings.filterwarnings('ignore')
            from anetbbs import web_app
            import eventlet, json
            from eventlet.event import Event
            from tests.test_gks_file_upload_moderation import GKSFileUploadModerationTests as Fixture
            from anetbbs.models import db, FileQueueEntry, SharedFileLink, UserAccessFlags
            from anetbbs.features.file_ingest import _publication_lock
            Fixture.setUpClass(); lab = Fixture('runTest'); lab.setUp()
            try:
                lab._post_upload('area', filename='revoke.txt')
                lab._review(FileQueueEntry.query.one().id, 'approve')
                response = lab._request(lab.normal, 'post',
                    f'/file-areas/{lab.area_id}/share/revoke.txt',
                    data={'csrf_token': lab._csrf(lab.normal)})
                assert response.status_code == 302
                token = SharedFileLink.query.one().token
                outcomes = {}
                started = [Event(), Event()]
                def read(index, client, url):
                    with lab.app.app_context():
                        started[index].send(True)
                        response = client.get(url)
                        outcomes[str(index)] = response.status_code
                        response.close()
                with _publication_lock(str(lab.storage)):
                    a = eventlet.spawn(read, 0, lab.normal,
                        f'/file-areas/{lab.area_id}/revoke.txt')
                    b = eventlet.spawn(read, 1, lab.anonymous,
                        '/file-areas/shared/' + token)
                    with eventlet.Timeout(5):
                        started[0].wait(); started[1].wait(); eventlet.sleep(.1)
                        outcomes['both_waited'] = not a.dead and not b.dead
                    with lab.app.app_context():
                        db.session.add(UserAccessFlags(
                            user_id=lab.users['lab_normal'], no_files=True))
                        db.session.commit()
                with eventlet.Timeout(5):
                    a.wait(); b.wait()
                print(json.dumps(outcomes))
            finally:
                lab.tearDown(); Fixture.tearDownClass()
        ''')
        self.assertTrue(result['both_waited'])
        self.assertEqual(result['0'], 403)
        self.assertEqual(result['1'], 404)


class TerminalReadSnapshotTests(unittest.TestCase):
    def setUp(self):
        from tests.test_gks_file_terminal_controls import TerminalFileControlsTests
        self.lab = TerminalFileControlsTests('runTest')
        self.lab.setUp()

    def tearDown(self):
        self.lab.tearDown()

    def _upload(self):
        from anetbbs.models import db, FileArea, User
        from anetbbs.features.file_ingest import submit_upload
        from anetbbs.features.virus_scan import ScanResult
        from werkzeug.datastructures import FileStorage
        with self.lab.app.app_context():
            self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
            with patch('anetbbs.features.virus_scan.scan_path',
                       return_value=ScanResult(False, '', 'clean', True)), \
                 patch('anetbbs.features.file_ingest._after_publish'):
                record = submit_upload(FileStorage(stream=io.BytesIO(b'SYNTHETIC'),
                    filename='snapshot.txt'), db.session.get(User, self.lab.uid),
                    db.session.get(FileArea, self.lab.area_id)).upload
            return {'path': record.file_path, 'name': record.filename,
                    'upload_id': record.id, 'area_id_for_web': self.lab.area_id}

    def test_snapshot_releases_lock_before_transfer_and_is_cleaned(self):
        from anetbbs.models import db, FileUpload, User
        from anetbbs.features.file_ingest import withdraw_upload
        file = self._upload()
        with patch('anetbbs.features.bbs_ui._app', return_value=self.lab.app):
            with self.lab.ui._file_download_snapshot(file) as (snapshot, size):
                path = Path(snapshot)
                self.assertEqual(size, 9)
                self.assertEqual(path.read_bytes(), b'SYNTHETIC')
                self.assertTrue(path.is_relative_to(self.lab.root / 'data' / 'file-queue'))
                # This would deadlock if the synchronous lock survived yield.
                with self.lab.app.app_context():
                    withdraw_upload(db.session.get(FileUpload, file['upload_id']),
                                    db.session.get(User, self.lab.admin_id))
                self.assertFalse(Path(file['path']).exists())
                self.assertEqual(path.read_bytes(), b'SYNTHETIC')
            self.assertFalse(path.exists())
            self.assertFalse(path.parent.exists())

    def test_revoked_permission_and_hidden_descendants_never_create_a_snapshot(self):
        from anetbbs.models import db, UserAccessFlags
        from anetbbs.features.file_ingest import UploadError
        file = self._upload()
        with self.lab.app.app_context():
            db.session.add(UserAccessFlags(user_id=self.lab.uid, no_files=True))
            db.session.commit()
        with patch('anetbbs.features.bbs_ui._app', return_value=self.lab.app):
            with self.assertRaises(UploadError):
                with self.lab.ui._file_download_snapshot(file):
                    self.fail('Revoked permission entered the transfer')
        with self.lab.app.app_context():
            db.session.query(UserAccessFlags).delete(); db.session.commit()
        hidden = self.lab.area_path / '.thumbs' / 'hidden.png'
        hidden.parent.mkdir(); hidden.write_bytes(b'PRIVATE DERIVATIVE')
        with patch('anetbbs.features.bbs_ui._app', return_value=self.lab.app):
            with self.assertRaises(UploadError):
                with self.lab.ui._file_download_snapshot({
                        'path': str(hidden), 'name': hidden.name,
                        'area_id_for_web': self.lab.area_id}):
                    self.fail('A hidden descendant entered the transfer')
        self.assertFalse(list((self.lab.root / 'data' / 'file-queue').glob('.download-*')))

    def test_cancelled_transfer_cleans_its_snapshot(self):
        file = self._upload()
        snapshot = None
        with patch('anetbbs.features.bbs_ui._app', return_value=self.lab.app):
            with self.assertRaises(asyncio.CancelledError):
                with self.lab.ui._file_download_snapshot(file) as (snapshot, _):
                    raise asyncio.CancelledError()
        self.assertFalse(Path(snapshot).exists())
        self.assertFalse(Path(snapshot).parent.exists())

    def test_freq_preserves_legacy_area_rows_stored_in_the_gallery_directory(self):
        from anetbbs.models import db, FileArea, FileUpload, User, HatchQueue
        from anetbbs.features.file_ingest import submit_upload, withdraw_upload
        from anetbbs.features.virus_scan import ScanResult
        from anetbbs.echomail.freq import process_inbound_req
        from werkzeug.datastructures import FileStorage
        with self.lab.app.app_context():
            self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
            with patch('anetbbs.features.virus_scan.scan_path',
                       return_value=ScanResult(False, '', 'clean', True)):
                record = submit_upload(FileStorage(stream=io.BytesIO(b'LEGACY'),
                    filename='legacy.txt'), db.session.get(User, self.lab.uid)).upload
            record.file_area_id = self.lab.area_id
            db.session.get(FileArea, self.lab.area_id).freq_enabled = True
            db.session.commit()
            record_id = record.id
            ids = process_inbound_req('legacy.txt', '1200:999/1')
            self.assertEqual(len(ids), 1)
            self.assertEqual(db.session.get(HatchQueue, ids[0]).binary_path, record.file_path)
            withdraw_upload(db.session.get(FileUpload, record_id),
                            db.session.get(User, self.lab.admin_id))
            self.assertEqual(db.session.get(HatchQueue, ids[0]).status, 'cancelled')


if __name__ == '__main__':
    unittest.main()
