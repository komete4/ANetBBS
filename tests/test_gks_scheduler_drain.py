"""Synthetic accepted-work and generation tests for scheduler draining.

No production data, subprocess handlers, or network participates. The native
handler fallback is exercised with deterministic barriers; the separate Linux
Eventlet integration exercises the actual tpool path.
"""
from contextlib import closing
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from flask import Flask
from sqlalchemy.pool import NullPool

from anetbbs.events import runner
from anetbbs.features.drain import DrainController, StaleGeneration
from anetbbs.models import db, ScheduledEvent


def cooperative(handler):
    handler._gks_drain_cooperative_test_handler = True
    return handler


class SchedulerDrainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='gks-scheduler-drain-')
        self.app = Flask('synthetic-scheduler-drain')
        self.app.config.update(TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite:///' + str(Path(self.temp.name) / 'state.sqlite3'),
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
            SQLALCHEMY_ENGINE_OPTIONS={'poolclass': NullPool})
        db.init_app(self.app)
        self.controller = DrainController('test-scheduler')
        self.app.extensions['gks_drain'] = self.controller
        self.controller.register_gate('test-entry',
            on_drain=lambda: self.controller.close_gate(
                'test-entry', generation=self.controller.generation))
        with self.app.app_context():
            db.create_all()
            db.session.execute(db.text('CREATE TABLE scheduler_drain_markers(value TEXT)'))
            db.session.commit()
        self.native = patch.object(runner, '_EVENTLET_AVAILABLE', False)
        self.native.start()
        self.releases, self.threads = [], []

    def tearDown(self):
        for event in self.releases:
            event.set()
        for thread in self.threads:
            thread.join(3)
            self.assertFalse(thread.is_alive(), 'Synthetic caller did not finish')
        runner.stop_event_scheduler(self.app, wait=True, timeout=3)
        self.native.stop()
        with self.app.app_context():
            db.session.remove()
            db.engine.dispose()
        self.temp.cleanup()

    def event(self, key='barrier'):
        with self.app.app_context():
            row = ScheduledEvent(name='Synthetic ' + key, handler_key=key,
                schedule_json=json.dumps({'kind': 'interval', 'minutes': 60}),
                params_json='{}', is_enabled=True)
            db.session.add(row)
            db.session.commit()
            return row.id

    def invoke(self, event_id):
        with self.app.app_context():
            return runner.fire(self.app, event_id)

    def eventually(self, predicate, seconds=3):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.005)
        self.fail('Synthetic scheduler barrier did not settle')

    def test_handler_timeout_retains_real_work_and_later_commit(self):
        entered, release = threading.Event(), threading.Event()
        self.releases.append(release)
        @cooperative
        def handler(app, params):
            entered.set()
            release.wait(3)
            db.session.execute(db.text("INSERT INTO scheduler_drain_markers VALUES ('after-timeout')"))
            db.session.commit()
            return True, 'finished'
        event_id = self.event()
        from anetbbs.events.handlers import REGISTRY
        with patch.dict(REGISTRY, {'barrier': handler}), \
             patch.object(runner, '_HANDLER_TIMEOUT_SEC', .02):
            ok, output = self.invoke(event_id)
        self.assertFalse(ok)
        self.assertIn('timed out', output)
        self.assertTrue(entered.is_set())
        generation = self.controller.begin()
        receipt = self.controller.timeout_receipt(generation)
        self.assertEqual(receipt['status'], 'DRAIN_TIMEOUT')
        self.assertEqual(receipt['active_counts'], {'scheduler.handler': 1})
        release.set()
        self.eventually(lambda: self.controller.poll(generation)['status'] == 'DRAINED')
        with self.app.app_context():
            self.assertEqual(db.session.execute(db.text('SELECT value FROM scheduler_drain_markers')).all(), [('after-timeout',)])

    def test_fire_lease_covers_result_commit_after_handler_returns(self):
        event_id = self.event()
        entered, release = threading.Event(), threading.Event()
        self.releases.append(release)
        result = {}
        @cooperative
        def handler(app, params):
            return True, 'done'
        real_commit = db.session.commit
        def held_commit():
            entered.set()
            release.wait(3)
            return real_commit()
        def caller():
            result['value'] = self.invoke(event_id)
        from anetbbs.events.handlers import REGISTRY
        with patch.dict(REGISTRY, {'barrier': handler}), \
             patch.object(db.session, 'commit', side_effect=held_commit):
            thread = threading.Thread(target=caller)
            self.threads.append(thread)
            thread.start()
            self.assertTrue(entered.wait(2))
            generation = self.controller.begin()
            receipt = self.controller.poll(generation)
            self.assertEqual(receipt['status'], 'DRAINING')
            self.assertEqual(receipt['active_counts'], {'scheduler.fire': 1})
            release.set()
            thread.join(2)
            self.assertFalse(thread.is_alive())
        self.assertTrue(result['value'][0])
        self.assertEqual(self.controller.poll(generation)['status'], 'DRAINED')

    def test_manual_fire_after_close_does_not_even_query_event(self):
        generation = self.controller.begin()
        with patch.object(runner, '_fire_admitted', side_effect=AssertionError('must not read')) as body:
            result = self.invoke(123456)
        self.assertEqual(result, (False, 'event scheduler is draining'))
        body.assert_not_called()
        self.assertEqual(self.controller.poll(generation)['active_total'], 0)

    def test_stop_wakes_initial_delay_and_no_tick_is_admitted(self):
        with patch.object(runner, '_tick') as tick:
            thread = runner.start_event_scheduler(self.app, initial_delay=60)
            generation = self.controller.begin()
            self.assertTrue(runner.stop_event_scheduler(self.app, wait=True, timeout=2))
            thread.join(2)
            self.assertFalse(thread.is_alive())
            tick.assert_not_called()
        receipt = self.controller.poll(generation)
        self.assertEqual(receipt['status'], 'DRAINED')
        self.assertEqual(receipt['active_counts'], {})
        self.assertTrue(receipt['gates']['scheduler'])

    def test_tick_stops_before_a_second_due_event(self):
        from anetbbs.events.handlers import REGISTRY
        first_id, second_id = self.event('first'), self.event('second')
        first_done = threading.Event()
        calls = []
        @cooperative
        def first(app, params):
            calls.append('first')
            self.controller.begin()
            first_done.set()
            return True, 'first finished'
        @cooperative
        def second(app, params):
            calls.append('second')
            return True, 'unexpected'
        with patch.dict(REGISTRY, {'first': first, 'second': second}):
            thread = runner.start_event_scheduler(self.app, initial_delay=0)
            self.assertTrue(first_done.wait(2))
            self.assertTrue(runner.stop_event_scheduler(self.app, wait=True, timeout=2))
            thread.join(2)
        self.assertEqual(calls, ['first'])
        self.assertEqual(self.controller.poll()['status'], 'DRAINED')
        with self.app.app_context():
            self.assertIsNotNone(db.session.get(ScheduledEvent, first_id).last_run_at)
            self.assertIsNone(db.session.get(ScheduledEvent, second_id).last_run_at)

    def test_resume_does_not_forget_a_timed_out_handler(self):
        entered, release = threading.Event(), threading.Event()
        self.releases.append(release)
        @cooperative
        def handler(app, params):
            entered.set(); release.wait(3)
            return True, 'late'
        from anetbbs.events.handlers import REGISTRY
        with patch.dict(REGISTRY, {'barrier': handler}), \
             patch.object(runner, '_HANDLER_TIMEOUT_SEC', .02):
            self.invoke(self.event())
        first = self.controller.begin()
        self.assertEqual(self.controller.timeout_receipt(first)['active_total'], 1)
        self.controller.resume(first)
        with self.assertRaises(StaleGeneration):
            self.controller.poll(first)
        self.assertEqual(self.controller.snapshot()['active_total'], 1)
        second = self.controller.begin()
        self.assertNotEqual(first, second)
        self.assertEqual(self.controller.poll(second)['status'], 'DRAINING')
        release.set()
        self.eventually(lambda: self.controller.poll(second)['status'] == 'DRAINED')

    def test_resume_waits_for_old_loop_before_starting_a_new_sweep(self):
        entered, release, resumed = threading.Event(), threading.Event(), threading.Event()
        self.releases.append(release)
        calls = []
        def tick(app):
            calls.append(len(calls) + 1)
            if len(calls) == 1:
                entered.set(); release.wait(3)
            else:
                resumed.set()
        with patch.object(runner, '_tick', side_effect=tick):
            runner.start_event_scheduler(self.app, tick_sec=60, initial_delay=0)
            self.assertTrue(entered.wait(2))
            generation = self.controller.begin()
            self.controller.resume(generation)
            self.assertEqual(calls, [1])
            release.set()
            self.assertTrue(resumed.wait(2))
            new_generation = self.controller.begin()
            self.assertTrue(runner.stop_event_scheduler(self.app, wait=True, timeout=2))
        self.assertEqual(calls, [1, 2])
        self.assertEqual(self.controller.poll(new_generation)['status'], 'DRAINED')

    def test_unverified_detached_handler_blocks_even_after_function_returns(self):
        from anetbbs.events.handlers import REGISTRY
        def unverified(app, params):
            return True, 'returned is not proof of descendants'
        with patch.dict(REGISTRY, {'barrier': unverified}):
            self.assertTrue(self.invoke(self.event())[0])
        generation = self.controller.begin()
        packet = self.controller.timeout_receipt(generation)
        self.assertEqual(packet['active_total'], 0)
        self.assertEqual(packet['status'], 'DRAIN_TIMEOUT')
        self.assertIn('scheduler.untracked_handler', packet['blockers'])

    def test_builtin_identity_cannot_be_replaced_by_a_same_key_plugin(self):
        from anetbbs.events.handlers import REGISTRY
        with patch.dict(REGISTRY, {'noop': lambda app, params: (True, 'substituted')}):
            self.assertTrue(self.invoke(self.event('noop'))[0])
        self.controller.begin()
        self.assertIn('scheduler.untracked_handler', self.controller.snapshot()['blockers'])

    def test_canonical_synchronous_builtin_can_drain(self):
        self.assertTrue(self.invoke(self.event('noop'))[0])
        generation = self.controller.begin()
        self.assertEqual(self.controller.poll(generation)['status'], 'DRAINED')

    def test_real_worker_completion_releases_lease_even_if_gate_update_errors(self):
        lease = self.controller.acquire('scheduler.handler')
        class FailingState:
            def handler_finished(self, marker):
                raise RuntimeError('synthetic receipt/gate update failure')
        with self.assertRaisesRegex(RuntimeError, 'synthetic'):
            runner._call_with_app_context(self.app, lambda app, params: (True, 'done'),
                                          {}, lease, FailingState(), object())
        self.assertEqual(self.controller.snapshot()['active_total'], 0)

    def test_disabled_feature_preserves_existing_fire_behavior(self):
        self.app.extensions.pop('gks_drain')
        from anetbbs.events.handlers import REGISTRY
        with patch.dict(REGISTRY, {'barrier': lambda app, params: (True, 'legacy custom')}):
            self.assertEqual(self.invoke(self.event()), (True, 'legacy custom'))
        self.assertEqual(self.controller.snapshot()['blockers'], [])


