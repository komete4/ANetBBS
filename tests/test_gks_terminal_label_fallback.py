"""Terminal presentation fallbacks with lightweight registration admission."""
from types import SimpleNamespace
import asyncio
import inspect
import os
import sys
import unittest
from unittest.mock import AsyncMock, Mock, patch

from anetbbs.core.session import BBSSession
from anetbbs.features.games import category_label
from anetbbs.features.i18n import terminal_label


class TerminalLabelFallbackTests(unittest.TestCase):
    def test_default_english_keeps_source_and_interpolation(self):
        session = SimpleNamespace(user={})
        self.assertEqual(terminal_label(session, 'terminal.ui.press_enter_ellipsis',
                                        'English {name}', name='caller'), 'English caller')

    def test_spanish_stock_label_is_available_without_a_factory(self):
        session = SimpleNamespace(user={'language': 'es'})
        self.assertEqual(terminal_label(session, 'terminal.ui.press_enter_ellipsis',
                                        'Press Enter...'), 'Pulsa Intro\u2026')

    def test_unknown_language_and_missing_key_keep_english(self):
        for language in ('nl', 'es'):
            with self.subTest(language=language):
                session = SimpleNamespace(user={'language': language})
                self.assertEqual(terminal_label(session, 'synthetic.missing.key',
                                                'Unchanged {count}', count=2), 'Unchanged 2')

    def test_native_session_override_receives_original_key_and_values(self):
        calls = []

        def custom(key, source, **values):
            calls.append((key, source, values))
            return 'SysOp wording'

        session = SimpleNamespace(user={'language': 'es'}, _terminal_text=custom)
        self.assertEqual(terminal_label(session, 'terminal.example', 'Source {count}',
                                        count=3), 'SysOp wording')
        self.assertEqual(calls, [('terminal.example', 'Source {count}', {'count': 3})])

    def test_async_session_translator_uses_sync_fallback_without_calling_it(self):
        session = AsyncMock()
        session.user = {'language': 'en'}
        result = terminal_label(session, 'terminal.example', 'Source {count}', count=3)
        if inspect.iscoroutine(result):
            self.addCleanup(result.close)
        self.assertEqual(result, 'Source 3')
        session._terminal_text.assert_not_called()

    def test_adapter_without_a_user_mapping_keeps_english(self):
        session = AsyncMock()
        self.assertEqual(terminal_label(session, 'terminal.example', 'Source {count}',
                                        count=3), 'Source 3')
        session._terminal_text.assert_not_called()

    def test_sync_translator_returning_coroutine_is_closed_and_ignored(self):
        results = []

        async def async_text():
            return 'Async text'

        def custom(*args, **kwargs):
            result = async_text()
            results.append(result)
            return result

        session = SimpleNamespace(user={'language': 'en'}, _terminal_text=custom)
        result = terminal_label(session, 'terminal.example', 'Source {count}', count=3)
        self.addCleanup(results[0].close)
        self.assertEqual(result, 'Source 3')
        self.assertEqual(inspect.getcoroutinestate(results[0]), inspect.CORO_CLOSED)

    def test_non_text_or_non_callable_translator_keeps_source(self):
        for translator in (None, 'not callable', lambda *args, **kwargs: 42):
            with self.subTest(translator=type(translator).__name__):
                session = SimpleNamespace(user={'language': 'en'}, _terminal_text=translator)
                self.assertEqual(terminal_label(session, 'terminal.example', 'Source {count}',
                                                count=3), 'Source 3')

    def test_category_translation_preserves_custom_names(self):
        translator = lambda key, source: {'terminal.games.category.action': 'Acción'}.get(key, source)
        self.assertEqual(category_label('action', 'Action', translator), 'Acción')
        self.assertEqual(category_label('action', 'My custom action games', translator),
                         'My custom action games')


