"""Explicit web opt-outs preserve stock defaults and stop dispatch/worker I/O."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask
import pytest


FLAGS = ('PASSWORD_RECOVERY_ENABLED', 'WEB_TERMINAL_ENABLED', 'EBOOKS_ENABLED',
         'RSS_ENABLED', 'PERSONAL_PAGES_PUBLISHING_ENABLED', 'SBBSIMSG_AUTO_REFRESH')


@pytest.mark.parametrize(('value', 'expected'), [(None, True), ('true', True), ('false', False)])
def test_real_startup_config_reads_opt_out_without_changing_enabled_defaults(tmp_path, value, expected):
    repository = Path(__file__).resolve().parents[1]
    assert not (repository / '.env').exists()
    environment = dict(os.environ, TMP=str(tmp_path), TEMP=str(tmp_path), TMPDIR=str(tmp_path),
                       DATABASE_URL='sqlite:///:memory:', PYTHONDONTWRITEBYTECODE='1')
    for name in FLAGS:
        environment.pop(name, None)
        if value is not None:
            environment[name] = value
    code = ('import json,sys;sys.path.insert(0,sys.argv[1]);'
            'from anetbbs.config import ProductionConfig;'
            'print(json.dumps({name:getattr(ProductionConfig,name) for name in sys.argv[2:]}))')
    result = subprocess.check_output([sys.executable, '-B', '-c', code, str(repository), *FLAGS],
                                     env=environment, cwd=tmp_path, text=True)
    assert json.loads(result) == dict.fromkeys(FLAGS, expected)


ROUTES = [
    ('auth', 'auth_bp', 'PASSWORD_RECOVERY_ENABLED', '/auth/forgot', 'GET'),
    ('auth', 'auth_bp', 'PASSWORD_RECOVERY_ENABLED', '/auth/forgot/verify', 'GET'),
    ('auth', 'auth_bp', 'PASSWORD_RECOVERY_ENABLED', '/auth/reset/synthetic-token', 'POST'),
    ('web_terminal', 'term_bp', 'WEB_TERMINAL_ENABLED', '/terminal/', 'GET'),
    ('ebooks', 'ebooks_bp', 'EBOOKS_ENABLED', '/games/ebooks/classics', 'GET'),
    ('rss', 'rss_bp', 'RSS_ENABLED', '/rss/', 'GET'),
    ('rss', 'redirect_bp', 'RSS_ENABLED', '/r/1', 'GET'),
    ('personal_pages', 'pages_bp', 'PERSONAL_PAGES_PUBLISHING_ENABLED', '/_pages/', 'GET'),
    ('personal_pages', 'pages_bp', 'PERSONAL_PAGES_PUBLISHING_ENABLED', '/_pages/upload', 'POST'),
    ('personal_pages', 'pages_bp', 'PERSONAL_PAGES_PUBLISHING_ENABLED', '/_pages/delete/synthetic.html', 'POST'),
]


@pytest.mark.parametrize(('module_name', 'blueprint_name', 'flag', 'path', 'method'), ROUTES)
@pytest.mark.parametrize('enabled', [True, False])
def test_real_blueprint_gate_stops_dispatch_before_a_disabled_feature_can_do_io(
        module_name, blueprint_name, flag, path, method, enabled):
    module = importlib.import_module('anetbbs.web.' + module_name)
    blueprint = getattr(module, blueprint_name)
    app = Flask('feature-admission-unit')
    app.config.update(SECRET_KEY='synthetic-unit-secret', PUBLIC_BASE_URL='http://lab.invalid',
                      BBS_DOMAIN='lab.invalid', **{flag: enabled})
    app.register_blueprint(blueprint)
    admitted = Mock(return_value='admitted')
    # Isolate the actual registered before-request gates from downstream
    # database/network handlers. No source blueprint or auth assertion changes.
    for endpoint in list(app.view_functions):
        if endpoint.startswith(blueprint.name + '.'):
            app.view_functions[endpoint] = admitted
    response = app.test_client().open(path, method=method, base_url='http://lab.invalid')
    assert response.status_code == (200 if enabled else 404)
    assert admitted.call_count == (1 if enabled else 0)


def test_disabled_rss_does_not_create_or_wake_a_background_worker():
    from anetbbs.rss import poller
    with patch.object(poller.threading, 'Thread') as thread, \
            patch.object(poller, '_stop_event', SimpleNamespace(clear=Mock())) as stop:
        poller.start_poller(SimpleNamespace(config={'RSS_ENABLED': False}))
        thread.assert_not_called()
        stop.clear.assert_not_called()


def test_disabled_terminal_rejects_socket_connect_and_open_before_resolving_a_target(monkeypatch):
    from anetbbs.web import web_terminal
    handlers = {}

    class Socket:
        def on(self, name, namespace):
            def register(function):
                handlers[name] = function
                return function
            return register

    web_terminal.register_socketio_handlers(Socket())
    app = Flask('feature-socket-admission-unit')
    app.config['WEB_TERMINAL_ENABLED'] = False
    monkeypatch.setattr(web_terminal, 'current_user', SimpleNamespace(is_authenticated=True))
    resolver = Mock(side_effect=AssertionError('Disabled feature attempted target resolution'))
    monkeypatch.setattr(web_terminal, '_resolve_safe_destination_impl', resolver)
    with app.test_request_context('/'):
        assert handlers['connect']() is False
        assert handlers['term_open']({'host': 'synthetic.invalid', 'port': 2323}) is False
    resolver.assert_not_called()


@pytest.mark.parametrize('enabled', [True, False])
def test_tools_landing_pages_follow_the_same_explicit_policy(monkeypatch, enabled):
    from anetbbs.web import main
    endpoints = {'rss.index', 'web_terminal.index', 'personal_pages.my_pages'}
    app = Flask('feature-tools-admission-unit')
    app.config.update(BBS_DOMAIN='lab.invalid', RSS_ENABLED=enabled,
                      WEB_TERMINAL_ENABLED=enabled, PERSONAL_PAGES_PUBLISHING_ENABLED=enabled)
    app.register_blueprint(main.main_bp)
    monkeypatch.setattr(main, 'current_user', SimpleNamespace(is_authenticated=True))
    monkeypatch.setattr(main, 'render_template', lambda template, section, cfg:
                        json.dumps([tool[0] for tool in cfg['tools']]))
    for section, configuration in main.TOOLS_HUB_SECTIONS.items():
        expected = [tool[0] for tool in configuration['tools']
                    if enabled or tool[0] not in endpoints]
        response = app.test_client().get('/tools/' + section)
        assert response.status_code == 200
        assert json.loads(response.get_data(as_text=True)) == expected
