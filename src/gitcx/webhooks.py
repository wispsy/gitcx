"""Opt-in signed delivery to explicitly pinned peers, with no DNS or redirects."""

from dataclasses import dataclass, replace
import hashlib
import hmac
import ipaddress
import json
import re
import socket
import ssl
import time
from types import MappingProxyType
from urllib.parse import urlsplit

from .authentication import TokenAuth
from .catalog import CatalogConflict, EventKind, page, timestamp
from .domain import Action, Principal, identifier
from .jobs import JobQueue, PermanentJobError, Worker, WorkerLimits, consumer_name
from .operations import managed_operation
from .permissions import PermissionDenied


DELIVERY_EVENTS = tuple(k for k in EventKind if k.value.startswith(("repository.", "receive.", "grant.", "ref-policy.")))


@dataclass(frozen=True, slots=True)
class _Destination:
    host: str
    port: int
    target: str
    tls: bool
    origin: str


def _destination(url):
    if (not isinstance(url, str) or len(url) > 2048 or
            any(ord(c) < 33 or ord(c) > 126 for c in url) or "\\" in url):
        raise ValueError("invalid webhook destination")
    parsed = urlsplit(url)
    if parsed.scheme not in ("https", "http") or parsed.username is not None or parsed.password is not None or parsed.fragment or parsed.query:
        raise ValueError("webhooks require a credential-free HTTP URL without query or fragment")
    host = parsed.hostname
    if not host or host.endswith(".") or not re.fullmatch(r"[a-z0-9.:-]+", host):raise ValueError("invalid destination host")
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    if not 1 <= port <= 65535:raise ValueError("invalid destination port")
    authority = ("["+host+"]" if ":" in host else host)
    if port != (443 if parsed.scheme == "https" else 80):authority += ":"+str(port)
    target = parsed.path or "/"
    if not target.startswith("/") or target.startswith("//") or re.search(r"%(?:0[0-9a-f]|1[0-9a-f]|7f)", target, re.I):
        raise ValueError("invalid webhook request target")
    return _Destination(host, port, target, parsed.scheme == "https", parsed.scheme+"://"+authority)


class DestinationPolicy:
    """Explicit origin → numeric peer pins; HTTPS verifies the original host.

    Public peers require global unicast IPs. Literal loopback HTTP is available
    only through an explicit test/local selection. No runtime DNS is performed.
    """

    def __init__(self, peers, *, allow_loopback_http=False):
        if type(allow_loopback_http) is not bool:raise TypeError("select loopback policy explicitly")
        if not isinstance(peers, dict) or not 1 <= len(peers) <= 32:raise ValueError("select 1–32 pinned destinations")
        selected = {}
        for origin, address in peers.items():
            destination = _destination(origin)
            if destination.origin != origin or destination.target != "/":raise ValueError("pins require canonical origins")
            peer = ipaddress.ip_address(address)
            if destination.tls:
                if not peer.is_global or peer.is_multicast or peer.is_reserved:raise ValueError("HTTPS peer must be public unicast")
                try:literal = ipaddress.ip_address(destination.host)
                except ValueError:literal = None
                if literal is not None and literal != peer:raise ValueError("literal host must match its peer")
            elif not (allow_loopback_http and peer.is_loopback and destination.host == str(peer)):
                raise ValueError("HTTP requires an explicitly selected literal loopback peer")
            selected[origin] = str(peer)
        self.peers = MappingProxyType(selected)

    def select(self, url):
        destination = _destination(url)
        peer = self.peers.get(destination.origin)
        if peer is None:raise ValueError("destination origin is not selected")
        return destination, peer


