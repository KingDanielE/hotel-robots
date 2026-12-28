"""Single-process SQLite checkpoints, with an atomic PMS inbox/outbox boundary.

Only allowlisted records are decoded. No pickle or executable database content.
The process lease prevents two operators from dispatching the same saved fleet.
"""
import dataclasses
import enum
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from app.domain import constants
from app.domain.jobs import Job, JobEvent
from app.domain.robots import Robot, validate_battery
from app.domain.constants import DELIVERY_CHARGE_INTERVAL_US
from app.domain.lifts import LiftReservation, LiftWaitRequest
from app.domain.recovery import CancellationRecovery
from app.domain.handoffs import Handoff
from app.robots.models import RobotRuntimeState
from app.robots.delivery import DeliveryRobotSimulator
from app.pms.poller import PendingPmsStatus
from app.agent.models import AgentTurn, AgentToolCall
from app.operations.audit import OperationEvent

TYPES = {c.__name__: c for c in (Job, JobEvent, Robot, LiftReservation, LiftWaitRequest, CancellationRecovery, Handoff,
    PendingPmsStatus, AgentTurn, AgentToolCall, OperationEvent, RobotRuntimeState)}
TYPES.update({c.__name__: c for c in vars(constants).values()
              if isinstance(c, type) and issubclass(c, enum.Enum)})
STATE_FIELDS = ('jobs', 'robots', 'handoffs', 'lift_reservations', 'lift_wait_requests',
    'cancellation_recoveries', 'next_lift_wait_sequence', 'lift_queue_revisions', 'processed_pms_request_ids',
    'next_dispatch_sequence', 'batch_receipts', 'lift_routing_holds', 'lift_health', 'lift_incidents')
PMS_FIELDS = ('cursor', 'pending_statuses', '_posted_statuses', '_highest_status_rank')


def encode(value):
    if isinstance(value, enum.Enum):
        return {'$enum': type(value).__name__, 'value': value.value}
    if dataclasses.is_dataclass(value):
        return {'$record': type(value).__name__, 'fields': {f.name: encode(getattr(value, f.name)) for f in dataclasses.fields(value)}}
    if isinstance(value, datetime):
        return {'$datetime': value.isoformat()}
    if isinstance(value, (set, tuple)):
        return {'$collection': type(value).__name__, 'items': [encode(x) for x in value]}
    if isinstance(value, list):
        return [encode(x) for x in value]
    if isinstance(value, dict):
        return {k: encode(v) for k, v in value.items()}
    return value


def decode(value):
    if isinstance(value, list):
        return [decode(x) for x in value]
    if not isinstance(value, dict):
        return value
    if '$enum' in value:
        return TYPES[value['$enum']](value['value'])
    if '$record' in value:
        return TYPES[value['$record']](**{k: decode(v) for k, v in value['fields'].items()})
    if '$datetime' in value:
        return datetime.fromisoformat(value['$datetime'])
    if '$collection' in value:
        return (set if value['$collection'] == 'set' else tuple)(decode(x) for x in value['items'])
    return {k: decode(v) for k, v in value.items()}


class CheckpointLock:
    """Checkpoint at the outer aggregate lock boundary; fail closed on disk error."""
    def __init__(self):
        self.raw = threading.RLock()
        self.local = threading.local()
        self.store = None

    def acquire(self, *args, **kwargs):
        acquired = self.raw.acquire(*args, **kwargs)
        if acquired:
            self.local.depth = getattr(self.local, 'depth', 0) + 1
        return acquired

    def release(self):
        try:
            if self.local.depth == 1 and self.store and not self.store.closed and not self.store.failed:
                self.store.save()
        finally:
            self.local.depth -= 1
            self.raw.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *_):
        self.release()


