"""Test support: a fake MCP server and its fixture, shared by the MCP connector tests, and the local test PKI of the
TLS fakes (:func:`local_pki`)."""
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import ssl
import tempfile
import threading
from unittest import TestCase

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from workspaces.mcp_transport import PROTOCOL_REVISIONS


def local_pki(root):
    """``(ca.pem, tls.key)`` under ``root``: a self-signed server certificate for 127.0.0.1 and localhost."""
    now = datetime.now(timezone.utc)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "local test fake")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                                                        x509.DNSName("localhost")]), critical=False)
            .sign(key, hashes.SHA256()))
    (root / "ca.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (root / "tls.key").write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                     serialization.NoEncryption()))
    return root / "ca.pem", root / "tls.key"


# The newest revision the client speaks; a transport built for a call carries one.
REVISION = PROTOCOL_REVISIONS[0]


# The revision whose handshake real servers refuse from this client (ADR 0095).
MODERN = "2026-07-28"
TOKEN = "mcp-bearer-token-for-tests"
SEARCH = {"name": "search", "description": "Search the documentation.",
          "inputSchema": {"type": "object", "properties": {"query": {"type": "string", "description": "Words to find."},
                                                           "limit": {"type": "integer", "default": 10}},
                          "required": ["query"], "additionalProperties": False, "$schema": "https://json-schema.org/draft/2020-12/schema"}}
READ_PAGE = {"name": "read_page", "description": "Read one page by id.",
             "inputSchema": {"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]}}
ODD = {"name": "odd", "description": "A tool whose schema the table cannot carry.",
       "inputSchema": {"type": "object", "properties": {"where": {"allOf": [{"type": "string"}, {"type": "integer"}]}}}}


class _State:
    def __init__(self):
        self.tools = [dict(SEARCH), dict(READ_PAGE), dict(ODD)]
        # The revisions this server speaks, newest first. `initialize` for one
        # it does not speak answers its newest, as a conforming server does.
        self.speaks = list(PROTOCOL_REVISIONS)
        # Some managed servers echo any requested revision at `initialize`
        # and refuse it on the next request (ADR 0093).
        self.echo_any = False
        self.require_token = False
        self.redirect = False
        self.sse = False
        self.page_size = None
        self.oversized = False
        self.requests = []
        self.session = "session-1"
        self.results = {}
        self.server_info = {"name": "fake-docs", "version": "0.3"}
        self.error = None


class _Handler(BaseHTTPRequestHandler):
    state = None

    def log_message(self, *args):
        pass

    def _send(self, status, body=None, headers=None, content_type="application/json"):
        data = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else b"")
        self.send_response(status)
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _reply(self, message, result, headers=None):
        reply = {"jsonrpc": "2.0", "id": message["id"], "result": result}
        if self.state.sse:
            body = ("event: message\ndata: " + json.dumps(reply) + "\n\n").encode()
            return self._send(200, body, headers, content_type="text/event-stream")
        return self._send(200, reply, headers)

    def do_GET(self):
        self._send(405)

    def do_POST(self):
        state = self.state
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        message = json.loads(raw)
        state.requests.append((self.path, dict(self.headers), message))
        if state.redirect:
            return self._send(307, None, {"Location": "https://elsewhere.example.test/mcp"})
        if state.require_token and self.headers.get("Authorization") != "Bearer " + TOKEN:
            return self._send(401, {"error": "unauthorized"})
        if self.path != "/mcp":
            return self._send(404, {"error": "not found"})
        method = message.get("method")
        if method == "notifications/initialized":
            return self._send(202)
        header = self.headers.get("MCP-Protocol-Version")
        if method == "initialize":
            if header == MODERN:
                # What Cloudflare's servers, Context7 and Hugging Face answered
                # on 2026-09-23: `initialize` is the legacy handshake.
                return self._send(400, {"jsonrpc": "2.0", "id": message["id"], "error": {
                    "code": -32020, "message": "Bad Request: the request headers and body disagree"}})
            asked = message.get("params", {}).get("protocolVersion")
            answer = asked if state.echo_any or asked in state.speaks else state.speaks[0]
            return self._reply(message, {"protocolVersion": answer, "capabilities": {"tools": {}},
                                         "serverInfo": state.server_info}, {"Mcp-Session-Id": state.session})
        if header not in state.speaks:
            return self._send(400, {"error": "Unsupported protocol version"})
        if self.headers.get("Mcp-Session-Id") != state.session:
            return self._send(404, {"error": "no session"})
        if state.error is not None:
            return self._send(200, {"jsonrpc": "2.0", "id": message["id"], "error": state.error})
        if method == "tools/list":
            tools = state.tools
            if state.page_size:
                cursor = int(message.get("params", {}).get("cursor") or 0)
                page = tools[cursor:cursor + state.page_size]
                result = {"tools": page}
                if cursor + state.page_size < len(tools):
                    result["nextCursor"] = str(cursor + state.page_size)
                return self._reply(message, result)
            return self._reply(message, {"tools": tools})
        if method == "tools/call":
            params = message.get("params", {})
            name = params.get("name")
            if state.oversized:
                return self._reply(message, {"content": [{"type": "text", "text": "x" * (3 * 1024 * 1024)}]})
            if name in state.results:
                return self._reply(message, state.results[name])
            if name == "search":
                return self._reply(message, {"content": [{"type": "text", "text": f"Results for {params['arguments']['query']}"},
                                                         {"type": "image", "data": "AAAA", "mimeType": "image/png"}],
                                             "structuredContent": {"hits": [{"id": "p1", "title": "Plan"}]}})
            if name == "read_page":
                return self._reply(message, {"content": [{"type": "text", "text": "Page body"}]})
            return self._reply(message, {"content": [{"type": "text", "text": "Unknown tool"}], "isError": True})
        return self._send(200, {"jsonrpc": "2.0", "id": message.get("id"), "error": {"code": -32601, "message": "Method not found"}})


class FakeMCPServer:
    """A synthetic Streamable HTTP MCP server on the loopback over TLS."""
    State, Handler = _State, _Handler

    def __init__(self, certificate, key):
        self.state = self.State()
        handler = type("Handler", (self.Handler,), {"state": self.state})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(certificate), str(key))
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.base = f"https://127.0.0.1:{self.server.server_address[1]}"
        # The same server under a DNS name the registry accepts (an origin is
        # never an IP literal); the certificate names both.
        self.named = f"https://localhost:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": .01}, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def reset(self):
        self.state.__init__()


class MCPServerFixture(TestCase):
    server = FakeMCPServer

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.directory = tempfile.TemporaryDirectory()
        certificate, key = local_pki(Path(cls.directory.name))
        cls.fake = cls.server(certificate, key)
        cls.ca = str(certificate)

    @classmethod
    def tearDownClass(cls):
        cls.fake.close()
        cls.directory.cleanup()
        super().tearDownClass()

    def setUp(self):
        self.fake.reset()
        self.state = self.fake.state

    def config(self, **overrides):
        return {"api_base": self.fake.base, "ca": self.ca, "timeout": 5, "allow_private": True, "path": "/mcp",
                "protocol_revision": REVISION, **overrides}
