# Pull requests and merge policies

Current source provides durable pull-request records, comments, reviews and
versioned merge-method settings through explicit Python services. Managed Git
refs remain authoritative; the catalog stores reviewed snapshots, not a second
branch-tip database. Checked merge publication uses the qualified bare merge
API from Gitdx with current collaboration and authorization checks.

`MergeService.prepare(actor, pull_id, expected_revision=...)` previews the exact
native target, tree and parents through the published Gitdx backend. It writes
no Git objects/refs or collaboration records. Its fingerprint binds the reviewed
request, method, policy versions and complete generated pack. New commits use
explicit service attribution (`Gitcx <gitcx@localhost>`) and the reviewed
revision's timestamp; existing authors/signatures are not claimed for new commits.
Fast-forward and already-integrated plans retain the existing commit identity.

Previews refuse stale snapshots, disabled methods, conflicts and exhausted
engine budgets. Linear-history rules check actual resulting topology, including
interior merge commits introduced by a fast-forward. That policy query uses the
engine's bounded history walk (10,000 commits and 8 MiB per walk by default);
larger histories require an explicitly selected budget. Previewing remains
separate from checked publication and its fresh authorization/review checks.

## Methods and settings

The initial default is normal Git behavior: fast-forward when possible, otherwise
create a two-parent merge commit. The four distinct method names are:

| Method | Intended result |
| --- | --- |
| `git-default` | Fast-forward when possible; otherwise merge commit |
| `ff-only` | Fast-forward or refuse divergence |
| `no-ff` | Merge commit even when fast-forwardable |
| `squash` | One merged-content commit with the current base as sole parent |

`MergePolicyService` reads settings and allows administrators to configure
allowed methods/defaults with an expected policy version. `MergeRule` records
restrict destination branches by exact name or a single trailing `/*` prefix.
All matching rules intersect; an exact rule cannot relax broader restrictions.
An empty branch method set disables merging there. A default excluded by branch
rules requires an explicit permitted choice, rather than silently substituting
another method.

Linear-history rules exclude `no-ff`. `git-default` remains eligible for a
fast-forward, but publication must refuse its divergent two-parent result under
that rule. Method configuration describes permission, not proof that an engine
method is available. Rebase replay and additional content strategies retain
separate contracts before being exposed as supported methods.

```python
from gitcx import MergeMethod, MergePolicyService, PullRequestService

policy = MergePolicyService(catalog)
settings = policy.settings(actor, repository_id)
policy.configure(
    actor, repository_id,
    allowed={MergeMethod.GIT_DEFAULT, MergeMethod.NO_FF, MergeMethod.SQUASH},
    default=MergeMethod.GIT_DEFAULT,
    expected_version=settings.version,
)

service = PullRequestService(catalog, backend)
pull = service.create(
    actor, repository_id, title="Integrate feature", body="Review context",
    base_ref="refs/heads/main", head_ref="refs/heads/feature",
    method=MergeMethod.SQUASH,
)
```

## Reviewed snapshots and discussion

A request has a stable ID and per-repository number, explicit base/head refs
and native-format commit IDs, a selected method, revision and policy versions.
Create requires a ready managed repository and two distinct direct branches.
`comparison()` derives bounded diffs from the saved Git commits and reports
whether current branch tips or either policy version changed. It never
silently adopts a newer head while displaying a reviewed comparison.

`refresh(expected_revision=...)` explicitly adopts current branch/policy
snapshots or a newly selected method. A changed snapshot increments the request
revision. Closing/reopening also increments it; reopening captures fresh tips.
Every prior review stays in history but ceases to approve the new revision.
Deleted source branches leave historical comparisons readable and stale.

Comments and reviews require current write access and authenticated accounts.
Readers can inspect permitted discussions; public visibility grants no write
capability. Authors cannot approve/block their own requests. Reviews select
`approve`, `request-changes` or `comment`, and require fresh compared tips and
policy versions. The latest non-comment decision per reviewer determines their
current decision; a comment does not dismiss an approval. Review summaries
exclude stale revisions and reviewers who have lost write permission.

```python
service.comment(actor, pull.id, body="Review context", expected_revision=pull.revision)
service.review(reviewer, pull.id, decision="approve", body="Reviewed",
               expected_revision=pull.revision)
summary = service.review_summary(actor, pull.id)
```

Each collection has bounded pagination. Titles are at most 256 UTF-8 bytes,
bodies/comments/review text at most 64 KiB, and each request has at most 1000
comments and 1000 reviews. NUL is refused. Text remains text for escaped
presentation. Credential activity/scope and repository grants are refreshed
through the shared authentication policy.

Schema 10 upgrades preserve the existing catalog. Request/settings mutations,
audit events and outbox rows share one SQLite transaction. Expected revisions
and serialized numbering handle competing writers; an audit failure rolls back
the associated state. Comparison/review summaries are advisory; publication repeats
authorization, current protections, method eligibility, reviews and both
expected tips under the catalog/ref locks.

## Checked publication and recovery

