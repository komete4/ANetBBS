"""Real intake/SQLite/privacy with explicitly simulated scanner outcomes.

The upstream optional policy is preserved. GKS opts in before publication;
pending submissions stay private until a fresh successful approval scan.
"""
from unittest.mock import patch

import pytest

from tests.test_file_upload_moderation import app as _moderation_app, lab as _moderation_lab
from anetbbs.features.virus_scan import ScanResult

app = _moderation_app
lab = _moderation_lab


@pytest.mark.parametrize('outcome', [
    ScanResult(False, '', 'scanner not installed', False),
    ScanResult(False, '', 'scan timed out', True),
    ScanResult(False, '', 'clamscan returned 2', True),
    ScanResult(False, '', 'scan disabled', False),
    ScanResult(True, 'Win.Test.EICAR_HDB-1', 'infected', True),
])
def test_strict_direct_publication_requires_completed_clean_scan(lab, monkeypatch, outcome):
    from anetbbs.models import FileUpload, FileQueueEntry
    monkeypatch.setitem(lab.app.config, 'FILE_SCAN_REQUIRE_CLEAN', True)
    with patch('anetbbs.features.virus_scan.scan_path', return_value=outcome) as scanner:
        response = lab.upload('area', client=lab.sysop)
    assert response.status_code == 302
    scanner.assert_called_once()
    with lab.app.app_context():
        assert FileUpload.query.count() == 0
        assert FileQueueEntry.query.count() == 0
    assert not list(lab.storage.iterdir())


@pytest.mark.parametrize('outcome', [
    ScanResult(False, '', 'scanner not installed', False),
    ScanResult(False, '', 'clamscan returned 2', True),
    ScanResult(True, 'Win.Test.EICAR_HDB-1', 'infected', True),
])
def test_strict_approval_retains_private_file_then_rescans_clean(lab, monkeypatch, outcome):
    from anetbbs.models import db, FileQueueEntry, FileUpload
    monkeypatch.setitem(lab.app.config, 'FILE_SCAN_REQUIRE_CLEAN', True)
    with patch('anetbbs.features.virus_scan.scan_path') as scanner:
        assert lab.upload('area').status_code == 302
        scanner.assert_not_called()
        entry_id, filename, private_path = lab.pending()
        scanner.return_value = outcome
        assert lab.review(entry_id, 'approve').status_code == 302
        scanner.assert_called_once()
        with lab.app.app_context():
            entry = db.session.get(FileQueueEntry, entry_id)
            assert entry.status == 'pending' and entry.published_upload_id is None
            assert FileUpload.query.count() == 0
        assert private_path.read_bytes() == lab.content
        assert not (lab.storage / filename).exists()

        scanner.return_value = ScanResult(False, '', 'clean', True)
        assert lab.review(entry_id, 'approve').status_code == 302
        assert scanner.call_count == 2
        with lab.app.app_context():
            entry = db.session.get(FileQueueEntry, entry_id)
            published = FileUpload.query.one()
            assert entry.status == 'approved' and entry.published_upload_id == published.id
            assert published.uploader_id == lab.author_id and published.is_public
            assert published.file_path == str(lab.storage / filename)
        assert (lab.storage / filename).read_bytes() == lab.content


def test_optional_default_still_allows_scanner_exception(lab):
    from anetbbs.models import FileUpload
    assert lab.app.config['FILE_SCAN_REQUIRE_CLEAN'] is False
    with patch('anetbbs.features.virus_scan.scan_path', side_effect=RuntimeError('synthetic scanner failure')):
        assert lab.upload('area', client=lab.sysop).status_code == 302
    with lab.app.app_context():
        published = FileUpload.query.one()
        assert published.is_public
    assert (lab.storage / 'contribution.txt').read_bytes() == lab.content


def test_strict_scanner_exception_cannot_publish(lab, monkeypatch):
    from anetbbs.models import FileUpload
    monkeypatch.setitem(lab.app.config, 'FILE_SCAN_REQUIRE_CLEAN', True)
    with patch('anetbbs.features.virus_scan.scan_path', side_effect=RuntimeError('synthetic scanner failure')):
        assert lab.upload('area', client=lab.sysop).status_code == 302
    with lab.app.app_context():
        assert FileUpload.query.count() == 0
    assert not list(lab.storage.iterdir())
