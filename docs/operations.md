# Single-node operations

`backup_data_root(source, fresh_destination, offline=True)` snapshots a managed
data root (`catalog.sqlite3` and `git/`) into a fresh private directory. The
explicit offline assertion requires stopping HTTP writers, workers, recovery,
maintenance and every external/native Git writer for the entire operation.
SQLite transactions and native lockfile inspection cannot establish that window.
The current profile assumes owner-controlled local directories.

The snapshot binds catalog schema, repository IDs, storage IDs, native object
formats and every component hash in a versioned `snapshot.json` completion
receipt. Each Git repository also passes Gitdx backup receipt and typed object
closure verification. Pending provisioning, unknown storage/staging/locks,
redirects and existing destinations refuse. Unknown receive/merge outcomes stay
unknown in the copied catalog; a backup does not infer their outcome from refs.

`verify_snapshot(path)` rechecks the complete inventory, catalog integrity and
native snapshots. `SnapshotLimits` bounds repositories, entries, total bytes and
manifest size; Gitdx pack/graph budgets and cancellation can also be selected.
An interrupted copy leaves an incomplete destination for owner inspection. It
is never adopted or overwritten on retry. Select a new path after investigating
the failure. There is no automatic deletion, expiry or live-source replacement.

Snapshots contain credential **verifiers**, private repository contents,
account/grant history and audit/outbox records. Keep their directory and storage
private; checksums detect corruption, not malicious replacement by a writer
who can replace both data and manifest. Raw tokens, signing keys, hooks,
arbitrary Git configuration and service processes are not copied.

## Isolated restore

`restore_snapshot(verified_snapshot, fresh_data_root, now=unix_time)` validates
the complete snapshot before allocating a new root, reconstructs safe native
repositories and writes ownership markers from the verified catalog identities.
The target never replaces the source or another existing directory. Both native
object formats retain their refs, HEAD, reflogs and reachable object closure.
Accounts, organizations, grants, branch/review policy, collaboration records,
audit/outbox and job history remain intact.

Every active credential is revoked while keeping its verifier/history. Existing
revocations keep their original timestamp. Webhooks are disabled even when
signing keys and a transport are later supplied. Bootstrap fresh tokens through
the trusted local `TokenAuth.issue` boundary after checking restored permissions.
No listener, worker or outbound delivery starts. Explicitly enabling an old
webhook can replay accumulated historical events; inspect its cursor and receipts
before selecting that operation. Custom external worker effects also require
their own explicit replay/idempotency policy.

The `restore-incomplete` marker blocks every ordinary catalog/server open until
the credential/delivery policy commits and `restore.json` is written. If a copy,
policy transaction or final verification fails, retain that marker and inspect
the target. Retry into a fresh root; never remove the marker to adopt a partial
restore. Git journal recovery and prepared/unknown hosting receipts remain
explicit owner reconciliation, not inferred success or automatic replay.

## Managed writer admission and quotas

Global admission is explicitly selected with
`Operations(data_root).configure(QuotaPolicy(max_bytes=..., min_free_bytes=...),
retained_roots=(backup_directory,), offline=True)`. Supply measured local
capacity and safety margins; no production quota is selected by import or
startup. Configure the existing root while all managed and native/external
writers are stopped, then restart callers with this implementation. Retained
roots must be separate directories on the same filesystem. The profile assumes
only these managed entry points mutate the root; raw Gitdx/native operations,
external GC, backup deletion and custom handlers need explicit exclusion or
their own bounded admitted operation.

`maintenance(True)` persistently denies new managed operations. It refuses while
a writer is active; stop traffic and retry after it settles. Managed catalog
transactions, provisioning, receive/merge publication/recovery and finite worker
batches share one durable exclusive reservation. Concurrent attempts return
busy (HTTP 503). Nested calls in the same thread reuse/expand the reservation.
This first single-node profile serializes writers, rather than supporting
parallel reservations. Read paths that use catalog transactions also refuse
during maintenance; it is an offline window, not read-only serving.

Accounting includes catalog/sidecars, repository objects/packs, incoming
quarantines, provisioning staging, configured retained roots, control files and
reserved growth. It bounds traversal and charges file/directory allocations
rounded up to 4 KiB, including larger reported allocations. Admissions require
`used + reserved <= max_bytes` and enough free space for the reservation plus
`min_free_bytes`. Catalog rollback overhead is reserved separately; hosted
receive/merge use the engine's filesystem allocation bound. Snapshots under a
configured quota require maintenance and a target beneath a retained root.

These are admission budgets, not an operating-system hard quota. Existing
per-operation limits still bound work; custom local catalog transactions or
worker handlers must select enough reserve and bound their own writes/effects.
Completion remeasures actual storage. An overrun or failed inspection retains
the reservation and reports that actual operation receipts need inspection;
settled Git writes are never claimed rolled back. Unknown/stale reservations
never expire automatically. Inspect `reservation()`, stop **all** writers,
reconcile Git/catalog receipts and retained staging, then call
`reconcile(observed_sha256, offline=True)`. It refuses changed receipts and
never removes repository data. Native lockfiles and journals remain separately
owned; clearing admission does not adopt or recover them.

Configured quotas survive snapshot/restore. A restored root starts in managed
maintenance and clears the old root's retained-directory paths. Inspect it,
configure its separate retained roots, leave maintenance explicitly, then issue
fresh tokens. Unconfigured source roots retain the initial offline contract.

## Local commands and retention

These commands use the trusted local filesystem; they are not HTTP management
endpoints. Values below are explicit examples to replace with measured capacity.

```sh
gitcx operations --data-root data configure --max-bytes 4294967296 --min-free-bytes 268435456 --retained-root /srv/gitcx-backups --offline
gitcx operations --data-root data maintenance on
gitcx operations --data-root data status
gitcx backup --data-root data --destination /srv/gitcx-backups/snapshot-001 --max-bytes 1073741824 --offline
gitcx verify-snapshot /srv/gitcx-backups/snapshot-001
gitcx restore --snapshot /srv/gitcx-backups/snapshot-001 --destination /srv/gitcx-restored
gitcx retention /srv/gitcx-backups --keep 3 --before 1700000000
```

`retention_plan(directory, keep=..., before=...)` verifies direct children,
always retains at least the selected number of newest verified snapshots and
reports older complete snapshots as candidates. Incomplete/unknown entries are
reported separately. Neither API nor CLI deletes or expires anything. Exclude
snapshot writers while reviewing a plan; select any later deletion separately
after independent restore evidence and backup custody checks. Database audit,
outbox and job histories also have no automatic expiry in this milestone.

For a stale reservation, first inspect its operation and the Git/catalog outcome.
Only after every writer has stopped, use
`gitcx operations --data-root data reconcile --receipt-sha256 OBSERVED_HASH --offline`.
The checksum binds the inspected receipt. Resume maintenance or traffic explicitly
after reconciliation; the command does not recover Git journals or delete staging.

## Deployment boundary

`gitcx serve` remains an explicitly selected loopback demo. This implementation
does not select, install or run a production ASGI server, reverse proxy or TLS
service. Public deployment requires a separately reviewed server/proxy/TLS
configuration, identity bootstrap, measured storage/capacity, trusted paths,
backup custody, restore rehearsal, monitoring and rollback. Packages, releases,
listeners and outbound services are not published or deployed by these controls.
