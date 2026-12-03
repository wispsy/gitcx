"""Audited collaboration snapshots; native Git refs remain authoritative."""

from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
import time
import uuid

from gitdx import DirectRef, InvalidRef, ObjectFormat, ObjectId
from gitdx.names import validate_refname

from .authentication import TokenAuth
from .browsing import BrowserLimits, BrowserNotFound, BrowserService, BrowserSnapshot
from .catalog import CatalogConflict, EventKind, page, timestamp
from .domain import Action, Principal, identifier
from .merge_policy import MergeMethod, MergePolicyService
from .permissions import PermissionDenied


MAX_DISCUSSION = 1000


class PullState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    MERGED = "merged"


class ReviewDecision(StrEnum):
    APPROVE = "approve"
    REQUEST_CHANGES = "request-changes"
    COMMENT = "comment"


def branch_ref(value):
    if not isinstance(value, str) or not value.startswith("refs/heads/") or len(value) > 1024:
        raise ValueError("select a full branch ref")
    try:validate_refname(value)
    except InvalidRef as error:raise ValueError("invalid branch ref") from error
    return value


def text(value, maximum, *, required=False):
    if not isinstance(value, str) or len(value.encode("utf-8")) > maximum or "\0" in value:
        raise ValueError("discussion text exceeds its limit or contains NUL")
    if required and not value.strip():raise ValueError("discussion text must not be empty")
    return value


@dataclass(frozen=True, slots=True)
class PullRequest:
    id: str
    repository_id: str
    number: int
    author_id: str
    title: str
    body: str
    base_ref: str
    head_ref: str
    base: ObjectId
    head: ObjectId
    method: MergeMethod
    state: PullState
    revision: int
    ref_policy_version: int
    merge_policy_version: int
    created_at: int
    updated_at: int


@dataclass(frozen=True, slots=True)
class PullComment:
    sequence: int
    id: str
    pull_id: str
    author_id: str
    revision: int
    body: str
    created_at: int


@dataclass(frozen=True, slots=True)
class PullReview:
    sequence: int
    id: str
    pull_id: str
    author_id: str
    revision: int
    decision: ReviewDecision
    body: str
    created_at: int


@dataclass(frozen=True, slots=True)
class ReviewSummary:
    approvals: frozenset[str]
    changes_requested: frozenset[str]


@dataclass(frozen=True, slots=True)
class PullComparison:
    pull: PullRequest
    snapshot: BrowserSnapshot
    stale: bool


