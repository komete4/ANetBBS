"""Scanner runtime regressions without executing a scanner or EICAR sample.

Eventlet and stdlib export identically named, distinct TimeoutExpired
classes. Neither may be mislabeled as an unspecified error. Limit alerts
must be requested so ClamAV cannot silently skip an oversized payload.
"""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from eventlet import patcher
from eventlet.green import subprocess as green_subprocess

from anetbbs.features.virus_scan import scan_path, scan_result_allows_publish


class ScannerRuntimeTests(unittest.TestCase):
    def setUp(self):
        clamscan = patch.dict(os.environ, {'CLAMSCAN_PATH': 'clamscan'})
        clamscan.start()
        self.addCleanup(clamscan.stop)
        self.folder = tempfile.TemporaryDirectory(prefix='gks-scanner-runtime-')
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'synthetic.txt'
        self.path.write_bytes(b'SYNTHETIC SCANNER RUNTIME TEST\n')

    def _timeout(self, exception_class):
        with patch('anetbbs.features.virus_scan.subprocess.run',
                   side_effect=exception_class('synthetic-clamscan', 0.001)):
            result = scan_path(str(self.path), timeout=0.001)
        self.assertEqual(result.status, 'unchecked')
        self.assertFalse(result.checked)
        self.assertEqual(result.message, 'scan timed out')
        self.assertFalse(scan_result_allows_publish(result))
        self.assertEqual(self.path.read_bytes(), b'SYNTHETIC SCANNER RUNTIME TEST\n')

    def test_native_subprocess_timeout_keeps_specific_unchecked_status(self):
        self._timeout(patcher.original('subprocess').TimeoutExpired)

    def test_eventlet_subprocess_timeout_keeps_specific_unchecked_status(self):
        self._timeout(green_subprocess.TimeoutExpired)

    def test_scanner_requests_alerts_for_incomplete_analysis(self):
        with patch('anetbbs.features.virus_scan.subprocess.run',
                   return_value=SimpleNamespace(returncode=0, stdout='')) as run:
            result = scan_path(str(self.path), timeout=7)
        self.assertTrue(result.clean)
        arguments = run.call_args.args[0]
        for option in ('--alert-exceeds-max', '--alert-encrypted'):
            alerts = [argument for argument in arguments
                      if argument.split('=', 1)[0] == option]
            self.assertEqual(len(alerts), 1, arguments)
            self.assertNotIn(alerts[0].lower(), (option + '=no', option + '=false'))
        self.assertEqual(arguments[-1], str(self.path))

    def test_realistic_limit_alert_snippets_never_authorize_publication(self):
        for signature in ('Heuristics.Limits.Exceeded.MaxFileSize',
                          'Heuristics.Limits.Exceeded.MaxScanSize',
                          'Heuristics.Limits.Exceeded.MaxRecursion'):
            with self.subTest(signature=signature):
                with patch('anetbbs.features.virus_scan.subprocess.run',
                    return_value=SimpleNamespace(returncode=1,
                        stdout=str(self.path) + ': ' + signature + ' FOUND\n')):
                    result = scan_path(str(self.path), timeout=7)
                self.assertEqual(result.status, 'unchecked')
                self.assertFalse(result.checked)
                self.assertFalse(result.infected)
                self.assertEqual(result.signature, signature)
                self.assertFalse(scan_result_allows_publish(result))

    def test_encrypted_archive_alerts_are_unchecked_instead_of_clean_or_malware(self):
        for signature in ('Heuristics.Encrypted.Zip', 'Heuristics.Encrypted.RAR'):
            with self.subTest(signature=signature):
                with patch('anetbbs.features.virus_scan.subprocess.run',
                    return_value=SimpleNamespace(returncode=1,
                        stdout=str(self.path) + ': ' + signature + ' FOUND\n')):
                    result = scan_path(str(self.path), timeout=7)
                self.assertEqual(result.status, 'unchecked')
                self.assertFalse(result.checked)
                self.assertFalse(result.infected)
                self.assertEqual(result.signature, signature)
                self.assertFalse(scan_result_allows_publish(result))

    def test_positive_malware_detection_still_rejected_under_both_policies(self):
        with patch('anetbbs.features.virus_scan.subprocess.run',
            return_value=SimpleNamespace(returncode=1,
                stdout=str(self.path) + ': Synthetic.Positive.Detection FOUND\n')):
            result = scan_path(str(self.path), timeout=7)
        self.assertEqual(result.status, 'infected')
        self.assertTrue(result.checked)
        self.assertFalse(scan_result_allows_publish(result))
        self.assertFalse(scan_result_allows_publish(result, require_clean=False))


if __name__ == '__main__':
    unittest.main()
