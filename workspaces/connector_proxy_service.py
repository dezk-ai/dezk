"""Serve the ADR 0230 route proxy inside the connector service.

A connector table entry may carry a `proxy` section:

    {"socket": path, "gateway_uid": int, "workers": int}

When it does, the connector process serves that Unix socket beside the entry's
provider. Each accepted connection is a bound stream from the generation gateway
(`connector_proxy_stream`); a worker builds the generation's `RouteProxy` from the
provider's own configuration and answers one request.

The connector process gives each serving thread its own quota and call-log handles,
so every proxy worker opens its own from the same configuration and closes them
when it stops. Custody and audit are Unix RPCs and need no per-thread state.

docs/editions.md (amendment of 2026-11-26): the connector kind of the entry's provider
(`connector_manifest.connector_kinds`) builds the proxy of each worker (`proxy_factory`).
A kind may also check more fields of the proxy section (`proxy_check`), share one connection
with its service (`proxy_connection`), give the transport of its upstreams (`proxy_transport`) and stage route
writes (`route_writes`). The proxy section of a provider that no kind registers is refused,
and so is a field or a `writes` section that the kind does not take.
When the table has the remote MCP provider, the same socket serves `/mcp/<label>` with that
provider's own quota, call log and endpoint registry (`connector_proxy_mcp`). GitLab is reached
through its registered MCP server.

docs/editions.md decision 2b: in the open edition the remote MCP provider entry carries the
`proxy` section. The core MCP kind serves only `/mcp/<label>`, and it has no transport of its own. Its MCP
writes bind the node run authority that the MCP approvals section names, as another
kind's route writes bind theirs. The MCP credential of each worker is the MCP kind's
`credential`: the core kind's credential sends only a pasted key. Its host route admits no guest, so that proxy
binds no guest socket and serves only the host calls of the connector service (`guest_routes`).
"""

from contextlib import ExitStack
import http.client
import os
import queue
import socket
import ssl
import threading

from .connector_proxy import RouteProxy
from .connector_proxy_stream import serve_bound_stream
from .connector_routes import ROUTE_TABLE
from .connector_manifest import MCP_PROVIDER, kind_call, kind_of, require_kind
from .connector_service import TransportFailed
from .firecracker import ProviderDenied

MAX_WORKERS = 16
CHUNK = 64 * 1024


class HTTPSUpstream:
    """One verified TLS request per call, with the response relayed in bounded chunks."""

    def __init__(self, host, *, context, timeout, port=443, connection=http.client.HTTPSConnection, seconds=None):
        """`timeout` bounds each socket operation; `seconds`, when given, the whole exchange."""
        if not isinstance(host, str) or not host or not isinstance(context, ssl.SSLContext):
            raise ProviderDenied("Invalid route proxy upstream.")
        self.host, self.port, self.context, self.timeout, self.connection = host, port, context, timeout, connection
        self.seconds = seconds

    def request(self, method, target, headers, body, *, limit):
        # One more try for a GET only: a write may have reached the provider.
        for retry in (method == "GET", False):
            connection = self.connection(self.host, self.port, context=self.context, timeout=self.timeout)
            deadline = _Deadline(connection, self.seconds)
            try:
                connection.request(method, target, body or None, dict(headers, **{"host": self.host}))
                response = connection.getresponse()
                return response.status, tuple(response.getheaders()), _chunks(connection, response, deadline)
            except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
                deadline.cancel()
                connection.close()
                # A timeout or a passed deadline has spent the call's time.
                if not retry or isinstance(exc, TimeoutError) or deadline.passed.is_set():
                    raise TransportFailed("connection") from None


class _Deadline:
    """Ends an upstream exchange `seconds` after it starts. The socket timeout bounds one
    receive only, so a server that answered one byte at a time held a shared worker for days."""

    def __init__(self, connection, seconds):
        self.passed, self.timer = threading.Event(), None
        if seconds is not None:
            def cut():
                self.passed.set()
                sock = getattr(connection, "sock", None)
                if sock is not None:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
            self.timer = threading.Timer(seconds, cut)
            self.timer.daemon = True
            self.timer.start()

    def cancel(self):
        if self.timer is not None:
            self.timer.cancel()


def _chunks(connection, response, deadline=None):
    deadline = deadline or _Deadline(connection, None)
    try:
        while True:
            try:
                chunk = response.read1(CHUNK) if hasattr(response, "read1") else response.read(CHUNK)
            except (OSError, http.client.HTTPException, ssl.SSLError):
                raise TransportFailed("connection") from None
            if deadline.passed.is_set():
                raise TransportFailed("connection")
            if not chunk:
                return
            yield chunk
    finally:
        deadline.cancel()
        connection.close()


