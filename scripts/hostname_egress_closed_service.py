#!/usr/bin/env python3
"""Closed DNS and gateway listeners for one unactivated ADR 0026 generation."""
import ctypes
import json
import math
import os
from pathlib import Path
import selectors
import signal
import socket
import stat
import struct
import sys
import threading
import time

STARTED = time.monotonic()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from workspaces import browser_network  # noqa: E402
from workspaces.connector_proxy_stream import (  # noqa: E402
    connect_proxy as connect_unix,
    gateway_configuration as connector_proxy_socket,
    relay_bound_stream,
)
from workspaces.address_egress import GenerationAddressGateway, original_ipv4_destination  # noqa: E402
from workspaces.hostname_egress_runtime import component_receipt, generation_context  # noqa: E402
from workspaces.hostname_egress_world import process_identity, unix_address, write_record  # noqa: E402
from workspaces.hostname_dns import GenerationDNSAuthority  # noqa: E402
from workspaces.hostname_passthrough import RELAY_LEASE, GenerationPassthroughGateway, StreamLease  # noqa: E402


MAX_DNS_BYTES = 4096
STOP = False
# ADR 0026 amendment 2026-10-03: concurrent relayed streams per generation. A
# connection past the bound is closed before its TLS handshake, which the guest
# sees as an EOF. Sixteen was too few once a workspace browser keeps its idle
# connections: a report script fetching quotes twenty seconds after the browser
# loaded an investor-relations page lost half its requests (iteration 526).
STREAM_SLOTS = 64
# An ad-heavy page held all 64 slots with idle connections to about sixty
# hosts, so every other connection was closed until the tab closed. At the bound,
# the stream idle longest (no byte either way for at least this long) gives its slot
# to the new connection. While reclaimed streams end, at most this many more relay.
STREAM_IDLE_RECLAIM_SECONDS = 5
STREAM_RECLAIM_MARGIN = 8
# A refusal or reclaim is noted at once, then summed in at most one line a minute.
STREAM_PRESSURE_NOTE_SECONDS = 60


def route_part():
    """The route part of the egress path (``egress_routes`` of the tool kinds), or None when no entry gives one."""
    from workspaces.extensions import part
    routes = part('tools', 'egress_routes')
    return None if routes is None else routes()


def route_part_proxy(authority):
    """The proxy of the route part's listener, or None when there is no route part."""
    routes = route_part()
    return None if routes is None else routes.route_proxy(authority)


def note(message):
    """One line to this generation's service log (stderr). Closed host text and
    exception class names only; a refused stream left no record anywhere, so
    two skill failures took an afternoon to place (2026-10-03)."""
    print(f"{time.strftime('%H:%M:%S')} {message}", file=sys.stderr, flush=True)


class StreamSlots:
    """The concurrent relayed streams of one generation (ADR 0026 amendment 2026-11-24).

    A resource limit on this service's relay threads and sockets, not a security boundary.
    Below the bound a new connection takes a free slot. At the bound it takes the slot of
    the stream idle longest, when that stream is in its relay and idle for at least
    ``idle`` seconds; that stream ends within one relay loop. Otherwise the new
    connection is refused. Each refusal and reclaim is counted in the service log."""

    def __init__(self, size=STREAM_SLOTS, *, idle=STREAM_IDLE_RECLAIM_SECONDS,
                 margin=STREAM_RECLAIM_MARGIN, interval=STREAM_PRESSURE_NOTE_SECONDS,
                 clock=time.monotonic, log=None):
        self.size, self.idle, self.margin, self.interval = size, idle, margin, interval
        self.clock, self.log = clock, log or note
        self.lock = threading.Lock()
        self.leases = set()
        self.refused = self.reclaimed = 0
        self.last_label = None
        self.noted = None

    def acquire(self, label):
        """A lease for a new stream to ``label``, or None when the bound refuses it."""
        with self.lock:
            now = self.clock()
            held = [lease for lease in self.leases if not lease.reclaimed]
            if len(self.leases) < self.size + self.margin:
                if len(held) < self.size:
                    return self._lease(label)
                idle = [lease for lease in held
                        if lease.reclaimable and now - lease.last >= self.idle]
                if idle:
                    min(idle, key=lambda lease: lease.last).reclaimed = True
                    self.reclaimed += 1
                    self._pressure(label, now)
                    return self._lease(label)
            self.refused += 1
            self._pressure(label, now)
            return None

    def release(self, lease):
        with self.lock:
            self.leases.discard(lease)

    def flush(self, *, force=False):
        """Write the summed refusals and reclaims once the note interval has passed."""
        with self.lock:
            self._note(self.clock(), force=force)

    def _lease(self, label):
        lease = StreamLease(label, clock=self.clock)
        self.leases.add(lease)
        return lease

    def _pressure(self, label, now):
        self.last_label = label
        self._note(now)

    def _note(self, now, *, force=False):
        if not (self.refused or self.reclaimed) or (
                not force and self.noted is not None and now - self.noted < self.interval):
            return
        holders = {}
        for lease in self.leases:
            if not lease.reclaimed:
                holders[lease.label] = holders.get(lease.label, 0) + 1
        top = sorted(holders.items(), key=lambda item: (-item[1], item[0]))[:5]
        self.log(f"stream bound {self.size} reached; {self.refused} connections closed, "
                 f"{self.reclaimed} idle streams reclaimed; last to {self.last_label}; "
                 f"held: {', '.join(f'{label} x{count}' for label, count in top)}")
        self.refused = self.reclaimed = 0
        self.noted = now


