# Pull requests and merge policies

Current source provides durable pull-request records, comments, reviews and
versioned merge-method settings through explicit Python services. Managed Git
refs remain authoritative; the catalog stores reviewed snapshots, not a second
branch-tip database. Checked merge publication is a separate integration step
requiring the qualified bare merge API from Gitdx DX-34.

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

Schema 9 upgrades preserve the existing catalog. Request/settings mutations,
audit events and outbox rows share one SQLite transaction. Expected revisions
and serialized numbering handle competing writers; an audit failure rolls back
the associated state. The foundation does not write Git refs or mark a request
merged. Comparison/review summaries are advisory; publication must repeat
authorization, current protections, method eligibility, reviews and both
expected tips under the catalog/ref locks.
