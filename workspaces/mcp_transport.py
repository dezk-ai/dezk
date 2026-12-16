"""The remote MCP transport adapter under ADR 0051 and ADR 0077.

The connector service is the MCP client for a registered remote server: it
opens one Streamable HTTP session against the registered origin (initialize,
`notifications/initialized`), lists the server's tools at discovery and
forwards one bounded `tools/call` per admitted connector call. ADR 0095:
registration proves one revision from a closed list and the connector
records it; every later session uses that revision only, and a transport
with no recorded revision negotiates for discovery and serves no call.
Everything the server returns (its name, its tool
declarations, their schemas and descriptions, call results) is untrusted
provider data; this module bounds its size and shape and nothing else.

The transport reaches one TLS origin verified against the chosen trust
store, refuses a loopback, link-local or private destination unless the
operator pinned exactly those addresses (a fixture on the loopback says so
explicitly), never follows a redirect, and reads a bounded number of bytes
within a bounded time. A credential, when the registration needs one, is a
bearer token resolved from custody for the call and held only here.
"""
import http.client
import ipaddress
import json
import ssl
from urllib.parse import urlsplit
from uuid import uuid4

from .connector_service import GrantRevoked, TransportFailed
from .errors import ProviderDenied
from .pinned_connection import connection as checked_connection

# ADR 0095: the revisions this client speaks, newest first. `2026-07-28`
# removed `initialize`, and every public server probed on 2026-09-23 refused
# this client's handshake for it (HTTP 400, header and body disagree) or
# answered an earlier revision; it joins the list when the client speaks it.
# Some managed servers echo any revision at `initialize` and refuse it on
# the next request, so a revision counts only once `tools/list` answers.
PROTOCOL_REVISIONS = ("2025-11-25", "2025-06-18")
# The failures that mean "not this revision": the server named another one,
# refused the header (400), or answered the request with a JSON-RPC error.
REVISION_REFUSALS = frozenset({"protocol", "400"})
CLIENT_INFO = {"name": "agent-platform-connector", "version": "1"}
DEFAULT_PATH = "/mcp"
RESPONSE_LIMIT = 2 * 1024 * 1024
REQUEST_LIMIT = 64 * 1024
TOOL_PAGES = 8
TOOL_LIMIT = 256
SESSION_ID_LIMIT = 256
CONFIG_FIELDS = {"api_base", "ca", "timeout"}
CONFIG_OPTIONAL = {"allow_private", "addresses", "path", "protocol_revision"}


def normalized_path(value):
    """The MCP endpoint path under the origin: absolute, ASCII, no query,
    fragment, percent-encoding, backslash, empty segment or dot segment; blank
    means `/mcp`. Case is kept exactly (ADR 0120 test 20: a variant must never
    match a wider path, so no normalization is attempted)."""
    if value is None or value == "":
        return DEFAULT_PATH
    if (not isinstance(value, str) or len(value) > 253 or not value.startswith("/") or not value.isascii()
            or any(c.isspace() or c in "?#%\\" for c in value) or ".." in value or "//" in value
            or any(segment in (".", "..") for segment in value.split("/"))):
        raise ProviderDenied("Invalid MCP endpoint path.")
    return value


