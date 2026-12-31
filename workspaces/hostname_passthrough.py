"""Bounded raw HTTPS streaming: unrestricted for allow-all, server-name-validated otherwise (ADR 0026 amendment 2026-09-18).

This module also holds the parts of the pass-through path:

- the dial request checks (`_request`, `_dial_result`, `_dial_uuid`) that the raw dialer uses;
  the HTTPS dialer fixture `HostnameTLSDialer` is removed;
- `HostnamePassthroughDialer`, the durable raw TCP dial ownership for unrestricted pass-through;
- `GenerationPassthroughGateway`, the generation-bound composition of the pass-through gateway;
- the dialer choice at the dial: an extension can give another dialer (:func:`egress_routes`).

The open edition dials with `HostnamePassthroughDialer`, under the hostname policy of the generation.
This document does not cover a dialer that an extension gives.
"""

from __future__ import annotations

import ipaddress
import math
from pathlib import Path
import select
import socket
import threading
import time
from uuid import uuid4

from .hostname_gateway import (
    DIAL_REQUEST_FIELDS,
    CachedHostnameAuthority,
    HostnameConnectionStore,
    HostnameGatewayAuditStore,
    HostnameGatewayCoordinator,
    HostnameGatewayDenied,
    HostnameGatewayError,
    _canonical,
    _dial_request,
)
from .hostname_policy import SCHEMA, HostnamePolicyError, decide_address_denial, normalize_hostname
from .hostname_policy_binding import HostnamePolicyBindingError, binding_covers
from .hostname_state import (
    HostnameOperation as Op,
    execute as _hostname_execute,
    begin as _hostname_begin,
    selected_store as _hostname_selected_store,
    memory_records,
)
from .http_request_head import RequestHeadUnobservable, host_name, read_request_head
from .identifiers import validators
from .network_platform_denials import host_interface_addresses
from .tls_client_hello import ClientHelloUnobservable, read_client_hello, server_name


REQUEST_FIELDS = DIAL_REQUEST_FIELDS | {"request_digest"}
MAX_REQUEST_BYTES = 4096


class HostnameTLSDialerError(ValueError):
    """Trusted dial input is invalid."""


_dial_canonical, _dial_digest, _dial_uuid, _dial_integer, _, _ = validators(
    HostnameTLSDialerError, "Invalid TLS dialer encoding.", maximum=MAX_REQUEST_BYTES,
    oversized="TLS dialer record exceeds its size limit.")


def public_upstream(raw):
    """The numeric public upstream address ``raw`` of a dial request, or a refusal."""
    try:
        address = ipaddress.ip_address(raw)
    except (TypeError, ValueError) as exc:
        raise HostnameTLSDialerError("TLS dial upstream must be numeric.") from exc
    if (str(address) != raw or not address.is_global
            or address.is_private or address.is_loopback or address.is_link_local
            or address.is_multicast or address.is_reserved or address.is_unspecified
            or address.version == 6 and (
                address.ipv4_mapped is not None or address.sixtofour is not None
                or address.teredo is not None)):
        raise HostnameTLSDialerError("TLS dial upstream is not a public address.")
    return address


