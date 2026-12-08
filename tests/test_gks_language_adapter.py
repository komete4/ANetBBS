"""Language preferences with real Flask-Login and synthetic memory SQLite.

No full application factory, listener or external service is started.
"""
from contextlib import contextmanager

from flask import Flask, session
from flask_login import LoginManager, UserMixin, login_user
import pytest
from sqlalchemy import event

from anetbbs.features.i18n import current_language, translate
from anetbbs.models import MenuTranslation, db


class _AdapterUser(UserMixin):
    id = 'language-adapter'
    username = 'Adapter'


@pytest.fixture
def language_app():
    app = Flask(__name__)
    app.config.update(TESTING=True, SECRET_KEY='synthetic-language-adapter',
                      SQLALCHEMY_DATABASE_URI='sqlite:///:memory:')
    db.init_app(app)
    manager = LoginManager(app)

    @manager.user_loader
    def load_user(identifier):
        return None

    queries = []

    def track(_connection, _cursor, statement, _parameters, _context, _many):
        queries.append(statement)

    with app.app_context():
        MenuTranslation.__table__.create(db.engine)
        db.session.add(MenuTranslation(lang='es', key='synthetic.label', text='Texto {count}'))
        db.session.commit()
        engine = db.engine
        event.listen(engine, 'before_cursor_execute', track)
    try:
        yield app, queries
    finally:
        with app.app_context():
            db.session.remove()
            event.remove(engine, 'before_cursor_execute', track)
            engine.dispose()


@contextmanager
def language_request(app, user=None, selected=None, cookie=None):
    headers = {'Cookie': 'anetbbs_language=' + cookie} if cookie is not None else {}
    with app.test_request_context('/', headers=headers):
        if user is not None:
            login_user(user)
        if selected is not None:
            session['language'] = selected
        yield


@pytest.mark.parametrize('selected', [None, 'es'])
def test_authenticated_adapter_without_language_defaults_to_query_free_english(language_app, selected):
    app, queries = language_app
    with language_request(app, _AdapterUser(), selected=selected, cookie='es'):
        assert current_language() == 'en'
        assert translate('synthetic.label', 'Source {count}', count=2) == 'Source 2'
        assert queries == []


@pytest.mark.parametrize('preference', [None, ''])
def test_empty_account_preference_keeps_existing_english_fallback(language_app, preference):
    app, queries = language_app
    user = _AdapterUser()
    user.language = preference
    with language_request(app, user, selected='es'):
        assert current_language() == 'en'
        assert translate('synthetic.label', 'Source') == 'Source'
        assert queries == []


def test_account_spanish_preference_wins_and_uses_one_cached_catalogue_query(language_app):
    app, queries = language_app
    user = _AdapterUser()
    user.language = 'es'
    with language_request(app, user, selected='en', cookie='en'):
        assert current_language() == 'es'
        assert queries == []
        assert translate('synthetic.label', 'Source {count}', count=2) == 'Texto 2'
        assert translate('synthetic.label', 'Source {count}', count=3) == 'Texto 3'
        assert len(queries) == 1 and queries[0].lstrip().upper().startswith('SELECT')


@pytest.mark.parametrize(('selected', 'cookie'), [('en', 'es'), ('es', 'en')])
def test_anonymous_session_selection_still_wins_over_cookie(language_app, selected, cookie):
    app, queries = language_app
    with language_request(app, selected=selected, cookie=cookie):
        assert current_language() == selected
        assert queries == []


@pytest.mark.parametrize(('cookie', 'expected'), [('en', 'en'), ('es', 'es'), ('unknown', 'en'), (None, 'en')])
def test_anonymous_cookie_and_default_contract_remains_unchanged(language_app, cookie, expected):
    app, queries = language_app
    with language_request(app, cookie=cookie):
        assert current_language() == expected
        assert queries == []


def test_without_request_uses_english_without_queries(language_app):
    _app, queries = language_app
    assert current_language() == 'en'
    assert translate('synthetic.label', 'Source') == 'Source'
    assert queries == []
