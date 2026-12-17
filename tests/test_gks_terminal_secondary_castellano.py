import asyncio
import re
from functools import partial
from unittest.mock import AsyncMock

import pytest
from flask import Flask

from anetbbs.core.session import BBSSession, _stock_screen, _translate_stock_screen
from anetbbs.features.ansi_ui import banner
from anetbbs.features.bbs_ui import BBSMenuUI
from anetbbs.features.file_quota import check_quota, consume_quota
from anetbbs.features.i18n import seed_default_translations, terminal_label
from anetbbs.models import (
    Board, EchoArea, EchomailNetwork, FileQuotaTier, FileQuotaUsage, MenuTranslation,
    Message, Post, RssFeed, ScheduledEvent, User, UserSession, db,
)


class Terminal:
    def __init__(self, user, language, responses=()):
        self.user = {**user, 'language': language}
        self.responses = iter(responses)
        self.output = ''
        self.window_size = (80, 24)

    async def write(self, text):
        self.output += text

    async def read_line(self, prompt=''):
        await self.write(prompt)
        return next(self.responses)


@pytest.fixture
def bbs(tmp_path, monkeypatch):
    app = Flask(__name__)
    app.config.update(
        SQLALCHEMY_DATABASE_URI='sqlite://', DATA_DIR=str(tmp_path), BBS_NAME='Test BBS')
    db.init_app(app)
    with app.app_context():
        db.create_all()
        user = User(username='Tester', email='tester@example.test', password_hash='unused', access_level=10)
        db.session.add(user)
        db.session.commit()
        account = {'id': user.id, 'username': user.username, 'access_level': user.access_level}
    monkeypatch.setattr('anetbbs.features.bbs_ui._app', lambda: app)
    return app, account


@pytest.mark.parametrize(('language', 'columns'), [
    ('en', ('User', 'Proto', 'Where', 'Last seen')),
    ('es', ('Usuario', 'Conexión', 'Lugar', 'Visto a las')),
])
def test_online_columns_keep_their_widths_and_listed_values(bbs, language, columns):
    app, account = bbs
    with app.app_context():
        db.session.add(UserSession(user_id=account['id'], page='[ssh] /boards/'))
        db.session.commit()
    session = Terminal(account, language, ('',))
    asyncio.run(BBSMenuUI(session).show_online())
    assert '{:<16} {:<8} {:<33} {:<12}'.format(*columns) in session.output
    assert all(value in session.output for value in ('Tester', 'ssh', '/boards/'))
    session.output.encode('cp437')


@pytest.mark.parametrize(('language', 'title', 'empty', 'move', 'pin', 'back'), [
    ('en', 'Bulletins', 'No bulletins yet.', 'move', 'toggle pin', 'back'),
    ('es', 'Boletines', 'Todavía no hay boletines.', 'mover', 'fijar/quitar', 'atrás'),
])
def test_record_list_labels_and_existing_action_key(bbs, language, title, empty, move, pin, back):
    app, account = bbs
    session = Terminal(account, language, ('',))
    ui = BBSMenuUI(session)
    asyncio.run(ui.sysop_bulletins())
    assert title.upper() in session.output
    assert empty in session.output

    with app.app_context():
        entry = Message(author_id=account['id'], title='Fixture bulletin', content='Fixture body')
        db.session.add(entry)
        db.session.commit()
        entry_id = entry.id

    interactions = iter((('key', 'P', 0), ('quit',)))

    async def lightbar(rows, render_header, render_row, render_hint):
        await render_header()
        await session.write(render_row(0, rows[0], True))
        await session.write(render_hint(0, len(rows)))
        return next(interactions)

    ui._rss_lightbar = lightbar
    asyncio.run(ui.sysop_bulletins())
    assert all(value in session.output for value in ('Fixture bulletin', move, pin, back))
    with app.app_context():
        assert db.session.get(Message, entry_id).is_pinned
    session.output.encode('cp437')


def test_member_list_columns_and_system_hotkeys_fit_cp437(bbs):
    app, account = bbs
    with app.app_context():
        board = Board(name='Fixture board')
        network = EchomailNetwork(name='Fixture network', network_type='binkp')
        db.session.add_all([board, network])
        db.session.flush()
        db.session.add_all([
            Post(author_id=account['id'], board_id=board.id, subject='Fixture thread', content='Fixture body'),
            EchoArea(network_id=network.id, tag='FIXTURE.TEST', name='Fixture area'),
            RssFeed(name='Fixture site', url='https://example.test/fixture.xml'),
            ScheduledEvent(name='Fixture event', handler_key='unused'),
        ])
        board_id, network_id = board.id, network.id
        db.session.commit()

    session = Terminal(account, 'es')
    ui = BBSMenuUI(session)
    ui._detect_sixel_support = AsyncMock()

    async def lightbar(rows, render_header, render_row, render_hint, initial_sel=0):
        await render_header()
        await session.write(render_row(0, rows[0], True))
        hint = render_hint(0, len(rows))
        if ui._rss_lightbar == admin_lightbar:
            hint = render_hint(99, 100)
        assert len(re.sub(r'\x1b\[[0-9;]*m', '', hint)) < 80
        return ('quit',)

    async def admin_lightbar(*args, **kwargs):
        return await lightbar(*args, **kwargs)

    ui._rss_lightbar = lightbar
    asyncio.run(ui.list_threads(board_id, 'Fixture board'))
    assert all(value in session.output for value in ('Resp.', 'Asunto', 'Autor', 'Fixture thread'))

    session.output = ''
    asyncio.run(ui._list_network_areas(network_id, 'Fixture network', 10, False))
    assert all(value in session.output for value in ('Etiqueta', 'Categoría', 'FIXTURE.TEST'))

    session.output = ''
    asyncio.run(ui.show_rss())
    assert all(value in session.output for value in ('Fuente', 'Categoría', 'Fixture site'))

    ui._rss_lightbar = admin_lightbar
    asyncio.run(ui.sysop_events())
    asyncio.run(ui.sysop_rss_admin())
    session.output.encode('cp437')


