"""Pure presentation fallbacks; no application factory, database or listener."""
from types import SimpleNamespace
import unittest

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

    def test_category_translation_preserves_custom_names(self):
        translator = lambda key, source: {'terminal.games.category.action': 'Acción'}.get(key, source)
        self.assertEqual(category_label('action', 'Action', translator), 'Acción')
        self.assertEqual(category_label('action', 'My custom action games', translator),
                         'My custom action games')


if __name__ == '__main__':
    unittest.main()
