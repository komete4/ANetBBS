"""An old queue must fail startup before any permissive schema sweep runs."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class FileQueueStartupGuardTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'synthetic-old-queue.db'
        with closing(sqlite3.connect(self.path)) as connection:
            connection.executescript("""
                CREATE TABLE users(id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE file_areas(id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE file_uploads(id INTEGER PRIMARY KEY, name TEXT);
                INSERT INTO users VALUES (1,'synthetic contributor');
                INSERT INTO file_areas VALUES (10,'synthetic area');
                CREATE TABLE file_queue (
                    id INTEGER NOT NULL PRIMARY KEY,
                    file_area_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    filename VARCHAR(255) NOT NULL,
                    quarantine_path VARCHAR(500) NOT NULL,
                    description TEXT, size_bytes BIGINT, status VARCHAR(16),
                    reviewed_by_id INTEGER, reviewed_at DATETIME,
                    rejection_reason TEXT, created_at DATETIME NOT NULL,
                    FOREIGN KEY(file_area_id) REFERENCES file_areas(id),
                    FOREIGN KEY(user_id) REFERENCES users(id),
                    FOREIGN KEY(reviewed_by_id) REFERENCES users(id)
                );
                INSERT INTO file_queue(id,file_area_id,user_id,filename,quarantine_path,
                                       size_bytes,status,created_at)
                    VALUES (1,10,1,'synthetic.txt','/private/synthetic.txt',7,'pending','2026-11-29');
                CREATE INDEX synthetic_queue_status ON file_queue(status);
            """)
            connection.commit()

    def snapshot(self):
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)) as connection:
            schema = connection.execute(
                'SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name').fetchall()
            rows = connection.execute('SELECT * FROM file_queue ORDER BY id').fetchall()
            self.assertEqual(connection.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
            self.assertEqual(connection.execute('PRAGMA foreign_key_check').fetchall(), [])
        return hashlib.sha256(self.path.read_bytes()).hexdigest(), schema, rows

    def assert_startup_refused_without_writes(self, *, one_shot=False):
        import anetbbs.config as config
        from anetbbs import web_app
        from anetbbs.models import db

        before = self.snapshot()
        environment = {'ANETBBS_SCHEMA_MIGRATE_ONLY': '1'} if one_shot else {}
        with patch.object(config.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                          'sqlite:///' + str(self.path)), \
                patch.object(config.TestingConfig, 'FILE_UPLOADS_ENABLED', False), \
                patch.dict(os.environ, environment), \
                patch.object(web_app, '_lightweight_migrate') as sweep, \
                patch.object(db, 'create_all') as create_all:
            if not one_shot:
                os.environ.pop('ANETBBS_SCHEMA_MIGRATE_ONLY', None)
            with self.assertRaisesRegex(RuntimeError, 'explicit offline migration'):
                web_app.create_app('testing')
        sweep.assert_not_called()
        create_all.assert_not_called()
        self.assertEqual(self.snapshot(), before)
        self.assertFalse((self.path.parent / '.file-queue-migration-backups').exists())

    def test_old_queue_is_refused_before_any_automatic_schema_change(self):
        self.assert_startup_refused_without_writes()

    def test_one_shot_app_mode_does_not_bypass_the_guard(self):
        self.assert_startup_refused_without_writes(one_shot=True)

    def test_partially_added_column_is_also_refused_without_writes(self):
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute('ALTER TABLE file_queue ADD COLUMN published_upload_id INTEGER')
            connection.commit()
        self.assert_startup_refused_without_writes()

    def test_relative_sqlite_uri_is_resolved_from_the_flask_instance_path(self):
        from anetbbs.features.file_queue_schema import check_file_queue_startup

        before = self.snapshot()
        with self.assertRaisesRegex(RuntimeError, 'explicit offline migration'):
            check_file_queue_startup('sqlite:///' + self.path.name, str(self.path.parent))
        self.assertEqual(self.snapshot(), before)

    def test_current_queue_preflight_is_read_only_too(self):
        from anetbbs.features.file_queue_schema import (
            check_file_queue_startup, migrate_file_queue_sqlite,
        )

        migrate_file_queue_sqlite(self.path, offline_confirmed=True)
        before = self.snapshot()
        self.assertTrue(check_file_queue_startup('sqlite:///' + str(self.path), str(self.path.parent)))
        self.assertEqual(self.snapshot(), before)


if __name__ == '__main__':
    unittest.main()
