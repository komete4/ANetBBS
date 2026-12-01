"""Real queue and filesystem decisions; BinkP wire writes stay synthetic."""
import asyncio
import io
import json
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest
from unittest.mock import patch
import zlib


class HatchReadBoundaryTests(unittest.TestCase):
    OLD = b'SYNTHETIC ORIGINAL'
    NEW = b'SYNTHETIC REPLACEMENT'

    def setUp(self):
        from tests.test_gks_file_terminal_controls import TerminalFileControlsTests
        self.lab = TerminalFileControlsTests('runTest')
        self.lab.setUp()

    def tearDown(self):
        self.lab.tearDown()

    def _publish(self, body, *, admin=False):
        from anetbbs.models import db, FileArea, User
        from anetbbs.features.file_ingest import submit_upload
        from anetbbs.features.virus_scan import ScanResult
        from werkzeug.datastructures import FileStorage
        with self.lab.app.app_context():
            self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
            with patch('anetbbs.features.virus_scan.scan_path',
                       return_value=ScanResult(False, '', 'clean', True)), \
                 patch('anetbbs.features.file_ingest._after_publish'):
                record = submit_upload(FileStorage(stream=io.BytesIO(body), filename='hatch.txt'),
                    db.session.get(User, self.lab.admin_id if admin else self.lab.uid),
                    db.session.get(FileArea, self.lab.area_id)).upload
            return record.id

    def _queue(self, path, filename='hatch.txt'):
        from anetbbs.models import db, HatchQueue
        item = HatchQueue(file_area_id=self.lab.area_id, peer_address='1200:999/2',
            binary_path=str(path), filename=filename, description='Synthetic original description',
            crc32='old-bookkeeping', size_bytes=9999, seenby='[]', path='[]', status='pending')
        db.session.add(item); db.session.commit()
        return item

    def _send(self, kind, item, *, callback=None, acknowledge=True):
        payloads = []
        if kind == 'client':
            from anetbbs.echomail.binkp import BinkPClient
            client = BinkPClient(host='unused.invalid', port=1, our_address='1200:999/1',
                                  hub_address='1200:999/2', password='')
            filename = []
            client._send_cmd = lambda command, body='': filename.append(body.split(' ')[0])
            def send(data):
                payloads.append((filename[-1], data))
                if callback:
                    callback(len(payloads))
            client._send_data = send
            client._wait_got = lambda: acknowledge
            result = client._send_hatch([item])
        else:
            from anetbbs.echomail import binkp_server
            async def send(reader, writer, filename, data, *args, **kwargs):
                payloads.append((filename, data))
                if callback:
                    callback(len(payloads))
                return acknowledge
            with patch.object(binkp_server, '_send_pkt_file', side_effect=send):
                result = asyncio.run(binkp_server._send_hatch_items(
                    None, None, [item], '1200:999/1', ('127.0.0.1', 1), {}, []))
        return result, payloads

    def test_stale_cancelled_row_never_sends_replacement_bytes(self):
        from anetbbs.models import db, FileUpload
        for kind in ('client', 'server'):
            with self.subTest(kind=kind):
                record_id = self._publish(self.OLD, admin=(kind == 'server'))
                with self.lab.app.app_context():
                    item = self._queue(db.session.get(FileUpload, record_id).file_path)
                    self.assertEqual(item.status, 'pending')
                    self._publish(self.NEW, admin=True)
                    # The caller intentionally retains the old ORM state.
                    self.assertEqual(item.status, 'pending')
                    (sent, failures), payloads = self._send(kind, item)
                    self.assertEqual((sent, failures, payloads), ([], [], []))
                    self.assertEqual(item.status, 'cancelled')
                    self.assertEqual((self.lab.area_path / 'hatch.txt').read_bytes(), self.NEW)

    def test_already_admitted_transfer_uses_original_binary_and_matching_manifest(self):
        from anetbbs.models import db, FileUpload
        for kind in ('client', 'server'):
            with self.subTest(kind=kind):
                record_id = self._publish(self.OLD, admin=(kind == 'server'))
                with self.lab.app.app_context():
                    item = self._queue(db.session.get(FileUpload, record_id).file_path)
                    def replace_after_binary(index):
                        if index == 1:
                            self._publish(self.NEW, admin=True)
                    (sent, failures), payloads = self._send(kind, item, callback=replace_after_binary)
                    self.assertEqual(sent, [item.id])
                    self.assertEqual(failures, [])
                    self.assertEqual(payloads[0], ('hatch.txt', self.OLD))
                    self.assertEqual(payloads[1][0], 'hatch.tic')
                    self.assertIn(f'Crc {zlib.crc32(self.OLD) & 0xffffffff:08X}\r\n'.encode(), payloads[1][1])
                    self.assertIn(f'Size {len(self.OLD)}\r\n'.encode(), payloads[1][1])
                    self.assertIn(b'Desc Synthetic original description\r\n', payloads[1][1])
                    self.assertEqual((self.lab.area_path / 'hatch.txt').read_bytes(), self.NEW)

    def test_tic_only_row_and_missing_binary_preserve_sender_results_without_temporaries(self):
        from anetbbs.models import FileUpload
        with self.lab.app.app_context():
            self.assertEqual(FileUpload.query.count(), 0)
            tic_path = self.lab.area_path / 'tic-only.zip'
            tic_path.write_bytes(self.OLD)
            for kind in ('client', 'server'):
                with self.subTest(kind=kind):
                    item = self._queue(tic_path, filename='tic-only.zip')
                    (sent, failures), payloads = self._send(kind, item)
                    self.assertEqual(sent, [item.id])
                    self.assertEqual(failures, [])
                    self.assertEqual([name for name, _ in payloads], ['tic-only.zip', 'tic-only.tic'])
                    missing = self._queue(self.lab.area_path / 'missing.zip', filename='missing.zip')
                    (sent, failures), payloads = self._send(kind, missing)
                    self.assertEqual(sent, [])
                    self.assertEqual(len(failures), 1)
                    self.assertEqual(failures[0][0].id, missing.id)
                    self.assertIn('cannot read binary', failures[0][1])
                    self.assertEqual(payloads, [])
            private = self.lab.root / 'data' / 'file-queue'
            self.assertTrue(all(path.name.endswith('.lock') for path in private.iterdir()))

    def test_unacknowledged_binary_reports_failure_without_sending_manifest(self):
        with self.lab.app.app_context():
            for kind in ('client', 'server'):
                with self.subTest(kind=kind):
                    path = self.lab.area_path / 'noack.zip'; path.write_bytes(self.OLD)
                    item = self._queue(path, filename='noack.zip')
                    (sent, failures), payloads = self._send(kind, item, acknowledge=False)
                    self.assertEqual(sent, [])
                    self.assertEqual(len(failures), 1)
                    self.assertIn("didn't ack binary", failures[0][1])
                    self.assertEqual(len(payloads), 1)

    def test_invalid_manifest_sends_nothing_and_releases_its_lock(self):
        from anetbbs.models import db
        from anetbbs.features.file_ingest import _publication_lock
        with self.lab.app.app_context():
            path = self.lab.area_path / 'badmeta.zip'; path.write_bytes(self.OLD)
            for kind in ('client', 'server'):
                with self.subTest(kind=kind):
                    item = self._queue(path, filename='badmeta.zip')
                    item.seenby = '{invalid-json'; db.session.commit()
                    (sent, failures), payloads = self._send(kind, item)
                    self.assertEqual(sent, [])
                    self.assertEqual(len(failures), 1)
                    self.assertIn('metadata is invalid', failures[0][1])
                    self.assertEqual(payloads, [])
                    # The error must not retain the publication lock.
                    with _publication_lock(str(self.lab.area_path)):
                        self.assertEqual(path.read_bytes(), self.OLD)

    def test_unfinished_publication_marker_reports_failure_without_sending_bytes(self):
        from anetbbs.features.file_ingest import _publication_lock, _private_directory
        from anetbbs.features.file_publication_journal import begin_journal
        with self.lab.app.app_context():
            path = self.lab.area_path / 'needs-recovery.zip'; path.write_bytes(self.OLD)
            item = self._queue(path, filename=path.name)
            with _publication_lock(str(self.lab.area_path)):
                marker = begin_journal(_private_directory(), str(self.lab.area_path),
                    {'operation': 'publish', 'filename': path.name})
            for kind in ('client', 'server'):
                with self.subTest(kind=kind):
                    (sent, failures), payloads = self._send(kind, item)
                    self.assertEqual(sent, [])
                    self.assertEqual(len(failures), 1)
                    self.assertIn('area requires recovery', failures[0][1])
                    self.assertEqual(payloads, [])
                    self.assertTrue(Path(marker).exists())
                    self.assertEqual(path.read_bytes(), self.OLD)
                    self.assertEqual(item.status, 'pending')


