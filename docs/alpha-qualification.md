# Single-node forge qualification

The 0.1.0a5 source candidate builds on published Gitcx 0.1.0a4 and selects
published Gitdx 0.1.0a3 / optional Expose API 0.2.0 on Python 3.14+. This profile
qualifies the selected single-node forge source; it does not establish public
production hosting. Package publication and deployment remain separate gates.

| Surface | Selected support and evidence |
| --- | --- |
| Installation | Source plus independent wheel/sdist environments outside the checkout; exact backend index provenance, artifact hashes and core no-helper/no-HTTP-import startup. |
| Platforms | Linux, macOS and Windows source/artifact matrices; qualified Linux descriptor storage is required for hosted writes. Other POSIX tests can exercise mechanisms without enabling public write support. |
| Object formats | Native SHA-1/SHA-256 provisioning, read serving and offline snapshots/restores; hosted receive and checked publication require native SHA-256. |
| Git transport | Real stock-Git clone/fetch in smart HTTP protocols 0/1/2, branches, tags and empty repositories; bounded receive and explicit policy/profile refusals. No cross-format transport claim. |
| Collaboration | Two authorized users and a denied outsider; native pushes/fetches, reviews, Git-default/ff-only/no-ff/squash, exact native trees/parents and preserved source refs after restoration. |
| Browser | Real HTTP clients read restored private HTML pages; escaped script-like titles and isolation headers survive restore, while outsiders see concealed refusal. Unit/HTTP suites cover byte paths, malicious HTML, isolated downloads and bounded rendering. |
| Credentials and delivery | Restored old tokens refuse, fresh local tokens inherit existing grants, raw tokens stay out of catalog/client config, and disabled webhooks cannot claim history or invoke a supplied transport. |
| Recovery and operation | Catalog migrations/rollback, pending provisioning, checked receive/merge receipts and explicit unknown outcomes; maintenance with active users, disk pressure, stale reservations, process death/fork, isolated restore and retention proposals. |

The installed driver retains sanitized JSON receipts identifying artifact hashes,
package/source selection, native Git version, selected profile, completed checks
and limits. Linux receipts say `hosted-sha256-linux`; other platforms say
`read-only-native`. CI artifacts retain these receipts for fourteen days. A
passing POSIX mechanism test is never relabeled as supported macOS hosting.

The acceptance fixture selects 16 MiB Git request bytes, 128 receive commands,
30-second engine deadlines, a 4 GiB admission capacity and 16 MiB free-space
margin. The default engine filesystem reservation is 768 MiB per hosted mutation.
Browser defaults bound graph/tree/content and rendered output independently.
Snapshot limits, catalog/provision/worker reserves, retained roots and operating
capacity are explicit selections. Fixture capacity is not a production sizing
recommendation; [operations](operations.md) states the external-writer contract.

No SSH, LFS, registries, hosted CI, distributed storage, automatic retention
deletion, operating-system hard quotas, untrusted SHA-1, unqualified-platform
writes or atomic files-ref visibility is advertised. An interrupted cross-store
operation can remain unknown and require owner reconciliation. Production
application server, reverse proxy, TLS, host/domain, monitoring and rollback
require a separate deployment proposal and explicit authorization.
