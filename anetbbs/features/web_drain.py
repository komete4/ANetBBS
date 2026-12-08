"""Opt-in accounting of HTTP, Socket.IO and native application work.

No route exposes process control. Signals are installed by deploy/serve.py.
The WSGI boundary runs before Flask/CSRF/auth hooks and owns the entire response
iterable, including close callbacks. A timeout never cancels accepted work.
"""
from contextvars import ContextVar
from concurrent.futures import ThreadPoolExecutor
from functools import wraps
import asyncio
import importlib
import math
import os
from pathlib import Path
import signal
import sys
import threading
import time
from urllib.parse import parse_qs

from .drain import DrainController, DrainRejected, StaleGeneration, current_lease


_integration = None
_thread_start = threading.Thread.start
_run_in_executor = asyncio.BaseEventLoop.run_in_executor
_executor_submit = ThreadPoolExecutor.submit
_tpool_execute = None
_pool_dispatch = ContextVar('gks_pool_dispatch', default=False)
_event_admission = ContextVar('gks_socket_event_admission', default=None)


def _mutex():
    patcher = sys.modules.get('eventlet.patcher')
    if patcher is not None:
        return patcher.original('_thread').allocate_lock()
    import _thread
    return _thread.allocate_lock()


class _Response:
    def __init__(self, response, lease, done):
        self.response, self.lease, self.done = response, lease, done
        self.iterator = iter(response)
        self.closed = False
        self._mutex = _mutex()
        self._advancing = 0
        self._close_requested = False
        self._closing = False

    def __iter__(self):
        return self

    def __next__(self):
        with self._mutex:
            if self.closed or self._closing:
                raise StopIteration
            self._advancing += 1
        try:
            with self.lease.activate():
                return next(self.iterator)
        except BaseException:
            with self._mutex:
                self._close_requested = True
            raise
        finally:
            with self._mutex:
                self._advancing -= 1
                close_now = self._close_requested and not self._advancing
            if close_now:
                self.close()

    def close(self):
        with self._mutex:
            if self.closed or self._closing:
                return
            self._close_requested = True
            # Closing a streaming generator from another callback/thread does
            # not cancel its currently executing next(). Keep the lease until
            # that real work returns; never mistake close-requested for done.
            if self._advancing:
                return
            self._closing = True
        try:
            with self.lease.activate():
                closer = getattr(self.response, 'close', None)
                if closer is not None:
                    closer()
        finally:
            with self._mutex:
                self.closed = True
                self._closing = False
            self.lease.release()
            self.done()


class DrainWSGIMiddleware:
    def __init__(self, application, integration):
        self.application, self.integration = application, integration
        self.engineio_path = getattr(application, 'engineio_path', '/socket.io/')

    @staticmethod
    def _reject(start_response):
        body = b'Service temporarily unavailable for maintenance.\n'
        start_response('503 Service Unavailable', [
            ('Content-Type', 'text/plain; charset=utf-8'),
            ('Content-Length', str(len(body))), ('Retry-After', '60'),
            ('Cache-Control', 'no-store')])
        return [body]

    def __call__(self, environ, start_response):
        state = self.integration
        # Engine.IO transports are not Flask business requests. Existing
        # transports may deliver final ACKs during drain; their application
        # events/ACK callbacks have independent accepted-work accounting.
        path = environ.get('PATH_INFO', '')
        if path.startswith(self.engineio_path):
            if state.controller.is_draining:
                sid = parse_qs(environ.get('QUERY_STRING', '')).get('sid', [None])[0]
                if not sid or sid not in state.server.eio.sockets:
                    return self._reject(start_response)
            return self.application(environ, start_response)
        try:
            lease = state.controller.acquire('http.request')
        except DrainRejected:
            return self._reject(start_response)
        state._increment('http')
        try:
            with lease.activate():
                response = self.application(environ, start_response)
                return _Response(response, lease, lambda: state._decrement('http'))
        except BaseException:
            lease.release()
            state._decrement('http')
            raise


