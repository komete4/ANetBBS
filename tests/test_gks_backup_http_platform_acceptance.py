"""Run unchanged on Windows and Linux; use only disposable synthetic state.

The HTTP snapshot must work, include committed WAL transactions, and be
restorable without the live DB or its WAL. A platform defect is a failure,
not a skip or a weaker status expectation.
"""
from contextlib import closing
from pathlib import Path
import sqlite3
import unittest

from tests import test_gks_file_upload_moderation as fixtures


class GKSBackupHTTPPlatformTests(unittest.TestCase):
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

    def test_http_backup_restores_committed_wal_and_synthetic_accounts_offline(self):
        from anetbbs.models import db
        source = Path(db.engine.url.database)
        with closing(sqlite3.connect(source, isolation_level=None, timeout=0)) as writer:
            writer.execute('PRAGMA wal_autocheckpoint=0')
            self.assertEqual(writer.execute('PRAGMA journal_mode').fetchone()[0], 'wal')
            writer.execute('CREATE TABLE gks_backup_probe '
                           '(id INTEGER PRIMARY KEY, value TEXT NOT NULL)')
            writer.execute('INSERT INTO gks_backup_probe VALUES (1, ?)', ('synthetic baseline',))
            self.assertEqual(writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone(), (0, 0, 0))
            with closing(sqlite3.connect(source, isolation_level=None, timeout=0)) as reader:
                reader.execute('BEGIN')
                self.assertEqual(reader.execute('SELECT * FROM gks_backup_probe').fetchall(),
                                 [(1, 'synthetic baseline')])
                writer.execute('INSERT INTO gks_backup_probe VALUES (2, ?)',
                               ('Español: niño, café y archivo — WAL committed',))
                checkpoint = writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                self.assertEqual(checkpoint[0], 1)
                self.assertGreater(checkpoint[1], checkpoint[2])
                response = self.lab._request(self.lab.sysop, 'get', '/admin/db-backup')
                try:
                    self.assertEqual(response.status_code, 200,
                        f'Authenticated snapshot failed; redirect={response.location!r}')
                    self.assertEqual(response.mimetype, 'application/octet-stream')
                    self.assertIn('attachment;', response.headers['Content-Disposition'])
                    content = response.data
                finally:
                    response.close()
        # The restore directory contains only the bytes downloaded over
        # HTTP. immutable=1 forbids recovering data from any WAL sidecar.
        restore_dir = self.lab.case / 'offline-backup-restore'
        restore_dir.mkdir()
        restored_path = restore_dir / 'restored.db'
        restored_path.write_bytes(content)
        with closing(sqlite3.connect(restored_path.as_uri() + '?mode=ro&immutable=1',
                                     uri=True)) as restored:
            self.assertEqual(restored.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
            self.assertEqual(restored.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(restored.execute(
                'SELECT * FROM gks_backup_probe ORDER BY id').fetchall(), [
                    (1, 'synthetic baseline'),
                    (2, 'Español: niño, café y archivo — WAL committed')])
            self.assertEqual(dict(restored.execute('SELECT username, id FROM users').fetchall()),
                             self.lab.users)
        self.assertEqual(list(restore_dir.iterdir()), [restored_path])

    def test_backup_http_remains_restricted_to_sysop(self):
        for client, expected in ((self.lab.anonymous, 302), (self.lab.normal, 403)):
            with self.subTest(expected=expected):
                response = self.lab._request(client, 'get', '/admin/db-backup')
                try:
                    self.assertEqual(response.status_code, expected)
                    self.assertNotIn('Content-Disposition', response.headers)
                    self.assertFalse(response.data.startswith(b'SQLite format 3\0'))
                finally:
                    response.close()
