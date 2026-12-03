"""Bounded checked proposals; Gitdx owns merge algorithms and native objects."""

from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import time

from gitdx import (BareMergeLimits, Commit, HistoryLimits, IngestionProfile, PackFile, PackIndex,
                   PreparedMerge, PushCommand, ReceiveInterrupted, ReceiveLimits, ReceivePolicy,
                   ReceiveRejected, ReceiveState, RefConflict, RefTransactionState, TransferCancelled)

from .authentication import TokenAuth
from .catalog import CatalogConflict, EventKind, page
from .domain import Action, identifier
from .permissions import PermissionDenied
from .pull_requests import PullRequest, PullRequestService, PullState
from .receive import default_receive_limits, preflight_receive
from .ref_policy import RefPolicyService, RefReason
from .operations import managed_operation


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
    def __init__(self, catalog, backend, *, limits=None, history_limits=None, receive_limits=None, clock=time.time):
        self.catalog, self.backend, self.clock = catalog, backend, clock
        self.history_limits = history_limits or HistoryLimits(max_commits=10_000, max_bytes=8*1024*1024)
        self.receive_limits = receive_limits or default_receive_limits()
        selected = BareMergeLimits()
        if not isinstance(self.receive_limits, ReceiveLimits):raise TypeError("select ReceiveLimits")
        wire = self.receive_limits.transfer.max_wire_bytes
        self.limits = limits or replace(selected,
            merge=replace(selected.merge, checkout=replace(selected.merge.checkout,
                max_bytes=min(selected.merge.checkout.max_bytes,wire),
                max_file_bytes=min(selected.merge.checkout.max_file_bytes,wire))),
            pack=replace(selected.pack,max_bytes=min(selected.pack.max_bytes,wire),
                max_object_bytes=min(selected.pack.max_object_bytes,wire),
                max_pack_bytes=min(selected.pack.max_pack_bytes,wire)))
        if (not isinstance(self.limits, BareMergeLimits) or not isinstance(self.history_limits, HistoryLimits)
                or not isinstance(self.receive_limits, ReceiveLimits) or not callable(clock)):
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
        with self.catalog.transaction():
            self._current(actor, pull_id, expected_revision)
        return CheckedMerge(pull, prepared)

    def _checks(self, actor, checked):
        actor = TokenAuth(self.catalog).revalidate(actor, now=int(self.clock()))
        record = self.catalog.get_repository(actor, checked.pull.repository_id, action=Action.WRITE)
        pull, _ = self._current(actor, checked.pull.id, checked.pull.revision)
        if pull != checked.pull:raise CatalogConflict("checked proposal changed")
        summary = self.pulls.review_summary(actor, pull.id)
        rules = self.catalog.branch_policy(actor, record.id).rules
        if summary.changes_requested:raise CatalogConflict("a current review requests changes")
        if any(r.require_review and r.matches(pull.base_ref) for r in rules) and not summary.approvals:
            raise CatalogConflict("a fresh approval is required")
        return actor, record

    def operation(self, actor, operation_id):
        identifier(operation_id)
        with self.catalog.transaction():
            actor = TokenAuth(self.catalog).revalidate(actor, now=int(self.clock()))
            row = self.catalog._connection.execute("SELECT m.*,r.actor_id,r.created_at,r.status,r.commands,r.result FROM pull_merges m JOIN receive_operations r ON r.id=m.operation_id WHERE m.operation_id=?", (operation_id,)).fetchone()
            if row is None:raise PermissionDenied("merge operation not found or permission denied")
            self.catalog.get_repository(actor, row["repository_id"])
            value = dict(row)
            for field in ("commands", "parents", "result"):
                value[field] = json.loads(value[field]) if value[field] is not None else None
            value["active"] = bool(value["active"])
            return value

    def operations(self, actor, pull_id, *, limit=50, after=""):
        page(limit,0)
        if after:identifier(after)
        with self.catalog.transaction():
            self.pulls.get(actor,pull_id)
            rows=self.catalog._connection.execute("SELECT operation_id FROM pull_merges WHERE pull_id=? AND operation_id>? ORDER BY operation_id LIMIT ?",(pull_id,after,limit)).fetchall()
            return tuple(self.operation(actor,row[0]) for row in rows)

    def _finish(self, operation_id, result):
        now = int(self.clock())
        with self.catalog.transaction():
            row = self.catalog._connection.execute("SELECT m.*,r.status FROM pull_merges m JOIN receive_operations r ON r.id=m.operation_id WHERE operation_id=?", (operation_id,)).fetchone()
            if row["status"] == "completed" and not row["active"]:
                if any(o["state"] != "accepted" for o in result["outcomes"]):
                    raise CatalogConflict("recovery contradicts a completed merge")
                self.catalog._connection.execute("UPDATE receive_operations SET result=? WHERE id=?", (json.dumps(result,sort_keys=True),operation_id))
                return
            self.catalog._finish_receive(operation_id, result, now=now)
            status = self.catalog._connection.execute("SELECT status FROM receive_operations WHERE id=?", (operation_id,)).fetchone()[0]
            if status == "completed":
                changed = self.catalog._connection.execute("UPDATE pull_requests SET state='merged',revision=revision+1,updated_at=? WHERE id=? AND revision=? AND state='open'", (now,row["pull_id"],row["revision"])).rowcount
                if not changed:raise CatalogConflict("merge request state changed before completion")
                actor = self.catalog._connection.execute("SELECT actor_id FROM receive_operations WHERE id=?", (operation_id,)).fetchone()[0]
                self.catalog._event(EventKind.PULL_MERGED, actor, row["repository_id"], now, job_kind="repository.index")
            self.catalog._connection.execute("UPDATE pull_merges SET active=? WHERE operation_id=?", (int(status in ("prepared","unknown")),operation_id))

    def _summary(self, checked, result):
        command = PushCommand(checked.pull.base_ref.encode("ascii"), checked.pull.base, checked.prepared.target)
        transaction = result.ref_transaction
        exact = len(result.outcomes) == 1 and result.outcomes[0].command == command
        accepted = (exact and result.unpack_ok and result.outcomes[0].state is ReceiveState.ACCEPTED and transaction is not None
            and transaction.state is RefTransactionState.COMMITTED and len(transaction.changes) == 1
            and transaction.changes[0].name == checked.pull.base_ref
            and transaction.changes[0].expected == checked.pull.base and transaction.changes[0].new == checked.prepared.target)
        state = "accepted" if accepted else "rejected" if exact and result.outcomes[0].state is ReceiveState.REJECTED else "unknown"
        return {"unpack_ok": result.unpack_ok, "atomic": result.atomic,
            "cleanup_pending": result.cleanup_pending, "cleanup_error": bool(result.cleanup_error),
            "ref_transaction": None if transaction is None else {"id":transaction.transaction_id,
                "state":transaction.state.value,"journal_pending":transaction.journal_pending},
            "outcomes":[{"name":checked.pull.base_ref,"state":state}]}

    @managed_operation("merge", reserve=lambda self:self.receive_limits.filesystem.max_reserved_bytes)
    def publish(self, actor, checked, *, cancel=None):
        if not isinstance(checked, CheckedMerge):raise TypeError("select a CheckedMerge")
        if self.catalog._connection.in_transaction:
            raise CatalogConflict("checked publication must own its catalog transaction boundaries")
        with self.catalog.transaction():actor, initial_record = self._checks(actor, checked)
        canonical = self.prepare(actor, checked.pull.id, expected_revision=checked.pull.revision)
        if canonical != checked:raise CatalogConflict("checked merge differs from the canonical proposal")
        with self.catalog.transaction():
            actor, record = self._checks(actor, checked)
            if record != initial_record:raise CatalogConflict("repository changed while preparing publication")
            if checked.prepared.plan.state == "up-to-date":raise CatalogConflict("head is already integrated; close the request explicitly")
            repo = self.backend.open_repository(record.storage_id)
            preflight_receive(record, repo, self.receive_limits)
            command = PushCommand(checked.pull.base_ref.encode("ascii"), checked.pull.base, checked.prepared.target)
            operation_id = self.catalog._prepare_receive(actor, record, (command,), now=int(self.clock()))
            self.catalog._connection.execute("INSERT INTO pull_merges VALUES(?,?,?,?,?,?,?,?,?,1)",
                (operation_id,checked.pull.id,record.id,checked.pull.revision,checked.pull.method.value,
                 checked.fingerprint,checked.prepared.target.hex,checked.commit.tree.hex,
                 json.dumps([p.hex for p in checked.commit.parents])))
        policy_service = RefPolicyService(self.catalog, self.backend)
        policy_refused = False

        @contextmanager
        def publication_guard(view, commands):
            nonlocal policy_refused
            with self.catalog.transaction():
                try:
                    _, current = self._checks(actor, checked)
                    if current != record:raise CatalogConflict("repository changed before publication")
                except Exception:
                    policy_refused = True
                    raise
                yield

        def ref_check(view, command):
            try:
                self._checks(actor, checked)
                decision = policy_service.evaluate_receive(actor, record, repo, (command,), view,
                    expected_version=checked.pull.ref_policy_version, now=int(self.clock())).decisions[0]
                # Only the checked publication path can satisfy review policy.
                # Every other ref protection remains the shared engine-overlay decision.
                return None if decision.allowed or decision.reason is RefReason.REVIEW_REQUIRED else decision.reason.value.encode("ascii")
            except Exception:return b"checked-policy-refused"

        policy = ReceivePolicy(ingestion=IngestionProfile.UNTRUSTED, ref_check=ref_check, publication_guard=publication_guard)
        try:
            try:
                result = repo.publish_bare_merge(checked.prepared, base_ref=checked.pull.base_ref,
                    head_ref=checked.pull.head_ref, policy=policy, limits=self.receive_limits, cancel=cancel)
            except (ReceiveInterrupted, ReceiveRejected) as error:result = error.result
            summary = self._summary(checked, result)
            if policy_refused and result.ref_transaction is None:
                summary["outcomes"][0]["state"] = "rejected"
        except (TransferCancelled, RefConflict):
            summary = {"outcomes":[{"name":checked.pull.base_ref,"state":"rejected"}],"ref_transaction":None}
        except Exception:
            summary = {"outcomes":[{"name":checked.pull.base_ref,"state":"rejected" if policy_refused else "unknown"}],"ref_transaction":None}
        self._complete(operation_id,summary)
        # Reading the recorded outcome refreshes credential and read access.
        return self.operation(actor, operation_id)

    def _complete(self,operation_id,summary):
        try:self._finish(operation_id, summary)
        except Exception:
            # The Git write cannot be rolled back by a failed SQLite commit.
            # Retain its observed receipt separately when the catalog is usable.
            unknown = {"outcomes":[{"name":summary["outcomes"][0]["name"],"state":"unknown"}], "observed":summary,
                       "ref_transaction":summary.get("ref_transaction")}
            with self.catalog.transaction():self.catalog._finish_receive(operation_id, unknown, now=int(self.clock()))

    @managed_operation("merge-recovery", reserve=lambda self:self.receive_limits.filesystem.max_reserved_bytes)
    def recover(self, actor, operation_id, *, cancel=None):
        """Administer repository journal recovery; tie only the matching receipt."""
        if self.catalog._connection.in_transaction:
            raise CatalogConflict("checked recovery must own its catalog transaction boundaries")
        with self.catalog.transaction():
            actor = TokenAuth(self.catalog).revalidate(actor, now=int(self.clock()))
            operation = self.operation(actor, operation_id)
            record = self.catalog.get_repository(actor, operation["repository_id"], action=Action.ADMIN)
            repo = self.backend.open_repository(record.storage_id)
            preflight_receive(record, repo, self.receive_limits)
            summary = operation["result"] or {}
            summary = summary.get("observed", summary)
            transaction = summary.get("ref_transaction")
            if transaction is None:raise CatalogConflict("no tied Git receipt; owner reconciliation is required")
            if transaction["journal_pending"]:
                recovered = repo.recover_receive(ingestion=IngestionProfile.UNTRUSTED, limits=self.receive_limits, cancel=cancel)
                if recovered is not None:
                    if recovered.transaction_id != transaction["id"]:raise CatalogConflict("recovered journal belongs to another operation")
                    transaction = {"id":recovered.transaction_id,"state":recovered.state.value,"journal_pending":recovered.journal_pending}
                elif transaction["state"] != "committed":
                    raise CatalogConflict("Git outcome remains unknown after journal retirement")
            state = "accepted" if transaction["state"] == "committed" else "rejected" if transaction["state"] == "rolled-back" else "unknown"
            summary = {**summary,"ref_transaction":transaction,"outcomes":[{"name":operation["commands"][0][0],"state":state}]}
        self._complete(operation_id,summary)
        return self.operation(actor, operation_id)