@pytest.mark.parametrize(('language', 'expected'), [
    ('en', 'Daily download quota exceeded. You have 1,024 of 2,048 bytes remaining today '
           '(resets at Eastern midnight).'),
    ('es', 'Has agotado la cuota diaria de descargas. Te quedan 1024 de 2048 bytes. '
           'La cuota se restablece a medianoche, hora del este de EE. UU.'),
])
def test_quota_explanation_keeps_limit_and_allows_exact_remainder(
        bbs, tmp_path, monkeypatch, language, expected):
    app, account = bbs
    session = Terminal(account, language, ('X', ''))
    translator = partial(terminal_label, session)
    with app.app_context():
        db.session.add(FileQuotaTier(min_access_level=10, daily_quota_bytes=2048))
        db.session.commit()
        consume_quota(account, 1024)
        assert check_quota(account, 1024, translate=translator) == (True, '')
        assert check_quota(account, 1025, translate=translator) == (False, expected)
        assert '1,024 of 2,048' in check_quota(account, 1025)[1]
    path = tmp_path / 'fixture.bin'
    path.write_bytes(b'x' * 1025)
    send_file = AsyncMock()
    monkeypatch.setattr('anetbbs.features.xfer.send_file', send_file)
    asyncio.run(BBSMenuUI(session)._download_file(
        {'name': path.name, 'size': path.stat().st_size, 'path': str(path)},
        'http://example.test', ['xmodem']))
    assert expected in session.output
    send_file.assert_not_called()
    with app.app_context():
        assert FileQuotaUsage.query.filter_by(user_id=account['id']).one().bytes_used_today == 1024


@pytest.mark.parametrize('mode', ['ansi', 'wide', 'ascii'])
@pytest.mark.parametrize(('slot', 'expected'), [
    ('welcome', 'BBS de mensajes, archivos, puertas, juegos y chat.'),
    ('goodbye', 'Gracias por usar @BBS@.'),
    ('newuser', '¡Hola! Regístrate'),
    ('matrix', 'LA MATRIZ'),
])
def test_bundled_art_has_same_width_and_english_bytes(mode, slot, expected):
    body, _ = _stock_screen(slot, mode)
    translated = _translate_stock_screen(Terminal({}, 'es'), slot, body)
    assert expected.encode('cp437') in translated.encode('latin-1')
    assert list(map(len, translated.split('\r\n'))) == list(map(len, body.split('\r\n')))
    assert _translate_stock_screen(Terminal({}, 'en'), slot, body) == body


def test_banner_keeps_cp437_accents():
    assert 'Moderación del muro'.encode('cp437') in banner('Moderación del muro').encode('cp437')
    assert 'WALL MODERATION' in banner('Wall Moderation')


def test_terminal_stock_refresh_preserves_sysop_wording(bbs):
    app, _ = bbs
    with app.app_context():
        db.session.add_all([
            MenuTranslation(lang='es', key='terminal.screen.file_library_areas',
                            text='Biblioteca de archivos - Áreas'),
            MenuTranslation(lang='es', key='terminal.qwk.pending', text='Estado: PENDIENTE DE REVISIÓN'),
            MenuTranslation(lang='es', key='terminal.ui.last_login', text='Entrada anterior (GKS)'),
        ])
        db.session.commit()
        seed_default_translations()
        labels = {row.key: row.text for row in MenuTranslation.query.filter_by(lang='es')}
        assert labels['terminal.screen.file_library_areas'] == 'Biblioteca de archivos: áreas'
        assert labels['terminal.qwk.pending'] == 'Estado: pendiente de revisión'
        assert labels['terminal.ui.last_login'] == 'Entrada anterior (GKS)'


def test_stock_translation_preserves_custom_ansi_and_db_layers(bbs, tmp_path):
    app, _ = bbs
    from anetbbs.models import BbsAnsiScreen

    with app.app_context():
        db.session.add(BbsAnsiScreen(slot='welcome', body='Welcome to the custom DB screen.', is_active=True))
        db.session.commit()

    class Writer:
        def __init__(self):
            self.written = bytearray()

        def write(self, data):
            self.written.extend(data)

        async def drain(self):
            pass

    writer = Writer()
    session = BBSSession(object(), writer, config={'terminal_language': 'es'}, forced_term_mode='ansi')
    asyncio.run(session._show_ansi_screen('welcome'))
    assert b'Welcome to the custom DB screen.' in writer.written

    # Include the exact translatable stock title to catch application of
    # the stock catalogue to customized content during placeholder rendering.
    custom = tmp_path / 'mods' / 'text' / 'welcome.ans'
    custom.parent.mkdir(parents=True)
    custom.write_bytes(b'Welcome to @BBS@')
    writer.written.clear()
    asyncio.run(session._show_ansi_screen('welcome'))
    assert b'Welcome to Test BBS' in writer.written
