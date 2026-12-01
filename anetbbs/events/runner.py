"""Scheduler thread for ``ScheduledEvent`` rows.

Every minute (clamped — see ``_TICK_SEC``), the loop:

1. Loads all enabled events.
2. Computes ``next_run_at`` for each from ``schedule_json`` + ``last_run_at``.
3. Fires the ones whose next-run time is now-or-earlier.
4. Records ``last_run_at`` / ``last_status`` / ``last_duration_ms`` /
   ``last_output`` back on the row.

The handler runs off the scheduler thread's own critical path (see
``_run_handler_with_timeout`` below) with a generous but hard ceiling.
This used to be undefended -- "handlers are sysop-owned code; a runaway
is a sysop bug, not a security threat" -- but a real live report showed
the actual consequence is much worse than that framing suggests: ONE
handler that hangs (a `shell` command waiting on input, a network call
with no effective timeout, anything) freezes the scheduler thread
FOREVER, silently, taking down every OTHER scheduled event with it --
including the harmless stock defaults, which have nothing to do with
whatever the sysop wrote. Confirmed live: a real install's scheduler
produced literally zero log output for 4 days straight after startup,
having gone silent on what must have been one of its very first ticks.

We re-load the row fresh each tick so admin edits land within one
minute. Disabled or deleted rows simply stop firing on the next sweep.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Optional


def _drain_controller(app):
    # No controller means the historical scheduler path remains available.
    return getattr(app, 'extensions', {}).get('gks_drain')


def _scheduler_state(app):
    return getattr(app, 'extensions', {}).get('gks_event_scheduler')

logger = logging.getLogger(__name__)

try:
    import eventlet
    import eventlet.tpool  # type: ignore
    _EVENTLET_AVAILABLE = True
except ImportError:
    eventlet = None  # type: ignore
    _EVENTLET_AVAILABLE = False

# Generous ceiling -- real handlers stay well under this (security_check's
# apt+pip scans cap at 90s combined; shell's own default is 60s; tw2_maint
# spawns a real subprocess but isn't expected to run for minutes) -- but
# bounded, so a genuinely hung handler can no longer freeze the scheduler
# thread forever. The hung handler's own underlying call may keep running
# in the background past this point (there's no safe way to force-kill a
# stuck native thread from here) -- the goal is only to stop it from
# blocking every OTHER scheduled event, not to guarantee it actually stops.
_HANDLER_TIMEOUT_SEC = 300


def _call_with_app_context(app, handler, params, lease=None, state=None, marker=None):
    """The lease belongs to the REAL call, not its timed-out awaiter.

    In particular eventlet.tpool and a native thread can keep executing after
    the caller's timeout. Release only after the handler AND its Flask context
    teardown have completed; a later commit can therefore never be untracked.
    """
    try:
        if lease is None:
            with app.app_context():
                return handler(app, params)
        with lease.activate():
            with app.app_context():
                return handler(app, params)
    finally:
        try:
            if state is not None:
                state.handler_finished(marker)
        finally:
            if lease is not None:
                lease.release()


def _run_handler_with_timeout(app, handler, params, *, parent_lease=None):
    """Bound the caller while retaining the actual handler until it returns."""
    state = _scheduler_state(app)
    lease = parent_lease.fork('scheduler.handler') if parent_lease is not None else None
    marker = object() if state is not None else None
    if state is not None:
        state.handler_started(marker)
    if _EVENTLET_AVAILABLE:
        try:
            with eventlet.Timeout(_HANDLER_TIMEOUT_SEC):
                return eventlet.tpool.execute(
                    _call_with_app_context, app, handler, params,
                    lease, state, marker)
        except eventlet.Timeout:
            # Neither release nor cancel the worker: tpool's native call may
            # still persist data. Its own finally is the sole completion owner.
            return False, (f'handler timed out after {_HANDLER_TIMEOUT_SEC}s '
                           '-- abandoned so other scheduled events could '
                           'still run; the timed-out call may still be '
                           'running in the background')
    result: dict = {}
    def _target():
        result['value'] = _call_with_app_context(
            app, handler, params, lease, state, marker)
    t = threading.Thread(target=_target, daemon=True)
    try:
        t.start()
    except BaseException:
        # Thread.start failure is definitive: no call was launched.
        try:
            if state is not None:
                state.handler_finished(marker)
        finally:
            if lease is not None:
                lease.release()
        raise
    t.join(timeout=_HANDLER_TIMEOUT_SEC)
    if t.is_alive():
        return False, f'handler timed out after {_HANDLER_TIMEOUT_SEC}s'
    return result.get('value', (False, 'handler thread exited with no result'))

# How often the scheduler wakes to check for due events. One minute is
# the coarsest cadence we expose to sysops (no sub-minute scheduling),
# so polling more often is wasted CPU. One minute also limits the
# "edit lag" — disable a misbehaving event and it stops within 60s.
_TICK_SEC = 60


# ── Schedule math ────────────────────────────────────────────────────────
def _parse_hhmm(s: str) -> tuple[int, int]:
    """Parse "HH:MM", falling back to 03:00 for anything unparseable OR
    out of range. The out-of-range guard matters more than it looks --
    'daily'/'weekly' schedules are the only two kinds whose time field
    was never range-validated at save time (events_admin.py validates
    hourly/weekly-day/interval strictly but took daily/weekly's `time`
    as a raw string). A stray out-of-range hour (e.g. from an old row,
    a direct DB edit, or a client that bypasses the <input type=time>
    widget) reaches datetime.replace(hour=..)  uncaught, and that
    propagates out of is_due()/compute_next_run() with nothing in
    _tick()'s per-row loop to catch it -- aborting the ENTIRE sweep for
    that tick and silently starving every other scheduled event ordered
    after the bad one, forever, with only a single generic "event
    scheduler crashed" log line to go on."""
    try:
        h, m = s.split(':')
        h, m = int(h), int(m)
        if not (0 <= h < 24 and 0 <= m < 60):
            return 3, 0
        return h, m
    except (ValueError, AttributeError):
        return 3, 0


