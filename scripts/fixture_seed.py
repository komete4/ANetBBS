"""Seed real models and harmless files; never replace the production factory."""
import json
import os
from pathlib import Path
import sys

assert not os.environ.get('ANETBBS_SCHEMA_MIGRATE_ONLY')
sys.path.insert(0, '/app')
from flask import Flask
from anetbbs.models import db, User, FileUpload
from anetbbs.config import Config

private = Path('/state/private')
settings = json.loads((private / 'settings.json').read_text())
app = Flask('synthetic-model-seed-only')
app.config.update(SQLALCHEMY_DATABASE_URI=os.environ['ANETBBS_DB_URL'],
                  SQLALCHEMY_TRACK_MODIFICATIONS=False, SECRET_KEY=settings['secret'])
db.init_app(app)
uploads = Path(Config.UPLOADS_DIR)
assert uploads.resolve().is_relative_to(Path('/app/data'))
uploads.mkdir(parents=True, exist_ok=True)
with app.app_context():
    db.create_all()
    assert User.query.count() == 0
    admin = User(username='shutdown_lab_admin', email='shutdown-admin@example.invalid',
                 is_admin=True, is_active=True, is_locked=False, is_verified=True, access_level=255)
    admin.set_password(settings['admin_password'])
    user = User(username=settings['username'], email='shutdown-user@example.invalid',
                is_admin=False, is_active=True, is_locked=False, is_verified=True, access_level=10)
    user.set_password(settings['password'])
    db.session.add_all([admin, user])
    db.session.flush()
    records = {}
    for kind, size in [('slow', settings['slow_file_bytes']), ('forced', settings['forced_sparse_file_bytes'])]:
        path = uploads / ('shutdown-lab-' + kind + '.bin')
        with path.open('xb') as stream:
            stream.truncate(size)
        record = FileUpload(uploader_id=user.id, filename=path.name, original_filename=path.name,
                            file_path=str(path), file_size=size, is_public=True,
                            mime_type='application/octet-stream', description='Synthetic shutdown stream fixture')
        db.session.add(record)
        db.session.flush()
        records[kind] = {'id': record.id, 'url': '/files/download/' + str(record.id),
                         'bytes': size, 'path': str(path), 'blocks': path.stat().st_blocks}
    db.session.commit()
    output = {'user_id': user.id, 'normal_user_is_admin': user.is_admin,
              'file_records': records, 'fixture_only_models_setup': True,
              'production_factory_replaced': False}
(private / 'fixture.json').write_text(json.dumps(output, indent=2) + '\n')
os.chmod(private / 'fixture.json', 0o600)
print(json.dumps({'status': 'SEEDED_REAL_MODELS', 'normal_user_id': output['user_id'],
                  'normal_user_is_admin': False, 'files': {kind: row['bytes'] for kind, row in records.items()},
                  'no_one_shot_factory_flag': True}))
