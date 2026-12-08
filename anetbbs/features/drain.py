"""Process-local admission and accepted-work accounting for controlled drains.

This module does not stop containers, migrate data, or certify an uninstrumented
process. A supervisor must bind a receipt to the live process instance and the
requested generation. Work already admitted may fork tracked children; a timeout
does not cancel, forget, or release any of that work.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
import uuid


class DrainRejected(RuntimeError):
    pass


class StaleGeneration(DrainRejected):
    pass


_current = ContextVar('gks_drain_lease', default=None)
_LABEL = re.compile(r'^[A-Za-z0-9_.:-]{1,80}$')


def _label(value):
    if not isinstance(value, str) or not _LABEL.fullmatch(value):
        raise ValueError('A short non-personal drain label is required')
    return value


def _lock():
    # Critical sections contain no waits, callbacks, sockets or greenlet yields.
    # Use a real mutex for both native scheduler workers and eventlet callers.
    patcher = sys.modules.get('eventlet.patcher')
    if patcher is not None:
        return patcher.original('_thread').allocate_lock()
    import _thread
    return _thread.allocate_lock()


def _start_ticks():
    try:
        data = Path('/proc/self/stat').read_text()
        return data[data.rfind(')') + 2:].split()[19]
    except (OSError, IndexError):
        return None


def current_lease(*, include_released=False):
    lease = _current.get()
    return lease if lease is not None and (include_released or not lease.released) else None


class Lease:
    def __init__(self, controller, identifier, kind):
        self.controller, self.identifier, self.kind = controller, identifier, kind
        self.released = False

    def release(self):
        self.controller._release(self)

    close = release

    def fork(self, kind):
        return self.controller.acquire(kind, parent=self)

    @contextmanager
    def activate(self):
        token = _current.set(self)
        try:
            yield self
        finally:
            _current.reset(token)

    def __enter__(self):
        self._context = self.activate()
        self._context.__enter__()
        return self

    def __exit__(self, *exc):
        try:
            return self._context.__exit__(*exc)
        finally:
            self.release()


class DrainController:
    def __init__(self, component, receipt_path=None):
        self.component = _label(component)
        self.process_instance = uuid.uuid4().hex
        self.pid = os.getpid()
        self.pid_start_ticks = _start_ticks()
        self.receipt_path = Path(receipt_path) if receipt_path else None
        # Optional upstream web stop latch. Reading its plain bool closes new
        # admission at the first signal without taking core locks in a handler.
        self.shutdown_owner = None
        self._mutex = _lock()
        self._phase = 'ACTIVE'
        self._generation = uuid.uuid4().hex
        self._gates = {}
        self._leases = {}
        self._admitted = {}
        self._completed = {}
        self._blockers = set()
        self._sequence = 0
        self._began = None
        self._timed_out = False
        self._receipt_error = None
        with self._mutex:
            self._save_locked()

    @property
    def is_draining(self):
        with self._mutex:
            return self._phase != 'ACTIVE'

    @property
    def generation(self):
        with self._mutex:
            return self._generation

    def current_lease(self, *, include_released=False):
        lease = current_lease(include_released=include_released)
        return lease if lease is not None and lease.controller is self else None

    def register_gate(self, name, on_drain=None, on_resume=None, initially_closed=False):
        name = _label(name)
        with self._mutex:
            if self._phase != 'ACTIVE':
                raise DrainRejected('Cannot add an unaccounted participant during drain')
            if name in self._gates:
                raise ValueError('Drain gate already registered')
            self._gates[name] = [bool(initially_closed), on_drain, on_resume, bool(initially_closed)]
            self._save_locked()

    def close_gate(self, name, generation=None):
        with self._mutex:
            self._check_generation_locked(generation)
            if self._phase == 'ACTIVE':
                raise DrainRejected('Gate closure needs an active drain generation')
            self._gates[name][0] = True
            self._save_locked()

    def open_gate(self, name, generation=None):
        with self._mutex:
            self._check_generation_locked(generation)
            if self._phase != 'ACTIVE':
                raise DrainRejected('Resume the active generation before reopening admission')
            self._gates[name][0] = False
            self._save_locked()

    def add_blocker(self, name):
        with self._mutex:
            self._blockers.add(_label(name))
            self._save_locked()

    def clear_blocker(self, name):
        with self._mutex:
            self._blockers.discard(name)
            self._save_locked()

    def acquire(self, kind, parent=None):
        kind = _label(kind)
        with self._mutex:
            if os.getpid() != self.pid:
                raise DrainRejected('An inherited controller cannot account for a different process')
            inherited = (isinstance(parent, Lease) and parent.controller is self
                         and not parent.released and self._leases.get(parent.identifier) is parent)
            signal_closed = self.shutdown_owner is not None and self.shutdown_owner.stopping
            if (self._phase != 'ACTIVE' or signal_closed) and not inherited:
                raise DrainRejected('Admission is closed')
            if parent is not None and not inherited:
                raise DrainRejected('Accepted-work parent is no longer active')
            lease = Lease(self, uuid.uuid4().hex, kind)
            self._leases[lease.identifier] = lease
            self._admitted[kind] = self._admitted.get(kind, 0) + 1
            if self._phase != 'ACTIVE':
                self._save_locked()
            return lease

    @contextmanager
    def work(self, kind, parent=None):
        lease = self.acquire(kind, parent=parent)
        try:
            with lease.activate():
                yield lease
        finally:
            lease.release()

    def _release(self, lease):
        with self._mutex:
            found = self._leases.pop(lease.identifier, None)
            if found is None:
                return
            lease.released = True
            self._completed[lease.kind] = self._completed.get(lease.kind, 0) + 1
            if self._phase != 'ACTIVE':
                self._save_locked()

    def begin(self, generation=None):
        if generation is not None:
            _label(generation)
        with self._mutex:
            if self._phase != 'ACTIVE':
                if generation is not None and generation != self._generation:
                    raise StaleGeneration('A different drain generation is already active')
                return self._generation
            self._generation = generation or uuid.uuid4().hex
            self._phase = 'DRAINING'
            self._began = time.monotonic()
            self._timed_out = False
            for gate in self._gates.values():
                gate[0] = gate[3]
            callbacks = [(name, gate[1]) for name, gate in self._gates.items() if gate[1]]
            self._save_locked()
        for name, callback in callbacks:
            try:
                callback()
            except Exception:
                self.add_blocker('gate_error:' + name)
        return self.generation

    def resume(self, expected_generation=None):
        with self._mutex:
            self._check_generation_locked(expected_generation)
            self._generation = uuid.uuid4().hex
            self._phase = 'ACTIVE'
            self._began = None
            self._timed_out = False
            # Existing leases stay registered, even after a timed-out drain.
            callbacks = [(name, gate[2]) for name, gate in self._gates.items() if gate[2]]
            for gate in self._gates.values():
                gate[0] = gate[3]
            self._save_locked()
            if self._receipt_error:
                self._phase = 'DRAINING'
                raise DrainRejected('Receipt publication failed; admission remains closed')
        for name, callback in callbacks:
            try:
                callback()
            except Exception:
                self.add_blocker('resume_error:' + name)
        return self.snapshot()

    def _check_generation_locked(self, generation):
        if generation is not None and generation != self._generation:
            raise StaleGeneration('Receipt is not for the active generation')

    def _packet_locked(self, status=None):
        if os.getpid() != self.pid:
            raise DrainRejected('An inherited controller cannot publish another process identity')
        counts = {}
        for lease in self._leases.values():
            counts[lease.kind] = counts.get(lease.kind, 0) + 1
        gates = {name: value[0] for name, value in self._gates.items()}
        drained = (self._phase == 'DRAINING' and bool(gates) and all(gates.values())
                   and not counts and not self._blockers and self._receipt_error is None)
        effective = 'ACTIVE' if self._phase == 'ACTIVE' else ('DRAINED' if drained else 'DRAINING')
        if (status == 'DRAIN_TIMEOUT' or self._timed_out) and not drained and self._phase != 'ACTIVE':
            effective = 'DRAIN_TIMEOUT'
        return {'schema': 'gks-process-drain-v1', 'component': self.component,
                'process_instance': self.process_instance, 'pid': self.pid,
                'pid_start_ticks': self.pid_start_ticks, 'generation': self._generation,
                'sequence': self._sequence, 'status': effective,
                'admission_closed': self._phase != 'ACTIVE', 'gates': gates,
                'active_counts': counts, 'active_total': sum(counts.values()),
                'admitted_counts': dict(self._admitted), 'completed_counts': dict(self._completed),
                'blockers': sorted(self._blockers), 'receipt_error': self._receipt_error,
                'deadline_exceeded': self._timed_out,
                'elapsed_seconds': max(0, time.monotonic() - self._began) if self._began else 0}

    def _save_locked(self, status=None):
        self._sequence += 1
        packet = self._packet_locked(status)
        if self.receipt_path is None:
            return packet
        tmp = None
        try:
            target = Path(os.path.abspath(self.receipt_path))
            if not target.is_absolute() or Path(os.path.realpath(target)) != target:
                raise OSError('Receipt path must be canonical')
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if os.name == 'posix':
                parent = target.parent.stat()
                if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
                    raise OSError('Receipt directory must be private')
            if target.exists() or target.is_symlink():
                info = target.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise OSError('Receipt must be an ordinary owner-only file')
                if os.name == 'posix' and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
                    raise OSError('Receipt must be private')
            tmp = target.parent / ('.drain-' + uuid.uuid4().hex + '.tmp')
            fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                json.dump(packet, stream, sort_keys=True, separators=(',', ':'))
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, target)
            tmp = None
            if os.name == 'posix':
                fd = os.open(target.parent, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0))
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        except OSError as error:
            self._receipt_error = type(error).__name__
            self._blockers.add('receipt_write_failed')
            packet = self._packet_locked(status)
        finally:
            if tmp is not None:
                try:
                    tmp.unlink()
                except OSError:
                    pass
        return packet

    def snapshot(self):
        with self._mutex:
            return self._packet_locked()

    def poll(self, generation=None):
        with self._mutex:
            self._check_generation_locked(generation)
            return self._save_locked()

    def timeout_receipt(self, generation=None):
        with self._mutex:
            self._check_generation_locked(generation)
            self._timed_out = True
            return self._save_locked('DRAIN_TIMEOUT')

    def wait(self, timeout, generation=None, poll_interval=0.02):
        generation = generation or self.generation
        deadline = time.monotonic() + max(0, timeout)
        while True:
            packet = self.poll(generation)
            if packet['status'] == 'DRAINED':
                return packet
            if time.monotonic() >= deadline:
                return self.timeout_receipt(generation)
            time.sleep(poll_interval)


def validate_receipt(packet, *, process_instance, generation, pid, pid_start_ticks=None):
    """Require the live process identity and exact active generation, not mtime."""
    return (packet.get('schema') == 'gks-process-drain-v1'
            and packet.get('process_instance') == process_instance
            and packet.get('generation') == generation and packet.get('pid') == pid
            and packet.get('pid_start_ticks') == pid_start_ticks
            and packet.get('status') == 'DRAINED' and packet.get('admission_closed') is True
            and isinstance(packet.get('gates'), dict) and bool(packet['gates'])
            and all(value is True for value in packet['gates'].values())
            and type(packet.get('active_total')) is int and packet['active_total'] == 0
            and isinstance(packet.get('active_counts'), dict)
            and all(type(value) is int and value == 0 for value in packet['active_counts'].values())
            and packet.get('blockers') == [] and packet.get('receipt_error') is None)
