import asyncio
import re
import sys
from types import ModuleType

import pytest
from flask import Flask

from anetbbs.core.session import BBSSession
from anetbbs.features.bbs_ui import BBSMenuUI
from anetbbs.models import Board, CallerLog, Game, GameSession, LoginModule, RssFeed, ScheduledEvent, User, Webhook, db


class Terminal:
    window_size = (80, 24)
    term_mode = 'ansi'
    encoding = 'cp437'
    _terminal_text = BBSSession._terminal_text

    def __init__(self, account, language, inputs):
        self.user = {**account, 'language': language}
        self.inputs = iter(inputs)
        self.output = ''

    async def write(self, text):
        self.output += text

    async def read_line(self, prompt=''):
        await self.write(prompt)
        return next(self.inputs)


@pytest.fixture
def lab(monkeypatch, tmp_path):
    app = Flask(__name__)
    app.config.update(SQLALCHEMY_DATABASE_URI='sqlite://', DATA_DIR=str(tmp_path))
    db.init_app(app)
    with app.app_context():
        db.create_all()
        sysop = User(username='LabSysop', email='sysop@example.invalid', password_hash='unused', is_admin=True)
        member = User(username='Muñoz', email='member@example.invalid', password_hash='unused')
        board = Board(name='Tablón de ensayo')
        db.session.add_all([sysop, member, board])
        db.session.commit()
        account = {'id': sysop.id, 'username': sysop.username, 'is_admin': True}
        member_id, board_id = member.id, board.id
    monkeypatch.setattr('anetbbs.features.bbs_ui._app', lambda: app)
    return app, account, member_id, board_id


def play(account, language, method, inputs, selections=()):
    terminal = Terminal(account, language, inputs)
    ui = BBSMenuUI(terminal)
    choices = iter(selections)

    async def lightbar(rows, render_header, render_row, render_hint):
        await render_header()
        await terminal.write(render_row(0, rows[0], True))
        await terminal.write(render_hint(0, len(rows)))
        return next(choices)

    ui._rss_lightbar = lightbar
    asyncio.run(method(ui))
    terminal.output.encode('cp437')
    return re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', terminal.output)


@pytest.mark.parametrize(('language', 'columns', 'confirmation', 'missing', 'self_error'), [
    ('es', 'Acceso previo', 'Escribe DELETE para confirmar:', 'Usuario inexistente.',
     'No puedes desactivar tu propia cuenta.'),
    ('en', 'Last login', 'Type DELETE to confirm:', 'No such user.',
     'You cannot deactivate your own account.'),
])
def test_users_errors_fields_and_cancelled_confirmation(lab, language, columns, confirmation, missing, self_error):
    app, account, member_id, _ = lab
    output = play(account, language, BBSMenuUI.sysop_users,
                  (str(member_id), 'D', 'NO', 'Q', '9999', '', str(account['id']), 'T', 'Q', 'Q'))
    assert all(value in output for value in (columns, 'Muñoz', 'member@example.invalid', confirmation, missing, self_error))
    with app.app_context():
        assert db.session.get(User, member_id).username == 'Muñoz'
        assert db.session.get(User, account['id']).is_active


@pytest.mark.parametrize(('language', 'name_prompt', 'confirmation'), [
    ('es', 'tablón', 'Escribe DELETE para confirmar:'),
    ('en', 'board', 'Type DELETE to confirm:'),
])
def test_sysop_boards_keep_names_and_cancel_delete(lab, language, name_prompt, confirmation):
    app, account, _, board_id = lab
    output = play(account, language, BBSMenuUI.sysop_boards, (str(board_id), 'X', 'NO', 'Q'))
    assert name_prompt in output and confirmation in output and 'Tablón de ensayo' in output
    with app.app_context():
        assert db.session.get(Board, board_id).name == 'Tablón de ensayo'


@pytest.mark.parametrize(('model', 'screen', 'fields', 'inputs', 'choices', 'expected'), [
    (RssFeed, BBSMenuUI.sysop_rss_admin, {'name': 'Fuente Lab', 'url': 'https://example.invalid/rss'},
     ('Fuente Lab', '', ''), (), ('Todavía no hay fuentes RSS', 'URL de la fuente', 'Indica el nombre y la URL.')),
    (LoginModule, BBSMenuUI.sysop_login_modules, {'name': 'Módulo Lab', 'event_type': 'logon', 'module_type': 'wall'},
     ('Módulo Lab', 'incorrecto', ''), (), ('Todavía no hay módulos', 'Tipo [logon/logoff]', 'Introduce logon o logoff.')),
    (Webhook, BBSMenuUI.sysop_webhooks, {'name': 'Webhook Lab', 'url': 'https://example.invalid/webhook', 'event': 'post'},
     ('Webhook Lab', 'https://example.invalid/webhook', 'incorrecto', ''), (),
     ('No hay webhooks', 'URL de POST', 'Tipo de evento desconocido.')),
    (ScheduledEvent, BBSMenuUI.sysop_events, {'name': 'Tarea Lab', 'handler_key': 'noop'},
     ('Tarea Lab', 'hourly 60', ''), (('enter', 0),),
     ('No hay eventos programados', 'Prueba sin acciones', 'El minuto debe estar entre 0 y 59.')),
])
def test_sysop_crud_empty_populated_errors_and_cancel(lab, model, screen, fields, inputs, choices, expected):
    app, account, _, _ = lab
    empty, field, error = expected
    text = play(account, 'es', screen, ('N', *inputs, ''), choices)
    assert all(piece in text for piece in (empty, field, error)), text
    with app.app_context():
        assert model.query.count() == 0
        db.session.add(model(**fields))
        db.session.commit()
    text = play(account, 'es', screen, ('NO',), (('key', 'X', 0), ('quit',)))
    assert 'Escribe DELETE' in text and fields['name'] in text
    with app.app_context():
        assert model.query.count() == 1


@pytest.mark.parametrize(('language', 'node', 'since', 'enter'), [
    ('en', 'node', 'since', 'Enter=view active sessions'),
    ('es', 'nodo', 'desde', 'Intro=ver sesiones activas'),
])
def test_sysop_active_game_labels_keep_session_metadata(lab, language, node, since, enter):
    app, account, member_id, _ = lab
    with app.app_context():
        game = Game(name='Original Game', slug='fixture', game_type='door_native')
        db.session.add(game)
        db.session.flush()
        db.session.add(GameSession(game_id=game.id, user_id=member_id, node_number=7))
        db.session.commit()
    output = play(account, language, BBSMenuUI.sysop_games, ('',), (('quit',),))
    assert enter in output
    assert f'Original Game ' in output
    assert f'{node} 7  {since}' in output


def test_sysop_caller_toggle_translates_feedback_and_keeps_setting(lab, monkeypatch):
    app, account, member_id, _ = lab
    writes = []
    admin = ModuleType('anetbbs.web.admin')
    admin._write_env_keys = lambda path, values: writes.append(values)
    monkeypatch.setitem(sys.modules, admin.__name__, admin)
    with app.app_context():
        db.session.add(CallerLog(user_id=member_id, username='Muñoz', service='ssh'))
        db.session.commit()
    choices = (('key', 'H', 0), ('key', 'H', 0), ('quit',))
    output = play(account, 'es', BBSMenuUI.sysop_callers, ('', ''), choices)
    assert 'El SysOp se oculta' in output and 'El SysOp se muestra' in output
    assert 'Muñoz' in output
    assert writes == [{'LASTCALLERS_HIDE_SYSOP': 'true'}, {'LASTCALLERS_HIDE_SYSOP': 'false'}]
