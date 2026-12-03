"""Capture a stopped real-base state, then migrate its separately mounted clone."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from common import CANDIDATE, database_snapshot, guard, load, need, save, sha, snapshot, verify_source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['capture', 'migrate'])
    parser.add_argument('--state', type=Path, default=Path('/state'))
    parser.add_argument('--evidence', type=Path, default=Path('/out/evidence'))
    parser.add_argument('--source', type=Path)
    parser.add_argument('--manifest', type=Path)
    args = parser.parse_args()
    guard(args.state, args.evidence)
    if args.action == 'capture':
        need((args.evidence / 'seed-result.json').is_file(), 'Seed process must have completed first')
        save(args.evidence / 'before-migration.json', snapshot(args.state))
        print(json.dumps({'status': 'CAPTURED_STOPPED_BASE_STATE'}))
        return
    need(args.source is not None and args.manifest is not None, 'Candidate source and manifest required')
    source = verify_source(args.source, args.manifest, CANDIDATE)
    before = load(args.evidence / 'before-migration.json')
    cloned = snapshot(args.state)
    need(cloned == before, 'Mounted clone does not exactly match the stopped original state')
    save(args.evidence / 'clone-before-migration.json', cloned)
    environment = dict(os.environ, PYTHONPATH=str(args.source), PYTHONDONTWRITEBYTECODE='1')
    command = [sys.executable, '-m', 'anetbbs.features.file_queue_schema', '--database',
               str(args.state / 'data/anetbbs.db'), '--offline-confirmed']
    process = subprocess.run(command, cwd=args.source, env=environment, capture_output=True, text=True, timeout=120)
    (args.evidence / 'migration-cli.log').write_text(process.stdout + process.stderr)
    need(process.returncode == 0, 'Actual candidate offline migration CLI failed')
    receipt = json.loads(process.stdout.splitlines()[-1])
    need(receipt['changed'] is True, 'Legacy database was not migrated')
    backup = Path(receipt['backup_path'])
    need(backup.resolve().is_relative_to(args.state) and sha(backup) == receipt['backup_sha256'], 'Invalid private migration backup')
    need(database_snapshot(backup) == before['database'], 'Verified backup differs from original legacy database')
    after = snapshot(args.state)
    old, new = before['database'], after['database']
    need(old['user_version'] == new['user_version'], 'Unrelated SQLite user version changed')
    need(set(old['tables']) == set(new['tables']), 'Migration added/removed unrelated tables')
    need([row for row in old['schema'] if row[2] != 'file_queue'] ==
         [row for row in new['schema'] if row[2] != 'file_queue'],
         'Non-queue schema objects changed or new unrelated objects appeared')
    preserved = []
    for name, table in old['tables'].items():
        if name != 'file_queue':
            need(new['tables'][name] == table, 'Unrelated table changed: ' + name)
            preserved.append(name)
    old_queue, new_queue = old['tables']['file_queue'], new['tables']['file_queue']
    old_names = [c[1] for c in old_queue['columns']]
    new_names = [c[1] for c in new_queue['columns']]
    need(new_names == old_names + ['published_upload_id'], 'Unexpected migrated queue columns')
    projected = [row[:-1] for row in new_queue['rows']]
    need(projected == old_queue['rows'] and all(row[-1] is None for row in new_queue['rows']), 'Legacy queue data/history changed')
    need(next(c for c in new_queue['columns'] if c[1] == 'file_area_id')[3] == 0, 'Gallery queue area did not become nullable')
    need(any(row[2:5] == ['file_uploads', 'published_upload_id', 'id'] for row in new_queue['foreign_keys']),
         'Publication foreign key is missing')
    need(any(index['definition'][2] == 1 and index['definition'][4] == 0
             and [column[2] for column in index['columns']] == ['published_upload_id']
             for index in new_queue['indexes']), 'Publication link is not uniquely indexed')
    for schema_row in old['schema']:
        if schema_row[0] != 'table' or schema_row[1] != 'file_queue':
            need(schema_row in new['schema'], 'Existing schema object changed: ' + schema_row[1])
    retained_files = []
    for name, original in before['files'].items():
        if name not in ('data/anetbbs.db', 'data/anetbbs.db-wal', 'data/anetbbs.db-shm'):
            need(after['files'].get(name) == original, 'Associated file changed/lost: ' + name)
            retained_files.append(name)
    save(args.evidence / 'after-migration-before-app.json', after)
    again = subprocess.run(command, cwd=args.source, env=environment, capture_output=True, text=True, timeout=120)
    (args.evidence / 'migration-idempotent-cli.log').write_text(again.stdout + again.stderr)
    need(again.returncode == 0 and json.loads(again.stdout.splitlines()[-1]) == {
        'changed': False, 'backup_path': None, 'backup_sha256': None}, 'Migration is not idempotent')
    need(snapshot(args.state) == after, 'Idempotent invocation changed state')
    verify_source(args.source, args.manifest, CANDIDATE)
    save(args.evidence / 'migration-result.json', {
        'status': 'PASS', 'source': source, 'actual_cli': command, 'actual_cli_returncode': process.returncode,
        'backup': receipt, 'all_other_tables_exact': preserved, 'retained_associated_files': retained_files,
        'original_queue_rows_preserved': len(old_queue['rows']), 'same_logical_mount': '/state',
        'absolute_database_paths_rewritten': False, 'idempotent': True,
        'offline_assertion': 'Original seed process exited before cloning; only the separately mounted clone was migrated. All phase writers run sequentially under the outer controller.'})
    print(json.dumps({'status': 'PASS', 'phase': 'migration', 'non_queue_tables': len(preserved)}))


if __name__ == '__main__':
    main()
