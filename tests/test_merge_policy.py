"""Merge settings use CAS, intersect rules and preserve the normal Git default."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gitcx import (AccessGrant, Catalog, CatalogConflict, MergeMethod, MergePolicyService,
                   MergeRule, MergeSettings, Permission, PermissionDenied, Principal, Slug)
from gitcx.catalog import EventKind
from test_permissions import OWNER, WRITER, OUTSIDER, REPO, repository


class MergePolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "catalog.sqlite3"
        self.catalog = Catalog(self.path);self.addCleanup(self.catalog.close)
        self.owner = Principal(OWNER)
        for i, user in enumerate((OWNER, WRITER, OUTSIDER)):
            self.catalog.create_account(user, Slug("user-" + str(i)), now=1)
        self.catalog.create_repository(self.owner, repository(), now=2)
        self.catalog.grant(self.owner, AccessGrant(REPO, WRITER, Permission.WRITE), now=2)
        self.service = MergePolicyService(self.catalog, clock=lambda:10)

    def test_default_methods_and_persisted_squash_configuration(self):
        settings = self.service.settings(self.owner, REPO)
        self.assertEqual(settings.default, MergeMethod.GIT_DEFAULT)
        self.assertEqual(settings.allowed, frozenset(MergeMethod))
        selected = self.service.configure(self.owner, REPO, allowed={MergeMethod.SQUASH, MergeMethod.FF_ONLY},
            default=MergeMethod.SQUASH, expected_version=0)
        self.assertEqual(selected.version, 1)
        with Catalog(self.path) as restarted:
            self.assertEqual(MergePolicyService(restarted).settings(self.owner, REPO), selected)
        with self.assertRaises(CatalogConflict):
            self.service.configure(self.owner, REPO, allowed={MergeMethod.SQUASH}, default=MergeMethod.SQUASH, expected_version=0)
        with self.assertRaises(ValueError):MergeSettings(REPO, allowed={MergeMethod.FF_ONLY}, default=MergeMethod.SQUASH)

    def test_exact_rules_cannot_relax_prefix_rules_or_linear_history(self):
        first = self.service.set_rule(self.owner, MergeRule(REPO, "refs/heads/*",
            allowed={MergeMethod.SQUASH, MergeMethod.GIT_DEFAULT}, linear_history=True), expected_version=0)
        second = self.service.set_rule(self.owner, MergeRule(REPO, "refs/heads/main"), expected_version=first.version)
        effective = self.service.effective(self.owner, REPO, "refs/heads/main")
        self.assertEqual(effective.allowed, frozenset({MergeMethod.SQUASH, MergeMethod.GIT_DEFAULT}))
        self.assertTrue(effective.linear_history)
        self.assertEqual(effective.default, MergeMethod.GIT_DEFAULT)
        disabled = self.service.set_rule(self.owner, MergeRule(REPO, "refs/heads/main", allowed=frozenset()), expected_version=second.version)
        self.assertFalse(self.service.effective(self.owner, REPO, "refs/heads/main").allowed)
        self.assertIsNone(self.service.effective(self.owner, REPO, "refs/heads/main").default)
        self.service.delete_rule(self.owner, REPO, "refs/heads/main", expected_version=disabled.version)
        self.assertEqual(len(self.service.rules(self.owner, REPO)), 1)

    def test_permissions_and_audit_failure_roll_back_policy_and_outbox(self):
        for actor in (Principal(WRITER), Principal(OUTSIDER), Principal()):
            with self.assertRaises(PermissionDenied):
                self.service.configure(actor, REPO, allowed={MergeMethod.SQUASH}, default=MergeMethod.SQUASH, expected_version=0)
        before = self.catalog.pending_jobs()
        original = Catalog._event
        def fail(catalog, kind, *args, **options):
            original(catalog, kind, *args, **options)
            if kind is EventKind.MERGE_POLICY_CHANGED:raise RuntimeError("interrupted policy audit")
        with patch.object(Catalog, "_event", fail), self.assertRaises(RuntimeError):
            self.service.set_rule(self.owner, MergeRule(REPO, "refs/heads/*"), expected_version=0)
        self.assertEqual(self.service.settings(self.owner, REPO).version, 0)
        self.assertFalse(self.service.rules(self.owner, REPO))
        self.assertEqual(self.catalog.pending_jobs(), before)

    def test_method_collections_patterns_and_boolean_inputs_are_bounded(self):
        for allowed in ("squash", ["squash"] * 5, {"rebase"}):
            with self.assertRaises((ValueError, TypeError)):MergeSettings(REPO, allowed=allowed)
        with self.assertRaises(ValueError):MergeRule(REPO, "refs/tags/*")
        with self.assertRaises(TypeError):MergeRule(REPO, "refs/heads/*", linear_history=1)
        for branch in ("main", "refs/heads/*", "refs/tags/release"):
            with self.assertRaises(ValueError):self.service.effective(self.owner, REPO, branch)


if __name__ == "__main__":unittest.main()