PROXY_FIELDS = frozenset({"socket", "gateway_uid", "workers"})
PROXY_REFUSAL = "Invalid connector route proxy configuration."


def proxy_configuration(config):
    """The checked `proxy` section of `config`, or None. Its connector kind checks the fields beyond
    :data:`PROXY_FIELDS` (`proxy_check`); a kind with no such check takes none."""
    proxy = config.get("proxy")
    if proxy is None:
        return None
    kind = kind_of(config)
    if (kind is None or not isinstance(proxy, dict) or not PROXY_FIELDS <= set(proxy)
            or set(proxy) - PROXY_FIELDS and kind.get("proxy_check") is None
            or not isinstance(proxy["socket"], str) or not proxy["socket"]
            or type(proxy["gateway_uid"]) is not int or proxy["gateway_uid"] < 0
            or type(proxy["workers"]) is not int or not 1 <= proxy["workers"] <= MAX_WORKERS):
        raise ProviderDenied(PROXY_REFUSAL)
    if set(proxy) - PROXY_FIELDS:
        kind["proxy_check"](proxy)
    return proxy


def shared_connection(config):
    """The one connection that a process shares between its proxy workers and its service, or None: the
    connector kind's `proxy_connection`, when it has one."""
    kind = kind_of(config)
    share = None if kind is None else kind.get("proxy_connection")
    return None if share is None else share(config)


def node_run_context(authority, mismatch):
    """`run_context(owner, run)` from the node dispatch and node authority of `authority`.

    The run context a write proposal and its remembered approval bind: the run's owner,
    as the node dispatch admitted it, and the member's node authority. Its inputs are the
    host's own configuration, never the guest or the model. An application guard: the
    dispatch check refuses a run of another owner (`mismatch`), and the context refuses
    a changed session or an ended run.
    """
    from .provider_write_context import NodeProviderWriteContext
    from .node_bot_runtime import configured_dispatch_client
    dispatch = configured_dispatch_client(authority["dispatch"])
    node = configured_dispatch_client(authority["node"])

    def current(owner, run):
        grant = dispatch.check(run)
        if grant["owner"] != owner:
            raise ProviderDenied(mismatch)
        return grant
    context = NodeProviderWriteContext(node.path, binding=node.binding, server_uid=node.server_uid,
                                     current_run=current)
    return context.route_context


def _resources(config, bookkeeping_factory, resources):
    """This worker's own quota ledger and call log, on the provider's PostgreSQL bookkeeping (ADR 0198)."""
    from .connector_host import _bookkeeping
    return _bookkeeping(config["quota"], config.get("call_log"), bookkeeping_factory, resources)


def proxy_factory(config, *, ledger, call_log, transport, custody, authority, revoked=None, upstream=None,
                  mcp=None, writes=None, shared=None, mcp_credential=None, **options):
    """Return `proxy_for(owner, generation)` for one worker's resources.

    `mcp`, when the table has the remote MCP provider, is `(routes, ledger, call_log)` or
    `(routes, ledger, call_log, approvals, audit_sink)` with its write approval store, or
    `(routes, ledger, call_log, approvals, audit_sink, run_context)` with that store's own run
    context, which conflicts with a run context of the route `writes`.
    `mcp_credential` is the worker's MCP credential (the MCP kind's `credential`); by default it
    is the one of a layout with no company client secret. `options` are the further keywords of the kind's
    `proxy_factory` (its `proxy_options`).
    docs/editions.md: the connector kind of `config` builds the proxy (`proxy_factory`), with the MCP proxy
    of this worker beside it (`remote_mcp`). The core MCP kind (the open edition) serves only
    `/mcp/<label>`.
    """
    upstream = upstream or (lambda host: HTTPSUpstream(host, context=transport.context, timeout=transport.timeout))

    # One credential for the workers of this process, so a credential can keep state between its requests.
    if mcp_credential is None:
        mcp_credential = require_kind(MCP_PROVIDER)["credential"](None)
    # docs/editions.md: an extension of the MCP kind can give a subclass of the route proxy (its `route_proxy`).
    # Note: only an absent subclass selects the core route proxy; a value that is not a call refuses.
    route_proxy = require_kind(MCP_PROVIDER).get("route_proxy")
    if route_proxy is None:
        route_proxy = RouteProxy
    elif not callable(route_proxy):
        raise ProviderDenied("The MCP route proxy of this edition is malformed.")
    # The card places the proposal by the run context of the route writes. The open edition has
    # no route writes, so the MCP approvals carry the same node authority (`mcp[5]`).
    mcp_context = getattr(writes, "run_context", None)
    if mcp is not None and len(mcp) > 5 and mcp[5] is not None:
        if mcp_context is not None:
            raise ProviderDenied("Conflicting MCP route write run context.")
        mcp_context = mcp[5]

    def remote_mcp(owner, generation, dispatch=None):
        routes, mcp_ledger, mcp_log, *stored = mcp
        mcp_writes = None
        if stored and stored[0] is not None:
            from .connector_proxy_mcp import MCPRouteWrites
            mcp_writes = MCPRouteWrites(stored[0], run_context=mcp_context, audit_sink=stored[1])
        return route_proxy(owner=owner, generation=generation, table=ROUTE_TABLE, enabled=lambda _: MCP_PROVIDERS,
                          authority=authority, custody=custody, credentials={"mcp": mcp_credential},
                          upstreams=_no_upstream, quota=mcp_ledger, call_log=mcp_log, mcp=routes,
                          mcp_writes=mcp_writes, dispatch=dispatch)

    return kind_call(config, "proxy_factory")(
        config, ledger=ledger, call_log=call_log, transport=transport, custody=custody, authority=authority,
        revoked=revoked, upstream=upstream, writes=writes, shared=shared,
        remote_mcp=None if mcp is None else remote_mcp, **options)


