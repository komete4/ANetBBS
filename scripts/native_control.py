"""Native process/TCP observers. No application import or shutdown replacement."""
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import threading
import time


BASELINE_IDLE_POLL_SECONDS = .25


def now():
    return time.monotonic()


def save(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def zero_hash(size):
    digest = hashlib.sha256()
    block = bytes(1024 * 1024)
    while size:
        part = block[:min(size, len(block))]
        digest.update(part)
        size -= len(part)
    return digest.hexdigest()


def thread_snapshot(pid):
    """Read native Linux thread state externally; never inspect Python globals."""
    rows = {}
    for path in sorted((Path('/proc') / str(pid) / 'task').iterdir(), key=lambda p: int(p.name)):
        try:
            fields = dict(line.split(':', 1) for line in (path / 'status').read_text().splitlines() if ':' in line)
            raw = (path / 'stat').read_text()
            values = raw[raw.rfind(')') + 2:].split()
            rows[path.name] = {
                'tid': int(path.name), 'state': fields['State'].strip(),
                'cpu_ticks': int(values[11]) + int(values[12]),
                'voluntary': int(fields['voluntary_ctxt_switches']),
                'involuntary': int(fields['nonvoluntary_ctxt_switches']),
                'wchan': (path / 'wchan').read_text().strip(),
                'comm': (path / 'comm').read_text().strip()}
        except FileNotFoundError:
            continue
    return {'pid': pid, 'observed_monotonic': now(), 'threads': rows}


def watchdog_stack(trace):
    # Recent py-spy exposes CPython's qualified nested-function name.
    return any(frame['name'] in {'watch', '_start_deadline_watchdog.<locals>.watch'}
               and frame['filename'] == '/app/anetbbs/web_shutdown.py' for frame in trace['frames'])


def attribute_watchdog(pid, output):
    """External stack-only dump: no injected code, locals, or target mutation."""
    command = ['/opt/playwright/bin/py-spy', 'dump', '--json', '--pid', str(pid)]
    captured = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert captured.returncode == 0, 'External py-spy stack capture failed: ' + captured.stderr[:500]
    traces = json.loads(captured.stdout)
    assert isinstance(traces, list) and traces
    sanitized = []
    matches = []
    for trace in traces:
        assert trace['pid'] == pid
        assert all(not frame.get('locals') for frame in trace['frames'])
        row = {key: trace[key] for key in ('pid', 'thread_id', 'os_thread_id', 'thread_name', 'active', 'owns_gil')}
        row['frames'] = [{key: frame[key] for key in ('name', 'filename', 'line')} for frame in trace['frames']]
        sanitized.append(row)
        if watchdog_stack(row):
            matches.append(row)
    report = {'command': command, 'traces': sanitized, 'application_instrumented': False,
              'locals_collected': False, 'observer_version': subprocess.check_output(
                  ['/opt/playwright/bin/py-spy', '--version'], text=True).strip()}
    save(output, report)
    assert len(matches) == 1, 'Cannot attribute watchdog: require exactly one web_shutdown.py watch stack'
    tid = matches[0]['os_thread_id']
    assert isinstance(tid, int) and tid != pid and str(tid) in thread_snapshot(pid)['threads']
    report.update(watchdog_tid=tid, attribution='unique external watch stack with OS TID verified in /proc')
    save(output, report)
    return report


def observe_idle(pid, mode, seconds, output, page):
    """Observe an externally stack-attributed OS TID without sampling it again."""
    attributed = attribute_watchdog(pid, Path(output).with_name(Path(output).stem + '-stack.json'))
    # Keep ptrace/dump activity outside the measured idle interval.
    page.wait_for_timeout(100)
    snapshots = []
    until = now() + seconds
    while True:
        snapshots.append(thread_snapshot(pid))
        if now() >= until:
            break
        page.wait_for_timeout(100)
    report = {'mode': mode, 'source': '/proc/PID/task/TID/{status,stat,wchan,comm}',
              'snapshots': snapshots, 'application_instrumented': False, 'stack_attribution': attributed}
    save(output, report)
    tid = attributed['watchdog_tid']
    assert all(str(tid) in sample['threads'] for sample in snapshots)
    first, last = snapshots[0]['threads'][str(tid)], snapshots[-1]['threads'][str(tid)]
    rows = [sample['threads'][str(tid)] for sample in snapshots]
    delta = last['voluntary'] - first['voluntary']
    report.update(watchdog_tid=tid, attribution=attributed['attribution'],
                  elapsed_seconds=snapshots[-1]['observed_monotonic'] - snapshots[0]['observed_monotonic'],
                  voluntary_context_switch_delta=delta,
                  involuntary_context_switch_delta=last['involuntary'] - first['involuntary'],
                  cpu_tick_delta=last['cpu_ticks'] - first['cpu_ticks'])
    save(output, report)
    assert report['elapsed_seconds'] >= seconds
    if mode == 'candidate':
        assert all('futex' in row['wchan'] and row['state'].startswith('S') for row in rows), 'Watchdog not observed blocked in native futex wait'
        assert delta == 0 and report['cpu_tick_delta'] == 0, 'Watchdog periodically woke while no shutdown signal was sent'
    else:
        expected = report['elapsed_seconds'] / BASELINE_IDLE_POLL_SECONDS
        bounds = [math.floor(expected) - 1, math.ceil(expected) + 1]
        report.update(baseline_poll_seconds=BASELINE_IDLE_POLL_SECONDS,
                      baseline_context_switch_bounds=bounds)
        save(output, report)
        assert bounds[0] <= delta <= bounds[1], 'Current-main watchdog did not match its 250 ms idle polling interval'
        assert sum('nanosleep' in row['wchan'] for row in rows) >= len(rows) // 2, 'Baseline polling sleep not observed'
    report['status'] = 'PASS'
    save(output, report)
    return report


def observe_signal_wakeup(pid, tid, previous, output, page):
    snapshots = []
    until = now() + 2
    while now() < until:
        sample = thread_snapshot(pid)
        snapshots.append(sample)
        row = sample['threads'].get(str(tid))
        if row and row['voluntary'] > previous['voluntary'] and row['state'].startswith('S'):
            report = {'status': 'PASS', 'watchdog_tid': tid, 'before': previous,
                      'after': row, 'snapshots': snapshots, 'application_instrumented': False}
            save(output, report)
            return report
        page.wait_for_timeout(5)
    save(output, {'status': 'FAIL', 'watchdog_tid': tid, 'before': previous, 'snapshots': snapshots})
    raise AssertionError('Native watchdog TID did not wake and reenter a wait after actual signal')


class Server:
    def __init__(self, environment, private, safe_secrets, markers):
        self.environment, self.private = environment, Path(private)
        self.safe_secrets, self.markers = safe_secrets, markers
        self.events = []
        self.process = None
        self.reader = None
        self.signal_time = None
        self.exit_observed = None
        self.exit_events = {}

    def sanitize(self, text):
        for value in self.safe_secrets:
            if value:
                text = text.replace(value, '[REDACTED]')
        text = re.sub(r'\$2[abxy]\$\d\d\$[./A-Za-z0-9]{53}', '[PASSWORD_HASH_REDACTED]', text)
        if re.search(r'(?i)\b(?:set-cookie|cookie|authorization)\s*:', text):
            return '[REDACTED_AUTHENTICATION_HEADER]'
        text = re.sub(r'''(?i)\b(?:secret_key|csrf_token|session_cookie|password)\s*[=:]\s*(?:'[^']*'|"[^"]*"|[^\s,;]+)''',
                      '[REDACTED_SENSITIVE_ASSIGNMENT]', text)
        return re.sub(r'([?&]sid=)[^&\s\"]+', r'\1[REDACTED]', text)

    def start(self, label):
        assert self.process is None or self.process.poll() is not None
        assert not self.environment.get('ANETBBS_SCHEMA_MIGRATE_ONLY')
        raw = self.private / (label + '-server.log')
        self.process = subprocess.Popen(['/usr/local/bin/python', 'deploy/serve.py'], cwd='/app',
            env=self.environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, errors='replace', bufsize=1, start_new_session=True)
        pid = self.process.pid
        process = self.process

        def capture():
            with raw.open('w', encoding='utf-8') as stream:
                os.chmod(raw, 0o600)
                for line in process.stdout:
                    stream.write(line)
                    stream.flush()
                    if any(marker in line for marker in self.markers) or ' ERROR ' in line or ' FATAL:' in line:
                        self.events.append({'received_monotonic': now(), 'pid': pid,
                                            'line': self.sanitize(line.strip())})
        self.reader = threading.Thread(target=capture, daemon=True)
        self.reader.start()
        def watch_exit():
            code = process.wait()
            self.exit_events[pid] = {'returncode': code, 'observed_monotonic': now()}
        threading.Thread(target=watch_exit, daemon=True).start()
        return pid

    def ready(self, host, port, timeout=90):
        until = now() + timeout
        while now() < until:
            if self.process.poll() is not None:
                raise RuntimeError('Real deploy/serve.py exited during startup: ' + str(self.process.returncode))
            try:
                connection = http.client.HTTPConnection(host, port, timeout=.5)
                connection.request('GET', '/auth/login')
                response = connection.getresponse()
                response.read()
                status = response.status
                connection.close()
                if status == 200:
                    return
            except OSError:
                pass
            time.sleep(.025)
        raise TimeoutError('Real production serve.py did not become ready')

    def terminate(self):
        assert self.process.poll() is None
        self.signal_time = now()  # Deliberately BEFORE the real syscall.
        os.kill(self.process.pid, signal.SIGTERM)
        sent = now()
        return {'signal': 'SIGTERM', 't0_before_signal': self.signal_time,
                'signal_syscall_return': sent, 'signal_call_overhead_seconds': sent - self.signal_time,
                'pid': self.process.pid}

    def repeat_signal(self, signum):
        assert self.process.poll() is None and self.signal_time is not None
        anchor, before = self.signal_time, now()
        os.kill(self.process.pid, signum)
        assert self.signal_time == anchor
        return {'signal': signal.Signals(signum).name, 't0_before_signal': before,
                'original_shutdown_anchor': anchor, 'pid': self.process.pid,
                'signal_syscall_return': now(), 'anchor_preserved': True}

    def observe_exit(self, limit, page=None):
        until = self.signal_time + limit
        while now() < until:
            exited = self.exit_events.get(self.process.pid)
            if exited is not None:
                self.exit_observed = exited['observed_monotonic']
                return {'returncode': exited['returncode'], 'observed_monotonic': self.exit_observed,
                        'elapsed_from_pre_signal': self.exit_observed - self.signal_time,
                        'watchdog_kill': False}
            if page is None:
                time.sleep(.005)
            else:
                page.wait_for_timeout(5)
        return None

    def cleanup(self):
        killed = False
        if self.process is not None and self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait(timeout=5)
            killed = True
        if self.reader:
            self.reader.join(timeout=2)
        return {'owned_child_watchdog_killed': killed,
                'returncode': self.process.returncode if self.process else None}


class Download(threading.Thread):
    def __init__(self, host, port, record, forced=False):
        super().__init__(daemon=True)
        self.host, self.port, self.record, self.forced = host, port, record, forced
        self.ready = threading.Event()
        self.release = threading.Event()
        self.stop = threading.Event()
        self.finished = threading.Event()
        self.values = {'forced_unread_response': forced, 'bytes': 0}
        self.error = None
        self.socket = None

    def run(self):
        try:
            self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 128 * 1024)
            self.socket.settimeout(10)
            self.socket.connect((self.host, self.port))
            self.socket.sendall(('GET ' + self.record['url'] + ' HTTP/1.1\r\nHost: ' + self.host + ':' +
                str(self.port) + '\r\nConnection: close\r\n\r\n').encode('ascii'))
            response = http.client.HTTPResponse(self.socket)
            response.begin()
            first = response.read(1)
            self.values.update(status=response.status, content_length=int(response.getheader('Content-Length', '-1')),
                               first_byte_monotonic=now(), bytes=len(first),
                               initial_receive_buffer=self.socket.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF))
            assert response.status == 200 and first == b'\0'
            assert self.values['content_length'] == self.record['bytes']
            digest = hashlib.sha256(first)
            self.ready.set()
            if self.forced:
                self.stop.wait()
                return
            self.release.wait()
            if self.stop.is_set():
                return
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024**2)
            self.values['released_receive_buffer'] = self.socket.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
            if hasattr(socket, 'TCP_QUICKACK'):
                self.socket.setsockopt(socket.IPPROTO_TCP, socket.TCP_QUICKACK, 1)
            self.values['released_monotonic'] = now()
            while not self.stop.is_set():
                block = response.read(256 * 1024)
                if not block:
                    break
                digest.update(block)
                self.values['bytes'] += len(block)
            self.values.update(complete_monotonic=now(), sha256=digest.hexdigest())
            assert self.values['bytes'] == self.record['bytes']
            assert self.values['sha256'] == zero_hash(self.record['bytes'])
        except Exception as error:
            self.error = {'type': type(error).__name__, 'message': str(error)}
            self.ready.set()
        finally:
            if self.socket:
                self.socket.close()
            self.finished.set()

    def cleanup(self):
        self.stop.set()
        self.release.set()
        self.join(timeout=3)


