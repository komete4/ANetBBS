"""Fixture mechanics shared by upload regressions, never service policy."""
import gc
import sys
from unittest.mock import patch

from sqlalchemy.pool import NullPool


def use_disposable_sqlite_connections(test_class, config_module):
    """Avoid retaining a Windows SQLite file beyond its test class."""
    original = config_module.TestingConfig.SQLALCHEMY_ENGINE_OPTIONS
    config_module.TestingConfig.SQLALCHEMY_ENGINE_OPTIONS = {
        **original, 'poolclass': NullPool}
    test_class.addClassCleanup(setattr, config_module.TestingConfig,
                              'SQLALCHEMY_ENGINE_OPTIONS', original)


def clean_scanner_fixture(test_class):
    """A clean-upload scenario must simulate an actual successful scan."""
    from anetbbs.features.virus_scan import ScanResult
    scanner = patch('anetbbs.features.virus_scan.scan_path',
                    return_value=ScanResult(False, '', 'clean', True))
    scanner.start()
    test_class.addClassCleanup(scanner.stop)


def dispose_fixture_database(app):
    from anetbbs.models import db
    apps = [app]
    cached = getattr(sys.modules.get('anetbbs.features.bbs_ui'), '_cached_app', None)
    if cached is not None and cached is not app and \
            cached.config.get('SQLALCHEMY_DATABASE_URI') == app.config.get('SQLALCHEMY_DATABASE_URI'):
        apps.append(cached)
    for owned_app in apps:
        with owned_app.app_context():
            db.session.remove()
            db.engine.dispose()
    gc.collect()
