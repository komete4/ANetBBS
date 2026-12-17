import asyncio
import json
import re
import sys
from types import ModuleType, SimpleNamespace

import pytest
from flask import Flask

from anetbbs.core.session import BBSSession, CarrierLost
from anetbbs.features.anedit import ANEdit, launch_aneview
from anetbbs.features.bbs_ui import BBSMenuUI
from anetbbs.features.file_ingest import UploadError
from anetbbs.features.i18n_castellano_terminal_member import ES
from anetbbs.features.i18n import DEFAULT_TRANSLATIONS
from anetbbs.features.petscii_ui import _files_download, _files_show_description
from anetbbs.models import (
    Board, EchoArea, EchomailMessage, EchomailNetwork, EbookBookmark, FileArea,
    FileUpload, Post, RssFeed, RssItem, RssReadStatus, User, db,
)


class Terminal:
    encoding = 'cp437'
    window_size = (80, 24)
    _terminal_text = BBSSession._terminal_text

    def __init__(self, language='es', user_id=1, *, raw=(), keys=(), arrows=(), lines=()):
        self.user = {'id': user_id, 'username': 'Persona', 'access_level': 10, 'language': language}
        self._prompt_catalogue = (language, DEFAULT_TRANSLATIONS.get(language, {}))
        self.raw = iter(raw)
        self.keys = iter(keys)
        self.arrows = iter(arrows)
        self.lines = iter(lines)
        self.output = ''

    async def write(self, text):
        self.output += text

    async def clear_screen(self):
        self.output += '\x1b[2J'

    async def read_raw(self, size):
        data = next(self.raw, None)
        if data is None:
            raise CarrierLost()
        return data

    async def read_line(self, prompt=''):
        await self.write(prompt)
        return next(self.lines)

    async def read_key(self, prompt=''):
        await self.write(prompt)
        return next(self.keys)

    async def read_key_arrow(self):
        return next(self.arrows)


@pytest.fixture
def bbs(tmp_path, monkeypatch):
    app = Flask(__name__)
    app.config.update(SQLALCHEMY_DATABASE_URI='sqlite://', DATA_DIR=str(tmp_path))
    db.init_app(app)
    with app.app_context():
        db.create_all()
        account = User(username='Persona', email='person@example.test', password_hash='unused', access_level=10)
        db.session.add(account)
        db.session.commit()
        user_id = account.id
    monkeypatch.setattr('anetbbs.features.bbs_ui._app', lambda: app)
    return app, user_id


