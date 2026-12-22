"""Authentication data must never reach the client's transcript buffer."""
import logging

import pytest

from anetbbs.echomail import binkp
from tests.test_binkp_session_outcome import ScriptedSocket, client_for, command


@pytest.mark.parametrize('argument', ['lab password\r\nsecond line', 'CRAM-MD5-lab-response'],
                         ids=['plaintext', 'cram'])
def test_pwd_hidden_before_append_without_changing_frames(argument, monkeypatch):
    peer = ScriptedSocket([])
    client = client_for(peer, monkeypatch)
    client._sock = peer
    frame = command(binkp.CMD_PWD, argument)

    client._send_cmd(binkp.CMD_PWD, argument)
    assert peer.sent == [frame]
    peer.frames.appendleft(frame)
    assert client._recv_frame_logged() == (True, frame[2:])
    assert [line.split(' ', 1)[1] for line in client._transcript] == [
        '>> CMD PWD: [REDACTED]', '<< CMD PWD: [REDACTED]']


def test_cram_negotiation_keeps_other_options(tmp_path, monkeypatch, caplog):
    peer = ScriptedSocket([command(binkp.CMD_EOB)])
    challenge = '0123456789abcdef'
    peer.frames.appendleft(command(binkp.CMD_NUL, f'OPT NR cram-md5-{challenge} MB'))
    client = client_for(peer, monkeypatch)
    with caplog.at_level(logging.DEBUG, logger=binkp.__name__):
        client.poll([], data_dir=str(tmp_path))
    response, = [f[3:].decode() for f in peer.sent if f[2] == binkp.CMD_PWD]
    assert response.startswith('CRAM-MD5-')
    text = '\n'.join(client._transcript)
    assert 'OPT NR CRAM-MD5-[REDACTED] MB' in text
    assert '>> CMD PWD: [REDACTED]' in text
    for secret in (challenge, response):
        assert secret not in text and secret not in caplog.text