class PinnedHTTPTransport:
    """Small standard-library POST transport; caller policy supplies peer pins.

    One finite deadline covers connect/TLS/send/response headers. Response bodies
    are not read, redirects/proxies are not followed and DNS is never consulted.
    """

    def __init__(self, *, timeout=5.0, max_header_bytes=16*1024, max_payload_bytes=4096):
        if type(timeout) not in (int, float) or not 0 < timeout <= 10:raise ValueError("delivery timeout must be within 10 seconds")
        if type(max_header_bytes) is not int or not 256 <= max_header_bytes <= 64*1024:raise ValueError("invalid header budget")
        if type(max_payload_bytes) is not int or not 1 <= max_payload_bytes <= 64*1024:raise ValueError("invalid payload budget")
        self.timeout, self.max_header_bytes, self.max_payload_bytes = timeout, max_header_bytes, max_payload_bytes

    def post(self, url, payload, headers, policy):
        destination, peer = policy.select(url)
        if not isinstance(payload, bytes) or len(payload) > self.max_payload_bytes:raise PermanentJobError("delivery payload refused")
        if any(key.lower() in {"host", "content-type", "content-length", "connection"} for key in headers):
            raise PermanentJobError("reserved delivery header")
        fields = {"Host": destination.origin.split("://", 1)[1], "Content-Type": "application/json",
                  "Content-Length": str(len(payload)), "Connection": "close", **headers}
        for key, value in fields.items():
            if not re.fullmatch(r"[A-Za-z0-9-]{1,64}", key) or not isinstance(value, str) or len(value) > 256 or any(ord(c) < 32 or ord(c) > 126 for c in value):
                raise PermanentJobError("delivery headers refused")
        wire = ("POST "+destination.target+" HTTP/1.1\r\n"+"".join(k+": "+v+"\r\n" for k,v in fields.items())+"\r\n").encode("ascii")+payload
        deadline = time.monotonic()+self.timeout
        def remaining():
            value = deadline-time.monotonic()
            if value <= 0:raise TimeoutError("delivery deadline exceeded")
            return value
        address = ipaddress.ip_address(peer)
        stream = socket.socket(socket.AF_INET6 if address.version == 6 else socket.AF_INET, socket.SOCK_STREAM)
        try:
            stream.settimeout(remaining());stream.connect((peer, destination.port))
            if destination.tls:
                context = ssl.create_default_context();context.set_alpn_protocols(["http/1.1"])
                stream.settimeout(remaining());stream = context.wrap_socket(stream, server_hostname=destination.host)
            stream.settimeout(remaining());stream.sendall(wire)
            received = bytearray()
            while b"\r\n\r\n" not in received:
                stream.settimeout(remaining())
                chunk = stream.recv(min(4096, self.max_header_bytes+1-len(received)))
                if not chunk:raise ConnectionError("delivery response incomplete")
                received.extend(chunk)
                end = received.find(b"\r\n\r\n")
                if (end+4 if end >= 0 else len(received)) > self.max_header_bytes:raise ConnectionError("delivery response headers exceeded")
            match = re.fullmatch(rb"HTTP/1\.[01] ([1-5][0-9]{2})(?: [^\r\n]*)?", received.split(b"\r\n", 1)[0])
            if match is None:raise ConnectionError("delivery response invalid")
            return int(match[1])
        finally:stream.close()


@dataclass(frozen=True, slots=True)
class Webhook:
    id: str
    repository_id: str
    creator_id: str
    url: str
    credential_name: str
    after_sequence: int
    enabled: bool