def file_in_progress(pid, record):
    matches = []
    directory = Path('/proc') / str(pid) / 'fd'
    for path in directory.iterdir():
        try:
            target = str(path.resolve(strict=True))
            if target != record['path']:
                continue
            info = (directory.parent / 'fdinfo' / path.name).read_text()
            position = int(re.search(r'^pos:\s+(\d+)', info, re.M)[1])
            matches.append({'fd': int(path.name), 'file_position': position,
                            'file_size': record['bytes'], 'source_file': target})
        except (OSError, ValueError, TypeError):
            continue
    assert matches and any(value['file_position'] < value['file_size'] for value in matches), (
        'Native send-file descriptor must still be open before EOF, not only kernel-buffered client bytes')
    return {'pid': pid, 'observed_monotonic': now(), 'open_file_descriptors': matches,
            'generator_not_consumed_to_EOF': True}


def refusal(host, port, path):
    started = now()
    connection = http.client.HTTPConnection(host, port, timeout=1)
    try:
        connection.request('GET', path)
        response = connection.getresponse()
        response.read()
        return {'path': path, 'started_monotonic': started, 'status': response.status,
                'rejected': response.status == 503}
    except (ConnectionRefusedError, ConnectionResetError, BrokenPipeError, http.client.RemoteDisconnected) as error:
        return {'path': path, 'started_monotonic': started, 'rejected': True, 'transport_error': type(error).__name__}
    except Exception as error:
        return {'path': path, 'started_monotonic': started, 'rejected': False, 'transport_error': type(error).__name__}
    finally:
        connection.close()