def _request_fields(value, plain_http=False):
    """The checks of a dial request that do not depend on its upstream address: its schema, its key, its hostname,
    its protocol and port, its expiry and its digest. Gives the request with its raw upstream address; the caller
    checks that address (:func:`_request`)."""
    if not isinstance(value, dict) or set(value) != REQUEST_FIELDS:
        raise HostnameTLSDialerError("Invalid TLS dial request schema.")
    if value["schema"] != SCHEMA or type(value["schema"]) is not int:
        raise HostnameTLSDialerError("Unsupported TLS dial request schema.")
    key = _dial_uuid(value["idempotency_key"], "TLS dial idempotency key")
    try:
        hostname = normalize_hostname(value["hostname"])
    except HostnamePolicyError as exc:
        raise HostnameTLSDialerError("Invalid TLS dial hostname.") from exc
    if hostname.startswith("*.") or hostname != value["hostname"]:
        raise HostnameTLSDialerError("TLS dial hostname is not canonical.")
    # A raw pass-through dialer may also carry plain http on 80 (ADR 0134 second slice).
    if value["protocol"] != "https" and not (plain_http and value["protocol"] == "http" and value["port"] == 80):
        raise HostnameTLSDialerError("TLS dialer requires HTTPS authority.")
    port = _dial_integer(value["port"], "TLS dial port", minimum=1, maximum=65535)
    expires_at = _dial_integer(value["expires_at"], "TLS dial expiry")
    body = {field: value[field] for field in REQUEST_FIELDS if field != "request_digest"}
    if value["request_digest"] != _dial_digest(body):
        raise HostnameTLSDialerError("TLS dial request digest mismatch.")
    return {
        **body,
        "idempotency_key": key,
        "hostname": hostname,
        "port": port,
        "expires_at": expires_at,
        "request_digest": value["request_digest"],
    }


def _request(value, plain_http=False):
    """A dial request whose upstream is a public numeric address. A check refuses an address that it does not admit
    and never normalizes one: the request keeps the raw value."""
    request = _request_fields(value, plain_http)
    public_upstream(request["upstream_address"])
    return request


def _dial_result(request, status, receipt=None):
    return {
        "schema": SCHEMA,
        "idempotency_key": request["idempotency_key"],
        "request_digest": request["request_digest"],
        "status": status,
        "upstream_address": request["upstream_address"],
        "protocol": request["protocol"],
        "port": request["port"],
        "receipt": receipt,
    }


# The per-stream bound is an application guard on one runaway connection, not
# a boundary on egress: a guest may open further streams. The 64 MiB start of
# ADR 0026 cut ordinary installers (a 74 MB archive stopped at 64 MiB every
# attempt, 2026-09-23); 2 GiB covers them while a deployment may pass a lower
# ``byte_limit``.
MAX_STREAM_BYTES = 2 * 1024 * 1024 * 1024
MAX_BUFFER_BYTES = 64 * 1024
# ADR 0198 amendment: a stream reads its durable authority at most once in
# this interval. Each read takes a slot of the host-wide two-slot hostname-state
# budget; a read on each relay loop (ten a second for an idle stream) took every
# slot under a browser's open connections. The deadline is still checked on
# each loop, and a fence ends the stream within this interval.
AUTHORITY_CHECK_SECONDS = 1.0
CLIENT_HELLO_SECONDS = 5


class StreamLease:
    """One relayed stream's slot in its generation's egress service.

    The service sets ``RELAY_LEASE.value`` on the stream's own thread. ``relay_stream``
    marks the lease reclaimable when the relay starts, renews ``last`` on each chunk,
    and ends the stream within one loop once the service sets ``reclaimed``.
    A stream that never reaches ``relay_stream`` is never reclaimed.
    This is an application guard on the service's threads, not a boundary."""

    def __init__(self, label, *, clock=time.monotonic):
        self.label, self.clock = label, clock
        self.last = clock()
        self.reclaimable = False
        self.reclaimed = False

    def active(self):
        self.last = self.clock()


# The lease of the stream that the current thread relays, or none outside the egress service.
RELAY_LEASE = threading.local()


class HostnamePassthroughError(ValueError):
    """The unrestricted pass-through stream is denied or uncertain."""


class PassthroughStreamBounded(HostnamePassthroughError):
    """The host ended the stream at its byte bound: a known outcome, not an uncertain one."""


def unrestricted_passthrough(policy):
    """Permit pass-through only when no hostname-specific denial can be bypassed."""
    try:
        return (policy["mode"] == "allow-all"
                and all(policy[field] == [] for field in (
                    "restrictions", "locks", "platform_denials",
                    "mandatory_mediation")))
    except (KeyError, TypeError):
        return False


