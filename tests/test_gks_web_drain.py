"""Synthetic HTTP/Socket.IO accepted-work drain tests; no external services."""
import asyncio
from contextvars import copy_context
import threading
import time
import unittest
from unittest.mock import patch

from flask import Flask, Response
from flask_socketio import SocketIO

from anetbbs.features.drain import DrainController, DrainRejected, validate_receipt
from anetbbs.features import web_drain


class WebDrainTests(unittest.TestCase):
    def setUp(self):
        self.app = Flask(__name__)
        self.app.config.update(SECRET_KEY='synthetic-only', TESTING=True)
        self.sio = SocketIO(self.app, async_mode='threading', logger=False,
                            engineio_logger=False)
        self.controller = DrainController('web-test')
        self.app.extensions['gks_drain'] = self.controller
        self.state = web_drain.WebDrainIntegration(self.app, self.sio, self.controller)
        self.releases = []
        self.threads = []

    def tearDown(self):
        for release in self.releases:
            release.set()
        for thread in self.threads:
            thread.join(3)
        if not self.controller.is_draining:
            self.controller.begin()
        self.controller.wait(3)
        web_drain._integration = None
        threading.Thread.start = web_drain._thread_start
        web_drain._reset_delegation_tracking()

    def run_thread(self, target):
        thread = threading.Thread(target=target)
        self.threads.append(thread)
        thread.start()
        return thread

    def release_event(self):
        event = threading.Event()
        self.releases.append(event)
        return event

    def test_new_http_is_rejected_before_any_flask_hook(self):
        hooks = []
        @self.app.before_request
        def write_presence():
            hooks.append('write')
        @self.app.route('/work', methods=['POST'])
        def work():
            hooks.append('business')
            return 'ok'
        generation = self.controller.begin()
        response = self.app.test_client().post('/work')
        self.assertEqual(response.status_code, 503)
        self.assertEqual(hooks, [])
        self.assertEqual(response.headers['Retry-After'], '60')
        self.assertEqual(self.controller.wait(2, generation)['status'], 'DRAINED')

    def test_inflight_http_finishes_after_admission_closes(self):
        entered, release, committed = threading.Event(), self.release_event(), []
        @self.app.route('/work')
        def work():
            entered.set()
            release.wait(3)
            committed.append('committed')
            return 'done'
        result = []
        def request():
            response = self.app.test_client().get('/work')
            result.append(response.status_code)
            response.close()
        self.run_thread(request)
        self.assertTrue(entered.wait(2))
        generation = self.controller.begin()
        timed = self.controller.wait(.05, generation)
        self.assertEqual(timed['status'], 'DRAIN_TIMEOUT')
        self.assertGreater(timed['active_counts'].get('http.request', 0), 0)
        release.set()
        drained = self.controller.wait(2, generation)
        self.assertEqual(drained['status'], 'DRAINED')
        self.assertEqual(committed, ['committed'])
        self.assertEqual(result, [200])

    def test_response_close_callbacks_are_still_counted(self):
        callbacks = []
        @self.app.route('/stream')
        def stream():
            response = Response(iter([b'part-one', b'part-two']))
            response.call_on_close(lambda: callbacks.append('closed'))
            return response
        response = self.app.test_client().get('/stream', buffered=False)
        generation = self.controller.begin()
        self.assertEqual(self.controller.wait(.03, generation)['status'], 'DRAIN_TIMEOUT')
        self.assertEqual(callbacks, [])
        response.close()
        response.close()
        self.assertEqual(self.controller.wait(2, generation)['status'], 'DRAINED')
        self.assertEqual(callbacks, ['closed'])

    def test_wsgi_application_error_releases_once(self):
        @self.app.route('/fail')
        def fail():
            raise ValueError('synthetic')
        with self.assertRaises(ValueError):
            self.app.test_client().get('/fail')
        generation = self.controller.begin()
        packet = self.controller.wait(2, generation)
        self.assertEqual(packet['status'], 'DRAINED')
        self.assertEqual(packet['admitted_counts']['http.request'],
                         packet['completed_counts']['http.request'])

    def test_concurrent_stream_close_does_not_forget_running_generator(self):
        entered, release, done = threading.Event(), self.release_event(), []
        def application(_environ, _start_response):
            def stream():
                entered.set()
                release.wait(3)
                done.append('generator commit')
                yield b'finished'
            return stream()
        boundary = web_drain.DrainWSGIMiddleware(application, self.state)
        response = boundary({'PATH_INFO': '/held-stream'}, lambda *_: None)
        self.run_thread(lambda: next(response))
        self.assertTrue(entered.wait(2))
        generation = self.controller.begin()
        response.close()
        self.assertEqual(self.controller.wait(.03, generation)['status'], 'DRAIN_TIMEOUT')
        self.assertEqual(done, [])
        release.set()
        self.assertEqual(self.controller.wait(2, generation)['status'], 'DRAINED')
        self.assertEqual(done, ['generator commit'])

    def test_native_delegated_work_outlives_http_and_prevents_false_zero(self):
        started, release, writes = threading.Event(), self.release_event(), []
        @self.app.route('/delegate')
        def delegate():
            def child():
                started.set()
                release.wait(3)
                writes.append('child commit')
            thread = threading.Thread(target=child)
            self.threads.append(thread)
            thread.start()
            return 'queued'
        response = self.app.test_client().get('/delegate')
        response.close()
        self.assertTrue(started.wait(2))
        generation = self.controller.begin()
        packet = self.controller.wait(.03, generation)
        self.assertEqual(packet['status'], 'DRAIN_TIMEOUT')
        self.assertGreater(packet['active_counts'].get('native.application', 0), 0)
        release.set()
        self.assertEqual(self.controller.wait(2, generation)['status'], 'DRAINED')
        self.assertEqual(writes, ['child commit'])

    def test_tpool_awaiter_timeout_keeps_actual_native_worker_counted(self):
        entered, release, writes = threading.Event(), self.release_event(), []
        def native():
            entered.set()
            release.wait(3)
            writes.append('tpool commit')
        def cancelled_awaiter(worker, *args, **kwargs):
            self.run_thread(lambda: worker(*args, **kwargs))
            self.assertTrue(entered.wait(2))
            raise TimeoutError('synthetic awaiter timeout, worker still running')
        @self.app.route('/tpool')
        def delegate():
            try:
                web_drain._tracked_tpool_execute(native)
            except TimeoutError:
                return 'awaiter finished'
        with patch.object(web_drain, '_tpool_execute', cancelled_awaiter):
            response = self.app.test_client().get('/tpool')
            response.close()
        generation = self.controller.begin()
        packet = self.controller.wait(.03, generation)
        self.assertEqual(packet['status'], 'DRAIN_TIMEOUT')
        self.assertEqual(packet['active_counts'].get('native.tpool'), 1)
        self.assertEqual(packet['active_counts'].get('native.application', 0), 0)
        release.set()
        self.assertEqual(self.controller.wait(2, generation)['status'], 'DRAINED')
        self.assertEqual(writes, ['tpool commit'])

    def test_inline_tpool_business_child_is_tracked_after_dispatch_returns(self):
        entered, release, writes = threading.Event(), self.release_event(), []
        def child():
            entered.set()
            release.wait(3)
            writes.append('inline child commit')
        def native():
            self.run_thread(child)
        def inline(worker, *args, **kwargs):
            return worker(*args, **kwargs)
        with self.controller.work('synthetic.http'):
            with patch.object(web_drain, '_tpool_execute', inline):
                web_drain._tracked_tpool_execute(native)
        self.assertTrue(entered.wait(2))
        generation = self.controller.begin()
        packet = self.controller.wait(.03, generation)
        self.assertEqual(packet['status'], 'DRAIN_TIMEOUT')
        self.assertEqual(packet['active_counts'].get('native.tpool', 0), 0)
        self.assertEqual(packet['active_counts'].get('native.application'), 1)
        release.set()
        self.assertEqual(self.controller.wait(2, generation)['status'], 'DRAINED')
        self.assertEqual(writes, ['inline child commit'])

    def test_async_executor_cancellation_keeps_running_worker_counted(self):
        entered, release, writes = threading.Event(), self.release_event(), []
        def native():
            entered.set()
            release.wait(3)
            writes.append('executor commit')
        async def exercise():
            with self.controller.work('synthetic.http'):
                future = asyncio.get_running_loop().run_in_executor(None, native)
            while not entered.is_set():
                await asyncio.sleep(.005)
            future.cancel()
            generation = self.controller.begin()
            packet = self.controller.wait(.03, generation)
            self.assertEqual(packet['status'], 'DRAIN_TIMEOUT')
            self.assertEqual(packet['active_counts'].get('native.executor'), 1)
            release.set()
            while self.controller.poll(generation)['status'] != 'DRAINED':
                await asyncio.sleep(.005)
        asyncio.run(exercise())
        self.assertEqual(writes, ['executor commit'])

    def test_uncertain_native_dispatch_failure_does_not_claim_completion(self):
        queued, writes = [], []
        def unknown_dispatch(worker):
            queued.append(worker)
            raise RuntimeError('synthetic uncertain submission result')
        with self.controller.work('synthetic.http'):
            with patch.object(web_drain, '_tpool_execute', unknown_dispatch):
                with self.assertRaises(RuntimeError):
                    web_drain._tracked_tpool_execute(lambda: writes.append('late commit'))
        generation = self.controller.begin()
        packet = self.controller.wait(.03, generation)
        self.assertEqual(packet['status'], 'DRAIN_TIMEOUT')
        self.assertEqual(packet['active_counts'].get('native.tpool'), 1)
        queued[0]()
        self.assertEqual(self.controller.wait(2, generation)['status'], 'DRAINED')
        self.assertEqual(writes, ['late commit'])

    def test_late_copied_parent_context_cannot_submit_untracked_pool_work(self):
        with self.controller.work('synthetic.http'):
            copied = copy_context()
        with patch.object(web_drain, '_tpool_execute') as tpool:
            with self.assertRaises(DrainRejected):
                copied.run(web_drain._tracked_tpool_execute, lambda: None)
            tpool.assert_not_called()
        with patch.object(web_drain, '_run_in_executor') as executor:
            with self.assertRaises(DrainRejected):
                copied.run(web_drain._tracked_run_in_executor,
                           object(), None, lambda: None)
            executor.assert_not_called()
        thread = threading.Thread(target=lambda: None)
        with self.assertRaises(DrainRejected):
            copied.run(thread.start)
        self.assertFalse(thread.is_alive())

    def test_failed_native_start_can_retry_with_a_new_live_lease(self):
        writes = []
        thread = threading.Thread(target=lambda: writes.append('retry commit'))
        with self.controller.work('synthetic.http'):
            with patch.object(web_drain, '_thread_start', side_effect=RuntimeError('synthetic start failure')):
                with self.assertRaises(RuntimeError):
                    thread.start()
            self.assertFalse(thread._gks_drain_tracked)
            thread.start()
        thread.join(2)
        self.assertEqual(writes, ['retry commit'])
        before_close = self.controller.snapshot()
        self.assertEqual(before_close['admitted_counts']['native.application'], 2)
        self.assertEqual(before_close['completed_counts']['native.application'], 2)
        generation = self.controller.begin()
        final = self.controller.wait(2, generation)
        self.assertEqual(final['status'], 'DRAINED')
        self.assertEqual(final['admitted_counts']['native.application'],
                         final['completed_counts']['native.application'])

    def test_socketio_inflight_finishes_but_new_events_do_not_run(self):
        started, release, writes = threading.Event(), self.release_event(), []
        @self.sio.on('held')
        def held(_data):
            started.set()
            release.wait(3)
            writes.append('held commit')
            return 'done'
        @self.sio.on('new-work')
        def new_work():
            writes.append('forbidden')
        client = self.sio.test_client(self.app)
        self.run_thread(lambda: client.emit('held', {}, callback=True))
        self.assertTrue(started.wait(2))
        generation = self.controller.begin()
        client.emit('new-work')
        self.assertEqual(self.controller.wait(.03, generation)['status'], 'DRAIN_TIMEOUT')
        release.set()
        self.assertEqual(self.controller.wait(2, generation)['status'], 'DRAINED')
        self.assertEqual(writes, ['held commit'])

    def test_socketio_delegated_task_is_retained_after_handler_returns(self):
        entered, release, writes = threading.Event(), self.release_event(), []
        @self.sio.on('delegate')
        def delegate():
            def task():
                entered.set()
                release.wait(3)
                writes.append('background commit')
            self.sio.start_background_task(task)
            return 'accepted'
        client = self.sio.test_client(self.app)
        self.assertEqual(client.emit('delegate', callback=True), 'accepted')
        self.assertTrue(entered.wait(2))
        generation = self.controller.begin()
        timed = self.controller.wait(.03, generation)
        self.assertEqual(timed['status'], 'DRAIN_TIMEOUT')
        self.assertGreater(timed['active_counts'].get('socket.background', 0), 0)
        release.set()
        self.assertEqual(self.controller.wait(2, generation)['status'], 'DRAINED')
        self.assertEqual(writes, ['background commit'])

    def test_ack_callback_remains_pending_and_can_complete_during_drain(self):
        writes = []
        with self.controller.work('synthetic.emit'):
            identifier = self.sio.server.manager._generate_ack_id(
                'synthetic-sid', lambda *args: writes.append('ack commit'))
        generation = self.controller.begin()
        self.assertEqual(self.controller.wait(.03, generation)['status'], 'DRAIN_TIMEOUT')
        self.sio.server.manager.trigger_callback('synthetic-sid', identifier, [])
        self.assertEqual(self.controller.wait(2, generation)['status'], 'DRAINED')
        self.assertEqual(writes, ['ack commit'])

    def test_timeout_then_resume_preserves_work_and_invalidates_old_receipt(self):
        lease = self.controller.acquire('held.accepted')
        old_generation = self.controller.begin()
        timed = self.controller.wait(.01, old_generation)
        self.assertEqual(timed['status'], 'DRAIN_TIMEOUT')
        self.controller.resume(old_generation)
        self.assertFalse(self.controller.is_draining)
        self.assertNotEqual(self.controller.generation, old_generation)
        self.assertEqual(self.controller.snapshot()['active_counts']['held.accepted'], 1)
        lease.release()
        new_generation = self.controller.begin()
        final = self.controller.wait(2, new_generation)
        self.assertEqual(final['status'], 'DRAINED')
        self.assertFalse(validate_receipt(
            final, process_instance=self.controller.process_instance,
            generation=old_generation, pid=self.controller.pid,
            pid_start_ticks=self.controller.pid_start_ticks))

    def test_unsafe_uncovered_backend_explicitly_blocks(self):
        self.app.config.update(TESTING=False, ECHOMAIL_ENABLED=True)
        web_drain.register_web_workers(self.app)
        generation = self.controller.begin()
        timed = self.controller.wait(.02, generation)
        self.assertEqual(timed['status'], 'DRAIN_TIMEOUT')
        self.assertIn('web.uncovered.echomail_enabled', timed['blockers'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
