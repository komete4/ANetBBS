"""Real deploy/serve.py + real Chromium/base.html Socket.IO on loopback only."""
import argparse
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
from urllib.parse import parse_qs, urlsplit, urlunsplit

from playwright.sync_api import sync_playwright
from native_control import Download, Server, file_in_progress, now, refusal, save


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def source_snapshot(manifest):
    present, omitted = {}, []
    for name, digest in manifest['files'].items():
        path = Path('/app') / name
        if path.is_file():
            assert sha(path) == digest, name
            present[name] = digest
        else:
            omitted.append(name)
    assert 'deploy/serve.py' in present and 'anetbbs/templates/base.html' in present
    return {'revision': manifest['revision'], 'included_files': present, 'dockerignored_files': omitted}


def pump(page, predicate, until, message):
    while now() < until:
        if predicate():
            return
        page.wait_for_timeout(5)
    assert predicate(), message


class BrowserObserver:
    def __init__(self, page, host):
        self.page, self.host = page, host
        self.sockets, self.handshakes, self.navigations, self.login_posts = [], [], [], []
        page.on('websocket', self.socket)
        page.on('framenavigated', lambda frame: self.navigations.append({'at': now(), 'path': urlsplit(frame.url).path})
                if frame == page.main_frame else None)
        page.on('request', self.request)
        self.cdp = page.context.new_cdp_session(page)
        self.cdp.send('Network.enable')
        self.cdp.on('Network.webSocketHandshakeResponseReceived', self.handshake)

    def request(self, request):
        if request.method == 'POST' and urlsplit(request.url).path == '/auth/login':
            fields = parse_qs(request.post_data or '')
            self.login_posts.append({'at': now(), 'csrf_nonempty': bool(fields.get('csrf_token')),
                                     'username_present': bool(fields.get('username'))})

    def handshake(self, event):
        self.handshakes.append({'at': now(), 'status': event['response']['status']})

    def socket(self, ws):
        parsed = urlsplit(ws.url)
        assert parsed.hostname == self.host
        record = {'index': len(self.sockets), 'opened_at': now(), 'path': parsed.path,
                  'closed_at': None, 'engineio_control_frames': [], 'namespace_connected_at': None}
        self.sockets.append(record)

        def frame(payload):
            if not isinstance(payload, str):
                return
            prefix = payload[:2]
            if payload.startswith('40'):
                record['namespace_connected_at'] = now()
                record['namespace_packet_sha256'] = hashlib.sha256(payload.encode()).hexdigest()
            if payload.startswith(('0', '1', '2', '3', '40', '41')):
                record['engineio_control_frames'].append({'at': now(), 'prefix': prefix, 'bytes': len(payload)})
        ws.on('framereceived', frame)
        ws.on('close', lambda: record.update(closed_at=now()))

    def connected(self):
        return [row for row in self.sockets if row['namespace_connected_at'] is not None]

    def new_transport_probe(self, url):
        return self.page.evaluate("""url => new Promise(resolve => {
          let settled = false;
          const ws = new WebSocket(url);
          function finish(status) { if (!settled) { settled = true; resolve({status}); } }
          ws.onopen = () => { finish('opened'); ws.close(); };
          ws.onerror = () => finish('rejected');
          ws.onclose = () => finish('rejected');
          setTimeout(() => { finish('timeout'); try { ws.close(); } catch (_) {} }, 1000);
        })""", url)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['baseline', 'candidate'], required=True)
    args = parser.parse_args()
    assert os.geteuid() == 0 and not os.environ.get('ANETBBS_SCHEMA_MIGRATE_ONLY')
    assert sorted(path.name for path in Path('/sys/class/net').iterdir()) == ['lo']
    assert not Path('/var/run/docker.sock').exists()
    plan = json.loads(Path('/lab/plan.json').read_text())
    kind = 'base' if args.mode == 'baseline' else 'candidate'
    manifest = json.loads((Path('/lab/manifests') / (kind + '-manifest.json')).read_text())
    before = source_snapshot(manifest)
    evidence, private = Path('/evidence'), Path('/state/private')
    private.mkdir(mode=0o700)
    assert not list(private.iterdir())
    save(evidence / 'source-before.json', before)
    settings = {'username': 'shutdown_lab_user', 'password': secrets.token_urlsafe(30),
                'admin_password': secrets.token_urlsafe(30), 'secret': secrets.token_urlsafe(48),
                'slow_file_bytes': plan['slow_file_bytes'], 'forced_sparse_file_bytes': plan['forced_sparse_file_bytes']}
    save(private / 'settings.json', settings)
    os.chmod(private / 'settings.json', 0o600)
    hidden = [settings['password'], settings['admin_password'], settings['secret']]
    environment = dict(os.environ, FLASK_ENV='production', SECRET_KEY=settings['secret'],
        ANETBBS_DB_URL='sqlite:////state/shutdown.db', DATABASE_URL='sqlite:////state/shutdown.db',
        ANETBBS_GRACEFUL_SHUTDOWN='true', WEB_BIND=plan['bind_host'], WEB_PORT=str(plan['port']),
        SESSION_COOKIE_SECURE='false')
    environment.pop('ANETBBS_SCHEMA_MIGRATE_ONLY', None)
    server = Server(environment, private, hidden, [plan['drain_log_marker'], plan['warning_log_marker'],
                    'Starting ANetBBS web server on', 'INSTALL_DIR:'])
    report = {'status': 'FAIL', 'mode': args.mode, 'source_revision': manifest['revision'],
              'real_serve_entrypoint': ['python', 'deploy/serve.py'], 'cases': [],
              'one_shot_migration_flag': False, 'shutdown_stop_or_exit_mocked': False,
              'production_contacted': False, 'credentials_or_database_exported': False}
    active_downloads = []
    try:
        seed = subprocess.run(['/usr/local/bin/python', '/lab/fixture_seed.py'], env=environment,
                              cwd='/app', capture_output=True, text=True, timeout=60)
        (private / 'seed.log').write_text(seed.stdout + seed.stderr)
        assert seed.returncode == 0, 'Synthetic real-model seeding failed; sanitized failure context retained'
        fixtures = json.loads((private / 'fixture.json').read_text())
        report['fixture_metadata'] = {'normal_user_is_admin': fixtures['normal_user_is_admin'],
            'files': {kind: {'bytes': value['bytes'], 'blocks': value['blocks']}
                      for kind, value in fixtures['file_records'].items()}}
        config_command = "import json;from anetbbs.config import ProductionConfig;print(json.dumps({'TESTING':ProductionConfig.TESTING,'CSRF':getattr(ProductionConfig,'WTF_CSRF_ENABLED',True)}))"
        config = subprocess.check_output(['/usr/local/bin/python', '-c', config_command],
                                         cwd='/app', env=environment, text=True, timeout=30)
        report['production_configuration'] = json.loads(config)
        assert report['production_configuration'] == {'TESTING': False, 'CSRF': True}
        initial_pid = server.start('initial')
        server.ready(plan['bind_host'], plan['port'])
        origin = 'http://' + plan['bind_host'] + ':' + str(plan['port'])
        asset_data = json.loads(Path('/lab/assets-manifest.json').read_text())['assets']
        blocked_external = set()
        served_assets = set()
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=['--no-sandbox', '--disable-dev-shm-usage'])
            report['chromium_version'] = browser.version
            context = browser.new_context(viewport={'width': 1280, 'height': 850}, service_workers='block')

            def offline_assets(route):
                parsed = urlsplit(route.request.url)
                if parsed.hostname == plan['bind_host']:
                    return route.continue_()
                normalized = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, '', ''))
                asset = asset_data.get(normalized)
                if asset:
                    path = Path('/lab/assets') / asset['file']
                    assert sha(path) == asset['sha256']
                    served_assets.add(normalized)
                    return route.fulfill(status=200, body=path.read_bytes(), content_type=asset['mime'],
                                         headers={'Access-Control-Allow-Origin': '*'})
                blocked_external.add(normalized)
                return route.abort()
            context.route('**/*', offline_assets)
            context.add_init_script("window.__shutdownLabDocumentToken = Math.random().toString(36) + Date.now();")
            page = context.new_page()
            observer = BrowserObserver(page, plan['bind_host'])
            # A real failed CSRF POST demonstrates that production protection is on.
            rejected = context.request.post(origin + '/auth/login', form={'username': settings['username'], 'password': settings['password']})
            report['missing_csrf_login_status'] = rejected.status
            assert rejected.status == 400
            page.goto(origin + '/auth/login', wait_until='domcontentloaded')
            hidden.append(page.locator('input[name=csrf_token]').first.input_value())
            page.locator('input[name=username]').fill(settings['username'])
            page.locator('input[name=password]').fill(settings['password'])
            form = page.locator('input[name=password]').locator('xpath=ancestor::form')
            form.locator('input[type=submit],button[type=submit]').first.click()
            page.wait_for_selector('#bcastContainer')
            for cookie in context.cookies():
                hidden.append(cookie['value'])
            pump(page, lambda: bool(observer.connected()), now() + 20, 'base.html actual Socket.IO namespace never connected')
            assert observer.login_posts and observer.login_posts[-1]['csrf_nonempty']
            assert page.locator('script[src="https://cdn.socket.io/4.7.5/socket.io.min.js"]').count() == 1
            identity = page.evaluate('({time_origin:performance.timeOrigin, document_marker:window.__shutdownLabDocumentToken})')
            navigation_count = len(observer.navigations)
            initial_socket = observer.connected()[-1]
            page.screenshot(path=str(evidence / 'connected-before-signal.png'))

            def begin_download(record, forced=False):
                download = Download(plan['bind_host'], plan['port'], record, forced=forced)
                active_downloads.append(download)
                download.start()
                assert download.ready.wait(15) and download.error is None, download.error
                assert download.values['bytes'] < record['bytes']
                return download

            def close_admission_checks():
                checks = [refusal(plan['bind_host'], plan['port'], '/auth/login'),
                          refusal(plan['bind_host'], plan['port'], '/socket.io/?EIO=4&transport=polling')]
                probe = observer.new_transport_probe('ws://' + plan['bind_host'] + ':' + str(plan['port']) + '/socket.io/?EIO=4&transport=websocket')
                assert all(value['rejected'] for value in checks), checks
                assert probe['status'] == 'rejected', probe
                assert not any(row['status'] == 101 and row['at'] >= server.signal_time for row in observer.handshakes)
                return {'http_and_polling': checks, 'native_chromium_websocket': probe}

            download = begin_download(fixtures['file_records']['slow'])
            native_fd = file_in_progress(initial_pid, fixtures['file_records']['slow'])
            signalled = server.terminate()
            if args.mode == 'candidate':
                pump(page, lambda: any(event['pid'] == initial_pid and plan['drain_log_marker'] in event['line']
                     for event in server.events), now() + 2, 'Native drain-start log not observed')
                pump(page, lambda: initial_socket['closed_at'] is not None, now() + 2,
                     'Existing base.html WebSocket was not closed at drain start')
                assert initial_socket['closed_at'] >= server.signal_time
                assert not any(frame['prefix'] == '41' for frame in initial_socket['engineio_control_frames'])
            rejected_new = close_admission_checks()
            assert not download.finished.is_set(), 'Existing HTTP must still be held during post-signal admission probes'
            download.release.set()
            pump(page, download.finished.is_set, server.signal_time + plan['maximum_exit_elapsed_seconds'],
                 'Admitted native HTTP response did not complete within budget')
            assert download.error is None, download.error
            assert download.values['complete_monotonic'] > signalled['t0_before_signal']
            normal = {'case': 'live_websocket_and_finite_http', 'signal': signalled,
                      'pre_signal_native_file_descriptor': native_fd, 'new_admission': rejected_new,
                      'http': dict(download.values)}
            report['cases'].append(normal)
            if args.mode == 'baseline':
                pump(page, lambda: now() >= server.signal_time + plan['baseline_watchdog_seconds'],
                     server.signal_time + plan['baseline_watchdog_seconds'] + .1, 'Baseline observation clock')
                assert server.process.poll() is None, 'Baseline did not reproduce the process hang'
                assert initial_socket['closed_at'] is None, 'Baseline default WebSocket did not remain open'
                normal.update(observed_alive_after_seconds=now() - server.signal_time,
                              websocket_still_open_after_http_complete=True,
                              watchdog_cleanup=server.cleanup())
                report.update(status='PASS', result='EXPECTED_HANG',
                    baseline_result_scope='Observed real old process alive with WebSocket after finite HTTP completion; own cleanup is not product exit')
            else:
                exited = server.observe_exit(plan['maximum_exit_elapsed_seconds'], page)
                assert exited is not None and exited['elapsed_from_pre_signal'] <= 15.0, 'Child did not exit autonomously within strict15s'
                assert exited['returncode'] == 0, 'Finite admitted HTTP should finish with normal process exit'
                normal['autonomous_exit'] = exited
                if server.reader:
                    server.reader.join(timeout=2)
                restart_at = now()
                restarted_pid = server.start('restart')
                assert restarted_pid != initial_pid
                server.ready(plan['bind_host'], plan['port'])
                pump(page, lambda: any(row['namespace_connected_at'] >= restart_at for row in observer.connected()),
                     now() + 30, 'Same base.html Socket.IO client did not reconnect after restart')
                after_identity = page.evaluate('({time_origin:performance.timeOrigin, document_marker:window.__shutdownLabDocumentToken})')
                assert after_identity == identity and len(observer.navigations) == navigation_count
                resumed = [row for row in observer.connected() if row['namespace_connected_at'] >= restart_at][-1]
                assert resumed['namespace_packet_sha256'] != initial_socket['namespace_packet_sha256']
                page.screenshot(path=str(evidence / 'same-tab-reconnected.png'))
                normal['restart'] = {'pid': restarted_pid, 'same_host': plan['bind_host'], 'same_port': plan['port'],
                    'same_document_identity': after_identity, 'navigation_count_unchanged': True,
                    'automatic_new_namespace_connection': resumed, 'page_reload_called': False}
                # The same page remains alive. Keep a second real HTTP response unread through the15s budget.
                forced = begin_download(fixtures['file_records']['forced'], forced=True)
                forced_fd = file_in_progress(restarted_pid, fixtures['file_records']['forced'])
                second_signal = server.terminate()
                forced_case = {'case': 'real_unread_http_deadline', 'signal': second_signal,
                               'pre_signal_native_file_descriptor': forced_fd, 'http': dict(forced.values)}
                report['cases'].append(forced_case)
                pump(page, lambda: any(event['pid'] == restarted_pid and plan['drain_log_marker'] in event['line']
                     for event in server.events), now() + 2, 'Second native drain-start log missing')
                pump(page, lambda: resumed['closed_at'] is not None, now() + 2,
                     'Restarted base.html WebSocket was not closed at forced drain start')
                assert resumed['closed_at'] >= server.signal_time
                assert not any(frame['prefix'] == '41' for frame in resumed['engineio_control_frames'])
                forced_case['existing_transport_closed_at'] = resumed['closed_at']
                forced_case['new_admission'] = close_admission_checks()
                pump(page, lambda: now() >= server.signal_time + plan['force_alive_check_seconds'],
                     server.signal_time + plan['force_alive_check_seconds'] + .1, 'Forced observation clock')
                assert server.process.poll() is None and not forced.finished.is_set()
                forced_case['alive_at_seconds'] = now() - server.signal_time
                hard_exit = server.observe_exit(plan['maximum_exit_elapsed_seconds'], page)
                assert hard_exit is not None and hard_exit['elapsed_from_pre_signal'] <= 15.0, 'Real deadline did not exit within strict15s'
                assert hard_exit['returncode'] == plan['forced_deadline_expected_exit'] == 1
                if server.reader:
                    server.reader.join(timeout=2)
                warnings = [event for event in server.events if event['pid'] == restarted_pid and
                            plan['warning_log_marker'] in event['line'] and 'WARNING' in event['line']]
                assert warnings and all(event['received_monotonic'] >= server.signal_time for event in warnings)
                assert any(re.search(r'\([1-9]\d* active HTTP responses\)', event['line']) for event in warnings)
                forced_case.update(autonomous_exit=hard_exit, native_warnings=warnings,
                                   http_never_released=True, external_watchdog_used=False)
                report.update(status='PASS', result='REAL_PRODUCTION_SERVE_BROWSER_DRAIN_RECONNECT_AND_DEADLINE_PASS')
            report['browser'] = {'document_identity': identity, 'navigations': observer.navigations,
                'sockets': observer.sockets, 'handshakes': observer.handshakes, 'login_form_posts': observer.login_posts,
                'verified_assets_served': sorted(served_assets), 'other_external_assets_blocked': sorted(blocked_external)}
            browser.close()
        after = source_snapshot(manifest)
        assert after == before
        save(evidence / 'source-after.json', after)
    except Exception as error:
        report['status'] = 'FAIL'
        report['result'] = 'ACCEPTANCE_FAILED'
        report['error'] = {'type': type(error).__name__, 'message': server.sanitize(str(error))}
    finally:
        for download in active_downloads:
            download.cleanup()
        report['cleanup'] = server.cleanup()
        report['native_server_events'] = server.events
        if report['status'] != 'PASS':
            tails = {}
            for path in sorted(private.glob('*.log')):
                with path.open(encoding='utf-8', errors='replace') as stream:
                    lines = deque(stream, maxlen=20)
                # Redact BEFORE truncation so a partial credential cannot survive a cropped line.
                tails[path.name] = [server.sanitize(line.strip())[:500] for line in lines]
            save(evidence / 'failure-context.json', {'redacted_log_tails': tails,
                 'maximum_lines_per_log': 20, 'maximum_characters_per_redacted_line': 500,
                 'known_credentials_and_authentication_fields_redacted': True,
                 'raw_private_logs_exported': False})
        save(evidence / 'browser-receipt.json', report)
    raise SystemExit(0 if report['status'] == 'PASS' else 1)


if __name__ == '__main__':
    main()
