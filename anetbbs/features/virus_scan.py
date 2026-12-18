# anetbbs/features/virus_scan.py
"""
ClamAV scan results and the publication policy for uploads.

CLAMSCAN_PATH defaults to 'clamscan' on PATH. On Windows without an explicit
path, use the bundled ClamAV once its signatures are available, or Microsoft
Defender's command-line scanner. An explicitly empty path disables scanning.
A missing, disabled or failed scanner produces an unchecked result. The
publication policy can require a completed clean scan with FILE_SCAN_REQUIRE_CLEAN.

Usage:
    from anetbbs.features.virus_scan import scan_path
    result = scan_path('/path/to/file')
    if not scan_result_allows_publish(result):
        # Reject, or retain privately for a later successful scan.
        ...
"""
import logging
import os
import subprocess
import sys
from collections import namedtuple


logger = logging.getLogger(__name__)

class ScanResult(namedtuple(
        'ScanResult',
        ['infected', 'signature', 'message', 'scanner_available'])):
    """Keep the original four-field API while distinguishing unchecked files.

    ``infected=False`` alone is not evidence of a clean scan. Only the
    successful scanner exit path returns the canonical ``clean`` message.
    The derived properties also preserve four-argument construction,
    unpacking and ``_replace`` for existing callers.
    """
    __slots__ = ()

    @property
    def status(self):
        if self.infected:
            return 'infected'
        if self.scanner_available and self.message == 'clean':
            return 'clean'
        return 'unchecked'

    @property
    def clean(self):
        return self.status == 'clean'

    @property
    def checked(self):
        return self.status in ('clean', 'infected')


def scan_result_allows_publish(result, *, require_clean=True):
    """Whether *result* satisfies an explicit upload publication policy.

    The default is fail-closed: missing/error/timeout/disabled scans and
    malformed results cannot authorize publication. ``require_clean=False``
    deliberately retains the previous optional-scanner behavior, but a
    positive infection is rejected under either policy.
    """
    if result is None or getattr(result, 'infected', True):
        return False
    if require_clean:
        return (getattr(result, 'status', None) == 'clean'
                and getattr(result, 'scanner_available', False) is True)
    return True


def _defender_path():
    """MpCmdRun.exe: the current platform copy, else the one Windows ships."""
    import glob
    base = os.path.join(os.environ.get('ProgramData', r'C:\ProgramData'),
                        'Microsoft', 'Windows Defender', 'Platform')
    found = glob.glob(os.path.join(base, 'CurrentVersion', 'MpCmdRun.exe')) \
        or sorted(glob.glob(os.path.join(base, '*', 'MpCmdRun.exe')))
    if found:
        return found[-1]
    fallback = os.path.join(os.environ.get('ProgramFiles', r'C:\Program Files'),
                            'Windows Defender', 'MpCmdRun.exe')
    return fallback if os.path.isfile(fallback) else None


def _bundled_clamav(root=None):
    """(clamscan.exe, signature folder) of the ClamAV Windows Setup installed,
    once freshclam has downloaded its main signatures; else None."""
    # os.path, not pathlib: tests fake Windows by setting os.name.
    root = str(root) if root else os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))))
    exe = os.path.join(root, 'clamav', 'clamscan.exe')
    db = os.path.join(root, 'data', 'clamav', 'db')
    if os.path.isfile(exe) and any(os.path.isfile(os.path.join(db, f'main.{ext}'))
                                   for ext in ('cvd', 'cld')):
        return exe, db
    return None


def _scanner_timeout_errors():
    # Eventlet can raise the original stdlib timeout class even after patching.
    patcher = sys.modules.get('eventlet.patcher')
    if patcher is None:
        return (subprocess.TimeoutExpired,)
    return (subprocess.TimeoutExpired, patcher.original('subprocess').TimeoutExpired)


