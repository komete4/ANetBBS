"""Track accepted executor jobs independently from idle reusable workers."""
from concurrent.futures import ThreadPoolExecutor
import asyncio
from types import SimpleNamespace
import threading

import pytest

from anetbbs.features.drain import DrainController, DrainRejected
from anetbbs.features import web_drain


@pytest.fixture
def tracked(monkeypatch):
    controller = DrainController('executor-regression')
    controller.register_gate('fixture', on_drain=lambda: controller.close_gate('fixture'))
    monkeypatch.setattr(web_drain, '_integration', SimpleNamespace(controller=controller))
    monkeypatch.setattr(threading.Thread, 'start', web_drain._tracked_thread_start)
    web_drain._install_delegation_tracking()
    try:
        yield controller
    finally:
        web_drain._reset_delegation_tracking()


def test_completed_job_does_not_keep_idle_executor_worker_as_accepted_work(tracked):
    parent = tracked.acquire('http.request')
    with ThreadPoolExecutor(max_workers=1) as pool:
        with parent.activate():
            assert pool.submit(lambda: 'completed scan').result(timeout=2) == 'completed scan'
        parent.release()
        # The pool deliberately stays alive, as the real NAS cache does.
        assert any(thread.is_alive() for thread in pool._threads)
        assert tracked.snapshot()['active_total'] == 0
        tracked.begin()
        assert tracked.poll()['status'] == 'DRAINED'
        assert tracked.snapshot()['active_total'] == 0


def test_running_and_queued_jobs_remain_owned_but_confirmed_cancel_releases_queue(tracked):
    started, release = threading.Event(), threading.Event()
    parent = tracked.acquire('http.request')

    def held():
        started.set()
        assert release.wait(timeout=3)
        return 'finished'

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with parent.activate():
                running = pool.submit(held)
                assert started.wait(timeout=2)
                queued = pool.submit(lambda: 'must not run')
            parent.release()
            assert tracked.snapshot()['active_counts'] == {'native.executor': 2}
            tracked.begin()
            assert tracked.poll()['status'] == 'DRAINING'
            assert running.cancel() is False
            assert queued.cancel() is True
            assert tracked.snapshot()['active_counts'] == {'native.executor': 1}
            release.set()
            assert running.result(timeout=2) == 'finished'
            assert tracked.poll()['status'] == 'DRAINED'
        finally:
            release.set()


def test_job_exception_releases_its_lease(tracked):
    parent = tracked.acquire('http.request')

    def failure():
        raise ValueError('synthetic job failure')

    with ThreadPoolExecutor(max_workers=1) as pool:
        with parent.activate():
            result = pool.submit(failure)
        parent.release()
        with pytest.raises(ValueError, match='synthetic job failure'):
            result.result(timeout=2)
        tracked.begin()
        assert tracked.poll()['status'] == 'DRAINED'


def test_pool_survives_maintenance_resume_and_tracks_its_next_job(tracked):
    with ThreadPoolExecutor(max_workers=1) as pool:
        for iteration in range(2):
            parent = tracked.acquire('http.request')
            with parent.activate():
                assert pool.submit(lambda value: value, iteration).result(timeout=2) == iteration
            parent.release()
            tracked.begin()
            assert tracked.poll()['status'] == 'DRAINED'
            assert any(thread.is_alive() for thread in pool._threads)
            tracked.resume()


def test_job_keeps_native_child_owned_after_the_job_and_request_return(tracked):
    release = threading.Event()
    child = threading.Thread(target=lambda: release.wait(timeout=3))
    parent = tracked.acquire('http.request')
    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with parent.activate():
                pool.submit(child.start).result(timeout=2)
            parent.release()
            tracked.begin()
            assert tracked.snapshot()['active_counts'] == {'native.application': 1}
            assert tracked.poll()['status'] == 'DRAINING'
            release.set()
            child.join(timeout=2)
            assert not child.is_alive()
            assert tracked.poll()['status'] == 'DRAINED'
        finally:
            release.set()
            if child.ident is not None:
                child.join(timeout=2)


def test_application_submission_without_parent_respects_closed_admission(tracked):
    # This is an actual application callable, not a module-name test bypass.
    with ThreadPoolExecutor(max_workers=1) as pool:
        tracked.begin()
        with pytest.raises(DrainRejected):
            pool.submit(web_drain._mutex)
        assert not pool._threads
        assert tracked.poll()['status'] == 'DRAINED'


def test_accepted_parent_can_submit_a_finishing_child_after_drain_starts(tracked):
    parent = tracked.acquire('http.request')
    with ThreadPoolExecutor(max_workers=1) as pool:
        tracked.begin()
        with parent.activate():
            assert pool.submit(lambda: 'accepted child').result(timeout=2) == 'accepted child'
        parent.release()
        assert tracked.poll()['status'] == 'DRAINED'


def test_ambiguous_submission_failure_does_not_certify_completion(tracked):
    parent = tracked.acquire('http.request')
    pool = ThreadPoolExecutor(max_workers=1)
    pool.shutdown()
    with parent.activate():
        with pytest.raises(RuntimeError, match='cannot schedule new futures'):
            pool.submit(lambda: 'never certifiable')
    parent.release()
    tracked.begin()
    assert tracked.poll()['status'] == 'DRAINING'
    assert tracked.snapshot()['active_counts'] == {'native.executor': 1}


def test_asyncio_application_job_without_parent_cannot_bypass_closed_admission(tracked):
    async def exercise():
        with ThreadPoolExecutor(max_workers=1) as pool:
            tracked.begin()
            with pytest.raises(DrainRejected):
                asyncio.get_running_loop().run_in_executor(pool, web_drain._mutex)
            assert not pool._threads
            assert tracked.poll()['status'] == 'DRAINED'
    asyncio.run(exercise())


def test_asyncio_cancel_distinguishes_queued_job_from_live_worker(tracked):
    started, release = threading.Event(), threading.Event()

    def held():
        started.set()
        assert release.wait(timeout=3)

    async def exercise():
        parent = tracked.acquire('http.request')
        loop = asyncio.get_running_loop()
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                with parent.activate():
                    running = loop.run_in_executor(pool, held)
                    assert started.wait(timeout=2)
                    queued = loop.run_in_executor(pool, lambda: 'never runs')
                parent.release()
                assert tracked.snapshot()['active_counts'] == {'native.executor': 2}
                queued.cancel()
                for _ in range(100):
                    await asyncio.sleep(.01)
                    if tracked.snapshot()['active_total'] == 1:
                        break
                assert tracked.snapshot()['active_counts'] == {'native.executor': 1}
                tracked.begin()
                running.cancel()
                await asyncio.sleep(.01)
                assert tracked.poll()['status'] == 'DRAINING'
                assert tracked.snapshot()['active_counts'] == {'native.executor': 1}
                release.set()
                for _ in range(100):
                    await asyncio.sleep(.01)
                    if tracked.snapshot()['active_total'] == 0:
                        break
                assert tracked.poll()['status'] == 'DRAINED'
            finally:
                release.set()
    asyncio.run(exercise())


def test_tpool_application_job_without_parent_respects_closed_admission(tracked):
    tracked.begin()
    with pytest.raises(DrainRejected):
        web_drain._tracked_tpool_execute(web_drain._mutex)
    assert tracked.poll()['status'] == 'DRAINED'
