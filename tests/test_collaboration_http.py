"""Real HTTP collaboration, escaped presentation and current authorization."""

import asyncio
import base64
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gitdx import Commit
from gitcx import (AccessGrant, Action, BrowserLimits, Catalog, GitdxBackend, Permission,
                   Principal, PullRequestService, RepositoryService, Slug, StorageId,
                   TokenAuth, Visibility)
from browser_fixtures import snapshots
from test_permissions import OWNER, READER, WRITER, OUTSIDER, repository

try:
    from expose_api import HTTPRequest, serve
    from gitcx.management import create_app
except ImportError:
    if os.environ.get("GITCX_REQUIRE_HTTP") == "1":raise
    serve = None


class Tags(HTMLParser):
    def __init__(self):super().__init__();self.tags = [];self.links = []
    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        if tag == "a":self.links.append(dict(attrs)["href"])


@unittest.skipIf(serve is None, "install the http extra for collaboration HTTP tests")
class CollaborationHTTPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name);self.now = 10;self.tokens = {}
        self.backend = GitdxBackend(self.root / "git")
        self.records = []
        with Catalog(self.root / "catalog.sqlite3") as catalog:
            auth = TokenAuth(catalog)
            for i, (user, action) in enumerate(((OWNER, Action.ADMIN), (READER, Action.READ), (WRITER, Action.WRITE), (OUTSIDER, Action.ADMIN))):
                catalog.create_account(user, Slug("user-" + str(i)), now=1)
                self.tokens[user] = auth.issue(Principal(user), scopes={action}, expires_at=100, now=2).reveal()
            self.read_only = auth.issue(Principal(OWNER), scopes={Action.READ}, expires_at=100, now=2).reveal()
            for number, format in enumerate(("sha1", "sha256"), 7):
                record = repository(id=str(number) * 32, slug=Slug("repo-" + format), object_format=format,
                    storage_id=StorageId.new(), visibility=Visibility.PUBLIC if format == "sha1" else Visibility.PRIVATE)
                RepositoryService(catalog, self.backend).create(Principal(OWNER), record, now=3)
                catalog.grant(Principal(OWNER), AccessGrant(record.id, WRITER, Permission.WRITE), now=3)
                catalog.grant(Principal(OWNER), AccessGrant(record.id, READER, Permission.READ), now=3)
                snapshots(self.backend.open_repository(record.storage_id))
                self.records.append(record)
        self.record = self.records[-1]
        self.path = "/api/repositories/" + self.record.id
        self.app = create_app(self.root, clock=lambda:self.now, max_body_size=4096)

    async def request(self, server, method, path, *, user=OWNER, token=None, value=None, raw=None, headers=()):
        if token is None and user is not None:token = self.tokens[user]
        body = json.dumps(value).encode() if value is not None else raw or b""
        fields = [("Host", "localhost"), ("Content-Length", str(len(body))), *headers]
        if value is not None or raw is not None:fields.append(("Content-Type", "application/json"))
        if token is not None:fields.append(("Authorization", "Bearer " + token))
        wire = (f"{method} {path} HTTP/1.1\r\n" + "".join(k + ": " + v + "\r\n" for k, v in fields) + "\r\n").encode() + body
        host, port = server.sockets[0].getsockname()[:2]
        reader, writer = await asyncio.open_connection(host, port)
        try:
            writer.write(wire);await writer.drain()
            response = await asyncio.wait_for(reader.read(), 5)
        finally:writer.close();await writer.wait_closed()
        head, payload = response.split(b"\r\n\r\n", 1);lines = head.split(b"\r\n")
        response_headers = dict(line.decode().split(": ", 1) for line in lines[1:])
        value = json.loads(payload) if response_headers.get("content-type", "").startswith("application/json") else payload
        return int(lines[0].split()[1]), response_headers, value

    async def create(self, server, *, record=None, **changes):
        record = record or self.record
        value = {"title": "<script>Feature</script>", "body": "<img src=x onerror=alert(1)>",
                 "base_ref": "refs/heads/main", "head_ref": "refs/heads/feature", "method": "squash", **changes}
        status, _, pull = await self.request(server, "POST", "/api/repositories/" + record.id + "/pulls", value=value)
        self.assertEqual(status, 201, pull)
        return pull

    async def test_two_user_http_discussion_and_escaped_pages_in_both_formats(self):
        async with serve(self.app, port=0) as server:
            for record in self.records:
                pull = await self.create(server, record=record)
                api = "/api/repositories/" + record.id + "/pulls/" + pull["id"]
                for suffix, user, value in (("comments", WRITER, {"body": "<iframe>comment</iframe>", "expected_revision": 1}),
                                            ("reviews", WRITER, {"decision": "approve", "body": "<script>review</script>", "expected_revision": 1})):
                    status, _, result = await self.request(server, "POST", api + "/" + suffix, user=user, value=value)
                    self.assertEqual(status, 201, result)
                reviews = (await self.request(server, "GET", api + "/reviews"))[2]
                self.assertEqual(reviews["approvals"], [WRITER])
                page = "/repos/" + record.id + "/pulls/" + pull["id"]
                status, headers, body = await self.request(server, "GET", page)
                self.assertEqual(status, 200, body)
                self.assertIn(b"Squash and merge", body)
                self.assertIn(b"&lt;script&gt;Feature", body)
                self.assertIn(b"&lt;iframe&gt;comment", body)
                self.assertIn(b"&lt;script&gt;review", body)
                self.assertIn(b"Current approvals: 1", body)
                self.assertIn(b"Selected method cannot integrate this comparison",body)
                refused=(await self.request(server,"POST",api+"/merge-preview",value={"expected_revision":1}))
                self.assertEqual(refused[0],409)
                self.assertEqual(headers["cache-control"], "no-store")
                self.assertIn("default-src 'none'", headers["content-security-policy"])
                tags = Tags();tags.feed(body.decode())
                self.assertFalse(set(tags.tags) & {"script", "iframe", "img", "form"})
                for url in tags.links:
                    if url.startswith("/"):self.assertEqual((await self.request(server, "GET", url))[0], 200, url)
                listed = (await self.request(server, "GET", "/repos/" + record.id + "/pulls"))[2]
                self.assertIn(b"Default merge method: Git default", listed)

    async def test_stale_comparisons_refresh_method_and_state_transitions(self):
        async with serve(self.app, port=0) as server:
            pull = await self.create(server)
            api = self.path + "/pulls/" + pull["id"]
            await self.request(server, "POST", api + "/reviews", user=WRITER, value={"decision": "approve", "expected_revision": 1})
            repo = self.backend.open_repository(self.record.storage_id)
            old = repo.refs.read("refs/heads/feature").oid
            previous = Commit.from_bytes(repo.objects.read(old).data, repo.object_format)
            identity = b"Example <example@example.test> 2 +0000"
            new = repo.objects.write(Commit.create(previous.tree, author=identity, committer=identity, message=b"next", parents=(old,)).to_raw())
            repo.refs.update("refs/heads/feature", new, expected=old)
            body = (await self.request(server, "GET", "/repos/" + self.record.id + "/pulls/" + pull["id"]))[2]
            self.assertIn(b"comparison is stale", body);self.assertIn(b"Current approvals: 0", body)
            status, _, value = await self.request(server, "POST", api + "/reviews", user=WRITER, value={"decision": "approve", "expected_revision": 1})
            self.assertEqual(status, 409, value)
            status, _, value = await self.request(server, "POST", api + "/refresh", value={"expected_revision": 1, "method": "no-ff"})
            self.assertEqual(status, 200, value);self.assertEqual(value["revision"], 2);self.assertEqual(value["head"], new.hex)
            self.assertEqual((await self.request(server, "POST", api + "/state", value={"expected_revision": 2, "open": False}))[2]["state"], "closed")
            self.assertEqual((await self.request(server, "POST", api + "/state", value={"expected_revision": 3, "open": True}))[2]["state"], "open")

    async def test_private_discussions_cross_repository_ids_and_scope_caps_are_concealed(self):
        async with serve(self.app, port=0) as server:
            pull = await self.create(server)
            api = self.path + "/pulls/" + pull["id"]
            for user in (OUTSIDER,):
                denied = await self.request(server, "GET", api, user=user)
                missing = await self.request(server, "GET", "/api/repositories/" + "9" * 32 + "/pulls/" + pull["id"], user=user)
                self.assertEqual(denied, missing);self.assertEqual(denied[0], 404)
            with patch.object(HTTPRequest, "json", side_effect=AssertionError("body before permission")):
                self.assertEqual((await self.request(server, "POST", api + "/comments", token=self.read_only, raw=b"bad"))[0], 404)
            public_api = "/api/repositories/" + self.records[0].id + "/pulls/" + pull["id"]
            self.assertEqual((await self.request(server, "GET", public_api))[0], 404)
            self.assertEqual((await self.request(server, "GET", "/repos/" + self.record.id + "/pulls/" + pull["id"], user=None))[0], 404)
            self.assertEqual((await self.request(server, "GET", api, user=READER))[0], 200)
            basic = base64.b64encode(("owner:" + self.tokens[OWNER]).encode()).decode()
            self.assertEqual((await self.request(server, "POST", api + "/comments", user=None, value={"expected_revision": 1, "body": "Denied"},
                headers=(("Authorization", "Basic " + basic),)))[0], 401)

    async def test_policy_management_uses_admin_permissions_and_expected_versions(self):
        async with serve(self.app, port=0) as server:
            path = self.path + "/merge-policy"
            settings = (await self.request(server, "GET", path))[2]["settings"]
            self.assertEqual(settings["default"], "git-default");self.assertIn("squash", settings["allowed"])
            value = {"expected_version": 0, "allowed": ["git-default", "no-ff", "squash"], "default": "git-default"}
            self.assertEqual((await self.request(server, "PUT", path, user=WRITER, value=value))[0], 404)
            self.assertEqual((await self.request(server, "PUT", path, value=value))[2]["version"], 1)
            self.assertEqual((await self.request(server, "PUT", path, value=value))[0], 409)
            rule = {"expected_version": 1, "pattern": "refs/heads/main", "allowed": ["squash"], "linear_history": True}
            self.assertEqual((await self.request(server, "PUT", path + "/rules", value=rule))[2]["version"], 2)
            self.assertEqual((await self.request(server, "DELETE", path + "/rules", value={"expected_version": 2, "pattern": "refs/heads/main"}))[2]["version"], 3)

    async def test_expiry_after_body_read_cannot_create_or_review(self):
        original = HTTPRequest.json
        async def expires(request):
            value = await original(request);self.now = 100;return value
        async with serve(self.app, port=0) as server:
            with patch.object(HTTPRequest, "json", expires):
                status, _, _ = await self.request(server, "POST", self.path + "/pulls", value={"title": "Expired", "base_ref": "refs/heads/main", "head_ref": "refs/heads/feature"})
            self.assertEqual(status, 401)
        with Catalog(self.root / "catalog.sqlite3") as catalog:
            self.assertFalse(PullRequestService(catalog, self.backend).list(Principal(OWNER), self.record.id))

    async def test_invalid_bodies_queries_and_output_limits_are_bounded(self):
        async with serve(self.app, port=0) as server:
            pull = await self.create(server)
            for query in ("limit=1&limit=2", "after=-1", "unknown=x"):
                self.assertEqual((await self.request(server, "GET", self.path + "/pulls?" + query))[0], 400)
            for value in ({"title": "Bad", "base_ref": "main", "head_ref": "feature"},
                          {"title": "Bad", "base_ref": "refs/heads/main", "head_ref": "refs/heads/feature", "extra": True}):
                self.assertEqual((await self.request(server, "POST", self.path + "/pulls", value=value))[0], 400)
            self.assertEqual((await self.request(server, "PUT", self.path + "/merge-policy", value={"expected_version": 0, "allowed": {"squash": False}, "default": "squash"}))[0], 400)
            self.assertEqual((await self.request(server, "PUT", self.path + "/merge-policy/rules", value={"expected_version": 0, "pattern": "main", "allowed": ["squash"]}))[0], 400)
            self.assertEqual((await self.request(server, "POST", self.path + "/pulls", raw=b"x" * 4097))[0], 413)
        small = create_app(self.root, clock=lambda:self.now, browser_limits=BrowserLimits(max_output_bytes=1024))
        async with serve(small, port=0) as server:
            self.assertEqual((await self.request(server, "GET", "/repos/" + self.record.id + "/pulls/" + pull["id"]))[0], 413)


if __name__ == "__main__":unittest.main()
