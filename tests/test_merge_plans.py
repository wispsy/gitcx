"""Exact policy topology, immutable previews and bounded linear-history checks."""

from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from gitdx import BareMergeLimits, Blob, Commit, HistoryLimits, MergeRefused, ObjectLimitExceeded, PackWriteLimits, Tree, TreeEntry
from gitcx import (AccessGrant, Catalog, CatalogConflict, GitdxBackend, MergeMethod, MergePolicyService,
                   MergeRule, MergeService, Permission, PermissionDenied, Principal, PullRequestService,
                   RepositoryService, Slug, StorageId)
from test_permissions import OWNER, READER, WRITER, OUTSIDER, repository


IDENTITY = b"Fixture <fixture@example.invalid> 1 +0000"


def commit(repo, data, parents=()):
    blob = repo.objects.write(Blob(data).to_raw())
    tree = repo.objects.write(Tree((TreeEntry(0o100644, b"file", blob),), repo.object_format).to_raw())
    return repo.objects.write(Commit.create(tree, author=IDENTITY, committer=IDENTITY, message=b"fixture", parents=parents).to_raw())


class MergeFixture:
    def setUp(self):
        temporary = tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.catalog = Catalog(self.root/"catalog.sqlite3");self.addCleanup(self.catalog.close)
        self.owner, self.writer = Principal(OWNER), Principal(WRITER)
        for i, user in enumerate((OWNER, READER, WRITER, OUTSIDER)):
            self.catalog.create_account(user, Slug("user-"+str(i)), now=1)
        self.backend = GitdxBackend(self.root/"git");self.now = 10
        self.pulls = PullRequestService(self.catalog, self.backend, clock=lambda:self.now)
        self.merges = MergeService(self.catalog, self.backend, clock=lambda:self.now)
        self.record, self.repo, self.base, self.head = self.fixture()

    def fixture(self, format="sha256", *, divergent=False, id="6"*32):
        record = repository(id=id, slug=Slug("repo-"+id[0]), object_format=format, storage_id=StorageId.new())
        RepositoryService(self.catalog, self.backend).create(self.owner, record, now=2)
        for user, permission in ((WRITER, Permission.WRITE), (READER, Permission.READ)):
            self.catalog.grant(self.owner, AccessGrant(record.id, user, permission), now=3)
        repo = self.backend.open_repository(record.storage_id)
        root = commit(repo, b"one\ntwo\nthree\nfour\nfive\n")
        base = commit(repo, b"OURS\ntwo\nthree\nfour\nfive\n", (root,)) if divergent else root
        head = commit(repo, b"one\ntwo\nthree\nfour\nTHEIRS\n", (root,))
        repo.refs.update("refs/heads/main", base, expected=None)
        repo.refs.update("refs/heads/feature", head, expected=None)
        return record, repo, base, head

    def pull(self, method=MergeMethod.GIT_DEFAULT, record=None):
        return self.pulls.create(self.owner, (record or self.record).id, title="Integrate feature",
            base_ref="refs/heads/main", head_ref="refs/heads/feature", method=method)


