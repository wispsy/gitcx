"""Explicit bounded workers, transactional leases and durable sanitized outcomes."""

from dataclasses import dataclass
import re
import time
import uuid

from .catalog import AuditEvent, EventKind, OutboxJob, REPOSITORY_EVENTS, page, timestamp
from .domain import Action, identifier
from .operations import managed_operation


def consumer_name(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9.-]{0,63}", value):
        raise ValueError("invalid job consumer name")
    return value


@dataclass(frozen=True, slots=True)
class WorkerLimits:
    lease_seconds: int = 30
    max_attempts: int = 5
    retry_seconds: int = 5
    max_retry_seconds: int = 3600
    max_jobs: int = 50

    def __post_init__(self):
        if any(type(getattr(self, key)) is not int or getattr(self, key) <= 0 for key in self.__slots__):
            raise ValueError("worker limits must be positive integers")
        if self.max_jobs > 100 or self.max_attempts > 100 or self.lease_seconds > 86400 or self.max_retry_seconds > 86400:
            raise ValueError("worker limits exceed supported bounds")


@dataclass(frozen=True, slots=True)
class ClaimedJob:
    job: OutboxJob
    event: AuditEvent
    consumer: str
    attempt: int
    lease_token: str
    lease_until: int

    @property
    def idempotency_key(self):return self.consumer + "." + self.job.id


class PermanentJobError(Exception):
    """A handler refuses work permanently; exception text is never persisted."""


class JobQueue:
    """Trusted local worker handle. Each process/thread owns its own Catalog.

    `local` consumes the legacy outbox acknowledgement. Named subscribers have
    independent receipts and can consume events already acknowledged locally.
    """

    def __init__(self, catalog, *, limits=None):
        self.catalog = catalog;self.limits = limits or WorkerLimits()
        if not isinstance(self.limits, WorkerLimits):raise TypeError("select WorkerLimits")

    def claim(self, *, now, consumer="local", resource_id=None, after=0, event_kinds=None):
        timestamp(now);consumer_name(consumer);page(1, after)
        if now > 0x7fffffffffffffff - max(self.limits.lease_seconds, self.limits.max_retry_seconds):
            raise ValueError("worker timestamp has no scheduling headroom")
        if resource_id is not None:identifier(resource_id)
        kinds = tuple(EventKind(k).value for k in event_kinds) if event_kinds is not None else tuple(k.value for k in EventKind)
        if not 1 <= len(kinds) <= 32:raise ValueError("select 1–32 event kinds")
        placeholders = ",".join("?" for _ in kinds)
        with self.catalog.transaction():
            # A bounded scan can mark expired final attempts dead without
            # starving later work or looping through the whole historical log.
            for _ in range(self.limits.max_jobs):
                row = self.catalog._connection.execute(f"""SELECT j.*, e.sequence AS event_sequence,
                    e.kind AS event_kind,e.actor_id,e.timestamp,r.attempts FROM outbox j
                    JOIN audit_events e ON e.id=j.event_id
                    LEFT JOIN provisioning p ON p.repository_id=j.resource_id
                    LEFT JOIN job_runs r ON r.job_id=j.id AND r.consumer=?
                    WHERE (j.done=0 OR ?!='local') AND j.sequence>? AND (? IS NULL OR j.resource_id=?)
                    AND e.kind IN ({placeholders})
                    AND (j.kind!='repository.index' OR p.repository_id IS NULL OR p.state='ready')
                    AND (r.job_id IS NULL OR (r.state='retry' AND r.next_at<=?) OR (r.state='running' AND r.lease_until<=?))
                    ORDER BY j.sequence LIMIT 1""",
                    (consumer, consumer, after, resource_id, resource_id, *kinds, now, now)).fetchone()
                if row is None:return None
                attempts = row["attempts"] or 0
                if attempts >= self.limits.max_attempts:
                    self.catalog._connection.execute("UPDATE job_runs SET state='dead',lease_token=NULL,lease_until=NULL,code='exhausted' WHERE job_id=? AND consumer=?", (row['id'], consumer))
                    continue
                token = uuid.uuid4().hex;until = now + self.limits.lease_seconds
                self.catalog._connection.execute("""INSERT INTO job_runs VALUES(?,?,'running',?,?,?,?,'claimed')
                    ON CONFLICT(job_id,consumer) DO UPDATE SET state='running',attempts=excluded.attempts,
                    lease_token=excluded.lease_token,lease_until=excluded.lease_until,next_at=excluded.next_at,code='claimed'""",
                    (row['id'], consumer, attempts + 1, token, until, now))
                return ClaimedJob(OutboxJob(row['sequence'], row['id'], row['event_id'], row['kind'], row['resource_id']),
                    AuditEvent(row['event_sequence'], row['event_id'], EventKind(row['event_kind']), row['actor_id'], row['resource_id'], row['timestamp']),
                    consumer, attempts + 1, token, until)
        return None

    def finish(self, claim, *, now, outcome="succeeded"):
        timestamp(now)
        if not isinstance(claim, ClaimedJob):raise TypeError("select a claimed job")
        if outcome not in ("succeeded", "retryable", "permanent"):raise ValueError("invalid worker outcome")
        with self.catalog.transaction():
            row = self.catalog._connection.execute("""SELECT r.* FROM job_runs r JOIN outbox j ON j.id=r.job_id
                WHERE r.job_id=? AND r.consumer=? AND r.state='running' AND r.lease_token=?
                AND r.lease_until>? AND (j.done=0 OR r.consumer!='local')""",
                (claim.job.id, claim.consumer, claim.lease_token, now)).fetchone()
            if row is None:return False
            exhausted = outcome == "retryable" and row['attempts'] >= self.limits.max_attempts
            state = "done" if outcome == "succeeded" else "dead" if outcome == "permanent" or exhausted else "retry"
            delay = min(self.limits.max_retry_seconds, self.limits.retry_seconds * 2**min(row['attempts']-1, 30)) if state == "retry" else 0
            timestamp(now + delay)
            code = "exhausted" if exhausted else outcome
            self.catalog._connection.execute("UPDATE job_runs SET state=?,lease_token=NULL,lease_until=NULL,next_at=?,code=? WHERE job_id=? AND consumer=?",
                (state, now + delay, code, claim.job.id, claim.consumer))
            if state == "done" and claim.consumer == "local":
                self.catalog.acknowledge_job(claim.job.id)
            return True

    def repository_jobs(self, actor, repository_id, *, consumer="local", limit=50, after=0):
        page(limit, after);consumer_name(consumer)
        with self.catalog._snapshot():
            self.catalog.get_repository(actor, repository_id, action=Action.ADMIN)
            kinds = tuple(kind.value for kind in REPOSITORY_EVENTS)
            placeholders = ",".join("?" for _ in kinds)
            rows = self.catalog._connection.execute(f"""SELECT j.sequence,j.id,j.kind,j.resource_id,
                CASE WHEN r.state IS NOT NULL THEN r.state WHEN j.done=1 AND ?='local' THEN 'done' ELSE 'pending' END AS state,
                COALESCE(r.attempts,0) AS attempts,r.lease_until,r.next_at,r.code
                FROM outbox j JOIN audit_events e ON e.id=j.event_id
                LEFT JOIN job_runs r ON r.job_id=j.id AND r.consumer=?
                WHERE j.resource_id=? AND j.sequence>? AND e.kind IN ({placeholders}) ORDER BY j.sequence LIMIT ?""",
                (consumer, consumer, repository_id, after, *kinds, limit)).fetchall()
            return tuple(dict(row) for row in rows)

    def retry_dead(self, job_id, *, consumer="local", now):
        """Explicit trusted retry resets the budget; never changes job identity."""
        identifier(job_id);consumer_name(consumer);timestamp(now)
        with self.catalog.transaction():
            return self.catalog._connection.execute("DELETE FROM job_runs WHERE job_id=? AND consumer=? AND state='dead'", (job_id, consumer)).rowcount == 1