def _tracked_thread_start(thread, *args, **kwargs):
    state = _integration
    if (state is None or _pool_dispatch.get() or
            getattr(thread, '_gks_drain_tracked', False)):
        return _thread_start(thread, *args, **kwargs)
    target = getattr(thread, '_target', None)
    if getattr(target, '_gks_drain_control', False):
        return _thread_start(thread, *args, **kwargs)
    # A copied ContextVar from an already-finished handler must not turn a late
    # descendant into untracked work. acquire rejects that expired lineage.
    parent = current_lease(include_released=True)
    if parent is not None:
        controller = parent.controller
    else:
        module = getattr(target, '__module__', '') or type(thread).__module__
        if not module.startswith('anetbbs.'):
            return _thread_start(thread, *args, **kwargs)
        controller = state.controller
    lease = controller.acquire('native.application', parent=parent)
    original_run = thread.run

    @wraps(original_run)
    def run(*run_args, **run_kwargs):
        try:
            with lease.activate():
                return original_run(*run_args, **run_kwargs)
        finally:
            lease.release()

    thread.run = run
    thread._gks_drain_tracked = True
    try:
        return _thread_start(thread, *args, **kwargs)
    except BaseException:
        lease.release()
        thread.run = original_run
        thread._gks_drain_tracked = False
        raise


def _application_controller(function):
    state = _integration
    module = getattr(function, '__module__', '')
    application = isinstance(module, str) and module.startswith('anetbbs.')
    return state.controller if state is not None and application else None


def _delegated_callable(function, kind, *, root_controller=None):
    """Own native pool work until the worker returns, even if its awaiter dies.

    A pool dispatch failure of uncertain submission state deliberately retains
    the lease: reporting a timeout is safer than certifying an unobserved job.
    """
    parent = current_lease(include_released=True)
    if _integration is None or (parent is None and root_controller is None):
        return function
    lease = parent.fork(kind) if parent is not None else root_controller.acquire(kind)
    @wraps(function)
    def worker(*args, **kwargs):
        token = _pool_dispatch.set(False)
        try:
            with lease.activate():
                return function(*args, **kwargs)
        finally:
            try:
                lease.release()
            finally:
                _pool_dispatch.reset(token)
    worker._gks_drain_lease = lease
    return worker


def _tracked_tpool_execute(function, *args, **kwargs):
    worker = _delegated_callable(function, 'native.tpool',
                                 root_controller=_application_controller(function))
    token = _pool_dispatch.set(True)
    try:
        return _tpool_execute(worker, *args, **kwargs)
    finally:
        # This is only the awaiter. Its cancellation must not release a worker
        # still queued/running in tpool's native threads.
        _pool_dispatch.reset(token)


def _tracked_run_in_executor(loop, executor, function, *args):
    worker = _delegated_callable(function, 'native.executor',
                                 root_controller=_application_controller(function))
    token = _pool_dispatch.set(True)
    try:
        return _run_in_executor(loop, executor, worker, *args)
    finally:
        _pool_dispatch.reset(token)


def _release_cancelled_job(future, worker):
    lease = getattr(worker, '_gks_drain_lease', None)
    if lease is not None:
        def completed(result):
            # Only the concurrent Future proves a queued job cannot run.
            # Cancelling an asyncio awaiter may leave its real worker alive.
            if result.cancelled():
                lease.release()
        future.add_done_callback(completed)
    return future


def _tracked_executor_submit(executor, function, /, *args, **kwargs):
    if _pool_dispatch.get():
        # run_in_executor already owns its job, and native tpool has its own
        # boundary. Neither must acquire a second lease here.
        future = _executor_submit(executor, function, *args, **kwargs)
        return _release_cancelled_job(future, function)
    worker = _delegated_callable(function, 'native.executor',
                                 root_controller=_application_controller(function))
    token = _pool_dispatch.set(True)
    try:
        # Persistent pool workers are infrastructure. The accepted callable
        # owns the lease until it returns, including work queued behind it.
        future = _executor_submit(executor, worker, *args, **kwargs)
    finally:
        _pool_dispatch.reset(token)
    return _release_cancelled_job(future, worker)


def _install_delegation_tracking():
    global _tpool_execute
    try:
        tpool = importlib.import_module('eventlet.tpool')
    except ImportError:
        pass
    else:
        if _tpool_execute is None:
            _tpool_execute = tpool.execute
        tpool.execute = _tracked_tpool_execute
    asyncio.BaseEventLoop.run_in_executor = _tracked_run_in_executor
    ThreadPoolExecutor.submit = _tracked_executor_submit


def _reset_delegation_tracking():
    tpool = sys.modules.get('eventlet.tpool')
    if tpool is not None and _tpool_execute is not None:
        tpool.execute = _tpool_execute
    asyncio.BaseEventLoop.run_in_executor = _run_in_executor
    ThreadPoolExecutor.submit = _executor_submit


