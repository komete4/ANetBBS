"""Exercise auxiliary administration UI with synthetic rows and no live services."""

import json
import re

import pytest

from anetbbs.models import (
    FileArea, FsxnetLastCaller, FsxnetOneliner, HatchQueue, InternetMail,
    LoginModule, MailConfig, PeerBbs, RegistryEntry, SocialPost, TicFile, db,
)
from tests.test_spanish_localization import (
    _authenticate, _post, _soup, client, localized_app, make_user,
)


def _text(page):
    return page.get_text(' ', strip=True)


@pytest.mark.parametrize(('language', 'unit_label', 'visible_state', 'pulse_health'), [
    ('es', 'Web y federación', 'activo/en ejecución', 'Todos los servicios supervisados funcionan'),
    ('en', 'Web + Federation', 'active/running', 'All monitored systems healthy'),
])
def test_control_and_pulse_keep_raw_states_and_localize_labels(
        client, make_user, monkeypatch, language, unit_label, visible_state, pulse_health):
    from anetbbs.web import control

    user_id, _, _ = make_user(language, is_admin=True)
    _authenticate(client, user_id)
    monkeypatch.setattr(control, '_enrich_unit', lambda _, unit: {
        **unit, 'active': 'active', 'sub': 'running', 'is_running': True,
        'unit_display': control.unit_display_name(unit['unit']),
        'ports': [], 'pid': '18', 'listener_summary': 'unknown',
    })

    page = _soup(client.get('/admin/control/'))
    card = page.select_one('[data-unit=anetbbs-web]')
    assert unit_label in _text(card)
    assert card.select_one('.scc-unit').get_text(strip=True) == control.unit_display_name('anetbbs-web')
    assert card.select_one('[data-role=state-text]').get_text(strip=True) == visible_state
    assert card.select_one('[data-role=state-text]')['title'] == 'active/running'
    assert card.select_one('button[data-confirm-message]')['data-confirm-message'].startswith(
        '¿Reiniciar' if language == 'es' else 'Restart')
    raw = client.get('/admin/control/status.json').get_json()['services'][0]
    assert raw['active'] == 'active' and raw['sub'] == 'running'

    page = _soup(client.get('/admin/pulse/'))
    assert json.loads(page.select_one('#pulse-labels').string)['all_healthy'] == pulse_health


def test_security_preflight_and_setup_display_localized_states(
        localized_app, client, make_user, monkeypatch):
    from anetbbs.web import preflight, security_admin

    user_id, _, _ = make_user('es', is_admin=True)
    _authenticate(client, user_id)
    monkeypatch.setattr(security_admin, '_load_report', lambda: None)
    empty = _soup(client.get('/admin/security/'))
    assert 'para generar un informe' in _text(empty)

    report = {'apt_total': 1, 'apt_security': 1, 'pip_total': 1, 'generated_at': '2030-01-01',
              'apt': [{'name': 'apt-lab', 'current': '1', 'latest': '2', 'source': 'LAB', 'security': True}],
              'pip': [{'name': 'pip-lab', 'current': '1', 'latest': '2'}],
              'errors': []}
    monkeypatch.setattr(security_admin, '_load_report', lambda: report)
    populated = _soup(client.get('/admin/security/'))
    assert 'Pip no proporciona datos de CVE.' in _text(populated)

    report.update(pip_total=0, pip=[], errors=['pip scan failed: external diagnostic: ñ'])
    partial = _soup(client.get('/admin/security/'))
    assert 'Falló el análisis con pip: external diagnostic: ñ' in _text(partial)
    assert 'Análisis incompleto.' in _text(partial)
    assert [row.get_text(strip=True) for row in partial.select('.sec-empty')] == [
        'Comprobación no disponible.',
    ]
    assert 'apt-lab' in _text(partial)

    monkeypatch.setattr(preflight, '_run_all', lambda cfg: [preflight._check_db(cfg), preflight._check_secret_key(cfg)])
    monkeypatch.setitem(localized_app.config, 'SECRET_KEY', 'short-synthetic-secret')
    _authenticate(client, user_id)
    page = _soup(client.get('/admin/preflight/'))
    assert 'Acceso a la base de datos' in _text(page)
    assert 'FALLO' in _text(page)
    assert 'Define SECRET_KEY en .env' in _text(page)

    wizard = _soup(client.get('/admin/setup-wizard'))
    assert any('Herramientas → Boletines.' in field['value'] for field in wizard.select('input[name=motd][value]'))
    monkeypatch.setitem(localized_app.config, 'REGISTRY_URL', '')
    result = _post(client, '/admin/setup-wizard/check-hub', {}, token_path='/admin/setup-wizard').get_json()
    assert result == {'ok': False, 'hub': '', 'detail': 'REGISTRY_URL está sin configurar'}
    assert 'Al menos un tablón propio' in _text(_soup(client.get('/admin/checklist')))


