"""Read-only pytest reporting hook for a separate diagnostic repetition only."""
import hashlib
import json
from pathlib import Path
import sqlite3


def pytest_runtest_makereport(item, call):
    if call.when != 'call' or 'test_bbs_ui_file_quota.py' not in item.nodeid:
        return
    app = item.instance.app
    roots = {key: str(app.config.get(key)) for key in ('UPLOADS_DIR', 'DATA_DIR', 'INSTALL_DIR', 'SQLALCHEMY_DATABASE_URI')}
    observed = {'nodeid': item.nodeid, 'outcome': 'failed' if call.excinfo else 'passed',
                'app_configuration': roots, 'observation_only': True, 'injected_mocks': False}
    if call.excinfo:
        for entry in call.excinfo.traceback:
            if entry.frame.code.name != item.originalname:
                continue
            local = entry.frame.f_locals
            raw = local.get('f')
            if isinstance(raw, dict):
                observed['file_argument'] = {key: value for key, value in raw.items()
                                            if isinstance(value, (str, int, float, bool, type(None)))}
                path = Path(raw['path'])
                observed['file'] = {'path': str(path), 'bytes': path.stat().st_size,
                                    'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                                    'under_app_uploads_root': path.resolve().is_relative_to(Path(roots['UPLOADS_DIR']).resolve())}
            if 'mock_send' in local:
                observed['original_fixture_send_file_mock_call_count'] = local['mock_send'].call_count
            if 'session' in local:
                observed['terminal_transcript'] = local['session'].transcript()
    # The fixture has already closed its app context; open only a read-only SQLite connection.
    with app.app_context():
        from anetbbs.models import db
        database = db.engine.url.database
    observed['database_path'] = database
    connection = sqlite3.connect(Path(database).as_uri() + '?mode=ro', uri=True)
    try:
        observed['integrity_check'] = connection.execute('PRAGMA integrity_check').fetchall()
        observed['foreign_key_check'] = connection.execute('PRAGMA foreign_key_check').fetchall()
        observed['table_counts'] = {name: connection.execute('SELECT count(*) FROM "' + name + '"').fetchone()[0]
                                  for name in ('users', 'file_areas', 'file_uploads', 'file_quota_usage', 'user_activities')}
        if 'file' in observed:
            path = observed['file']['path']
            observed['matching_published_uploads'] = connection.execute(
                'SELECT id,filename,file_area_id,is_public FROM file_uploads WHERE file_path=?', (path,)).fetchall()
            observed['matching_area_storage_roots'] = connection.execute(
                'SELECT id,storage_path,is_active FROM file_areas WHERE storage_path=?',
                (str(Path(path).parent),)).fetchall()
        for name in ('file_quota_usage', 'user_activities'):
            cursor = connection.execute('SELECT * FROM "' + name + '"')
            observed[name] = {'columns': [field[0] for field in cursor.description], 'rows': cursor.fetchall()}
    finally:
        connection.close()
    target = Path('/out') / ('observation-' + item.originalname + '.json')
    target.write_text(json.dumps(observed, indent=2) + '\n', encoding='utf-8')