def startup_step(steps, name):
    """The seconds of this startup step, so a slow start can be split."""
    steps[name] = round(time.monotonic() - STARTED - sum(steps.values()), 3)


def stop(_signal, _frame):
    global STOP
    STOP = True


# The keys that GenerationEgressServices writes; connector_proxy only with a
# route proxy socket (ADR 0230). A writer key missing here stops every start.
CONFIG_REQUIRED = frozenset({"schema", "context", "namespace", "health_socket", "parent"})
CONFIG_OPTIONAL = frozenset({"dns", "address", "hostname_database", "connector_proxy"})


def read_config(path, *, fields=frozenset(), check_source=None):
    """The checked configuration of this generation's service. ``fields`` and ``check_source`` are for the entry of
    another source of a child's stores (its own script): its keys beside ``CONFIG_OPTIONAL``, and its check of the
    source, in place of the selected hostname database. Without them, only the selected hostname database is a
    source."""
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise ValueError("Private service configuration required.")
    raw = path.read_bytes()
    if len(raw) > 8192:
        raise ValueError("Service configuration exceeds its bound.")
    value = json.loads(raw)
    if (not isinstance(value, dict) or not CONFIG_REQUIRED <= set(value)
            or set(value) - CONFIG_REQUIRED - CONFIG_OPTIONAL - fields):
        raise ValueError("Invalid service configuration.")
    context = value["context"]
    expected = generation_context(
        {"owner": context["owner"], "generation": context["generation"]},
        context["mode"],
    )
    if value["schema"] != 1 or context != expected:
        raise ValueError("Invalid service generation binding.")
    if check_source is not None:
        check_source(value)
    elif 'hostname_database' not in value:
        raise ValueError('Exactly one hostname state source required.')
    else:
        from workspaces.hostname_state import checked_child_selection
        selected = checked_child_selection(value['hostname_database'])
        if selected['enrollment']['namespace'] != context['context_digest']:
            raise ValueError('Hostname selected namespace conflicts with service context.')
    if process_identity(value["parent"]["pid"]) != value["parent"]:
        raise ValueError("Service parent identity changed.")
    namespace_path = Path("/run/netns") / value["namespace"]
    if (not namespace_path.exists()
            or os.path.samefile("/proc/self/ns/net", namespace_path)):
        raise ValueError("Exact isolated listener namespace required.")
    return value


def write_counts(path, context, authority, *, pending):
    """Record this generation's DNS question counts next to its pid record."""
    write_record(path, {
        "context_digest": context["context_digest"],
        "dns": authority.counts,
        "pending": pending,
    }, sync=False)


def refused_dns(message):
    """Return a bounded response granting no answer or recursive service."""
    if not isinstance(message, bytes) or len(message) < 12 or len(message) > MAX_DNS_BYTES:
        return None
    identifier = message[:2]
    request_flags = struct.unpack("!H", message[2:4])[0]
    flags = 0x8005 | (request_flags & 0x0100)
    return identifier + struct.pack("!5H", flags, 0, 0, 0, 0)


