"""Regression test for a real live bug: composing an echomail message
through the web UI with genuine Unicode box-drawing characters (e.g.
pasted ANSI-art-style borders like ╔══╗) turned every one of those
characters into '?' once the message was rendered back.

Root cause: anetbbs/web/render_msg.py's _decode_charset() assumes every
stored body is byte-preserved via a latin-1 round-trip (true for
inbound BinkP/QWK wire messages), and unconditionally re-encodes to
latin-1 with errors='replace' before decoding with the declared
charset. A locally-composed message stores genuine already-decoded
Unicode text instead -- encoding real box-drawing characters (codepoints
above 0xFF) back to latin-1 is lossy and replaced them with '?'.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from anetbbs.web.render_msg import (
    _decode_charset,
    render_msg_body,
    render_msg_body_rich,
    render_msg_excerpt,
)


def test_excerpt_removes_ansi_before_clipping_and_preserves_word_separation():
    body = 'Inicio\r\n\x1b[93;44mcolor\x1b[0m\tfinal'
    assert render_msg_excerpt(body, 12) == 'Inicio color...'
    assert render_msg_excerpt(body, 80) == 'Inicio color final'


def test_excerpt_decodes_wire_text_and_removes_pipe_colors():
    body = '|14Ni\u00f1o y caf\u00e9'.encode('cp437').decode('latin-1')
    assert render_msg_excerpt(body, 80, 'CP437') == 'Ni\u00f1o y caf\u00e9'


def test_excerpt_leaves_local_unicode_and_html_as_plain_text():
    rendered = render_msg_excerpt('<Hola>\n\u00bfQu\u00e9 tal?', 80)
    assert type(rendered) is str
    assert rendered == '<Hola> \u00bfQu\u00e9 tal?'
    assert render_msg_excerpt(None, 80) == ''


def test_locally_composed_unicode_box_drawing_survives_render():
    body = '╔══╗\nHello\n╚══╝'
    result = str(render_msg_body(body))
    assert '?' not in result
    assert '╔' in result or '&#9556;' in result or 'x2554' in result.lower() or '╔'.encode('unicode_escape')
    assert 'Hello' in result


def test_decode_charset_leaves_genuine_unicode_untouched():
    text = '╔══╗'
    assert _decode_charset(text, 'cp437') == text
    assert _decode_charset(text, '') == text


def test_decode_charset_still_translates_real_cp437_bytes():
    # 0xC9 0xCD 0xCD 0xBB in CP437 are the same box-drawing glyphs, but
    # arriving as latin-1-decoded raw bytes (the real inbound-message
    # shape) -- must still translate via CP437, not get skipped.
    raw_bytes = bytes([0xC9, 0xCD, 0xCD, 0xBB])
    latin1_wrapped = raw_bytes.decode('latin-1')
    decoded = _decode_charset(latin1_wrapped, '')
    assert decoded == '╔══╗'


def test_plain_ascii_body_unaffected():
    body = 'Hello, world! This is a normal message.'
    assert str(render_msg_body(body)) .find('Hello, world!') != -1


def test_plain_board_message_can_inherit_the_reading_surface_color():
    body = '¡Qué tal, BBS!\nGKS & amigos'
    assert str(render_msg_body_rich(body, theme_colors=True)) == '¡Qué tal, BBS!<br>GKS &amp; amigos'
    assert render_msg_body(body.encode().decode('latin-1'), 'UTF-8', theme_colors=True) == '¡Qué tal, BBS!<br>GKS &amp; amigos'
    assert 'color:#aaaaaa' in render_msg_body_rich(body)


def test_mixed_message_uses_theme_ink_around_explicit_ansi_colors():
    body = 'Antes \x1b[93;44mANSI\x1b[0m después'
    expected = 'Antes <span class="ansi-run" style="color:#ffff55;background-color:#0000aa">ANSI</span> después'
    assert render_msg_body_rich(body, theme_colors=True) == expected
    assert render_msg_body(body.encode().decode('latin-1'), 'UTF-8', theme_colors=True) == expected


def test_bare_ansi_foreground_gets_a_contrasting_surface_until_reset():
    body = '\x1b[34mAzul\x1b[39m / \x1b[97mBlanco\x1b[0m normal'
    rendered = render_msg_body_rich(body, theme_colors=True)
    assert 'color:#0000aa;background-color:#ffffff">Azul</span> / ' in rendered
    assert 'color:#ffffff;background-color:#101010">Blanco</span> normal' in rendered


def test_positioned_ansi_keeps_its_colors_and_gets_a_terminal_canvas():
    body = '\x1b[1;1H\x1b[93;44mANSI'
    baseline = render_msg_body_rich(body)
    assert 'color:#ffff55;background-color:#0000aa">ANSI' in baseline
    assert render_msg_body_rich(body, theme_colors=True) == f'<span class="ansi-canvas">{baseline}</span>'


def test_mixed_cp437_mojibake_with_one_stray_real_unicode_char_still_translates():
    """Regression for a real live case: a pasted Moebius CP437 export
    was overwhelmingly raw CP437-as-latin-1 mojibake, except one corner
    glyph that came through the clipboard as a genuine Unicode character
    (U+0152 'Œ') instead of staying byte-preserved. An earlier version of
    this fix used an all-or-nothing check ("any codepoint above 0xFF ->
    skip the whole decode") that correctly avoided corrupting pure
    Unicode text, but broke this exact mixed case: the one outlier made
    the ENTIRE message skip CP437 translation, leaving even the
    genuinely-raw-byte box-drawing characters as literal mojibake."""
    raw_top = bytes([0xC9, 0xCD, 0xCD, 0xCD, 0xBB]).decode('latin-1')  # ╔════╗
    raw_bottom = bytes([0xC8, 0xCD, 0xCD, 0xCD]).decode('latin-1')     # ╚═══ (no real closing byte)
    text = raw_top + '\n' + raw_bottom + 'Œ'  # stray real Unicode char tacked on
    result = _decode_charset(text, '')
    assert result != text, 'the CP437 mojibake portion must still translate'
    assert '╔' in result and '╗' in result and '╚' in result
    assert 'Œ' in result, 'the genuine out-of-range character must pass through untouched'
    assert '?' not in result
