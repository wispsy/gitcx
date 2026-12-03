"""Bounded checked proposals; Gitdx owns merge algorithms and native objects."""

from dataclasses import asdict, dataclass
import hashlib
import json
import time

from gitdx import BareMergeLimits, Commit, HistoryLimits, PackFile, PackIndex, PreparedMerge

from .catalog import CatalogConflict
from .pull_requests import PullRequest, PullRequestService, PullState


@dataclass(frozen=True, slots=True)
class CheckedMerge:
    pull: PullRequest
    prepared: PreparedMerge

    @property
    def commit(self):
        bundle = self.prepared.bundle
        pack = PackFile(bundle.pack, PackIndex.from_bytes(bundle.index, bundle.format))
        return Commit.from_bytes(pack.read(self.prepared.target).data, bundle.format)

    @property
    def fingerprint(self):
        snapshot = asdict(self.pull)
        snapshot.update(base=self.pull.base.hex, head=self.pull.head.hex)
        digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode("utf-8"))
        digest.update(self.prepared.bundle.pack)
        return digest.hexdigest()


class MergeService:
    def __init__(self, catalog, backend, *, limits=None, history_limits=None, clock=time.time):
        self.catalog, self.backend, self.clock = catalog, backend, clock
        self.limits = limits or BareMergeLimits()
        self.history_limits = history_limits or HistoryLimits(max_commits=10_000, max_bytes=8*1024*1024)
        if not isinstance(self.limits, BareMergeLimits) or not isinstance(self.history_limits, HistoryLimits) or not callable(clock):
            raise TypeError("select typed merge/history limits and a callable clock")
        self.pulls = PullRequestService(catalog, backend, clock=clock)

    def _current(self, actor, pull_id, expected_revision):
        pull = self.pulls.get(actor, pull_id)
        self.pulls._expected(self.pulls._row(pull_id), expected_revision)
        if pull.state is not PullState.OPEN:raise CatalogConflict("merge requires an open pull request")
        if not self.pulls._fresh(actor, pull):raise CatalogConflict("refresh the stale pull request before merging")
        policy = self.pulls.policy.effective(actor, pull.repository_id, pull.base_ref)
        if pull.method not in policy.allowed:raise CatalogConflict("selected merge method is disabled")
        return pull, policy

    def _linear(self, repo, prepared):
        plan = prepared.plan
        if plan.target is None:
            if len(plan.parents) > 1:raise CatalogConflict("result violates linear history")
            return
        # Use the engine's bounded history query, including interior merge
        # commits newly introduced by a fast-forward, not only its final tip.
        existing = {entry.oid for entry in repo.walk_history((plan.base,), limits=self.history_limits)}
        for entry in repo.walk_history((prepared.target,), limits=self.history_limits):
            if entry.oid not in existing and len(entry.commit.parents) > 1:
                raise CatalogConflict("fast-forward would introduce non-linear history")

    def prepare(self, actor, pull_id, *, expected_revision):
        """Preview the exact target; this neither authorizes nor performs a write."""
        with self.catalog.transaction():
            pull, policy = self._current(actor, pull_id, expected_revision)
            record = self.catalog.get_repository(actor, pull.repository_id)
            repo = self.backend.open_repository(record.storage_id)
            plan = repo.plan_bare_merge(pull.base, pull.head, method=pull.method.value, limits=self.limits)
            # Service-owned attribution is stable for the reviewed revision.
            # Original authors/signatures are never claimed for a new commit.
            identity = b"Gitcx <gitcx@localhost> " + str(pull.updated_at).encode("ascii") + b" +0000"
            message = (f"Merge pull request #{pull.number}: {pull.title}\n\nMethod: {pull.method.value}\n").encode("utf-8")
            prepared = repo.prepare_bare_merge(plan, author=identity, committer=identity, message=message)
            if policy.linear_history:self._linear(repo, prepared)
            self._current(actor, pull_id, expected_revision)
            return CheckedMerge(pull, prepared)