def _latest_at_or_before(seed: datetime, now: datetime,
                         period: timedelta) -> datetime:
    """Walk ``seed`` by ``period`` until it lands at-or-before ``now``
    (the most recent occurrence). Handles seeds in the future or
    multiple-periods-in-the-past."""
    while seed > now:
        seed -= period
    while seed + period <= now:
        seed += period
    return seed


def compute_next_run(schedule: dict, last_run_at: Optional[datetime],
                     *, now: Optional[datetime] = None) -> datetime:
    """Return the UTC datetime of the next firing for ``schedule``.

    Algorithm: compute ``latest`` = most recent scheduled occurrence
    at-or-before ``now``. If we haven't run since ``latest``, the next
    run is ``latest`` (right now, so :func:`is_due` flips True). If we
    have, the next run is ``latest + period``.

    Fresh events (``last_run_at`` is ``None``) intentionally skip the
    "catch up the past target" path — newly-added events shouldn't
    backfill, they should wait for their next future occurrence.

    Unknown / unparseable schedules fire immediately so the failure is
    visible in the admin UI instead of vanishing.
    """
    now = now or datetime.utcnow()
    kind = (schedule or {}).get('kind', 'daily')

    if kind == 'daily':
        h, m = _parse_hhmm(schedule.get('time', '03:00'))
        seed = now.replace(hour=h, minute=m, second=0, microsecond=0)
        period = timedelta(days=1)
    elif kind == 'hourly':
        m = int(schedule.get('minute', 0)) % 60
        seed = now.replace(minute=m, second=0, microsecond=0)
        period = timedelta(hours=1)
    elif kind == 'weekly':
        # day: 0=Monday..6=Sunday (matches Python's weekday())
        day = int(schedule.get('day', 6)) % 7
        h, m = _parse_hhmm(schedule.get('time', '04:00'))
        days_ahead = (day - now.weekday()) % 7
        seed = (now + timedelta(days=days_ahead)).replace(
            hour=h, minute=m, second=0, microsecond=0)
        period = timedelta(days=7)
    elif kind == 'interval':
        mins = max(1, int(schedule.get('minutes', 60)))
        if last_run_at is None:
            return now  # first run = ASAP after enable
        return last_run_at + timedelta(minutes=mins)
    else:
        return now  # unknown — fire so the failure is loud

    latest = _latest_at_or_before(seed, now, period)
    if last_run_at is None:
        # Never run: next FUTURE occurrence. Don't backfill on add.
        return latest if latest > now else latest + period
    if last_run_at >= latest:
        return latest + period
    return latest