class WebDrainIntegration:
    """One Flask/Socket.IO server, with gates tied to its controller."""

    def __init__(self, app, socketio, controller):
        self.app, self.socketio, self.controller = app, socketio, controller
        self.server = socketio.server
        self._lock = _mutex()
        self._pending = {'http': 0, 'event': 0, 'ack': 0}
        self._connections = set()
        self._workers = []
        self._close_task = None
        self._lifetime = controller.acquire('socket.lifecycle')
        self._raw_background = self.server.start_background_task
        self._wrap_socketio()
        controller.register_gate('web.http', self._close_http)
        controller.register_gate('web.socket', self._close_socket, self._resume_socket)
        app.wsgi_app = DrainWSGIMiddleware(app.wsgi_app, self)
        app.extensions['gks_web_drain'] = self
        global _integration
        _integration = self
        threading.Thread.start = _tracked_thread_start
        _install_delegation_tracking()

    def _increment(self, kind):
        with self._lock:
            self._pending[kind] += 1

    def _decrement(self, kind):
        with self._lock:
            self._pending[kind] -= 1

    def _idle(self):
        with self._lock:
            return not any(self._pending.values())

    def _close_http(self):
        self.controller.close_gate('web.http', generation=self.controller.generation)

    def _wrap_socketio(self):
        sio, server, manager = self.socketio, self.server, self.server.manager
        originals = getattr(sio, '_gks_drain_originals', None)
        if originals is None:
            originals = {'handle': sio._handle_event, 'auth': sio._auth_sweep_loop
                         if hasattr(sio, '_auth_sweep_loop') else None}
            sio._gks_drain_originals = originals
        raw_flask = originals['handle']
        raw_event = server._handle_event
        raw_background = self._raw_background
        raw_ack = manager._generate_ack_id

        def event(eio_sid, namespace, identifier, data):
            try:
                lease = self.controller.acquire('socket.event')
            except DrainRejected:
                return None
            self._increment('event')
            frame = {'lease': lease, 'transferred': False}
            token = _event_admission.set(frame)
            try:
                with lease.activate():
                    return raw_event(eio_sid, namespace, identifier, data)
            finally:
                _event_admission.reset(token)
                if not frame['transferred']:
                    lease.release()
                    self._decrement('event')

        def background(target, *args, **kwargs):
            if getattr(target, '_gks_drain_control', False):
                return raw_background(target, *args, **kwargs)
            frame = _event_admission.get()
            is_dispatch = (frame is not None and
                           getattr(target, '__name__', '') == '_handle_event_internal')
            if is_dispatch:
                lease = frame['lease']
                frame['transferred'] = True
            else:
                lease = self.controller.acquire(
                    'socket.background', parent=self.controller.current_lease())

            @wraps(target)
            def run(*job_args, **job_kwargs):
                try:
                    with lease.activate():
                        return target(*job_args, **job_kwargs)
                finally:
                    lease.release()
                    if is_dispatch:
                        self._decrement('event')
            try:
                return raw_background(run, *args, **kwargs)
            except BaseException:
                lease.release()
                if is_dispatch:
                    self._decrement('event')
                raise

        def handler(fn, message, namespace, sid, *args):
            key = (namespace, sid)
            parent = self.controller.current_lease()
            # A disconnect is cleanup of a connection admitted earlier. It
            # may run while admission is closed and must finish before receipt.
            with self._lock:
                known = key in self._connections
            if parent is None and message == 'disconnect' and known:
                parent = self._lifetime
            try:
                lease = self.controller.acquire('socket.handler', parent=parent)
            except DrainRejected:
                return False if message == 'connect' else None
            self._increment('event')
            try:
                with lease.activate():
                    result = raw_flask(fn, message, namespace, sid, *args)
                if message == 'connect' and result is not False:
                    with self._lock:
                        self._connections.add(key)
                return result
            finally:
                if message == 'disconnect':
                    with self._lock:
                        self._connections.discard(key)
                lease.release()
                self._decrement('event')

        def generate_ack(sid, callback):
            lease = self.controller.acquire('socket.ack', parent=self.controller.current_lease())
            self._increment('ack')
            @wraps(callback)
            def acknowledged(*args, **kwargs):
                try:
                    with lease.activate():
                        return callback(*args, **kwargs)
                finally:
                    lease.release()
                    self._decrement('ack')
            try:
                return raw_ack(sid, acknowledged)
            except BaseException:
                lease.release()
                self._decrement('ack')
                raise

        server._handle_event = event
        server.start_background_task = background
        manager._generate_ack_id = generate_ack
        sio._handle_event = handler

        if originals['auth'] is not None:
            def auth_sweep(app, active_server):
                try:
                    while sio.server is active_server and not self.controller.is_draining:
                        sio.sleep(5)
                        if sio.server is not active_server or self.controller.is_draining:
                            return
                        if sio._auth_connections:
                            with app.app_context():
                                sio.revoke_expired_auth_connections()
                finally:
                    sio._auth_sweep_task = None
            sio._auth_sweep_loop = auth_sweep

    def _close_socket(self):
        generation, lifetime = self.controller.generation, self._lifetime
        transports = list(self.server.eio.sockets)
        with lifetime.activate():
            self._close_task = self._raw_background(
                self._finish_socket_close, generation, lifetime, transports)

    def _finish_socket_close(self, generation, lifetime, transports):
        try:
            with lifetime.activate():
                while not self._idle():
                    if not self.controller.is_draining or self.controller.generation != generation:
                        return
                    self.socketio.sleep(.01)
                if not self.controller.is_draining or self.controller.generation != generation:
                    return
                # These session APIs close protocols and let their counted read
                # loops run finally/cleanup; no job or worker is killed.
                for module_name, close_name in (
                        ('anetbbs.web.irc_web', 'quit'),
                        ('anetbbs.web.web_terminal', 'close')):
                    module = sys.modules.get(module_name)
                    if module is None:
                        continue
                    lock = getattr(module, '_sessions_lock', None)
                    if lock is None:
                        lock = getattr(module, '_lock', None)
                    if lock is not None:
                        with lock:
                            sessions = list(module._sessions.values())
                    else:
                        sessions = list(getattr(module, '_sessions', {}).values())
                    for session in sessions:
                        if self.controller.generation != generation:
                            return
                        getattr(session, close_name)()
                # Never send a Socket.IO namespace-level server disconnect:
                # it disables the stock client's automatic reconnection.
                # When upstream owns TERM it closes Engine.IO once itself.
                owner = self.controller.shutdown_owner
                if owner is None or not owner.stopping:
                    for transport_sid in transports:
                        if self.controller.generation != generation:
                            return
                        self.server.eio.disconnect(transport_sid)
                self.controller.close_gate('web.socket', generation=generation)
                lifetime.release()
        except StaleGeneration:
            return
        except BaseException:
            self.controller.add_blocker('web.socket_cleanup_failed')

    def _resume_socket(self):
        if self._lifetime.released:
            self._lifetime = self.controller.acquire('socket.lifecycle')
        self._close_task = None

    def register_worker(self, name, module_name, thread_name, stop_name, start_name, start_args):
        """Join an existing module's cooperative stop, never infer zero from TCP."""
        gate = 'web.worker.' + name
        state = {'thread': None}

        def close():
            module = sys.modules.get(module_name)
            if module is None:
                self.controller.close_gate(gate, generation=self.controller.generation)
                return
            thread = getattr(module, thread_name, None)
            state['thread'] = thread
            getattr(module, stop_name)()
            generation = self.controller.generation
            def wait():
                while thread is not None and thread.is_alive():
                    if not self.controller.is_draining or self.controller.generation != generation:
                        return
                    self.socketio.sleep(.02)
                self.controller.close_gate(gate, generation=generation)
            wait._gks_drain_control = True
            self._raw_background(wait)

        def resume():
            module = sys.modules.get(module_name)
            if module is not None:
                generation = self.controller.generation
                def restart():
                    old_thread = getattr(module, thread_name, None)
                    while old_thread is not None and old_thread.is_alive():
                        if self.controller.is_draining or self.controller.generation != generation:
                            return
                        self.socketio.sleep(.02)
                    if not self.controller.is_draining and self.controller.generation == generation:
                        getattr(module, start_name)(*start_args)
                restart._gks_drain_control = True
                self._raw_background(restart)
        self.controller.register_gate(gate, close, resume)


