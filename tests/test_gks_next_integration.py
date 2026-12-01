"""Synthetic interaction checks for the GKS drain/localization merge.

Exercise the real factory, WSGI admission boundary and normal-account forms
with CSRF enabled. No signals, production data, listeners or network services
are used. Separate process tests cover Eventlet transports and process exit.
"""
from html.parser import HTMLParser
import logging
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import anetbbs.config as cfg


class _Forms(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.forms, self.options = {}, {}
        self.current, self.select, self.option = None, None, None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'form':
            self.current = self.forms.setdefault(attrs.get('action'), {})
        elif tag == 'input' and self.current is not None:
            self.current[attrs.get('name')] = attrs.get('value', '')
        elif tag == 'select':
            self.select = attrs.get('name')
        elif tag == 'option' and self.select is not None:
            self.option = [attrs.get('value', ''), '']

    def handle_data(self, data):
        if self.option is not None:
            self.option[1] += data

    def handle_endtag(self, tag):
        if tag == 'form':
            self.current = None
        elif tag == 'option' and self.option is not None:
            self.options.setdefault(self.select, []).append(tuple(self.option))
            self.option = None
        elif tag == 'select':
            self.select = None


class GKSNextInteractionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix='gks-next-integration-')
        root = Path(cls._tmp.name)
        data = root / 'data'
        data.mkdir()
        cls._env = patch.dict(os.environ, {
            'FLASK_ENV': 'testing', 'ANETBBS_SCHEMA_MIGRATE_ONLY': '1',
            'GKS_DRAIN_ENABLED': '1',
            'GKS_DRAIN_RECEIPT_DIR': str(data / 'drain'),
        })
        cls._env.start()
        cls._cfg = patch.multiple(
            cfg.TestingConfig, SQLALCHEMY_DATABASE_URI='sqlite:///:memory:',
            INSTALL_DIR=str(root), DATA_DIR=str(data), LOG_FILE=str(root / 'bbs.log'),
            DOWNLOADS_DIR=str(data / 'releases'),
            FILE_BULLETINS_DIR=str(data / 'bulletins'),
            ANSI_EDITOR_BROWSE_DIRS='text:' + str(data / 'text'),
            TDF_FONTS_DIR=str(data / 'tdf-fonts'), UPLOADS_DIR=str(data / 'uploads'),
            AVATARS_DIR=str(data / 'avatars'), NETWORK_JOIN_DIR=str(data / 'network_join'),
            GAMES_DATA_DIR=str(data / 'games'), ECHOMAIL_DATA_DIR=str(data / 'echomail'),
        )
        cls._cfg.start()
        from anetbbs.web_app import create_app, socketio
        from anetbbs.features.web_drain import DrainWSGIMiddleware
        cls.app = create_app('testing')
        cls.app.config.update(TESTING=True, WTF_CSRF_ENABLED=True,
                              SECRET_KEY='synthetic-gks-next-csrf-only',
                              SESSION_COOKIE_SECURE=False,
                              FILE_UPLOADS_ENABLED=False,
                              PASSWORD_RECOVERY_ENABLED=False)
        cls.socketio = socketio
        cls.controller = cls.app.extensions['gks_drain']
        if not isinstance(cls.app.wsgi_app, DrainWSGIMiddleware):
            raise AssertionError('The real factory must install the drain boundary')

    @classmethod
    def tearDownClass(cls):
        from anetbbs.features import web_drain
        from anetbbs.models import db
        if cls.controller.is_draining:
            cls.controller.resume(cls.controller.generation)
        with cls.app.app_context():
            db.session.remove()
            db.engine.dispose()
        # Restore the opt-in module instrumentation before unrelated tests.
        cls.app.config['GKS_DRAIN_ENABLED'] = False
        web_drain.install_web_drain(cls.app, cls.socketio)
        loggers = (cls.app.logger, logging.getLogger())
        owned = {h for logger in loggers for h in logger.handlers
                 if getattr(h, 'baseFilename', None)
                 and Path(h.baseFilename).resolve().is_relative_to(Path(cls._tmp.name).resolve())}
        for logger in loggers:
            for handler in owned:
                logger.removeHandler(handler)
        for handler in owned:
            handler.close()
        cls._cfg.stop()
        cls._env.stop()
        cls._tmp.cleanup()

    def setUp(self):
        from anetbbs.features import rate_limit
        from anetbbs.features.i18n import seed_default_translations
        from anetbbs.features.tagline_catalogue import SPANISH_TAGLINES
        from anetbbs.models import db, User, Board, Post, Tagline
        if self.controller.is_draining:
            self.controller.resume(self.controller.generation)
        rate_limit._buckets.clear()
        self.english, self.spanish = next(iter(SPANISH_TAGLINES.items()))
        with self.app.app_context():
            db.session.remove()
            db.drop_all()
            db.create_all()
            seed_default_translations()
            user = User(username='normal_next', email='normal-next@example.invalid',
                        is_admin=False, is_active=True, is_locked=False,
                        is_verified=True, access_level=10, language='es')
            user.set_password('Synthetic-password-42')
            board = Board(name='Synthetic integration', is_active=True,
                          min_access_level=10, min_write_level=10)
            tagline = Tagline(text=self.english, is_active=True)
            db.session.add_all([user, board, tagline])
            db.session.flush()
            root = Post(board_id=board.id, author_id=user.id,
                        subject='Existing synthetic topic', content='Historic English: ' + self.english)
            db.session.add(root)
            db.session.commit()
            self.user_id, self.board_id = user.id, board.id
            self.tagline_id, self.root_id = tagline.id, root.id
            self.historic = root.content
        self.client = self.app.test_client()
        token = self._form('/auth/login', '/auth/login')['csrf_token']
        response = self.client.post('/auth/login', data={
            'username': 'normal_next', 'password': 'Synthetic-password-42',
            'csrf_token': token,
        })
        try:
            self.assertEqual(response.status_code, 302)
        finally:
            response.close()
        with self.client.session_transaction() as session:
            self.assertEqual(session['_user_id'], str(self.user_id))

    def tearDown(self):
        from anetbbs.models import db
        if self.controller.is_draining:
            self.controller.resume(self.controller.generation)
        with self.app.app_context():
            db.session.remove()

    def _page(self, path):
        response = self.client.get(path)
        try:
            self.assertEqual(response.status_code, 200, path)
            return _Forms(response.get_data(as_text=True))
        finally:
            response.close()

    def _form(self, path, action):
        form = self._page(path).forms[action]
        self.assertTrue(form.get('csrf_token'), (path, action))
        return form

    def _drain(self):
        generation = self.controller.begin()
        # Socket cleanup is an Eventlet background task. Yield cooperatively
        # instead of blocking its executor with a native wait in this test.
        deadline = time.monotonic() + 3
        packet = self.controller.poll(generation)
        while packet['status'] != 'DRAINED' and time.monotonic() < deadline:
            self.socketio.sleep(.01)
            packet = self.controller.poll(generation)
        self.assertEqual(packet['status'], 'DRAINED', packet)
        self.assertEqual(packet['active_total'], 0)
        self.assertEqual(packet['generation'], generation)
        return generation

    def _assert_rejected(self, path, data):
        response = self.client.post(path, data=data)
        try:
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers['Retry-After'], '60')
            self.assertNotIn('Set-Cookie', response.headers)
        finally:
            response.close()

    def test_language_change_is_blocked_before_mutation_and_resumes_with_es(self):
        from anetbbs.models import db, User
        path = f'/boards/{self.board_id}/new'
        form = self._form(path, '/language')
        generation = self._drain()
        self._assert_rejected('/language', {
            'language': 'en', 'return_to': path, 'csrf_token': form['csrf_token'],
        })
        with self.app.app_context():
            user = db.session.get(User, self.user_id)
            self.assertEqual(user.language, 'es')
            self.assertFalse(user.is_admin)
            self.assertEqual(user.access_level, 10)
        self.controller.resume(generation)
        self.assertEqual(dict(self._page(path).options['tagline_id'])[str(self.tagline_id)],
                         self.spanish)
        for language in ('en', 'es'):
            token = self._form(path, '/language')['csrf_token']
            response = self.client.post('/language', data={
                'language': language, 'return_to': path, 'csrf_token': token,
            })
            try:
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers['Location'], path)
            finally:
                response.close()
            with self.app.app_context():
                self.assertEqual(db.session.get(User, self.user_id).language, language)
        self.assertFalse(self.app.config['FILE_UPLOADS_ENABLED'])

    def test_new_topic_and_reply_with_spanish_tagline_wait_for_reopened_admission(self):
        from anetbbs.models import db, Post, Tagline
        new = f'/boards/{self.board_id}/new'
        reply = f'/boards/post/{self.root_id}/reply'
        requests = [(new, new), (reply, f'/boards/post/{self.root_id}')]
        tokens = [self._form(page, action)['csrf_token'] for action, page in requests]
        generation = self._drain()
        for (action, _page), token in zip(requests, tokens):
            with self.subTest(blocked_action=action):
                self._assert_rejected(action, {
                    'subject': 'Admitted only after resume', 'content': 'Synthetic body.',
                    'tagline_id': str(self.tagline_id), 'csrf_token': token,
                })
        with self.app.app_context():
            self.assertEqual(Post.query.count(), 1)
            self.assertEqual(db.session.get(Post, self.root_id).content, self.historic)
            self.assertEqual(db.session.get(Tagline, self.tagline_id).text, self.english)
        self.controller.resume(generation)
        for action, page in requests:
            with self.subTest(resumed_action=action):
                parsed = self._page(page)
                self.assertEqual(dict(parsed.options['tagline_id'])[str(self.tagline_id)],
                                 self.spanish)
                token = parsed.forms[action]['csrf_token']
                response = self.client.post(action, data={
                    'subject': 'Admitted only after resume', 'content': 'Synthetic body.',
                    'tagline_id': str(self.tagline_id), 'csrf_token': token,
                })
                try:
                    self.assertEqual(response.status_code, 302, response.get_data(as_text=True))
                finally:
                    response.close()
        with self.app.app_context():
            published = Post.query.filter(Post.id != self.root_id).order_by(Post.id).all()
            self.assertEqual(len(published), 2)
            self.assertEqual([p.parent_id for p in published], [None, self.root_id])
            for post in published:
                self.assertEqual(post.author_id, self.user_id)
                self.assertEqual(post.content, 'Synthetic body.\n\n-- \n' + self.spanish + '\n')
            self.assertEqual(db.session.get(Post, self.root_id).content, self.historic)
            self.assertEqual(db.session.get(Tagline, self.tagline_id).text, self.english)


if __name__ == '__main__':
    unittest.main()