def is_due(schedule: dict, last_run_at: Optional[datetime],
           *, now: Optional[datetime] = None) -> bool:
    now = now or datetime.utcnow()
    return compute_next_run(schedule, last_run_at, now=now) <= now


# ── Firing ───────────────────────────────────────────────────────────────
def fire(app, event_id: int) -> tuple[bool, str]:
    """Admit an event before reading its row, including the manual Run now path."""
    controller = _drain_controller(app)
    if controller is None:
        return _fire_admitted(app, event_id)
    from ..features.drain import DrainRejected
    try:
        lease = controller.acquire('scheduler.fire')
    except DrainRejected:
        return False, 'event scheduler is draining'
    try:
        with lease.activate():
            return _fire_admitted(app, event_id, lease=lease)
    finally:
        lease.release()


# These bundled calls return only after their synchronous DB/file operations
# and waited children. shell and TW2's externally sourced JS are deliberately
# excluded: their call returning cannot certify a detached descendant's end.
_DRAIN_SYNCHRONOUS_HANDLERS = frozenset({
    'noop', 'db_vacuum', 'log_rotate', 'security_check',
    'cleanup_stale_sessions', 'cleanup_stale_game_sessions',
    'cleanup_stale_registry_entries', 'cleanup_stale_presence_events',
    'cleanup_stale_hatch_queue', 'export_jam_message_bases',
    'hub_generate_nodelist', 'sync_wall_inbound', 'sync_lastcallers_inbound',
    'sync_scores_inbound', 'sync_fsxnet_inbound',
})


def _handler_drain_contract(app, key, handler):
    from . import handlers
    if (key in _DRAIN_SYNCHRONOUS_HANDLERS and
            getattr(handlers, key, None) is handler):
        return True
    # Test-only cooperative fixtures exercise the real accounting without
    # executing a sysop shell/game. No environment switch bypasses production.
    return bool(app.testing and
                getattr(handler, '_gks_drain_cooperative_test_handler', False))


def _fire_admitted(app, event_id: int, *, lease=None) -> tuple[bool, str]:
    from ..models import db, ScheduledEvent
    from .handlers import REGISTRY

    ev = ScheduledEvent.query.get(event_id)
    if ev is None:
        return False, f'no event {event_id}'
    handler = REGISTRY.get(ev.handler_key)
    controller = _drain_controller(app)
    if (controller is not None and handler is not None and
            not _handler_drain_contract(app, ev.handler_key, handler)):
        # Do not prevent the historical handler call, but never certify its
        # detached work by guessing that return/timeout means it has ended.
        controller.add_blocker('scheduler.untracked_handler')
    if handler is None:
        ok, out = False, f'unknown handler {ev.handler_key!r}'
    else:
        try:
            params = json.loads(ev.params_json or '{}')
            if not isinstance(params, dict):
                params = {}
        except json.JSONDecodeError as exc:
            ok, out = False, f'bad params_json: {exc}'
            handler = None
        if handler is not None:
            t0 = time.monotonic()
            try:
                ok, out = _run_handler_with_timeout(app, handler, params, parent_lease=lease)
            except Exception as exc:  # noqa: BLE001
                logger.exception('event %s handler crashed', ev.handler_key)
                ok, out = False, f'handler crashed: {exc!r}'
            dur_ms = int((time.monotonic() - t0) * 1000)
            ev.last_duration_ms = dur_ms
    ev.last_run_at = datetime.utcnow()
    ev.last_status = 'ok' if ok else 'fail'
    ev.last_output = (out or '')[:4096]
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
    return ok, ev.last_output or ''


