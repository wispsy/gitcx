import json
from pathlib import Path
import unittest
from unittest.mock import patch

from gitcx import (Action, AuthenticationError, BrowserService, Catalog, CatalogError,
                   DestinationPolicy, GitdxBackend, PermissionDenied, Principal,
                   SnapshotError, TokenAuth, WebhookService, restore_snapshot, verify_snapshot)
from test_permissions import OWNER, OUTSIDER, READER
from test_snapshots import SnapshotFixture


class RestoreTests(SnapshotFixture, unittest.TestCase):
    def test_permissions_history_tokens_and_disabled_outbound(self):
        old = TokenAuth(self.catalog).issue(self.owner, scopes={Action.ADMIN}, expires_at=100, now=2)
        token = old.reveal()
        policy = DestinationPolicy({"http://127.0.0.1:8000":"127.0.0.1"}, allow_loopback_http=True)
        hook = WebhookService(self.catalog, policy, credentials=lambda _:b"k"*32).configure(
            self.owner, "a"*32, self.records[0].id, url="http://127.0.0.1:8000/events",
            credential_name="example-key", now=3, after=0)
        before = self.state();self.backup();target = self.workspace/"restored"
        with patch("subprocess.Popen", side_effect=AssertionError("runtime helper")):
            info = restore_snapshot(self.target, target, now=10)
        self.assertEqual(self.state(), before)
        self.assertEqual(info.revoked_credentials, 1);self.assertEqual(info.disabled_webhooks, 1)
        with Catalog(target/"catalog.sqlite3") as catalog:
            with self.assertRaises(AuthenticationError):TokenAuth(catalog).authenticate(token, now=11)
            self.assertEqual(catalog._connection.execute("SELECT verifier FROM credentials WHERE id=?", (old.metadata.id,)).fetchone()[0],
                             self.catalog._connection.execute("SELECT verifier FROM credentials WHERE id=?", (old.metadata.id,)).fetchone()[0])
            new = TokenAuth(catalog).issue(Principal(READER), scopes={Action.READ}, expires_at=100, now=11).reveal()
            actor = TokenAuth(catalog).authenticate(new, now=12)
            browser = BrowserService(catalog, GitdxBackend(target/"git"), clock=lambda:12)
            for record in self.records:
                self.assertTrue(browser.tree(actor, record.id).entries)
                with self.assertRaises(PermissionDenied):browser.tree(Principal(OUTSIDER), record.id)
            with patch("gitcx.webhooks.PinnedHTTPTransport.post", side_effect=AssertionError("outbound restore replay")):
                self.assertEqual(WebhookService(catalog, policy, credentials=lambda _:b"k"*32).run_once(hook.id), ())
            original_events = [tuple(row) for row in self.catalog._connection.execute("SELECT * FROM audit_events")]
            self.assertEqual([tuple(row) for row in catalog._connection.execute("SELECT * FROM audit_events ORDER BY sequence LIMIT ?", (len(original_events),))], original_events)
        self.assertEqual(verify_snapshot(self.target).sha256, info.snapshot_sha256)
        self.assertNotIn(token, (target/"restore.json").read_text())

    def test_unknown_receipts_and_existing_revocations_remain_historical(self):
        issued = TokenAuth(self.catalog).issue(self.owner, scopes={Action.READ}, expires_at=100, now=2)
        self.catalog.revoke_credential(self.owner, issued.metadata.id, now=4)
        with self.catalog.transaction():
            self.catalog._connection.execute("INSERT INTO receive_operations VALUES(?,?,?,?,?,?,?)",
                ("f"*32, self.records[0].id, OWNER, 4, "unknown", "[]", json.dumps({"outcomes":[{"state":"unknown"}]})))
        self.backup();target = self.workspace/"restored";restore_snapshot(self.target, target, now=10)
        with Catalog(target/"catalog.sqlite3") as catalog:
            self.assertEqual(catalog.receive_operation(self.owner, "f"*32)["status"], "unknown")
            self.assertEqual(catalog.credential_metadata(self.owner, issued.metadata.id).revoked_at, 4)
            self.assertEqual(catalog._connection.execute("SELECT count(*) FROM credentials WHERE revoked_at IS NULL").fetchone()[0], 0)

    def test_interruption_blocks_every_catalog_open_and_preserves_source(self):
        self.backup();target = self.workspace/"interrupted"
        original = (self.target/"snapshot.json").read_bytes()
        with patch("gitcx.restoration.backup_repository", side_effect=OSError("disk pressure")):
            with self.assertRaises(OSError):restore_snapshot(self.target, target, now=10)
        self.assertTrue((target/"restore-incomplete").is_file());self.assertFalse((target/"restore.json").exists())
        with self.assertRaises(CatalogError):Catalog(target/"catalog.sqlite3")
        self.assertEqual((self.target/"snapshot.json").read_bytes(), original)
        with self.assertRaises(FileExistsError):restore_snapshot(self.target, target, now=10)
        restore_snapshot(self.target, self.workspace/"retry", now=10)

    def test_corrupt_source_and_existing_targets_never_adopted(self):
        self.backup();target = self.workspace/"restored"
        with self.assertRaises(FileExistsError):restore_snapshot(self.target, self.root, now=10)
        self.assertTrue((self.root/"catalog.sqlite3").is_file())
        (self.target/"catalog.sqlite3").write_bytes(b"bad database")
        with self.assertRaises(SnapshotError):restore_snapshot(self.target, target, now=10)
        self.assertFalse(target.exists())
