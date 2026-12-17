import pytest

from anetbbs.models import Newsletter, db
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