def _tick(app) -> None:
    """One sweep. Loads enabled events, runs each due one."""
    from ..models import ScheduledEvent

    rows = (ScheduledEvent.query
            .filter(ScheduledEvent.is_enabled.is_(True))
            .all())
    for ev in rows:
        controller = _drain_controller(app)
        state = _scheduler_state(app)
        if ((controller is not None and controller.is_draining) or
                (state is not None and state.stop_requested)):
            break
        try:
            schedule = json.loads(ev.schedule_json or '{}')
        except json.JSONDecodeError:
            schedule = {}
        try:
            due = is_due(schedule, ev.last_run_at)
        except Exception:
            # One row's bad schedule must never take the whole sweep
            # down with it -- previously an uncaught exception here
            # (e.g. datetime.replace() rejecting an out-of-range hour)
            # propagated straight out of the `for` loop, skipping every
            # other event for the rest of this tick (and every tick
            # after, since the same row fails the same way every time).
            logger.exception('events: %s has an unevaluable schedule '
                             '(%r) -- skipping it, other events unaffected',
                             ev.name, ev.schedule_json)
            continue
        if due:
            logger.info('events: firing %s (%s)', ev.name, ev.handler_key)
            ok, _ = fire(app, ev.id)
            if not ok:
                logger.warning('events: %s failed', ev.name)


# ── Public API ────────────────────────────────────────────────────────────
_started = False
_scheduler_thread = None
_lock = threading.Lock()