def _scan_defender(scanner, filepath, timeout):
    # -DisableRemediation: report only; ANetBBS rejects or quarantines the
    # file itself, the same as with clamscan. Exit 0 = clean, 2 = threat.
    try:
        proc = subprocess.run(
            [scanner, '-Scan', '-ScanType', '3', '-File', os.path.abspath(filepath),
             '-DisableRemediation'],
            capture_output=True, text=True, timeout=timeout, check=False,
            encoding='utf-8', errors='replace')
    except _scanner_timeout_errors():
        logger.warning('Defender scan timed out on %s', filepath)
        return ScanResult(False, '', 'scan timed out', True)
    except OSError as exc:
        logger.warning('Defender scan failed: %s', exc)
        return ScanResult(False, '', f'scanner error: {exc}', True)
    if proc.returncode == 0:
        return ScanResult(False, '', 'clean', True)
    if proc.returncode == 2:
        sig = ''
        for line in (proc.stdout or '').splitlines():
            key, sep, value = line.partition(':')
            if sep and key.strip() == 'Threat':
                sig = value.strip()
                break
        return ScanResult(True, sig, f'infected: {sig}', True)
    return ScanResult(False, '', f'Defender returned {proc.returncode}', True)


def scan_path(filepath, timeout=None, *, enabled=True):
    """Scan a file with the system clamscan (or whatever CLAMSCAN_PATH points to).

    timeout defaults to the sysop-configurable CLAMSCAN_TIMEOUT setting
    (Admin -> Settings, env var CLAMSCAN_TIMEOUT, default 60s) when
    called from inside a Flask app context; falls back to a plain 60 if
    called from somewhere without one (e.g. a standalone script).

    Returns a ScanResult with:
        infected           = True if a signature was matched
        signature          = name of the matched signature (or '')
        message            = human-readable status text
        scanner_available  = False if scanning is disabled or unavailable

    The ``status`` property is clean, infected or unchecked. A disabled
    scanner, a missing file, timeout, OS error or non-success scanner exit
    is unchecked. This function does not publish, remove or rename files.
    """
    if timeout is None:
        try:
            from flask import current_app
            timeout = current_app.config.get('CLAMSCAN_TIMEOUT', 60)
        except Exception:
            timeout = 60

    configured_scanner = os.environ.get('CLAMSCAN_PATH')
    scanner = configured_scanner.strip() if configured_scanner is not None else None
    if not enabled or scanner == '':
        return ScanResult(False, '', 'scan disabled', False)
    if not os.path.isfile(filepath):
        return ScanResult(False, '', 'file not found', True)
    extra = []
    if not scanner and os.name == 'nt':
        bundled = _bundled_clamav()
        if bundled:
            scanner, db = bundled
            extra = [f'--database={db}']
        else:
            defender = _defender_path()
            if defender:
                return _scan_defender(defender, filepath, timeout)
    scanner = scanner or 'clamscan'

    try:
        proc = subprocess.run(
            [scanner, '--no-summary', '--infected', '--stdout',
             '--alert-exceeds-max=yes', '--alert-encrypted=yes', *extra, filepath],
            capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError:
        return ScanResult(False, '', 'scanner not installed',
                          scanner_available=False)
    except _scanner_timeout_errors():
        logger.warning('clamscan timed out on %s', filepath)
        return ScanResult(False, '', 'scan timed out', True)
    except OSError as exc:
        logger.warning('clamscan failed: %s', exc)
        return ScanResult(False, '', f'scanner error: {exc}', True)
    except Exception as exc:
        # Invalid scanner configuration and unexpected subprocess failures
        # must not be confused with successful analysis by upload callers.
        logger.warning('clamscan failed (%s)', type(exc).__name__)
        return ScanResult(False, '', 'scanner error', True)

    # clamscan exit codes: 0 = clean, 1 = infected, 2 = error.
    if proc.returncode == 0:
        return ScanResult(False, '', 'clean', True)
    if proc.returncode == 1:
        # stdout has lines like "/path: SignatureName FOUND"
        sig = ''
        for line in (proc.stdout or '').splitlines():
            if 'FOUND' in line:
                # "/path: SigName FOUND"
                parts = line.rsplit(':', 1)
                if len(parts) == 2:
                    sig = parts[1].strip().rsplit(' FOUND', 1)[0].strip()
                break
        if sig.startswith(('Heuristics.Limits.Exceeded', 'Heuristics.Encrypted')):
            return ScanResult(False, sig, 'scan incomplete: ' + sig, True)
        return ScanResult(True, sig, f'infected: {sig}', True)
    if extra and os.name == 'nt':
        # The bundled ClamAV couldn't scan it. Defender blocks every program
        # from opening a file it holds infected (Windows error 225), so
        # clamscan fails on exactly the uploads that matter: let Defender,
        # which can scan them, decide.
        defender = _defender_path()
        if defender:
            return _scan_defender(defender, filepath, timeout)
    return ScanResult(False, '',
                      f'clamscan returned {proc.returncode}', True)
