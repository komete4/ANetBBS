"""GKS accepted-work lineage shares upstream's one signal/deadline owner."""
import signal
import sys
import threading
from types import SimpleNamespace

import pytest

from anetbbs import web_shutdown
from anetbbs.features.drain import DrainController, DrainRejected
from anetbbs.features import web_drain


def install(monkeypatch, controller, sleep):
    tasks, handlers, events = [], {}, []
    monkeypatch.setattr(web_shutdown, '_start_deadline_watchdog', lambda shutdown: None)
    monkeypatch.setattr(signal, 'signal', lambda number, handler: handlers.__setitem__(number, handler))
    app = SimpleNamespace(config={'ANETBBS_GRACEFUL_SHUTDOWN': True},
        extensions={'gks_drain': controller}, wsgi_app=lambda *args: [])
    engineio = SimpleNamespace(handlers={'connect': lambda *args: True},
        disconnect=lambda: events.append('Engine.IO closed'))
    engineio.on = lambda event, handler: engineio.handlers.__setitem__(event, handler)
    sio = SimpleNamespace(server=SimpleNamespace(eio=engineio), sleep=sleep,
        start_background_task=tasks.append, stop=lambda: events.append('process stop'))
    shutdown = web_shutdown.install_web_shutdown(app, sio)
    return app, sio, shutdown, tasks, handlers, events


def test_signal_latch_blocks_fresh_background_but_retains_existing_children(monkeypatch):
    controller = DrainController('bridge')
    controller.register_gate('worker', on_drain=lambda: controller.close_gate('worker'))
    parent = controller.acquire('accepted.worker')
    child = None
    clock = [100.0]
    monkeypatch.setattr(web_shutdown.time, 'monotonic', lambda: clock[0])

    def sleep(_delay):
        assert controller.snapshot()['status'] == 'DRAINING'
        assert events == ['Engine.IO closed']
        clock[0] = 110.0
        handlers[signal.SIGINT](signal.SIGINT, None)
        child.release()
        parent.release()

    app, sio, shutdown, tasks, handlers, events = install(monkeypatch, controller, sleep)
    assert getattr(tasks[0], '_gks_drain_control', False)
    handlers[signal.SIGTERM](signal.SIGTERM, None)
    assert controller.snapshot()['status'] == 'ACTIVE'  # monitor has not run
    with pytest.raises(DrainRejected):
        controller.acquire('late.worker')
    child = parent.fork('accepted.child')
    tasks[0]()
    assert events == ['Engine.IO closed', 'process stop']
    assert controller.poll()['status'] == 'DRAINED'
    assert controller.snapshot()['active_total'] == 0
    assert shutdown.deadline == 115.0


def test_gks_maintenance_does_not_replace_upstream_term_or_int(monkeypatch):
    controller = DrainController('bridge')
    app, sio, shutdown, tasks, handlers, events = install(monkeypatch, controller, lambda _: None)
    upstream = dict(handlers)
    app.extensions['gks_web_drain'] = SimpleNamespace(_raw_background=tasks.append)
    monkeypatch.setattr(signal, 'SIGUSR1', 10001, raising=False)
    monkeypatch.setattr(signal, 'SIGUSR2', 10002, raising=False)
    web_drain.install_process_signals(app, sio)
    assert handlers[signal.SIGTERM] == upstream[signal.SIGTERM]
    assert handlers[signal.SIGINT] == upstream[signal.SIGINT]
    assert set(handlers) == {signal.SIGTERM, signal.SIGINT, 10001, 10002}
    assert len(tasks) == 2  # two control monitors, neither is accepted work
    assert all(getattr(task, '_gks_drain_control', False) for task in tasks)


def test_failed_receipt_never_permits_clean_process_exit(monkeypatch, tmp_path):
    invalid_receipt = tmp_path / 'directory-not-receipt'
    invalid_receipt.mkdir()
    controller = DrainController('bridge', invalid_receipt)
    controller.register_gate('worker', on_drain=lambda: controller.close_gate('worker'))

    class ObservedWaiting(Exception):
        pass

    def sleep(_delay):
        assert controller.snapshot()['receipt_error'] is not None
        raise ObservedWaiting()

    app, sio, shutdown, tasks, handlers, events = install(monkeypatch, controller, sleep)
    shutdown.request_shutdown()
    with pytest.raises(ObservedWaiting):
        tasks[0]()
    assert events == ['Engine.IO closed']
    assert controller.snapshot()['status'] != 'DRAINED'


@pytest.mark.parametrize('path', ['/socket.io/', '/events/'])
@pytest.mark.parametrize('suffix', ['', 'transport-subpath'])
def test_gks_wrapper_preserves_engineio_prefix_without_http_lease(path, suffix):
    raw = object()

    def application(environ, start):
        return raw

    application.engineio_path = path
    controller = SimpleNamespace(is_draining=False,
        acquire=lambda *_: pytest.fail('A transport acquired an HTTP lease'))
    state = SimpleNamespace(controller=controller)
    middleware = web_drain.DrainWSGIMiddleware(application, state)
    assert middleware.engineio_path == path
    assert middleware({'PATH_INFO': path + suffix}, lambda *_: None) is raw
    controller.is_draining = True
    statuses = []
    result = middleware({'PATH_INFO': path + suffix, 'QUERY_STRING': ''},
                        lambda status, headers: statuses.append(status))
    assert statuses == ['503 Service Unavailable'] and b'maintenance' in b''.join(result)


@pytest.mark.parametrize(('stopping', 'transport_closes'), [(None, 1), (False, 1), (True, 0)])
def test_manual_maintenance_closes_transport_even_with_installed_owner(monkeypatch, stopping, transport_closes):
    controller = DrainController('maintenance')
    controller.register_gate('web.socket')
    lifetime = controller.acquire('socket.lifecycle')
    controller.shutdown_owner = None if stopping is None else SimpleNamespace(stopping=stopping)
    controller.begin()
    closed = []
    for name in ('anetbbs.web.irc_web', 'anetbbs.web.web_terminal'):
        monkeypatch.setitem(sys.modules, name, None)
    state = SimpleNamespace(controller=controller, _idle=lambda: True,
        _lock=threading.Lock(), _connections={('namespace', 'sid')},
        server=SimpleNamespace(
            disconnect=lambda *_a, **_kw: pytest.fail('Namespace disconnect disables reconnect'),
            eio=SimpleNamespace(disconnect=lambda sid: closed.append(sid))))
    web_drain.WebDrainIntegration._finish_socket_close(
        state, controller.generation, lifetime, ['transport'])
    assert len(closed) == transport_closes
    assert controller.poll()['status'] == 'DRAINED' and lifetime.released
