"""The closed connector route table of ADR 0230 and its request matcher.

A provider names one upstream hostname (or the tenant's registered origin), the
custody grant class whose token the proxy injects, and a closed list of routes.
A route is a method, a path template, an ADR 0004 effect class and a response byte
cap. A read route may admit a bounded JSON request body (ADR 0230 slice 6);
the body selects no route. The matcher takes the guest's origin-form request target, refuses anything
it cannot read exactly, and returns the one route it names with the upstream
target to forward. Every refusal has the same public message, so an unknown
provider, a disabled provider, an unmatched path and a malformed target look the
same to the guest (ADR 0230, ADR 0003 uniform denials).

Path rules (ADR 0120 path-normalization test): no empty segment, no `.` or `..`
segment before or after percent-decoding, no encoded separator in a named
segment, exact case for literal segments, no fragment, no control character.
A request either names a route exactly or is refused; it never matches a wider one.

This module is an application guard inside the route proxy, which is the broker
boundary. It holds no token, opens no connection and records nothing.
"""

from dataclasses import dataclass
import re
from urllib.parse import parse_qsl

from .errors import ProviderDenied

EFFECT_CLASSES = ("read", "write-reversible", "write-irreversible", "write-cascading")
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
MAX_TARGET_BYTES = 4096
MAX_SEGMENTS = 32
MAX_RESPONSE_BYTES = 256 * 1024 * 1024
KEY = re.compile(r"[a-z][a-z0-9-]{0,31}\Z")
LITERAL = re.compile(r"[A-Za-z0-9._~-]+\Z")
NAMED = re.compile(r"\{([a-z_]{1,32})\}([A-Za-z0-9._~:-]*)\Z")
# Unreserved characters, the sub-delimiters other than `;`, `:`, `@` and percent escapes.
SEGMENT = re.compile(r"(?:[A-Za-z0-9._~!$&'()*+,=:@-]|%[0-9A-Fa-f]{2})+\Z")
QUERY = re.compile(r"[\x21-\x7e]*\Z")
REFUSAL = "Connector route is not available."

MIB = 1024 * 1024
METADATA = 4 * MIB


class RouteRefused(ProviderDenied):
    """The request names no available route; `reason` is a closed operator code."""

    REASONS = ("malformed", "unknown-provider", "no-route", "ambiguous")

    def __init__(self, reason):
        if reason not in self.REASONS:
            raise ValueError("Unknown route refusal reason.")
        super().__init__(REFUSAL)
        self.reason = reason


@dataclass(frozen=True)
class Route:
    method: str
    template: str
    effect_class: str
    max_response_bytes: int = METADATA


@dataclass(frozen=True)
class Provider:
    key: str
    upstream: str | None  # None: the registered MCP server's origin (`connector_proxy_mcp`).
    grant: str
    routes: tuple


@dataclass(frozen=True)
class Match:
    provider: Provider
    route: Route
    upstream_target: str
    values: dict


def _segments(template, table):
    if not isinstance(template, str) or not template.startswith("/") or template.endswith("/"):
        raise ProviderDenied("Invalid connector route template.")
    parts = template[1:].split("/")
    if len(parts) > MAX_SEGMENTS:
        raise ProviderDenied("Invalid connector route template.")
    compiled, names = [], set()
    for part in parts:
        segment = table.segment(part)
        if segment[0] != "literal":
            if segment[1] in names:
                raise ProviderDenied("Invalid connector route template.")
            names.add(segment[1])
        compiled.append(segment)
    return tuple(compiled)


def _route(value, table):
    if not isinstance(value, Route) or value.method not in METHODS:
        raise ProviderDenied("Invalid connector route.")
    if value.effect_class not in EFFECT_CLASSES:
        raise ProviderDenied("Connector route has no effect class.")
    if type(value.max_response_bytes) is not int or not 0 < value.max_response_bytes <= MAX_RESPONSE_BYTES:
        raise ProviderDenied("Invalid connector route byte cap.")
    return value, _segments(value.template, table)