def test_modules_and_import_forms_preserve_values(localized_app, client, make_user, tmp_path):
    user_id, _, _ = make_user('es', is_admin=True)
    _authenticate(client, user_id)
    form = _soup(client.get('/admin/login-modules/new'))
    assert form.select_one('option[value=logoff]').get_text(strip=True) == 'Cierre de sesión'
    assert form.select_one('option[value=door_native]').get_text(strip=True).startswith('Programa nativo')
    script = next(script.string for script in form.find_all('script') if 'const helps' in (script.string or ''))
    helps = json.loads(re.search(r'const helps = (.+);', script).group(1))
    assert 'Límite de 30 s.' in helps['door_native']
    with localized_app.app_context():
        mod = LoginModule(name='Synthetic module ñ', event_type='logon', module_type='ansi', is_active=False)
        db.session.add(mod)
        db.session.commit()
        module_id = mod.id
    page = _soup(client.get('/admin/login-modules/'))
    assert 'Módulos de inicio de sesión' in _text(page)
    assert 'Synthetic module ñ' in _text(page)
    assert 'Desactivado' in _text(page)
    assert 'Editar módulo' in _soup(client.get(f'/admin/login-modules/{module_id}/edit')).title.get_text()

    empty = _soup(client.get('/nodelist/admin/bulk-import', query_string={'scan_dir': str(tmp_path)}))
    assert 'No se han encontrado listas de nodos en' in _text(empty)
    (tmp_path / 'NODELIST.001').write_text('; synthetic nodelist\n')
    listing = _soup(client.get('/nodelist/admin/bulk-import', query_string={'scan_dir': str(tmp_path)}))
    assert 'Archivos candidatos en' in _text(listing)
    assert listing.select_one('input[name="domain__NODELIST.001"]')['placeholder'].startswith('Por ejemplo')
    assert 'Importar lista de nodos' in _soup(client.get('/nodelist/admin/upload')).title.get_text()
    areas = _soup(client.get('/admin/file-areas/bulk_import'))
    assert 'directorio base para importar las áreas solo en la cola' in _text(areas)
    assert 'Archivos de juegos' in areas.select_one('textarea[name=echolist]')['placeholder']


@pytest.mark.parametrize(('language', 'caller_help', 'menu_path', 'field_glosses', 'slug_help', 'examples'), [
    ('es', 'Para bots y cuentas de servicio.', 'Administración → Usuarios → Gestionar',
     ('texto de una línea', 'texto de varias líneas', 'URL con enlace', 'valor numérico'),
     'El slug se guarda', ('Archivos de juegos', 'Área de archivos TQW', 'formato de la red troncal FidoNet')),
    ('en', 'For bots and service accounts.', 'Admin → Users → Manage',
     ('single-line text', 'multi-line text', 'URL with link', 'numeric value'),
     'The slug is stored', ('Game files', 'TQW File Echo', 'FidoNet backbone style')),
])
def test_admin_help_and_examples_preserve_technical_values(
        client, make_user, language, caller_help, menu_path, field_glosses, slug_help, examples):
    user_id, _, _ = make_user(language, is_admin=True)
    _authenticate(client, user_id)
    callers = _soup(client.get('/admin/lastcallers/'))
    assert caller_help in _text(callers) and menu_path in _text(callers)
    assert 'fsxNet IBLC' in _text(callers)

    fields = _soup(client.get('/admin/custom-fields'))
    assert all(gloss in _text(fields) for gloss in field_glosses)
    assert {'text', 'textarea', 'url', 'number', 'select'} <= {
        code.get_text(strip=True) for code in fields.select('code')}

    categories = _soup(client.get('/admin/file-areas/categories'))
    assert slug_help in _text(categories)

    areas = _soup(client.get('/admin/file-areas/bulk_import'))
    example = areas.select_one('pre').get_text()
    assert example.splitlines()[0].startswith('FILES_GAMES     ')
    assert example.splitlines()[1].startswith('TQW_FILES       - ')
    assert all(description in example for description in examples)