class EventletSchedulerDrainTests(unittest.TestCase):
    def test_real_tpool_timeout_and_resume_keep_the_native_worker(self):
        import subprocess
        import sys
        import textwrap
        code = textwrap.dedent("""
            import eventlet
            eventlet.monkey_patch()
            from eventlet.patcher import original
            from contextlib import closing
            import json, tempfile, time
            from pathlib import Path
            from unittest.mock import patch
            from flask import Flask
            from sqlalchemy.pool import NullPool
            from anetbbs.models import db, ScheduledEvent
            from anetbbs.events import runner
            from anetbbs.events.handlers import REGISTRY
            from anetbbs.features.drain import DrainController, StaleGeneration
            root = tempfile.TemporaryDirectory(prefix='gks-real-tpool-drain-')
            app = Flask('synthetic-real-tpool')
            app.config.update(TESTING=True, SQLALCHEMY_DATABASE_URI='sqlite:///' + str(Path(root.name)/'db.sqlite3'), SQLALCHEMY_ENGINE_OPTIONS={'poolclass':NullPool}, SQLALCHEMY_TRACK_MODIFICATIONS=False)
            db.init_app(app)
            c = DrainController('eventlet-scheduler-test')
            app.extensions['gks_drain'] = c
            with app.app_context():
                db.create_all()
                db.session.execute(db.text('CREATE TABLE completion_markers(value TEXT)'))
                ev=ScheduledEvent(name='synthetic', handler_key='cooperative', params_json='{}',schedule_json='{"kind":"interval","minutes":60}', is_enabled=True)
                db.session.add(ev);db.session.commit();eid=ev.id
            entered,release=original('threading').Event(),original('threading').Event()
            def handler(app,params):
                entered.set(); assert release.wait(3)
                db.session.execute(db.text("INSERT INTO completion_markers VALUES ('after-real-timeout')"));db.session.commit()
                return True,'finished'
            handler._gks_drain_cooperative_test_handler=True
            def caller():
                with app.app_context():return runner.fire(app,eid)
            with patch.dict(REGISTRY, {'cooperative':handler}),patch.object(runner,'_HANDLER_TIMEOUT_SEC',.03):
                runner.start_event_scheduler(app,initial_delay=60)
                job=eventlet.spawn(caller)
                deadline=time.monotonic()+2
                while not entered.is_set() and time.monotonic()<deadline:eventlet.sleep(.005)
                assert entered.is_set()
                ok,out=job.wait();assert not ok and 'timed out' in out
                first=c.begin()
                eventlet.sleep(.05)
                packet=c.timeout_receipt(first)
                assert packet['status']=='DRAIN_TIMEOUT' and packet['active_counts']=={'scheduler.handler':1},packet
                c.resume(first)
                try:c.poll(first)
                except StaleGeneration:pass
                else:raise AssertionError('old generation accepted')
                second=c.begin()
                eventlet.sleep(.03)
                assert c.timeout_receipt(second)['active_counts']=={'scheduler.handler':1}
                release.set()
                deadline=time.monotonic()+2
                while c.poll(second)['status']!='DRAINED' and time.monotonic()<deadline:eventlet.sleep(.005)
                assert c.poll(second)['status']=='DRAINED',c.poll(second)
                assert runner.stop_event_scheduler(app,wait=True,timeout=1)
            with app.app_context():
                assert db.session.execute(db.text('SELECT COUNT(*) FROM completion_markers')).scalar()==1
                db.session.remove();db.engine.dispose()
            eventlet.tpool.killall()
            root.cleanup()
            print(json.dumps({'real_eventlet_tpool':True,'timeout_kept_worker':True,'generation_invalidated_on_resume':True,'late_commit_completed':True,'active_total':c.poll(second)['active_total']}))
        """)
        completed = subprocess.run([sys.executable, '-W', 'ignore', '-c', code],
                                   cwd=str(Path(__file__).resolve().parents[1]),
                                   capture_output=True, text=True, timeout=15)
        self.assertEqual(completed.returncode, 0, completed.stderr[-5000:])
        result = json.loads(completed.stdout.strip().splitlines()[-1])
        self.assertTrue(result['real_eventlet_tpool'])
        self.assertTrue(result['late_commit_completed'])
        self.assertEqual(result['active_total'], 0)


if __name__ == '__main__':
    unittest.main()
