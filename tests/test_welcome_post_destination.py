"""An existing private introduction thread stays private across the login link."""
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import pytest

from anetbbs.models import AutoBanConfig, Board, IpBan, Post, db
from tests.test_spanish_localization import (
    client, localized_app, make_user, _authenticate, _language, _post, _soup,
)


@pytest.fixture
def introduction(localized_app, make_user, monkeypatch):
    user_id, username, _ = make_user(language='es', access_level=10)
    with localized_app.app_context():
        board = Board(name='Existing introductions ' + uuid4().hex, min_access_level=10,
                      min_write_level=10, is_active=True)
        db.session.add(board)
        db.session.flush()
        post = Post(board_id=board.id, author_id=user_id,
                    subject='Preséntate a la comunidad', content='Existing introduction thread.')
        db.session.add(post)
        db.session.commit()
        post_id = post.id
    monkeypatch.setitem(localized_app.config, 'WELCOME_POST_ID', post_id)
    return user_id, username, f'/boards/post/{post_id}'


@pytest.fixture
def login_limits(localized_app, client):
    ip = client.environ_base['REMOTE_ADDR']
    with localized_app.app_context():
        config = AutoBanConfig.get()
        fields = ('enabled', 'attempt_limit', 'window_seconds', 'ban_duration_hours')
        previous = {field: getattr(config, field) for field in fields}
        config.enabled = True
        config.attempt_limit = 10
        config.window_seconds = 300
        config.ban_duration_hours = 1
        db.session.commit()
    yield ip
    with localized_app.app_context():
        config = AutoBanConfig.get()
        for field, value in previous.items():
            setattr(config, field, value)
        IpBan.query.filter_by(cidr=ip).delete()
        db.session.commit()


def test_welcome_link_is_opt_in(localized_app, client, monkeypatch):
    monkeypatch.setitem(localized_app.config, 'WELCOME_POST_ID', 0)
    _language(client, 'es')
    assert 'Preséntate aquí' not in _soup(client.get('/')).get_text()


def test_public_link_preserves_private_thread_without_exposing_it(client, introduction):
    _, _, destination = introduction
    _language(client, 'es')
    page = _soup(client.get('/'))
    link = page.find('a', string=lambda text: text and text.strip() == 'Preséntate aquí')
    target = urlsplit(link['href'])
    assert target.path == '/auth/login'
    assert parse_qs(target.query) == {'next': [destination]}
    assert client.get(destination).status_code == 403
    assert _soup(client.get(link['href'])).select_one('input[name=next]')['value'] == destination


@pytest.mark.parametrize('bad_username', [False, True])
def test_destination_survives_failed_login_and_success(client, introduction, bad_username):
    _, username, destination = introduction
    login_link = '/auth/login?' + urlencode({'next': destination})
    failed = _post(client, '/auth/login', {
        'username': 'missing-user' if bad_username else username,
        'password': 'wrong-password', 'next': destination,
    }, token_path=login_link)
    assert failed.status_code == 302
    assert parse_qs(urlsplit(failed.location).query) == {'next': [destination]}
    retry = _soup(client.get(failed.location))
    assert retry.select_one('input[name=next]')['value'] == destination
    success = _post(client, '/auth/login', {
        'username': username, 'password': 'localization-password', 'next': destination,
    }, token_path=failed.location)
    assert success.status_code == 302
    assert success.location == destination
    page = _soup(client.get(destination))
    assert 'Existing introduction thread.' in page.get_text()
    assert page.select_one('form[action$="/reply"]')
    assert client.get('/admin/').status_code == 403


def test_identified_normal_user_also_reaches_thread(client, introduction):
    user_id, _, destination = introduction
    _authenticate(client, user_id)
    response = client.get('/auth/login', query_string={'next': destination})
    assert response.status_code == 302
    assert response.location == destination


