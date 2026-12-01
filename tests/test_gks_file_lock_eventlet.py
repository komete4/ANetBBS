"""Real locking must cooperate with the production Eventlet worker.

Each scenario starts Eventlet before importing application modules. An
external process deadline also catches an OS-level blocking lock that
would prevent Eventlet's own timers from running. All files are synthetic.
"""
import json
from pathlib import Path
import subprocess
import sys
import textwrap
import unittest


class EventletFileLockTests(unittest.TestCase):
    def _scenario(self, source):
        try:
            result = subprocess.run(
                [sys.executable, '-c', textwrap.dedent(source)],
                cwd=str(Path(__file__).resolve().parents[1]),
                text=True, capture_output=True, timeout=8, check=False)
        except subprocess.TimeoutExpired:
            self.fail('The lock blocked the Eventlet worker beyond the external deadline')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_exclusive_adapter_yields_to_the_lock_holder_greenlet(self):
        result = self._scenario('''
            import warnings
            warnings.filterwarnings('ignore')
            import eventlet
            eventlet.monkey_patch()
            import json, os, tempfile, time
            from anetbbs.features.file_lock import lock_exclusive, unlock
            fd, path = tempfile.mkstemp(prefix='gks-eventlet-lock-')
            os.close(fd)
            events = []
            started = time.monotonic()
            def first():
                fd = os.open(path, os.O_RDWR)
                try:
                    lock_exclusive(fd)
                    events.append('holder_locked')
                    eventlet.sleep(.15)
                    unlock(fd)
                    events.append('holder_unlocked')
                finally:
                    os.close(fd)
            def second():
                eventlet.sleep(.03)
                fd = os.open(path, os.O_RDWR)
                try:
                    events.append('waiter_started')
                    lock_exclusive(fd)
                    events.append('waiter_locked')
                    unlock(fd)
                finally:
                    os.close(fd)
            try:
                a, b = eventlet.spawn(first), eventlet.spawn(second)
                with eventlet.Timeout(2):
                    a.wait()
                    b.wait()
                print(json.dumps({'events': events,
                                  'seconds': time.monotonic() - started}))
            finally:
                os.unlink(path)
        ''')
        self.assertEqual(result['events'], [
            'holder_locked', 'waiter_started', 'holder_unlocked', 'waiter_locked'])
        self.assertLess(result['seconds'], 2)

    def test_two_review_greenlets_complete_without_duplicate_publication(self):
        result = self._scenario('''
            import warnings
            warnings.filterwarnings('ignore')
            import eventlet
            eventlet.monkey_patch()
            import io, json
            from pathlib import Path
            from unittest.mock import patch
            from werkzeug.datastructures import FileStorage
            from tests.test_gks_file_terminal_controls import TerminalFileControlsTests
            from anetbbs.features.file_ingest import submit_upload, approve_entry, UploadError
            from anetbbs.features.virus_scan import ScanResult
            from anetbbs.models import db, FileQueueEntry, FileUpload, User
            fixture = TerminalFileControlsTests(methodName='runTest')
            fixture.setUp()
            scanned, outcomes = [], []
            try:
                with fixture.app.app_context():
                    result = submit_upload(FileStorage(
                        stream=io.BytesIO(b'SYNTHETIC'), filename='greenlet.txt'),
                        db.session.get(User, fixture.uid))
                    entry_id = result.entry.id
                def scan(path, **kwargs):
                    scanned.append(path)
                    eventlet.sleep(.15)
                    return ScanResult(False, '', 'clean', True)
                def review(delay):
                    eventlet.sleep(delay)
                    with fixture.app.app_context():
                        try:
                            approve_entry(db.session.get(FileQueueEntry, entry_id),
                                          db.session.get(User, fixture.admin_id))
                            outcomes.append('approved')
                        except UploadError as error:
                            outcomes.append(error.status)
                with patch('anetbbs.features.virus_scan.scan_path', side_effect=scan):
                    a, b = eventlet.spawn(review, 0), eventlet.spawn(review, .03)
                    with eventlet.Timeout(2):
                        a.wait()
                        b.wait()
                with fixture.app.app_context():
                    row = FileQueueEntry.query.one()
                    uploads = FileUpload.query.all()
                    print(json.dumps({
                        'outcomes': outcomes, 'scan_count': len(scanned),
                        'queue_status': row.status, 'record_count': len(uploads),
                        'linked_id': row.published_upload_id,
                        'published_id': uploads[0].id,
                        'author': uploads[0].uploader_id,
                        'original_author': fixture.uid,
                        'bytes': Path(uploads[0].file_path).read_bytes().decode(),
                    }))
            finally:
                fixture.tearDown()
        ''')
        self.assertEqual(result['outcomes'], ['approved', 409])
        self.assertEqual(result['scan_count'], 1)
        self.assertEqual(result['queue_status'], 'approved')
        self.assertEqual(result['record_count'], 1)
        self.assertEqual(result['linked_id'], result['published_id'])
        self.assertEqual(result['author'], result['original_author'])
        self.assertEqual(result['bytes'], 'SYNTHETIC')


if __name__ == '__main__':
    unittest.main()