def test_fsxnet_peers_and_social_with_and_without_rows(localized_app, client, make_user, monkeypatch):
    user_id, _, _ = make_user('es', is_admin=True)
    _authenticate(client, user_id)
    for key in ('BLUESKY_HANDLE', 'BLUESKY_APP_PASSWORD', 'MASTODON_INSTANCE_URL', 'MASTODON_ACCESS_TOKEN'):
        monkeypatch.setitem(localized_app.config, key, '')
    empty_social = _soup(client.get('/admin/social/'))
    assert 'Faltan las credenciales de las dos plataformas.' in _text(empty_social)
    assert 'Pendientes (0)' in _text(empty_social)
    assert 'FSX_DAT' in _text(_soup(client.get('/admin/fsxnet/')))
    response = _post(client, '/admin/fsxnet/settings', {'ibol_enabled': 'on'},
                     token_path='/admin/fsxnet/', follow_redirects=True)
    assert 'Elige una red para activar fsxNet IBOL/IBLC.' in _text(_soup(response))

    with localized_app.app_context():
        db.session.add_all([
            FsxnetOneliner(author='Ada', source_bbs='External LAB', body='A remote oneliner ñ'),
            FsxnetLastCaller(alias='Ada', bbs_name='External LAB', remote_date_str='30/03'),
            PeerBbs(name='Peer listing LAB', hostname='directory.example.invalid', is_active=False),
            RegistryEntry(name='Federation LAB', host='federation.example.invalid', contact_email='lab@example.invalid'),
            SocialPost(trigger_kind='manual', trigger_label='Manual post', dedupe_key='aux-test-post', text='My draft ñ'),
        ])
        db.session.commit()
    monkeypatch.setitem(localized_app.config, 'REGISTRY_MODE_ENABLED', True)
    assert 'A remote oneliner ñ' in _text(_soup(client.get('/admin/fsxnet/')))
    local = _soup(client.get('/bbses/admin'))
    assert 'Entradas locales' in _text(local) and 'Peer listing LAB' in _text(local)
    health = _soup(client.get('/admin/peers/'))
    assert 'Federation LAB' in _text(health) and 'nunca' in _text(health)
    social = _soup(client.get('/admin/social/'))
    assert 'Pendientes (1)' in _text(social) and social.find('textarea').get_text() == 'My draft ñ'
    assert social.select_one('[data-confirm-message]')['data-confirm-message'].startswith('¿Publicar')


def test_mail_and_tic_preserve_message_and_protocol_content(localized_app, client, make_user):
    user_id, _, _ = make_user('es', is_admin=True, email_enabled=True)
    _authenticate(client, user_id)
    admin_mail = _soup(client.get('/admin/mail'))
    assert 'Incluye el original y el texto decodificado del correo entrante' in _text(admin_mail)
    assert '<usuario>@<tu dominio>' in _text(admin_mail)
    empty_tic = _soup(client.get('/admin/tic-log'))
    assert 'synthetic.bin' not in _text(empty_tic)

    with localized_app.app_context():
        cfg = MailConfig.get()
        cfg.enabled = True
        cfg.domain = 'mail.example.invalid'
        tic = TicFile(area_tag='SYNTH.TEST', filename='synthetic.bin', status='skipped',
                      path='["1200:1/1"]', raw_content='FILE synthetic.bin',
                      error_message='remote diagnostic ñ')
        area = FileArea(tag='SYNTH.TEST', name='Auxiliary lab area')
        mail = InternetMail(user_id=user_id, status='quarantine', from_name='External LAB',
                            from_addr='remote@example.invalid', to_addr='lab@mail.example.invalid',
                            subject='Synthetic subject ñ', body='¿Este texto se conserva? ¡Sí!')
        db.session.add_all([tic, area, mail])
        db.session.flush()
        db.session.add(HatchQueue(file_area_id=area.id, peer_address='1200:1/1',
                                  binary_path='synthetic.bin', filename='synthetic.bin',
                                  status='failed', error_message='remote error ñ'))
        db.session.commit()
        tic_id, mail_id = tic.id, mail.id
    inbound = _soup(client.get('/admin/tic-log'))
    assert 'omitido' in _text(inbound) and 'remote diagnostic ñ' in _text(inbound)
    detail = _soup(client.get(f'/admin/tic-log/{tic_id}'))
    assert '(sin archivar)' in _text(detail) and 'FILE synthetic.bin' in _text(detail)
    assert 'PATH' in _text(detail) and '1200:1/1' in _text(detail)
    assert 'remote error ñ' in _text(_soup(client.get('/admin/hatch-log?status=failed')))
    inbox = _soup(client.get('/mail/'))
    assert 'Sin leer' in _text(inbox) and inbox.select_one('button[aria-label=Eliminar]')
    message = _soup(client.get(f'/mail/{mail_id}'))
    assert '¿Este texto se conserva? ¡Sí!' in _text(message) and 'Synthetic subject ñ' in _text(message)
