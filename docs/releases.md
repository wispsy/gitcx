# Developer previews

## 0.1.0a5

Published 3 December 2026 on [PyPI](https://pypi.org/project/gitcx/0.1.0a5/)
and as a [GitHub prerelease](https://github.com/wispsy/gitcx/releases/tag/v0.1.0a5).
This preview adds single-node operations to the published 0.1.0a4
collaboration preview. Gitdx remains pinned to published 0.1.0a3 and the optional
HTTP framework to Expose API 0.2.0. Python 3.14+ is required.

- Verified maintenance-window catalog/Git snapshots with bounded component
  manifests, native object closure and explicit external-writer exclusion.
- Isolated restores preserve permissions, collaboration and audit/outbox/job
  history, revoke active credentials and disable webhooks. Incomplete targets
  cannot serve; fresh trusted-local tokens restore access after verification.
- Explicit single-node writer admission, quota/free-space reservations,
  maintenance, crash reconciliation and retained-snapshot proposals. No automatic
  deletion or expiry. Admission budgets do not establish filesystem hard quotas.
- Source/wheel/sdist acceptance uses real native Git and HTTP browser/API clients
  against restored roots, including two-user reviews and all four merge methods,
  private-access refusal, escaped pages and disabled outbound replay.

The [qualification profile](alpha-qualification.md) states the selected formats,
platforms, protocols and resource bounds. Untrusted SHA-1, other-platform hosted
writes, external/native concurrent writers, atomic files-ref visibility,
production server/proxy/TLS and public deployment remain outside this preview.
SSH, LFS, registries, hosted CI and distributed storage require separate scope.

The [release workflow](https://github.com/wispsy/gitcx/actions/runs/47135002121)
built from `8aaddb942d8d1ad814c1181f23a7087a6cf23800`, independently qualified
its selected wheel/sdist and uploaded that same pair through the configured
Trusted Publisher. Both PyPI sizes and SHA-256 hashes match the release receipt
and the prepared candidate:

| Artifact | Bytes | SHA-256 |
| --- | --- | --- |
| `gitcx-0.1.0a5-py3-none-any.whl` | 81363 | `73e359578aeafec8b22936c607d5df95416698ec2ad65ea57973dbb673364f4b` |
| `gitcx-0.1.0a5.tar.gz` | 169510 | `8c295cb786031fb627da38c304519b111029adb6350863477c1418407ba46715` |

A clean package-index installation of `gitcx[http]==0.1.0a5` resolved the exact
Gitdx/Expose API pair and passed dependency checks, isolated imports and CLI
startup without Git on PATH. Focused installed restore/quota smokes passed in
both native formats, including revoked credentials and disabled webhook replay.
The six [main source/artifact profiles](https://github.com/wispsy/gitcx/actions/runs/47129148365)
also passed for the selected source.

Users may remain pinned to 0.1.0a4. Operational rollback uses a verified snapshot
and a separate root; do not downgrade a live managed root. Restored credentials
stay revoked and webhooks disabled until explicitly selected by the operator.
The approved publication is package-only; no application was deployed.

## 0.1.0a4

This collaboration milestone selects published `gitdx==0.1.0a3` and retains
optional `expose-api==0.2.0`. Python 3.14+, the standard-library core and existing
catalog/storage/credential identities remain unchanged. See the
[release history](https://github.com/wispsy/gitcx/releases) for publication status.

- Repository browsing with escaped byte-preserving file, branch, commit and
  comparison views, bounded text and isolated downloads.
- Pull requests, comments, fresh reviews and versioned merge settings. Checked
  Git-default, ff-only, no-ff and squash merges bind exact reviewed tips,
  policy versions, result tree/parents and stable service commit attribution.
  Linear-history rules inspect actual newly introduced topology.
- Authenticated preview/publication/history/recovery APIs and read-only browser
  previews. Publication repeats credentials/grants, current reviews and methods
  under catalog/ref guards while preserving the source branch. Ordinary pushes
  cannot satisfy review requirements by themselves.
- Durable outcome receipts and explicit repository-journal recovery. Only an
  accepted matching transaction marks a request merged. Unknown outcomes stay
  open; an unavailable catalog or a later matching branch tip never implies
  success. Schema 6/9 upgrades retain existing accounts, grants, tokens and data.
- Bounded durable workers, audit queries and optional signed webhooks. Workers
  and outbound delivery run only when explicitly selected.

Source and independently installed wheel/sdist qualification exercise all three
OS profiles. Two-user HTTP/native acceptance compares exact trees/parents with
stock Git, preserves base-only squash edits, refuses stale or unauthorized
operations and verifies restart. Read-only acceptance previews all methods in
both formats without enabling unqualified hosted writes. Core imports and
runtime merge checks run without executable helpers.

Hosted writes remain SHA-256-only on qualified Linux descriptor storage. Trusted
local work and reads retain both hashes. Rebase replay, untrusted SHA-1,
unqualified-platform writes, atomic files-ref visibility, global quotas, complete
catalog/Git backup, production qualification and public deployment remain
separate work. Preparation/publication use the existing artifact identity and
installed qualification workflow; the backend manifest records actual PyPI
hashes and source/qualification provenance.

## 0.1.0a3

Early migration preview under the new **Gitcx** name. Repository, distribution,
Python namespace and CLI are now `wispsy/gitcx`, `gitcx`, `gitcx` and `gitcx`.
The former name conflicted with an existing npm/npx command. Existing catalogs,
repository ownership receipts and credentials keep their durable formats.
See [migration instructions](migration.md).

Dependencies remain published Gitdx 0.1.0a2 and optional Expose API 0.2.0.
Hosted writes remain SHA-256-only on qualified Linux storage; production
qualification is unfinished. Repository browsing, reviews and durable jobs can
follow this developer preview. Publication uses the renamed repository's
`release.yaml` workflow and `pypi` Trusted Publisher environment.

## 0.1.0a2

Published under the former `gittycat` distribution and Python namespace.

This developer preview selects published `gitdx==0.1.0a2` and Expose API 0.2.0
for the optional HTTP extra. Production qualification is unfinished. Hosted
writes remain SHA-256-only on qualified Linux descriptor storage. Both native
hash formats support trusted local provisioning and authorized read serving.

- SQLite catalog, opaque managed bare storage, scoped expiring/revocable tokens
  and versioned branch/tag policy.
- Authorized discovery/fetch over smart HTTP protocols 0/1/2.
- Bounded untrusted SHA-256 receive, publication-time credential/grant/policy
  checks, durable sanitized receipts and explicit interruption recovery.
- Repeatable two-user native-Git clone/push/fetch, access refusal and restart
  acceptance with temporary state and sanitized provenance receipts.

The wheel/sdist checks resolve the backend from the package index and reject
direct-source installations. [backend-sources.json](backend-sources.json)
records the selected published source, qualification and exact artifact hashes.
Installed version checks establish the package selection; the receipt's source
commit is linked through the published release manifest.

Linux runs the hosted-write acceptance profile. Other platforms explicitly run
read/fetch/restart acceptance and preserve hosted-write refusal. Each release
artifact must pass installed qualification before the publication workflow
uploads it. See [installation](installation.md) and
[hosting acceptance](hosting-acceptance.md) for profile-specific evidence.

Repository browsing, collaboration/reviews and durable jobs can follow this
preview. Untrusted SHA-1, other-platform hosted writes, atomic files-ref
visibility, global quotas, complete catalog/Git backup and public deployment
remain outside the selected scope. TLS/proxy and production operations require
further qualification.

## 0.1.0a1

Published under the former `gittycat` distribution and Python namespace.

Initial catalog/authentication/management preview paired with Gitdx 0.1.0a1.
The immutable [release](https://github.com/wispsy/gitcx/releases/tag/v0.1.0a1)
retains its original artifact history.