def test_identified_reading_does_not_consume_login_attempts(
        localized_app, client, introduction, login_limits):
    from anetbbs.features import rate_limit

    user_id, _, destination = introduction
    failed = _post(client, '/auth/login', {
        'username': 'missing-user', 'password': 'wrong-password',
    }, token_path='/auth/login')
    assert failed.status_code == 302
    bucket = 'login:' + login_limits
    previous_attempts = tuple(rate_limit._buckets[bucket])
    assert len(previous_attempts) == 1
    _authenticate(client, user_id)
    _language(client, 'es')
    page = _soup(client.get('/'))
    link = page.find('a', string=lambda text: text and text.strip() == 'Preséntate aquí')
    assert link['href'] == destination
    for _ in range(15):
        for read in (client.get, client.head):
            response = read('/auth/login', query_string={'next': destination})
            assert response.status_code == 302 and response.location == destination
    assert tuple(rate_limit._buckets[bucket]) == previous_attempts
    with localized_app.app_context():
        assert IpBan.query.filter_by(cidr=login_limits).count() == 0


def test_anonymous_reads_preserve_login_limit_and_post_triggers_auto_ban(
        localized_app, client, login_limits, monkeypatch):
    from anetbbs.features import rate_limit
    from anetbbs.web import auth

    with localized_app.app_context():
        limit = AutoBanConfig.get().attempt_limit
    bucket = 'login:' + login_limits
    token = _soup(client.get('/auth/login')).select_one('input[name=csrf_token]')['value']
    for _ in range(limit + 1):
        assert client.get('/auth/login').status_code == 200
        assert client.head('/auth/login').status_code == 200
    assert not rate_limit._buckets.get(bucket)
    with localized_app.app_context():
        assert IpBan.query.filter_by(cidr=login_limits).count() == 0

    payload = {'username': 'missing-user', 'password': 'wrong-password', 'csrf_token': token}
    for _ in range(limit):
        assert client.post('/auth/login', data=payload).status_code == 302
    attempts = tuple(rate_limit._buckets[bucket])
    assert len(attempts) == limit
    assert client.get('/auth/login').status_code == 200
    assert client.head('/auth/login').status_code == 200

    def unexpected_password_check(*args):
        pytest.fail('A blocked login verified a password')

    monkeypatch.setattr(auth, 'check_password_hash', unexpected_password_check)
    assert client.post('/auth/login', data=payload).status_code == 429
    with localized_app.app_context():
        assert IpBan.query.filter_by(cidr=login_limits).one().expires_at is not None
    assert client.get('/auth/login').status_code == 403
    assert client.head('/auth/login').status_code == 403
    assert client.post('/auth/login', data=payload).status_code == 403
    assert tuple(rate_limit._buckets[bucket]) == attempts


def test_inline_validation_error_preserves_hidden_destination(client, introduction):
    _, _, destination = introduction
    response = _post(client, '/auth/login', {
        'username': '', 'password': 'wrong-password', 'next': destination,
    }, token_path='/auth/login?' + urlencode({'next': destination}))
    page = _soup(response)
    assert page.select_one('input[name=username].is-invalid')
    assert page.select_one('input[name=next]')['value'] == destination
    with client.session_transaction() as session:
        assert '_user_id' not in session


def test_identified_post_still_requires_csrf(client, introduction):
    user_id, _, destination = introduction
    _authenticate(client, user_id)
    token = _soup(client.get('/')).select_one('input[name=csrf_token]')['value']
    assert client.post('/auth/login', data={'next': destination},
                       follow_redirects=False).status_code == 400
    response = client.post('/auth/login', data={'next': destination, 'csrf_token': token},
                           follow_redirects=False)
    assert response.status_code == 302
    assert response.location == destination


@pytest.mark.parametrize('destination', [
    'https://other.invalid/', '//other.invalid/', '/\\other.invalid/',
    '/\\\\other.invalid/', 'javascript:alert(1)', 'https://[invalid',
    '/boards/post/2\n', '/boards/post/2\r\nX-Test: value',
    '/boards/post/2\x00', '/\t//other.invalid/', '/boards/post/2\x7f',
])
@pytest.mark.parametrize('identified', [False, True])
def test_welcome_login_does_not_allow_external_redirects(
        client, introduction, destination, identified):
    user_id, username, _ = introduction
    if identified:
        _authenticate(client, user_id)
        response = client.get('/auth/login', query_string={'next': destination})
    else:
        login_link = '/auth/login?' + urlencode({'next': destination})
        response = _post(client, '/auth/login', {
            'username': username, 'password': 'localization-password', 'next': destination,
        }, token_path=login_link)
    assert response.status_code == 302
    assert response.location == '/'