class HatchReadBoundaryRaceTests(unittest.TestCase):
    def test_senders_wait_for_replacement_commit_then_skip_the_cancelled_row(self):
        source = '''
            import warnings
            warnings.filterwarnings('ignore')
            import eventlet
            eventlet.monkey_patch()
            import json
            from eventlet.event import Event
            from unittest.mock import patch
            from tests.test_gks_hatch_read_boundaries import HatchReadBoundaryTests
            from anetbbs.models import db, FileUpload, HatchQueue
            outcomes = []
            for kind in ('client', 'server'):
                case = HatchReadBoundaryTests('runTest'); case.setUp(); lab = case.lab
                try:
                    record_id = case._publish(case.OLD)
                    with lab.app.app_context():
                        item_id = case._queue(db.session.get(FileUpload, record_id).file_path).id
                    reached_commit, release, started_read = Event(), Event(), Event()
                    result = {'kind': kind}
                    commit = db.session.commit
                    def delayed_commit():
                        assert (lab.area_path / 'hatch.txt').read_bytes() == case.NEW
                        reached_commit.send(True); release.wait(); commit()
                    def replace():
                        case._publish(case.NEW, admin=True)
                    def send():
                        with lab.app.app_context():
                            item = db.session.get(HatchQueue, item_id)
                            started_read.send(True)
                            (sent, failures), payloads = case._send(kind, item)
                            result.update(sent=sent, failure_count=len(failures), payload_count=len(payloads))
                    with patch.object(db.session, 'commit', side_effect=delayed_commit):
                        writer = eventlet.spawn(replace)
                        with eventlet.Timeout(5):
                            reached_commit.wait()
                            reader = eventlet.spawn(send)
                            started_read.wait(); eventlet.sleep(.1)
                            result['reader_waited'] = not reader.dead
                            release.send(True); writer.wait(); reader.wait()
                    with lab.app.app_context():
                        result['queue'] = db.session.get(HatchQueue, item_id).status
                    outcomes.append(result)
                finally:
                    case.tearDown()
            print(json.dumps(outcomes))
        '''
        try:
            process = subprocess.run([sys.executable, '-c', textwrap.dedent(source)],
                cwd=str(Path(__file__).resolve().parents[1]),
                text=True, capture_output=True, timeout=20, check=False)
        except subprocess.TimeoutExpired:
            self.fail('A hatch sender deadlocked while waiting for replacement')
        self.assertEqual(process.returncode, 0, process.stdout + process.stderr)
        for result in json.loads(process.stdout.strip().splitlines()[-1]):
            self.assertTrue(result['reader_waited'], result)
            self.assertEqual(result['sent'], [], result)
            self.assertEqual(result['payload_count'], 0, result)
            self.assertEqual(result['failure_count'], 0, result)
            self.assertEqual(result['queue'], 'cancelled', result)


if __name__ == '__main__':
    unittest.main()
