"""Bounded offline snapshots of catalog metadata and managed Git storage."""

from contextlib import closing, nullcontext
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import time

from gitdx import backup_repository, verify_backup

from .catalog import APPLICATION_ID, SCHEMA_VERSION, timestamp
from .domain import StorageId, identifier
from .provisioning import GitdxBackend
from .operations import Operations


class SnapshotError(Exception):
    """A snapshot is incomplete, unsafe or outside the selected bounds."""


@dataclass(frozen=True, slots=True)
class SnapshotLimits:
    max_repositories: int = 1000
    max_entries: int = 100_000
    max_bytes: int = 1024**3
    max_manifest_bytes: int = 16*1024*1024

    def __post_init__(self):
        if any(type(v) is not int or v <= 0 for v in (
                self.max_repositories, self.max_entries, self.max_bytes, self.max_manifest_bytes)):
            raise ValueError("snapshot limits must be positive integers")


@dataclass(frozen=True, slots=True)
class SnapshotInfo:
    path: Path
    created_at: int
    repositories: int
    bytes: int
    sha256: str


def _plain(path, *, directory=False):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError as error:
        raise SnapshotError("snapshot component is missing") from error
    if path.is_symlink() or path.is_junction() or not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
        raise SnapshotError("snapshot paths must be ordinary files and directories")


def _separate(source, target):
    source, target = source.resolve(), target.resolve()
    if source == target or source in target.parents or target in source.parents:
        raise SnapshotError("select a separate destination outside the source")


def _fresh(target):
    # Ancestors are owner-controlled; refuse static redirects at the boundary.
    for parent in (target, target.parent):
        if parent.is_symlink() or parent.is_junction():
            raise SnapshotError("destination paths must not contain redirects")
    target.mkdir(mode=0o700)  # Exclusive: never replace or adopt an existing target.


def _database(path, *, immutable=False):
    _plain(path)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(path)+suffix)
        if sidecar.exists() or sidecar.is_symlink():_plain(sidecar)
    uri = path.as_uri()+"?mode=ro"+("&immutable=1" if immutable else "")
    connection = sqlite3.connect(uri, uri=True, isolation_level=None)
    connection.row_factory = sqlite3.Row
    return connection


def _catalog_rows(connection, limits):
    if (connection.execute("PRAGMA application_id").fetchone()[0] != APPLICATION_ID
            or connection.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION):
        raise SnapshotError("snapshot requires the current catalog schema")
    if (connection.execute("PRAGMA quick_check").fetchone()[0] != "ok"
            or connection.execute("PRAGMA foreign_key_check").fetchone() is not None):
        raise SnapshotError("catalog integrity check failed")
    rows = connection.execute("""SELECT r.id,r.storage_id,r.object_format,p.state
        FROM repositories r LEFT JOIN provisioning p ON p.repository_id=r.id ORDER BY r.id LIMIT ?""",
        (limits.max_repositories+1,)).fetchall()
    if len(rows) > limits.max_repositories:
        raise SnapshotError("repository count exceeds snapshot limit")
    result = []
    for row in rows:
        identifier(row["id"]);StorageId(row["storage_id"])
        if row["state"] != "ready" or row["object_format"] not in ("sha1", "sha256"):
            raise SnapshotError("reconcile pending or invalid repositories before backup")
        result.append({key:row[key] for key in ("id", "storage_id", "object_format")})
    return result


def _inventory(root, limits, check):
    """Hash regular files without following links or retaining unbounded listings."""
    files, directories, total, entries = {}, [], 0, 0
    pending = [(root, 0)]
    while pending:
        directory, depth = pending.pop()
        _plain(directory, directory=True)
        if depth > 64:raise SnapshotError("snapshot directory depth exceeds limit")
        with os.scandir(directory) as children:
            for child in children:
                check();entries += 1
                if entries > limits.max_entries:raise SnapshotError("snapshot entry count exceeds limit")
                path = Path(child.path);name = path.relative_to(root).as_posix()
                if name == "snapshot.json":continue
                if child.is_dir(follow_symlinks=False):
                    _plain(path, directory=True);directories.append(name);pending.append((path, depth+1))
                    continue
                _plain(path);size = path.stat().st_size;total += size
                if total > limits.max_bytes:raise SnapshotError("snapshot bytes exceed limit")
                digest = hashlib.sha256();read = 0
                with path.open("rb") as stream:
                    while chunk := stream.read(min(1024*1024, size-read+1)):
                        check();read += len(chunk)
                        if read > size:raise SnapshotError("snapshot file changed during inspection")
                        digest.update(chunk)
                if read != size:raise SnapshotError("snapshot file changed during inspection")
                files[name] = {"bytes":size, "sha256":digest.hexdigest()}
    return {"files":files, "directories":sorted(directories)}, total


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def _write_receipt(path, value):
    data = _encode(value)
    with path.open("xb") as stream:
        os.chmod(path, 0o600);stream.write(data);stream.flush();os.fsync(stream.fileno())


