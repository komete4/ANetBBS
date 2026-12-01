"""Real concurrent SysOp decisions against synthetic SQLite and private files.

Each race runs in a fresh interpreter so Eventlet monkey-patching in an
unrelated web test cannot replace these native threads. Only scanner timing
is controlled; authorization, locks, database decisions and publication are
real. No network, external process transfer or production data is involved.
"""
import json
from pathlib import Path
import subprocess
import sys
import unittest


def _worker(scenario):
    import io
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from unittest import mock
    from werkzeug.datastructures import FileStorage
    from tests import test_gks_file_terminal_controls as fixture
    from anetbbs.models import db, FileQueueEntry, FileUpload
    from anetbbs.features import file_ingest as policy
    from anetbbs.features.virus_scan import ScanResult

    lab = fixture.TerminalFileControlsTests(
        'test_moderated_receive_remains_private_and_keeps_author')
    lab.setUp()
    release_scan = threading.Event()
    try:
        with lab.app.app_context():
            result = policy.submit_upload(FileStorage(
                stream=io.BytesIO(b'SYNTHETIC REVIEW RACE'), filename='review-race.txt'),
                {'id': lab.uid})
            entry_id, private_path = result.entry.id, result.entry.quarantine_path

        first_scanning = threading.Event()
        second_scanning = threading.Event()
        second_attempted = threading.Event()
        counter_lock = threading.Lock()
        scan_calls = 0

        def scanner(path, *args, **kwargs):
            nonlocal scan_calls
            with counter_lock:
                scan_calls += 1
                number = scan_calls
            if number == 1:
                first_scanning.set()
                if not release_scan.wait(timeout=15):
                    raise RuntimeError('Synthetic scan timing was not released')
            else:
                second_scanning.set()
            return ScanResult(False, '', 'clean', True)

        def review(action, second=False):
            if second:
                second_attempted.set()
            with lab.app.app_context():
                try:
                    entry = db.session.get(FileQueueEntry, entry_id)
                    if action == 'approve':
                        policy.approve_entry(entry, {'id': lab.admin_id})
                    else:
                        policy.reject_entry(entry, {'id': lab.admin_id},
                                            reason='Synthetic concurrent rejection')
                    return {'outcome': 'ok'}
                except policy.UploadError as error:
                    db.session.rollback()
                    return {'outcome': 'denied', 'status': error.status}
                except Exception as error:
                    db.session.rollback()
                    return {'outcome': 'exception', 'type': type(error).__name__}

        with mock.patch('anetbbs.features.virus_scan.scan_path', side_effect=scanner):
            with ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(review, 'approve')
                if not first_scanning.wait(timeout=10):
                    raise RuntimeError('First approval did not reach its scan')
                second = pool.submit(review, scenario, True)
                if not second_attempted.wait(timeout=10):
                    raise RuntimeError('Second decision did not start')
                # Optional observation window, not a barrier that requires
                # both reviewers to enter the scan. A correct per-entry lock
                # keeps the second reviewer outside until the first commits.
                overlapping_scan = second_scanning.wait(timeout=.3)
                second_finished_early = second.done()
                private_intact_during_scan = Path(private_path).is_file()
                release_scan.set()
                results = [first.result(timeout=20), second.result(timeout=20)]

        with lab.app.app_context():
            entry = db.session.get(FileQueueEntry, entry_id)
            records = FileUpload.query.all()
            answer = {
                'results': results,
                'overlapping_scan': overlapping_scan,
                'second_finished_early': second_finished_early,
                'private_intact_during_scan': private_intact_during_scan,
                'scan_calls': scan_calls,
                'queue_status': entry.status,
                'linked_record_count': sum(row.id == entry.published_upload_id for row in records),
                'public_record_count': len(records),
                'physical_file_count': len(list((lab.root / 'uploads').iterdir())),
                'original_author_preserved': all(row.uploader_id == lab.uid for row in records),
                'private_source_removed': not Path(private_path).exists(),
            }
        return answer
    finally:
        release_scan.set()
        lab.tearDown()


class FileReviewRaceTests(unittest.TestCase):
    def _race(self, action):
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), '--worker', action],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=45, check=False)
        self.assertEqual(result.returncode, 0, result.stderr[-4000:])
        data = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(data['results'], [
            {'outcome': 'ok'}, {'outcome': 'denied', 'status': 409}], data)
        self.assertFalse(data['overlapping_scan'], data)
        self.assertFalse(data['second_finished_early'], data)
        self.assertTrue(data['private_intact_during_scan'], data)
        self.assertEqual(data['scan_calls'], 1, data)
        self.assertEqual(data['queue_status'], 'approved', data)
        self.assertEqual(data['linked_record_count'], 1, data)
        self.assertEqual(data['public_record_count'], 1, data)
        self.assertEqual(data['physical_file_count'], 1, data)
        self.assertTrue(data['original_author_preserved'], data)
        self.assertTrue(data['private_source_removed'], data)

    def test_two_top_level_approvals_publish_exactly_once(self):
        self._race('approve')

    def test_rejection_cannot_delete_a_file_being_approved(self):
        self._race('reject')


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--worker':
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        print(json.dumps(_worker(sys.argv[2]), sort_keys=True))
    else:
        unittest.main()