class RouteTable:
    """A validated, immutable route table; build it with `load_table`.

    A subclass can take more fields of a route or a provider: `checked(provider)` refuses a provider that its own
    rules do not take, `identity(route)` names what a provider holds once, `segment(part)` and `bind_part` take
    further forms of a template part, and `_candidates` chooses among the routes that a request names."""

    def __init__(self, providers):
        self._providers = providers

    @staticmethod
    def checked(provider):
        """Refuse a provider or route of this table that `load_table` does not check (`ProviderDenied`)."""

    @staticmethod
    def identity(route):
        """What one provider of this table holds at most once."""
        return route.method, route.template

    @staticmethod
    def segment(part):
        """The compiled form of one template part: `("named", name, suffix)` or `("literal", part)`; refuse any
        other part (`ProviderDenied`)."""
        named = NAMED.match(part)
        if named:
            return ("named", *named.groups())
        if LITERAL.match(part) and part not in (".", ".."):
            return ("literal", part)
        raise ProviderDenied("Invalid connector route template.")

    @staticmethod
    def bind_part(compiled, segment):
        """The value of the request `segment` for one compiled part that is not a literal, or None when the
        segment is not in its form; refuse a malformed one (`RouteRefused`)."""
        _, _, suffix = compiled
        if suffix:
            if not segment.endswith(suffix) or len(segment) == len(suffix):
                return None
            segment = segment[:-len(suffix)]
        value = _decoded(segment)
        if "\\" in value or "/" in value:
            raise RouteRefused("malformed")
        return value

    @property
    def providers(self):
        return tuple(provider for provider, _ in self._providers.values())

    def match(self, method, target, *, enabled):
        """Return the one route `target` names among `enabled` providers, or refuse."""
        path, query = _split(target)
        if method not in METHODS:
            raise RouteRefused("malformed")
        raw = path[1:].split("/")
        if len(raw) < 2 or len(raw) > MAX_SEGMENTS + 1:
            raise RouteRefused("malformed")
        for segment in raw:
            _check_segment(segment)
        entry = self._providers.get(raw[0])
        if entry is None or raw[0] not in enabled:
            raise RouteRefused("unknown-provider")
        provider, compiled = entry
        _check_query(query)
        candidates = self._candidates(compiled, method, raw[1:], query)
        if not candidates:
            raise RouteRefused("no-route")
        if len(candidates) > 1:
            raise RouteRefused("ambiguous")
        route, values = candidates[0]
        upstream = path[len(raw[0]) + 1:] + (("?" + query) if query is not None else "")
        return Match(provider, route, upstream, values)

    def _candidates(self, compiled, method, raw, query):
        """The `(route, values)` of each route of one provider that the request path `raw` names; `query` is the
        request query that `QUERY` took, or None."""
        candidates = []
        for route, segments in compiled:
            if route.method != method or len(segments) != len(raw):
                continue
            values = self._bind(segments, raw)
            if values is not None:
                candidates.append((route, values))
        return candidates

    def _bind(self, segments, raw):
        values = {}
        for compiled, segment in zip(segments, raw, strict=True):
            if compiled[0] == "literal":
                if segment != compiled[1]:
                    return None
                continue
            value = self.bind_part(compiled, segment)
            if value is None:
                return None
            values[compiled[1]] = value
        return values


def _split(target):
    if (not isinstance(target, str) or not target.startswith("/") or "#" in target
            or len(target.encode("utf-8", "surrogatepass")) > MAX_TARGET_BYTES):
        raise RouteRefused("malformed")
    path, mark, query = target.partition("?")
    if mark and not QUERY.match(query):
        raise RouteRefused("malformed")
    return path, (query if mark else None)


def _check_query(query):
    """Refuse a query that is not a strict list of key and value pairs; a table that selects by them reads them."""
    if query:
        try:
            parse_qsl(query, keep_blank_values=True, strict_parsing=True)
        except ValueError:
            raise RouteRefused("malformed") from None


def _decoded(segment):
    """Percent-decode one segment that `SEGMENT` already accepted."""
    if "%" not in segment:
        return segment
    out, i = bytearray(), 0
    while i < len(segment):
        if segment[i] == "%":
            out.append(int(segment[i + 1:i + 3], 16))
            i += 3
        else:
            out.extend(segment[i].encode())
            i += 1
    try:
        decoded = out.decode("utf-8")
    except UnicodeDecodeError:
        raise RouteRefused("malformed") from None
    if any(ord(c) < 0x20 or ord(c) == 0x7f for c in decoded):
        raise RouteRefused("malformed")
    return decoded


def _check_segment(segment):
    if not segment or not SEGMENT.match(segment):
        raise RouteRefused("malformed")
    if _decoded(segment) in (".", ".."):
        raise RouteRefused("malformed")


def load_table(providers, table=RouteTable):
    """Validate every provider and route before the proxy offers any of them, as a `table` (`RouteTable` or a
    subclass)."""
    if not isinstance(providers, tuple) or not providers:
        raise ProviderDenied("Invalid connector route table.")
    loaded = {}
    for provider in providers:
        if (not isinstance(provider, Provider) or not KEY.match(provider.key) or provider.key in loaded
                or not KEY.match(provider.grant) or not isinstance(provider.routes, tuple) or not provider.routes
                or (provider.upstream is not None
                    and not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", provider.upstream))):
            raise ProviderDenied("Invalid connector route provider.")
        compiled = tuple(_route(route, table) for route in provider.routes)
        table.checked(provider)
        seen = set()
        for route, _ in compiled:
            identity = table.identity(route)
            if identity in seen:
                raise ProviderDenied("Duplicate connector route.")
            seen.add(identity)
        loaded[provider.key] = (provider, compiled)
    return table(loaded)


# ADR 0230 amendment: each registered remote MCP server is reached at its label. The
# proxy reads the JSON-RPC body to tell a read from a write and forwards to the
# registered origin and path (`connector_proxy_mcp`); the response cap is the MCP client's.
MCP = Provider("mcp", None, "mcp", (Route("POST", "/{label}", "read", 2 * MIB),))

# The table holds the MCP provider only. An extension serves the tables of its providers through
# ``workspaces.connector_manifest``.
ROUTE_TABLE = load_table((MCP,))