class MCPTransport:
    def __init__(self, config):
        if not isinstance(config, dict) or set(config) - CONFIG_OPTIONAL != CONFIG_FIELDS:
            raise ProviderDenied("Invalid MCP transport configuration.")
        pinned = config.get("addresses", [])
        if not isinstance(pinned, list) or not all(isinstance(a, str) for a in pinned):
            raise ProviderDenied("Invalid MCP transport configuration.")
        try:
            self.pinned = frozenset(str(ipaddress.ip_address(a.strip())) for a in pinned if a.strip())
        except ValueError:
            raise ProviderDenied("Invalid MCP transport configuration.") from None
        if not isinstance(config["api_base"], str) or not config["api_base"]:
            raise ProviderDenied("Invalid MCP transport configuration.")
        if type(config["timeout"]) not in (int, float) or not 0 < config["timeout"] <= 60:
            raise ProviderDenied("Invalid MCP transport configuration.")
        parts = urlsplit(config["api_base"])
        self.allow_private = config.get("allow_private") is True
        # The resolver sets allow_private only where the operator allows private addresses;
        # without it a pinned private address or plain http is refused, as for an unpinned origin.
        if not self.allow_private and any(not ipaddress.ip_address(address).is_global for address in self.pinned):
            raise ProviderDenied("MCP transport requires public addresses.")
        pinned_private = config.get("addresses") and parts.scheme == "http" and self.allow_private
        # ADR 0126: plain http only for a server reached at pinned private addresses.
        if parts.scheme not in ("https", "http") or (parts.scheme == "http" and not pinned_private) \
                or not parts.hostname or parts.path not in ("", "/"):
            raise ProviderDenied("MCP transport requires one TLS origin.")
        self.tls = parts.scheme == "https"
        self.origin = f"{parts.scheme}://{parts.hostname}" + (f":{parts.port}" if parts.port else "")
        self.host, self.port = parts.hostname, parts.port or (443 if self.tls else 80)
        self.path = normalized_path(config.get("path"))
        self.timeout = config["timeout"]
        # None: no revision proven yet; discovery negotiates, calls refuse.
        revision = config.get("protocol_revision")
        if revision is not None and revision not in PROTOCOL_REVISIONS:
            raise ProviderDenied("Invalid MCP protocol revision.")
        self.revision = revision
        self.context = ssl.create_default_context(cafile=str(config["ca"]))
        self.session_id = None
        self.server_info = {}

    # --- wire ---------------------------------------------------------------

    def _connection(self):
        """A verified connection to the registered origin. A transport of another route gives its own."""
        return checked_connection(self)

    def _post(self, body, token, *, expect_body=True, allow_auth_retry=False):
        """One JSON-RPC message; the reply is the JSON-RPC response with this
        message's id, whether the server answered as JSON or as one SSE stream."""
        if self.revision is None:
            raise TransportFailed("protocol")  # nothing is sent without a revision
        data = json.dumps(body, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        if len(data) > REQUEST_LIMIT:
            raise TransportFailed("oversized")
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": self.revision}
        if self.session_id is not None:
            headers["Mcp-Session-Id"] = self.session_id
        if token is not None:
            headers["Authorization"] = "Bearer " + token
        connection = None
        try:
            connection = self._connection()
            connection.request("POST", self.path, data, headers)
            response = connection.getresponse()
            raw = response.read(RESPONSE_LIMIT + 1)
        except ssl.SSLError:
            raise TransportFailed("tls") from None
        except (OSError, http.client.HTTPException):
            raise TransportFailed("connection") from None
        finally:
            if connection is not None:
                connection.close()
            del headers
        if len(raw) > RESPONSE_LIMIT:
            raise TransportFailed("oversized")
        if 300 <= response.status < 400:
            raise TransportFailed("redirect")  # never followed, whatever the destination
        if response.status == 401:
            if token is not None and not allow_auth_retry:
                # The closed status label, never the server's text.
                raise GrantRevoked("api-401")
            raise TransportFailed("401")
        if response.status == 403:
            # 403 is a permission/network refusal, never a revoked credential.
            raise TransportFailed("403")
        if response.status == 429:
            raise TransportFailed("quota")
        if response.status == 404:
            raise TransportFailed("not found")
        if not expect_body:
            if response.status not in (200, 202, 204):
                raise TransportFailed(str(response.status))
            return None
        if response.status != 200:
            raise TransportFailed(str(response.status))
        session = response.getheader("Mcp-Session-Id")
        if session is not None:
            if not isinstance(session, str) or not session or len(session) > SESSION_ID_LIMIT or not session.isascii() \
                    or not session.isprintable():
                raise TransportFailed("session")
            self.session_id = session
        content_type = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
        if content_type == "text/event-stream":
            message = self._sse_response(raw, body["id"])
        else:
            try:
                message = json.loads(raw)
            except ValueError:
                raise TransportFailed("json") from None
        return self._result(message, body["id"])

    @staticmethod
    def _sse_response(raw, wanted):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise TransportFailed("json") from None
        for event in text.replace("\r\n", "\n").replace("\r", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in event.split("\n") if line.startswith("data:"))
            if not data:
                continue
            try:
                message = json.loads(data)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("id") == wanted:
                return message
        raise TransportFailed("json")

    @staticmethod
    def _result(message, wanted):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or message.get("id") != wanted:
            raise TransportFailed("json")
        if "error" in message:
            error = message["error"]
            code = error.get("code") if isinstance(error, dict) else None
            failure = TransportFailed("rpc-" + str(code) if type(code) is int and -32999 <= code <= 32999 else "rpc")
            # The label stays closed; the server's words are for the model only.
            failure.detail = error.get("message") if isinstance(error, dict) else None
            raise failure
        result = message.get("result")
        if not isinstance(result, dict):
            raise TransportFailed("json")
        return result

    def _request(self, method, params, token, *, allow_auth_retry=False):
        return self._post({"jsonrpc": "2.0", "id": str(uuid4()), "method": method, "params": params},
                          token, allow_auth_retry=allow_auth_retry)

    # --- session -------------------------------------------------------------

    def initialize(self, token=None, *, allow_auth_retry=False):
        """Open the session; refuse any protocol revision but this transport's."""
        self.session_id = None
        result = self._request("initialize", {"protocolVersion": self.revision, "capabilities": {},
                                              "clientInfo": dict(CLIENT_INFO)}, token,
                               allow_auth_retry=allow_auth_retry)
        # A server may echo a revision it does not support (some managed
        # servers do), so the handshake alone settles nothing: `negotiate`
        # counts a revision only once `tools/list` answers under it.
        if result.get("protocolVersion") != self.revision:
            raise TransportFailed("protocol")
        info = result.get("serverInfo") if isinstance(result.get("serverInfo"), dict) else {}
        self.server_info = {key: str(info[key])[:64] for key in ("name", "version") if isinstance(info.get(key), str)}
        capabilities = result.get("capabilities")
        if not isinstance(capabilities, dict) or not isinstance(capabilities.get("tools"), dict):
            raise TransportFailed("capabilities")
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, token, expect_body=False,
                   allow_auth_retry=allow_auth_retry)
        return dict(self.server_info)

    def negotiate(self, token=None):
        """ADR 0095: the newest listed revision this server proves, with its
        identity and tools. A revision counts only when the server echoes it
        at `initialize` and then answers `tools/list` under its header; a
        refusal of the revision moves to the next one, and any other failure
        (TLS, credential, destination, reachability) ends negotiation."""
        for revision in PROTOCOL_REVISIONS:
            self.revision = revision
            try:
                info = self.initialize(token)
                tools = self.list_tools(token)
            except TransportFailed as exc:
                if str(exc) in REVISION_REFUSALS or str(exc).startswith("rpc"):
                    continue
                self.revision = None
                raise
            return revision, info, tools
        self.revision = None
        raise TransportFailed("protocol")

    def list_tools(self, token=None, *, allow_auth_retry=False):
        """Every tool the server declares, as untrusted dictionaries of its own
        fields (`name`, `description`, `inputSchema`), bounded in count."""
        tools, cursor = [], None
        for _ in range(TOOL_PAGES):
            result = self._request("tools/list", {"cursor": cursor} if cursor else {}, token,
                                   allow_auth_retry=allow_auth_retry)
            page = result.get("tools")
            if not isinstance(page, list) or any(not isinstance(tool, dict) for tool in page):
                raise TransportFailed("json")
            tools.extend(page)
            if len(tools) > TOOL_LIMIT:
                raise TransportFailed("oversized")
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                return tools
        raise TransportFailed("oversized")


