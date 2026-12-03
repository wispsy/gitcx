"""Escaped server-rendered repository pages and isolated blob attachments."""

from html import escape
from datetime import datetime, timezone
import re
import threading
from urllib.parse import urlencode

from expose_api import HTMLResponse, Response
from gitdx import GitdxError, MergeRefused, UnsafePath, UnsupportedFormat
from gitdx.object_store import MissingObject, ObjectLimitExceeded

from .authentication import AuthenticationError, TokenAuth
from .browsing import BrowserLimits, BrowserNotFound, BrowserService
from .catalog import Catalog, CatalogConflict
from .domain import Action, Principal, identifier
from .git_http import _credential
from .permissions import PermissionDenied
from .merge_policy import MergeMethod, MergePolicyService
from .pull_requests import PullRequestService, PullState, ReviewDecision
from .merging import MergeService


_HEADERS = {
    "Cache-Control": "no-store", "Vary": "Authorization", "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
}
_STYLE = """
body{font:16px/1.6 system-ui,sans-serif;max-width:72rem;margin:auto;padding:1rem 1.5rem;color:#202a35;background:#fbfcfe}
a{color:#1553ad;text-underline-offset:.2em;overflow-wrap:anywhere}a:focus-visible,input:focus-visible,button:focus-visible{outline:3px solid #a74b00;outline-offset:3px}
nav{display:flex;gap:1.2rem;flex-wrap:wrap;margin:1rem 0}h1{line-height:1.25;overflow-wrap:anywhere}h2{margin-top:2rem}
table{border-collapse:collapse;width:100%}th,td{text-align:left;border-bottom:1px solid #d5dce5;padding:.6rem;overflow-wrap:anywhere}
pre{overflow:auto;padding:1rem;background:#edf1f6;border:1px solid #d5dce5;border-radius:.3rem}code{overflow-wrap:anywhere}
.muted{color:#505d6d}.skip{position:absolute;left:-9999px}.skip:focus{position:static}label{display:block;margin-top:.7rem}
input{font:inherit;width:min(100%,40rem);padding:.3rem}button{font:inherit;margin:.8rem 0;padding:.4rem .8rem}
"""


def _text(value):
    text = value.decode("utf-8", "backslashreplace") if isinstance(value, bytes) else str(value)
    return escape("".join(c if c in "\n\t" or (ord(c) >= 32 and ord(c) != 127 and
        not 0x202a <= ord(c) <= 0x202e and not 0x2066 <= ord(c) <= 0x2069) else f"\\u{ord(c):04x}" for c in text))


def _url(record, view="", **query):
    path = "/repos/" + record.id + ("/" + view if view else "")
    return path + ("?" + urlencode(query) if query else "")


def _link(label, url):return '<a href="' + escape(url, quote=True) + '">' + _text(label) + "</a>"


class _Page:
    def __init__(self, title, limit, record=None):
        self.parts = [];self.size = 0;self.limit = limit
        self.add('<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                 '<title>' + _text(title) + '</title><style>' + _STYLE + '</style></head><body><a class="skip" href="#main">Skip to content</a>'
                 '<header><nav aria-label="Main">' + _link("Repositories", "/repos") +
                 (_link(record.slug.value, _url(record)) + _link("Branches", _url(record, "branches")) +
                  _link("Compare", _url(record, "compare")) + _link("Pull requests", _url(record, "pulls")) if record else "") +
                 '</nav></header><main id="main"><h1>' + _text(title) + '</h1>')

    def add(self, fragment):
        self.size += len(fragment.encode("utf-8"))
        if self.size > self.limit:raise ObjectLimitExceeded("browser rendered output exceeded")
        self.parts.append(fragment)

    def response(self, status=200):
        self.add("</main></body></html>")
        return HTMLResponse("".join(self.parts), status=status, headers=_HEADERS)


