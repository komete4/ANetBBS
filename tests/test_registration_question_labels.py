"""Registration labels stay separate from persisted recovery questions.

Exercise the real CSRF-protected form and signup route in a temporary app;
verification email delivery is mocked and background services are disabled.
"""
from uuid import uuid4
from unittest.mock import Mock

import pytest

from anetbbs import mailer
from anetbbs.features.i18n import seed_default_translations
from anetbbs.models import (
    DEFAULT_SECURITY_QUESTIONS, PasswordRecoverySettings, SecurityQuestion,
    SmtpConfig, User, UserSecurityAnswer, db,
)
from tests.test_spanish_localization import (
    client, localized_app, make_user, _language, _overrides, _post, _soup,
)


@pytest.fixture
def registration(localized_app, monkeypatch):
    monkeypatch.setitem(localized_app.config, 'REGISTRATION_REQUIRE_VERIFIED_EMAIL', True)
    monkeypatch.setitem(localized_app.config, 'PUBLIC_BASE_URL', 'https://bbs.example.test')
    send = Mock(return_value=(True, ''))
    monkeypatch.setattr(mailer, 'send_verification_email', send)
    with localized_app.app_context():
        recovery = PasswordRecoverySettings.get()
        old_questions = recovery.security_questions_enabled
        recovery.security_questions_enabled = True
        smtp = SmtpConfig.query.first()
        if smtp is None:
            smtp = SmtpConfig()
            db.session.add(smtp)
            db.session.flush()
        names = ('enabled', 'email_verify_enabled', 'host', 'from_address', 'use_tls', 'use_ssl')
        old_smtp = {name: getattr(smtp, name) for name in names}
        smtp.enabled = smtp.email_verify_enabled = smtp.use_tls = True
        smtp.use_ssl = False
        smtp.host = 'mail.example.test'
        smtp.from_address = 'bbs@example.test'
        db.session.commit()
    yield send
    with localized_app.app_context():
        PasswordRecoverySettings.get().security_questions_enabled = old_questions
        smtp = SmtpConfig.query.first()
        for name, value in old_smtp.items():
            setattr(smtp, name, value)
        db.session.commit()


def _payload():
    username = 'signup' + uuid4().hex[:12]
    payload = {
        'username': username, 'email': f'{username}@example.com',
        'password': 'local-registration-password',
        'password2': 'local-registration-password',
    }
    for number, question in enumerate(DEFAULT_SECURITY_QUESTIONS[:3], 1):
        payload[f'question_{number}'] = question
        payload[f'answer_{number}'] = f'local answer {number}'
    return payload


@pytest.mark.parametrize('language,prompt,pet_label,next_step', [
    ('en', 'Choose a question', 'What was the name of your first pet?',
     'After registering, check your email and open the verification link before signing in.'),
    ('es', 'Elige una pregunta', '¿Cómo se llamaba tu primera mascota?',
     'Después de registrarte, revisa tu correo y abre el enlace de verificación antes de iniciar sesión.'),
])
def test_initial_questions_are_unselected_and_labels_preserve_values(
        localized_app, client, registration, language, prompt, pet_label, next_step):
    _language(client, language)
    page = _soup(client.get('/auth/register'))
    for number in range(1, 4):
        options = page.select(f'select[name=question_{number}] option')
        assert options[0]['value'] == ''
        assert options[0].has_attr('selected')
        assert options[0].get_text(strip=True) == prompt
        assert [option['value'] for option in options[1:]] == DEFAULT_SECURITY_QUESTIONS
        assert options[1].get_text(strip=True) == pet_label
    button_group = page.select_one('input[type=submit]').parent
    assert next_step in button_group.get_text(' ', strip=True)
    assert button_group.select_one('a')['href'] == '/auth/verify/resend'
    assert ('Elige tres preguntas distintas.' if language == 'es'
            else 'Choose three different questions.') in page.get_text(' ', strip=True)
    with localized_app.app_context():
        assert [row.text for row in SecurityQuestion.query.order_by(
            SecurityQuestion.sort_order, SecurityQuestion.id)] == DEFAULT_SECURITY_QUESTIONS


@pytest.mark.parametrize('invalid', ['blank', 'duplicate', 'translated_label'])
def test_signup_still_requires_three_distinct_original_questions(
        localized_app, client, registration, invalid):
    _language(client, 'es')
    payload = _payload()
    payload['question_3'] = {
        'blank': '',
        'duplicate': payload['question_1'],
        'translated_label': '¿Cómo se llamaba tu primera mascota?',
    }[invalid]
    response = _post(client, '/auth/register', payload, token_path='/auth/register')
    assert response.status_code == 200
    page = _soup(response)
    assert page.select_one('select[name=question_3].is-invalid')
    with localized_app.app_context():
        assert User.query.filter_by(username=payload['username']).first() is None
    registration.assert_not_called()


def test_spanish_signup_saves_original_questions_and_answers(
        localized_app, client, registration):
    _language(client, 'es')
    payload = _payload()
    response = _post(client, '/auth/register', payload, token_path='/auth/register')
    assert response.status_code == 200
    registration.assert_called_once()
    with client.session_transaction() as session:
        assert '_user_id' not in session
    with localized_app.app_context():
        user = User.query.filter_by(username=payload['username']).one()
        assert user.language == 'es'
        assert not user.is_verified and not user.email_verified
        answers = {answer.question: answer for answer in user.security_answers}
        assert set(answers) == set(DEFAULT_SECURITY_QUESTIONS[:3])
        for number, question in enumerate(DEFAULT_SECURITY_QUESTIONS[:3], 1):
            assert answers[question].check_answer(payload[f'answer_{number}'])


def test_sysop_question_and_translation_overrides_preserve_saved_answer(
        localized_app, client, registration, make_user):
    custom = 'Which lab project did you join first?'
    user_id, _, _ = make_user()
    with localized_app.app_context():
        question = SecurityQuestion(text=custom, sort_order=100, is_active=True)
        answer = UserSecurityAnswer(user_id=user_id, question=DEFAULT_SECURITY_QUESTIONS[0],
                                    answer_hash=UserSecurityAnswer.hash_answer('old local answer'))
        db.session.add_all([question, answer])
        db.session.commit()
        question_id, answer_id = question.id, answer.id
    try:
        with _overrides(localized_app, **{'auth.recovery_question.first_pet': 'Pregunta local del SysOp'}):
            with localized_app.app_context():
                seed_default_translations()
            _language(client, 'es')
            page = _soup(client.get('/auth/register'))
            options = page.select('select[name=question_1] option')
            assert options[1]['value'] == DEFAULT_SECURITY_QUESTIONS[0]
            assert options[1].get_text(strip=True) == 'Pregunta local del SysOp'
            assert options[-1]['value'] == custom
            assert options[-1].get_text(strip=True) == custom
            with localized_app.app_context():
                saved = db.session.get(UserSecurityAnswer, answer_id)
                assert saved.question == DEFAULT_SECURITY_QUESTIONS[0]
                assert saved.check_answer('old local answer')
    finally:
        with localized_app.app_context():
            db.session.delete(db.session.get(SecurityQuestion, question_id))
            db.session.commit()
