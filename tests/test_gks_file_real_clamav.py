"""Explicit Linux/UID1000 acceptance against a real ClamAV installation.

Run separately, never report the opt-out collection as antivirus validation::

    GKS_REAL_CLAMAV_ACCEPTANCE=1 python -m pytest -q -s \
        tests/test_gks_file_real_clamav.py

Opt-in requires Linux, UID1000, clamscan on PATH and readable signature
databases in /var/lib/clamav. Missing requirements fail rather than skip.
All payloads, SQLite state and executable wrappers are synthetic/private.
For a noexec /tmp, set GKS_SCANNER_WRAPPER_DIR to an executable private
directory owned by UID1000, for example /lab/scanner-tools. Payloads and
SQLite remain in the private temporary fixture; only shell wrappers move.
The harmless EICAR test signature is generated only after the Linux/UID
checks, and is never written when this file is collected on Windows.
No subprocess or successful scanner result is mocked.
"""
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.datastructures import FileStorage

from tests import test_gks_file_terminal_controls as fixtures
from tests import test_gks_file_upload_moderation as http_fixtures
from anetbbs.features import file_ingest as policy
from anetbbs.features.virus_scan import scan_path, scan_result_allows_publish
from anetbbs.models import db, FileArea, FileQueueEntry, FileUpload


__test__ = os.environ.get('GKS_REAL_CLAMAV_ACCEPTANCE') == '1'


class RealClamAVAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.environ.get('GKS_REAL_CLAMAV_ACCEPTANCE') != '1':
            raise AssertionError('Explicit GKS_REAL_CLAMAV_ACCEPTANCE=1 is required; no AV acceptance ran')
        if sys.platform != 'linux' or not hasattr(os, 'getuid') or os.getuid() != 1000:
            raise AssertionError('Real ClamAV acceptance requires disposable Linux as UID1000')
        cls.scanner = shutil.which('clamscan')
        if not cls.scanner:
            raise AssertionError('Required real clamscan executable is absent')
        signatures = Path('/var/lib/clamav')
        if not signatures.is_dir() or not any(
                path.is_file() and path.suffix in ('.cvd', '.cld')
                for path in signatures.iterdir()):
            raise AssertionError('Required real ClamAV signatures are absent from /var/lib/clamav')
        version = subprocess.run([cls.scanner, '--version'], capture_output=True,
                                 text=True, timeout=10, check=False)
        if version.returncode != 0:
            raise AssertionError('Real clamscan --version failed: ' + version.stderr[-2000:])
        print('REAL_CLAMAV_ENV ' + json.dumps({
            'uid': os.getuid(), 'version': version.stdout.strip(),
            'scanner': cls.scanner}, sort_keys=True))

    def setUp(self):
        self.lab = fixtures.TerminalFileControlsTests(methodName='runTest')
        self.lab.setUp()
        self.addCleanup(self.lab.tearDown)
        self.assertEqual(stat.S_IMODE(self.lab.root.stat().st_mode), 0o700)
        self.context = self.lab.app.app_context()
        self.context.push()
        self.addCleanup(self.context.pop)
        self.lab.app.config.update(FILE_SCAN_REQUIRE_CLEAN=True, UPLOAD_MAX_SIZE=8192)
        self.area = db.session.get(FileArea, self.lab.area_id)
        self.environment = patch.dict(os.environ, {'CLAMSCAN_PATH': self.scanner})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def _payload(self, name='clean.txt', content=b'SYNTHETIC CLEAN CLAMAV ACCEPTANCE\n'):
        path = self.lab.root / name
        path.write_bytes(content)
        return path

    def _wrapper(self, *arguments):
        directory = Path(os.environ.get('GKS_SCANNER_WRAPPER_DIR', str(self.lab.root)))
        self.assertTrue(directory.is_absolute(), 'Scanner wrapper directory must be absolute')
        self.assertFalse(directory.is_symlink(), 'Scanner wrapper directory must not be a symlink')
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.assertEqual(directory.stat().st_uid, os.getuid(), 'Scanner wrapper directory must be private to UID1000')
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700,
                         'Scanner wrapper directory must have mode0700')
        descriptor, filename = tempfile.mkstemp(prefix='scanner-', suffix='.sh', dir=directory)
        self.addCleanup(Path(filename).unlink, missing_ok=True)
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as script:
            script.write('#!/bin/sh\nexec ' + shlex.join([self.scanner, *arguments]) + ' "$@"\n')
        os.chmod(filename, 0o700)
        return filename

    def _submit(self, name, content):
        return policy.submit_upload(FileStorage(stream=io.BytesIO(content), filename=name),
                                    {'id': self.lab.uid}, self.area)

    def _assert_no_public_contribution(self, name):
        self.assertEqual(FileUpload.query.count(), 0)
        self.assertFalse((self.lab.area_path / name).exists())
        self.assertEqual((self.lab.area_path / 'trusted.txt').read_bytes(), b'TRUSTED')

    def test_clean_file_is_really_scanned_and_can_publish(self):
        body = b'SYNTHETIC CLEAN CLAMAV ACCEPTANCE\n'
        result = scan_path(str(self._payload(content=body)))
        self.assertEqual(result.status, 'clean', result)
        self.assertTrue(scan_result_allows_publish(result), result)
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        record = self._submit('accepted.txt', body).upload
        self.assertTrue(record.is_public)
        self.assertEqual(record.uploader_id, self.lab.uid)
        self.assertEqual(Path(record.file_path).read_bytes(), body)

    def test_eicar_is_detected_and_pending_payload_is_never_published(self):
        # Assemble only here, after setUpClass enforced the disposable Linux lab.
        body = ('X5O!P%@AP[4\\PZX54(P^)7CC)7}$' +
                'EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*').encode('ascii')
        result = self._submit('antivirus-test.txt', body)
        entry = result.entry
        self.assertTrue(result.pending)
        private = Path(entry.quarantine_path)
        with self.assertRaises(policy.UploadError) as caught:
            policy.approve_entry(entry, {'id': self.lab.admin_id})
        self.assertEqual(caught.exception.key, 'files.intake.infected')
        db.session.rollback()
        entry = db.session.get(FileQueueEntry, entry.id)
        self.assertEqual(entry.status, 'pending')
        self.assertIsNone(entry.published_upload_id)
        self.assertEqual(private.read_bytes(), body)
        self._assert_no_public_contribution('antivirus-test.txt')

    def test_absent_scanner_rejects_direct_intake_without_publishing(self):
        os.environ['CLAMSCAN_PATH'] = str(self.lab.root / 'no-such-scanner')
        result = scan_path(str(self._payload()))
        self.assertEqual(result.status, 'unchecked')
        self.assertFalse(scan_result_allows_publish(result))
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        with self.assertRaises(policy.UploadError) as caught:
            self._submit('missing-scanner.txt', b'SYNTHETIC')
        self.assertEqual(caught.exception.key, 'files.intake.scan_unchecked')
        self._assert_no_public_contribution('missing-scanner.txt')
        self.assertFalse(any(path.name.startswith('.intake-')
            for path in (self.lab.root / 'data' / 'file-queue').iterdir()))

    def test_real_scanner_bad_database_is_unchecked_and_keeps_pending_private(self):
        os.environ['CLAMSCAN_PATH'] = self._wrapper(
            '--database=' + str(self.lab.root / 'absent-signature-database'))
        result = scan_path(str(self._payload()))
        self.assertEqual(result.status, 'unchecked', result)
        self.assertFalse(scan_result_allows_publish(result))
        entry = self._submit('scanner-error.txt', b'SYNTHETIC').entry
        private = Path(entry.quarantine_path)
        with self.assertRaises(policy.UploadError) as caught:
            policy.approve_entry(entry, {'id': self.lab.admin_id})
        self.assertEqual(caught.exception.key, 'files.intake.scan_unchecked')
        db.session.rollback()
        self.assertEqual(db.session.get(FileQueueEntry, entry.id).status, 'pending')
        self.assertEqual(private.read_bytes(), b'SYNTHETIC')
        self._assert_no_public_contribution('scanner-error.txt')

    def test_real_scanner_deadline_is_unchecked_and_rejects_publication(self):
        result = scan_path(str(self._payload()), timeout=0.001)
        self.assertEqual(result.status, 'unchecked', result)
        self.assertEqual(result.message, 'scan timed out', result)
        self.assertFalse(scan_result_allows_publish(result))
        self.lab.app.config.update(FILE_MOD_QUEUE_ENABLED=False, CLAMSCAN_TIMEOUT=0.001)
        with self.assertRaises(policy.UploadError) as caught:
            self._submit('scanner-timeout.txt', b'SYNTHETIC')
        self.assertEqual(caught.exception.key, 'files.intake.scan_unchecked')
        self._assert_no_public_contribution('scanner-timeout.txt')

    def test_exceeding_real_scanner_limit_is_not_a_clean_scan(self):
        # Prove the specific ClamAV pitfall with its real binary first:
        # an ordinary non-alerting invocation can return 0 after skipping.
        os.environ['CLAMSCAN_PATH'] = self._wrapper('--max-filesize=1K')
        path = self._payload('over-scanner-limit.txt', b'S' * 2048)
        raw = subprocess.run([os.environ['CLAMSCAN_PATH'], '--no-summary',
            '--infected', '--stdout', str(path)], capture_output=True,
            text=True, timeout=60, check=False)
        print('REAL_CLAMAV_LIMIT_PROBE ' + json.dumps({
            'size': path.stat().st_size, 'max_filesize': '1K',
            'raw_returncode': raw.returncode,
            'raw_stdout': raw.stdout.strip(), 'raw_stderr': raw.stderr.strip()}, sort_keys=True))
        self.assertEqual(raw.returncode, 0, 'Recheck the non-alerting ClamAV limit probe')
        result = scan_path(str(path))
        self.assertNotEqual(result.status, 'clean',
            'ClamAV skipped a file above MaxFileSize: exit 0 must not authorize publication')
        self.assertFalse(scan_result_allows_publish(result), result)
        self.lab.app.config['FILE_MOD_QUEUE_ENABLED'] = False
        with self.assertRaises(policy.UploadError):
            self._submit('over-scanner-limit.txt', path.read_bytes())
        self._assert_no_public_contribution('over-scanner-limit.txt')