def _query(request, allowed):
    query = request.query_params
    if set(query) - set(allowed) or any(len(query.getlist(k)) != 1 for k in query):raise ValueError("invalid browser query")
    result = {key:query[key] for key in query}
    if any(len(value.encode("utf-8")) > 8192 for value in result.values()):raise ValueError("browser query too long")
    if "path" in result:
        value = result["path"]
        if not re.fullmatch(r"(?:[0-9a-f]{2})*", value):raise ValueError("path must be lowercase byte hex")
        result["path"] = bytes.fromhex(value)
    return result


def install_browser_routes(app, database, *, clock, limits=None, max_reads=4):
    limits = limits or BrowserLimits()
    if not isinstance(limits, BrowserLimits):raise TypeError("select BrowserLimits")
    if type(max_reads) is not int or not 1 <= max_reads <= 64:raise ValueError("select 1–64 concurrent browser reads")
    slots = threading.BoundedSemaphore(max_reads)

    def route(path, view):
        @app.route(path, public=True)
        def handle(request):
            if not slots.acquire(blocking=False):return failure(503, "Browser capacity reached")
            try:
                if not app.state.get("ready"):return failure(503, "Service unavailable")
                token = _credential(request)
                with Catalog(database) as catalog:
                    context = TokenAuth(catalog).request(token, now=int(clock())) if token is not None else catalog.transaction()
                    with context as selected:
                        actor = selected if token is not None else Principal(scopes=frozenset({Action.READ}))
                        service = BrowserService(catalog, app.state["backend"], limits=limits, clock=clock)
                        record = None
                        if "repository_id" in request.path_params:
                            record = catalog.get_repository(actor, identifier(request.path_params["repository_id"]))
                            if catalog.provisioning_state(record.id) != "ready":raise PermissionDenied("repository unavailable")
                        response = view(request, catalog, actor, service, record)
                        TokenAuth(catalog).revalidate(actor, now=int(clock()))
                        return response
            except AuthenticationError:return failure(401, "Authentication required", authenticate=True)
            except (PermissionDenied, BrowserNotFound, MissingObject):return failure(404, "Resource not found")
            except ObjectLimitExceeded:return failure(413, "Content exceeds browser limits")
            except (ValueError, TypeError):return failure(400, "Invalid browser request")
            except GitdxError:return failure(503, "Repository unavailable")
            finally:slots.release()
        return handle

    def failure(status, title, *, authenticate=False):
        response = _Page(title, 8192).response(status)
        if authenticate:response.headers.append((b"www-authenticate", b'Basic realm="Gitcx", charset="UTF-8"'))
        return response

    def repositories(request, catalog, actor, service, record):
        query = _query(request, ("after",));after = query.get("after", "")
        records = catalog.list_repositories(actor, limit=50, after=after, ready_only=True)
        page = _Page("Repositories", limits.max_output_bytes)
        page.add('<ul>' + "".join("<li>" + _link(r.slug.value, _url(r)) + "</li>" for r in records) + '</ul>')
        if len(records) == 50:page.add(_link("Next repositories", "/repos?" + urlencode({"after":records[-1].id})))
        if not records:page.add("<p>No accessible repositories.</p>")
        return page.response()

    def branches(request, catalog, actor, service, record):
        _query(request, ())
        _, values = service.branches(actor, record.id)
        page = _Page(record.slug.value + " · Branches", limits.max_output_bytes, record)
        page.add('<ul>' + "".join("<li>" + _link(name.removeprefix("refs/heads/"), _url(record, "tree", revision=oid.hex)) +
            " <code>" + _text(oid.hex) + "</code></li>" for name, oid in values) + "</ul>")
        if not values:page.add("<p>This repository has no branches yet.</p>")
        return page.response()

    def tree(request, catalog, actor, service, record):
        query = _query(request, ("revision", "path"))
        try:snapshot = service.tree(actor, record.id, **query)
        except BrowserNotFound:
            if not query and not service.branches(actor, record.id)[1]:return branches(request, catalog, actor, service, record)
            raise
        page = _Page(record.slug.value + " · Files", limits.max_output_bytes, record)
        page.add('<p>Commit ' + _link(snapshot.oid.hex, _url(record, "commit", revision=snapshot.oid.hex)) + '</p>')
        page.add('<p>Path: <code>' + _text(snapshot.path or b"/") + '</code></p>')
        if snapshot.path:
            parent = snapshot.path.rpartition(b"/")[0]
            page.add(_link("Parent directory", _url(record, "tree", revision=snapshot.oid.hex, path=parent.hex())))
        page.add('<table><caption>Files at this commit</caption><thead><tr><th scope="col">Name</th><th scope="col">Kind</th></tr></thead><tbody>')
        for entry in snapshot.entries:
            path = snapshot.path + (b"/" if snapshot.path else b"") + entry.name
            kind = "directory" if entry.mode == 0o40000 else "gitlink" if entry.mode == 0o160000 else "symlink" if entry.mode == 0o120000 else "file"
            label = _text(entry.name) if kind == "gitlink" else _link(entry.name, _url(record, "tree" if kind == "directory" else "blob", revision=snapshot.oid.hex, path=path.hex()))
            page.add("<tr><td>" + label + "</td><td>" + kind + "</td></tr>")
        page.add("</tbody></table>")
        return page.response()

    def blob(request, catalog, actor, service, record):
        query = _query(request, ("revision", "path"))
        if "path" not in query:raise ValueError("select a blob path")
        snapshot = service.blob(actor, record.id, **query)
        page = _Page(record.slug.value + " · File", limits.max_output_bytes, record)
        page.add('<p><code>' + _text(snapshot.path) + '</code> · ' + str(len(snapshot.data)) + ' bytes</p>')
        page.add(_link("Download attachment", _url(record, "download", revision=snapshot.oid.hex, path=snapshot.path.hex())))
        if b"\0" in snapshot.data:page.add("<p>Binary content. Use the attachment download.</p>")
        elif len(snapshot.data) > limits.max_preview_bytes:page.add("<p>Content exceeds the text preview limit. Use the attachment download.</p>")
        else:page.add("<pre><code>" + _text(snapshot.data) + "</code></pre>")
        if snapshot.mode == 0o120000:page.add("<p>Symlink target bytes; the target is never followed.</p>")
        return page.response()

    def download(request, catalog, actor, service, record):
        query = _query(request, ("revision", "path"))
        if "path" not in query:raise ValueError("select a blob path")
        snapshot = service.blob(actor, record.id, **query)
        return Response(snapshot.data, media_type="application/octet-stream", headers={**_HEADERS,
            "Content-Disposition": 'attachment; filename="repository-blob.bin"',
            "Content-Security-Policy": "default-src 'none'; sandbox"})

    def changes(page, snapshot):
        page.add("<h2>Changes</h2>")
        if not snapshot.changes:page.add("<p>No file changes.</p>")
        for change in snapshot.changes:
            page.add('<h3>' + _text(change.new_path or change.old_path) + '</h3><pre><code>' +
                     _text(change.patch(limits=limits.diff_limits())) + '</code></pre>')

    def commit(request, catalog, actor, service, record):
        snapshot = service.commit(actor, record.id, **_query(request, ("revision",)))
        page = _Page(record.slug.value + " · Commit", limits.max_output_bytes, record)
        page.add('<p><code>' + _text(snapshot.oid.hex) + '</code></p><pre>' + _text(snapshot.commit.message) + '</pre>')
        page.add(_link("Browse files", _url(record, "tree", revision=snapshot.oid.hex)))
        for parent in snapshot.commit.parents:
            page.add("<p>Parent: " + _link(parent.hex, _url(record, "commit", revision=parent.hex)) + '</p>')
        changes(page, snapshot)
        return page.response()

    def compare(request, catalog, actor, service, record):
        query = _query(request, ("base", "head"))
        page = _Page(record.slug.value + " · Compare", limits.max_output_bytes, record)
        page.add('<form method="get"><label for="base">Base commit or full ref</label><input id="base" name="base" required value="' + _text(query.get("base", "refs/heads/main")) +
            '"><label for="head">Head commit or full ref</label><input id="head" name="head" required value="' + _text(query.get("head", "refs/heads/feature")) + '"><button type="submit">Compare snapshots</button></form>')
        if query:
            if set(query) != {"base", "head"}:raise ValueError("select both comparison roots")
            snapshot = service.compare(actor, record.id, **query)
            page.add('<p>Base <code>' + _text(snapshot.base.hex) + '</code> → head <code>' + _text(snapshot.oid.hex) + '</code></p>')
            changes(page, snapshot)
        return page.response()

    method_names = {MergeMethod.GIT_DEFAULT: "Git default", MergeMethod.FF_ONLY: "Fast-forward only",
                    MergeMethod.NO_FF: "Merge commit (no fast-forward)", MergeMethod.SQUASH: "Squash and merge"}

    def cursor(value):
        if not re.fullmatch(r"[0-9]{1,19}", value):raise ValueError("invalid discussion cursor")
        return int(value)

    def pulls(request, catalog, actor, service, record):
        query = _query(request, ("after",))
        collaboration = PullRequestService(catalog, app.state["backend"], clock=clock, limits=limits)
        records = collaboration.list(actor, record.id, after=cursor(query.get("after", "0")))
        settings = MergePolicyService(catalog, clock=clock).settings(actor, record.id)
        page = _Page(record.slug.value + " · Pull requests", limits.max_output_bytes, record)
        page.add("<p>Default merge method: " + _text(method_names[settings.default]) + "</p>")
        page.add('<table><caption>Pull requests</caption><thead><tr><th scope="col">Request</th><th scope="col">State</th><th scope="col">Merge method</th></tr></thead><tbody>')
        for pull in records:
            page.add("<tr><td>" + _link("#" + str(pull.number) + " " + pull.title, _url(record, "pulls/" + pull.id)) +
                "</td><td>" + _text(pull.state.value.capitalize()) + "</td><td>" + _text(method_names[pull.method]) + "</td></tr>")
        page.add("</tbody></table>")
        if not records:page.add("<p>No pull requests yet.</p>")
        if len(records) == 50:page.add(_link("Next pull requests", _url(record, "pulls", after=records[-1].number)))
        return page.response()

    def pull_request(request, catalog, actor, service, record):
        query = _query(request, ("after_comment", "after_review"))
        collaboration = PullRequestService(catalog, app.state["backend"], clock=clock, limits=limits)
        pull = collaboration.get(actor, identifier(request.path_params["pull_request_id"]))
        if pull.repository_id != record.id:raise PermissionDenied("pull request unavailable")
        view = collaboration.comparison(actor, pull.id)
        summary = collaboration.review_summary(actor, pull.id)
        page = _Page("#" + str(pull.number) + " " + pull.title, limits.max_output_bytes, record)
        page.add("<p>" + _text(pull.state.value.capitalize()) + " · Revision " + str(pull.revision) +
                 " · " + _text(method_names[pull.method]) + "</p>")
        page.add("<p>Base: <code>" + _text(pull.base_ref) + "</code> " + _link(pull.base.hex, _url(record, "commit", revision=pull.base.hex)) +
                 "</p><p>Head: <code>" + _text(pull.head_ref) + "</code> " + _link(pull.head.hex, _url(record, "commit", revision=pull.head.hex)) + "</p>")
        page.add("<pre>" + _text(pull.body) + "</pre>")
        if view.stale:page.add('<p role="status">This comparison is stale. Refresh it before reviewing or merging.</p>')
        page.add("<p>Current approvals: " + str(len(summary.approvals)) + " · Changes requested: " + str(len(summary.changes_requested)) + "</p>")
        merging=MergeService(catalog,app.state["backend"],clock=clock,receive_limits=app.state["merge_receive_limits"])
        if pull.state is PullState.OPEN and not view.stale:
            slots=app.state["merge_slots"]
            if slots.acquire(blocking=False):
                try:
                    checked=merging.prepare(actor,pull.id,expected_revision=pull.revision)
                    page.add("<h2>Merge preview</h2><p>"+_text(method_names[pull.method])+" · "+_text(checked.prepared.plan.state)+"</p>")
                    page.add("<p>Result tree: <code>"+_text(checked.commit.tree.hex)+"</code></p><p>Parents: "+
                        " ".join("<code>"+_text(p.hex)+"</code>" for p in checked.commit.parents)+"</p>")
                except (CatalogConflict,MergeRefused,UnsafePath,UnsupportedFormat):page.add("<p>Selected method cannot integrate this comparison. Refresh the proposal or resolve source conflicts.</p>")
                except ObjectLimitExceeded:page.add("<p>Merge preview exceeds the selected resource limits.</p>")
                finally:slots.release()
            else:page.add("<p>Merge preview capacity reached. Try again shortly.</p>")
        elif pull.state is PullState.MERGED:
            row=catalog._connection.execute("SELECT m.operation_id FROM pull_merges m JOIN receive_operations r ON r.id=m.operation_id WHERE m.pull_id=? AND r.status='completed' LIMIT 1",(pull.id,)).fetchone()
            if row:
                operation=merging.operation(actor,row[0])
                page.add("<p>Merged commit: "+_link(operation["target"],_url(record,"commit",revision=operation["target"]))+"</p>")
        page.add('<p class="muted">Use the authenticated merge API to publish a reviewed proposal. These pages are read-only.</p>')
        changes(page, view.snapshot)

        def author(user_id):
            row = catalog._connection.execute("SELECT slug FROM owners WHERE id=? AND kind='user'", (user_id,)).fetchone()
            return row[0] if row else "Former account"

        def discussion(item, label):
            date = datetime.fromtimestamp(item.created_at, timezone.utc).isoformat()
            page.add("<article><h3>" + _text(label) + " · " + _text(author(item.author_id)) + "</h3><p>Revision " +
                str(item.revision) + ' · <time datetime="' + _text(date) + '">' + _text(date) + "</time></p><pre>" + _text(item.body) + "</pre></article>")

        page.add("<h2>Comments</h2>")
        comments = collaboration.comments(actor, pull.id, limit=10, after=cursor(query.get("after_comment", "0")))
        for item in comments:discussion(item, "Comment")
        if not comments:page.add("<p>No comments on this page.</p>")
        if len(comments) == 10:
            page.add(_link("Next comments", _url(record, "pulls/" + pull.id, **{**query, "after_comment": comments[-1].sequence})))
        page.add("<h2>Reviews</h2>")
        reviews = collaboration.reviews(actor, pull.id, limit=10, after=cursor(query.get("after_review", "0")))
        labels = {ReviewDecision.APPROVE: "Approved", ReviewDecision.REQUEST_CHANGES: "Changes requested", ReviewDecision.COMMENT: "Review comment"}
        for item in reviews:discussion(item, labels[item.decision])
        if not reviews:page.add("<p>No reviews on this page.</p>")
        if len(reviews) == 10:
            page.add(_link("Next reviews", _url(record, "pulls/" + pull.id, **{**query, "after_review": reviews[-1].sequence})))
        return page.response()

    route("/", repositories);route("/repos", repositories)
    for suffix, view in (("", tree), ("/tree", tree), ("/branches", branches), ("/blob", blob),
                         ("/download", download), ("/commit", commit), ("/compare", compare),
                         ("/pulls", pulls), ("/pulls/{pull_request_id}", pull_request)):
        route("/repos/{repository_id}" + suffix, view)
