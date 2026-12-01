# Durable jobs and audit queries

Schema 7 adds per-consumer leases, retry/dead-letter outcomes and a rebuildable
resource-activity projection. Audit/outbox envelopes remain transactional with
catalog mutations. Schema-6 catalogs upgrade in one SQLite transaction; failed
DDL rolls back version and rows. Back up before upgrading. Older binaries refuse
the new schema; rollback uses the backup.

Workers are explicitly invoked trusted local operations. Each process/thread
owns a separate `Catalog`. Nothing starts at import, HTTP startup or installation.

```python
from gitcx import ActivityProjection, Catalog, JobQueue, Worker

with Catalog("data/catalog.sqlite3") as catalog:
    projection = ActivityProjection(catalog)
    outcomes = Worker(JobQueue(catalog), {
        "catalog.changed": projection,
        "repository.index": projection,
    }).run_once()
```

Claims serialize in SQLite and receive unique lease tokens. Defaults: 50 jobs
per batch, a 30-second lease, five attempts, exponential delays from five seconds
capped at one hour. Expired claims recover after restart; stale/expired completion
cannot acknowledge a new claim. Completion and local acknowledgement commit
together. Interrupted final attempts become dead letters without blocking later
jobs. Trusted administrators may `retry_dead`, resetting the attempt budget and
retaining the stable job/idempotency key.

The `local` consumer acknowledges the legacy outbox. Named consumers retain
independent receipts and may consume locally acknowledged events. Select the
same name, resource/cursor and policy across restarts. A new name starts a new
consumer and may repeat history. Avoid mixing direct legacy acknowledgement
with a running local worker.

Delivery is at least once. External effects must use `claim.idempotency_key`:
crashes between an effect and completion can repeat it. `ActivityProjection` is
monotone and idempotent under repeated/out-of-order events. It indexes the last
repository event, never Git branch authority or full-text content. Audit/job and
projection queries constrain event kind as well as opaque ID, so an account or
credential with the same ID cannot enter a repository's activity. Handlers bound
their own time/effects; leases provide neither cancellation nor exactly-once
execution. No hook, helper or network call runs in the default projection.

Only fixed outcome codes persist: claimed, succeeded, retryable, permanent,
exhausted. Exception text, headers, secrets and response bodies are excluded.
Ordinary exceptions retry; `PermanentJobError` refuses work. Process interruption
leaves a recoverable lease. Trusted explicit dead-letter retry resets the stored
attempt count; this milestone retains the current outcome rather than a complete
per-attempt execution log.

Administrator-only management routes `GET /api/repositories/<id>/audit` and
`/jobs` take `limit` (1–100) and nonnegative sequence `after`. Jobs also select
`consumer`. Results exclude lease tokens/verifiers, refresh tokens and share the
concealed repository policy. `repository_activity` supplies the authorized local
projection query. Retention, compaction and a scheduled worker service remain
operational policy work. Outbound delivery is a separately selected adapter.
