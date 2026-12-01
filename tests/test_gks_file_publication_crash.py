"""Real process death at publication/withdrawal's SQLite commit boundary.

The first child uses real signed-CSRF HTTP, temporary SQLite and files,
then os._exit inside commit after filesystem mutation. A fresh second
process reopens that synthetic service and checks HTTP fails closed while
the intent marker remains. Scanner cleanliness is synthetic here; the
separate opt-in ClamAV module validates the real scanner.
"""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

from eventlet import patcher


# The parent can already be an Eventlet-patched web test runner. On Windows
# green Popen's pipe transport can hang even after a child has exited, and
# its communicate timeout then cannot enforce this process-isolation bound.
# Use the original transport and deadline for these disposable child apps.
_native_subprocess = patcher.original('subprocess')


def _run_isolated(arguments, *, cwd, timeout):
    # Avoid communicate's pipe-reader threads too: even an original Popen
    # can inherit their patched Thread internals in a Windows web runner.
    # Plain private files plus the native process wait give a real deadline.
    with tempfile.TemporaryFile(mode='w+b') as output, tempfile.TemporaryFile(mode='w+b') as errors:
        child = _native_subprocess.Popen(arguments, cwd=cwd,
            stdin=_native_subprocess.DEVNULL, stdout=output, stderr=errors,
            close_fds=True)
        try:
            returncode = child.wait(timeout=timeout)
        except _native_subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
            raise
        output.seek(0)
        errors.seek(0)
        return _native_subprocess.CompletedProcess(arguments, returncode,
            output.read().decode('utf-8', errors='replace'),
            errors.read().decode('utf-8', errors='replace'))


def _crash_worker(operation, workspace):
    import os
    import anetbbs.web_app  # Eventlet must patch before models create any locks.
    from unittest.mock import patch
    from tests import test_gks_file_upload_moderation as fixtures
    from anetbbs.features.file_publication_journal import unfinished_journal
    from anetbbs.models import db, FileQueueEntry, FileUpload

    original_temporary_directory = tempfile.TemporaryDirectory

    def owned_temporary_directory(*args, **kwargs):
        kwargs['dir'] = workspace
        return original_temporary_directory(*args, **kwargs)

    with patch('tempfile.TemporaryDirectory', side_effect=owned_temporary_directory):
        fixtures.GKSFileUploadModerationTests.setUpClass()
    lab = fixtures.GKSFileUploadModerationTests(methodName='runTest')
    lab.setUp()
    (lab.storage / 'trusted-existing.txt').write_bytes(b'SYNTHETIC EXISTING AREA CONTENT')
    name, body = 'process-crash.txt', b'SYNTHETIC CRASH-BOUNDARY CONTENT'
    response = lab._post_upload('gallery', filename=name, content=body)
    assert response.status_code == 302
    entry = FileQueueEntry.query.one()
    entry_id = entry.id
    if operation == 'withdraw':
        response = lab._review(entry_id, 'approve')
        assert response.status_code == 302
        assert FileUpload.query.count() == 1
    lab._csrf(lab.sysop)
    public = lab.storage / name
    state = {
        'operation': operation, 'name': name, 'body': body.decode('ascii'),
        'area_id': lab.area_id, 'entry_id': entry_id,
        'author_id': lab.users['lab_normal'], 'public': str(public),
        'case': str(lab.case), 'storage': str(lab.storage),
        'database': str(lab.root / 'lab.sqlite3'),
        'config': {key: lab.app.config[key] for key in (
            'SQLALCHEMY_DATABASE_URI', 'DATA_DIR', 'INSTALL_DIR', 'UPLOADS_DIR',
            'AVATARS_DIR', 'NETWORK_JOIN_DIR')},
    }

    original_commit = db.session.commit

    def die_at_commit():
        # Reject a crash injected into an unrelated request commit.
        if operation in ('approve', 'approve_committed'):
            assert public.read_bytes() == body
            assert FileUpload.query.count() == 1
        else:
            assert not public.exists()
            assert not FileUpload.query.one().is_public
        assert unfinished_journal(lab.case / 'data' / 'file-queue', lab.storage)
        if operation == 'approve_committed':
            original_commit()
        Path(workspace, 'state.json').write_text(json.dumps(state), encoding='utf-8')
        os._exit(73)

    with patch.object(db.session, 'commit', side_effect=die_at_commit):
        lab._review(entry_id, 'approve' if operation == 'approve_committed' else operation)
    raise AssertionError('Synthetic commit callback was not reached')


