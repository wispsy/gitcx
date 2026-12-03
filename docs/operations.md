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