def install_web_drain(app, socketio):
    """Install only when explicitly enabled; CLI/testing can inject a controller."""
    enabled = str(app.config.get('GKS_DRAIN_ENABLED', os.environ.get('GKS_DRAIN_ENABLED', 'false'))).lower() in ('true', '1', 'yes')
    if not enabled:
        # Factory rebinding must not leave opt-in global instrumentation active
        # for an unrelated app/test that has not enabled the feature.
        global _integration
        _integration = None
        threading.Thread.start = _thread_start
        _reset_delegation_tracking()
        originals = getattr(socketio, '_gks_drain_originals', None)
        if originals:
            socketio._handle_event = originals['handle']
            if originals['auth'] is not None:
                socketio._auth_sweep_loop = originals['auth']
        return None
    receipt_dir = app.config.get('GKS_DRAIN_RECEIPT_DIR') or os.environ.get('GKS_DRAIN_RECEIPT_DIR')
    receipt_dir = Path(receipt_dir) if receipt_dir else Path(app.config['DATA_DIR']) / 'drain'
    controller = app.extensions.get('gks_drain')
    if controller is None:
        controller = DrainController('web', receipt_dir / 'web.json')
        app.extensions['gks_drain'] = controller
    return WebDrainIntegration(app, socketio, controller)


