"""Verify shipped catalogue upgrades and recipient-language notices."""

from urllib.parse import urlsplit

from tests.test_spanish_localization import _post, localized_app


def _sysop(app):
    from anetbbs.models import User, db

    with app.app_context():
        if User.query.filter_by(username='CastellanoLabSysop').first():
            return
        user = User(username='CastellanoLabSysop', email='castellano@example.invalid',
                    language='es', is_admin=True, access_level=100,
                    is_active=True, is_verified=True)
        user.set_password('synthetic-spanish-test')
        db.session.add(user)
        db.session.commit()


def _open_newsletter(app):
    browser = app.test_client()
    result = _post(browser, '/auth/login', {
        'username': 'CastellanoLabSysop',
        'password': 'synthetic-spanish-test',
    }, token_path='/auth/login')
    assert result.status_code == 302
    assert urlsplit(result.location).path != '/auth/login'
    page = browser.get('/admin/newsletter')
    assert page.status_code == 200
    return page.get_data(as_text=True)


def test_fresh_catalogue_shows_comunicados_and_boletines(localized_app):
    _sysop(localized_app)
    page = _open_newsletter(localized_app)
    assert '<title>Comunicados</title>' in page
    assert '¿Enviar este comunicado por mensaje privado' in page
    assert 'Aún no se han enviado comunicados.' in page

    visitor = localized_app.test_client()
    visitor.set_cookie('anetbbs_language', 'es')
    assert 'Boletines' in visitor.get('/bulletins/').get_data(as_text=True)


def test_existing_catalogue_refreshes_stock_and_preserves_a_sysop_override(localized_app):
    from anetbbs.models import MenuTranslation, db
    from anetbbs.web_app import create_app

    _sysop(localized_app)
    with localized_app.app_context():
        MenuTranslation.query.filter_by(lang='es', key='ui.heading.sysop_newsletter').one().text = (
            'Boletín del SysOp')
        MenuTranslation.query.filter_by(lang='es', key='admin.daily.newsletter_help').one().text = (
            'Aviso personalizado de esta BBS')
        MenuTranslation.query.filter_by(lang='es', key='admin.daily.newsletter_confirm').delete()
        db.session.commit()

    upgraded = create_app('testing')
    try:
        page = _open_newsletter(upgraded)
        assert '<title>Comunicados</title>' in page
        assert 'Aviso personalizado de esta BBS' in page
        assert '¿Enviar este comunicado' in page
        with upgraded.app_context():
            unchanged = MenuTranslation.query.filter_by(lang='es', key='admin.daily.newsletter_help').one()
            assert unchanged.text == 'Aviso personalizado de esta BBS'
    finally:
        with upgraded.app_context():
            db.engine.dispose()


def test_automatic_mail_uses_the_recipient_language(localized_app, monkeypatch):
    import threading

    from anetbbs import mailer
    from anetbbs.web.auth import _email_lockout_notice_async
    from anetbbs.web.profile import _notify_email_change

    class ImmediateThread:
        def __init__(self, *, target, **_kwargs):
            self.target = target

        def start(self):
            self.target()

    messages = []
    monkeypatch.setattr(threading, 'Thread', ImmediateThread)
    monkeypatch.setattr(mailer, 'smtp_enabled', lambda: True)
    monkeypatch.setattr(mailer, 'send_email', lambda *args: messages.append(args))
    with localized_app.app_context():
        _email_lockout_notice_async('esp@example.invalid', 'es')
        _notify_email_change('old@example.invalid', 'new@example.invalid', 'Muñoz', 'es')
        _email_lockout_notice_async('eng@example.invalid', 'en')

    assert messages[0][1] == 'Recuperación de contraseña bloqueada temporalmente'
    assert 'pregunta de seguridad' in messages[0][2]
    assert {msg[0] for msg in messages[1:3]} == {'old@example.invalid', 'new@example.invalid'}
    assert all('Muñoz' in msg[2] and 'contraseña' in msg[2] for msg in messages[1:3])
    assert messages[-1][1] == 'Password recovery temporarily locked'


def test_notification_titles_follow_recipient_and_preserve_message_body(localized_app):
    from anetbbs.features.notify import notify
    from anetbbs.models import Notification, User, db

    content = 'Título escrito por alguien: ¿Qué tal?'
    with localized_app.app_context():
        for language, title in [('es', 'Nuevo mensaje privado de Muñoz'),
                                ('en', 'New PM from Muñoz')]:
            user = User(username='aviso_' + language, email=language + '@example.invalid',
                        language=language)
            user.set_password('synthetic-spanish-test')
            db.session.add(user)
            db.session.commit()
            notify(user.id, 'pm', title='New PM from {sender}', title_key='notification.pm',
                   title_values={'sender': 'Muñoz'}, body=content)
            message = Notification.query.filter_by(user_id=user.id).one()
            assert message.title == title
            assert message.body == content
