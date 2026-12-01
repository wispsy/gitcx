from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gitdx.object_store import ObjectLimitExceeded
from gitcx import (AccessGrant, Action, AuthenticationError, BrowserLimits, BrowserNotFound,
                   BrowserService, Catalog, GitdxBackend, Permission, PermissionDenied, Principal,
                   RepositoryService, Slug, StorageId, TokenAuth, Visibility)
from browser_fixtures import snapshots
from test_permissions import OWNER, READER, OUTSIDER, repository


class BrowsingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name);self.catalog = Catalog(self.root/"catalog.sqlite3");self.addCleanup(self.catalog.close)
        self.backend = GitdxBackend(self.root/"git");self.now = 10
        for user, slug in ((OWNER, "owner"), (READER, "reader"), (OUTSIDER, "outsider")):
            self.catalog.create_account(user, Slug(slug), now=1)
        self.owner = Principal(OWNER)
        self.service = BrowserService(self.catalog, self.backend, clock=lambda:self.now)

    def create(self, format="sha256", **changes):
        record = repository(object_format=format, storage_id=StorageId.new(), **changes)
        RepositoryService(self.catalog, self.backend).create(self.owner, record, now=2)
        repo = self.backend.open_repository(record.storage_id)
        return record, repo, snapshots(repo)

    def test_snapshots_compare_and_lossless_paths_in_both_formats(self):
        for number, format in enumerate(("sha1", "sha256"), 7):
            record, repo, (before, after) = self.create(format, id=str(number)*32, slug=Slug(format))
            tree = self.service.tree(self.owner, record.id)
            self.assertEqual(tree.oid, before)
            self.assertIn(b"odd-\xff.txt", [e.name for e in tree.entries])
            blob = self.service.blob(self.owner, record.id, path=b"dir/nested.txt")
            self.assertEqual(blob.data, b"hello\n")
            self.assertEqual(self.service.blob(self.owner, record.id, path=b"link").data, b"../../outside")
            view = self.service.commit(self.owner, record.id, revision="refs/heads/feature")
            self.assertEqual(view.base, before);self.assertEqual(view.changes[0].new_path, b"hello.txt")
            self.assertIn(b"+second line", view.changes[0].patch())
            self.assertEqual(self.service.compare(self.owner, record.id, base=before.hex, head=after.hex).changes, view.changes)
            self.assertEqual(len(self.service.branches(self.owner, record.id)[1]), 2)
            self.assertEqual(repo.refs.resolve("refs/heads/main").oid, before)

    def test_private_pending_and_missing_concealed_before_storage(self):
        record, _, _ = self.create()
        for actor in (Principal(), Principal(OUTSIDER)):
            with patch.object(self.backend, "open_repository", side_effect=AssertionError("storage before permission")):
                for selected in (record.id, "9"*32):
                    with self.assertRaises(PermissionDenied):self.service.tree(actor, selected)
        self.catalog.grant(self.owner, AccessGrant(record.id, READER, Permission.READ), now=3)
        self.assertTrue(self.service.tree(Principal(READER), record.id).entries)
        self.catalog.revoke_grant(self.owner, record.id, READER, now=4)
        with self.assertRaises(PermissionDenied):self.service.tree(Principal(READER), record.id)
        pending = repository(id="9"*32, slug=Slug("pending"), visibility=Visibility.PUBLIC, storage_id=StorageId.new())
        self.catalog.reserve_repository(self.owner, pending, now=5)
        with self.assertRaises(PermissionDenied):self.service.branches(Principal(), pending.id)

    def test_public_reads_and_fresh_token_scope_expiry_and_revocation(self):
        record, _, _ = self.create(visibility=Visibility.PUBLIC)
        self.assertTrue(self.service.tree(Principal(), record.id).entries)
        issued = TokenAuth(self.catalog).issue(self.owner, scopes={Action.READ}, expires_at=20, now=2)
        token = issued.reveal();actor = TokenAuth(self.catalog).authenticate(token, now=10)
        self.assertTrue(self.service.tree(actor, record.id).entries)
        self.now = 20
        with self.assertRaises(AuthenticationError):self.service.tree(actor, record.id)
        self.now = 10
        original = self.service._tree
        with patch.object(self.service, "_tree", wraps=original) as read:
            def expire(*args):
                result = original(*args);self.now = 20;return result
            read.side_effect = expire
            with self.assertRaises(AuthenticationError):self.service.tree(actor, record.id)
        self.now = 10
        self.catalog.revoke_credential(self.owner, issued.metadata.id, now=10)
        with self.assertRaises(AuthenticationError):self.service.tree(actor, record.id)

    def test_paths_and_revision_syntax_do_not_select_filesystem_or_helpers(self):
        record, _, _ = self.create()
        for path in (b"../outside", b"/hello.txt", b"dir//nested.txt", b"dir/./nested.txt", b"bad\0"):
            with self.assertRaises(ValueError):self.service.blob(self.owner, record.id, path=path)
        for revision in ("main", "HEAD~1", "--help", "refs/heads/main:hello.txt", "a"*12):
            with self.assertRaises((ValueError, LookupError)):self.service.tree(self.owner, record.id, revision=revision)
        with self.assertRaises(BrowserNotFound):self.service.blob(self.owner, record.id, path=b"link/child")
        with self.assertRaises(BrowserNotFound):self.service.blob(self.owner, record.id, path=b"dir")

    def test_hard_read_render_and_work_budgets(self):
        record, repo, (before, after) = self.create()
        for limits, operation in (
            (BrowserLimits(max_entries=1), lambda s:s.tree(self.owner, record.id)),
            (BrowserLimits(max_objects=1), lambda s:s.blob(self.owner, record.id, path=b"hello.txt")),
            (BrowserLimits(max_bytes=1), lambda s:s.tree(self.owner, record.id)),
            (BrowserLimits(max_object_bytes=16), lambda s:s.tree(self.owner, record.id)),
            (BrowserLimits(max_refs=1), lambda s:s.branches(self.owner, record.id)),
            (BrowserLimits(max_diff_work=1), lambda s:s.compare(self.owner, record.id, base=before.hex, head=after.hex)),
            (BrowserLimits(max_depth=1), lambda s:s.blob(self.owner, record.id, path=b"dir/nested.txt")),
        ):
            with self.subTest(limits=limits), self.assertRaises(ObjectLimitExceeded):
                operation(BrowserService(self.catalog, self.backend, limits=limits, clock=lambda:10))
        for value in (0, -1, True):
            with self.assertRaises(ValueError):BrowserLimits(max_entries=value)

    def test_empty_repository_root_commit_and_restart(self):
        record = repository();RepositoryService(self.catalog, self.backend).create(self.owner, record, now=2)
        self.assertEqual(self.service.branches(self.owner, record.id)[1], ())
        with self.assertRaises(BrowserNotFound):self.service.tree(self.owner, record.id)
        before, _ = snapshots(self.backend.open_repository(record.storage_id))
        self.assertTrue(self.service.commit(self.owner, record.id, revision=before.hex).changes)
        with Catalog(self.catalog.path) as restarted:
            self.assertEqual(BrowserService(restarted, self.backend).tree(self.owner, record.id).oid, before)