def _seconds(now):
    """A valid relay clock reading; an invalid one ends the stream."""
    if (type(now) not in (int, float) or isinstance(now, bool)
            or not math.isfinite(now) or now < 0):
        raise HostnamePassthroughError("Pass-through stream authority expired.")
    return now


def relay_stream(guest, upstream, *, current, deadline, clock=time.time, check_clock=time.monotonic,
                 byte_limit=MAX_STREAM_BYTES, initial=b"", meter=None):
    """Relay bounded bytes while exact connection authority remains current.
    ``initial`` is what the gateway already read from the guest (its ClientHello)
    and sends on unchanged first. ``meter(outbound, inbound)`` is told each
    chunk as it is read: bytes from the guest are
    outbound, bytes from the upstream inbound. When ``current`` returns a later
    integer deadline, its renewed window carries the stream to that deadline
    (ADR 0177 amendment, 2026-10-30). ``current`` runs on the first loop and
    then at most once in ``AUTHORITY_CHECK_SECONDS`` of monotonic elapsed time
    (ADR 0198). The policy clock controls only the authority deadline."""
    if (not isinstance(guest, socket.socket) or not isinstance(upstream, socket.socket)
            or not callable(current) or not callable(clock) or not callable(check_clock)
            or type(deadline) is not int or deadline < 0
            or type(byte_limit) is not int or not 1 <= byte_limit <= MAX_STREAM_BYTES
            or not isinstance(initial, (bytes, bytearray)) or len(initial) > byte_limit
            or (meter is not None and not callable(meter))):
        raise HostnamePassthroughError("Invalid pass-through stream configuration.")
    guest.setblocking(False)
    upstream.setblocking(False)
    buffers = {guest: bytearray(), upstream: bytearray(initial)}
    peers = {guest: upstream, upstream: guest}
    readable = {guest, upstream}
    shutdown_pending = set()
    total = len(initial)
    outbound = inbound = 0
    if initial and meter is not None:
        meter(len(initial), 0)
    checked_at = None
    lease = getattr(RELAY_LEASE, "value", None)
    if lease is not None:
        lease.active()
        lease.reclaimable = True
    while readable or buffers[guest] or buffers[upstream]:
        if lease is not None and lease.reclaimed:
            # The service gave this idle stream's slot to a new connection.
            return {"bytes": total, "outbound": outbound + len(initial), "inbound": inbound,
                    "outcome": "reclaimed"}
        now = _seconds(clock())
        elapsed = _seconds(check_clock())
        if checked_at is None or not 0 <= elapsed - checked_at < AUTHORITY_CHECK_SECONDS:
            checked_at = elapsed
            renewed = current()
            if type(renewed) is int and renewed > deadline:
                deadline = renewed
            now = _seconds(clock())
        if now >= deadline:
            raise HostnamePassthroughError("Pass-through stream authority expired.")
        reads = [value for value in readable
                 if len(buffers[peers[value]]) < MAX_BUFFER_BYTES]
        writes = [value for value in (guest, upstream) if buffers[value]]
        ready_read, ready_write, _errors = select.select(
            reads, writes, (), min(0.1, deadline - now))
        for source in ready_read:
            try:
                chunk = source.recv(min(16384, byte_limit + 1 - total))
            except BlockingIOError:
                continue
            if not chunk:
                readable.discard(source)
                shutdown_pending.add(peers[source])
                continue
            total += len(chunk)
            if lease is not None:
                lease.active()
            sent, received = (len(chunk), 0) if source is guest else (0, len(chunk))
            outbound += sent
            inbound += received
            if meter is not None:
                meter(sent, received)
            if total > byte_limit:
                raise PassthroughStreamBounded(
                    "Pass-through stream byte limit exceeded.")
            buffers[peers[source]].extend(chunk)
        for destination in ready_write:
            try:
                sent = destination.send(buffers[destination])
            except BlockingIOError:
                continue
            if sent <= 0:
                raise HostnamePassthroughError("Pass-through stream write failed.")
            del buffers[destination][:sent]
        for destination in tuple(shutdown_pending):
            if not buffers[destination]:
                try:
                    destination.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                shutdown_pending.discard(destination)
    return {"bytes": total, "outbound": outbound + len(initial), "inbound": inbound, "outcome": "closed"}


