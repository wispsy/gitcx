# Repository browser

Source development adds `BrowserService`: read-only branches, commit/tree/blob
snapshots and two-commit comparisons through the published Gitdx engine. It
supports native SHA-1 and SHA-256 repositories. The optional HTTP app adds HTML
routes at `/` and `/repos`, with repository pages under `/repos/<opaque-id>`.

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

## HTML navigation and downloads

Repository pages link files, branches, commits, first-parent changes and explicit
base/head comparisons. Tree/blob queries use `revision` and lowercase byte-hex
`path`, preserving names that are not UTF-8. Links pin the resolved full commit
ID. Empty repositories show the branch page. Repository listing uses 50-item
cursor pages; individual directories and branch lists refuse their configured
hard limit. Comparisons show two complete tree snapshots, rather than computing
a merge-base or predicting a merge result.

Names, messages, paths and patch bytes are escaped as HTML. Invalid UTF-8 and
control/directional characters are displayed with visible escapes. Binary data
and text beyond 64 KiB have no inline preview. `/download` returns a fixed-name
attachment with `application/octet-stream`, `nosniff` and a sandbox CSP; active
content is never rendered as a document. HTML has no scripts, a restrictive CSP,
no-store caching, no-referrer and authorization-aware variation. Semantic tables,
labelled forms, skip navigation and visible keyboard focus support navigation.

Anonymous browsing lists and opens public repositories. Private URLs conceal
missing/denied resources with the same 404 response before storage lookup.
Optional Bearer or Basic credentials use the existing token parser and are
checked before preparation and disclosure. Basic authentication is usable by
explicit clients/browser credential handling; this milestone adds no interactive
login, cookies or token-in-URL workflow. The local listener remains loopback-only.
Four browser preparations can be admitted by default, separately from Git
transfer capacity; select `browser_limits` and `max_browser_reads` in `create_app`.
