"""Synthetic Linux-lab helpers. Evidence contains hashes, never database rows/secrets."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3


STATE = Path('/state')
EVIDENCE = Path('/evidence')
DATABASE = STATE / 'data/anetbbs.db'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(name, value):
    path = EVIDENCE / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def guard():
    assert os.name == 'posix' and os.geteuid() == 1000
    assert sorted(p.name for p in Path('/sys/class/net').iterdir()) == ['lo']
    assert not Path('/var/run/docker.sock').exists()
    assert int(next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines()
                    if line.startswith('CapEff:')), 16) == 0
    assert int(next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines()
                    if line.startswith('CapBnd:')), 16) == 0
    assert next(line.split()[1] for line in Path('/proc/self/status').read_text().splitlines()
                if line.startswith('NoNewPrivs:')) == '1'
    assert STATE.is_dir() and EVIDENCE.is_dir()
    os.umask(0o077)
    mounts = [line.split() for line in Path('/proc/mounts').read_text().splitlines()]
    save('runtime-isolation.json', {'uid': os.geteuid(), 'CapEff': 0, 'CapBnd': 0, 'NoNewPrivs': 1,
         'mounts': [dict(target=row[1], filesystem=row[2], options=row[3]) for row in mounts
                    if row[1] in ('/', '/tmp', '/state', '/source', '/lab', '/evidence')]})


def source_guard(kind):
    expected = load('/lab/' + kind + '-manifest.json')
    assert expected['revision'] == load('/lab/plan.json')[kind]
    actual = {p.relative_to('/source').as_posix(): sha(p) for p in Path('/source').rglob('*') if p.is_file()}
    assert actual == expected['files']
    canonical = load('/lab/' + kind + '-git-blobs.json')['files']
    assert all(Path('/source', name).stat().st_mode & 0o777 == int(row['mode'], 8) & 0o777
               for name, row in canonical.items())
    return {'revision': expected['revision'], 'blobs': len(actual), 'canonical_file_modes_verified': True}


def quote(name):
    return '"' + name.replace('"', '""') + '"'


def digest_rows(rows):
    return hashlib.sha256(json.dumps(rows, default=lambda x: {'blob_sha256': hashlib.sha256(x).hexdigest()},
                                   separators=(',', ':'), sort_keys=True).encode()).hexdigest()


def database_snapshot(path=DATABASE):
    with sqlite3.connect(Path(path).as_uri() + '?mode=ro', uri=True) as connection:
        assert connection.execute('PRAGMA integrity_check').fetchall() == [('ok',)]
        assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
        schema = [list(row) for row in connection.execute(
            'SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name')]
        tables = {}
        for kind, name, _, _ in schema:
            if kind != 'table':
                continue
            columns = [list(row) for row in connection.execute('PRAGMA table_xinfo(' + quote(name) + ')')]
            rows = connection.execute('SELECT * FROM ' + quote(name) + ' ORDER BY ' +
                                      ','.join(quote(row[1]) for row in columns)).fetchall()
            indexes = [dict(definition=list(row), columns=[list(part) for part in connection.execute(
                       'PRAGMA index_info(' + quote(row[1]) + ')')])
                       for row in connection.execute('PRAGMA index_list(' + quote(name) + ')')]
            tables[name] = {'columns': columns, 'row_count': len(rows), 'rows_sha256': digest_rows(rows),
                            'foreign_keys': [list(row) for row in connection.execute(
                                'PRAGMA foreign_key_list(' + quote(name) + ')')], 'indexes': indexes}
            if name == 'file_queue':
                tables[name]['legacy_columns'] = [row[1] for row in columns if row[1] != 'published_upload_id']
                legacy = tables[name]['legacy_columns']
                projected = connection.execute('SELECT ' + ','.join(map(quote, legacy)) +
                                               ' FROM file_queue ORDER BY id').fetchall()
                tables[name]['legacy_rows_sha256'] = digest_rows(projected)
        return {'schema': schema, 'tables': tables, 'integrity': 'ok', 'foreign_key_violations': 0,
                'user_version': connection.execute('PRAGMA user_version').fetchone()[0]}


def file_snapshot():
    values = {}
    for path in (STATE / 'data').rglob('*'):
        if not path.is_file() or path.name.startswith('anetbbs.db') or '.file-queue-migration-backups' in path.parts:
            continue
        values[path.relative_to(STATE).as_posix()] = {'sha256': sha(path), 'bytes': path.stat().st_size}
    return values


def bootstrap(source, *, failure=False, minimal_ftp=False):
    import sys
    os.environ['DATABASE_URL'] = 'sqlite:///' + str(DATABASE)
    os.environ['FLASK_ENV'] = 'production'
    sys.path.insert(0, str(source))
    import anetbbs
    assert Path(anetbbs.__file__).resolve().is_relative_to(source.resolve())
    from anetbbs import config
    assert 'ANETBBS_SCHEMA_MIGRATE_ONLY' not in os.environ
    auth_file = STATE / '.credentials.json'
    if not auth_file.exists():
        import secrets
        auth_file.write_text(json.dumps({'login': secrets.token_urlsafe(24), 'signing': secrets.token_urlsafe(32)}))
    auth = load(auth_file)
    paths = {'DATA_DIR': STATE / 'data', 'UPLOADS_DIR': STATE / 'data/uploads',
             'INSTALL_DIR': STATE, 'AVATARS_DIR': STATE / 'data/avatars',
             'NETWORK_JOIN_DIR': STATE / 'data/network_join', 'DOWNLOADS_DIR': STATE / 'data/releases',
             'FILE_BULLETINS_DIR': STATE / 'data/bulletins', 'GAMES_DATA_DIR': STATE / 'data/games',
             'ECHOMAIL_DATA_DIR': STATE / 'data/echomail', 'FTP_ROOT_DIR': STATE / 'ftp',
             'SSH_HOST_KEY_FILE': STATE / 'ssh_host_key', 'LOG_FILE': STATE / 'server.log'}
    for cls in (config.Config, config.ProductionConfig):
        for key, path in paths.items():
            setattr(cls, key, str(path))
        cls.SECRET_KEY = auth['signing']
        cls.WTF_CSRF_ENABLED = True
        cls.SQLALCHEMY_DATABASE_URI = 'sqlite:///' + str(DATABASE)
    denied = []
    real_connect = sqlite3.connect
    if failure:
        def guarded_connect(*args, **kwargs):
            connection = real_connect(*args, **kwargs)
            def authorize(action, first, second, database, trigger):
                if action == sqlite3.SQLITE_CREATE_TABLE and first == '_anetbbs_file_queue_migration':
                    denied.append({'action': 'SQLITE_CREATE_TABLE', 'table': first})
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            connection.set_authorizer(authorize)
            return connection
        sqlite3.connect = guarded_connect
    try:
        if minimal_ftp:
            from anetbbs.ftp.server import build_minimal_app
            app = build_minimal_app()
        else:
            from anetbbs.web_app import create_app
            app = create_app('production')
    finally:
        sqlite3.connect = real_connect
    assert app.testing is False and app.config.get('WTF_CSRF_ENABLED', True)
    return app, auth, denied
