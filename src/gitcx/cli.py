"""Package information and an explicitly selected loopback HTTP server."""

import argparse
from dataclasses import asdict
from importlib.metadata import version
import json
import sqlite3

from gitdx import GitdxError

from .catalog import CatalogError
from .operations import Operations, OperationsError, QuotaPolicy
from .restoration import restore_snapshot
from .retention import retention_plan
from .snapshots import SnapshotError, SnapshotLimits, backup_data_root, verify_snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Git-compatible hosting and collaboration")
    parser.add_argument("--version", action="version", version=f"gitcx {version('gitcx')}")
    commands = parser.add_subparsers(dest="command")
    serve = commands.add_parser("serve", help="run local management and Git HTTP")
    serve.add_argument("--data-root", required=True)
    serve.add_argument("--port", type=int, default=8000)
    backup = commands.add_parser("backup", help="snapshot in an explicit offline window")
    backup.add_argument("--data-root", required=True);backup.add_argument("--destination", required=True)
    backup.add_argument("--offline", action="store_true")
    backup.add_argument("--max-bytes", type=int, default=SnapshotLimits().max_bytes)
    verify = commands.add_parser("verify-snapshot", help="verify catalog, inventory and native Git receipts")
    verify.add_argument("snapshot")
    restore = commands.add_parser("restore", help="restore into a fresh isolated root with revoked tokens")
    restore.add_argument("--snapshot", required=True);restore.add_argument("--destination", required=True)
    operations = commands.add_parser("operations", help="inspect or configure single-node admission")
    operations.add_argument("--data-root", required=True)
    controls = operations.add_subparsers(dest="control", required=True)
    controls.add_parser("status", help="show disk accounting and durable reservation")
    maintenance = controls.add_parser("maintenance", help="persistently enable/disable managed maintenance")
    maintenance.add_argument("state", choices=("on", "off"))
    configure = controls.add_parser("configure", help="select explicit quota/capacity settings while offline")
    configure.add_argument("--max-bytes", type=int, required=True)
    configure.add_argument("--min-free-bytes", type=int, required=True)
    configure.add_argument("--retained-root", action="append", default=[])
    configure.add_argument("--offline", action="store_true")
    reconcile = controls.add_parser("reconcile", help="clear an inspected reservation after all writers stop")
    reconcile.add_argument("--receipt-sha256", required=True);reconcile.add_argument("--offline", action="store_true")
    retention = commands.add_parser("retention", help="propose complete old snapshots without deleting files")
    retention.add_argument("directory");retention.add_argument("--keep", type=int, required=True)
    retention.add_argument("--before", type=int, required=True, help="exclusive Unix timestamp cutoff")
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            result = backup_data_root(args.data_root, args.destination, offline=args.offline,
                                      limits=SnapshotLimits(max_bytes=args.max_bytes))
        elif args.command == "verify-snapshot":result = verify_snapshot(args.snapshot)
        elif args.command == "restore":result = restore_snapshot(args.snapshot, args.destination)
        elif args.command == "retention":result = retention_plan(args.directory, keep=args.keep, before=args.before)
        elif args.command == "operations":
            selected = Operations(args.data_root)
            if args.control == "maintenance":selected.maintenance(args.state == "on")
            elif args.control == "configure":selected.configure(QuotaPolicy(args.max_bytes, args.min_free_bytes), retained_roots=args.retained_root, offline=args.offline)
            elif args.control == "reconcile":selected.reconcile(args.receipt_sha256, offline=args.offline)
            result = {"usage":selected.usage(), "reservation":selected.reservation()}
        else:result = None
        if result is not None:
            print(json.dumps(asdict(result) if not isinstance(result, dict) else result, default=str, sort_keys=True))
            return 0
    except (CatalogError, SnapshotError, OperationsError, GitdxError, OSError, sqlite3.Error, ValueError) as error:
        parser.error(str(error))
    if args.command == "serve":
        if not 0 <= args.port <= 65535:parser.error("port must be between 0 and 65535")
        try:
            from .management import create_app
        except ModuleNotFoundError as error:
            if error.name != "expose_api":raise
            parser.error("install gitcx[http] to run the management API")
        create_app(args.data_root).run(host="127.0.0.1", port=args.port)
    return 0
