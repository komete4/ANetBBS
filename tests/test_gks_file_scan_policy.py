"""Synthetic scanner outcomes: unchecked files never satisfy strict publication.

No scanner executable, malware sample, database or network is used here.
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from anetbbs.features.virus_scan import (  # noqa: E402
    ScanResult, scan_path, scan_result_allows_publish,
)


class FileScanPolicyTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'synthetic.txt'
        self.path.write_bytes(b'Harmless laboratory upload.\n')
        self.environment = patch.dict(os.environ, {'CLAMSCAN_PATH': 'synthetic-clamscan'})
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def scan_with(self, *, returncode=0, stdout='', side_effect=None):
        with patch('anetbbs.features.virus_scan.subprocess.run', side_effect=side_effect) as run:
            run.return_value = Mock(returncode=returncode, stdout=stdout)
            result = scan_path(str(self.path), timeout=7)
        self.assertEqual(self.path.read_bytes(), b'Harmless laboratory upload.\n')
        return result

    def assert_unchecked(self, result):
        self.assertFalse(result.infected)
        self.assertEqual(result.status, 'unchecked')
        self.assertFalse(result.checked)
        self.assertFalse(result.clean)
        self.assertFalse(scan_result_allows_publish(result))

    def test_successful_scan_is_clean_and_allows_publication(self):
        result = self.scan_with()
        self.assertEqual(result.status, 'clean')
        self.assertTrue(result.checked)
        self.assertTrue(result.clean)
        self.assertTrue(scan_result_allows_publish(result))

    def test_infected_scan_rejected_under_both_policies(self):
        result = self.scan_with(returncode=1, stdout='synthetic.txt: Synthetic.Test FOUND\n')
        self.assertEqual(result.signature, 'Synthetic.Test')
        self.assertEqual(result.status, 'infected')
        self.assertTrue(result.checked)
        self.assertFalse(result.clean)
        self.assertFalse(scan_result_allows_publish(result))
        self.assertFalse(scan_result_allows_publish(result, require_clean=False))

    def test_infection_without_signature_still_rejected(self):
        result = self.scan_with(returncode=1)
        self.assertTrue(result.infected)
        self.assertFalse(scan_result_allows_publish(result, require_clean=False))

    def test_eicar_detection_result_rejected_under_both_policies(self):
        # Scanner output is simulated; no EICAR payload or AV process is used.
        result = self.scan_with(returncode=1, stdout='synthetic.txt: Win.Test.EICAR_HDB-1 FOUND\n')
        self.assertEqual(result.signature, 'Win.Test.EICAR_HDB-1')
        self.assertFalse(scan_result_allows_publish(result))
        self.assertFalse(scan_result_allows_publish(result, require_clean=False))

    def test_missing_scanner_is_unchecked(self):
        result = self.scan_with(side_effect=FileNotFoundError())
        self.assertFalse(result.scanner_available)
        self.assert_unchecked(result)

    def test_timeout_is_unchecked(self):
        self.assert_unchecked(self.scan_with(side_effect=subprocess.TimeoutExpired('synthetic-clamscan', 7)))

    def test_os_error_is_unchecked(self):
        self.assert_unchecked(self.scan_with(side_effect=PermissionError('synthetic failure')))

    def test_scanner_error_exit_is_unchecked(self):
        self.assert_unchecked(self.scan_with(returncode=2))

    def test_abnormal_scanner_exit_is_unchecked(self):
        self.assert_unchecked(self.scan_with(returncode=-9))

    def test_unexpected_scanner_exception_is_unchecked(self):
        self.assert_unchecked(self.scan_with(side_effect=RuntimeError('synthetic failure')))

    def test_disabled_scanner_does_not_launch_a_process(self):
        with patch('anetbbs.features.virus_scan.subprocess.run') as run:
            result = scan_path(str(self.path), enabled=False)
        run.assert_not_called()
        self.assert_unchecked(result)

    def test_empty_scanner_path_is_explicitly_disabled(self):
        with patch.dict(os.environ, {'CLAMSCAN_PATH': '  '}), \
                patch('anetbbs.features.virus_scan.subprocess.run') as run:
            result = scan_path(str(self.path))
        run.assert_not_called()
        self.assert_unchecked(result)

    def test_missing_file_does_not_launch_a_process(self):
        with patch('anetbbs.features.virus_scan.subprocess.run') as run:
            result = scan_path(str(Path(self.folder.name) / 'missing.txt'))
        run.assert_not_called()
        self.assert_unchecked(result)

    def test_optional_policy_is_explicit_and_does_not_relabel_result(self):
        result = self.scan_with(side_effect=FileNotFoundError())
        self.assertTrue(scan_result_allows_publish(result, require_clean=False))
        self.assert_unchecked(result)

    def test_malformed_or_absent_result_cannot_authorize_strict_publication(self):
        for result in (None, object(), SimpleNamespace(infected=False),
                       SimpleNamespace(infected=False, status='clean', scanner_available=False)):
            with self.subTest(result=type(result).__name__):
                self.assertFalse(scan_result_allows_publish(result))

    def test_original_four_field_tuple_api_remains_compatible(self):
        result = ScanResult(False, '', 'clean', True)
        self.assertEqual(tuple(result), (False, '', 'clean', True))
        self.assertEqual(result._fields, ('infected', 'signature', 'message', 'scanner_available'))
        infected, signature, message, available = result
        self.assertEqual((infected, signature, message, available), tuple(result))
        self.assertTrue(result.clean)
        self.assertFalse(result._replace(message='scan timed out').checked)

    def test_legacy_noninfected_error_is_not_clean(self):
        self.assert_unchecked(ScanResult(False, '', 'scanner error', True))

    def test_clean_text_without_scanner_availability_is_not_clean(self):
        self.assert_unchecked(ScanResult(False, '', 'clean', False))


if __name__ == '__main__':
    unittest.main()
