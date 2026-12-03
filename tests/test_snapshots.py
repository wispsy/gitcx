from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from gitcx import (AccessGrant, Catalog, GitdxBackend, Permission, Principal,
                   ProvisioningError, RepositoryService, Slug, SnapshotError, SnapshotLimits, StorageId,
                   backup_data_root, verify_snapshot)
from browser_fixtures import snapshots
from test_permissions import OWNER, READER, repository


class SnapshotFixture:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name);self.root = self.workspace/"source"
        self.catalog = Catalog(self.root/"catalog.sqlite3");self.addCleanup(self.catalog.close)
        self.owner = Principal(OWNER);self.backend = GitdxBackend(self.root/"git")
        self.catalog.create_account(OWNER, Slug("owner"), now=1)
        self.catalog.create_account(READER, Slug("reader"), now=1)
        self.records = []
        for i, fmt in enumerate(("sha1", "sha256"), 2):
            record = repository(id=str(i)*32, slug=Slug(fmt), storage_id=StorageId.new(), object_format=fmt)
            RepositoryService(self.catalog, self.backend).create(self.owner, record, now=2)
            snapshots(self.backend.open_repository(record.storage_id))
            self.catalog.grant(self.owner, AccessGrant(record.id, READER, Permission.READ), now=3)
            self.records.append(record)
        self.target = self.workspace/"backup"

    def backup(self, **kwargs):
        return backup_data_root(self.root, self.target, offline=True, now=10, **kwargs)

    def state(self):
        return {p.relative_to(self.root).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
                for p in self.root.rglob("*") if p.is_file()}

class SnapshotTests(SnapshotFixture, unittest.TestCase):
    def test_both_formats_catalog_permissions_audit_outbox_and_no_helpers(self):
        before = self.state()
        with patch("subprocess.Popen", side_effect=AssertionError("runtime helper")):
            info = self.backup();self.assertEqual(verify_snapshot(self.target), info)
        self.assertEqual(info.repositories, 2);self.assertGreater(info.bytes, 0)
        self.assertEqual(self.state(), before)
        with closing(sqlite3.connect(self.target/"catalog.sqlite3")) as copied:
            for table in ("owners", "repositories", "grants", "audit_events", "outbox"):
                self.assertEqual(list(copied.execute("SELECT * FROM "+table)),
                                 [tuple(row) for row in self.catalog._connection.execute("SELECT * FROM "+table)])
        for record in self.records:
            path = self.target/"git"/(record.storage_id.value+".git")
            self.assertTrue((path/"backup.json").is_file())
            self.assertFalse((path/"gittycat-owner").exists())

    def test_offline_fresh_separate_and_pending_requirements(self):
        with self.assertRaises(SnapshotError):backup_data_root(self.root, self.target)
        with self.assertRaises(SnapshotError):backup_data_root(self.root, self.root/"backup", offline=True)
        self.backup()
        with self.assertRaises(FileExistsError):self.backup()
        pending = repository(id="9"*32, slug=Slug("pending"), storage_id=StorageId.new())
        self.catalog.reserve_repository(self.owner, pending, now=4)
        with self.assertRaises(SnapshotError):backup_data_root(self.root, self.workspace/"pending", offline=True)

    def test_copy_interruption_retains_source_and_incomplete_destination(self):
        before = self.state()
        with patch("gitcx.snapshots.backup_repository", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):self.backup()
        self.assertEqual(self.state(), before)
        self.assertFalse((self.target/"snapshot.json").exists())
        with self.assertRaises(SnapshotError):verify_snapshot(self.target)
        with self.assertRaises(FileExistsError):self.backup()

    def test_corrupt_missing_extra_and_identity_mismatch_refused(self):
        self.backup();database = self.target/"catalog.sqlite3";original = database.read_bytes()
        database.write_bytes(original+b"corrupt")
        with self.assertRaises(SnapshotError):verify_snapshot(self.target)
        database.write_bytes(original)
        extra = self.target/"extra";extra.write_bytes(b"unexpected")
        with self.assertRaises(SnapshotError):verify_snapshot(self.target)
        extra.unlink()
        receipt = self.target/"snapshot.json";envelope = json.loads(receipt.read_bytes())
        envelope["snapshot"]["repositories"][0]["storage_id"] = "f"*32
        from gitcx.snapshots import _encode
        envelope["sha256"] = hashlib.sha256(_encode(envelope["snapshot"])).hexdigest()
        receipt.write_bytes(_encode(envelope))
        with self.assertRaises(SnapshotError):verify_snapshot(self.target)

    def test_hashes_are_not_a_substitute_for_native_receipt_validation(self):
        self.backup();path = next((self.target/"git").glob("*/HEAD"));path.write_bytes(b"ref: refs/heads/other\n")
        from gitcx.snapshots import _encode, _inventory
        envelope = json.loads((self.target/"snapshot.json").read_bytes())
        envelope["snapshot"]["inventory"] = _inventory(self.target, SnapshotLimits(), lambda:None)[0]
        envelope["sha256"] = hashlib.sha256(_encode(envelope["snapshot"])).hexdigest()
        (self.target/"snapshot.json").write_bytes(_encode(envelope))
        with self.assertRaises(SnapshotError):verify_snapshot(self.target)

    def test_bounds_cancellation_unknown_storage_and_static_redirect_refusal(self):
        for limits in (SnapshotLimits(max_repositories=1), SnapshotLimits(max_entries=1),
                       SnapshotLimits(max_bytes=1), SnapshotLimits(max_manifest_bytes=1)):
            with tempfile.TemporaryDirectory(dir=self.workspace) as tmp:
                with self.assertRaises(SnapshotError):backup_data_root(self.root, Path(tmp)/"backup", offline=True, limits=limits)
        def cancel():raise InterruptedError("cancelled")
        with self.assertRaises(InterruptedError):self.backup(check=cancel)
        # Cancellation may happen after target allocation; use fresh destinations.
        (self.root/"git"/"unknown.lock").write_bytes(b"owner")
        with self.assertRaises(SnapshotError):backup_data_root(self.root, self.workspace/"unknown", offline=True)
        (self.root/"git"/"unknown.lock").unlink()
        path = self.backend._path(self.records[0].storage_id)/"gittycat-owner"
        original = path.read_bytes();path.unlink()
        try:path.symlink_to(self.workspace/"owner-receipt")
        except OSError:self.skipTest("symlinks unavailable")
        (self.workspace/"owner-receipt").write_bytes(original)
        with self.assertRaises(ProvisioningError):backup_data_root(self.root, self.workspace/"redirect", offline=True)