def install_mapping_rule(context, mapping, *, now, extra_rules=None):
    """Grant only the durably mapped synthetic HTTPS route until its expiry, with the rules that the route part
    adds for the same mapping and lifetime (``extra_rules(mapping, milliseconds)``)."""
    milliseconds = math.floor((mapping["expires_at"] - now) * 1000)
    if milliseconds <= 0:
        raise ValueError("Synthetic hostname mapping already expired.")
    rules = browser_network.site_rule(("tcp", mapping["synthetic_ipv4"], 443), milliseconds)
    if extra_rules is not None:
        rules += extra_rules(mapping, milliseconds)
    browser_network.nft(context, rules, timeout=1)


def listeners(config, health_path, route_port=None):
    sockets = []
    host = os.open("/proc/self/ns/net", os.O_RDONLY | os.O_CLOEXEC)
    target = os.open(
        "/run/netns/" + config["namespace"], os.O_RDONLY | os.O_CLOEXEC)
    try:
        if os.fstat(host).st_ino == os.fstat(target).st_ino:
            raise ValueError("Listener and host network namespaces conflict.")
        os.setns(target, 0)
        if not os.path.samefile(
                "/proc/self/ns/net", "/run/netns/" + config["namespace"]):
            raise ValueError("Listener namespace switch failed.")
        udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        udp.bind(("10.77.0.53", 53))
        udp.setblocking(False)
        sockets.append(udp)
        tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        tcp.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        tcp.bind(("10.77.0.53", 53))
        tcp.listen(16)
        tcp.setblocking(False)
        sockets.append(tcp)
        gateway = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        gateway.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        gateway.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        gateway.bind(("0.0.0.0", 443))
        gateway.listen(16)
        gateway.setblocking(False)
        sockets.append(gateway)
        recovery = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        recovery.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        recovery.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        recovery.bind(("10.77.0.1", browser_network.HOSTNAME_RECOVERY_PORT))
        recovery.listen(16)
        recovery.setblocking(False)
        sockets.append(recovery)
        # Plain http arrives by redirect, so port 80 stays free in the namespace (the browser
        # fixture site listens on 10.77.0.10:80). Still optional: a bind failure keeps
        # https, DNS, and the route listener running (an outage of 2026-10-06).
        plain = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            plain.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            plain.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            plain.bind(("10.77.0.1", browser_network.PLAIN_HTTP_PORT))
            plain.listen(16)
            plain.setblocking(False)
            sockets.append(plain)
        except OSError as exc:
            plain.close()
            plain = None
            sys.stderr.write(f"plain http listener unavailable: {exc}\n")
        direct = None
        if "address" in config:
            direct = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            direct.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            direct.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            direct.bind(("10.77.0.1", browser_network.ADDRESS_PROXY_PORT))
            direct.listen(16)
            direct.setblocking(False)
            sockets.append(direct)
        # The listener of the route part (``route_port``), which its added network rules redirect to; without a
        # route part there is none.
        route = None
        if route_port is not None:
            route = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            route.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            route.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            route.bind(("10.77.0.1", route_port))
            route.listen(16)
            route.setblocking(False)
            sockets.append(route)
        # ADR 0230: the connector route proxy, only when the generation is configured for it.
        connector = None
        if config.get("connector_proxy") is not None:
            connector = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            connector.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            connector.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            connector.bind(("10.77.0.1", browser_network.CONNECTOR_PROXY_PORT))
            connector.listen(16)
            connector.setblocking(False)
            sockets.append(connector)
    finally:
        os.setns(host, 0)
        os.close(target)
        os.close(host)
    if os.path.samefile(
            "/proc/self/ns/net", "/run/netns/" + config["namespace"]):
        raise ValueError("Hostname egress service retained the listener namespace.")
    health_path.unlink(missing_ok=True)
    health = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    with unix_address(health_path) as address:  # A long state root.
        health.bind(address)
    health_path.chmod(0o600)
    health.listen(4)
    health.setblocking(False)
    sockets.append(health)
    return udp, tcp, gateway, plain, direct, route, recovery, connector, health, sockets