def register_web_workers(app):
    state = app.extensions.get('gks_web_drain')
    if state is None:
        return
    inactive = app.testing or bool(os.environ.get('ANETBBS_SCHEMA_MIGRATE_ONLY'))
    # Existing cooperative stop flags are paired with actual thread completion.
    if not inactive:
        for args in (
            ('presence', 'anetbbs.core.presence', '_relay_thread', 'stop_presence_alert_relay', 'start_presence_alert_relay', (app,)),
            ('metrics', 'anetbbs.web.metrics', '_thread', 'stop_sampler', 'start_sampler', ()),
            ('directory', 'anetbbs.msp.anetbbs_directory', '_thread', 'stop_anetbbs_directory_refresher', 'start_anetbbs_directory_refresher', (app,))):
            state.register_worker(*args)
        for key in ('ECHOMAIL_ENABLED', 'RSS_ENABLED', 'MSP_ENABLED', 'SYSTAT_ENABLED',
                    'SBBSIMSG_AUTO_REFRESH', 'REGISTRY_MODE_ENABLED', 'REGISTRY_SELF_REGISTER'):
            if app.config.get(key):
                state.controller.add_blocker('web.uncovered.' + key.lower())


def install_process_signals(app, socketio):
    """Signal handlers only set flags; core locks are never entered in a handler."""
    controller = app.extensions.get('gks_drain')
    if controller is None:
        return None
    timeout = float(os.environ.get('GKS_DRAIN_TIMEOUT', '60'))
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError('GKS_DRAIN_TIMEOUT must be a positive finite number')
    pending = {'drain': False, 'resume': False, 'terminate': False}
    def request_drain(_signum, _frame):
        pending['drain'] = True
    def request_resume(_signum, _frame):
        pending['resume'] = True
    def request_exit(_signum, _frame):
        pending['drain'] = pending['terminate'] = True
    handlers = [('SIGUSR1', request_drain), ('SIGUSR2', request_resume)]
    # One TERM/INT owner. Keep manual maintenance generations, but leave the
    # first-signal deadline and process exit to the upstream native watchdog.
    if not app.config.get('ANETBBS_GRACEFUL_SHUTDOWN', False):
        handlers += [('SIGTERM', request_exit), ('SIGINT', request_exit)]
    for name, handler in handlers:
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), handler)

    def monitor():
        began, timed_out = None, False
        while True:
            if pending['resume'] and controller.shutdown_owner is not None and controller.shutdown_owner.stopping:
                pending['resume'] = False
            if pending['resume']:
                pending['resume'] = pending['drain'] = pending['terminate'] = False
                controller.resume(controller.generation)
                began, timed_out = None, False
            if pending['drain']:
                pending['drain'] = False
                controller.begin()
                began, timed_out = time.monotonic(), False
            if controller.is_draining:
                packet = controller.poll()
                if packet['status'] == 'DRAINED' and pending['terminate']:
                    # All admitted work has finished and its receipt was fsynced.
                    # This exit is an action AFTER proof, never the proof itself.
                    from ..models import db
                    with app.app_context():
                        db.session.remove()
                        db.engine.dispose()
                    os._exit(0)
                if began is not None and not timed_out and time.monotonic() - began >= timeout:
                    controller.timeout_receipt(controller.generation)
                    timed_out = True
            socketio.sleep(.05)
    # The monitor is process control, not accepted business work. Calling the
    # raw scheduler avoids making the monitor itself prevent every drain.
    state = app.extensions['gks_web_drain']
    monitor._gks_drain_control = True
    state._raw_background(monitor)
    return pending
