import asyncio
import base64
from html.parser import HTMLParser
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from gitdx import Blob, Commit, Tree, TreeEntry
from gitcx import (Action, BrowserLimits, BrowserService, Catalog, GitdxBackend, Principal,
                   RepositoryService, Slug, StorageId, TokenAuth, Visibility)
from browser_fixtures import snapshots
from test_permissions import OWNER, OUTSIDER, repository

try:
    from expose_api import serve
    from gitcx.management import create_app
except ImportError:
    if os.environ.get("GITCX_REQUIRE_HTTP") == "1":raise
    serve = None


class Links(HTMLParser):
    def __init__(self):super().__init__();self.links = [];self.tags = []
    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))
        if tag == "a":self.links.append(dict(attrs)["href"])


@unittest.skipIf(serve is None, "install the http extra for browser HTTP tests")
class BrowserHTTPTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name);self.now = 10;self.records = []
        self.backend = GitdxBackend(self.root/"git")
        with Catalog(self.root/"catalog.sqlite3") as catalog:
            for user, slug in ((OWNER, "owner"), (OUTSIDER, "outsider")):catalog.create_account(user, Slug(slug), now=1)
            issued = TokenAuth(catalog).issue(Principal(OWNER), scopes={Action.READ}, expires_at=100, now=2)
            self.token, self.credential_id = issued.reveal(), issued.metadata.id
            for number, format in enumerate(("sha1", "sha256"), 7):
                record = repository(id=str(number)*32, slug=Slug("repo-"+format), storage_id=StorageId.new(),
                                    object_format=format, visibility=Visibility.PUBLIC)
                RepositoryService(catalog, self.backend).create(Principal(OWNER), record, now=2)
                before, after = snapshots(self.backend.open_repository(record.storage_id))
                self.records.append((record, before, after))
            self.private = repository(storage_id=StorageId.new())
            RepositoryService(catalog, self.backend).create(Principal(OWNER), self.private, now=2)
            snapshots(self.backend.open_repository(self.private.storage_id))
        self.app = create_app(self.root, clock=lambda:self.now)

    async def get(self, server, path, *, token=None, extra=(), method="GET"):
        headers = [("Host", "localhost"), *extra]
        if token is not None:headers.append(("Authorization", "Bearer "+token))
        wire = (f"{method} {path} HTTP/1.1\r\n" + "".join(k+": "+v+"\r\n" for k,v in headers) + "\r\n").encode()
        host, port = server.sockets[0].getsockname()[:2]
        reader, writer = await asyncio.open_connection(host, port)
        try:
            writer.write(wire);await writer.drain();response = await asyncio.wait_for(reader.read(), 5)
        finally:writer.close();await writer.wait_closed()
        head, body = response.split(b"\r\n\r\n", 1);lines = head.split(b"\r\n")
        return int(lines[0].split()[1]), dict(line.decode().split(": ", 1) for line in lines[1:]), body

    async def test_navigation_commits_comparison_and_accessibility_over_http(self):
        async with serve(self.app, port=0) as server:
            status, headers, body = await self.get(server, "/repos")
            self.assertEqual(status, 200);self.assertNotIn(self.private.id.encode(), body)
            for record, before, after in self.records:
                root = "/repos/"+record.id
                status, headers, body = await self.get(server, root)
                self.assertEqual(status, 200, body);self.assertIn(b'lang="en"', body)
                self.assertIn(b'Skip to content', body);self.assertIn(b'scope="col"', body)
                self.assertIn(b'aria-label="Main"', body);self.assertEqual(headers["cache-control"], "no-store")
                self.assertEqual(headers["x-content-type-options"], "nosniff")
                self.assertIn("default-src 'none'", headers["content-security-policy"])
                parser = Links();parser.feed(body.decode())
                self.assertFalse(any(tag in ("script", "img", "iframe") for tag, _ in parser.tags))
                self.assertTrue(all(url.startswith(("/", "#")) for url in parser.links))
                for url in parser.links:
                    if not url.startswith("#"):
                        self.assertEqual((await self.get(server, url))[0], 200, url)
                self.assertIn(b"&lt;img", body)
                status, _, body = await self.get(server, root+"/tree?path="+b"dir".hex())
                self.assertEqual(status, 200);self.assertIn(b"nested.txt", body);self.assertIn(b"Parent directory", body)
                status, _, body = await self.get(server, root+"/commit?revision="+before.hex)
                self.assertEqual(status, 200);self.assertIn(b"&lt;script&gt;", body)
                self.assertNotIn(b"<script>", body)
                status, _, body = await self.get(server, root+"/compare?base="+before.hex+"&head="+after.hex)
                self.assertEqual(status, 200);self.assertIn(b"+second line", body)
                status, _, body = await self.get(server, root+"/branches")
                self.assertEqual(status, 200);self.assertIn(b"feature", body)

    async def test_escaped_text_binary_large_blobs_and_attachment_isolation(self):
        record, before, _ = self.records[0];root = "/repos/"+record.id
        repo = self.backend.open_repository(record.storage_id)
        large = repo.objects.write(Blob(b"x"*65537).to_raw())
        tree = repo.objects.write(Tree((TreeEntry(0o100644, b"large.txt", large),), repo.object_format).to_raw())
        commit = repo.objects.write(Commit.create(tree, author=b"A <a@b.test> 1 +0000", committer=b"A <a@b.test> 1 +0000", message=b"large").to_raw())
        async with serve(self.app, port=0) as server:
            for path, expected in ((b"<img src=x onerror=alert(1)>.html", b"&lt;script&gt;"),
                                   (b"binary.dat", b"Binary content"), (b"link", b"never followed"), (b"odd-\xff.txt", b"byte name")):
                status, _, body = await self.get(server, root+"/blob?path="+path.hex())
                self.assertEqual(status, 200, body);self.assertIn(expected, body);self.assertNotIn(b"<script>", body)
            status, _, body = await self.get(server, root+"/blob?path="+b"large.txt".hex()+"&revision="+commit.hex)
            self.assertEqual(status, 200);self.assertIn(b"text preview limit", body);self.assertNotIn(b"x"*100, body)
            path = b"<img src=x onerror=alert(1)>.html"
            status, headers, body = await self.get(server, root+"/download?path="+path.hex())
            self.assertEqual(status, 200);self.assertEqual(body, b"<script>alert('blob')</script>\n")
            self.assertEqual(headers["content-type"], "application/octet-stream")
            self.assertTrue(headers["content-disposition"].startswith("attachment;"))
            self.assertIn("sandbox", headers["content-security-policy"])

    async def test_private_urls_tokens_and_post_preparation_expiry(self):
        root = "/repos/"+self.private.id
        async with serve(self.app, port=0) as server:
            with patch.object(GitdxBackend, "open_repository", side_effect=AssertionError("unauthorized storage")):
                denied = await self.get(server, root)
                missing = await self.get(server, "/repos/"+"9"*32)
                self.assertEqual(denied, missing);self.assertEqual(denied[0], 404)
            self.assertEqual((await self.get(server, root, token=self.token))[0], 200)
            basic = base64.b64encode(("owner:"+self.token).encode()).decode()
            self.assertEqual((await self.get(server, root, extra=(("Authorization", "Basic "+basic),)))[0], 200)
            self.assertEqual((await self.get(server, root, token="secret-do-not-echo"))[0], 401)
            self.assertEqual((await self.get(server, root, token=self.token, extra=(("Authorization", "Bearer duplicate"),)))[0], 401)
            original = BrowserService.tree
            def expires(*args, **kwargs):
                value = original(*args, **kwargs);self.now = 100;return value
            with patch.object(BrowserService, "tree", expires):
                status, _, body = await self.get(server, root, token=self.token)
            self.assertEqual(status, 401);self.assertNotIn(b"hello.txt", body)
            self.now = 10
            with Catalog(self.root/"catalog.sqlite3") as catalog:catalog.revoke_credential(Principal(OWNER), self.credential_id, now=10)
            self.assertEqual((await self.get(server, root, token=self.token))[0], 401)

    async def test_invalid_queries_hard_output_budget_and_empty_repository(self):
        record, _, _ = self.records[0];root = "/repos/"+record.id
        with Catalog(self.root/"catalog.sqlite3") as catalog:
            empty = repository(id="9"*32, slug=Slug("empty"), visibility=Visibility.PUBLIC, storage_id=StorageId.new())
            RepositoryService(catalog, self.backend).create(Principal(OWNER), empty, now=2)
        async with serve(self.app, port=0) as server:
            for query in ("path=zz", "path=0", "path=2e2e2f78", "revision=HEAD&revision=HEAD", "unknown=x"):
                self.assertEqual((await self.get(server, root+"/tree?"+query))[0], 400, query)
            self.assertEqual((await self.get(server, root+"/blob?path="+b"missing".hex()))[0], 404)
            self.assertEqual((await self.get(server, root+"/compare?base=HEAD"))[0], 400)
            self.assertIn(b"no branches", (await self.get(server, "/repos/"+empty.id))[2])
        app = create_app(self.root, clock=lambda:self.now, browser_limits=BrowserLimits(max_output_bytes=2000))
        async with serve(app, port=0) as server:
            status, _, body = await self.get(server, root)
            self.assertEqual(status, 413);self.assertNotIn(b"hello.txt", body)