class HostnamePassthroughGateway:
    """Prepare, audit, stream, and terminate one unrestricted HTTPS connection."""

    def __init__(self, *, coordinator, dialer, policy, binding_store,
                 owner, generation, clock=time.time, byte_limit=MAX_STREAM_BYTES,
                 host_addresses=host_interface_addresses, window=None, meter=None, destinations=None):
        if (not callable(getattr(coordinator, "prepare", None))
                or not callable(getattr(coordinator, "execute", None))
                or not callable(getattr(coordinator, "finish", None))
                or not callable(getattr(dialer, "take", None))
                or not callable(getattr(binding_store, "current", None))
                or not callable(clock)
                or not callable(host_addresses)
                or (meter is not None and not callable(meter))
                or (destinations is not None and not callable(getattr(destinations, "connection", None)))
                or type(byte_limit) is not int
                or not 1 <= byte_limit <= MAX_STREAM_BYTES):
            raise HostnamePassthroughError(
                "Pass-through gateway dependencies are unavailable.")
        self.meter, self.destinations = meter, destinations
        self.coordinator = coordinator
        self.dialer = dialer
        self.policy = policy
        self.bindings = binding_store
        self.owner = owner
        self.generation = generation
        self.clock = clock
        self.byte_limit = byte_limit
        self.host_addresses = host_addresses
        # An explicit window selects a predecessor window the generation kept
        # under a pure widening (ADR 0121); None selects the current window.
        self.window = window

    def _refused(self, attempt):
        """A connection the gateway refused counts for its mapped hostname in the destination meter."""
        if self.destinations is not None:
            self.destinations.connection(attempt["hostname"], "hostname", denied=True)

    def _address_denial(self, attempt):
        """The denial of the attempt's upstream by the address policy or by this host's own addresses, or None. An
        attempt without an upstream is denied, so that the gateway aborts it and records the denial."""
        if attempt["upstream_address"] is None:
            return {"decision": "deny", "reason": "platform-denied"}
        denial = decide_address_denial(
            self.policy,
            address=attempt["upstream_address"],
            protocol="tcp",
            port=attempt["port"],
            at=self._now(),
        )
        if attempt["upstream_address"] in self.host_addresses():
            denial = {
                "decision": "deny",
                "reason": "platform-denied",
            }
        return denial

    def _metered_path(self, connection):
        """The metering path of a connection that the dialer gave."""
        return "hostname"

    def _metered(self, hostname, path, sent, received):
        if self.meter is not None:
            self.meter(path, sent, received)
        if self.destinations is not None:
            self.destinations(hostname, path, sent, received)

    def _now(self):
        value = self.clock()
        if (type(value) not in (int, float) or isinstance(value, bool)
                or not math.isfinite(value) or value < 0):
            raise HostnamePassthroughError("Pass-through clock is invalid.")
        return math.floor(value)

    def handle(self, guest, *, synthetic_destination, protocol="https", port=443):
        if (protocol, port) not in (("https", 443), ("http", 80)):
            raise HostnameGatewayDenied("Hostname pass-through carries https on 443 or http on 80 only.")
        # allow-all with nothing to bypass relays raw; every other policy is
        # server-name-validated: the guest's ClientHello must name exactly the
        # hostname its synthetic destination maps to, and the dial goes only
        # to that hostname's resolved address (ADR 0026 amendment 2026-09-18).
        # The HTTP authority inside the tunnel is not seen; that residual is
        # the amendment's stated limit.
        validated = not unrestricted_passthrough(self.policy)
        now = self._now()
        try:
            if self.window is None:
                binding = self.bindings.current(
                    self.policy,
                    owner=self.owner,
                    generation=self.generation,
                    now=now,
                )
            else:
                binding = self.bindings.require(
                    self.policy,
                    owner=self.owner,
                    generation=self.generation,
                    window=self.window,
                    now=now,
                )
        except HostnamePolicyBindingError as exc:
            raise HostnameGatewayDenied(
                "Hostname pass-through window is unavailable.") from exc
        kwargs = {
            "owner": self.owner,
            "generation": self.generation,
            "window": binding["window"],
        }
        attempt = self.coordinator.prepare(
            self.policy,
            attempt_id=str(uuid4()),
            connection_id=str(uuid4()),
            **kwargs,
            synthetic_destination=synthetic_destination,
            protocol=protocol,
            port=port,
            now=now,
        )
        prefix = b""
        if validated:
            try:
                if protocol == "http":
                    # Plain http names its host in the request head, checked like a server name.
                    prefix = read_request_head(
                        guest, deadline=self.clock() + CLIENT_HELLO_SECONDS, clock=self.clock)
                    named = host_name(prefix)
                else:
                    prefix = read_client_hello(
                        guest, deadline=self.clock() + CLIENT_HELLO_SECONDS, clock=self.clock)
                    named = server_name(prefix)
            except (ClientHelloUnobservable, RequestHeadUnobservable) as exc:
                self.coordinator.abort(attempt["attempt_id"], **kwargs, now=self._now())
                self._refused(attempt)
                raise HostnameGatewayDenied(
                    "Pass-through server name is unobservable.") from exc
            if named != attempt["hostname"]:
                self.coordinator.abort(attempt["attempt_id"], **kwargs, now=self._now())
                self._refused(attempt)
                raise HostnameGatewayDenied(
                    "Pass-through server name does not match the mapped hostname.")
        address_denial = self._address_denial(attempt)
        if address_denial is not None:
            self.coordinator.abort(
                attempt["attempt_id"], **kwargs, now=self._now())
            self._refused(attempt)
            raise HostnameGatewayDenied(
                "Hostname upstream is denied by address policy.")
        result = self.coordinator.execute(
            self.policy, attempt["attempt_id"], **kwargs, now=self._now())
        if result["state"] != "connected" or result["dial_receipt"] is None:
            return {"outcome": result.get("terminal_outcome", "failed"), "bytes": 0}
        request = _dial_request(result)
        upstream = self.dialer.take(request, result["dial_receipt"])

        def current():
            exact = self.bindings.require(
                self.policy,
                owner=self.owner,
                generation=self.generation,
                window=binding["window"],
                now=self._now(),
            )
            if not binding_covers(exact, binding):
                raise HostnamePassthroughError(
                    "Pass-through window authority changed.")
            # ADR 0177 amendment 2026-11-15: the same window, renewed, carries the stream,
            # as for a direct-address connection, so a long-lived stream keeps its window.
            return exact["expires_at"]

        outcome = "uncertain"
        try:
            path = self._metered_path(upstream)
            # The destination meter, when the service has one, counts each connection of a mapped hostname.
            if self.destinations is not None:
                self.destinations.connection(attempt["hostname"], path)
            relayed = relay_stream(
                guest,
                upstream,
                current=current,
                deadline=result["expires_at"],
                clock=self.clock,
                byte_limit=self.byte_limit,
                initial=prefix,
                meter=None if self.meter is None and self.destinations is None else (
                    lambda sent, received: self._metered(attempt["hostname"], path, sent, received)),
            )
            outcome = "closed"
            return relayed
        except HostnamePolicyBindingError as exc:
            outcome = "fenced"
            raise HostnameGatewayDenied(
                "Hostname pass-through authority was fenced.") from exc
        except PassthroughStreamBounded:
            outcome = "failed"  # the host's own decision at the bound; nothing is uncertain
            raise
        except HostnamePassthroughError:
            if self._now() >= result["expires_at"]:
                # The stream reached its authority deadline: the host's own
                # decision, recorded as at the byte bound. "expired" is not a
                # gateway outcome and was refused at completion (2026-10-03).
                outcome = "failed"
            raise
        finally:
            try:
                self.coordinator.finish(
                    attempt["attempt_id"], **kwargs,
                    outcome=outcome,
                    now=self._now(),
                )
            except HostnameGatewayError:
                if outcome != "uncertain":
                    raise


