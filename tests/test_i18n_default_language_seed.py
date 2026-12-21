"""All shipped translations are seeded once and preserve SysOp edits."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import anetbbs.config as cfg_mod

from anetbbs.features.i18n import DEFAULT_TRANSLATIONS, seed_default_translations  # noqa: E402


class DefaultLanguageSeedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from anetbbs.web_app import create_app
        from anetbbs.models import db
        with patch.object(cfg_mod.TestingConfig, 'SQLALCHEMY_DATABASE_URI', 'sqlite:///:memory:'):
            cls.app = create_app('testing')
        cls.app.config['TESTING'] = True
        with cls.app.app_context():
            db.create_all()

    @classmethod
    def tearDownClass(cls):
        from anetbbs.models import db
        with cls.app.app_context():
            db.session.remove()
            db.engine.dispose()

    def setUp(self):
        self.ctx = self.app.app_context()
        self.ctx.push()
        from anetbbs.models import db, MenuTranslation
        db.session.query(MenuTranslation).delete()
        db.session.commit()

    def tearDown(self):
        self.ctx.pop()

    def test_covers_shipped_languages_including_cabros_english(self):
        self.assertEqual(set(DEFAULT_TRANSLATIONS), {'es', 'de', 'pt', 'en'})
        self.assertEqual(DEFAULT_TRANSLATIONS['en']['cabros.home.open_terminal'], 'Open terminal')

    def test_seeds_all_rows_on_a_fresh_database(self):
        from anetbbs.models import MenuTranslation
        seed_default_translations()
        expected = sum(len(keys) for keys in DEFAULT_TRANSLATIONS.values())
        self.assertEqual(MenuTranslation.query.count(), expected)
        for lang, keys in DEFAULT_TRANSLATIONS.items():
            for key, text in keys.items():
                row = MenuTranslation.query.filter_by(lang=lang, key=key).first()
                self.assertIsNotNone(row, f'missing seeded row for {lang}/{key}')
                self.assertEqual(row.text, text)

    def test_reseeding_does_not_duplicate_rows(self):
        from anetbbs.models import MenuTranslation
        seed_default_translations()
        count_after_first = MenuTranslation.query.count()
        seed_default_translations()
        self.assertEqual(MenuTranslation.query.count(), count_after_first)

    def test_reseeding_never_overwrites_a_sysop_edit(self):
        from anetbbs.models import db, MenuTranslation
        seed_default_translations()
        row = MenuTranslation.query.filter_by(lang='es', key='nav.home').first()
        row.text = 'Sysop Custom Value'
        db.session.commit()

        seed_default_translations()

        row = MenuTranslation.query.filter_by(lang='es', key='nav.home').first()
        self.assertEqual(row.text, 'Sysop Custom Value')


if __name__ == '__main__':
    unittest.main()
