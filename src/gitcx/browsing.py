"""Authorized, bounded reads of native Git snapshots for repository views."""

from contextlib import contextmanager
from dataclasses import dataclass, replace
import re
import time

from gitdx import Commit, DiffLimits, HistoryLimits, ObjectId, ObjectType, PackLimits, StoreLimits, Tag, Tree, TreeEntry
from gitdx.diff import FileDiff
from gitdx.object_store import ObjectLimitExceeded

from .authentication import TokenAuth
from .domain import Action, RepositoryRecord
from .permissions import PermissionDenied


class BrowserNotFound(LookupError):
    """The requested snapshot or path does not exist."""


@dataclass(frozen=True, slots=True)
class BrowserLimits:
    max_object_bytes: int = 1024 * 1024
    max_bytes: int = 8 * 1024 * 1024
    max_objects: int = 4096
    max_entries: int = 1000
    max_depth: int = 32
    max_path_bytes: int = 4096
    max_refs: int = 1000
    max_preview_bytes: int = 64 * 1024
    max_output_bytes: int = 2 * 1024 * 1024
    max_diff_work: int = 500_000

    def __post_init__(self):
        if any(type(getattr(self, key)) is not int or getattr(self, key) <= 0 for key in self.__slots__):
            raise ValueError("browser limits must be positive integers")

    def diff_limits(self):
        return DiffLimits(max_paths=self.max_entries, max_depth=self.max_depth,
                          max_path_bytes=self.max_path_bytes, max_bytes=self.max_bytes,
                          max_lines=10_000, max_work=self.max_diff_work,
                          max_hunks=1000, max_output=self.max_output_bytes)


class _Objects:
    def __init__(self, store, limits):
        self.store, self.limits, self.count, self.size = store, limits, 0, 0
        self.format = store.format

    def read(self, oid):
        self.count += 1
        if self.count > self.limits.max_objects:
            raise ObjectLimitExceeded("browser object count exceeded")
        raw = self.store.read(oid)
        self.size += len(raw.data)
        if self.size > self.limits.max_bytes:
            raise ObjectLimitExceeded("browser aggregate byte limit exceeded")
        return raw


@dataclass(frozen=True, slots=True)
class BrowserSnapshot:
    record: RepositoryRecord
    oid: ObjectId
    commit: Commit
    path: bytes = b""
    entries: tuple[TreeEntry, ...] = ()
    data: bytes | None = None
    mode: int | None = None
    changes: tuple[FileDiff, ...] = ()
    base: ObjectId | None = None