MCP_PROVIDERS = frozenset({MCP_PROVIDER})


def _no_upstream(provider, owner):
    raise ProviderDenied("Connector route upstream unavailable.")


def guest_routes():
    """Whether a guest can reach an MCP registration: an extension adds a route transport beside the host route.
    The core MCP kind has only the host route, which admits no guest (ADR 0263), so an MCP-only proxy of the open
    edition binds no guest socket and serves only the host calls of the connector service."""
    from .connector_manifest import route_names
    return any(route != "direct_host" for route in route_names())


def mcp_routes(config):
    """The remote MCP provider's registry-backed admission, from its own `endpoints` section."""
    from .connector_endpoint_registry import MCPEndpoints, registry_client
    from .connector_host import ENDPOINTS_FIELDS, _socket
    from .connector_proxy_mcp import MCPRoutes
    endpoints = config.get("endpoints")
    if (config.get("provider") != MCP_PROVIDER or type(endpoints) is not dict or set(endpoints) != ENDPOINTS_FIELDS
            or type(endpoints["registry_uid"]) is not int or endpoints["registry_uid"] < 0):
        raise ProviderDenied("Invalid connector route proxy configuration.")
    client = registry_client(_socket(endpoints["registry"], "endpoint registry"), endpoints["registry_uid"])
    # ADR 0230 (owner 2026-10-31): the route transport that takes a section gives its runtime (docs/editions.md
    # amendment of 2026-11-26). A section that no route transport or connector kind of this edition takes is refused,
    # as in the open edition, which has none.
    from .connector_host import SERVICE_OPTIONAL_FIELDS, SERVICE_REQUIRED_FIELDS
    from .connector_manifest import section_routes, service_sections
    if set(config) - (SERVICE_REQUIRED_FIELDS | SERVICE_OPTIONAL_FIELDS | service_sections()):
        raise ProviderDenied("Invalid connector route proxy configuration.")
    runtimes = {route: transport.runtime(config[transport.section], endpoints["ca_choices"])
                for route, transport in section_routes(config).items()}
    return MCPRoutes(MCPEndpoints(client, ca_choices=endpoints["ca_choices"],
                                  private_allowed=endpoints["private_allowed"],
                                  memberships=client.memberships, catalog=client.catalog,
                                  routes=tuple(runtimes)), runtimes=runtimes)


def run_route_proxy(config, *, bookkeeping_factory=None, stop, mcp=None, mcp_bookkeeping=None,
                    shared=None, host_calls=None):
    """The connector table's thread target: any failure stops the shared service (ADR 0068)."""
    try:
        serve_route_proxy(config, bookkeeping_factory=bookkeeping_factory, stop=stop, mcp=mcp, host_calls=host_calls,
                          mcp_bookkeeping=mcp_bookkeeping, shared=shared)
    except BaseException:
        stop.set()
        raise


