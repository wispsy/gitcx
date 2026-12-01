from contextlib import contextmanager
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from gitcx import (AccessGrant, Catalog, CatalogConflict, DestinationPolicy, JobQueue, Permission,
                   PermissionDenied, PinnedHTTPTransport, Principal, Slug, WebhookService, WorkerLimits)
from test_permissions import OWNER, OUTSIDER, REPO, repository


@contextmanager
def endpoint(*, statuses=(204,), extra_header=None, slow=False):
    received = []
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, dict(self.headers), self.rfile.read(int(self.headers['Content-Length']))))
            try:
                if slow:
                    for byte in b"HTTP/1.1 204 No Content\r\n\r\n":
                        self.wfile.write(bytes((byte,)));self.wfile.flush();time.sleep(.03)
                    return
                self.send_response(statuses[min(len(received)-1, len(statuses)-1)])
                if extra_header:self.send_header("X-Large", extra_header)
                self.send_header("Location", "/unexpected")
                self.end_headers()
                self.wfile.write(b"response body is never persisted")
            except (BrokenPipeError, ConnectionResetError):pass
        def log_message(self, *args):pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
    origin = "http://127.0.0.1:"+str(server.server_port)
    try:yield origin, received
    finally:server.shutdown();server.server_close();thread.join()


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/"catalog.sqlite3";self.catalog = Catalog(self.path);self.addCleanup(self.catalog.close)
        self.catalog.create_account(OWNER, Slug("owner"), now=1)
        self.catalog.create_account(OUTSIDER, Slug("outsider"), now=1)
        self.catalog.create_repository(Principal(OWNER), repository(), now=2)
        self.now = 10;self.key = b"k"*32;self.webhook_id = "b"*32

    def service(self, origin, **options):
        policy = DestinationPolicy({origin:"127.0.0.1"}, allow_loopback_http=True)
        return WebhookService(self.catalog, policy, credentials=lambda _:self.key, clock=lambda:self.now, **options)

    def configure(self, service, origin, **options):
        return service.configure(Principal(OWNER), self.webhook_id, REPO,
            url=origin+"/events", credential_name="delivery-key", now=3, **options)

    def test_signed_delivery_has_stable_identity_redacted_payload_and_restart_progress(self):
        with endpoint() as (origin, received):
            service = self.service(origin);self.configure(service, origin, after=0)
            with patch("socket.getaddrinfo", side_effect=AssertionError("DNS must not run")):
                result = service.run_once(self.webhook_id)
            self.assertEqual(len(result), 1);self.assertEqual(result[0][1], "succeeded")
            path, headers, body = received[0]
            self.assertEqual(path, "/events");self.assertTrue(headers['X-Gitcx-Delivery'].startswith("webhook."+self.webhook_id+"."))
            self.assertEqual(headers['X-Gitcx-Signature'], "sha256="+hmac.new(self.key, body, hashlib.sha256).hexdigest())
            value = json.loads(body);self.assertEqual(set(value), {"version", "id", "kind", "repository_id", "actor_id", "timestamp"})
            self.assertEqual(value['kind'], "repository.created");self.assertNotIn(self.key, body)
            self.assertTrue(self.catalog.pending_jobs())
            with Catalog(self.path) as restarted:
                other = WebhookService(restarted, service.policy, credentials=lambda _:self.key, clock=lambda:10)
                self.assertEqual(other.run_once(self.webhook_id), ())
            self.assertEqual(len(received), 1)

    def test_new_configuration_defaults_to_future_events_and_requires_current_administrator(self):
        with endpoint() as (origin, received):
            service = self.service(origin);hook = self.configure(service, origin)
            self.assertGreater(hook.after_sequence, 0);self.assertFalse(service.run_once(hook.id))
            with self.assertRaises(CatalogConflict):self.configure(service, origin)
            with self.assertRaises(PermissionDenied):service.set_enabled(Principal(OUTSIDER), hook.id, False, now=4)
            service.set_enabled(Principal(OWNER), hook.id, False, now=4)
            self.catalog.grant(Principal(OWNER), AccessGrant(REPO, OUTSIDER, Permission.READ), now=5)
            self.assertFalse(service.run_once(hook.id));self.assertFalse(received)
            service.set_enabled(Principal(OWNER), hook.id, True, now=6)
            self.assertEqual(len(service.run_once(hook.id)), 1)
            self.assertEqual(json.loads(received[0][2])['kind'], "grant.changed")

    def test_unreachable_retry_restart_backoff_and_permanent_redirect(self):
        with endpoint(statuses=(503, 204)) as (origin, received):
            service = self.service(origin);self.configure(service, origin, after=0)
            self.assertEqual(service.run_once(self.webhook_id)[0][1], "retryable")
            self.assertFalse(service.run_once(self.webhook_id));self.now = 15
            with Catalog(self.path) as restarted:
                other = WebhookService(restarted, service.policy, credentials=lambda _:self.key, clock=lambda:15)
                self.assertEqual(other.run_once(self.webhook_id)[0][1], "succeeded")
            self.assertEqual(received[0][1]['X-Gitcx-Delivery'], received[1][1]['X-Gitcx-Delivery'])
            self.assertEqual(received[0][2], received[1][2])
        with endpoint(statuses=(302,)) as (origin, received):
            service = self.service(origin)
            service.configure(Principal(OWNER), "c"*32, REPO, url=origin+"/events", credential_name="delivery-key", now=3, after=0)
            result = service.run_once("c"*32)
            self.assertEqual(result[0][1], "permanent");self.assertEqual(len(received), 1)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0));port = listener.getsockname()[1]
        origin = "http://127.0.0.1:"+str(port);service = self.service(origin, transport=PinnedHTTPTransport(timeout=.1))
        service.configure(Principal(OWNER), "d"*32, REPO, url=origin+"/events", credential_name="delivery-key", now=3, after=0)
        self.assertEqual(service.run_once("d"*32)[0][1], "retryable")

    def test_destination_policy_rejects_private_dns_credentials_redirects_and_implicit_local_http(self):
        for url, peer in (("https://hooks.example.test", "127.0.0.1"), ("https://hooks.example.test", "10.0.0.1"),
                          ("https://hooks.example.test", "169.254.169.254"), ("https://hooks.example.test", "224.0.0.1"),
                          ("http://127.0.0.1:8000", "127.0.0.1"), ("https://127.0.0.1", "93.184.216.34")):
            with self.subTest(url=url, peer=peer), self.assertRaises(ValueError):DestinationPolicy({url:peer})
        policy = DestinationPolicy({"https://hooks.example.test":"93.184.216.34"})
        for url in ("https://user:secret@hooks.example.test/events", "https://hooks.example.test/events?token=x",
                    "https://hooks.example.test/events#x", "https://hooks.example.test:0/events", "file:///etc/passwd",
                    "https://hooks.example.test/%0d%0aInjected", "https://other.example.test/events", "https://hooks.example.test\\@evil/events"):
            with self.subTest(url=url), self.assertRaises(ValueError):policy.select(url)
        self.assertEqual(policy.select("https://hooks.example.test/events")[1], "93.184.216.34")
        with self.assertRaises(TypeError):policy.peers["new"] = "127.0.0.1"

    def test_current_creator_permission_and_credential_selection_precede_network(self):
        transport = Mock();transport.post.return_value = 204
        origin = "http://127.0.0.1:8000";service = self.service(origin, transport=transport)
        self.catalog.grant(Principal(OWNER), AccessGrant(REPO, OUTSIDER, Permission.ADMIN), now=3)
        service.configure(Principal(OUTSIDER), self.webhook_id, REPO, url=origin+"/events", credential_name="delivery-key", now=4, after=0)
        self.catalog.revoke_grant(Principal(OWNER), REPO, OUTSIDER, now=5)
        service.run_once(self.webhook_id);transport.post.assert_not_called()
        service.configure(Principal(OWNER), "c"*32, REPO, url=origin+"/events", credential_name="delivery-key", now=6, after=0)
        self.key = b"short";service.run_once("c"*32);transport.post.assert_not_called()
        rows = JobQueue(self.catalog).repository_jobs(Principal(OWNER), REPO, consumer="webhook."+"c"*32)
        self.assertTrue(any(row['code']=="permanent" for row in rows));self.assertNotIn("short", repr(rows))

    def test_http_deadline_and_header_budget_bound_malicious_endpoints(self):
        for options in ({"extra_header":"x"*1000}, {"slow":True}):
            with self.subTest(options=options), endpoint(**options) as (origin, received):
                policy = DestinationPolicy({origin:"127.0.0.1"}, allow_loopback_http=True)
                transport = PinnedHTTPTransport(timeout=.15, max_header_bytes=256)
                started = time.monotonic()
                with self.assertRaises((ConnectionError, TimeoutError)):
                    transport.post(origin+"/events", b"{}", {}, policy)
                self.assertLess(time.monotonic()-started, 1)
        with self.assertRaises(ValueError):PinnedHTTPTransport(timeout=float("nan"))
        with self.assertRaises(ValueError):self.service("http://127.0.0.1:8000", limits=WorkerLimits(lease_seconds=1))