class DurableStore:
    def __init__(self, path, runtime):
        self.runtime = runtime
        self.closed = False
        self.failed = False
        path = Path(path).resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.lease = open(str(path) + '.lock', 'a+b')
        self.lease.seek(0)
        if os.name == 'nt':
            import msvcrt
            try:
                if not self.lease.read(1):
                    self.lease.write(b'0'); self.lease.flush()
                self.lease.seek(0)
                msvcrt.locking(self.lease.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                self.lease.close()
                raise RuntimeError('another operations process owns this database')
        else:
            import fcntl
            try:
                fcntl.flock(self.lease.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self.lease.close()
                raise RuntimeError('another operations process owns this database')
        self.db = None
        try:
            self._open(path)
        except Exception:
            if self.db:
                self.db.close()
            self.lease.close()
            raise

    def _open(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('CREATE TABLE IF NOT EXISTS checkpoint (id INTEGER PRIMARY KEY CHECK(id=1), version INTEGER NOT NULL, payload TEXT NOT NULL)')
        self.db.execute('CREATE TABLE IF NOT EXISTS pms_inbox (request_id TEXT PRIMARY KEY, job_id TEXT UNIQUE)')
        row = self.db.execute('SELECT version,payload FROM checkpoint WHERE id=1').fetchone()
        self.restored = bool(row)
        if row:
            if row[0] != 1:
                raise RuntimeError('unsupported state database version')
            self.restore(row[1])

    def capture(self):
        r = self.runtime
        value = {'state': {k: getattr(r.state, k) for k in STATE_FIELDS},
                 'pms': {k: getattr(r.pms_poller, k) for k in PMS_FIELDS},
                 'robots': {k: {n: v for n, v in vars(bot).items() if not callable(v) and n != 'crossing_guard'} for k, bot in r.robot_service.robots.items()},
                 'clock': r.operations.simulated_time_s,
                 'execution': {'time_mode': r.operations.time_mode, 'completion_mode': r.operations.completion_mode, 'pms_time_s': r.operations.pms_time_s},
                 'door_times': r.operations._at_door_since_s,
                 'operation_audit': r.operation_audit.events, 'agent_audit': r.agent_audit.turns}
        return json.dumps(encode(value), allow_nan=False, sort_keys=True)

    def restore(self, payload):
        value = decode(json.loads(payload))
        r = self.runtime
        for key in STATE_FIELDS:
            if key not in value['state']:
                continue  # Older checkpoints predate the lift wait queue.
            records = value['state'][key]
            # Keep references to existing aggregate records valid after rollback.
            current = getattr(r.state, key)
            if isinstance(current, dict):
                if key == 'lift_queue_revisions':
                    records = {int(k): v for k, v in records.items()}
                for record_id in list(current):
                    if record_id not in records:
                        del current[record_id]
                for record_id, record in records.items():
                    if record_id in current and dataclasses.is_dataclass(record):
                        current[record_id].__dict__.update(record.__dict__)
                    else:
                        current[record_id] = record
            elif isinstance(current, set):
                current.clear(); current.update(records)
            else:
                setattr(r.state, key, records)
        existing_sequences = [job.dispatch_sequence for job in r.state.jobs.values()
            if job.dispatch_sequence is not None]
        r.state.next_dispatch_sequence = max(r.state.next_dispatch_sequence,
            max(existing_sequences, default=0) + 1)
        for job in sorted(r.state.jobs.values(), key=lambda item: (item.created_at, item.id)):
            if job.dispatch_sequence is None:
                job.dispatch_sequence = r.state.next_dispatch_sequence
                r.state.next_dispatch_sequence += 1
        sequences = [job.dispatch_sequence for job in r.state.jobs.values()]
        if (len(sequences) != len(set(sequences)) or any(isinstance(s, bool) or not isinstance(s, int) or s < 1 for s in sequences)
                or r.state.next_dispatch_sequence <= max(sequences, default=0)):
            raise RuntimeError('checkpoint contains invalid dispatch sequences')
        self._validate_restored_lift_data()
        self._validate_restored_recoveries()
        for k, v in value['pms'].items():
            setattr(r.pms_poller, k, v)
        for k, fields in value['robots'].items():
            simulator = r.robot_service.get(k)
            if isinstance(simulator, DeliveryRobotSimulator):
                battery = fields.get('battery_pct', simulator.battery_pct)
                remainder = fields.get('_dock_charge_elapsed_us', 0)
                revision = fields.get('_charge_session_revision', 0)
                try:
                    validate_battery(battery)
                except ValueError as exc:
                    raise RuntimeError('checkpoint contains invalid delivery battery') from exc
                if (isinstance(remainder, bool) or not isinstance(remainder, int)
                        or not 0 <= remainder < DELIVERY_CHARGE_INTERVAL_US
                        or isinstance(revision, bool) or not isinstance(revision, int) or revision < 0):
                    raise RuntimeError('checkpoint contains invalid delivery charging fields')
                fields = {**fields, '_dock_charge_elapsed_us': remainder,
                          '_charge_session_revision': revision}
            vars(simulator).update(fields)
        r.operations._charging_marks.clear()
        r.operations.simulated_time_s = value['clock']
        settings = value.get('execution', {})
        r.operations.time_mode = settings.get('time_mode', r.operations.time_mode)
        r.operations.completion_mode = settings.get('completion_mode', r.operations.completion_mode)
        r.operations.pms_time_s = settings.get('pms_time_s', value['clock'])
        r.operations._at_door_since_s = value['door_times']
        r.operation_audit.events = value['operation_audit']
        r.agent_audit.turns = value['agent_audit']

    def _validate_restored_lift_data(self):
        from app.domain.constants import Priority
        state = self.runtime.state
        if any(not isinstance(job.priority, Priority) for job in state.jobs.values()):
            raise RuntimeError('checkpoint contains an unsupported job priority')
        requests = state.lift_wait_requests
        sequences = [r.sequence for r in requests.values()]
        if (any(r.id != key or r.lift_id not in {'1', '2'} or
                r.status not in {'waiting', 'granted', 'cancelled', 'invalidated'} or
                r.job_id not in state.jobs or r.robot_id not in state.robots or
                not isinstance(r.sequence, int) or isinstance(r.sequence, bool) or r.sequence < 1
                for key, r in requests.items()) or len(sequences) != len(set(sequences)) or
                not isinstance(state.next_lift_wait_sequence, int) or
                isinstance(state.next_lift_wait_sequence, bool) or
                state.next_lift_wait_sequence <= max(sequences, default=0)):
            raise RuntimeError('checkpoint contains invalid lift wait sequence or identity')
        if any(key not in {1, 2} or not isinstance(value, int) or isinstance(value, bool) or value < 0
               for key, value in state.lift_queue_revisions.items()):
            raise RuntimeError('checkpoint contains invalid lift queue revision')

    def _validate_restored_recoveries(self):
        from app.domain.recovery import RECOVERY_PHASES, CARGO_STATES
        from app.domain.constants import JobType, Priority
        state = self.runtime.state
        active_robots = set()
        for recovery_id, recovery in state.cancellation_recoveries.items():
            original = state.jobs.get(recovery.original_job_id)
            robot = state.robots.get(recovery.robot_id)
            if (recovery.id != recovery_id or recovery.phase not in RECOVERY_PHASES or
                recovery.cargo_state not in CARGO_STATES or not original or not robot or
                original.cancelled_at is None or original.cancellation_recovery_id != recovery_id):
                raise RuntimeError('checkpoint contains invalid cancellation recovery')
            if recovery.phase != 'completed':
                if recovery.robot_id in active_robots:
                    raise RuntimeError('checkpoint has multiple active recoveries for one robot')
                active_robots.add(recovery.robot_id)
            if recovery.recovery_job_id:
                child = state.jobs.get(recovery.recovery_job_id)
                if not child or child.type != JobType.CANCELLATION_RECOVERY or child.priority != Priority.NORMAL or child.parent_job_id != original.id or child.pms_request_id:
                    raise RuntimeError('checkpoint contains invalid recovery child')

    def save(self):
        if self.failed:
            raise RuntimeError('storage failed; restart and reconcile before further operations')
        try:
            payload = self.capture()
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO checkpoint VALUES (1,1,?)', (payload,))
                jobs = {j.pms_request_id: j.id for j in self.runtime.state.jobs.values() if j.pms_request_id}
                for request_id in self.runtime.state.processed_pms_request_ids:
                    self.db.execute('INSERT INTO pms_inbox VALUES (?,?) ON CONFLICT(request_id) DO UPDATE SET job_id=excluded.job_id', (request_id, jobs.get(request_id)))
        except Exception:
            self.failed = True
            raise

    @contextmanager
    def transaction(self):
        with self.runtime.state.lock:
            before = self.capture()
            try:
                yield
                self.save()
            except Exception:
                self.restore(before)
                raise

    def close(self):
        if self.closed:
            return
        try:
            if not self.failed:
                self.save()
        finally:
            self.closed = True
            self.db.close()
            self.lease.close()