class ActivityProjection:
    """Rebuildable repository-event index; replay is monotone and idempotent."""

    def __init__(self, catalog):self.catalog = catalog

    def __call__(self, claim):
        event = claim.event
        if event.kind not in REPOSITORY_EVENTS:return
        with self.catalog.transaction():
            self.catalog._connection.execute("""INSERT INTO resource_activity VALUES(?,?,?,?)
                ON CONFLICT(resource_id) DO UPDATE SET event_sequence=excluded.event_sequence,kind=excluded.kind,timestamp=excluded.timestamp
                WHERE excluded.event_sequence>resource_activity.event_sequence""",
                (event.resource_id, event.sequence, event.kind.value, event.timestamp))

    def repository_activity(self, actor, repository_id):
        with self.catalog._snapshot():
            self.catalog.get_repository(actor, repository_id, action=Action.ADMIN)
            row = self.catalog._connection.execute("SELECT * FROM resource_activity WHERE resource_id=?", (repository_id,)).fetchone()
            return dict(row) if row is not None and EventKind(row['kind']) in REPOSITORY_EVENTS else None


class Worker:
    """Run one finite batch. Handlers must bound their own effects/time.

    Delivery is at least once: handlers use claim.idempotency_key for effects
    outside the catalog. Process interruption leaves the lease for recovery.
    """

    def __init__(self, queue, handlers, *, clock=time.time):
        if set(handlers) - {"catalog.changed", "repository.index"} or not all(callable(h) for h in handlers.values()):
            raise ValueError("select explicit outbox handlers")
        if not callable(clock):raise TypeError("clock must be callable")
        self.queue, self.handlers, self.clock = queue, dict(handlers), clock

    @managed_operation("worker", root=lambda self:self.queue.catalog.path.parent)
    def run_once(self, **selection):
        results = []
        for _ in range(self.queue.limits.max_jobs):
            claim = self.queue.claim(now=int(self.clock()), **selection)
            if claim is None:break
            outcome = "succeeded"
            try:
                handler = self.handlers.get(claim.job.kind)
                if handler is None:raise PermanentJobError("handler not selected")
                handler(claim)
            except PermanentJobError:outcome = "permanent"
            except Exception:outcome = "retryable"
            finished = self.queue.finish(claim, now=int(self.clock()), outcome=outcome)
            results.append((claim.job.id, outcome if finished else "lease-lost"))
        return tuple(results)