class WebhookService:
    """Trusted explicit configuration/worker; credentials come from the caller."""

    def __init__(self, catalog, policy, *, credentials, transport=None, limits=None, clock=time.time):
        if not isinstance(policy, DestinationPolicy) or not callable(credentials) or not callable(clock):
            raise TypeError("select destination policy, credential provider and clock")
        self.catalog, self.policy, self.credentials = catalog, policy, credentials
        self.transport = transport or PinnedHTTPTransport();self.limits = limits or WorkerLimits()
        if not callable(getattr(self.transport, "post", None)):raise TypeError("select a delivery transport")
        if not isinstance(self.limits, WorkerLimits):raise TypeError("select WorkerLimits")
        if isinstance(self.transport, PinnedHTTPTransport) and self.transport.timeout >= self.limits.lease_seconds:
            raise ValueError("delivery deadline must be shorter than its worker lease")
        self.clock = clock

    def _get(self, webhook_id):
        identifier(webhook_id)
        row = self.catalog._connection.execute("SELECT * FROM webhooks WHERE id=?", (webhook_id,)).fetchone()
        if row is None:raise PermissionDenied("webhook not found or permission denied")
        return Webhook(*(row[key] for key in ('id','repository_id','creator_id','url','credential_name','after_sequence')), bool(row['enabled']))

    def configure(self, actor, webhook_id, repository_id, *, url, credential_name, now, after=None):
        identifier(webhook_id);consumer_name(credential_name);timestamp(now)
        self.policy.select(url)
        with self.catalog.transaction():
            actor = TokenAuth(self.catalog).revalidate(actor, now=now)
            self.catalog.get_repository(actor, repository_id, action=Action.ADMIN)
            if after is None:after = self.catalog._connection.execute("SELECT COALESCE(MAX(sequence),0) FROM outbox").fetchone()[0]
            page(1, after)
            if self.catalog._connection.execute("SELECT 1 FROM webhooks WHERE id=?", (webhook_id,)).fetchone():
                raise CatalogConflict("webhook configuration is immutable; select a new ID")
            self.catalog._connection.execute("INSERT INTO webhooks VALUES(?,?,?,?,?,?,1)", (webhook_id, repository_id, actor.user_id, url, credential_name, after))
            self.catalog._event(EventKind.WEBHOOK_CREATED, actor.user_id, repository_id, now)
            return self._get(webhook_id)

    def set_enabled(self, actor, webhook_id, enabled, *, now):
        if type(enabled) is not bool:raise TypeError("select enabled explicitly")
        with self.catalog.transaction():
            actor = TokenAuth(self.catalog).revalidate(actor, now=now);hook = self._get(webhook_id)
            self.catalog.get_repository(actor, hook.repository_id, action=Action.ADMIN)
            if hook.enabled != enabled:
                self.catalog._connection.execute("UPDATE webhooks SET enabled=? WHERE id=?", (int(enabled), webhook_id))
                self.catalog._event(EventKind.WEBHOOK_CHANGED, actor.user_id, hook.repository_id, now)
            return self._get(webhook_id)

    def _deliver(self, webhook_id, claim):
        # Hold configuration/creator authorization stable through finite I/O.
        with self.catalog.transaction():
            hook = self._get(webhook_id)
            if not hook.enabled:raise PermanentJobError("webhook disabled")
            try:
                self.catalog.get_repository(Principal(hook.creator_id), hook.repository_id, action=Action.ADMIN)
                self.policy.select(hook.url)
            except (PermissionDenied, ValueError):raise PermanentJobError("webhook authorization or destination refused") from None
            key = self.credentials(hook.credential_name)
            if not isinstance(key, bytes) or not 32 <= len(key) <= 4096:raise PermanentJobError("webhook signing key unavailable")
            event = claim.event
            payload = json.dumps({"version":1, "id":event.id, "kind":event.kind.value,
                "repository_id":hook.repository_id, "actor_id":event.actor_id, "timestamp":event.timestamp}, sort_keys=True, separators=(",", ":")).encode()
            signature = hmac.new(key, payload, hashlib.sha256).hexdigest()
            status = self.transport.post(hook.url, payload, {"X-Gitcx-Delivery":claim.idempotency_key,
                "X-Gitcx-Event":event.kind.value, "X-Gitcx-Signature":"sha256="+signature}, self.policy)
            if type(status) is not int or not 100 <= status <= 599:raise ConnectionError("invalid delivery status")
            if 200 <= status < 300:return
            if status in (408, 429) or status >= 500:raise ConnectionError("delivery temporarily refused")
            raise PermanentJobError("delivery permanently refused")

    @managed_operation("worker")
    def run_once(self, webhook_id):
        outcomes = []
        queue = JobQueue(self.catalog, limits=replace(self.limits, max_jobs=1))
        handler = lambda claim:self._deliver(webhook_id, claim)
        worker = Worker(queue, {"catalog.changed":handler, "repository.index":handler}, clock=self.clock)
        for _ in range(self.limits.max_jobs):
            hook = self._get(webhook_id)
            if not hook.enabled:break
            # Stop before claiming when the current worker policy refuses this destination.
            self.policy.select(hook.url)
            result = worker.run_once(consumer="webhook."+hook.id, resource_id=hook.repository_id,
                                     after=hook.after_sequence, event_kinds=DELIVERY_EVENTS)
            if not result:break
            outcomes.extend(result)
        return tuple(outcomes)
