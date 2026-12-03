"""Two-user collaboration, stale approvals, permissions and transactional audit."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gitdx import Blob, Commit, Tree, TreeEntry
from gitcx import (AccessGrant, Action, AuthenticationError, BranchRule, Catalog, CatalogConflict,
                   GitdxBackend, MergeMethod, MergePolicyService, Permission, PermissionDenied,
                   Principal, PullRequestService, PullState, RepositoryService, ReviewDecision,
                   Slug, StorageId, TokenAuth, Visibility)
from gitcx.catalog import EventKind
from browser_fixtures import snapshots
from test_permissions import OWNER, READER, WRITER, OUTSIDER, repository


class PullRequestTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.catalog = Catalog(self.root / "catalog.sqlite3");self.addCleanup(self.catalog.close)
        self.owner, self.writer = Principal(OWNER), Principal(WRITER)
        for i, user in enumerate((OWNER, READER, WRITER, OUTSIDER)):
            self.catalog.create_account(user, Slug("user-" + str(i)), now=1)
        self.backend = GitdxBackend(self.root / "git")
        self.now = 10
        self.service = PullRequestService(self.catalog, self.backend, clock=lambda:self.now)
        self.record, self.repo, self.base, self.head = self.create_repository()

    def create_repository(self, format="sha256", **changes):
        record = repository(object_format=format, storage_id=StorageId.new(), **changes)
        RepositoryService(self.catalog, self.backend).create(self.owner, record, now=2)
        for user, permission in ((WRITER, Permission.WRITE), (READER, Permission.READ)):
            self.catalog.grant(self.owner, AccessGrant(record.id, user, permission), now=3)
        repo = self.backend.open_repository(record.storage_id)
        base, head = snapshots(repo)
        return record, repo, base, head

    def create(self, **changes):
        return self.service.create(self.owner, self.record.id, title="Integrate feature", body="Discussion",
            base_ref="refs/heads/main", head_ref="refs/heads/feature", **changes)

    def approve(self, pull, **changes):
        return self.service.review(self.writer, pull.id, expected_revision=pull.revision,
            decision=ReviewDecision.APPROVE, body="Reviewed", **changes)

    def advance(self, ref):
        old = self.repo.refs.read(ref).oid
        blob = self.repo.objects.write(Blob(b"new snapshot\n").to_raw())
        tree = self.repo.objects.write(Tree((TreeEntry(0o100644, b"new.txt", blob),), self.repo.object_format).to_raw())
        identity = b"Example <example@example.test> 2 +0000"
        new = self.repo.objects.write(Commit.create(tree, author=identity, committer=identity,
            message=b"advanced", parents=(old,)).to_raw())
        self.repo.refs.update(ref, new, expected=old)
        return new

    def test_default_git_and_all_methods_persist_exact_snapshots_in_both_formats(self):
        for format in ("sha1", "sha256"):
            if format == "sha1":
                record, repo, base, head = self.create_repository(format, id="8" * 32, slug=Slug(format))
            else:record, repo, base, head = self.record, self.repo, self.base, self.head
            for number, method in enumerate(MergeMethod, 1):
                pull = self.service.create(self.owner, record.id, title="Selected " + method.value,
                    base_ref="refs/heads/main", head_ref="refs/heads/feature", method=method)
                self.assertEqual((pull.base, pull.head, pull.method, pull.number), (base, head, method, number))
                self.assertEqual(repo.refs.read("refs/heads/main").oid, base)
                self.assertEqual(repo.refs.read("refs/heads/feature").oid, head)
        self.assertEqual(self.create().method, MergeMethod.GIT_DEFAULT)

    def test_two_users_comments_reviews_restart_and_audit(self):
        pull = self.create(method=MergeMethod.SQUASH)
        comment = self.service.comment(self.writer, pull.id, body="<script>discussion</script>", expected_revision=1)
        review = self.approve(pull)
        self.assertEqual(self.service.review_summary(self.owner, pull.id).approvals, frozenset({WRITER}))
        with Catalog(self.catalog.path) as restarted:
            service = PullRequestService(restarted, self.backend, clock=lambda:10)
            self.assertEqual(service.get(self.owner, pull.id), pull)
            self.assertEqual(service.comments(self.owner, pull.id), (comment,))
            self.assertEqual(service.reviews(self.owner, pull.id), (review,))
            self.assertEqual(service.list(self.owner, pull.repository_id)[0], pull)
        kinds = [event.kind for event in self.catalog.repository_events(self.owner, self.record.id)]
        self.assertEqual(kinds[-3:], [EventKind.PULL_CREATED, EventKind.PULL_COMMENTED, EventKind.PULL_REVIEWED])
        self.assertTrue(self.catalog.pending_jobs())

    def test_changed_base_or_head_requires_refresh_and_fresh_approval(self):
        for ref in ("refs/heads/main", "refs/heads/feature"):
            with self.subTest(ref=ref):
                pull = self.create()
                self.approve(pull)
                self.advance(ref)
                view = self.service.comparison(self.owner, pull.id)
                self.assertTrue(view.stale)
                self.assertEqual((view.snapshot.base, view.snapshot.oid), (pull.base, pull.head))
                self.assertFalse(self.service.review_summary(self.owner, pull.id).approvals)
                with self.assertRaises(CatalogConflict):self.approve(pull)
                refreshed = self.service.refresh(self.owner, pull.id, expected_revision=pull.revision)
                self.assertEqual(refreshed.revision, pull.revision + 1)
                self.assertFalse(self.service.review_summary(self.owner, pull.id).approvals)
                self.approve(refreshed)
                self.assertEqual(self.service.review_summary(self.owner, pull.id).approvals, frozenset({WRITER}))

    def test_method_and_both_policy_versions_invalidate_reviews(self):
        pull = self.create()
        self.approve(pull)
        pull = self.service.refresh(self.owner, pull.id, expected_revision=1, method=MergeMethod.SQUASH)
        self.assertFalse(self.service.review_summary(self.owner, pull.id).approvals)
        self.approve(pull)
        self.catalog.set_branch_rule(self.owner, BranchRule(self.record.id, "refs/heads/main", require_review=True), expected_version=0, now=11)
        self.assertFalse(self.service.review_summary(self.owner, pull.id).approvals)
        pull = self.service.refresh(self.owner, pull.id, expected_revision=pull.revision)
        self.approve(pull)
        MergePolicyService(self.catalog, clock=lambda:12).configure(self.owner, self.record.id,
            allowed={MergeMethod.SQUASH}, default=MergeMethod.SQUASH, expected_version=0)
        self.assertFalse(self.service.review_summary(self.owner, pull.id).approvals)
        self.assertTrue(self.service.comparison(self.owner, pull.id).stale)

    def test_latest_active_reviewer_decision_and_current_grants_determine_summary(self):
        pull = self.create()
        with self.assertRaises(PermissionDenied):
            self.service.review(self.owner, pull.id, decision="approve", expected_revision=1)
        self.approve(pull)
        self.service.review(self.writer, pull.id, decision="comment", body="Additional note", expected_revision=1)
        self.assertEqual(self.service.review_summary(self.owner, pull.id).approvals, frozenset({WRITER}))
        self.service.review(self.writer, pull.id, decision="request-changes", expected_revision=1)
        summary = self.service.review_summary(self.owner, pull.id)
        self.assertFalse(summary.approvals);self.assertEqual(summary.changes_requested, frozenset({WRITER}))
        self.approve(pull)
        self.catalog.revoke_grant(self.owner, self.record.id, WRITER, now=11)
        self.assertFalse(self.service.review_summary(self.owner, pull.id).approvals)

    def test_close_reopen_preserves_discussion_and_invalidates_previous_reviews(self):
        pull = self.create();self.approve(pull)
        closed = self.service.set_open(self.owner, pull.id, open=False, expected_revision=1)
        self.assertEqual(closed.state, PullState.CLOSED)
        self.assertFalse(self.service.review_summary(self.owner, pull.id).approvals)
        with self.assertRaises(CatalogConflict):self.approve(closed)
        self.service.comment(self.writer, pull.id, body="Keep this context", expected_revision=closed.revision)
        self.advance("refs/heads/feature")
        reopened = self.service.set_open(self.owner, pull.id, open=True, expected_revision=closed.revision)
        self.assertEqual(reopened.head, self.repo.refs.read("refs/heads/feature").oid)
        self.assertFalse(self.service.review_summary(self.owner, pull.id).approvals)
        self.assertEqual(len(self.service.comments(self.owner, pull.id)), 1)

    def test_permissions_private_concealment_and_read_scope_caps_precede_storage(self):
        pull = self.create()
        for actor in (Principal(), Principal(OUTSIDER)):
            with patch.object(self.backend, "open_repository", side_effect=AssertionError("storage before permission")):
                for operation in (lambda:self.service.get(actor, pull.id), lambda:self.service.comments(actor, pull.id),
                                  lambda:self.service.list(actor, self.record.id), lambda:self.service.comparison(actor, pull.id)):
                    with self.assertRaises(PermissionDenied):operation()
        actor = Principal(READER)
        self.assertEqual(self.service.get(actor, pull.id), pull)
        with self.assertRaises(PermissionDenied):self.service.comment(actor, pull.id, body="No write permission", expected_revision=1)
        issued = TokenAuth(self.catalog).issue(self.owner, scopes={Action.READ}, expires_at=20, now=3)
        token_actor = TokenAuth(self.catalog).authenticate(issued.reveal(), now=10)
        self.assertEqual(self.service.get(token_actor, pull.id), pull)
        with self.assertRaises(PermissionDenied):self.service.refresh(token_actor, pull.id, expected_revision=1, method="squash")
        self.now = 20
        with self.assertRaises(AuthenticationError):self.service.get(token_actor, pull.id)
        self.now = 10
        self.catalog.revoke_credential(self.owner, issued.metadata.id, now=11)
        with self.assertRaises(AuthenticationError):self.service.get(token_actor, pull.id)

    def test_public_discussion_reads_do_not_grant_write_access(self):
        record, _, _, _ = self.create_repository(id="9" * 32, slug=Slug("public"), visibility=Visibility.PUBLIC)
        pull = self.service.create(self.owner, record.id, title="Public proposal", base_ref="refs/heads/main", head_ref="refs/heads/feature")
        self.assertEqual(self.service.get(Principal(), pull.id), pull)
        with self.assertRaises(PermissionDenied):self.service.comment(Principal(OUTSIDER), pull.id, body="Denied", expected_revision=1)

    def test_audit_failures_rollback_records_reviews_and_outbox(self):
        before = self.catalog.pending_jobs()
        original = Catalog._event
        def fail(catalog, kind, *args, **options):
            original(catalog, kind, *args, **options)
            if kind in (EventKind.PULL_CREATED, EventKind.PULL_REVIEWED):raise RuntimeError("injected audit failure")
        with patch.object(Catalog, "_event", fail), self.assertRaises(RuntimeError):self.create()
        self.assertFalse(self.service.list(self.owner, self.record.id))
        self.assertEqual(self.catalog.pending_jobs(), before)
        pull = self.create();before = self.catalog.pending_jobs()
        with patch.object(Catalog, "_event", fail), self.assertRaises(RuntimeError):self.approve(pull)
        self.assertFalse(self.service.reviews(self.owner, pull.id))
        self.assertEqual(self.catalog.pending_jobs(), before)

    def test_expected_revision_races_and_concurrent_numbering(self):
        pull = self.create()
        def change(method):
            with Catalog(self.catalog.path) as catalog:
                service = PullRequestService(catalog, self.backend, clock=lambda:11)
                try:return service.refresh(self.owner, pull.id, expected_revision=1, method=method).revision
                except CatalogConflict:return "conflict"
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(change, (MergeMethod.SQUASH, MergeMethod.NO_FF))), [2, "conflict"])
        def create(_):
            with Catalog(self.catalog.path) as catalog:
                return PullRequestService(catalog, self.backend, clock=lambda:12).create(self.owner, self.record.id,
                    title="Concurrent", base_ref="refs/heads/main", head_ref="refs/heads/feature").number
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(create, range(2))), [2, 3])

    def test_invalid_inputs_paging_discussion_limits_and_disabled_methods(self):
        for base_ref, head_ref in (("main", "refs/heads/feature"), ("refs/heads/main", "refs/heads/main"),
                                   ("refs/heads/main", "refs/tags/feature")):
            with self.assertRaises(ValueError):self.service.create(self.owner, self.record.id, title="Invalid", base_ref=base_ref, head_ref=head_ref)
        for title in ("", "x" * 257, "bad\0"):
            with self.assertRaises(ValueError):self.service.create(self.owner, self.record.id, title=title, base_ref="refs/heads/main", head_ref="refs/heads/feature")
        pull = self.create()
        with self.assertRaises(ValueError):self.service.list(self.owner, self.record.id, limit=True)
        with patch("gitcx.pull_requests.MAX_DISCUSSION", 1):
            self.service.comment(self.writer, pull.id, body="First", expected_revision=1)
            with self.assertRaises(CatalogConflict):self.service.comment(self.writer, pull.id, body="Second", expected_revision=1)
        MergePolicyService(self.catalog).configure(self.owner, self.record.id, allowed={MergeMethod.SQUASH}, default=MergeMethod.SQUASH, expected_version=0)
        with self.assertRaises(ValueError):self.create(method=MergeMethod.NO_FF)
        with self.assertRaises(ValueError):self.service.refresh(self.owner, pull.id, expected_revision=1)
        self.assertEqual(self.service.refresh(self.owner, pull.id, expected_revision=1, method=MergeMethod.SQUASH).method, MergeMethod.SQUASH)


if __name__ == "__main__":unittest.main()