class PullRequestService:
    """Persist reviewed proposals without treating snapshots as writable refs.

    This foundation never publishes Git refs or marks a request merged. A checked
    publication service must revalidate current refs, policies and reviews under
    the catalog/ref publication boundary.
    """

    def __init__(self, catalog, backend, *, limits=None, clock=time.time):
        self.catalog, self.backend, self.clock = catalog, backend, clock
        self.limits = limits or BrowserLimits()
        if not isinstance(self.limits, BrowserLimits) or not callable(clock):
            raise TypeError("select browser limits and a callable clock")
        self.browser = BrowserService(catalog, backend, limits=self.limits, clock=clock)
        self.policy = MergePolicyService(catalog, clock=clock)

    @contextmanager
    def _authorized(self, actor, repository_id, action=Action.READ):
        with self.catalog.transaction():
            actor = TokenAuth(self.catalog).revalidate(actor, now=int(self.clock()))
            record = self.catalog.get_repository(actor, repository_id, action=action)
            if self.catalog.provisioning_state(record.id) != "ready":
                raise PermissionDenied("repository not found or permission denied")
            if action is not Action.READ:self.catalog._user(actor.user_id)
            yield actor, record
            TokenAuth(self.catalog).revalidate(actor, now=int(self.clock()))

    def _row(self, pull_id):
        identifier(pull_id)
        row = self.catalog._connection.execute("SELECT * FROM pull_requests WHERE id=?", (pull_id,)).fetchone()
        if row is None:raise PermissionDenied("pull request not found or permission denied")
        return row

    def _record(self, row, record):
        format = ObjectFormat(record.object_format)
        return PullRequest(row["id"], row["repository_id"], row["number"], row["author_id"], row["title"], row["body"],
            row["base_ref"], row["head_ref"], ObjectId(row["base_oid"], format), ObjectId(row["head_oid"], format),
            MergeMethod(row["method"]), PullState(row["state"]), row["revision"], row["ref_policy_version"],
            row["merge_policy_version"], row["created_at"], row["updated_at"])

    def _ref_version(self, repository_id):
        row = self.catalog._connection.execute("SELECT version FROM ref_policy_versions WHERE repository_id=?", (repository_id,)).fetchone()
        return row[0] if row else 0

    def _tips(self, actor, repository_id, base_ref, head_ref):
        branch_ref(base_ref);branch_ref(head_ref)
        if base_ref.casefold() == head_ref.casefold():raise ValueError("select distinct base and head branches")
        with self.browser._open(actor, repository_id) as (_, repo):
            selected = []
            for name in (base_ref, head_ref):
                ref = repo.refs.read(name)
                if not isinstance(ref, DirectRef):raise BrowserNotFound("selected branch is missing or symbolic")
                oid, _ = self.browser._commit(repo, ref.oid.hex)
                selected.append(oid)
            return tuple(selected)

    def _snapshot(self, actor, record, base_ref, head_ref, method):
        branch_ref(base_ref);branch_ref(head_ref)
        effective = self.policy.effective(actor, record.id, base_ref)
        selected = effective.default if method is None else MergeMethod(method)
        if selected is None or selected not in effective.allowed:
            raise ValueError("select a merge method permitted for the destination")
        base, head = self._tips(actor, record.id, base_ref, head_ref)
        return base, head, selected, self._ref_version(record.id), effective.version

    def get(self, actor, pull_id):
        with self.catalog.transaction():
            row = self._row(pull_id)
            with self._authorized(actor, row["repository_id"]) as (_, record):
                return self._record(row, record)

    def list(self, actor, repository_id, *, limit=50, after=0):
        page(limit, after)
        with self._authorized(actor, repository_id) as (_, record):
            rows = self.catalog._connection.execute("SELECT * FROM pull_requests WHERE repository_id=? AND number>? ORDER BY number LIMIT ?",
                (repository_id, after, limit)).fetchall()
            return tuple(self._record(row, record) for row in rows)

    def create(self, actor, repository_id, *, title, body="", base_ref, head_ref, method=None):
        text(title, 256, required=True);text(body, 64 * 1024)
        now = int(self.clock());timestamp(now)
        with self._authorized(actor, repository_id, Action.WRITE) as (actor, record):
            base, head, selected, ref_version, merge_version = self._snapshot(actor, record, base_ref, head_ref, method)
            number = self.catalog._connection.execute("SELECT COALESCE(MAX(number),0)+1 FROM pull_requests WHERE repository_id=?", (record.id,)).fetchone()[0]
            pull_id = uuid.uuid4().hex
            self.catalog._connection.execute("INSERT INTO pull_requests VALUES(?,?,?,?,?,?,?,?,?,?,?,'open',1,?,?,?,?)",
                (pull_id, record.id, number, actor.user_id, title, body, base_ref, head_ref, base.hex, head.hex,
                 selected.value, ref_version, merge_version, now, now))
            self.catalog._event(EventKind.PULL_CREATED, actor.user_id, record.id, now)
            return self._record(self._row(pull_id), record)

    def _expected(self, row, expected_revision):
        if type(expected_revision) is not int or expected_revision != row["revision"]:
            raise CatalogConflict("pull request revision changed")
        if expected_revision >= 0x7ffffffffffffffe:raise CatalogConflict("pull request revision limit reached")

    def _editable(self, row):
        if self.catalog._connection.execute("SELECT 1 FROM pull_merges WHERE pull_id=? AND active=1", (row["id"],)).fetchone():
            raise CatalogConflict("resolve the pending merge outcome before changing the request")

    def refresh(self, actor, pull_id, *, expected_revision, method=None):
        now = int(self.clock());timestamp(now)
        with self.catalog.transaction():
            row = self._row(pull_id)
            with self._authorized(actor, row["repository_id"], Action.WRITE) as (actor, record):
                self._expected(row, expected_revision)
                self._editable(row)
                if row["state"] != "open":raise CatalogConflict("refresh requires an open pull request")
                values = self._snapshot(actor, record, row["base_ref"], row["head_ref"], row["method"] if method is None else method)
                base, head, selected, ref_version, merge_version = values
                previous = (row["base_oid"], row["head_oid"], row["method"], row["ref_policy_version"], row["merge_policy_version"])
                current = (base.hex, head.hex, selected.value, ref_version, merge_version)
                if current != previous:
                    self.catalog._connection.execute("UPDATE pull_requests SET base_oid=?,head_oid=?,method=?,ref_policy_version=?,merge_policy_version=?,revision=revision+1,updated_at=? WHERE id=?",
                        (*current, now, pull_id))
                    self.catalog._event(EventKind.PULL_REFRESHED, actor.user_id, record.id, now)
                return self._record(self._row(pull_id), record)

    def set_open(self, actor, pull_id, *, open, expected_revision):
        if type(open) is not bool:raise TypeError("open selection must be boolean")
        now = int(self.clock());timestamp(now)
        with self.catalog.transaction():
            row = self._row(pull_id)
            with self._authorized(actor, row["repository_id"], Action.WRITE) as (actor, record):
                self._expected(row, expected_revision)
                self._editable(row)
                if row["state"] == "merged":raise CatalogConflict("merged requests cannot be reopened")
                wanted = "open" if open else "closed"
                if row["state"] == wanted:return self._record(row, record)
                if open:
                    base, head, selected, ref_version, merge_version = self._snapshot(actor, record,
                        row["base_ref"], row["head_ref"], row["method"])
                    self.catalog._connection.execute("UPDATE pull_requests SET base_oid=?,head_oid=?,method=?,ref_policy_version=?,merge_policy_version=? WHERE id=?",
                        (base.hex, head.hex, selected.value, ref_version, merge_version, pull_id))
                self.catalog._connection.execute("UPDATE pull_requests SET state=?,revision=revision+1,updated_at=? WHERE id=?", (wanted, now, pull_id))
                self.catalog._event(EventKind.PULL_REOPENED if open else EventKind.PULL_CLOSED, actor.user_id, record.id, now)
                return self._record(self._row(pull_id), record)

    def _discussion(self, actor, pull_id, *, body, expected_revision, decision=None):
        text(body, 64 * 1024, required=decision is None)
        selected = ReviewDecision(decision) if decision is not None else None
        now = int(self.clock());timestamp(now)
        with self.catalog.transaction():
            row = self._row(pull_id)
            with self._authorized(actor, row["repository_id"], Action.WRITE) as (actor, _):
                self._expected(row, expected_revision)
                if selected is not None:
                    if row["state"] != "open":raise CatalogConflict("reviews require an open pull request")
                    if selected is not ReviewDecision.COMMENT and actor.user_id == row["author_id"]:
                        raise PermissionDenied("authors cannot approve or block their own request")
                    base, head = self._tips(actor, row["repository_id"], row["base_ref"], row["head_ref"])
                    settings = self.policy.settings(actor, row["repository_id"])
                    if ((base.hex, head.hex, self._ref_version(row["repository_id"]), settings.version) !=
                            (row["base_oid"], row["head_oid"], row["ref_policy_version"], row["merge_policy_version"])):
                        raise CatalogConflict("refresh stale comparison before reviewing")
                table = "pull_reviews" if selected is not None else "pull_comments"
                count = self.catalog._connection.execute(f"SELECT count(*) FROM {table} WHERE pull_id=?", (pull_id,)).fetchone()[0]
                if count >= MAX_DISCUSSION:raise CatalogConflict("discussion count limit reached")
                item_id = uuid.uuid4().hex
                if selected is None:
                    self.catalog._connection.execute("INSERT INTO pull_comments(id,pull_id,author_id,revision,body,created_at) VALUES(?,?,?,?,?,?)",
                        (item_id, pull_id, actor.user_id, row["revision"], body, now))
                else:
                    self.catalog._connection.execute("INSERT INTO pull_reviews(id,pull_id,author_id,revision,decision,body,created_at) VALUES(?,?,?,?,?,?,?)",
                        (item_id, pull_id, actor.user_id, row["revision"], selected.value, body, now))
                self.catalog._event(EventKind.PULL_REVIEWED if selected is not None else EventKind.PULL_COMMENTED,
                    actor.user_id, row["repository_id"], now)
                result = self.catalog._connection.execute(f"SELECT * FROM {table} WHERE id=?", (item_id,)).fetchone()
                return self._review(result) if selected is not None else PullComment(*result)

    def comment(self, actor, pull_id, *, body, expected_revision):
        return self._discussion(actor, pull_id, body=body, expected_revision=expected_revision)

    def review(self, actor, pull_id, *, decision, body="", expected_revision):
        return self._discussion(actor, pull_id, body=body, expected_revision=expected_revision, decision=decision)

    def _review(self, row):
        return PullReview(row["sequence"], row["id"], row["pull_id"], row["author_id"], row["revision"],
            ReviewDecision(row["decision"]), row["body"], row["created_at"])

    def comments(self, actor, pull_id, *, limit=50, after=0):
        page(limit, after)
        with self.catalog.transaction():
            pull = self.get(actor, pull_id)
            rows = self.catalog._connection.execute("SELECT * FROM pull_comments WHERE pull_id=? AND sequence>? ORDER BY sequence LIMIT ?",
                (pull.id, after, limit)).fetchall()
            return tuple(PullComment(*r) for r in rows)

    def reviews(self, actor, pull_id, *, limit=50, after=0):
        page(limit, after)
        with self.catalog.transaction():
            pull = self.get(actor, pull_id)
            rows = self.catalog._connection.execute("SELECT * FROM pull_reviews WHERE pull_id=? AND sequence>? ORDER BY sequence LIMIT ?",
                (pull.id, after, limit)).fetchall()
            return tuple(self._review(r) for r in rows)

    def review_summary(self, actor, pull_id):
        with self.catalog.transaction():
            pull = self.get(actor, pull_id)
            if pull.state is not PullState.OPEN or not self._fresh(actor, pull):
                return ReviewSummary(frozenset(), frozenset())
            rows = self.catalog._connection.execute("SELECT r.* FROM pull_reviews r JOIN (SELECT MAX(sequence) AS sequence FROM pull_reviews WHERE pull_id=? AND revision=? AND decision!='comment' GROUP BY author_id) latest ON latest.sequence=r.sequence ORDER BY r.sequence LIMIT ?",
                (pull.id, pull.revision, MAX_DISCUSSION + 1)).fetchall()
            if len(rows) > MAX_DISCUSSION:raise CatalogConflict("review summary exceeds its limit")
            approved, requested = set(), set()
            for row in rows:
                if row["author_id"] == pull.author_id:continue
                try:self.catalog.get_repository(Principal(row["author_id"]), pull.repository_id, action=Action.WRITE)
                except PermissionDenied:continue
                (approved if row["decision"] == "approve" else requested).add(row["author_id"])
            return ReviewSummary(frozenset(approved), frozenset(requested))

    def _fresh(self, actor, pull):
        try:base, head = self._tips(actor, pull.repository_id, pull.base_ref, pull.head_ref)
        except BrowserNotFound:return False
        settings = self.policy.settings(actor, pull.repository_id)
        return ((base, head, self._ref_version(pull.repository_id), settings.version) ==
                (pull.base, pull.head, pull.ref_policy_version, pull.merge_policy_version))

    def comparison(self, actor, pull_id):
        with self.catalog.transaction():
            pull = self.get(actor, pull_id)
            snapshot = self.browser.compare(actor, pull.repository_id, base=pull.base.hex, head=pull.head.hex)
            return PullComparison(pull, snapshot, not self._fresh(actor, pull))
