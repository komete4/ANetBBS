"""Regressions: natural IRC reader completion, no application DB."""
import json
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from anetbbs.web.irc_web import _IrcSession


class IrcQuitWakeupTests(unittest.TestCase):
    def session(self):
        value = _IrcSession('quit-wakeup', 'irc.example.com', 6667, False,
                            'tester', 'tester', 'Tester')
        value.sock = Mock(spec=['sendall', 'shutdown', 'close'])
        value.connected = True
        return value

    def test_native_or_tls_shutdown_error_still_closes_and_cleans_cert(self):
        for error in (OSError('already closed'), ssl.SSLError('TLS already closed')):
            with self.subTest(error=type(error).__name__):
                session = self.session()
                session.sock.shutdown.side_effect = error
                with patch.object(session, '_cleanup_temp_cert') as cleanup:
                    session.quit()
                session.sock.shutdown.assert_called_once_with(socket.SHUT_RDWR)
                session.sock.close.assert_called_once_with()
                cleanup.assert_called_once_with()
                self.assertFalse(session.connected)

    def test_close_error_and_repeated_quit_preserve_idempotent_cleanup(self):
        session = self.session()
        session.sock.close.side_effect = OSError('already closed')
        with patch.object(session, '_cleanup_temp_cert') as cleanup:
            session.quit()
            session.quit()
        session.sock.sendall.assert_called_once_with(b'QUIT :Goodbye\r\n')
        session.sock.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        session.sock.close.assert_called_once_with()
        self.assertEqual(cleanup.call_count, 2)
        self.assertFalse(session.connected)

    @unittest.skipUnless(sys.platform.startswith('linux'), 'native Eventlet deployment is Linux')
    def test_real_green_reader_finishes_before_peer_cleanup(self):
        result = subprocess.run([sys.executable, '-B', '-c', GREEN_READER],
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, timeout=15, check=True)
        observed = json.loads(result.stdout)
        self.assertTrue(observed['hub_reader_before_quit'])
        self.assertTrue(observed['peer_still_open'])
        self.assertTrue(observed['reader_dead_before_peer_cleanup'])
        self.assertTrue(observed['session_removed_by_reader_finally'])
        self.assertTrue(observed['scrollback_removed_by_reader_finally'])
        self.assertTrue(observed['disconnect_emitted_by_reader_finally'])
        self.assertTrue(observed['temporary_cert_directory_removed'])


GREEN_READER = r'''
import eventlet
eventlet.monkey_patch()
import json
from pathlib import Path
import socket
import tempfile
from eventlet import hubs, patcher
from unittest.mock import patch
from anetbbs.web import irc_web

clock = patcher.original('time').monotonic
listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.bind(('127.0.0.1', 0)); listener.listen(1)
peer = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
peer.connect(listener.getsockname())
reader, _ = listener.accept(); listener.close()
reader.settimeout(None)
assert type(reader).__module__ == 'eventlet.greenio.base'
session = irc_web._IrcSession('green-quit', 'fixture.invalid', 6667, False,
                              'tester', 'tester', 'Tester', user_id=987654)
session.sock, session.connected = reader, True
certificate = Path(tempfile.mkdtemp(prefix='irc-quit-cert-'))
(certificate / 'synthetic.pem').write_text('Synthetic fixture, not a certificate')
session._temp_cert_dir = str(certificate)
irc_web._sessions[session.sid] = session
irc_web._push_scroll(session.user_id, 'irc_message', {'text': 'own synthetic entry'})
events = []
with patch.object(session, '_emit', side_effect=lambda name, payload: events.append(name)):
    task = eventlet.spawn(session.run)
    eventlet.sleep(0)
    registered = any(item.fileno == reader.fileno() for item in hubs.get_hub().get_readers())
    assert registered and not task.dead
    session.quit()
    deadline = clock() + 1.0
    while not task.dead and clock() < deadline:
        eventlet.sleep(.005)
    observed = {
        'hub_reader_before_quit': registered,
        'peer_still_open': peer.fileno() >= 0,
        'reader_dead_before_peer_cleanup': bool(task.dead),
        'session_removed_by_reader_finally': session.sid not in irc_web._sessions,
        'scrollback_removed_by_reader_finally': session.user_id not in irc_web._scrollback,
        'disconnect_emitted_by_reader_finally': events.count('irc_disconnected') == 1,
        'temporary_cert_directory_removed': not certificate.exists(),
    }
    # Cleanup cannot establish any success assertion above. No cancel/kill,
    # task join, lease manipulation, app factory or database is used.
    peer.close()
    eventlet.sleep(.02)
print(json.dumps(observed, sort_keys=True))
'''


if __name__ == '__main__':
    unittest.main()
