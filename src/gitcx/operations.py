"""Single-node managed writer admission, maintenance and disk accounting.

The explicitly configured profile excludes native/external writers. Durable
exclusive reservations serialize managed writers; process death never expires
or steals a reservation. Quotas are admission budgets, not filesystem quotas.
"""

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import threading
import time
import uuid


class OperationsError(Exception):
    """Admission or maintenance requires explicit owner reconciliation."""


class QuotaExceeded(OperationsError):
    """The selected operation cannot fit the configured admission budget."""


class OperationBudgetExceeded(OperationsError):
    """An operation settled outside its reservation; inspect its actual outcome."""


@dataclass(frozen=True, slots=True)
class QuotaPolicy:
    max_bytes: int
    min_free_bytes: int
    catalog_reserve_bytes: int = 4*1024*1024
    provision_reserve_bytes: int = 1024*1024
    worker_reserve_bytes: int = 4*1024*1024
    max_entries: int = 100_000

    def __post_init__(self):
        if any(type(v) is not int or v <= 0 for v in asdict(self).values()):
            raise ValueError("quota settings must be positive integers")


_active = threading.local()
_MAX_CONTROL_BYTES = 64*1024


def _regular(path, *, directory=False):
    mode = path.lstat().st_mode
    if path.is_symlink() or path.is_junction() or not (stat.S_ISDIR(mode) if directory else stat.S_ISREG(mode)):
        raise OperationsError("operation paths must be ordinary files/directories")


def _read(path):
    _regular(path)
    with path.open("rb") as stream:data = stream.read(_MAX_CONTROL_BYTES+1)
    if len(data) > _MAX_CONTROL_BYTES:raise OperationsError("operation control exceeds size limit")
    return data


def _encoded(value):return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("ascii")


def _write(path, value, *, exclusive=False):
    with path.open("xb" if exclusive else "wb") as stream:
        os.chmod(path, 0o600);stream.write(_encoded(value));stream.flush();os.fsync(stream.fileno())