MAX_CAPACITY = 1_000_000


class HostnamePassthroughDialerError(ValueError):
    """Raw pass-through dial authority is invalid or unavailable."""


class HostnamePassthroughDialer:
    """Persist one raw public socket before exposing it to the stream relay."""

    # The connection store, the coordinator and the connection gateway of a generation gateway with this dialer
    # (:class:`GenerationPassthroughGateway`); a dialer of another kind names its own.
    connection_store_class = HostnameConnectionStore
    coordinator_class = HostnameGatewayCoordinator
    gateway_class = HostnamePassthroughGateway

    def __init__(self, path, *, connection_factory=socket.create_connection,
                 initialize=False, capacity=4096, timeout=2.0,
                 uuid_factory=uuid4, records=None):
        if (type(capacity) is not int or not 1 <= capacity <= MAX_CAPACITY
                or not callable(connection_factory) or not callable(uuid_factory)
                or type(timeout) not in (int, float) or isinstance(timeout, bool)
                or not 0.01 <= timeout <= 30):
            raise HostnamePassthroughDialerError(
                "Invalid pass-through dialer configuration.")
        self.path = Path(path)
        self.connection_factory = connection_factory
        self.capacity = capacity
        self.timeout = float(timeout)
        self.uuid_factory = uuid_factory
        self.lock = threading.RLock()
        self.live = {}
        if records is None:
            raise HostnamePassthroughDialerError('Selected current hostname capability required.')
        if initialize:
            raise HostnamePassthroughDialerError('Current hostname stores require explicit enrollment.')
        self.db = _hostname_selected_store(records, 'passthrough-dialer', (capacity,), error=HostnamePassthroughDialerError)

    def close_store(self):
        for connection in list(self.live.values()):
            try:
                connection.close()
            except OSError:
                pass
        self.live.clear()
        self.db.close()

    def _connect(self, request):
        """Open the upstream for one admitted request; a subclass may choose another path."""
        return self.connection_factory((request["upstream_address"], request["port"]), self.timeout)

    def _row(self, key):
        return _hostname_execute(self.db, Op.DIAL_GET_ATTEMPTS_REQUEST_REQUEST_DIGEST_STATE_RECEIPT_CLOSE_RECEIPT, (key,)).fetchone()

    @staticmethod
    def _same(row, request):
        return (row is not None
                and row[0] == _canonical(request).decode("ascii")
                and row[1] == request["request_digest"])

    @staticmethod
    def _request(value):
        """The checked dial request: a public numeric upstream address only."""
        return _request(value, plain_http=True)

    def reconcile(self, value):
        request = self._request(value)
        with self.lock:
            row = self._row(request["idempotency_key"])
            if row is None:
                return _dial_result(request, "absent")
            if not self._same(row, request):
                raise HostnamePassthroughDialerError(
                    "Conflicting pass-through reconciliation.")
            if row[2] == "failed":
                return _dial_result(request, "failed")
            if (row[2] == "connected"
                    and request["idempotency_key"] in self.live):
                return _dial_result(request, "connected", row[3])
            if row[2] == "closed":
                return _dial_result(request, "connected", row[3])
            return _dial_result(request, "unknown")

    def dial(self, value):
        request = self._request(value)
        encoded = _canonical(request).decode("ascii")
        with self.lock, self.db:
            _hostname_begin(self.db)
            row = self._row(request["idempotency_key"])
            if row is not None:
                if not self._same(row, request):
                    raise HostnamePassthroughDialerError(
                        "Conflicting pass-through dial attempt.")
                return self.reconcile(request)
            if _hostname_execute(self.db, Op.DIAL_RESERVE_ATTEMPTS_COUNT, ()).fetchone()[0] >= self.capacity:
                raise HostnamePassthroughDialerError(
                    "Pass-through dial capacity unavailable.")
            _hostname_execute(self.db, Op.DIAL_RESERVE_ATTEMPTS_INSERT, (request['idempotency_key'], encoded, request['request_digest']))
        connection = None
        try:
            connection = self._connect(request)
            if not isinstance(connection, socket.socket):
                raise HostnamePassthroughDialerError(
                    "Connection factory returned no socket.")
            connection.setblocking(False)
            receipt = str(self.uuid_factory())
            _dial_uuid(receipt, "pass-through dial receipt")
            with self.lock, self.db:
                _hostname_begin(self.db)
                row = self._row(request["idempotency_key"])
                if row is None or row[2] != "started" or not self._same(row, request):
                    raise HostnamePassthroughDialerError(
                        "Pass-through dial state changed before commit.")
                _hostname_execute(self.db, Op.DIAL_RESERVE_ATTEMPTS_STATE_CONNECTED_RECEIPT, (receipt, request['idempotency_key']))
                self.live[request["idempotency_key"]] = connection
                connection = None
            return _dial_result(request, "connected", receipt)
        except Exception:
            with self.lock, self.db:
                _hostname_begin(self.db)
                row = self._row(request["idempotency_key"])
                if row is not None and row[2] == "started" and self._same(row, request):
                    _hostname_execute(self.db, Op.DIAL_RESERVE_ATTEMPTS_STATE_FAILED, (request['idempotency_key'],))
            return _dial_result(request, "failed")
        finally:
            if connection is not None:
                connection.close()

    def take(self, value, receipt):
        request = self._request(value)
        receipt = _dial_uuid(receipt, "pass-through dial receipt")
        with self.lock:
            row = self._row(request["idempotency_key"])
            connection = self.live.get(request["idempotency_key"])
            if (row is None or not self._same(row, request) or row[2] != "connected"
                    or row[3] != receipt or connection is None):
                raise HostnamePassthroughDialerError(
                    "Live pass-through socket is unavailable.")
            return connection

    def close(self, value, receipt):
        request = self._request(value)
        receipt = _dial_uuid(receipt, "pass-through dial receipt")
        with self.lock, self.db:
            _hostname_begin(self.db)
            row = self._row(request["idempotency_key"])
            if (row is None or not self._same(row, request) or row[3] != receipt
                    or row[2] not in {"connected", "closed"}):
                raise HostnamePassthroughDialerError(
                    "Pass-through close authority unavailable.")
            if row[2] == "closed":
                close_receipt = row[4]
            else:
                connection = self.live.pop(request["idempotency_key"], None)
                if connection is not None:
                    connection.close()
                close_receipt = str(self.uuid_factory())
                _dial_uuid(close_receipt, "pass-through close receipt")
                _hostname_execute(self.db, Op.DIAL_FINISH_ATTEMPTS_STATE_CLOSED_CLOSE_RECEIPT, (close_receipt, request['idempotency_key']))
            return {
                "schema": 1,
                "idempotency_key": request["idempotency_key"],
                "request_digest": request["request_digest"],
                "receipt": receipt,
                "close_receipt": close_receipt,
                "status": "closed",
            }


