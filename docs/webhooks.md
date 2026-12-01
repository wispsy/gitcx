# Optional signed webhooks

Webhook delivery is explicitly configured and invoked through `WebhookService`.
It adds no mandatory service, dependency, HTTP management endpoint or scheduled
worker. Schema 8 stores immutable destination/credential references and its
starting outbox cursor. Signing keys are supplied at runtime and never stored in
the catalog. Create a new opaque webhook ID to change its destination or key
reference; existing configuration can only be enabled/disabled. New IDs start
independent delivery histories.

Configuration requires current repository administrator permission. Delivery
rechecks that the configuring account still has that permission. Explicitly
disabling a webhook stops future batches. Configuration/permission exclusion is
held through each finite delivery, so concurrent revocation waits for an active
delivery to settle. The default cursor excludes history already present when
configured. `after=0` explicitly selects historical replay; re-enabling a webhook
can deliver eligible events accumulated while disabled.

## Destination and credential selection

`DestinationPolicy` requires a map of exact canonical origins to numeric peer IPs.
HTTPS peers must be public unicast addresses; the TLS certificate is verified
against the original URL host using the system trust store. Pins avoid runtime
DNS, rebinding, proxy environment and private/metadata-network resolution. Peer
address changes require an explicit policy update. URL userinfo, query strings,
fragments, controls, backslashes and encoded control bytes are refused. Keep
destination paths secret-free. Redirects are never followed. Literal loopback
HTTP is available only with `allow_loopback_http=True` for selected local uses.

```python
from gitcx import Catalog, DestinationPolicy, Principal, WebhookService

# Supply a current numeric public address and a secret-free HTTPS destination.
policy = DestinationPolicy({"https://hooks.example.org": "93.184.216.34"})
with Catalog("data/catalog.sqlite3") as catalog:
    delivery = WebhookService(catalog, policy, credentials=load_signing_key)
    hook = delivery.configure(
        Principal(repository_admin_id), webhook_id, repository_id,
        url="https://hooks.example.org/events",
        credential_name="repository-hook", now=unix_time,
    )
    outcomes = delivery.run_once(hook.id)
```

The example destination is illustrative, not a configured service. The caller's
`load_signing_key(name)` returns 32–4096 secret bytes using its chosen local
credential source. Secret-provider failures retry without persisting exception
text; missing/invalid keys refuse permanently. Neither provider nor transport is
selected by package import or ordinary receive authorization. A separately
selected Requ/Apiconn adapter can implement the same `post(url, payload, headers,
policy) -> status` boundary; no such dependency is selected by this milestone.

## Delivery contract

Only repository, grant, ref-policy and receive events are eligible. A versioned
JSON payload contains event ID/kind, opaque repository/actor IDs and timestamp.
It excludes names, commit contents, credential material, request headers and
exception messages. `X-Gitcx-Delivery` is a stable per-consumer/job idempotency
key; `X-Gitcx-Signature` is `sha256=` followed by the HMAC-SHA256 of the exact
body. Receivers verify it with a constant-time comparison and deduplicate the
delivery key. Retries retain the same payload/key, including after restart.

The standard-library transport has a five-second total deadline across numeric
connect, TLS, send and response headers, a 4 KiB payload budget and 16 KiB header
budget. Response bodies are discarded. Success is 2xx; 408/429/5xx and transport
failures retry through the durable queue, while other statuses refuse permanently.
No `Retry-After` extends the configured retry budget. Custom transports/credential
providers must enforce their own time/effect bounds, and the lease must exceed
the selected transport deadline. Delivery remains at least once; an interruption
after remote acceptance can repeat the event. Current fixed outcomes/attempt
counts survive restart, and explicit dead-letter retry preserves the delivery key.

Default batches contain at most 50 deliveries. Disabled/denied configurations
never fall back to an unconfigured address or anonymous delivery. There is no
full-content indexing, untrusted URL discovery or automatic public deployment.
