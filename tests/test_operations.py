from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from gitcx import (ActivityProjection, Catalog, GitdxBackend, JobQueue, Operations,
                   OperationsError, OperationBudgetExceeded, Principal, QuotaExceeded,
                   QuotaPolicy, RepositoryService, Slug, SnapshotLimits, StorageId,
                   Worker, backup_data_root, restore_snapshot)
from test_permissions import OWNER, repository
from test_snapshots import SnapshotFixture


class OperationsTests(SnapshotFixture, unittest.TestCase):
    def configure(self, **changes):
        self.retained = self.workspace/"retained";self.retained.mkdir(exist_ok=True)
        self.operations = Operations(self.root)
        self.policy = replace(QuotaPolicy(max_bytes=2*1024**3, min_free_bytes=1), **changes)
        self.operations.configure(self.policy, retained_roots=(self.retained,), offline=True)

    def test_accounting_includes_quarantine_staging_retained_and_reservations(self):
        self.configure()
        (self.retained/"old-snapshot").write_bytes(b"retained")
        staging = self.root/"git"/".provision-test";staging.mkdir();(staging/"part").write_bytes(b"partial")
        before = self.operations.usage()
        self.assertGreater(before["catalog_bytes"], 0);self.assertGreater(before["repository_bytes"], 0)
        self.assertGreater(before["staging_bytes"], 0);self.assertGreater(before["retained_bytes"], 0)
        with self.operations.writer("test", reserve_bytes=100_000):
            self.assertGreaterEqual(self.operations.usage()["reserved_bytes"], 100_000)
            self.assertIsNotNone(self.operations.reservation())
        self.assertIsNone(self.operations.reservation())

    def test_concurrent_writer_and_maintenance_refusal_then_catalog_worker_recovery(self):
        self.configure();before = self.catalog._connection.execute("SELECT count(*) FROM owners").fetchone()[0]
        with self.operations.writer("active", reserve_bytes=1024**2):
            with ThreadPoolExecutor(max_workers=1) as pool:
                def denied():
                    with self.assertRaises(OperationsError):
                        with Catalog(self.catalog.path):pass
                    with self.assertRaises(OperationsError):Operations(self.root).maintenance(True)
                pool.submit(denied).result()
            receipt = self.operations.reservation()
            with self.assertRaises(OperationsError):self.operations.reconcile(receipt["sha256"], offline=True)
        self.operations.maintenance(True)
        with self.assertRaises(OperationsError):self.catalog.create_account("9"*32, Slug("denied"), now=4)
        record = repository(id="9"*32, slug=Slug("denied"), storage_id=StorageId.new())
        with self.assertRaises(OperationsError):RepositoryService(self.catalog, self.backend).create(self.owner, record, now=4)
        with self.assertRaises(OperationsError):Worker(JobQueue(self.catalog), {"catalog.changed":ActivityProjection(self.catalog)}).run_once()
        self.assertEqual(self.catalog._connection.execute("SELECT count(*) FROM owners").fetchone()[0], before)
        self.operations.maintenance(False)
        self.catalog.create_account("9"*32, Slug("allowed"), now=5)
        with Catalog(self.catalog.path):pass

    def test_quota_and_disk_pressure_reject_before_mutation(self):
        self.configure(max_bytes=1)
        before = self.state()
        with self.assertRaises(QuotaExceeded):self.catalog.create_account("9"*32, Slug("denied"), now=4)
        self.assertEqual(self.state(), before);self.assertIsNone(self.operations.reservation())
        self.operations.configure(QuotaPolicy(2*1024**3, 1), offline=True)
        with patch("gitcx.operations.shutil.disk_usage", return_value=SimpleNamespace(free=0)):
            with self.assertRaises(QuotaExceeded):
                with self.operations.writer("pressure", reserve_bytes=1):pass
        self.assertIsNone(self.operations.reservation())

    def test_process_death_preserves_reservation_and_requires_matching_offline_reconcile(self):
        self.configure()
        code = "from gitcx import Operations; import os; o=Operations(os.environ['GITCX_TEST_ROOT']); g=o.writer('interrupted',reserve_bytes=1000); g.__enter__(); os._exit(0)"
        import os
        subprocess.run([sys.executable, "-c", code], env=dict(os.environ, GITCX_TEST_ROOT=str(self.root)), check=True)
        receipt = self.operations.reservation();self.assertEqual(receipt["receipt"]["kind"], "interrupted")
        with self.assertRaises(OperationsError):
            with self.operations.writer("retry"):pass
        with self.assertRaises(OperationsError):self.operations.reconcile(receipt["sha256"])
        with self.assertRaises(OperationsError):self.operations.reconcile("wrong", offline=True)
        self.operations.reconcile(receipt["sha256"], offline=True)
        self.assertIsNone(self.operations.reservation())
        self.catalog.create_account("9"*32, Slug("recovered"), now=4)

    def test_over_budget_operation_keeps_observed_files_and_reservation(self):
        self.configure(catalog_reserve_bytes=1)
        with self.assertRaises(OperationBudgetExceeded):
            with self.operations.writer("oversized", reserve_bytes=1):
                (self.root/"oversized").write_bytes(b"x"*1024**2)
        self.assertTrue((self.root/"oversized").is_file())
        self.assertIsNotNone(self.operations.reservation())

    def test_fork_cannot_reuse_parent_admission(self):
        import os
        if not hasattr(os, "fork"):self.skipTest("fork is a POSIX process mechanism")
        self.configure()
        code = """from gitcx import Operations, OperationsError
import os
o=Operations(os.environ['GITCX_TEST_ROOT'])
with o.writer('parent', reserve_bytes=1000):
    pid=os.fork()
    if pid==0:
        try:
            with o.writer('child',reserve_bytes=1000): pass
        except OperationsError: os._exit(0)
        os._exit(1)
    _,status=os.waitpid(pid,0)
    assert status==0
"""
        subprocess.run([sys.executable, "-c", code], env=dict(os.environ, GITCX_TEST_ROOT=str(self.root)), check=True)
        self.assertIsNone(self.operations.reservation())

    def test_offline_snapshot_guard_and_restored_quota_are_isolated(self):
        self.configure();target = self.retained/"snapshot"
        limits = SnapshotLimits(max_bytes=4*1024**2, max_manifest_bytes=1024**2)
        with self.assertRaises(OperationsError):backup_data_root(self.root, target, offline=True, limits=limits)
        self.operations.maintenance(True)
        backup_data_root(self.root, target, offline=True, limits=limits)
        restored = self.workspace/"restored";restore_snapshot(target, restored, now=10, limits=limits)
        configuration = Operations(restored)._load()
        self.assertEqual(configuration["retained_roots"], []);self.assertTrue(configuration["maintenance"])
        self.assertEqual(configuration["quota"], self.operations._load()["quota"])
        with self.assertRaises(OperationsError):Catalog(restored/"catalog.sqlite3")
        Operations(restored).maintenance(False)
        with Catalog(restored/"catalog.sqlite3") as catalog:
            self.assertEqual(len(catalog.list_repositories(self.owner)), 2)

    def test_corrupt_control_and_unbounded_or_redirected_inventory_refuse(self):
        self.configure();self.operations.configure(replace(self.policy, max_entries=1), offline=True)
        with self.assertRaises(OperationsError):self.operations.usage()
        self.operations.config.write_bytes(b"invalid")
        with self.assertRaises(OperationsError):
            with self.catalog.transaction():pass
        self.operations.config.unlink();self.operations.lock.write_bytes(b"null")
        with self.assertRaises(OperationsError):
            with self.catalog.transaction():pass