def egress_routes():
    """docs/editions.md amendment of 2026-11-26: the route calls of the egress path, from the one tool kind of the
    ``tools`` registry that gives them (``egress_routes``). The open edition gives None: it dials as before and never
    offers a private route. The egress policy is the same in both editions."""
    from .extensions import part
    routes = part('tools', 'egress_routes')
    return None if routes is None else routes()


class GenerationPassthroughGateway:
    """Own the connection, audit, dial, and stream state for one generation, in this child's memory."""

    host_addresses = staticmethod(host_interface_addresses)

    # A byte meter ``meter(path, outbound, inbound)`` and a destination meter (as on the DNS authority) that an
    # extension gives the closed service, or None.
    meter = None
    destinations = None

    def __init__(self, dns_authority, *, connection_factory=socket.create_connection,
                 host_addresses=host_interface_addresses):
        if not callable(host_addresses):
            raise ValueError("Host interface address source is invalid.")
        self.dns = dns_authority
        self.host_addresses = host_addresses
        # The policy is read for each connection, which is refused without a
        # current one: a pure widening replaces it in place (ADR 0121), and the
        # host installs the first one only after this service is ready, while
        # packets are denied (``NodeHostnameNetwork.start``).
        root = Path(self.dns.mappings.path).parent
        capacity = self.dns.mappings.capacity
        def records(kind):
            # ADR 0026 amendment of 2026-11-12: this child alone uses the per-connection state.
            return {'records': memory_records(self.dns.generation_records(kind), kind)}
        connection_path = root / "connections.sqlite3"
        audit_path = root / "gateway-audit.sqlite3"
        dialer_path = root / "passthrough-dials.sqlite3"
        gateway_path = root / "gateway.sqlite3"
        try:
            # docs/editions.md: an extension's egress_routes part may give the dialer of this gateway (``gateway_dialer``);
            # the open edition has none and dials with HostnamePassthroughDialer. The dialer names the connection
            # store, the coordinator and the connection gateway.
            routes = egress_routes()
            options = {"connection_factory": connection_factory,
                       "capacity": capacity,
                       **records('passthrough-dialer')}
            self.dialer = (HostnamePassthroughDialer(dialer_path, **options) if routes is None else
                           routes.gateway_dialer(self, dialer_path, **options))
            self.connections = self.dialer.connection_store_class(
                connection_path,
                capacity=capacity,
                **records('connections'),
            )
            self.audit = HostnameGatewayAuditStore(
                audit_path,
                capacity=capacity,
                **records('gateway-audit'),
            )
            self.coordinator = self.dialer.coordinator_class(
                gateway_path,
                self.connections,
                self.dns.mappings,
                self.dns.bindings,
                self.audit,
                self.dialer,
                capacity=capacity,
                **records('gateway'),
            )
        except BaseException:
            self.close()
            raise

    def handle(self, connection, *, synthetic_destination, protocol="https", port=443):
        now = self.dns._now()
        # The policy and window that admitted the destination's mapping; a
        # mapping from before an adopted widening keeps its own (ADR 0121).
        authority: CachedHostnameAuthority = self.dns
        policy, binding = (authority.revalidate(synthetic_destination, protocol=protocol, port=port)
                           if (protocol, port) == ("https", 443)
                           else self.dns.admitted(synthetic_destination, now))
        now = self.dns._now()
        self.dns.audit.consume(
            policy,
            owner=self.dns.context["owner"],
            generation=self.dns.context["generation"],
            window=binding["window"],
            kind="connection",
            now=now,
        )
        gateway = self.dialer.gateway_class(
            coordinator=self.coordinator,
            dialer=self.dialer,
            policy=policy,
            binding_store=self.dns.bindings,
            owner=self.dns.context["owner"],
            generation=self.dns.context["generation"],
            clock=self.dns.clock,
            window=binding["window"],
            host_addresses=self.host_addresses,
            meter=self.meter,
            destinations=self.destinations,
        )
        return gateway.handle(
            connection, synthetic_destination=synthetic_destination, protocol=protocol, port=port)

    def close(self):
        for name, method in (
                ("coordinator", "close"),
                ("dialer", "close_store"),
                ("audit", "close"),
                ("connections", "close")):
            value = getattr(self, name, None)
            if value is not None:
                try:
                    getattr(value, method)()
                finally:
                    setattr(self, name, None)