class CountsRecord:
    """The generation's DNS counts on disk, written at an interval.

    A diagnostic, not evidence. ``pending`` is set on disk before a question
    when the record does not already say so, so a question the authority
    never answered still leaves it set. Finished questions are recorded at
    most once per ``interval`` and on ``flush``, so a burst of questions
    costs a few atomic writes rather than two per question."""

    def __init__(self, path, context, *, interval=1.0, clock=time.monotonic):
        self.path, self.context, self.interval, self.clock = path, context, interval, clock
        self.pending_on_disk = False
        self.last = None
        self.dirty = False

    def _write(self, authority, pending):
        try:
            write_counts(self.path, self.context, authority, pending=pending)
        except OSError:
            return
        self.pending_on_disk, self.last, self.dirty = pending, self.clock(), False

    def before(self, authority):
        if not self.pending_on_disk:
            self._write(authority, True)

    def after(self, authority):
        self.dirty = True
        if self.last is None or self.clock() - self.last >= self.interval:
            self._write(authority, False)

    def flush(self, authority):
        if self.dirty:
            self._write(authority, False)


def question(record, authority, handle):
    """Answer one question, recording the counts around it."""
    record.before(authority)
    try:
        return handle()
    finally:
        record.after(authority)


def read_exact(connection, size, deadline):
    """Read exactly ``size`` bytes before ``deadline`` or raise OSError."""
    value = b""
    while len(value) < size:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("DNS client deadline")
        connection.settimeout(remaining)
        part = connection.recv(size - len(value))
        if not part:
            raise ConnectionError("DNS client closed early")
        value += part
    return value


def answer_tcp(connection, record, authority, *, wait=0.1):
    """Answer one TCP DNS question on an accepted connection and close it.

    A slow, early-closing or resetting client is that client's failure, never
    the service's: every socket error stays inside this call, so one guest
    cannot end DNS and HTTPS egress for the generation."""
    try:
        deadline = time.monotonic() + wait
        prefix = read_exact(connection, 2, deadline)
        length = struct.unpack("!H", prefix)[0]
        if length > MAX_DNS_BYTES:
            return
        message = read_exact(connection, length, deadline)
        if authority is None:
            response = refused_dns(message)
            framed = (None if response is None else
                      struct.pack("!H", len(response)) + response)
        else:
            framed = question(
                record, authority,
                lambda: authority.handle_tcp(prefix + message))
        if framed is not None:
            connection.sendall(framed)
    except OSError:
        pass
    finally:
        connection.close()


class SelectedChildren:
    """The DNS authority and the address gateway of a generation on this host's selected hostname state; the
    `children` of :func:`serve`, which another source of a child's stores can replace."""

    # The service opens the policy, binding and window stores once when both sections name the same
    # paths; the authority owns them and closes them after the gateway.
    shares_stores = True

    def __init__(self, config, records_factory):
        selected = config.get('hostname_database')
        if (selected is None or records_factory is None
                or records_factory.child_selection(config['context']) != selected):
            raise ValueError('Exact selected hostname serving capability required.')
        self.records_factory = records_factory

    def dns(self, configuration, on_mapping):
        return GenerationDNSAuthority(configuration, on_mapping=on_mapping, records_factory=self.records_factory)

    def address(self, configuration, shared):
        return GenerationAddressGateway(configuration, records_factory=self.records_factory, shared=shared)


def meters(record, context):
    """The byte meters of this generation, ``(traffic, destinations)``, from the extension's ``egress_meters`` part,
    or ``(None, None)`` in an open tree, whose services count no bytes. The tree decides, not the environment
; a tree with extensions refuses without the part."""
    from workspaces.edition import COMMERCIAL, open_tree
    if open_tree():
        return None, None
    from workspaces.extensions import provided
    return provided('egress_meters', {'DEZK_EDITION': COMMERCIAL}).generation_meters(
        record, context, lambda path, value: write_record(path, value, sync=False))


