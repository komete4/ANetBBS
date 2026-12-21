"""The chosen web MOTD follows the active language, with weights preserved."""

from collections import Counter
import random

from anetbbs.models import MotdEntry, User, db
from tests.test_spanish_localization import (
    _authenticate, _overrides, _post, _soup, client, localized_app, make_user,
)


_STOCK_ES = (
    '¡Te damos la bienvenida a GKS BBS!',
    '¿Conoces los juegos de puerta? Pulsa G en el menú principal.',
    'Consulta las novedades en Herramientas → Boletines.',
    '¿Te apetece charlar? Encontrarás IRC y MRC en el menú Chat.',
)
_STOCK_EN = (
    'Welcome back to GKS BBS!',
    'Did you know we have door games? Press G from the main menu.',
    'Bulletins keep you up to date — check Tools → Bulletins.',
    'Want to chat in real time? IRC and MRC are both available under Chat.',
)
_GKS_ES_EN = (
    ('¿Te apetece charlar? Entra en #gks desde el portal IRC o desde el menú Chat.',
     'Feel like chatting? Join #gks from the IRC portal or the Chat menu.'),
    ('Ponte al día con las novedades de GKS en Herramientas → Boletines.',
     'Catch up on GKS news under Tools → Bulletins.'),
    ('¿Has oído hablar de los juegos door? En el wiki de GKS contamos qué son y de dónde vienen las BBS.',
     'Heard of door games? The GKS wiki explains what they are and where BBSes came from.'),
    ('¡Te damos la bienvenida a GKS BBS! Si acabas de llegar, empieza por la guía del wiki.',
     'Welcome to GKS BBS! If you are new here, start with the guide on the wiki.'),
)


def test_rotating_motds_follow_saved_preference_and_preserve_custom_text(
        localized_app, client, make_user, monkeypatch):
    monkeypatch.setitem(localized_app.config, 'BBS_NAME', 'GKS BBS')
    user_id, _, _ = make_user('es', access_level=10)
    _authenticate(client, user_id)
    custom = _STOCK_ES[0] + ' <aviso propio> & música.'
    inactive = 'Un aviso desactivado.'
    sources = tuple(zip(_STOCK_ES, _STOCK_EN)) + _GKS_ES_EN
    expected_pool = Counter({spanish: 1 for spanish, _ in sources})
    expected_pool[_STOCK_ES[0]] = 3
    expected_pool[_STOCK_EN[1]] = 2
    expected_pool[custom] = 4
    with localized_app.app_context():
        db.session.add_all(MotdEntry(text=text, weight=weight, is_active=True)
                           for text, weight in expected_pool.items())
        db.session.add(MotdEntry(text=inactive, weight=9, is_active=False))
        db.session.commit()

    original_choice = random.choice
    chosen = _STOCK_ES[0]
    chooser_calls = []

    def choose(pool):
        if custom not in pool:
            return original_choice(pool)
        assert Counter(pool) == expected_pool
        chooser_calls.append(chosen)
        return chosen

    monkeypatch.setattr(random, 'choice', choose)
    spanish_override = 'Traducción de SysOp para juegos de puerta.'
    with _overrides(localized_app, **{'gks.admin.aux.setup.motd_doors': spanish_override}):
        for language in ('en', 'es'):
            response = _post(client, '/language', {'language': language, 'return_to': '/'})
            assert response.status_code == 302 and response.headers['Location'] == '/'
            with localized_app.app_context():
                assert db.session.get(User, user_id).language == language
            cases = [(spanish, english if language == 'en' else spanish) for spanish, english in sources]
            if language == 'es':
                cases[1] = (_STOCK_ES[1], spanish_override)
            cases += [(_STOCK_EN[1], _STOCK_EN[1] if language == 'en' else spanish_override),
                      (custom, custom)]
            for chosen, expected in cases:
                calls_before = len(chooser_calls)
                page = _soup(client.get('/'))
                assert chooser_calls[calls_before:] == [chosen]
                assert page.html['lang'] == language
                assert page.select_one('.cabros-motd em').get_text(strip=True) == expected
                assert page.select_one('.footer p').get_text(strip=True) == '☆ ' + expected
                assert page.select_one('aviso') is None

            chosen = _STOCK_ES[0]
            page = _soup(client.get('/boards/'))
            expected = _STOCK_EN[0] if language == 'en' else _STOCK_ES[0]
            assert page.select_one('.cabros-motd') is None
            assert page.select_one('.footer p').get_text(strip=True) == '☆ ' + expected

    with localized_app.app_context():
        rows = MotdEntry.query.all()
        assert {row.text: row.weight for row in rows if row.is_active} == expected_pool
        assert [(row.text, row.weight) for row in rows if not row.is_active] == [(inactive, 9)]


def test_setup_wizard_keeps_stock_examples_in_order(localized_app, client, make_user, monkeypatch):
    monkeypatch.setitem(localized_app.config, 'BBS_NAME', 'GKS BBS')
    for language, expected in (('en', _STOCK_EN), ('es', _STOCK_ES)):
        user_id, _, _ = make_user(language, is_admin=True)
        _authenticate(client, user_id)
        page = _soup(client.get('/admin/setup-wizard'))
        assert tuple(field['value'] for field in page.select('input[name=motd][value]')) == expected
