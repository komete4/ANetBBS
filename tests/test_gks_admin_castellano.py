import pytest

from anetbbs.models import Newsletter, db
from anetbbs.web.games_admin import GameCategoryForm
from tests.test_spanish_localization import (
    _authenticate, _soup, client, localized_app, make_user,
)


@pytest.mark.parametrize(('language', 'private_title', 'public_title', 'confirmation'), [
    ('es', 'Comunicados', 'Boletines',
     '¿Enviar este comunicado por mensaje privado a todas las cuentas activas y verificadas?'),
    ('en', 'SysOp announcements', 'Bulletin Management',
     'Send this announcement as a private message to all active, verified accounts?'),
])
def test_admin_announcements_and_public_bulletins_are_distinct(
        localized_app, client, make_user, language, private_title, public_title, confirmation):
    user_id, _, _ = make_user(language, is_admin=True)
    _authenticate(client, user_id)
    with localized_app.app_context():
        initial = Newsletter.query.count()

    announcement = _soup(client.get('/admin/newsletter'))
    assert announcement.title.get_text(strip=True) == private_title
    assert announcement.select_one('h1').get_text(strip=True) == private_title
    assert announcement.select_one('button[data-confirm-message]')['data-confirm-message'] == confirmation
    bulletins = _soup(client.get('/admin/bulletins'))
    assert public_title in bulletins.title.get_text(strip=True)

    # Displaying the form and its confirmation never submits a message.
    with localized_app.app_context():
        assert Newsletter.query.count() == initial


def test_admin_virus_scan_help_is_translated_on_get(client, make_user):
    user_id, _, _ = make_user('es', is_admin=True)
    _authenticate(client, user_id)
    page = _soup(client.get('/admin/virus-scan'))
    assert page.title.get_text(strip=True) == 'Análisis de virus en bloque'
    assert 'Analiza con ClamAV todos los archivos' in page.get_text(' ', strip=True)


@pytest.mark.parametrize(('language', 'game_label', 'rlogin_help', 'msgbase_help',
                          'relay_password', 'relay_help', 'binkp_password', 'qwk_password'), [
    ('es', 'Juego de puerta DOS (DOSBox)', 'Plantilla de usuario, contraseña y modo de terminal opcional',
     'Selecciona un área solo para juegos que usen Synchronet MsgBase', 'Introduce la contraseña',
     'Este relay también envía el', 'Contraseña de sesión', 'Contraseña de descarga'),
    ('en', 'DOS Door Game (DOSBox)', 'Username template, password and optional terminal mode',
     'Select an area only for games that use Synchronet MsgBase', 'Enter password',
     'This relay also sends outbound', 'Session Password', 'Download Password'),
])
def test_advanced_admin_screens_localize_help_and_keep_choice_values(
        localized_app, client, make_user, monkeypatch, language, game_label, rlogin_help,
        msgbase_help, relay_password, relay_help, binkp_password, qwk_password):
    monkeypatch.setitem(localized_app.config, 'REGISTRY_MODE_ENABLED', True)
    user_id, _, _ = make_user(language, is_admin=True)
    _authenticate(client, user_id)

    game = _soup(client.get('/admin/games/add'))
    assert game.select_one('#game_type_select option[value=door_dos]').get_text(strip=True) == game_label
    assert rlogin_help in game.select_one('#section_door_rlogin').get_text(' ', strip=True)
    assert msgbase_help in game.select_one('#section_door_synchronet').get_text(' ', strip=True)

    smtp = _soup(client.get('/admin/smtp'))
    assert smtp.select_one('input[name=password]')['placeholder'] == relay_password
    assert relay_help in smtp.get_text(' ', strip=True)

    binkp = _soup(client.get('/admin/echomail/hub/binkp/new'))
    qwk = _soup(client.get('/admin/echomail/hub/qwk/new'))
    assert binkp_password in binkp.get_text(' ', strip=True)
    assert qwk_password in qwk.get_text(' ', strip=True)


def test_custom_form_validator_messages_are_request_local(localized_app):
    for language, message in [
        ('es', 'El identificador solo admite letras, números, guiones y guiones bajos.'),
        ('en', 'Slug may only contain letters, numbers, hyphens, and underscores.'),
    ]:
        with localized_app.test_request_context():
            from flask import session

            session['language'] = language
            form = GameCategoryForm(data={'name': 'Examples', 'slug': 'bad slug'}, meta={'csrf': False})
            assert not form.validate()
            assert form.slug.errors == [message]