class NativeSessionLabelDefaultsTests(unittest.TestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, {'TERMINAL_LANGUAGE': 'en'})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_uninitialized_session_keeps_english_source(self):
        session = object.__new__(BBSSession)
        self.assertEqual(session._terminal_text('terminal.example', 'Source {count}', count=2),
                         'Source 2')

    def test_non_mapping_user_and_config_keep_english_source(self):
        session = object.__new__(BBSSession)
        session.user = 'adapter'
        session.config = None
        self.assertEqual(session._terminal_text('terminal.example', 'Source'), 'Source')

    def test_missing_config_encoding_and_mode_preserve_cached_spanish(self):
        session = object.__new__(BBSSession)
        session.user = {'language': 'es'}
        session._prompt_catalogue = ('es', {'terminal.example': 'Conexión… {count}'})
        self.assertEqual(session._terminal_text('terminal.example', 'Source {count}', count=2),
                         'Conexión… 2')

    def test_config_language_works_without_a_user_mapping(self):
        session = object.__new__(BBSSession)
        session.config = {'terminal_language': 'es'}
        session._prompt_catalogue = ('es', {'terminal.example': 'Conexión'})
        self.assertEqual(session._terminal_text('terminal.example', 'Source'), 'Conexión')

    def test_user_english_preference_wins_over_terminal_default(self):
        session = object.__new__(BBSSession)
        session.user = {'language': 'en'}
        session.config = {'terminal_language': 'es'}
        self.assertEqual(session._terminal_text('terminal.example', 'Source'), 'Source')

    def test_non_string_language_uses_query_free_english_fallback(self):
        session = object.__new__(BBSSession)
        session.user = {'language': ['invalid']}
        self.assertEqual(session._terminal_text('terminal.example', 'Source'), 'Source')

    def test_cp437_still_normalizes_punctuation_without_losing_accents(self):
        session = object.__new__(BBSSession)
        session.user = {'language': 'es'}
        session.encoding = 'cp437'
        session._prompt_catalogue = ('es', {'terminal.example': 'Conexión…'})
        self.assertEqual(session._terminal_text('terminal.example', 'Source'), 'Conexión...')

    def test_ascii_mode_still_transliterates_cached_spanish(self):
        session = object.__new__(BBSSession)
        session.user = {'language': 'es'}
        session._forced_term_mode = 'ascii'
        session._prompt_catalogue = ('es', {'terminal.example': 'Conexión…'})
        self.assertEqual(session._terminal_text('terminal.example', 'Source'), 'Conexion...')


class BorrowedSessionRegistrationTests(unittest.TestCase):
    """Registration still translates messages for lightly initialized sessions.

    Use the real shared admission with an in-memory table and no listeners.
    """

    def run_gate(self, config, *, native=False):
        from flask import Flask
        from anetbbs.models import RegistrationAttempt, db

        session = object.__new__(BBSSession) if native else SimpleNamespace()
        session.write = AsyncMock()
        session.read_line = AsyncMock(return_value='wrong')
        session.read_password = AsyncMock()
        session.user_manager = Mock()
        if native:
            session.user = {'language': 'es'}
            session.encoding = 'cp437'
            session._prompt_catalogue = ('es', {
                'terminal.registration.closed': 'Conexión cerrada…',
            })
        else:
            session._client_ip = lambda: None

        app = Flask(__name__)
        app.config.update(SQLALCHEMY_DATABASE_URI='sqlite:///:memory:', **config)
        db.init_app(app)
        with app.app_context():
            RegistrationAttempt.__table__.create(db.engine)
            self.addCleanup(db.engine.dispose)
        provider = SimpleNamespace(_app=lambda: app)
        with patch.dict(sys.modules, {'anetbbs.features.bbs_ui': provider}):
            result = asyncio.run(BBSSession.handle_registration(session))
        self.assertIs(result, False)
        session.read_password.assert_not_called()
        session.user_manager.create_user.assert_not_called()
        return session

    def test_closed_registration_keeps_adapter_protocol_and_no_prompt(self):
        session = self.run_gate({'REGISTRATION_OPEN': False})
        session.write.assert_awaited_once_with(
            '\r\nNew account registration is currently closed.\r\n')
        session.read_line.assert_not_called()

    def test_email_verification_gate_does_not_prompt_or_create_user(self):
        session = self.run_gate({'REGISTRATION_OPEN': True,
                                 'REGISTRATION_REQUIRE_VERIFIED_EMAIL': True})
        session.write.assert_awaited_once_with(
            '\r\nPlease register on the BBS website to verify your email.\r\n')
        session.read_line.assert_not_called()

    def test_wrong_invite_keeps_original_prompt_and_refusal(self):
        session = self.run_gate({'REGISTRATION_OPEN': True,
                                 'REGISTRATION_INVITE_CODE': 'lab-invite'})
        session.read_line.assert_awaited_once_with('Invite code: ')
        session.write.assert_awaited_once_with('\r\nIncorrect invite code.\r\n')

    def test_native_override_and_cp437_rules_survive_shared_wrapper(self):
        session = self.run_gate({'REGISTRATION_OPEN': False}, native=True)
        session.write.assert_awaited_once_with('Conexión cerrada...')
        session.read_line.assert_not_called()


if __name__ == '__main__':
    unittest.main()
