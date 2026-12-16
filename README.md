<table>
  <tr>
    <td><img src="https://raw.githubusercontent.com/wispsy/gitcx/main/docs/assets/gitcx-avatar.png" width="75" alt="" /></td>
    <td>
      <h1>gitcx</h1>
      <a href="https://pypi.org/project/gitcx/"><img src="https://img.shields.io/pypi/v/gitcx" alt="PyPI" /></a>
      <a href="https://pypi.org/project/gitcx/"><img src="https://img.shields.io/pypi/pyversions/gitcx" alt="Supported Python versions" /></a>
    </td>
  </tr>
</table>

Published developer preview: **[0.1.0a5](https://pypi.org/project/gitcx/0.1.0a5/)**,
paired with published `gitdx==0.1.0a3`.
The [release history](https://github.com/wispsy/gitcx/releases) records published
versions.
The selected scope includes catalog storage, repository provisioning,
authentication, the management API, bounded read-only smart HTTP and
SHA-256-only hosted receive and checked merges on qualified Linux storage,
repository browsing, collaboration/reviews and explicitly selected durable jobs.
Production qualification is unfinished. [Preview notes](docs/releases.md)
record the supported scope and remaining gates.
The project was renamed from Gittycat to avoid the existing npm command name.
Install the operations preview with `pip install "gitcx[http]==0.1.0a5"`.
Use `import gitcx` and the `gitcx` command.
See [migration instructions](docs/migration.md) for existing installations.
[Wispsy Releases](https://github.com/orgs/wispsy/projects/31)
tracks publication separately from current development.

A Git-compatible hosting and collaboration platform powered by [gitdx](https://github.com/wispsy/gitdx).

Python 3.14+ · MIT

## Quickstart

```sh
python -m pip install "gitcx[http]==0.1.0a5"
gitcx --version
gitcx serve --help
```

Development starts with the [implementation plan](IMPLEMENTATION_PLAN.md) and
[shared Project](https://github.com/orgs/wispsy/projects/30). The roadmap records
qualification targets; public deployment remains a later milestone.

Source development does not imply a published package or deployed service.

Current source also provides a [repository browser](docs/browser.md) at `/repos`
with escaped file, branch, commit and comparison views, bounded text previews
and isolated attachment downloads. It shares the existing repository/token
authorization and supports both native object formats.

[Pull-request pages and services](docs/pull-requests.md) persist reviewed base/head
snapshots, comments and fresh approvals, with versioned allowed/default merge
methods. Git-default, fast-forward-only, no-fast-forward and squash remain
distinct choices. Read-only pages show escaped comparisons and discussion;
Bearer-authenticated JSON routes manage proposals, reviews and settings.
Checked publication revalidates current reviews, permissions, protections and
both reviewed tips through the qualified bare merge engine. Previews show exact
result trees/parents; durable outcomes preserve explicit interruption recovery.

The first implementation provides immutable platform records, validated slugs
and opaque storage IDs, an explicit Git backend protocol and deny-by-default
repository permissions. [Permission contracts](docs/permissions.md) describe
anonymous, owner, organization and collaborator behavior. Discovery uses the
same read policy as repository access.

[SQLite catalog storage](docs/catalog.md) now persists identities, ownership,
repository metadata, permissions, credential metadata and a transactional audit
outbox.

[Durable workers and audit queries](docs/jobs.md) add bounded batches,
restartable leases/retries and an idempotent local activity projection. Worker
execution is explicitly selected; no background service starts automatically.
Optional [signed webhooks](docs/webhooks.md) use explicit destination/IP policy,
caller-supplied credentials and independent durable delivery receipts.

[Single-node operations](docs/operations.md) provide verified maintenance-window
snapshots, isolated restores requiring fresh tokens with webhooks disabled,
explicit quota admission and durable writer reservations. Local commands inspect
and reconcile maintenance and propose retained snapshots without deleting them.
Snapshot creation requires exclusion of every managed and external writer.

[Managed provisioning](docs/provisioning.md) now connects catalog permissions to
real Gitdx bare repositories with pending/ready recovery and an immutable backend
release.

[Personal token authentication](docs/authentication.md) provides one-time secret
delivery, expiring/revocable credentials and read/write/admin scope caps shared
by discovery and repository services. Account bootstrap and token issuance use
a trusted local catalog handle. The [optional management API](docs/management-api.md)
adds authorized JSON routes through Expose API and explicit loopback serving.
[Read-only smart HTTP](docs/smart-http.md) adds authorized discovery/upload-pack
through the same Expose API app. [Hosted receive](docs/receive.md) adds scoped,
policy-checked SHA-256 pushes with quarantined intake, audit receipts and explicit
interruption recovery. Interactive account login remains later work.

This preview also provides [branch protection and ref-change policy](docs/ref-policy.md):
versioned administrator rules, fresh token/grant checks and expected-old,
ancestry-based decisions for managed branches and tags. These read-only decisions
are rechecked under ref locks by the hosted receiver before publication.

Run `uv sync --locked` and `uv run python -m unittest discover -s tests -v`.
The [two-user hosting acceptance](docs/hosting-acceptance.md) runner checks real
stock-Git workflows, access refusal and restart, retaining a secret-free receipt.
The [installation profile](docs/installation.md) qualifies independently built
Gitdx/Gitcx artifacts and rejects backend capability mismatches.
`uv run python scripts/check_distribution.py` checks wheel/sdist installations
outside the checkout and startup with Git absent from PATH.
