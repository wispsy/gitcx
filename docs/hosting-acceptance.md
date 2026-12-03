# Local two-user hosting acceptance

Install the selected preview profile with `uv sync --locked --all-extras`.
The published Gitdx 0.1.0a3 artifacts, source commit and released Expose API
source/version are recorded in [backend-sources.json](backend-sources.json).
The runner verifies the installed engine version and package-index provenance,
refusing direct Git/archive installations. Its source commit is linked through
the published release manifest. No sibling checkout is selected.

On qualified Linux storage, run:

```sh
uv run --frozen --all-extras python scripts/accept_hosting.py --output /tmp/hosting-acceptance.json
```

The runner creates a temporary catalog, two private repositories, two authorized
accounts and an outsider, and binds only an ephemeral loopback listener. Real
stock Git clients clone an empty SHA-256 repository, create/commit/push main,
push a feature branch, and fetch it as the second user. Managed quota admission
is configured for the temporary root. Maintenance refuses an active user's HTTP
request, then all fixture writers/listeners stop. A verified catalog/Git snapshot
is restored into a fresh isolated root; all three old tokens refuse and fresh
tokens are issued locally. Disabled webhooks neither claim historical events
nor call the supplied transport. A new app/catalog/backend lifecycle on this
restored data accepts another feature push; the second
client fetches the resulting tip. Protected-main and outsider pushes fail while
the checked refs stay unchanged. Outsiders cannot discover or clone private
repositories. Native fsck verifies server and client storage after the workflow.

SHA-1 is qualified as a trusted-local fixture plus read serving and early hosted
write refusal. It is never passed to trusted intake as a fallback. Both formats
also run explicit read/fetch/restart checks. Tokens are created only for the
temporary fixture and injected into native client environments, never command
arguments, URLs or repository config. The catalog stores only verifiers. The
runner checks client configs and database bytes for raw credential persistence,
retains a sanitized JSON receipt, and removes all temporary repositories/accounts.
It does not change a personal repository or start a persistent/public server.

On macOS, Windows or another unqualified write platform, explicitly select:

```sh
uv run --frozen --all-extras python scripts/accept_hosting.py --read-only
```

That receipt says `read-only-native` and contains no hosted-write acceptance
claim. The full runner refuses an unqualified platform. POSIX mechanism tests
can explicitly exercise descriptor code without changing this application gate.
Linux CI runs the actual public untrusted profile; other platforms retain write
refusal and independently qualify both read formats.

Source, wheel and sdist CI retain JSON receipts for 14 days. Receipts identify
the installed engine version and published source provenance, framework source/version, Git version, selected
profile, completed checks, request/command/deadline budgets and unsupported gates.
Installed receipts also bind the Gitcx artifact hash and run outside the
source checkout. The installed runner executes from the qualification bundle
and imports only its selected environment's packages.

This prototype does not qualify untrusted SHA-1, unqualified-platform writes,
atomic files-ref visibility, filesystem hard quotas or public deployment. Production
server/TLS/proxy selection, destructive retention and
future publication remain separately selected gates. This developer preview
leaves production qualification unfinished. [Hosted receive](receive.md)
documents the per-ref/unknown outcome and recovery contracts.

## Checked merge milestone

The current driver previews all four methods through the real API in both native
formats and checks stable revision/target identity across restart. The qualified
Linux write profile performs Alice-create/Bob-review checked merges for
Git-default, ff-only, no-ff and squash. Native Git compares exact trees and parent
topology, including independent base edits in divergent squash/default cases;
source refs stay unchanged. Stale previews, missing approvals and outsider
publication are refused. Wheel/sdist runs use the same driver and selected
published backend; non-Linux receipts remain explicitly read-only.

The selected admission profile reserves a 4 GiB temporary capacity budget and
16 MiB free-space safety margin. Both object formats retain native Git fsck and
fetch checks after restoration. No production capacity is inferred from these
fixture values. [Operations](operations.md) documents the explicit offline and
external-writer contract, crash reservations, isolated restore and retention.