class MergePlanTests(MergeFixture, unittest.TestCase):
    def test_all_policies_both_formats_are_stable_pure_and_have_exact_parents(self):
        for i, (format, divergent) in enumerate((("sha256",False),("sha256",True),("sha1",False),("sha1",True))):
            record, repo, base, head = self.fixture(format, divergent=divergent, id=f"{i+7:x}"*32)
            before = {str(p.relative_to(repo.git_dir)):p.read_bytes() for p in repo.git_dir.rglob("*") if p.is_file()}
            for method in MergeMethod:
                pull = self.pull(method, record)
                with patch.dict(os.environ, PATH=""), patch("subprocess.Popen", side_effect=AssertionError("runtime helper")):
                    if divergent and method is MergeMethod.FF_ONLY:
                        with self.assertRaises(MergeRefused):self.merges.prepare(self.owner, pull.id, expected_revision=1)
                        continue
                    checked = self.merges.prepare(self.owner, pull.id, expected_revision=1)
                    self.assertEqual(checked, self.merges.prepare(Principal(READER), pull.id, expected_revision=1))
                    self.assertEqual(checked.fingerprint, self.merges.prepare(self.owner, pull.id, expected_revision=1).fingerprint)
                expected = (base,) if method is MergeMethod.SQUASH else (base,head) if divergent or method is MergeMethod.NO_FF else (base,)
                self.assertEqual(checked.commit.parents, expected)
                self.assertEqual((checked.prepared.plan.base,checked.prepared.plan.head), (base,head))
            self.assertEqual(before, {str(p.relative_to(repo.git_dir)):p.read_bytes() for p in repo.git_dir.rglob("*") if p.is_file()})

    def test_stale_tips_revisions_permissions_and_changed_method_policy_refuse(self):
        pull = self.pull()
        with patch.object(self.backend,"open_repository",side_effect=AssertionError("storage before authorization")):
            with self.assertRaises(PermissionDenied):self.merges.prepare(Principal(OUTSIDER), pull.id, expected_revision=1)
        with self.assertRaises(CatalogConflict):self.merges.prepare(self.owner,pull.id,expected_revision=True)
        MergePolicyService(self.catalog).configure(self.owner,self.record.id,allowed={MergeMethod.SQUASH},default=MergeMethod.SQUASH,expected_version=0)
        with self.assertRaises(CatalogConflict):self.merges.prepare(self.owner,pull.id,expected_revision=1)
        pull = self.pulls.refresh(self.owner,pull.id,expected_revision=1,method=MergeMethod.SQUASH)
        self.repo.refs.update("refs/heads/feature",self.base,expected=self.head)
        with self.assertRaises(CatalogConflict):self.merges.prepare(self.owner,pull.id,expected_revision=pull.revision)

    def test_linear_history_uses_actual_topology_including_interior_merges(self):
        policy=MergePolicyService(self.catalog)
        policy.set_rule(self.owner,MergeRule(self.record.id,"refs/heads/main",linear_history=True),expected_version=0)
        pull=self.pull(MergeMethod.GIT_DEFAULT)
        self.merges.prepare(self.owner,pull.id,expected_revision=1)
        other=commit(self.repo,b"other\n",(self.base,))
        merged=commit(self.repo,b"merged\n",(self.head,other))
        tip=commit(self.repo,b"after merge\n",(merged,))
        self.repo.refs.update("refs/heads/feature",tip,expected=self.head)
        pull=self.pulls.refresh(self.owner,pull.id,expected_revision=1)
        with self.assertRaises(CatalogConflict):self.merges.prepare(self.owner,pull.id,expected_revision=pull.revision)
        pull=self.pulls.refresh(self.owner,pull.id,expected_revision=pull.revision,method=MergeMethod.SQUASH)
        self.assertEqual(self.merges.prepare(self.owner,pull.id,expected_revision=pull.revision).commit.parents,(self.base,))

    def test_linear_policy_history_budget_and_divergent_default_refuse(self):
        policy=MergePolicyService(self.catalog)
        policy.set_rule(self.owner,MergeRule(self.record.id,"refs/heads/main",linear_history=True),expected_version=0)
        pull=self.pull()
        bounded=MergeService(self.catalog,self.backend,history_limits=HistoryLimits(max_commits=1))
        with self.assertRaises(ObjectLimitExceeded):bounded.prepare(self.owner,pull.id,expected_revision=1)
        newer=commit(self.repo,b"OURS\ntwo\nthree\nfour\nfive\n",(self.base,))
        self.repo.refs.update("refs/heads/main",newer,expected=self.base)
        pull=self.pulls.refresh(self.owner,pull.id,expected_revision=1)
        with self.assertRaises(CatalogConflict):self.merges.prepare(self.owner,pull.id,expected_revision=pull.revision)

    def test_already_integrated_preview_is_an_explicit_noop(self):
        self.repo.refs.update("refs/heads/main",self.head,expected=self.base)
        pull=self.pull()
        checked=self.merges.prepare(self.owner,pull.id,expected_revision=1)
        self.assertEqual(checked.prepared.plan.state,"up-to-date")
        self.assertEqual(checked.prepared.target,self.head)

    def test_conflicts_and_pack_budgets_refuse_without_publication(self):
        pull=self.pull()
        bounded=MergeService(self.catalog,self.backend,limits=BareMergeLimits(pack=PackWriteLimits(max_objects=1)))
        with self.assertRaises(ObjectLimitExceeded):bounded.prepare(self.owner,pull.id,expected_revision=1)
        base=commit(self.repo,b"ours\n",(self.base,));head=commit(self.repo,b"theirs\n",(self.base,))
        self.repo.refs.update("refs/heads/main",base,expected=self.base)
        self.repo.refs.update("refs/heads/feature",head,expected=self.head)
        pull=self.pulls.refresh(self.owner,pull.id,expected_revision=1)
        with self.assertRaises(MergeRefused):self.merges.prepare(self.owner,pull.id,expected_revision=pull.revision)
        self.assertEqual(self.repo.refs.read("refs/heads/main").oid,base)
