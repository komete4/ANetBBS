"""Synthetic command-dispatch checks; no FTP server or socket is opened."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from flask import Flask
from pyftpdlib.handlers import FTPHandler

from anetbbs.ftp.server import AnetbbsFTPHandler


class GKSFileFTPFenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='gks-ftp-fence-')
        self.root = Path(self.temp.name)
        self.app = Flask(__name__)
        self.app.config.update(FILE_UPLOADS_ENABLED=True,
                               FILE_MOD_QUEUE_ENABLED=False,
                               FILE_SCAN_REQUIRE_CLEAN=False)
        # Exercise the real command overrides without starting pyftpdlib's
        # network event loop. A base handler is the filesystem boundary.
        self.handler = object.__new__(AnetbbsFTPHandler)
        self.handler.app = self.app
        self.handler._qwk_node_id = None
        self.handler._bbs_user_id = 1
        self.handler.username = 'synthetic-human'
        self.handler._restart_position = 0
        self.handler.respond = Mock()
        self.handler._session_user = Mock(return_value=Mock(is_admin=True))
        self.last_path = self.root / 'new.txt'

    def tearDown(self):
        self.temp.cleanup()

    def _command(self, command):
        path = self.last_path

        def write(_handler, file, mode='w'):
            Path(file).write_bytes(b'Synthetic FTP content')
            return file

        def unique(_handler, line):
            path.write_bytes(b'Synthetic unique content')
            return str(path)

        with patch.object(FTPHandler, 'ftp_STOR', autospec=True, side_effect=write) as stor, \
                patch.object(FTPHandler, 'ftp_STOU', autospec=True, side_effect=unique) as stou:
            result = getattr(self.handler, 'ftp_' + command)(str(path))
            return result, stor.call_count + stou.call_count

    def test_each_restrictive_policy_blocks_stor_appe_stou_before_filesystem(self):
        for key, value in (('FILE_UPLOADS_ENABLED', False),
                            ('FILE_MOD_QUEUE_ENABLED', True),
                            ('FILE_SCAN_REQUIRE_CLEAN', True),
                            ('FILE_MOD_QUEUE_ENABLED', 'true')):
            for command in ('STOR', 'APPE', 'STOU'):
                with self.subTest(policy=key, value=value, command=command):
                    self.app.config.update(FILE_UPLOADS_ENABLED=True,
                                           FILE_MOD_QUEUE_ENABLED=False,
                                           FILE_SCAN_REQUIRE_CLEAN=False)
                    self.app.config[key] = value
                    self.handler.respond.reset_mock()
                    _, calls = self._command(command)
                    self.assertEqual(calls, 0)
                    self.assertFalse(self.last_path.exists())
                    self.assertEqual(list(self.root.iterdir()), [])
                    self.handler.respond.assert_called_once()
                    self.assertTrue(self.handler.respond.call_args.args[0].startswith('550 '))

    def test_existing_published_file_is_not_opened_or_truncated(self):
        self.last_path.write_bytes(b'Trusted original')
        self.app.config['FILE_SCAN_REQUIRE_CLEAN'] = True
        for command in ('STOR', 'APPE', 'STOU'):
            with self.subTest(command=command):
                _, calls = self._command(command)
                self.assertEqual(calls, 0)
                self.assertEqual(self.last_path.read_bytes(), b'Trusted original')

    def test_sysop_identity_does_not_bypass_strict_policy(self):
        self.app.config['FILE_SCAN_REQUIRE_CLEAN'] = True
        _, calls = self._command('STOR')
        self.assertEqual(calls, 0)
        self.assertFalse(self.last_path.exists())

    def test_qwk_nodes_retain_their_independent_packet_upload_path(self):
        self.handler._qwk_node_id = 42
        self.app.config.update(FILE_UPLOADS_ENABLED=False,
                               FILE_MOD_QUEUE_ENABLED=True,
                               FILE_SCAN_REQUIRE_CLEAN=True)
        for command in ('STOR', 'APPE', 'STOU'):
            with self.subTest(command=command):
                if self.last_path.exists():
                    self.last_path.unlink()
                _, calls = self._command(command)
                self.assertEqual(calls, 1)
                self.assertTrue(self.last_path.is_file())

    def test_explicit_legacy_policy_keeps_permitted_upload_path(self):
        self.handler._session_user.return_value.is_admin = False
        self.app.config.update(FILE_MOD_QUEUE_ENABLED='false',
                               FILE_SCAN_REQUIRE_CLEAN='false')
        for command in ('STOR', 'APPE', 'STOU'):
            with self.subTest(command=command):
                if self.last_path.exists():
                    self.last_path.unlink()
                _, calls = self._command(command)
                self.assertEqual(calls, 1)
                self.assertTrue(self.last_path.is_file())

    def test_policy_is_read_again_for_an_established_session(self):
        _, calls = self._command('STOR')
        self.assertEqual(calls, 1)
        self.last_path.unlink()
        self.app.config['FILE_MOD_QUEUE_ENABLED'] = 'true'
        _, calls = self._command('STOR')
        self.assertEqual(calls, 0)
        self.assertFalse(self.last_path.exists())

    def test_no_app_uses_fail_closed_default_without_disabling_qwk(self):
        self.handler.app = None
        with patch.dict(os.environ, {'FILE_UPLOADS_ENABLED': 'true',
                                     'FILE_MOD_QUEUE_ENABLED': 'false'}):
            os.environ.pop('FILE_SCAN_REQUIRE_CLEAN', None)
            _, calls = self._command('STOR')
        self.assertEqual(calls, 0)
        self.assertFalse(self.last_path.exists())


if __name__ == '__main__':
    unittest.main()
