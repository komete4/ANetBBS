"""Local synthetic-lab evidence helpers; never export payload bytes."""
import base64
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3

BASE = '938c5b94d96d5541a7272b46de3edd31d417fa8d'
CANDIDATE = '81440b7842d1ba53ca8ec78bf1632109e5fb360f'


def need(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load(path):
    return json.loads(Path(path).read_text())


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False)
        stream.write('\n')


def verify_source(source, manifest, revision):
    source = Path(source).resolve()
    expected = load(manifest)
    need(expected['revision'] == revision, 'Wrong source manifest revision')
    files = expected['files']
    need(isinstance(files, dict) and files, 'Missing complete source manifest')
    for name in files:
        relative = Path(name)
        need(not relative.is_absolute() and '..' not in relative.parts, 'Unsafe source manifest path')
    actual = {str(p.relative_to(source)): sha(p) for p in source.rglob('*') if p.is_file()}
    need(actual == files, 'Source differs from frozen complete manifest')
    return {'revision': revision, 'files': len(files), 'manifest_sha256': sha(manifest)}


def guard(state, evidence):
    need(os.name == 'posix' and os.uname().sysname == 'Linux', 'Linux disposable container only')
    need(os.geteuid() != 0, 'Run the application lab as an unprivileged user')
    need(sorted(p.name for p in Path('/sys/class/net').iterdir()) == ['lo'], 'Container must have no network interface')
    need(not Path('/var/run/docker.sock').exists(), 'Do not expose a Docker socket')
    need(Path(state).resolve() == Path('/state'), 'Mount this phase state only at /state')
    need(Path(evidence).resolve().is_relative_to(Path('/out')), 'Evidence belongs under isolated /out')
    os.umask(0o077)


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def value(item):
    if isinstance(item, bytes):
        return {'sqlite_blob_base64': base64.b64encode(item).decode()}
    return item


def database_snapshot(database):
    with closing(sqlite3.connect(Path(database).as_uri() + '?mode=ro', uri=True)) as connection:
        integrity = connection.execute('PRAGMA integrity_check').fetchall()
        foreign = connection.execute('PRAGMA foreign_key_check').fetchall()
        need(integrity == [('ok',)] and not foreign, 'SQLite integrity/FK check failed')
        schema = [list(row) for row in connection.execute(
            'SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name')]
        tables = {}
        for row in schema:
            if row[0] != 'table':
                continue
            name = row[1]
            columns = [list(part) for part in connection.execute('PRAGMA table_xinfo(' + quoted(name) + ')')]
            rows = [[value(item) for item in part] for part in connection.execute('SELECT * FROM ' + quoted(name))]
            rows.sort(key=lambda part: json.dumps(part, ensure_ascii=True, sort_keys=True))
            foreign_keys = [list(part) for part in connection.execute('PRAGMA foreign_key_list(' + quoted(name) + ')')]
            indexes = [{'definition': list(part), 'columns': [list(column) for column in connection.execute(
                'PRAGMA index_info(' + quoted(part[1]) + ')')]}
                for part in connection.execute('PRAGMA index_list(' + quoted(name) + ')')]
            tables[name] = {'columns': columns, 'rows': rows, 'foreign_keys': foreign_keys, 'indexes': indexes}
        return {'integrity_check': ['ok'], 'foreign_key_check': [], 'schema': schema,
                'user_version': connection.execute('PRAGMA user_version').fetchone()[0], 'tables': tables}


def file_snapshot(state):
    state = Path(state)
    return {str(p.relative_to(state)): {'sha256': sha(p), 'bytes': p.stat().st_size,
                                      'mode': oct(p.stat().st_mode & 0o777)}
            for p in sorted(state.rglob('*')) if p.is_file()}


def snapshot(state):
    database = Path(state) / 'data/anetbbs.db'
    need(database.is_file(), 'Missing synthetic application database')
    return {'database': database_snapshot(database), 'files': file_snapshot(state)}
