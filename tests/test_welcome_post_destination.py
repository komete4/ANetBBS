"""An existing private introduction thread stays private across the login link."""
from urllib.parse import parse_qs, urlencode, urlsplit
from uuid import uuid4

import pytest

from anetbbs.models import Board, IpBan, Post, db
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
        localized_app, client, introduction):
    user_id, _, destination = introduction
    _authenticate(client, user_id)
    _language(client, 'es')
    page = _soup(client.get('/'))
    link = page.find('a', string=lambda text: text and text.strip() == 'Preséntate aquí')
    assert link['href'] == destination
    for _ in range(15):
        response = client.get('/auth/login', query_string={'next': destination})
        assert response.status_code == 302 and response.location == destination
    with localized_app.app_context():
        assert IpBan.query.count() == 0


@pytest.mark.parametrize('destination', [
    'https://other.invalid/', '//other.invalid/', '/\\other.invalid/',
    '/\\\\other.invalid/', 'javascript:alert(1)', 'https://[invalid',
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