def _verify_components(root, value, limits, check, git_limits):
    if value.get("version") != 1 or value.get("schema") != SCHEMA_VERSION:
        raise SnapshotError("unsupported snapshot version or schema")
    timestamp(value["created_at"])
    actual, total = _inventory(root, limits, check)
    if actual != value["inventory"]:raise SnapshotError("snapshot component hashes or inventory differ")
    Operations(root)._load()
    with closing(_database(root/"catalog.sqlite3", immutable=True)) as connection:
        repositories = _catalog_rows(connection, limits)
        database_bytes = connection.execute("PRAGMA page_count").fetchone()[0]*connection.execute("PRAGMA page_size").fetchone()[0]
        if database_bytes > limits.max_bytes:raise SnapshotError("catalog bytes exceed snapshot limit")
    if repositories != value["repositories"]:raise SnapshotError("snapshot repository identities differ")
    expected = {item["storage_id"]+".git" for item in repositories}
    _plain(root/"git", directory=True)
    if {p.name for p in (root/"git").iterdir()} != expected:
        raise SnapshotError("snapshot storage mapping differs")
    for item in repositories:
        check()
        repo = verify_backup(root/"git"/(item["storage_id"]+".git"), limits=git_limits, check=check)
        if repo.object_format.value != item["object_format"]:raise SnapshotError("snapshot object format differs")
    return total


def _load_snapshot(path, *, limits, check, git_limits):
    root = Path(path).absolute();_plain(root, directory=True);receipt = root/"snapshot.json";_plain(receipt)
    with receipt.open("rb") as stream:data = stream.read(limits.max_manifest_bytes+1)
    if len(data) > limits.max_manifest_bytes:raise SnapshotError("snapshot manifest exceeds limit")
    try:
        envelope = json.loads(data);value = envelope["snapshot"]
        if hashlib.sha256(_encode(value)).hexdigest() != envelope["sha256"]:
            raise SnapshotError("snapshot manifest checksum differs")
        total = _verify_components(root, value, limits, check, git_limits)
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        raise SnapshotError("invalid snapshot manifest or catalog") from error
    return root, value, total, envelope["sha256"]


def verify_snapshot(path, *, limits=None, check=None, git_limits=None):
    """Verify every component and native object closure before selecting a restore."""
    root, value, total, digest = _load_snapshot(path, limits=limits or SnapshotLimits(),
        check=check or (lambda:None), git_limits=git_limits)
    return SnapshotInfo(root, value["created_at"], len(value["repositories"]), total, digest)


def backup_data_root(source, target, *, offline=False, now=None, limits=None, check=None, git_limits=None):
    """Back up in an externally established offline window, holding managed exclusion."""
    if offline is not True:raise SnapshotError("an explicit offline maintenance window is required")
    limits = limits or SnapshotLimits()
    with Operations(source).offline_window(target,
            reserve_bytes=limits.max_bytes+limits.max_manifest_bytes+4096*limits.max_entries, offline=offline):
        return _backup_data_root(source, target, offline=offline, now=now, limits=limits, check=check, git_limits=git_limits)


def _backup_data_root(source, target, *, offline=False, now=None, limits=None, check=None, git_limits=None):
    """Snapshot a fully quiescent root. ``offline=True`` asserts external exclusion.

    Stop HTTP writes, workers, recovery and every native/external writer first.
    This assertion is an operator contract, not a lockfile-based live backup.
    Failed destinations remain incomplete for explicit owner inspection.
    """
    if offline is not True:raise SnapshotError("an explicit offline maintenance window is required")
    limits = limits or SnapshotLimits();check = check or (lambda:None)
    now = int(time.time()) if now is None else now;timestamp(now)
    source, target = Path(source).absolute(), Path(target).absolute();_separate(source, target)
    _plain(source, directory=True);_plain(source/"git", directory=True)
    with closing(_database(source/"catalog.sqlite3")) as connection:
        connection.execute("BEGIN")
        repositories = _catalog_rows(connection, limits)
        database_bytes = connection.execute("PRAGMA page_count").fetchone()[0]*connection.execute("PRAGMA page_size").fetchone()[0]
        if database_bytes > limits.max_bytes:raise SnapshotError("catalog bytes exceed snapshot limit")
        if {p.name for p in (source/"git").iterdir()} != {r["storage_id"]+".git" for r in repositories}:
            raise SnapshotError("reconcile unknown storage, staging or locks before backup")
        _fresh(target);(target/"git").mkdir(mode=0o700)
        configuration = Operations(source)._load()
        if configuration is not None:_write_receipt(target/"operations.json", configuration)
        backend = GitdxBackend(source/"git")
        for item in repositories:
            check();repo = backend.open_repository(StorageId(item["storage_id"]))
            if repo.object_format.value != item["object_format"]:raise SnapshotError("catalog/storage format mismatch")
            backup_repository(repo, target/"git"/(item["storage_id"]+".git"),
                writer_guard=nullcontext(), limits=git_limits, check=check)
            if _inventory(target, limits, check)[1]+database_bytes > limits.max_bytes:
                raise SnapshotError("snapshot bytes exceed limit")
        with closing(sqlite3.connect(target/"catalog.sqlite3")) as destination:
            os.chmod(target/"catalog.sqlite3", 0o600)
            connection.backup(destination, pages=128, progress=lambda *_:check())
    inventory, _ = _inventory(target, limits, check)
    value = {"version":1, "schema":SCHEMA_VERSION, "created_at":now,
             "repositories":repositories, "inventory":inventory}
    _verify_components(target, value, limits, check, git_limits);check()
    envelope = {"snapshot":value, "sha256":hashlib.sha256(_encode(value)).hexdigest()}
    if len(_encode(envelope)) > limits.max_manifest_bytes:raise SnapshotError("snapshot manifest exceeds limit")
    _write_receipt(target/"snapshot.json", envelope)
    return verify_snapshot(target, limits=limits, check=check, git_limits=git_limits)
