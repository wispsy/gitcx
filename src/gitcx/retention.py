"""Read-only retention proposals; no automatic deletion or expiry."""

from dataclasses import dataclass
from pathlib import Path
import sqlite3

from gitdx import GitdxError

from .catalog import timestamp
from .snapshots import SnapshotError, SnapshotInfo, SnapshotLimits, _plain, verify_snapshot


@dataclass(frozen=True, slots=True)
class RetentionPlan:
    retained: tuple[SnapshotInfo, ...]
    candidates: tuple[SnapshotInfo, ...]
    incomplete: tuple[Path, ...]


def retention_plan(directory, *, keep, before, max_snapshots=1000, limits=None, check=None):
    """Verify direct children and propose old complete snapshots for owner review.

    Always keep at least ``keep`` newest verified snapshots. Incomplete/unknown
    entries are reported separately and never proposed for removal. The caller
    excludes snapshot writers and selects any later deletion independently.
    """
    if type(keep) is not int or keep < 1:raise ValueError("keep at least one verified snapshot")
    if type(max_snapshots) is not int or max_snapshots < 1:raise ValueError("select a positive snapshot count limit")
    timestamp(before);directory = Path(directory).absolute();_plain(directory, directory=True)
    limits = limits or SnapshotLimits();check = check or (lambda:None)
    verified, incomplete = [], []
    for number, path in enumerate(directory.iterdir(), 1):
        check()
        if number > max_snapshots:raise SnapshotError("retention entry count exceeds limit")
        try:verified.append(verify_snapshot(path, limits=limits, check=check))
        except (SnapshotError, GitdxError, sqlite3.Error, OSError, ValueError):incomplete.append(path)
    verified.sort(key=lambda info:(info.created_at, info.path.name), reverse=True)
    retained, candidates = [], []
    for number, info in enumerate(verified):
        (candidates if number >= keep and info.created_at < before else retained).append(info)
    return RetentionPlan(tuple(retained), tuple(candidates), tuple(sorted(incomplete)))
