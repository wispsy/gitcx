"""Explicit isolated restores; historical snapshots never revive active tokens."""

from contextlib import closing, nullcontext
from dataclasses import dataclass
from pathlib import Path
import os
import sqlite3
import time
import uuid

from gitdx import backup_repository, verify_backup

from .catalog import EventKind, timestamp
from .domain import StorageId
from .provisioning import GitdxBackend
from .operations import Operations
from .snapshots import (SnapshotError, SnapshotLimits, _database, _fresh, _load_snapshot,
                        _separate, _write_receipt, verify_snapshot)


@dataclass(frozen=True, slots=True)
class RestoreInfo:
    path: Path
    snapshot_sha256: str
    revoked_credentials: int
    disabled_webhooks: int


def restore_snapshot(snapshot, target, *, now=None, limits=None, check=None, git_limits=None):
    """Restore to a fresh private root, revoke credentials and disable webhooks.

    The source snapshot is read-only. An incomplete target is never opened by
    Catalog/the server. Investigate failures and select a fresh path for retry.
    No service, worker, secret provider or network transport is started.
    """
    limits = limits or SnapshotLimits();check = check or (lambda:None)
    now = int(time.time()) if now is None else now;timestamp(now)
    source, value, _, digest = _load_snapshot(snapshot, limits=limits, check=check, git_limits=git_limits)
    target = Path(target).absolute();_separate(source, target);check();_fresh(target)
    marker = target/"restore-incomplete"
    _write_receipt(marker, {"version":1, "snapshot_sha256":digest})
    (target/"git").mkdir(mode=0o700)
    backend = GitdxBackend(target/"git")
    configuration = Operations(source)._load()
    if configuration is not None:
        # Restores must never account or mutate the live source's retained paths.
        configuration["retained_roots"] = [];configuration["maintenance"] = True
        _write_receipt(target/"operations.json", configuration)
    for item in value["repositories"]:
        check();path = target/"git"/(item["storage_id"]+".git")
        repo = verify_backup(source/"git"/path.name, limits=git_limits, check=check)
        backup_repository(repo, path, writer_guard=nullcontext(), limits=git_limits, check=check)
        # Only the verified catalog identity can grant managed ownership.
        _write_receipt(path/"gittycat-owner", {"storage_id":item["storage_id"], "object_format":item["object_format"]})
        backend.inspect(StorageId(item["storage_id"]))
    with closing(_database(source/"catalog.sqlite3", immutable=True)) as original:
        with closing(sqlite3.connect(target/"catalog.sqlite3", isolation_level=None)) as connection:
            os.chmod(target/"catalog.sqlite3", 0o600)
            original.backup(connection, pages=128, progress=lambda *_:check())
            connection.execute("PRAGMA foreign_keys=ON");connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN IMMEDIATE")
            def event(kind, resource_id):
                event_id = uuid.uuid4().hex
                connection.execute("INSERT INTO audit_events(id,kind,actor_id,resource_id,timestamp) VALUES(?,?,NULL,?,?)",
                    (event_id, kind.value, resource_id, now))
                connection.execute("INSERT INTO outbox(id,event_id,kind,resource_id) VALUES(?,?,'catalog.changed',?)",
                    (uuid.uuid4().hex, event_id, resource_id))
            credentials = connection.execute("SELECT id FROM credentials WHERE revoked_at IS NULL LIMIT ?", (limits.max_entries+1,)).fetchall()
            if len(credentials) > limits.max_entries:raise SnapshotError("restore credential count exceeds limit")
            for (credential_id,) in credentials:
                check();connection.execute("UPDATE credentials SET revoked_at=max(created_at,?) WHERE id=?", (now, credential_id))
                event(EventKind.CREDENTIAL_REVOKED, credential_id)
            hooks = connection.execute("SELECT id,repository_id FROM webhooks WHERE enabled=1 LIMIT ?", (limits.max_entries+1,)).fetchall()
            if len(hooks) > limits.max_entries:raise SnapshotError("restore webhook count exceeds limit")
            for hook_id, repository_id in hooks:
                check();connection.execute("UPDATE webhooks SET enabled=0 WHERE id=?", (hook_id,))
                event(EventKind.WEBHOOK_CHANGED, repository_id)
            event(EventKind.RESTORE_COMPLETED, uuid.uuid4().hex)
            check();connection.execute("COMMIT")
    # Detect changes to the selected source before making the target usable.
    if verify_snapshot(source, limits=limits, check=check, git_limits=git_limits).sha256 != digest:
        raise ValueError("snapshot changed while restoring")
    info = RestoreInfo(target, digest, len(credentials), len(hooks))
    _write_receipt(target/"restore.json", {"version":1, "snapshot_sha256":digest, "restored_at":now,
        "credentials":"revoked", "webhooks":"disabled", "revoked_credentials":len(credentials), "disabled_webhooks":len(hooks)})
    check();marker.unlink()
    return info
