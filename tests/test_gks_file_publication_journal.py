"""Synthetic intent-marker durability, confinement and process-crash tests.

All paths, SQLite rows and subprocess workspaces are disposable. The child
exits during an uncommitted synthetic mutation, without an external service.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from anetbbs.features import file_publication_journal as journal


class PublicationJournalTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix='gks-publication-journal-')
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.private = self.root / 'private'
        self.private.mkdir(mode=0o700)
        self.public = self.root / 'public'
        self.public.mkdir()

    def begin(self, **metadata):
        return Path(journal.begin_journal(str(self.private), str(self.public), metadata))

    def pending(self):
        return journal.unfinished_journal(str(self.private), str(self.public))

    def end(self):
        return journal.end_journal(str(self.private), str(self.public))

    def test_begin_is_private_exclusive_and_contains_bound_metadata(self):
        self.assertFalse(self.pending())
        marker = self.begin(operation='publish', queue_id=123)
        public = os.path.normcase(os.path.realpath(self.public))
        digest = hashlib.sha256(public.encode('utf-8', errors='surrogatepass')).hexdigest()
        self.assertEqual(marker, self.private / ('.publication-' + digest + '.json'))
        self.assertTrue(self.pending())
        self.assertEqual(json.loads(marker.read_bytes()), {
            'version': 1, 'directory': public,
            'metadata': {'operation': 'publish', 'queue_id': 123}})
        if os.name == 'posix':
            self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o600)

    def test_existing_marker_is_never_overwritten(self):
        marker = self.begin(operation='original')
        content = marker.read_bytes()
        with self.assertRaises(FileExistsError):
            self.begin(operation='overwrite-attempt')
        self.assertEqual(marker.read_bytes(), content)
        self.assertTrue(self.pending())

    def test_end_flushes_directory_and_removes_marker(self):
        marker = self.begin(operation='publish')
        with patch.object(journal, '_fsync_directory', wraps=journal._fsync_directory) as flush:
            self.assertIsNone(self.end())
        flush.assert_called_once_with(self.private)
        self.assertFalse(marker.exists())
        self.assertFalse(self.pending())

    def test_distinct_public_directories_have_independent_markers(self):
        first = self.begin(operation='first')
        other = self.root / 'other'
        other.mkdir()
        self.assertFalse(journal.unfinished_journal(self.private, other))
        second = Path(journal.begin_journal(self.private, other, {'operation': 'other'}))
        self.assertNotEqual(first, second)
        self.end()
        self.assertFalse(self.pending())
        self.assertTrue(journal.unfinished_journal(self.private, other))

    def test_bad_metadata_does_not_create_a_marker(self):
        for metadata, exception in ((None, TypeError), ({'bad': object()}, TypeError),
                                    ({'nan': float('nan')}, ValueError),
                                    ({'large': 'x' * (512 * 1024)}, ValueError)):
            with self.subTest(kind=str(metadata)[:30]):
                with self.assertRaises(exception):
                    journal.begin_journal(self.private, self.public, metadata)
                self.assertFalse(self.pending())

    def test_relative_private_or_public_path_is_rejected(self):
        with self.assertRaises(OSError):
            journal.begin_journal('relative-private', self.public, {})
        with self.assertRaises(OSError):
            journal.begin_journal(self.private, 'relative-public', {})
        self.assertFalse(self.pending())

    def test_private_directory_resolving_elsewhere_is_rejected_before_write(self):
        original = os.path.realpath
        outside = self.root / 'outside'
        outside.mkdir(mode=0o700)
        with patch.object(journal.os.path, 'realpath', side_effect=lambda path:
                str(outside) if str(path) == str(self.private) else original(path)):
            with self.assertRaises(OSError):
                self.begin(operation='unsafe')
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(list(self.private.iterdir()), [])

    def test_partial_marker_after_file_fsync_failure_blocks_access(self):
        with patch.object(journal.os, 'fsync', side_effect=OSError('Synthetic file fsync failure')):
            with self.assertRaisesRegex(OSError, 'Synthetic file fsync'):
                self.begin(operation='publish')
        self.assertTrue(self.pending())
        self.assertEqual(len(list(self.private.iterdir())), 1)

    def test_marker_after_directory_fsync_failure_blocks_access(self):
        with patch.object(journal, '_fsync_directory', side_effect=OSError('Synthetic directory fsync failure')):
            with self.assertRaisesRegex(OSError, 'Synthetic directory fsync'):
                self.begin(operation='publish')
        self.assertTrue(self.pending())
        self.assertEqual(len(list(self.private.iterdir())), 1)

    def test_corrupt_marker_is_pending_and_cannot_be_automatically_cleared(self):
        marker = self.begin(operation='publish')
        marker.write_bytes(b'partially written JSON')
        self.assertTrue(self.pending())
        with self.assertRaises(OSError):
            self.end()
        self.assertEqual(marker.read_bytes(), b'partially written JSON')

    def test_wrong_directory_marker_cannot_be_cleared(self):
        marker = self.begin(operation='publish')
        content = json.loads(marker.read_bytes())
        content['directory'] = str(self.root / 'unrelated')
        marker.write_text(json.dumps(content), encoding='utf-8')
        self.assertTrue(self.pending())
        with self.assertRaises(OSError):
            self.end()
        self.assertTrue(marker.exists())

    def test_nonregular_marker_cannot_be_cleared(self):
        marker = self.begin(operation='publish')
        marker.unlink()
        marker.mkdir()
        self.assertTrue(self.pending())
        with self.assertRaises(OSError):
            self.end()
        self.assertTrue(marker.is_dir())

    def test_unlink_failure_retains_marker(self):
        marker = self.begin(operation='publish')
        with patch.object(journal.os, 'unlink', side_effect=OSError('Synthetic unlink failure')):
            with self.assertRaisesRegex(OSError, 'Synthetic unlink failure'):
                self.end()
        self.assertTrue(marker.is_file())
        self.assertTrue(self.pending())

    def test_failed_end_directory_fsync_restores_visible_marker_before_raising(self):
        marker = self.begin(operation='publish')
        content = marker.read_bytes()
        with patch.object(journal, '_fsync_directory', side_effect=[
                OSError('Synthetic end fsync failure'), None]):
            with self.assertRaisesRegex(OSError, 'Synthetic end fsync failure'):
                self.end()
        self.assertEqual(marker.read_bytes(), content)
        self.assertTrue(self.pending())
        self.end()
        self.assertFalse(self.pending())

    def test_missing_marker_is_not_reported_as_successful_recovery(self):
        with self.assertRaises(FileNotFoundError):
            self.end()

    def test_crash_during_uncommitted_mutation_leaves_marker_for_manual_recovery(self):
        database = self.root / 'synthetic.sqlite3'
        with closing(sqlite3.connect(database)) as connection:
            connection.execute('CREATE TABLE queue(status TEXT)')
            connection.execute("INSERT INTO queue VALUES ('pending')")
            connection.commit()
        code = '''
import os, pathlib, sqlite3, sys
from anetbbs.features.file_publication_journal import begin_journal
private, public, database = map(pathlib.Path, sys.argv[1:])
connection = sqlite3.connect(database)
connection.execute('BEGIN IMMEDIATE')
begin_journal(private, public, {'operation': 'synthetic-crash'})
(public / 'synthetic-public.txt').write_bytes(b'SYNTHETIC UNCOMMITTED PUBLICATION')
connection.execute("UPDATE queue SET status='approved'")
os._exit(73)
'''
        process = subprocess.run([sys.executable, '-c', code, str(self.private),
            str(self.public), str(database)], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, timeout=10, check=False)
        self.assertEqual(process.returncode, 73, process.stderr)
        with closing(sqlite3.connect(database)) as connection:
            self.assertEqual(connection.execute('SELECT status FROM queue').fetchall(), [('pending',)])
        self.assertEqual((self.public / 'synthetic-public.txt').read_bytes(),
                         b'SYNTHETIC UNCOMMITTED PUBLICATION')
        self.assertTrue(self.pending())


if __name__ == '__main__':
    unittest.main()