class RealClamAVHTTPAcceptanceTests(unittest.TestCase):
    """Compose the real-CSRF web fixture without collecting its other tests."""
    @classmethod
    def setUpClass(cls):
        RealClamAVAcceptanceTests.setUpClass()
        cls.scanner = RealClamAVAcceptanceTests.scanner
        http_fixtures.GKSFileUploadModerationTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        http_fixtures.GKSFileUploadModerationTests.tearDownClass()

    def setUp(self):
        self.lab = http_fixtures.GKSFileUploadModerationTests(
            methodName='test_legacy_gallery_stays_private_until_sysop_approval')
        self.lab.setUp()
        self.addCleanup(self.lab.tearDown)
        # Stop only the clean-result scanner substitute. CSRF, sessions,
        # authorisation, moderation and all storage operations remain real.
        self.lab.scan.stop()
        self.environment = patch.dict(os.environ, {'CLAMSCAN_PATH': self.scanner})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def test_http_csrf_moderation_with_real_clean_scan_then_public_download(self):
        body, name = b'SYNTHETIC REAL CLAMAV HTTP ACCEPTANCE\n', 'real-scan-http.txt'
        response = self.lab._post_upload('gallery', filename=name, content=body)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(FileUpload.query.count(), 0)
        entry = FileQueueEntry.query.one()
        entry_id, author_id = entry.id, self.lab.users['lab_normal']
        private = Path(entry.quarantine_path)
        self.assertEqual(entry.status, 'pending')
        self.assertEqual(entry.user_id, author_id)
        self.assertEqual(private.read_bytes(), body)
        self.assertFalse((self.lab.storage / name).exists())
        raw_route = f'/file-areas/{self.lab.area_id}/{name}'
        for client in (self.lab.anonymous, self.lab.normal):
            response = self.lab._request(client, 'get', '/files/download/1')
            self.assertEqual(response.status_code, 404)
            response.close()
        response = self.lab._request(self.lab.normal, 'get', raw_route)
        self.assertEqual(response.status_code, 404)
        response.close()
        response = self.lab._request(self.lab.anonymous, 'get', raw_route)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/auth/login', response.location)
        self.assertNotIn(body, response.data)
        response.close()
        self.lab.hatch_mock.assert_not_called()

        # _review obtains and sends the application's real signed CSRF token.
        response = self.lab._review(entry_id, 'approve')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(FileUpload.query.count(), 1)
        entry = db.session.get(FileQueueEntry, entry_id)
        record = FileUpload.query.one()
        self.assertEqual(entry.status, 'approved')
        self.assertEqual(entry.published_upload_id, record.id)
        self.assertEqual(entry.user_id, author_id)
        self.assertEqual(record.uploader_id, author_id)
        self.assertTrue(record.is_public)
        self.assertEqual(Path(record.file_path).read_bytes(), body)
        self.assertFalse(private.exists())
        for client in (self.lab.anonymous, self.lab.normal):
            response = self.lab._request(client, 'get', f'/files/download/{record.id}')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, body)
            response.close()
        response = self.lab._request(self.lab.normal, 'get', raw_route)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, body)
        response.close()
        response = self.lab._request(self.lab.anonymous, 'get', raw_route)
        self.assertEqual(response.status_code, 302)
        self.assertIn('/auth/login', response.location)
        self.assertNotIn(body, response.data)
        response.close()


if __name__ == '__main__':
    unittest.main()