class _SchedulerState:
    """One loop per app; stop requests never erase in-flight handler records."""
    def __init__(self, app, tick_sec, initial_delay):
        self.app, self.tick_sec, self.initial_delay = app, tick_sec, initial_delay
        self.controller = _drain_controller(app)
        # Short, non-yielding critical sections also used by native tpool calls.
        if _EVENTLET_AVAILABLE:
            from eventlet.patcher import original
            self._state_lock = original('threading').Lock()
        else:
            self._state_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._loop_done = True
        self._run_id = 0
        self._restart_requested = False
        self._closing_generation = None
        self._workers = set()
        if self.controller is not None:
            self.controller.register_gate('scheduler', on_drain=self.request_stop,
                                          on_resume=self.resume)

    @property
    def stop_requested(self):
        return self._stop.is_set()

    def handler_started(self, marker):
        with self._state_lock:
            self._workers.add(marker)

    def handler_finished(self, marker):
        with self._state_lock:
            self._workers.discard(marker)
        self._maybe_close_gate()

    def _maybe_close_gate(self):
        with self._state_lock:
            ready = self._loop_done and not self._workers and self._stop.is_set()
            generation = self._closing_generation
        if ready and generation is not None and self.controller is not None:
            from ..features.drain import DrainRejected
            try:
                self.controller.close_gate('scheduler', generation=generation)
            except DrainRejected:
                # A concurrent resume/new request invalidated this completion.
                # Never let an old loop close admission for the new generation.
                pass

    def request_stop(self):
        with self._state_lock:
            self._restart_requested = False
            self._closing_generation = (self.controller.generation
                                        if self.controller is not None and
                                        self.controller.is_draining else None)
            self._stop.set()
        self._maybe_close_gate()

    def resume(self):
        # If an accepted call is still unwinding, queue the restart instead of
        # allowing a second sweep to duplicate a row not yet committed by it.
        with self._state_lock:
            self._closing_generation = None
            if not self._loop_done:
                self._restart_requested = True
                return self._thread
        return self.start()

    def start(self):
        global _started, _scheduler_thread
        with self._state_lock:
            if not self._loop_done:
                return self._thread
            if self.controller is not None and self.controller.is_draining:
                self._stop.set()
                close = True
                lease = None
            else:
                close = False
                try:
                    lease = (self.controller.acquire('scheduler.loop')
                             if self.controller is not None else None)
                except Exception as exc:
                    from ..features.drain import DrainRejected
                    if not isinstance(exc, DrainRejected):
                        raise
                    # begin() can race the active check before acquisition.
                    # This is a closed admission, never permission to run a tick.
                    if self.controller is None or not self.controller.is_draining:
                        raise
                    self._stop.set()
                    self._closing_generation = self.controller.generation
                    return self._thread
                self._stop = threading.Event()
                self._loop_done = False
                self._restart_requested = False
                self._run_id += 1
                run_id, stop = self._run_id, self._stop
                t = threading.Thread(target=self._loop,
                                     args=(run_id, stop, lease),
                                     name='anetbbs-events', daemon=True)
                self._thread = t
        if close:
            self._maybe_close_gate()
            return self._thread
        with _lock:
            _started, _scheduler_thread = True, t
        try:
            if self.controller is not None:
                self.controller.open_gate('scheduler', generation=self.controller.generation)
            t.start()
        except BaseException:
            if lease is not None:
                lease.release()
            with self._state_lock:
                self._loop_done = True
                self._stop.set()
            with _lock:
                if _scheduler_thread is t:
                    _started = False
            self._maybe_close_gate()
            raise
        logger.info('Event scheduler started (tick=%ss)', self.tick_sec)
        return t

    def _loop(self, run_id, stop, lease):
        try:
            # Event.wait wakes promptly on drain, including during startup.
            if stop.wait(self.initial_delay):
                return
            while not stop.is_set():
                try:
                    with self.app.app_context():
                        _tick(self.app)
                except Exception:
                    logger.exception('event scheduler crashed; backing off')
                if stop.wait(self.tick_sec):
                    break
        finally:
            if lease is not None:
                lease.release()
            with self._state_lock:
                if run_id == self._run_id:
                    self._loop_done = True
                restart = self._restart_requested
            with _lock:
                global _started
                if _scheduler_thread is self._thread:
                    _started = False
            self._maybe_close_gate()
            if restart and (self.controller is None or not self.controller.is_draining):
                self.start()

    def wait_stopped(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._state_lock:
                done = self._loop_done and not self._workers
            if done:
                return True
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(.01)


def start_event_scheduler(app, tick_sec: int = _TICK_SEC, *,
                          initial_delay: float = 45) -> threading.Thread:
    """Start one app-owned sweeper; existing callers retain the 45s delay."""
    state = _scheduler_state(app)
    if state is None:
        state = _SchedulerState(app, tick_sec, initial_delay)
        app.extensions['gks_event_scheduler'] = state
    return state.start()


def stop_event_scheduler(app, *, wait=False, timeout=None) -> bool:
    """Close intake; timeout leaves real work tracked and does not kill it."""
    state = _scheduler_state(app)
    if state is None:
        return True
    state.request_stop()
    return state.wait_stopped(timeout) if wait else state.wait_stopped(0)


def ensure_default_events(app):
    """Seed the bundled events on a fresh install. Idempotent — only
    inserts rows whose handler_key isn't already present."""
    from ..models import db, ScheduledEvent
    from .handlers import DEFAULT_EVENTS

    with app.app_context():
        existing = {ev.handler_key for ev in ScheduledEvent.query.all()}
        added = 0
        for d in DEFAULT_EVENTS:
            if d['handler_key'] in existing:
                continue
            db.session.add(ScheduledEvent(**d))
            added += 1
        if added:
            try:
                db.session.commit()
                logger.info('events: seeded %s default rows', added)
            except Exception:
                db.session.rollback()
                logger.exception('events: seeding default rows failed')