@pytest.mark.parametrize(('language', 'help_title', 'confirmation', 'reader_back'), [
    ('es', 'Guía de teclas', '¿Salir de todos modos?', 'Q=atrás'),
    ('en', 'Key Reference', 'Abort anyway?', 'Q=Back'),
])
def test_editor_help_abort_and_viewer_preserve_cp437_content_and_keys(
        language, help_title, confirmation, reader_back):
    phrase = '¡Qué tal, niña! ¿Sí?'
    raw = b'\x1bOP ' + phrase.encode('cp437') + b'\x11n\x17'
    terminal = Terminal(language, raw=(raw,))
    result = asyncio.run(ANEdit(terminal, [], subject='Ensayo').run())
    assert result == phrase
    assert all(value in terminal.output for value in (help_title, confirmation, '[Y]', '[N]', '^W'))
    footer = re.search(r'╚([^╗╝]*)╝', re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', terminal.output))
    assert footer and len(footer[0]) == 79
    terminal.output.encode('cp437')

    viewer = Terminal(language, raw=(b'R',))
    stored = phrase.encode('cp437').decode('latin-1')
    assert asyncio.run(launch_aneview(viewer, stored, from_name='Persona', date_str='2000-01-01')) == 'reply'
    assert reader_back in viewer.output
    assert phrase in viewer.output and 'Persona' in viewer.output
    viewer.output.encode('cp437')


def test_local_posts_keep_unicode_and_label_the_reply(bbs):
    app, uid = bbs
    phrase = '¡Qué tal, niña! ¿Sí?'
    with app.app_context():
        board = Board(name='Ensayo')
        db.session.add(board)
        db.session.flush()
        post = Post(board_id=board.id, author_id=uid, subject='Origen', content=phrase)
        db.session.add(post)
        db.session.flush()
        db.session.add(Post(board_id=board.id, author_id=uid, parent_id=post.id,
                            subject='Respuesta ajena', content='Reply kept as written.'))
        board_id, post_id = board.id, post.id
        db.session.commit()
    terminal = Terminal(user_id=uid, raw=(b'Q',))
    asyncio.run(BBSMenuUI(terminal).read_thread_v2(post_id, board_id, 'Ensayo'))
    for label in ('[Inicio]', '[Respuesta 1]', 'De:', 'Fecha:', phrase, 'Reply kept as written.'):
        assert label in terminal.output
    terminal.output.encode('cp437')


def test_file_bulletin_keeps_cp437_body_and_localizes_read_error(tmp_path):
    phrase = '¡Qué tal, niña!'
    file = tmp_path / 'fixture.asc'
    file.write_bytes(phrase.encode('cp437'))
    terminal = Terminal(raw=(b'Q',), lines=('',))
    ui = BBSMenuUI(terminal)
    asyncio.run(ui._view_file_bulletin('', str(file)))
    asyncio.run(ui._view_file_bulletin('', str(tmp_path / 'missing.asc')))
    assert phrase in terminal.output
    assert '(sin título)' in terminal.output
    assert 'No se pudo leer el archivo.' in terminal.output
    terminal.output.encode('cp437')


def test_file_search_and_details_keep_file_name_and_access(bbs):
    app, uid = bbs
    with app.app_context():
        area = FileArea(tag='ENSAYO', name='Zona de prueba')
        db.session.add(area)
        db.session.flush()
        for name, public in (('visible.txt', True), ('pendiente.txt', False)):
            db.session.add(FileUpload(uploader_id=uid, file_area_id=area.id,
                                      original_filename=name, filename=name, file_path=name,
                                      file_size=42, description='¡Descripción íntegra!', is_public=public))
        area_id = area.id
        db.session.commit()
    terminal = Terminal(user_id=uid, arrows=('V', 'F'), lines=('', 'inexistente', 'Q'))
    asyncio.run(BBSMenuUI(terminal)._file_area_browse(
        area_id, 'Zona de prueba', 'area', False, '.', 'https://example.test', []))
    for label in ('Nombre', 'Tamaño', 'Origen', 'Fecha:', 'visible.txt', '¡Descripción íntegra!',
                  'No hay archivos que coincidan con «inexistente».', 'F=buscar'):
        assert label in re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', terminal.output)
    assert 'pendiente.txt' not in terminal.output
    terminal.output.encode('cp437')


@pytest.mark.parametrize(('language', 'key', 'source', 'expected'), [
    ('es', 'files.intake.recovery_needed', 'This file area needs recovery before it can be used.',
     'Esta área de archivos necesita recuperación antes de volver a utilizarse.'),
    ('en', 'files.intake.recovery_needed', 'This file area needs recovery before it can be used.',
     'This file area needs recovery before it can be used.'),
    ('es', 'files.local.nas_reason', 'Specific diagnostic from the adapter.',
     'Specific diagnostic from the adapter.'),
])
def test_nas_error_uses_catalogue_without_losing_unknown_diagnostics(
        bbs, tmp_path, monkeypatch, language, key, source, expected):
    _, uid = bbs

    def report_error(area_id, user):
        raise UploadError(source, key, 503)

    adapter = ModuleType('anetbbs.web.file_areas')
    adapter.terminal_area_listing = report_error
    monkeypatch.setitem(sys.modules, adapter.__name__, adapter)
    terminal = Terminal(language, user_id=uid, lines=('',))
    asyncio.run(BBSMenuUI(terminal)._file_area_browse(
        1, 'NAS', 'area', False, '.', 'https://example.test', [], str(tmp_path)))
    assert expected in terminal.output
    terminal.output.encode('cp437')


@pytest.mark.parametrize(('language', 'empty'), [('en', '(no subject)'), ('es', '(sin asunto)')])
def test_subjectless_search_and_read_keep_private_echomail_ownership(bbs, language, empty):
    app, uid = bbs
    with app.app_context():
        other = User(username='Otra', email='other@example.test', password_hash='unused', access_level=10)
        network = EchomailNetwork(name='Red sintética', network_type='qwk')
        board = Board(name='Tablón sintético')
        db.session.add_all([other, network, board])
        db.session.flush()
        area = EchoArea(network_id=network.id, tag='NETMAIL', name='Correspondencia privada')
        db.session.add(area)
        db.session.flush()
        db.session.add_all([
            Post(board_id=board.id, author_id=uid, subject='', content='Fixture board post.'),
            EchomailMessage(area_id=area.id, network_id=network.id, from_name='Origin',
                            to_name='Persona', subject='', body='Fixture readable mail.', to_user_id=uid),
            EchomailMessage(area_id=area.id, network_id=network.id, from_name='Hidden',
                            to_name='Otra', subject='', body='Fixture private mail.', to_user_id=other.id),
        ])
        area_id = area.id
        db.session.commit()

    terminal = Terminal(language, user_id=uid, lines=('Fixture',), arrows=('Q',))
    asyncio.run(BBSMenuUI(terminal).search_messages())
    assert terminal.output.count(empty) == 2
    assert 'Origin' in terminal.output
    assert 'Hidden' not in terminal.output

    terminal = Terminal(language, user_id=uid, arrows=('ENTER', 'Q'), raw=(b'Q',))
    asyncio.run(BBSMenuUI(terminal).read_echo_area(area_id, 'NETMAIL'))
    assert empty in terminal.output and 'Fixture readable mail.' in terminal.output
    assert 'Fixture private mail.' not in terminal.output

    with app.app_context():
        assert all(not message.subject for message in EchomailMessage.query.all())


def test_directory_and_rss_keep_external_content(bbs):
    app, uid = bbs
    with app.app_context():
        feed = RssFeed(name='Outside feed', url='https://example.test/feed')
        db.session.add(feed)
        db.session.flush()
        item = RssItem(feed_id=feed.id, guid='1', title='Original title',
                       author='Lee', summary='Original article.')
        db.session.add(item)
        db.session.flush()
        item_id = item.id
        db.session.commit()
    terminal = Terminal(user_id=uid, arrows=('Q',), lines=('',))
    ui = BBSMenuUI(terminal)
    asyncio.run(ui._show_bbs_directory_detail({
        'name': 'Outside BBS', 'hostname': 'remote.example.test', 'sysop': 'Lee',
        'location': '', 'software': 'ANetBBS', 'software_version': '',
        'msp_port': 18, 'systat_port': 11, 'last_seen': '2000-01-01',
        'source': 'manual', 'notes': 'Original note.',
    }))
    asyncio.run(ui._rss_view_item(item_id))
    for label in ('Servidor', 'Puerto SYSTAT', '(desconocido)', 'Origen', 'Original note.',
                  'Outside feed', 'Original article.', 'por Lee', 'Inicio/Fin'):
        assert label in terminal.output
    with app.app_context():
        assert RssReadStatus.query.filter_by(user_id=uid, item_id=item_id).count() == 1
    terminal.output.encode('cp437')


def test_ebook_resume_pager_and_bookmark_keep_display_content(bbs, monkeypatch):
    app, uid = bbs
    book = SimpleNamespace(
        title='Tarea original', author='Lee', content='Original book.',
        chapters_json=json.dumps([{'title': 'First chapter', 'start_offset': 0}]))
    monkeypatch.setattr('anetbbs.web.ebooks._fetch_and_cache_book', lambda source_id: book)
    terminal = Terminal(user_id=uid, keys=('K', 'Q'), arrows=('Q', 'Q'), lines=('Mi capítulo',))
    asyncio.run(BBSMenuUI(terminal)._ebook_open_and_read('11'))
    transcript = re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', terminal.output)
    for label in ('Original book.', 'First chapter', 'K=marcar página', 'Nombre del marcador'):
        assert label in transcript
    with app.app_context():
        bookmark = EbookBookmark.query.filter_by(user_id=uid).one()
        assert (bookmark.name, bookmark.source_id, bookmark.position) == ('Mi capítulo', '11', 0)
    terminal.output.encode('cp437')


@pytest.mark.parametrize(('language', 'source', 'display'), [
    ('es', 'Full Text', 'Texto completo'),
    ('es', 'Front Matter', 'Preliminares'),
    ('es', 'Chapter I', 'Chapter I'),
    ('en', 'Full Text', 'Full Text'),
])
def test_generated_ebook_headings_use_display_labels_only(bbs, monkeypatch, language, source, display):
    app, uid = bbs
    book = SimpleNamespace(
        title='Original title', author='Lee', content='Original book.',
        chapters_json=json.dumps([{'title': source, 'start_offset': 0}]))
    monkeypatch.setattr('anetbbs.web.ebooks._fetch_and_cache_book', lambda source_id: book)
    terminal = Terminal(language, user_id=uid, keys=('C', 'K', 'Q'),
                        arrows=('Q', 'ENTER', 'Q', 'Q'), lines=('',))
    asyncio.run(BBSMenuUI(terminal)._ebook_open_and_read('11'))
    assert f'[{display}]' in terminal.output
    assert terminal.output.count(display) >= 3
    assert 'Original title' in terminal.output and 'Original book.' in terminal.output
    with app.app_context():
        bookmark = EbookBookmark.query.filter_by(user_id=uid).one()
        assert (bookmark.name, bookmark.position) == (source, 0)
    assert json.loads(book.chapters_json) == [{'title': source, 'start_offset': 0}]


def test_member_catalogue_labels_are_cp437():
    for key, text in ES.items():
        assert text.encode('cp437').decode('cp437') == text, key


def test_petscii_file_details_and_missing_download(tmp_path):
    terminal = Terminal(lines=('', ''))
    terminal.term_mode = 'petscii'
    row = ('book.txt', 2048, '', str(tmp_path / 'missing.txt'))
    asyncio.run(_files_show_description(terminal, row))
    asyncio.run(_files_download(terminal, row))
    for text in ('Archivo: book.txt', 'Tamano: 2K', '(sin descripcion)', 'no se encuentra en el servidor'):
        assert text in terminal.output.replace('\r\n', ' ')
    assert 'no se encuentra en el\r\nservidor' in terminal.output
