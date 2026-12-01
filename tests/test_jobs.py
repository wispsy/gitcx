from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gitcx import (ActivityProjection, Catalog, JobQueue, PermanentJobError, PermissionDenied, Principal,
                   Slug, Worker, WorkerLimits)
from gitcx.catalog import APPLICATION_ID, MIGRATIONS, SCHEMA_VERSION
from test_permissions import OWNER, OUTSIDER, repository


class JobsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"catalog.sqlite3"
        self.catalog = Catalog(self.path);self.addCleanup(self.catalog.close)
        self.catalog.create_account(OWNER, Slug("owner"), now=1)
        self.catalog.create_repository(Principal(OWNER), repository(), now=2)
        self.now = 10

    def test_success_projection_acknowledgement_and_independent_consumers(self):
        projection = ActivityProjection(self.catalog);queue = JobQueue(self.catalog)
        jobs = self.catalog.pending_jobs();claims = []
        def apply(claim):claims.append(claim);projection(claim);projection(claim)
        result = Worker(queue, {"catalog.changed":apply, "repository.index":apply}, clock=lambda:self.now).run_once()
        self.assertEqual(len(result), len(jobs));self.assertFalse(self.catalog.pending_jobs())
        state = projection.repository_activity(Principal(OWNER), repository().id)
        self.assertEqual(state['kind'], "repository.created")
        self.assertEqual(len(set(c.idempotency_key for c in claims)), len(claims))
        self.assertEqual(queue.repository_jobs(Principal(OWNER), repository().id)[0]['state'], "done")
        with self.assertRaises(PermissionDenied):projection.repository_activity(Principal(OUTSIDER), repository().id)
        # Subscriber state is independent of legacy local acknowledgement.
        claim = queue.claim(now=10, consumer="webhook.example", resource_id=repository().id)
        self.assertIsNotNone(claim);self.assertNotEqual(claim.idempotency_key, claims[-1].idempotency_key)
        self.assertTrue(queue.finish(claim, now=11));self.assertFalse(queue.finish(claim, now=11))
        self.assertIsNone(queue.claim(now=11, consumer="webhook.example", resource_id=repository().id))

    def test_retry_backoff_exhaustion_and_redacted_durable_state(self):
        limits = WorkerLimits(max_jobs=1, max_attempts=3, retry_seconds=2, max_retry_seconds=3)
        queue = JobQueue(self.catalog, limits=limits);keys = []
        def fail(claim):
            keys.append(claim.idempotency_key);raise RuntimeError("Bearer secret-token https://secret@host/")
        worker = Worker(queue, {"catalog.changed":fail}, clock=lambda:self.now)
        self.assertEqual(worker.run_once(resource_id=OWNER)[0][1], "retryable")
        self.assertFalse(worker.run_once(resource_id=OWNER));self.now = 12
        self.assertEqual(worker.run_once(resource_id=OWNER)[0][1], "retryable")
        self.now = 14;self.assertFalse(worker.run_once(resource_id=OWNER));self.now = 15
        self.assertEqual(worker.run_once(resource_id=OWNER)[0][1], "retryable")
        row = self.catalog._connection.execute("SELECT * FROM job_runs WHERE consumer='local'").fetchone()
        self.assertEqual((row['state'], row['attempts'], row['code']), ("dead", 3, "exhausted"))
        self.assertEqual(len(set(keys)), 1)
        self.assertNotIn("secret", repr(dict(row)))
        with Catalog(self.path) as restarted:
            self.assertEqual(restarted._connection.execute("SELECT state FROM job_runs").fetchone()[0], "dead")
            self.assertTrue(JobQueue(restarted).retry_dead(row['job_id'], now=20))
            self.assertFalse(JobQueue(restarted).retry_dead(row['job_id'], now=20))

    def test_crash_lease_expiry_reclaim_and_stale_completion(self):
        queue = JobQueue(self.catalog, limits=WorkerLimits(lease_seconds=5, max_jobs=1))
        claim = queue.claim(now=10)
        with Catalog(self.path) as restarted:
            other = JobQueue(restarted, limits=queue.limits)
            # Scope to the same resource so a different ready job cannot mask exclusion.
            self.assertIsNone(other.claim(now=14, resource_id=claim.job.resource_id))
            retry = other.claim(now=15, resource_id=claim.job.resource_id)
            self.assertEqual(retry.attempt, 2);self.assertEqual(retry.idempotency_key, claim.idempotency_key)
            self.assertNotEqual(retry.lease_token, claim.lease_token)
            self.assertFalse(queue.finish(claim, now=16))
            self.assertTrue(other.finish(retry, now=16))
        # A process interruption is not swallowed and does not acknowledge work.
        def crash(claim):raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            Worker(queue, {"repository.index":crash}, clock=lambda:20).run_once()
        self.assertTrue(self.catalog.pending_jobs())

    def test_expired_final_attempt_is_dead_and_later_work_progresses(self):
        queue = JobQueue(self.catalog, limits=WorkerLimits(max_attempts=1, lease_seconds=1, max_jobs=2))
        first = queue.claim(now=10)
        next_job = queue.claim(now=11)
        self.assertIsNotNone(next_job);self.assertNotEqual(first.job.id, next_job.job.id)
        row = self.catalog._connection.execute("SELECT state,code FROM job_runs WHERE job_id=?", (first.job.id,)).fetchone()
        self.assertEqual(tuple(row), ("dead", "exhausted"))
        self.assertFalse(queue.finish(first, now=11))

    def test_concurrent_claims_are_exclusive_and_batches_are_bounded(self):
        def claim():
            with Catalog(self.path) as catalog:
                return JobQueue(catalog).claim(now=10, resource_id=repository().id)
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = tuple(executor.map(lambda _:claim(), range(2)))
        self.assertEqual(sum(c is not None for c in results), 1)
        queue = JobQueue(self.catalog, limits=WorkerLimits(max_jobs=1))
        self.assertEqual(len(Worker(queue, {"catalog.changed":lambda c:None}, clock=lambda:10).run_once()), 1)
        with self.assertRaises(ValueError):WorkerLimits(max_jobs=101)
        with self.assertRaises(ValueError):queue.claim(now=10, consumer="../invalid")
        with self.assertRaises(ValueError):queue.claim(now=2**63-1)

    def test_permanent_failure_missing_handler_and_completion_rollback(self):
        def refuse(claim):raise PermanentJobError("credential material must not persist")
        queue = JobQueue(self.catalog, limits=WorkerLimits(max_jobs=1))
        Worker(queue, {"catalog.changed":refuse}, clock=lambda:10).run_once()
        self.assertEqual(self.catalog._connection.execute("SELECT state,code FROM job_runs").fetchone()[:], ("dead", "permanent"))
        claim = queue.claim(now=10)
        with patch.object(self.catalog, "acknowledge_job", side_effect=RuntimeError("injected completion failure")):
            with self.assertRaises(RuntimeError):queue.finish(claim, now=11)
        self.assertTrue(queue.finish(claim, now=11))
        result = Worker(queue, {}, clock=lambda:12).run_once(consumer="unselected", resource_id=repository().id)
        self.assertEqual(result[0][1], "permanent")

    def test_schema_six_upgrade_and_failed_migration_preserve_data(self):
        path = Path(self.temp.name)/"old.sqlite3"
        with closing(sqlite3.connect(path)) as connection:
            for version in range(1, 7):
                for statement in MIGRATIONS[version]:connection.execute(statement)
            connection.execute(f"PRAGMA application_id={APPLICATION_ID}")
            connection.execute("PRAGMA user_version=6")
            connection.execute("INSERT INTO owners VALUES(?, 'user', 'legacy')", (OWNER,));connection.commit()
        with patch.dict(MIGRATIONS, {7: MIGRATIONS[7]+("INVALID MIGRATION",)}):
            with self.assertRaises(sqlite3.Error):Catalog(path)
        with closing(sqlite3.connect(path)) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 6)
            self.assertIsNone(connection.execute("SELECT name FROM sqlite_master WHERE name='job_runs'").fetchone())
        with Catalog(path) as upgraded:
            self.assertEqual(upgraded._connection.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertEqual(upgraded._connection.execute("SELECT slug FROM owners").fetchone()[0], "legacy")

    def test_repository_queries_exclude_other_resource_types_with_the_same_id(self):
        record = repository()
        self.catalog.create_account(record.id, Slug("same-opaque-id"), now=3)
        events = self.catalog.repository_events(Principal(OWNER), record.id)
        self.assertEqual([event.kind.value for event in events], ["repository.created"])
        queue = JobQueue(self.catalog)
        self.assertEqual(len(queue.repository_jobs(Principal(OWNER), record.id)), 1)
        projection = ActivityProjection(self.catalog)
        Worker(queue, {"catalog.changed":projection, "repository.index":projection}, clock=lambda:10).run_once()
        self.assertEqual(projection.repository_activity(Principal(OWNER), record.id)['kind'], "repository.created")
