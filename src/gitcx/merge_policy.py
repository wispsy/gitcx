"""Versioned merge-method permissions, separate from Git merge algorithms."""

from dataclasses import dataclass
from enum import StrEnum
from itertools import islice
import json
import time

from gitdx import InvalidRef

from .authentication import TokenAuth
from .branch_policy import MAX_BRANCH_RULES, ref_pattern
from .catalog import CatalogConflict, CatalogError, EventKind, timestamp
from .domain import Action, identifier


class MergeMethod(StrEnum):
    GIT_DEFAULT = "git-default"
    FF_ONLY = "ff-only"
    NO_FF = "no-ff"
    SQUASH = "squash"


def _pattern(value):
    try:return ref_pattern(value)
    except InvalidRef as error:raise ValueError("invalid merge branch pattern") from error


def methods(values):
    if isinstance(values, (str, bytes)):
        raise TypeError("select a collection of merge methods")
    selected = tuple(islice(values, len(MergeMethod) + 1))
    if len(selected) > len(MergeMethod):raise ValueError("too many merge methods")
    return frozenset(MergeMethod(value) for value in selected)


@dataclass(frozen=True, slots=True)
class MergeSettings:
    repository_id: str
    version: int = 0
    allowed: frozenset[MergeMethod] = frozenset(MergeMethod)
    default: MergeMethod = MergeMethod.GIT_DEFAULT

    def __post_init__(self):
        identifier(self.repository_id)
        if type(self.version) is not int or not 0 <= self.version < 0x7fffffffffffffff:
            raise ValueError("invalid merge policy version")
        object.__setattr__(self, "allowed", methods(self.allowed))
        object.__setattr__(self, "default", MergeMethod(self.default))
        if self.default not in self.allowed:raise ValueError("default merge method must be allowed")


@dataclass(frozen=True, slots=True)
class MergeRule:
    repository_id: str
    pattern: str
    allowed: frozenset[MergeMethod] = frozenset(MergeMethod)
    linear_history: bool = False

    def __post_init__(self):
        identifier(self.repository_id);_pattern(self.pattern)
        if not self.pattern.startswith("refs/heads/"):raise ValueError("merge rules select branches")
        object.__setattr__(self, "allowed", methods(self.allowed))
        if type(self.linear_history) is not bool:raise TypeError("linear history selection must be boolean")

    def matches(self, name):
        return name.startswith(self.pattern[:-1]) if self.pattern.endswith("/*") else name == self.pattern


@dataclass(frozen=True, slots=True)
class EffectiveMergePolicy:
    version: int
    allowed: frozenset[MergeMethod]
    default: MergeMethod | None
    linear_history: bool


class MergePolicyService:
    def __init__(self, catalog, *, clock=time.time):
        self.catalog, self.clock = catalog, clock
        if not callable(clock):raise TypeError("clock must be callable")

    def _authorize(self, actor, repository_id, action=Action.READ):
        actor = TokenAuth(self.catalog).revalidate(actor, now=int(self.clock()))
        self.catalog.get_repository(actor, repository_id, action=action)
        return actor

    def settings(self, actor, repository_id):
        with self.catalog.transaction():
            self._authorize(actor, repository_id)
            row = self.catalog._connection.execute("SELECT * FROM merge_settings WHERE repository_id=?", (repository_id,)).fetchone()
            if row is None:return MergeSettings(repository_id)
            return MergeSettings(repository_id, row["version"], methods(json.loads(row["methods"])), row["default_method"])

    def rules(self, actor, repository_id):
        with self.catalog.transaction():
            self._authorize(actor, repository_id)
            rows = self.catalog._connection.execute("SELECT * FROM merge_rules WHERE repository_id=? ORDER BY pattern LIMIT ?",
                (repository_id, MAX_BRANCH_RULES + 1)).fetchall()
            if len(rows) > MAX_BRANCH_RULES:raise CatalogError("merge rule count exceeds its limit")
            return tuple(MergeRule(repository_id, r["pattern"], methods(json.loads(r["methods"])), bool(r["linear_history"])) for r in rows)

    def effective(self, actor, repository_id, branch):
        _pattern(branch)
        if not branch.startswith("refs/heads/") or branch.endswith("/*"):
            raise ValueError("select a full destination branch")
        with self.catalog.transaction():
            settings = self.settings(actor, repository_id)
            allowed, linear = settings.allowed, False
            for rule in self.rules(actor, repository_id):
                if rule.matches(branch):
                    allowed &= rule.allowed
                    linear |= rule.linear_history
            if linear:allowed -= {MergeMethod.NO_FF}
            return EffectiveMergePolicy(settings.version, frozenset(allowed),
                settings.default if settings.default in allowed else None, linear)

    def _current(self, actor, repository_id, expected_version):
        actor = self._authorize(actor, repository_id, Action.ADMIN)
        if type(expected_version) is not int or not 0 <= expected_version < 0x7ffffffffffffffe:
            raise ValueError("select a valid expected merge policy version")
        current = self.settings(actor, repository_id)
        if current.version != expected_version:raise CatalogConflict("merge policy changed")
        return actor, current

    def _save(self, actor, current, allowed, default, now):
        selected = MergeSettings(current.repository_id, current.version + 1, allowed, default)
        self.catalog._connection.execute("INSERT INTO merge_settings VALUES(?,?,?,?) ON CONFLICT(repository_id) DO UPDATE SET version=excluded.version,default_method=excluded.default_method,methods=excluded.methods",
            (selected.repository_id, selected.version, selected.default.value, json.dumps(sorted(selected.allowed))))
        self.catalog._event(EventKind.MERGE_POLICY_CHANGED, actor.user_id, selected.repository_id, now)
        return selected

    def configure(self, actor, repository_id, *, allowed, default, expected_version):
        now = int(self.clock());timestamp(now)
        selected = MergeSettings(repository_id, allowed=allowed, default=default)
        with self.catalog.transaction():
            actor, current = self._current(actor, repository_id, expected_version)
            return self._save(actor, current, selected.allowed, selected.default, now)

    def set_rule(self, actor, rule, *, expected_version):
        if not isinstance(rule, MergeRule):raise TypeError("select a MergeRule")
        now = int(self.clock());timestamp(now)
        with self.catalog.transaction():
            actor, current = self._current(actor, rule.repository_id, expected_version)
            existing = self.rules(actor, rule.repository_id)
            if len(existing) >= MAX_BRANCH_RULES and all(r.pattern != rule.pattern for r in existing):
                raise CatalogConflict("merge rule count exceeded")
            self.catalog._connection.execute("INSERT INTO merge_rules VALUES(?,?,?,?) ON CONFLICT(repository_id,pattern) DO UPDATE SET methods=excluded.methods,linear_history=excluded.linear_history",
                (rule.repository_id, rule.pattern, json.dumps(sorted(rule.allowed)), int(rule.linear_history)))
            return self._save(actor, current, current.allowed, current.default, now)

    def delete_rule(self, actor, repository_id, pattern, *, expected_version):
        _pattern(pattern)
        now = int(self.clock());timestamp(now)
        with self.catalog.transaction():
            actor, current = self._current(actor, repository_id, expected_version)
            count = self.catalog._connection.execute("DELETE FROM merge_rules WHERE repository_id=? AND pattern=?",
                (repository_id, pattern)).rowcount
            return self._save(actor, current, current.allowed, current.default, now) if count else current
