"""Offline queue migration acceptance using synthetic SQLite databases only."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from anetbbs.features import file_queue_schema as migration  # noqa: E402


OLD_QUEUE_SQL = """
CREATE TABLE file_queue (
 id INTEGER NOT NULL PRIMARY KEY,
 file_area_id INTEGER NOT NULL,
 user_id INTEGER NOT NULL,
 filename VARCHAR(255) NOT NULL,
 quarantine_path VARCHAR(500) NOT NULL,
 description TEXT,
 size_bytes BIGINT,
 status VARCHAR(16),
 reviewed_by_id INTEGER,
 reviewed_at DATETIME,
 rejection_reason TEXT,
 created_at DATETIME NOT NULL,
 FOREIGN KEY(file_area_id) REFERENCES file_areas(id),
 FOREIGN KEY(user_id) REFERENCES users(id),
 FOREIGN KEY(reviewed_by_id) REFERENCES users(id)
)
"""


class FileQueueSchemaTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'synthetic.db'
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript("""
                PRAGMA foreign_keys=ON;
                PRAGMA user_version=77;
                CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE file_areas(id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE file_uploads(id INTEGER PRIMARY KEY, filename TEXT);
                CREATE TABLE marker(value TEXT);
                CREATE TABLE decisions(queue_id INTEGER, status TEXT);
                INSERT INTO users VALUES (1,'synthetic author'),(2,'synthetic reviewer');
                INSERT INTO file_areas VALUES (10,'synthetic area');
                INSERT INTO file_uploads VALUES (100,'existing.txt');
                INSERT INTO marker VALUES ('original');
            """)
            connection.execute(OLD_QUEUE_SQL)
            connection.executescript("""
                CREATE INDEX ix_file_queue_file_area_id ON file_queue(file_area_id);
                CREATE INDEX ix_file_queue_user_id ON file_queue(user_id);
                CREATE INDEX ix_file_queue_status ON file_queue(status);
                CREATE INDEX ix_file_queue_created_at ON file_queue(created_at);
                CREATE INDEX custom_pending_names ON file_queue(filename COLLATE NOCASE)
                    WHERE status='pending';
                CREATE TRIGGER record_decision AFTER UPDATE OF status ON file_queue
                    BEGIN INSERT INTO decisions VALUES (NEW.id,NEW.status); END;
                CREATE VIEW queue_titles AS SELECT id,filename FROM file_queue;
                CREATE TABLE queue_links(id INTEGER PRIMARY KEY, queue_id INTEGER
                    REFERENCES file_queue(id) ON DELETE CASCADE);
            """)
            connection.executemany(
                'INSERT INTO file_queue VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', [
                    (1, 10, 1, 'pending.txt', '/synthetic/private/pending.txt',
                     'pending description', 7, 'pending', None, None, None, '2026-11-29'),
                    (2, 10, 1, 'approved.txt', '/synthetic/private/approved.txt',
                     'approved description', 8, 'approved', 2, '2026-11-29', None, '2026-11-28'),
                    (3, 10, 1, 'rejected.txt', '/synthetic/private/rejected.txt',
                     'rejected description', 9, 'rejected', 2, '2026-11-29', 'synthetic reason', '2026-11-28'),
                ])
            connection.execute('INSERT INTO queue_links VALUES (1,2)')
            connection.commit()
        self.original = self.snapshot()

    def snapshot(self):
        with closing(sqlite3.connect(self.path)) as connection:
            columns = [row[1] for row in connection.execute('PRAGMA table_info(file_queue)')]
            return {
                'columns': columns,
                'rows': connection.execute('SELECT * FROM file_queue ORDER BY id').fetchall(),
                'schema': connection.execute(
                    'SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name').fetchall(),
                'links': connection.execute('SELECT * FROM queue_links').fetchall(),
                'users': connection.execute('SELECT * FROM users ORDER BY id').fetchall(),
                'decisions': connection.execute('SELECT * FROM decisions').fetchall(),
                'marker': connection.execute('SELECT * FROM marker').fetchall(),
                'user_version': connection.execute('PRAGMA user_version').fetchone(),
            }

    def migrate(self, **kwargs):
        return migration.migrate_file_queue_sqlite(self.path, offline_confirmed=True, **kwargs)

    def backups(self):
        return list(self.path.parent.glob('.file-queue-migration-backups/*.sqlite3.bak'))

    def assert_original_queue(self):
        snapshot = self.snapshot()
        for name in ('columns', 'rows', 'schema', 'links', 'users', 'decisions', 'user_version'):
            self.assertEqual(snapshot[name], self.original[name], name)

    def test_migration_preserves_rows_authorship_indexes_triggers_views_and_foreign_keys(self):
        result = self.migrate()
        self.assertTrue(result['changed'])
        snapshot = self.snapshot()
        self.assertEqual(snapshot['rows'], [row + (None,) for row in self.original['rows']])
        for name in ('links', 'users', 'decisions', 'marker', 'user_version'):
            self.assertEqual(snapshot[name], self.original[name], name)
        expected_objects = {(row[0], row[1]): row[3] for row in self.original['schema']
                            if row[0] in ('index', 'trigger', 'view')}
        actual_objects = {(row[0], row[1]): row[3] for row in snapshot['schema']}
        for key, sql in expected_objects.items():
            self.assertEqual(actual_objects[key], sql, key)
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(connection.execute('SELECT * FROM queue_titles ORDER BY id').fetchall(),
                             [(1, 'pending.txt'), (2, 'approved.txt'), (3, 'rejected.txt')])
            connection.execute("UPDATE file_queue SET status='approved' WHERE id=1")
            self.assertEqual(connection.execute('SELECT * FROM decisions').fetchall(), [(1, 'approved')])
            connection.commit()

    def test_backup_is_verified_complete_and_still_has_original_schema(self):
        result = self.migrate()
        backup = Path(result['backup_path'])
        self.assertEqual(hashlib.sha256(backup.read_bytes()).hexdigest(), result['backup_sha256'])
        with closing(sqlite3.connect(backup)) as connection:
            self.assertEqual(connection.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(connection.execute('SELECT * FROM file_queue ORDER BY id').fetchall(),
                             self.original['rows'])
            self.assertEqual(connection.execute('SELECT * FROM users ORDER BY id').fetchall(),
                             self.original['users'])
            area = next(row for row in connection.execute('PRAGMA table_info(file_queue)')
                        if row[1] == 'file_area_id')
            self.assertEqual(area[3], 1)
        if os.name == 'posix':
            self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
            self.assertEqual(backup.parent.stat().st_mode & 0o777, 0o700)

    def test_gallery_area_is_nullable_and_published_upload_reference_is_unique(self):
        self.migrate()
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute('PRAGMA foreign_keys=ON')
            connection.execute('UPDATE file_queue SET file_area_id=NULL,published_upload_id=100 WHERE id=2')
            connection.commit()
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute('UPDATE file_queue SET published_upload_id=100 WHERE id=1')
            connection.rollback()
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute('UPDATE file_queue SET published_upload_id=999 WHERE id=1')
            connection.rollback()
            self.assertEqual(connection.execute('SELECT file_area_id,published_upload_id FROM file_queue WHERE id=2').fetchone(),
                             (None, 100))

    def test_migration_is_idempotent_without_an_extra_backup(self):
        self.migrate()
        snapshot = self.snapshot()
        backups = self.backups()
        self.assertEqual(self.migrate(), {'changed': False, 'backup_path': None, 'backup_sha256': None})
        self.assertEqual(self.snapshot(), snapshot)
        self.assertEqual(self.backups(), backups)

    def test_explicit_offline_confirmation_is_required(self):
        with self.assertRaises(migration.FileQueueMigrationError):
            migration.migrate_file_queue_sqlite(self.path)
        self.assert_original_queue()
        self.assertEqual(self.backups(), [])

    def test_relative_path_is_rejected(self):
        with self.assertRaises(migration.FileQueueMigrationError):
            migration.migrate_file_queue_sqlite('synthetic.db', offline_confirmed=True)
        self.assert_original_queue()

    def test_unknown_column_is_rejected_before_any_schema_change(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute('ALTER TABLE file_queue ADD COLUMN unknown_private_field TEXT')
            connection.commit()
        before = self.snapshot()
        with self.assertRaises(migration.FileQueueMigrationError):
            self.migrate()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.backups(), [])

    def test_existing_foreign_key_violation_is_not_hidden(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute('UPDATE file_queue SET user_id=999 WHERE id=1')
            connection.commit()
        before = self.snapshot()
        with self.assertRaises(migration.FileQueueMigrationError):
            self.migrate()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.backups(), [])

    def test_backup_failure_leaves_the_original_database_unchanged(self):
        with patch.object(migration, '_backup_database', side_effect=OSError('synthetic backup failure')):
            with self.assertRaises(migration.FileQueueMigrationError):
                self.migrate()
        self.assert_original_queue()

    def test_failure_after_rebuild_rolls_back_all_schema_and_data_changes(self):
        apply = migration._apply_migration

        def fail_after_rebuild(connection):
            apply(connection)
            raise sqlite3.OperationalError('synthetic failure after rebuilding')

        with patch.object(migration, '_apply_migration', side_effect=fail_after_rebuild):
            with self.assertRaises(migration.FileQueueMigrationError):
                self.migrate()
        self.assert_original_queue()
        self.assertEqual(len(self.backups()), 1)

    def test_concurrent_commit_after_backup_causes_refusal_without_losing_it(self):
        begin = migration._begin_exclusive

        def concurrent_commit(connection):
            with closing(sqlite3.connect(self.path)) as writer:
                writer.execute("UPDATE marker SET value='concurrent synthetic commit'")
                writer.commit()
            begin(connection)

        with patch.object(migration, '_begin_exclusive', side_effect=concurrent_commit):
            with self.assertRaisesRegex(migration.FileQueueMigrationError, 'changed since backup'):
                self.migrate()
        self.assert_original_queue()
        self.assertEqual(self.snapshot()['marker'], [('concurrent synthetic commit',)])

    def test_busy_writer_causes_refusal_without_migrating(self):
        with closing(sqlite3.connect(self.path)) as writer:
            writer.execute('BEGIN IMMEDIATE')
            try:
                with self.assertRaises(migration.FileQueueMigrationError):
                    self.migrate(timeout=0.02)
            finally:
                writer.rollback()
        self.assert_original_queue()

    def test_wal_backup_includes_committed_pages(self):
        with closing(sqlite3.connect(self.path)) as connection:
            self.assertEqual(connection.execute('PRAGMA journal_mode=WAL').fetchone(), ('wal',))
            connection.execute("UPDATE marker SET value='synthetic WAL content'")
            connection.commit()
            result = self.migrate()
            with closing(sqlite3.connect(result['backup_path'])) as backup:
                self.assertEqual(backup.execute('SELECT * FROM marker').fetchall(), [('synthetic WAL content',)])
        self.assertEqual(self.snapshot()['marker'], [('synthetic WAL content',)])

    def test_autoincrement_high_water_mark_survives_the_rebuild(self):
        path = Path(self.folder.name) / 'synthetic-autoincrement.db'
        with closing(sqlite3.connect(path)) as connection:
            connection.executescript("""
                CREATE TABLE users(id INTEGER PRIMARY KEY);
                CREATE TABLE file_areas(id INTEGER PRIMARY KEY);
                CREATE TABLE file_uploads(id INTEGER PRIMARY KEY);
                INSERT INTO users VALUES (1),(2);
                INSERT INTO file_areas VALUES (10);
            """)
            connection.execute(OLD_QUEUE_SQL.replace('id INTEGER NOT NULL PRIMARY KEY,',
                                                     'id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,'))
            connection.executemany('INSERT INTO file_queue VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', self.original['rows'])
            high_row = (99,) + self.original['rows'][0][1:]
            connection.execute('INSERT INTO file_queue VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', high_row)
            connection.execute('DELETE FROM file_queue WHERE id=99')
            connection.commit()
        migration.migrate_file_queue_sqlite(path, offline_confirmed=True)
        with closing(sqlite3.connect(path)) as connection:
            row = self.original['rows'][0][1:]
            cursor = connection.execute(
                'INSERT INTO file_queue(file_area_id,user_id,filename,quarantine_path,description,'
                'size_bytes,status,reviewed_by_id,reviewed_at,rejection_reason,created_at) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?)', row)
            self.assertEqual(cursor.lastrowid, 100)
            connection.commit()

    def test_current_model_creates_the_final_schema_without_a_migration(self):
        from sqlalchemy import create_engine
        from anetbbs.models import db, FileQueueEntry

        self.assertTrue(FileQueueEntry.__table__.c.file_area_id.nullable)
        column = FileQueueEntry.__table__.c.published_upload_id
        self.assertTrue(column.nullable)
        self.assertEqual({key.target_fullname for key in column.foreign_keys}, {'file_uploads.id'})
        path = Path(self.folder.name) / 'synthetic-current-model.db'
        engine = create_engine('sqlite:///' + str(path))
        try:
            db.metadata.create_all(engine)
        finally:
            engine.dispose()
        result = migration.migrate_file_queue_sqlite(path, offline_confirmed=True)
        self.assertFalse(result['changed'])
        self.assertIsNone(result['backup_path'])

    def test_partially_added_column_without_its_constraints_requires_review(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute('ALTER TABLE file_queue ADD COLUMN published_upload_id INTEGER')
            connection.commit()
        before = self.snapshot()
        with self.assertRaises(migration.FileQueueMigrationError):
            self.migrate()
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.backups(), [])

    def test_cli_requires_offline_confirmation(self):
        command = [sys.executable, '-m', 'anetbbs.features.file_queue_schema', '--database', str(self.path)]
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assert_original_queue()
        self.assertEqual(self.backups(), [])

    def test_cli_returns_only_backup_metadata(self):
        command = [sys.executable, '-m', 'anetbbs.features.file_queue_schema', '--database', str(self.path), '--offline-confirmed']
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        metadata = json.loads(result.stdout)
        self.assertTrue(metadata['changed'])
        self.assertEqual(set(metadata), {'changed', 'backup_path', 'backup_sha256'})


if __name__ == '__main__':
    unittest.main()