def _reader_worker(workspace):
    import os
    import anetbbs.web_app  # Match the production import/monkey-patch order.
    import anetbbs.config as config
    from sqlalchemy.pool import NullPool
    from anetbbs.web_app import create_app
    from anetbbs.models import db, User
    from anetbbs.features.file_publication_journal import unfinished_journal

    state = json.loads(Path(workspace, 'state.json').read_text(encoding='utf-8'))
    for key, value in state['config'].items():
        setattr(config.TestingConfig, key, value)
    config.TestingConfig.SQLALCHEMY_ENGINE_OPTIONS = {'poolclass': NullPool}
    config.TestingConfig.LOG_FILE = str(Path(workspace, 'reader.log'))
    os.environ.update(FLASK_ENV='testing', ANETBBS_SCHEMA_MIGRATE_ONLY='1')
    app = create_app('testing')
    app.config.update(TESTING=True, FILE_UPLOADS_ENABLED=True,
                      FILE_MOD_QUEUE_ENABLED=True, FILE_SCAN_REQUIRE_CLEAN=True)
    anonymous, normal = app.test_client(), app.test_client()
    with app.app_context():
        login_id = db.session.get(User, state['author_id']).get_id()
    with normal.session_transaction() as session:
        session['_user_id'], session['_fresh'] = login_id, True
    outcomes = {}
    for name, client in (('anonymous', anonymous), ('normal', normal)):
        response = client.get('/files/download/1')
        outcomes[name + '_gallery'] = response.status_code
        assert state['body'].encode('ascii') not in response.data
        response.close()
    for filename in (state['name'], 'trusted-existing.txt'):
        response = normal.get(f"/file-areas/{state['area_id']}/{filename}")
        outcomes['normal_raw_' + filename] = response.status_code
        assert state['body'].encode('ascii') not in response.data
        response.close()
    outcomes['unfinished'] = unfinished_journal(
        Path(state['case']) / 'data' / 'file-queue', state['storage'])
    print('CRASH_HTTP_RESULT ' + json.dumps(outcomes, sort_keys=True))


class PublicationCrashAcceptanceTests(unittest.TestCase):
    def _scenario(self, operation):
        with tempfile.TemporaryDirectory(prefix='gks-crash-http-') as folder:
            script = str(Path(__file__).resolve())
            crashed = _run_isolated([sys.executable, script, '--crash', operation, folder],
                cwd=Path(__file__).resolve().parents[1], timeout=40)
            self.assertEqual(crashed.returncode, 73, crashed.stdout[-2000:] + crashed.stderr[-4000:])
            state = json.loads(Path(folder, 'state.json').read_text(encoding='utf-8'))
            with closing(sqlite3.connect(state['database'])) as connection:
                queue = connection.execute('SELECT status,published_upload_id FROM file_queue').fetchall()
                uploads = connection.execute('SELECT uploader_id,is_public FROM file_uploads').fetchall()
            if operation == 'approve':
                self.assertEqual(queue, [('pending', None)])
                self.assertEqual(uploads, [])
                self.assertEqual(Path(state['public']).read_bytes(), state['body'].encode('ascii'))
                expected_gallery = 404
            elif operation == 'withdraw':
                self.assertEqual(queue, [('approved', 1)])
                self.assertEqual(uploads, [(state['author_id'], 1)])
                self.assertFalse(Path(state['public']).exists())
                expected_gallery = 503
            else:
                self.assertEqual(queue, [('approved', 1)])
                self.assertEqual(uploads, [(state['author_id'], 1)])
                self.assertEqual(Path(state['public']).read_bytes(), state['body'].encode('ascii'))
                expected_gallery = 503
            reader = _run_isolated([sys.executable, script, '--read', folder],
                cwd=Path(__file__).resolve().parents[1], timeout=30)
            self.assertEqual(reader.returncode, 0, reader.stdout[-2000:] + reader.stderr[-4000:])
            result_line = next(line for line in reader.stdout.splitlines()
                               if line.startswith('CRASH_HTTP_RESULT '))
            result = json.loads(result_line.split(' ', 1)[1])
            self.assertEqual(result['anonymous_gallery'], expected_gallery, result)
            self.assertEqual(result['normal_gallery'], expected_gallery, result)
            self.assertEqual(result['normal_raw_' + state['name']], 503, result)
            self.assertEqual(result['normal_raw_trusted-existing.txt'], 503, result)
            self.assertTrue(result['unfinished'], result)
            self.assertTrue(list((Path(state['case']) / 'data' / 'file-queue').glob('.publication-*.json')))

    def test_process_death_before_approval_commit_blocks_raw_publication(self):
        self._scenario('approve')

    def test_process_death_before_withdrawal_commit_blocks_existing_gallery_record(self):
        self._scenario('withdraw')

    def test_process_death_after_approval_commit_retains_marker_until_manual_recovery(self):
        self._scenario('approve_committed')


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if len(sys.argv) == 4 and sys.argv[1] == '--crash':
        _crash_worker(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 3 and sys.argv[1] == '--read':
        _reader_worker(sys.argv[2])
    else:
        unittest.main()