def serve_route_proxy(config, *, bookkeeping_factory=None, stop, transport=None, custody=None, authority=None,
                      upstream=None, ready=None, mcp=None, mcp_bookkeeping=None, routes=None,
                      shared=None, host_calls=None):
    """Serve the proxy socket until `stop` is set; one worker thread per configured worker.

    `mcp` is the table's remote MCP provider configuration, or None. `shared` is the
    connection that the process shares between its proxy workers and its service, or None.
    """
    proxy = proxy_configuration(config)
    if proxy is None:
        return
    shared = shared or shared_connection(config)
    mcp_only = config["provider"] == MCP_PROVIDER
    if mcp_only:
        mcp, mcp_bookkeeping = config, bookkeeping_factory
    from .connector_host import BOOKKEEPING_REFUSAL, _socket, proxy_authority_client
    mcp_credential = require_kind(MCP_PROVIDER)["credential"]
    if bookkeeping_factory is None or mcp is not None and mcp_bookkeeping is None:
        # ADR 0198: each provider's records are on its PostgreSQL bookkeeping; no SQLite fallback.
        raise ProviderDenied(BOOKKEEPING_REFUSAL)
    if mcp is not None and routes is None:
        routes = mcp_routes(mcp)
    from .service_rpc import rpc
    if transport is None and not mcp_only:
        # docs/editions.md: a kind other than the core MCP kind gives the transport of its upstreams.
        transport = kind_call(config, "proxy_transport")(config["transport"])
    custody_socket = _socket(config["custody"], "custody")
    custody = custody or (lambda request: rpc(custody_socket, request))
    # The further questions of the connector authority that a kind beyond the core MCP kind asks for its proxies (its
    # `proxy_options`, the keywords of its `proxy_factory`); the core kind asks none.
    options = {} if authority or mcp_only else kind_call(config, "proxy_options")(config["authority"])
    authority = authority or proxy_authority_client(config["authority"])
    path = proxy["socket"]
    if os.path.lexists(path):
        os.unlink(path)
    listener = None
    if not mcp_only or guest_routes():
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(path)
        os.chmod(path, 0o600)
        listener.listen(64)
        listener.settimeout(0.1)
    accepted = queue.Queue(maxsize=64)
    if host_calls is not None:
        host_calls.accepted = accepted
    failures = []

    def work():
        try:
            with ExitStack() as resources:
                ledger, call_log = (None, None) if mcp_only else _resources(config, bookkeeping_factory, resources)
                remote = None
                if mcp is not None:
                    # ADR 0230: the MCP write approval store of the MCP connector service.
                    from .connector_host import _mcp_approvals
                    approvals, mcp_security = _mcp_approvals(mcp.get("approvals"), bookkeeping_factory=mcp_bookkeeping)
                    if approvals is not None:
                        resources.callback(approvals.close)
                    # The run context of MCP writes, when the approvals name the node authority.
                    bound = mcp.get("approvals") or {}
                    context = (node_run_context(bound, "MCP write run owner mismatch.")
                               if approvals is not None and {"dispatch", "node"} <= set(bound) else None)
                    remote = (routes, *_resources(mcp, mcp_bookkeeping, resources), approvals, mcp_security, context)
                writes = None
                if config.get("writes") is not None:
                    # docs/editions.md: only a connector kind with route writes takes a `writes` section; the open
                    # edition refuses one.
                    writes = kind_call(config, "route_writes")(config, bookkeeping_factory, resources)
                proxy_for = proxy_factory(config, ledger=ledger, call_log=call_log, transport=transport,
                                          custody=custody, authority=authority, upstream=upstream, mcp=remote,
                                          writes=writes, shared=shared, mcp_credential=mcp_credential(mcp),
                                          **options)
                while not stop.is_set():
                    try:
                        connection = accepted.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    if callable(connection):
                        connection(proxy_for)  # ADR 0263: a host call, with this worker's resources.
                        continue
                    serve_bound_stream(connection, gateway_uid=proxy["gateway_uid"], proxy_for=proxy_for)
        except BaseException as exc:  # A failed worker stops the proxy rather than leaving it partly served.
            failures.append(exc)
            stop.set()

    workers = [threading.Thread(target=work, name=f"route-proxy-{index}", daemon=True)
               for index in range(proxy["workers"])]
    for worker in workers:
        worker.start()
    if ready is not None:
        ready.set()
    try:
        while not stop.is_set():
            if listener is None:  # Only the host calls of this worker set reach it.
                stop.wait(0.1)
                continue
            try:
                connection, _ = listener.accept()
            except TimeoutError:
                continue
            try:
                accepted.put_nowait(connection)
            except queue.Full:
                connection.close()
    finally:
        if listener is not None:
            listener.close()
        if os.path.lexists(path):
            os.unlink(path)
        for worker in workers:
            worker.join(timeout=5)
    if failures:
        raise ProviderDenied("Connector route proxy worker failed.") from failures[0]
