"""Generation, accepted-work, timeout and private-receipt invariants."""
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from anetbbs.features.drain import (DrainController, DrainRejected,
                                    StaleGeneration, current_lease, validate_receipt)


class DrainCoreTests(unittest.TestCase):
    def controller(self, **kwargs):
        c = DrainController('test', **kwargs)
        c.register_gate('admission', on_drain=lambda: c.close_gate('admission', c.generation))
        return c

    def identity(self, c, generation):
        return dict(process_instance=c.process_instance, generation=generation,
                    pid=c.pid, pid_start_ticks=c.pid_start_ticks)

    def test_idle_active_and_missing_participant_are_not_drained(self):
        c = DrainController('test')
        self.assertEqual(c.poll()['status'], 'ACTIVE')
        g = c.begin()
        self.assertEqual(c.wait(0, g)['status'], 'DRAIN_TIMEOUT')
        self.assertFalse(validate_receipt(c.snapshot(), **self.identity(c, g)))

    def test_gate_and_work_both_required(self):
        c = DrainController('test')
        c.register_gate('listener')
        lease = c.acquire('smtp.persist')
        g = c.begin()
        lease.release()
        self.assertEqual(c.wait(0, g)['status'], 'DRAIN_TIMEOUT')
        c.close_gate('listener', g)
        self.assertTrue(validate_receipt(c.poll(g), **self.identity(c, g)))

    def test_pending_work_survives_timeout(self):
        c = self.controller()
        lease = c.acquire('http')
        g = c.begin()
        self.assertEqual(c.wait(0, g)['active_total'], 1)
        self.assertEqual(c.poll(g)['status'], 'DRAIN_TIMEOUT')
        self.assertTrue(c.poll(g)['deadline_exceeded'])
        self.assertTrue(c.is_draining)
        with self.assertRaises(DrainRejected):
            c.acquire('new.smtp')
        lease.release()
        self.assertEqual(c.poll(g)['status'], 'DRAINED')
        self.assertTrue(c.poll(g)['deadline_exceeded'])

    def test_admitted_work_can_delegate_after_admission_closes(self):
        c = self.controller()
        parent = c.acquire('socket.event')
        g = c.begin()
        child = parent.fork('background')
        parent.release()
        self.assertEqual(c.poll(g)['active_counts'], {'background': 1})
        child.release()
        self.assertEqual(c.poll(g)['status'], 'DRAINED')
        with self.assertRaises(DrainRejected):
            parent.fork('late')

    def test_release_exactly_once_on_error(self):
        c = self.controller()
        with self.assertRaisesRegex(ValueError, 'fixture'):
            with c.work('http') as lease:
                self.assertIs(current_lease(), lease)
                raise ValueError('fixture')
        lease.release()
        self.assertIsNone(current_lease())
        self.assertEqual(c.snapshot()['completed_counts'], {'http': 1})
        self.assertEqual(c.snapshot()['active_total'], 0)

    def test_context_activation_does_not_release(self):
        c = self.controller()
        lease = c.acquire('http')
        with lease.activate():
            self.assertIs(c.current_lease(), lease)
        self.assertEqual(c.snapshot()['active_total'], 1)
        lease.release()

    def test_resume_invalidates_old_generation_without_forgetting_work(self):
        c = self.controller()
        old = c.acquire('smtp.persist')
        g1 = c.begin()
        self.assertEqual(c.wait(0, g1)['status'], 'DRAIN_TIMEOUT')
        c.resume(g1)
        with self.assertRaises(StaleGeneration):
            c.poll(g1)
        fresh = c.acquire('http')
        g2 = c.begin()
        self.assertNotEqual(g1, g2)
        old.release()
        self.assertEqual(c.poll(g2)['active_counts'], {'http': 1})
        fresh.release()
        self.assertTrue(validate_receipt(c.poll(g2), **self.identity(c, g2)))

    def test_stale_async_gate_completion_cannot_close_new_generation(self):
        c = DrainController('test')
        c.register_gate('listener')
        g1 = c.begin()
        c.close_gate('listener', g1)
        old_packet = c.poll(g1)
        c.resume(g1)
        g2 = c.begin()
        with self.assertRaises(StaleGeneration):
            c.close_gate('listener', g1)
        self.assertFalse(c.poll(g2)['gates']['listener'])
        self.assertFalse(validate_receipt(old_packet, **self.identity(c, g2)))

    def test_repeated_begin_idempotent_but_other_request_rejected(self):
        c = self.controller()
        g = c.begin('request-0001')
        self.assertEqual(c.begin(g), g)
        with self.assertRaises(StaleGeneration):
            c.begin('request-0002')

    def test_blocker_and_callback_failure_prevent_false_success(self):
        c = self.controller()
        c.register_gate('uncertain', on_drain=lambda: 1 / 0)
        g = c.begin()
        self.assertIn('gate_error:uncertain', c.poll(g)['blockers'])
        c.close_gate('uncertain', g)
        self.assertEqual(c.wait(0, g)['status'], 'DRAIN_TIMEOUT')

    def test_unknown_participant_cannot_appear_after_begin(self):
        c = self.controller()
        c.begin()
        with self.assertRaises(DrainRejected):
            c.register_gate('late')

    def test_receipt_is_bound_to_instance_pid_ticks_and_generation(self):
        c = self.controller()
        g = c.begin()
        packet = c.poll(g)
        expected = self.identity(c, g)
        self.assertTrue(validate_receipt(packet, **expected))
        for field in ('process_instance', 'generation', 'pid', 'pid_start_ticks'):
            bad = dict(expected)
            bad[field] = 'other'
            self.assertFalse(validate_receipt(packet, **bad), field)
        for field, value in [('active_total', False), ('active_total', -1),
                             ('active_counts', {'http': 1}), ('blockers', ['uncertain']),
                             ('gates', {}), ('admission_closed', False)]:
            bad = dict(packet, **{field: value})
            self.assertFalse(validate_receipt(bad, **expected), field)

    def test_private_atomic_receipt_overwrites_old_instance(self):
        with tempfile.TemporaryDirectory(prefix='gks-drain-core-') as folder:
            root = Path(folder)
            root.chmod(0o700)
            p = root / 'web.json'
            c1 = self.controller(receipt_path=p)
            g1 = c1.begin()
            old = json.loads(p.read_text())
            self.assertEqual(old['status'], 'DRAINED')
            c2 = self.controller(receipt_path=p)
            now = json.loads(p.read_text())
            self.assertEqual(now['status'], 'ACTIVE')
            self.assertFalse(validate_receipt(old, **self.identity(c2, g1)))
            if os.name == 'posix':
                self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertEqual(list(root.glob('*.tmp')), [])

    def test_receipt_write_failure_blocks_drain(self):
        with tempfile.TemporaryDirectory(prefix='gks-drain-error-') as folder:
            root = Path(folder)
            root.chmod(0o700)
            with patch('os.replace', side_effect=OSError('synthetic filesystem error')):
                c = self.controller(receipt_path=root / 'web.json')
                g = c.begin()
                self.assertEqual(c.wait(0, g)['status'], 'DRAIN_TIMEOUT')
                self.assertIn('receipt_write_failed', c.snapshot()['blockers'])

    def test_foreign_process_cannot_use_an_inherited_controller(self):
        c = self.controller()
        with patch('os.getpid', return_value=c.pid + 1):
            with self.assertRaises(DrainRejected):
                c.acquire('untracked.child')
            with self.assertRaises(DrainRejected):
                c.snapshot()

    def test_accept_drain_race_does_not_lose_work(self):
        c = self.controller()
        entered = threading.Event()
        release = threading.Event()
        def worker():
            with c.work('native.persist'):
                entered.set()
                release.wait(2)
        t = threading.Thread(target=worker)
        t.start()
        self.assertTrue(entered.wait(2))
        g = c.begin()
        self.assertEqual(c.poll(g)['active_total'], 1)
        release.set()
        t.join(2)
        self.assertFalse(t.is_alive())
        self.assertEqual(c.poll(g)['status'], 'DRAINED')


if __name__ == '__main__':
    unittest.main()
