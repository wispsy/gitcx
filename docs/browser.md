# Repository browser

Source development adds `BrowserService`: read-only branches, commit/tree/blob
snapshots and two-commit comparisons through the published Gitdx engine. It
supports native SHA-1 and SHA-256 repositories. HTML routes are a separate layer.

Every operation uses catalog read authorization before opening managed storage,
hides pending/private repositories, and refreshes credential scope, expiry and
revocation. Bounded preparation holds catalog exclusion; expiry is checked again
before returning. Trusted local principals and anonymous public reads use the
same repository policy as the management and Git interfaces.

Select `HEAD`, a full `refs/heads/…` or `refs/tags/…` name, or a known full commit
ID. A known commit ID selects any stored commit in the authorized repository;
this is not a reachability filter. Returned views pin links to immutable IDs.
Git byte paths traverse tree objects without opening host files. Symlinks are
displayed as blob bytes; gitlinks never trigger submodule access. Diffs compare
explicit trees; commit views compare against the first parent (empty for roots).

`BrowserLimits` defaults to 1 MiB per object, 8 MiB aggregate object reads, 4096
reads, 1000 directory entries/changed paths/branches, depth 32, path length 4096,
64 KiB text previews, 2 MiB rendered output and 500,000 diff work units. Pack
reads also enforce finite index/pack/scan/delta budgets. Limits refuse oversized
work; large-object streaming and pagination through large trees are later work.
No Git executable, filters, hooks or external UI dependency runs in this path.