def discover(config, token=None):
    """Open a session and list the server's tools (ADR 0077's registration
    discovery): the revision the session used, the server's name and version
    and its raw tool declarations, all untrusted, or a closed failure label.
    With a recorded revision the session uses it; without one it negotiates
    (ADR 0095)."""
    transport = MCPTransport(config)
    value = None
    if token is not None:
        value = bytes(token).decode() if not isinstance(token, str) else token
    try:
        if transport.revision is None:
            return transport.negotiate(value)
        info = transport.initialize(value)
        return transport.revision, info, transport.list_tools(value)
    finally:
        del value


def _probe_outcome(failure, refusal):
    """The Test action's fixed outcome for a failure. A server that answered
    at the origin but refused the path is not unreachable: a public documentation
    server answered 403 at /mcp and served MCP at /api/mcp (2026-09-23), and the page
    called that "unreachable" with nothing to act on."""
    if failure == "tls":
        return "tls-refused"
    if refusal:
        return "protocol"
    if failure in ("403", "404", "405", "not found", "redirect") or (failure.isdigit() and failure.startswith("4")):
        return "refused"
    return "unreachable"


def probe_origin(config):
    """Reach the registered origin without any member's token (the Connectors
    tab's Test): TLS against the chosen bundle, the private-destination rule,
    and an `initialize` at the recorded revision, or at each listed revision
    before discovery has recorded one. A server that demands a credential
    answers 401, which is the server answering. A server that no longer speaks
    the recorded revision is unreachable at it. The outcome is one of a fixed
    set and the version text is bounded."""
    try:
        transport = MCPTransport(config)
    except ProviderDenied:
        return "unsupported", ""
    transport.timeout = min(transport.timeout, 10)
    revisions = (transport.revision,) if transport.revision is not None else PROTOCOL_REVISIONS
    for revision in revisions:
        transport.revision = revision
        try:
            info = transport.initialize(None)
        except GrantRevoked:
            return "reachable", ""
        except TransportFailed as exc:
            if str(exc) == "401":
                return "reachable", ""
            refusal = str(exc) in REVISION_REFUSALS or str(exc).startswith("rpc")
            if refusal and revision != revisions[-1]:
                continue
            return _probe_outcome(str(exc), refusal), ""
        break
    version = " ".join(v for v in (info.get("name", ""), info.get("version", "")) if v)
    return "reachable", version[:64]