`MergeService.publish(actor, checked)` recomputes the canonical proposal, refreshes
write credentials/grants and current reviews, and retains catalog exclusion
before acquiring both engine ref locks. Required reviews need a fresh approval
from another current writer; current change requests block publication. Matching
method/protection rules and actual linear topology remain enforced. Ordinary
receive-pack continues to refuse review-required pushes.

Hosted publication retains SHA-256-only qualified Linux storage and explicit
untrusted ingestion. Only the destination changes; the source branch is guarded
read-only. Already-integrated heads require explicit closure instead of a new
publication. This is not an atomic transaction between Git refs and the catalog.
Default preview tree/content and pack bytes are capped to the selected receive
wire budget (16 MiB); callers can select typed engine budgets explicitly.

Each attempt has a durable receive receipt linked to its pull revision, method,
fingerprint, exact target/tree and resulting parents. Only an accepted matching
Git transaction marks the request merged and emits its merge/index event.
Rejected attempts leave it open. Unknown/prepared attempts block another merge
in the repository and block refreshing or closing that request until resolved.
Discussion history remains available.

`MergeService.operation()` reads a freshly authorized receipt. Administrators can
explicitly call `recover()` for repository ref-journal recovery; a recovered
transaction only completes this merge when its recorded ID matches. An observed
accepted receipt retained after catalog finalization failure can be completed
without guessing from later branch tips. A crash with no tied Git receipt stays
unknown and needs owner reconciliation. Engine recovery retains its refusal of
foreign locks, corrupt journals and later conflicting ref edits.

## HTTP and browser views

`GET /repos/{repository_id}/pulls` lists accessible requests and the repository's
default merge method. `GET /repos/{repository_id}/pulls/{pull_request_id}` shows
the reviewed comparison, method, state, current approval count and paged
discussion. Branch/commit links retain exact saved snapshots. Stale comparisons
are clearly marked. Titles, messages, file patches, author names and discussions
use the repository browser's escaped text presentation, output limit, no-store
headers and restrictive content policy.

Public repository discussions can be read anonymously; private views use the
existing Basic-token/Bearer browser authorization. Browser pages are read-only.
Mutations use the management API's explicit Bearer authorization, bounded JSON
body and authentication refresh after body reading. Basic browser credentials
cannot authorize JSON mutations. Checked publication uses the selected published
backend; browser pages remain read-only.

All API paths below begin with `/api/repositories/{repository_id}`:

| Method and suffix | Purpose |
| --- | --- |
| `GET /pulls` | List requests with numeric `limit`/`after` pagination |
| `POST /pulls` | Create with `title`, `base_ref`, `head_ref`; optional `body`/`method` |
| `GET /pulls/{id}` | Read a permitted request snapshot |
| `POST /pulls/{id}/refresh` | Refresh using `expected_revision`; optional `method` |
| `POST /pulls/{id}/state` | Close/reopen using `expected_revision` and boolean `open` |
| `GET, POST /pulls/{id}/comments` | Page comments or append `body` with `expected_revision` |
| `GET, POST /pulls/{id}/reviews` | Page reviews/current decisions or submit `decision`, `expected_revision` and optional `body` |
| `POST /pulls/{id}/merge-preview` | Read the exact target/tree/parents using `expected_revision` |
| `POST /pulls/{id}/merge` | Publish using `expected_revision` and the preview's `proposal` fingerprint |
| `GET /pulls/{id}/merges` | Page outcome receipts using `limit` and opaque `after` operation ID |
| `GET /merges/{operation_id}` | Read an authorized operation receipt |
| `POST /merges/{operation_id}/recover` | Administrator repository-journal recovery with an empty JSON object |
| `GET /merge-policy` | Read settings and branch rules |
| `PUT /merge-policy` | Configure `allowed` array, `default` and `expected_version` as administrator |
| `PUT /merge-policy/rules` | Set `pattern`, `allowed`, `expected_version` and optional `linear_history` |
| `DELETE /merge-policy/rules` | Delete `pattern` using `expected_version` as administrator |

Create/comment/review return 201. Stale revisions/policies return 409; unavailable
or denied resources are concealed as 404. Invalid fields/refs return 400 and
excessive bodies/output return 413. Responses and rendered errors omit raw
credentials and use no-store caching. API response OIDs are native full hex
values; browser Git paths remain byte-preserving through the existing views.

Merge preview requires read access; publication requires current write access and
an exact fingerprint from the preview. Completed publication returns 200;
rejected/unknown operations return 409 with the durable receipt. Method/conflict
refusals return 409, exhausted limits return 413 and capacity returns 503. Invalid
write profiles are explicit refusals. Operation IDs remain concealed across
repository paths and private access boundaries.

Publication and recovery must own their catalog transaction boundaries; trusted
Python callers invoke them outside an enclosing `Catalog.transaction()`. HTTP
workers use an independent catalog handle after short authentication, allowing
prepared receipts to commit before Git writes. Expensive preparation releases
the catalog lock and revalidates its snapshot afterward. Two concurrent merge
workers are admitted by default (`max_merges` selects 1–16); cancelled requests
retain admission until their worker actually exits.