class BrowserService:
    """A principal is a trusted request snapshot; refresh credentials per read.

    Select full commit IDs, HEAD, or full branch/tag ref names. Paths are Git
    byte paths, never filesystem paths. This service does not mutate Git state.
    """

    def __init__(self, catalog, backend, *, limits=None, clock=time.time):
        self.catalog, self.backend = catalog, backend
        self.limits = limits or BrowserLimits()
        if not isinstance(self.limits, BrowserLimits):raise TypeError("select BrowserLimits")
        if not callable(clock):raise TypeError("clock must be callable")
        self.clock = clock

    @contextmanager
    def _open(self, actor, repository_id):
        with self.catalog.transaction():
            actor = TokenAuth(self.catalog).revalidate(actor, now=int(self.clock()))
            record = self.catalog.get_repository(actor, repository_id, action=Action.READ)
            if self.catalog.provisioning_state(repository_id) != "ready":
                raise PermissionDenied("repository not found or permission denied")
            size = self.limits.max_object_bytes
            repo = self.backend.open_repository(record.storage_id,
                limits=StoreLimits(max_object_bytes=size, max_compressed_bytes=size + 1024),
                pack_limits=PackLimits(max_object_bytes=size, max_compressed_object_bytes=size + 1024,
                                       max_pack_bytes=32*1024*1024, max_scan_bytes=32*1024*1024,
                                       max_index_bytes=8*1024*1024, max_objects=100_000, max_packs=16))
            repo = replace(repo, objects=_Objects(repo.objects, self.limits))
            yield record, repo
            TokenAuth(self.catalog).revalidate(actor, now=int(self.clock()))

    def branches(self, actor, repository_id):
        with self._open(actor, repository_id) as (record, repo):
            values = repo.branches(limits=HistoryLimits(max_refs=self.limits.max_refs, max_depth=self.limits.max_depth))
            return record, values

    def _commit(self, repo, revision):
        if not isinstance(revision, str) or len(revision.encode("utf-8")) > 1024:
            raise ValueError("invalid browser revision")
        if re.fullmatch(r"[0-9a-f]+", revision) and len(revision) == repo.object_format.hex_size:
            oid = ObjectId(revision, repo.object_format)
        elif revision == "HEAD" or revision.startswith(("refs/heads/", "refs/tags/")):
            oid = repo.refs.resolve(revision).oid
            if oid is None:raise BrowserNotFound("empty repository or missing revision")
        else:
            raise ValueError("select HEAD, a full branch/tag ref, or a full commit ID")
        seen = set()
        for _ in range(self.limits.max_depth):
            if oid in seen:raise BrowserNotFound("cyclic tag target")
            seen.add(oid);raw = repo.objects.read(oid)
            if raw.kind is ObjectType.COMMIT:return oid, Commit.from_bytes(raw.data, repo.object_format)
            if raw.kind is not ObjectType.TAG:raise BrowserNotFound("revision is not a commit")
            oid = Tag.from_bytes(raw.data, repo.object_format).target
        raise ObjectLimitExceeded("browser tag depth exceeded")

    def _parts(self, path):
        if not isinstance(path, bytes):raise TypeError("browser paths must be bytes")
        parts = path.split(b"/") if path else []
        if len(path) > self.limits.max_path_bytes or len(parts) > self.limits.max_depth:
            raise ObjectLimitExceeded("browser path limit exceeded")
        if any(p in (b"", b".", b"..") or b"\0" in p for p in parts):raise ValueError("invalid Git byte path")
        return parts

    def _tree(self, repo, oid):
        raw = repo.objects.read(oid)
        if raw.kind is not ObjectType.TREE:raise BrowserNotFound("path is not a directory")
        tree = Tree.from_bytes(raw.data, repo.object_format)
        if len(tree.entries) > self.limits.max_entries:raise ObjectLimitExceeded("browser tree entry limit exceeded")
        return tree

    def _entry(self, repo, commit, path):
        parts = self._parts(path);oid = commit.tree;mode = 0o40000
        for name in parts:
            if mode != 0o40000:raise BrowserNotFound("path traverses a file")
            entry = next((e for e in self._tree(repo, oid).entries if e.name == name), None)
            if entry is None:raise BrowserNotFound("path does not exist")
            oid, mode = entry.oid, entry.mode
        return oid, mode

    def tree(self, actor, repository_id, *, revision="HEAD", path=b""):
        with self._open(actor, repository_id) as (record, repo):
            oid, commit = self._commit(repo, revision)
            target, mode = self._entry(repo, commit, path)
            if mode != 0o40000:raise BrowserNotFound("path is not a directory")
            return BrowserSnapshot(record, oid, commit, path, self._tree(repo, target).entries)

    def blob(self, actor, repository_id, *, revision="HEAD", path):
        with self._open(actor, repository_id) as (record, repo):
            oid, commit = self._commit(repo, revision)
            target, mode = self._entry(repo, commit, path)
            if mode not in (0o100644, 0o100755, 0o120000):raise BrowserNotFound("path is not a file")
            raw = repo.objects.read(target)
            if raw.kind is not ObjectType.BLOB:raise BrowserNotFound("file does not name a blob")
            return BrowserSnapshot(record, oid, commit, path, data=raw.data, mode=mode)

    def commit(self, actor, repository_id, *, revision="HEAD"):
        with self._open(actor, repository_id) as (record, repo):
            oid, commit = self._commit(repo, revision)
            base = self._commit(repo, commit.parents[0].hex)[1].tree if commit.parents else None
            changes = repo.diff(base, commit.tree, limits=self.limits.diff_limits())
            return BrowserSnapshot(record, oid, commit, changes=changes, base=commit.parents[0] if commit.parents else None)

    def compare(self, actor, repository_id, *, base, head):
        with self._open(actor, repository_id) as (record, repo):
            before, old = self._commit(repo, base);after, new = self._commit(repo, head)
            changes = repo.diff(old.tree, new.tree, limits=self.limits.diff_limits())
            return BrowserSnapshot(record, after, new, changes=changes, base=before)