def serve(config, *, records_factory=None, steps=None, children=None):
    steps = {} if steps is None else steps
    children = SelectedChildren(config, records_factory) if children is None else children
    context = config["context"]
    health_path = Path(config["health_socket"])
    record = Path(sys.argv[1]).with_suffix(".pid")
    counts = CountsRecord(record.with_suffix(".dns"), context)
    traffic, destinations = meters(record, context)
    kept_meters = tuple(meter for meter in (traffic, destinations) if meter is not None)
    identity = process_identity(os.getpid())
    if identity is None:
        raise ValueError("Service process identity unavailable.")
    write_record(record, {
        "context_digest": context["context_digest"],
        "process": identity,
    })
    authority = None
    passthrough = None
    direct_gateway = None
    route_proxy = None
    workers = set()
    worker_connections = set()
    slots = StreamSlots()

    def start(connection, label, handle, failure, *, detail=True):
        """Relay one accepted connection on its own thread, or close it at the stream bound."""
        lease = slots.acquire(label)
        if lease is None:
            connection.close()
            return

        def run():
            RELAY_LEASE.value = lease
            try:
                handle(connection)
            except Exception as exc:
                note(f"{failure}: {type(exc).__name__}"
                     + (f": {str(exc)[:160]}" if detail else ""))
            finally:
                RELAY_LEASE.value = None
                connection.close()
                worker_connections.discard(connection)
                slots.release(lease)
                workers.discard(threading.current_thread())

        worker = threading.Thread(target=run, daemon=True)
        worker_connections.add(connection)
        workers.add(worker)
        worker.start()
    # The authority step split, to place its wait.
    startup_step(steps, "records")

    routes = route_part()
    if "dns" in config:
        authority = children.dns(
            config["dns"],
            lambda mapping, now: install_mapping_rule(context, mapping, now=now, extra_rules=extra_rules),
        )
        # The rules that the route part adds for a mapping of this authority's owner; without a route part, none.
        extra_rules = None if routes is None else routes.mapping_rules(authority.context["owner"])
        authority.destinations = destinations
        passthrough = GenerationPassthroughGateway(authority)
        passthrough.meter = traffic
        passthrough.destinations = destinations
        route_proxy = route_part_proxy(authority)
        if route_proxy is not None:
            route_proxy.meter = traffic
    startup_step(steps, "dns")
    if "address" in config:
        shared = (authority if authority is not None and children.shares_stores and all(
            config["address"][name] == config["dns"][name]
            for name in ("generation_policy_store", "binding_store", "window_audit_store")) else None)
        direct_gateway = children.address(config["address"], shared)
        direct_gateway.meter = traffic
    startup_step(steps, "address")
    # Refuse an invalid proxy section before any listener is bound.
    connector_socket = (None if config.get("connector_proxy") is None
                        else connector_proxy_socket(config["connector_proxy"]))
    startup_step(steps, "connector")
    udp, tcp, gateway, plain, direct, route, recovery, connector, health, opened = listeners(
        config, health_path, route_port=None if routes is None else routes.ROUTE_PROXY_PORT)
    startup_step(steps, "listeners")
    note(f"Startup steps: {json.dumps(steps, separators=(',', ':'))}")
    selector = selectors.DefaultSelector()
    for value in opened:
        selector.register(value, selectors.EVENT_READ)
    try:
        while not STOP:
            events = selector.select(0.1)
            if not events and authority is not None:
                # Idle: record the questions finished since the last write.
                counts.flush(authority)
            for meter in kept_meters:
                meter.flush()
            slots.flush()
            for key, _events in events:
                if key.fileobj is udp:
                    try:
                        message, peer = udp.recvfrom(MAX_DNS_BYTES + 1)
                    except OSError:
                        continue
                    if authority is None:
                        response = refused_dns(message)
                    else:
                        response = question(counts, authority,
                                            lambda message=message: authority.handle_udp(message))
                    if response is not None:
                        try:
                            udp.sendto(response, peer)
                        except OSError:
                            pass
                elif key.fileobj is tcp:
                    try:
                        connection, _peer = tcp.accept()
                    except OSError:
                        continue
                    answer_tcp(connection, counts, authority)
                elif key.fileobj in (gateway, plain, recovery):
                    protocol, port = ("http", 80) if key.fileobj is plain else ("https", 443)
                    try:
                        connection, _peer = key.fileobj.accept()
                    except OSError:
                        continue
                    try:
                        if key.fileobj is gateway:
                            destination = connection.getsockname()[0]
                        else:
                            # The redirect keeps the guest's synthetic destination recoverable.
                            destination, original_port = original_ipv4_destination(connection)
                            if original_port != port:
                                raise OSError("Hostname redirect from another port.")
                    except OSError:
                        connection.close()
                        continue
                    if passthrough is None:
                        connection.close()
                        continue
                    start(connection, destination,
                          lambda guest, destination=destination, protocol=protocol, port=port:
                              passthrough.handle(guest, synthetic_destination=destination,
                                                 protocol=protocol, port=port),
                          f"relay to {destination} ended")
                elif connector is not None and key.fileobj is connector:
                    # ADR 0230: bind the guest's connection to this generation and hand it to the
                    # connector service's route proxy; this process holds no token and parses nothing.
                    try:
                        connection, _peer = connector.accept()
                    except OSError:
                        continue
                    start(connection, "connector proxy",
                          lambda guest: relay_bound_stream(guest, lambda: connect_unix(connector_socket),
                                                           context["owner"], context["generation"]),
                          "connector proxy relay ended", detail=False)
                elif key.fileobj is direct:
                    try:
                        connection, _peer = direct.accept()
                    except OSError:
                        continue
                    try:
                        destination, port = original_ipv4_destination(connection)
                    except Exception:
                        connection.close()
                        continue
                    if direct_gateway is None:
                        connection.close()
                        continue
                    start(connection, f"direct {destination}:{port}",
                          lambda guest, destination=destination, port=port:
                              direct_gateway.handle(guest, address=destination, port=port),
                          "direct relay ended")
                elif route is not None and key.fileobj is route:
                    try:
                        connection, _peer = route.accept()
                    except OSError:
                        continue
                    try:
                        destination = original_ipv4_destination(connection)
                    except Exception:
                        connection.close()
                        continue
                    if route_proxy is None:
                        connection.close()
                        continue
                    start(connection, f"route {destination[0]}:{destination[1]}",
                          lambda guest, destination=destination: route_proxy.handle(guest, destination),
                          "route relay ended")
                else:
                    try:
                        connection, _peer = health.accept()
                    except OSError:
                        continue
                    connection.settimeout(0.1)
                    try:
                        nonce = connection.recv(64)
                        if len(nonce) == 32 and all(value in b"0123456789abcdef" for value in nonce):
                            response = {
                                **component_receipt(context, "services-ready"),
                                "nonce": nonce.decode("ascii"),
                            }
                            connection.sendall(json.dumps(
                                response, sort_keys=True, separators=(",", ":")
                            ).encode("ascii"))
                    except OSError:
                        pass
                    finally:
                        connection.close()
    finally:
        if authority is not None:
            counts.flush(authority)
        selector.close()
        for value in opened:
            value.close()
        for connection in tuple(worker_connections):
            connection.close()
        for worker in tuple(workers):
            worker.join(timeout=1)
        for meter in kept_meters:
            meter.flush(force=True)
        slots.flush(force=True)
        if passthrough is not None:
            passthrough.close()
        if direct_gateway is not None:
            direct_gateway.close()
        if authority is not None:
            authority.close()
        health_path.unlink(missing_ok=True)


def start(read=read_config):
    """The checks of a service start: its configuration (``read``), its parent and its signals. Gives the
    configuration and the startup steps."""
    if len(sys.argv) != 2:
        raise SystemExit(2)
    steps = {}
    startup_step(steps, "imports")
    config = read(Path(sys.argv[1]))
    libc = ctypes.CDLL(None)
    if libc.prctl(1, signal.SIGKILL) != 0:
        raise OSError("PDEATHSIG installation failed.")
    if process_identity(config["parent"]["pid"]) != config["parent"]:
        raise ValueError("Service parent exited during startup.")
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    startup_step(steps, "setup")
    return config, steps


def main():
    config, steps = start()
    from workspaces.hostname_state import selected_child
    with selected_child(config.get('hostname_database'), config['context']) as records_factory:
        startup_step(steps, "database")
        serve(config, records_factory=records_factory, steps=steps)


if __name__ == "__main__":
    main()