class Operations:
    def __init__(self, root):
        self.root = Path(root).absolute()
        _regular(self.root, directory=True)
        self.config = self.root/"operations.json"
        self.lock = self.root/"operations.lock"

    def _load(self):
        if not self.config.exists() and not self.config.is_symlink():return None
        try:
            value = json.loads(_read(self.config))
            if (set(value) != {"version", "maintenance", "quota", "retained_roots"}
                    or value["version"] != 1 or type(value["maintenance"]) is not bool
                    or not isinstance(value["retained_roots"], list) or len(value["retained_roots"]) > 16):
                raise ValueError("invalid operation settings")
            if value["quota"] is not None:QuotaPolicy(**value["quota"])
            roots = [Path(p) for p in value["retained_roots"]]
            if any(not p.is_absolute() for p in roots):raise ValueError("retained paths must be absolute")
            return value
        except (ValueError, TypeError, KeyError) as error:
            raise OperationsError("invalid operation configuration") from error

    @contextmanager
    def _exclusive(self, kind, reserved=0):
        record = {"version":1, "token":uuid.uuid4().hex, "kind":kind,
                  "reserved_bytes":reserved, "started_at":int(time.time()), "process_id":os.getpid()}
        try:_write(self.lock, record, exclusive=True)
        except FileExistsError as error:
            raise OperationsError("a writer/reservation exists; wait or reconcile it offline") from error
        yield record

    def _release(self, record):
        value = self.reservation()
        if value is None or value["receipt"].get("token") != record["token"]:
            raise OperationsError("operation reservation identity changed")
        self.lock.unlink()

    def _save(self, value):
        temporary = self.root/(".operations-"+uuid.uuid4().hex)
        try:
            _write(temporary, value, exclusive=True);os.replace(temporary, self.config)
        finally:temporary.unlink(missing_ok=True)

    def configure(self, quota=None, *, retained_roots=(), offline=False):
        if offline is not True:raise OperationsError("configure admission only in an explicit offline window")
        if quota is not None and not isinstance(quota, QuotaPolicy):raise TypeError("select QuotaPolicy")
        roots = [Path(p).absolute() for p in retained_roots]
        if len(roots) > 16:raise ValueError("select at most sixteen retained roots")
        selected = [self.root.resolve()]
        for root in roots:
            _regular(root, directory=True);resolved = root.resolve()
            if any(resolved == p or resolved in p.parents or p in resolved.parents for p in selected):
                raise ValueError("retained roots must be separate and nonoverlapping")
            if root.stat().st_dev != self.root.stat().st_dev:raise OperationsError("retained storage must share the data filesystem")
            selected.append(resolved)
        with self._exclusive("configure") as reservation:
            try:
                previous = self._load()
                self._save({"version":1, "maintenance":previous["maintenance"] if previous else False,
                            "quota":asdict(quota) if quota else None, "retained_roots":[str(p) for p in roots]})
            finally:self._release(reservation)

    def maintenance(self, enabled):
        if type(enabled) is not bool:raise TypeError("maintenance switch must be boolean")
        with self._exclusive("maintenance") as reservation:
            try:
                value = self._load() or {"version":1, "quota":None, "retained_roots":[]}
                value["maintenance"] = enabled;self._save(value)
            finally:self._release(reservation)

    def reservation(self):
        if not self.lock.exists() and not self.lock.is_symlink():return None
        data = _read(self.lock)
        try:value = json.loads(data)
        except ValueError:value = {"state":"unreadable"}
        if not isinstance(value, dict):value = {"state":"unreadable"}
        return {"sha256":hashlib.sha256(data).hexdigest(), "receipt":value}

    def reconcile(self, expected_sha256, *, offline=False):
        if offline is not True:raise OperationsError("stop all writers before reconciling a reservation")
        if str(self.root.resolve()) in getattr(_active, "writers", {}):
            raise OperationsError("this process still owns an active writer")
        record = self.reservation()
        if record is None or record["sha256"] != expected_sha256:
            raise OperationsError("reservation changed; inspect the current receipt")
        # No age/PID heuristic can establish that all external/native writers stopped.
        self.lock.unlink()
        return self.usage()

    def usage(self):
        value = self._load();policy = QuotaPolicy(**value["quota"]) if value and value["quota"] else None
        maximum = policy.max_entries if policy else 100_000
        totals = dict.fromkeys(("catalog_bytes", "repository_bytes", "staging_bytes", "retained_bytes", "other_bytes"), 0)
        entries = 0;device = self.root.stat().st_dev
        roots = [(self.root, False)]+[(Path(p), True) for p in value["retained_roots"]] if value else [(self.root, False)]
        for root, retained in roots:
            pending = [(root, 0)]
            while pending:
                directory, depth = pending.pop();_regular(directory, directory=True)
                if depth > 64:raise OperationsError("disk inventory depth exceeds limit")
                with os.scandir(directory) as children:
                    for entry in children:
                        entries += 1
                        if entries > maximum:raise OperationsError("disk inventory entry count exceeds limit")
                        path = Path(entry.path);info = path.lstat()
                        is_dir = stat.S_ISDIR(info.st_mode);_regular(path, directory=is_dir)
                        if info.st_dev != device:raise OperationsError("disk inventory crossed a filesystem boundary")
                        parts = path.relative_to(root).parts
                        kind = ("retained_bytes" if retained else "catalog_bytes" if parts[0].startswith("catalog.sqlite3")
                                else "staging_bytes" if any(p.startswith(("incoming-", ".provision-")) for p in parts)
                                else "repository_bytes" if parts[0] == "git" else "other_bytes")
                        # Charge allocation rounded up to the qualified 4 KiB profile;
                        # hard links can overcount but cannot hide quota consumption.
                        size = max(info.st_size, getattr(info, "st_blocks", 0)*512, 1)
                        totals[kind] += ((size+4095)//4096)*4096
                        if is_dir:pending.append((path, depth+1))
        reserved = self.reservation()
        totals.update(total_bytes=sum(totals.values()), entries=entries,
                      reserved_bytes=reserved["receipt"].get("reserved_bytes", 0) if reserved else 0,
                      free_bytes=shutil.disk_usage(self.root).free,
                      maintenance=value["maintenance"] if value else False)
        return totals

    def _admit(self, value, before, reserved, allow_maintenance=False):
        if value["maintenance"] and not allow_maintenance:raise OperationsError("managed writers are disabled for maintenance")
        if value["quota"]:
            policy = QuotaPolicy(**value["quota"])
            if before["total_bytes"]+reserved > policy.max_bytes:
                raise QuotaExceeded("storage plus reservation exceeds the configured quota")
            if before["free_bytes"]-reserved < policy.min_free_bytes:
                raise QuotaExceeded("insufficient free space for reservation and safety margin")

    @contextmanager
    def writer(self, kind, *, reserve_bytes=None, allow_maintenance=False):
        if not isinstance(kind, str) or not 1 <= len(kind) <= 64 or any(c not in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in kind):
            raise ValueError("select a short operation kind")
        value = self._load()
        if value is None:
            if self.reservation() is not None:raise OperationsError("incomplete admission setup requires offline reconciliation")
            yield
            return
        policy = QuotaPolicy(**value["quota"]) if value["quota"] else None
        if reserve_bytes is None:
            reserve_bytes = (policy.provision_reserve_bytes if kind == "provision" else
                             policy.worker_reserve_bytes if kind == "worker" else policy.catalog_reserve_bytes) if policy else 0
        if type(reserve_bytes) is not int or reserve_bytes < 0:raise ValueError("reserve a nonnegative byte budget")
        key = str(self.root.resolve());active = getattr(_active, "writers", {})
        if key in active and active[key].get("process_id") != os.getpid():
            # Forked workers cannot inherit the parent's reentrant admission.
            active.pop(key)
        if key in active:
            current = active[key]
            requested = reserve_bytes+2*self.usage()["catalog_bytes"]
            if requested > current["reserved_bytes"]:
                before = self.usage();self._admit(value, before, requested, allow_maintenance)
                current["reserved_bytes"] = requested;_write(self.lock, current)
            yield
            return
        with self._exclusive(kind, reserve_bytes) as reservation:
            try:
                # Re-read policy after acquiring exclusion; configuration uses the same lock.
                value = self._load();before = self.usage()
                reservation["reserved_bytes"] = reserve_bytes+2*before["catalog_bytes"]
                _write(self.lock, reservation);self._admit(value, before, reservation["reserved_bytes"], allow_maintenance)
            except BaseException:
                self._release(reservation)
                raise
            active[key] = reservation;_active.writers = active
            failed = False
            try:yield
            except BaseException:
                failed = True
                raise
            finally:
                del active[key]
                try:
                    after = self.usage()
                    if value["quota"] and (after["total_bytes"]-before["total_bytes"] > reservation["reserved_bytes"]
                            or after["total_bytes"] > value["quota"]["max_bytes"]
                            or after["free_bytes"] < value["quota"]["min_free_bytes"]):
                        raise OperationBudgetExceeded("operation exceeded its reservation; inspect receipts and reconcile offline")
                    self._release(reservation)
                except BaseException:
                    # Preserve reservation after failed accounting. Never convert a
                    # settled Git write into a claim that its refs were rolled back.
                    if not failed:raise

    @contextmanager
    def offline_window(self, target, *, reserve_bytes, offline=False):
        if offline is not True:raise OperationsError("an explicit external-writer offline window is required")
        value = self._load()
        if value is None:
            if self.reservation() is not None:raise OperationsError("incomplete admission setup requires offline reconciliation")
            yield
            return
        if not value["maintenance"]:raise OperationsError("enable managed maintenance before taking an offline snapshot")
        if value["quota"]:
            destination = Path(target).resolve()
            if not any(Path(p).resolve() in destination.parents for p in value["retained_roots"]):
                raise OperationsError("quota-controlled snapshots require a configured retained root")
        with self.writer("snapshot", reserve_bytes=reserve_bytes, allow_maintenance=True):yield


@contextmanager
def managed_writer(root, kind, *, reserve_bytes=None):
    root = Path(root).absolute()
    if not any(p.exists() or p.is_symlink() for p in (root/"operations.json", root/"operations.lock")):
        yield
        return
    with Operations(root).writer(kind, reserve_bytes=reserve_bytes):yield


def managed_operation(kind, *, reserve=None, root=None):
    """Keep filesystem work and nested catalog transactions in one admission."""
    def decorate(method):
        @wraps(method)
        def call(self, *args, **kwargs):
            selected_root = root(self) if root else self.catalog.path.parent
            if hasattr(self, "backend") and (Path(selected_root)/"operations.json").exists():
                if not hasattr(self.backend, "root") or self.backend.root.resolve() != (Path(selected_root)/"git").resolve():
                    raise OperationsError("configured admission requires storage under the selected data root")
            with managed_writer(selected_root, kind, reserve_bytes=reserve(self) if reserve else None):
                return method(self, *args, **kwargs)
        return call
    return decorate
