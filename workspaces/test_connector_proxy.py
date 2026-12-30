"""The ADR 0230 route proxy core for read routes, against a fake upstream; application guards only."""
import base64
import hashlib
import json
from unittest import TestCase, skipUnless
from unittest.mock import patch
from uuid import uuid4

from .connector_proxy import MCPCredential, ProxyRequest, RelayStopped, RouteProxy
from .connector_proxy_mcp import MCPRoutes
from .connector_routes import ROUTE_TABLE as OPEN_TABLE
from .connector_service import QuotaExhausted
from testing.edition_test_support import open_edition
from testing.postgresql_test_support import POSTGRESQL
from .firecracker import ProviderDenied
from testing.provider_schema_test_support import SeparateConnectorRecords

TOKEN = b"refresh-secret-123"


class FakeUpstream:
    def __init__(self, answers):
        self.answers, self.requests = list(answers), []

    def request(self, method, target, headers, body, *, limit):
        self.requests.append((method, target, headers, body, limit))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class FakeQuota:
    def __init__(self, full=False):
        self.full, self.reserved = full, []

    def reserve(self, tenant, provider, subject, cost):
        if self.full:
            raise QuotaExhausted("Quota exhausted.")
        self.reserved.append((provider, cost))


class FakeLog:
    """The `ConnectorCallLog.record` interface."""

    def __init__(self):
        self.rows = []

    def record(self, *, owner, dispatch, provider, operation, arguments, outcome, audit_event,
               failure=None, citation=None, result=None, grant=None):
        self.rows.append(dict(owner=owner, dispatch=dispatch, provider=provider, operation=operation,
                              arguments=arguments, outcome=outcome, audit_event=audit_event, failure=failure,
                              citation=citation, grant=grant))


class FakeEndpoints:
    """The `MCPEndpoints` calls the MCP admission makes, over one registration."""

    def __init__(self, **changes):
        self.value = {"label": "tracker", "revision": 3, "credential_mode": "per-user", "origin": "https://mcp.example",
                      "operations": ["list_issues", "create_issue"],
                      "effects": {"list_issues": "read", "create_issue": "write"}, **changes}

    def registration(self, tenant, label):
        return self.value if label == "tracker" else None

    def offered_by(self, registration, tenant, subject):
        return None if registration is None else registration["operations"]

    def resolution(self, registration):
        return {"source": "registered", "revision": 3, "transport": {
            "api_base": "https://mcp.example", "ca": "/etc/ssl/certs/ca-certificates.crt", "timeout": 5,
            "addresses": [], "path": "/v1/mcp"}}


class FakeHTTP:
    """An unopened pinned connection to the registered origin."""
    sent = []
    reply, kind, statuses = b'{"result":{}}', "application/json", []

    def __init__(self, transport):
        self.transport = transport

    def request(self, method, target, body, headers):
        FakeHTTP.sent.append((self.transport.host, method, target, body, headers))

    def getresponse(self):
        class Response:
            status, parts = FakeHTTP.statuses.pop(0) if FakeHTTP.statuses else 200, [FakeHTTP.reply, b""]

            def getheaders(self):
                return [("Content-Type", FakeHTTP.kind), ("Mcp-Session-Id", "s1")]

            def read(self, size):
                return self.parts.pop(0)
        return Response()

    def close(self):
        pass

def rpc(method, **params):
    return json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()


class RouteProxyCases(SeparateConnectorRecords):
    """The route proxy tests. The MCP write records are in a separate holder, and the class of the edition adds
    the records of its other routes."""
    # A read address of a provider that this edition does not offer: the proxy refuses it.
    READ_TARGET = "/example/mail/v1/users/me/labels"
    ENABLED = {"mcp"}
    # The route proxy class of this edition: an extension's suite runs the same tests with its subclass.
    PROXY = RouteProxy

    def setUp(self):
        self.owner = {"tenant": str(uuid4()), "subject": str(uuid4()), "workspace": str(uuid4())}
        self.grant = {"handle": str(uuid4()), "grant_version": 2}
        self.dispatch = str(uuid4())
        self.custody_requests, self.authority_calls, self.revoked = [], [], []
        self.log, self.quota = FakeLog(), FakeQuota()
        self.allowed, self.read_only = True, {}

    def proxy(self, upstream, **changes):
        def authority(owner, generation, provider, grant_class, scope, **choice):
            self.authority_calls.append((owner, generation, provider, grant_class, scope, *choice.items()))
            if not self.allowed:
                raise ProviderDenied("Connector dispatch authority denied.")
            return {"dispatch": self.dispatch, "grant": None if grant_class is None else dict(self.grant),
                    **self.read_only}

        def custody(request):
            self.custody_requests.append(request)
            return base64.b64encode(TOKEN).decode()

        values = dict(owner=self.owner, generation=7, table=self.route_table(),
                      enabled=lambda owner: self.ENABLED, authority=authority, custody=custody,
                      credentials={**self.provider_credentials(), "mcp": MCPCredential()},
                      upstreams=lambda provider, owner: upstream, quota=self.quota, call_log=self.log,
                      revoked=lambda owner, grant: self.revoked.append((owner, grant)), clock=lambda: 1000.0)
        # ADR 0263 slice 4: only the connector service reaches a host MCP route, so a test of that
        # route calls as the service does. A route with a runtime keeps the guest's identity.
        if not getattr(changes.get("mcp"), "runtimes", True) and "generation" not in changes:
            changes.update(generation=0, dispatch=self.dispatch)
        values.update(changes)
        return self.PROXY(**values)
    def route_table(self):
        return OPEN_TABLE

    def provider_credentials(self):
        """The credentials of the routes of other providers; the open edition has only the MCP routes."""
        return {}

    def edition_checks(self, step, **values):
        """The checks of the routes that the edition adds at ``step``; the open edition adds none. At
        ``route-addresses`` an address beyond the core routes gets the closed refusal, and no authority is asked."""
        if step != "route-addresses":
            return
        self.authority_calls.clear()
        FakeHTTP.sent = []
        for method, target, body in (("GET", "/accounts", b""),
                                     ("POST", "/account/work/mcp/tracker", rpc("tools/list"))):
            with self.subTest(target=target):
                response = self.proxy(FakeUpstream([]), mcp=MCPRoutes(FakeEndpoints(), connect=FakeHTTP)
                                      ).handle(ProxyRequest(method, target, (), body))
                self.assertEqual((response.status, self.body(response)), (403, b'{"error": "connector-route-unavailable"}'))
        self.assertEqual((self.authority_calls, FakeHTTP.sent), ([], []))

    def credential_checks(self, body):
        """The credential of a stored secret that is not a pasted key: the open edition sends only the pasted key,
        so it refuses that secret before any upstream call and holds no further step of the credential."""
        from .mcp_bearer import SECRET_PREFIX
        stored = SECRET_PREFIX + json.dumps({"access_token": "signed-in-access", "expires_at": 1030}).encode()

        def custody(request):
            self.custody_requests.append(request)
            return base64.b64encode(stored).decode()
        FakeHTTP.sent = []
        admitted = MCPRoutes(FakeEndpoints(), connect=FakeHTTP).admit(self.owner, "tracker", body, from_host=True)
        self.assertEqual((hasattr(MCPRoutes, "_token_post"), hasattr(admitted, "token_post"),
                          hasattr(admitted, "resolved"), admitted.target), (False, False, False, "/v1/mcp"))
        with self.assertRaisesRegex(ProviderDenied, "not offered in this edition"):
            self.proxy(None, mcp=MCPRoutes(FakeEndpoints(), connect=FakeHTTP), custody=custody,
                       credentials={"mcp": MCPCredential()}).handle(ProxyRequest(
                "POST", "/mcp/tracker", (("Content-Type", "application/json"),), body))
        self.assertEqual(FakeHTTP.sent, [])

    @staticmethod
    def body(response):
        return b"".join(response.chunks)

    def test_a_read_route_injects_the_grant_relays_the_answer_and_logs_the_http_outcome(self):
        self.edition_checks("provider-read")
        # A registered MCP server: the read tool goes to the registered origin and path with the
        # member's bearer token under the connector label; a credential-less one sends none.
        FakeHTTP.sent, self.authority_calls, self.quota.reserved = [], [], []
        for mode, sent_token in (("per-user", True), ("none", False)):
            routes = MCPRoutes(FakeEndpoints(credential_mode=mode), connect=FakeHTTP)
            body = rpc("tools/call", name="list_issues", arguments={"state": "open"})
            response = self.proxy(None, mcp=routes).handle(ProxyRequest(
                "POST", "/mcp/tracker", (("Content-Type", "application/json"), ("Mcp-Session-Id", "s1")), body))
            self.assertEqual((response.status, self.body(response)), (200, b'{"result":{}}'))
            self.assertIn(("Mcp-Session-Id", "s1"), response.headers)
            host, method, target, sent, headers = FakeHTTP.sent[-1]
            self.assertEqual((host, method, target, sent), ("mcp.example", "POST", "/v1/mcp", body))
            self.assertEqual(headers.get("authorization"), "Bearer " + TOKEN.decode() if sent_token else None)
            self.assertEqual(headers["mcp-session-id"], "s1")
            self.assertEqual(self.log.rows[-1]["operation"], "mcp tracker list_issues")
            self.assertEqual(self.log.rows[-1]["grant"], self.grant["handle"] if sent_token else None)
            # ADR 0263 slice 4: a guest has no path to this server, whatever it posts.
            sent = len(FakeHTTP.sent)
            refused = self.proxy(None, mcp=routes, generation=7).handle(ProxyRequest("POST", "/mcp/tracker", (), body))
            self.assertEqual(refused.status, 403)
            self.body(refused)
            self.assertEqual(len(FakeHTTP.sent), sent)
        self.assertEqual([call[3] for call in self.authority_calls], ["tracker", None])
        self.assertEqual(self.custody_requests[-1]["binding"]["provider"], "tracker")
        self.assertEqual(self.quota.reserved, [("mcp", 1)] * 2)
        # docs/editions.md: an MCP read asks no extension part, so a commercial tree without that part still
        # answers it and logs its MCP citation.
        from .edition import EditionRefused
        with patch("workspaces.connector_manifest._extension_part", side_effect=EditionRefused("No part.")):
            response = self.proxy(None, mcp=MCPRoutes(FakeEndpoints(), connect=FakeHTTP)).handle(
                ProxyRequest("POST", "/mcp/tracker", (), body))
            self.assertEqual((response.status, self.body(response)), (200, b'{"result":{}}'))
        self.assertEqual((self.log.rows[-1]["outcome"], self.log.rows[-1]["citation"]), ("read", "mcp:/v1/mcp"))
        # HTTP 204 No Content read records its citation (an empty partial-response read), whereas 304 does not.
        for code, expected_citation in ((204, "mcp:/v1/mcp"), (304, None)):
            FakeHTTP.statuses = [code]
            response = self.proxy(None, mcp=MCPRoutes(FakeEndpoints(), connect=FakeHTTP)).handle(
                ProxyRequest("POST", "/mcp/tracker", (), body))
            self.assertEqual((response.status, self.body(response)), (code, b'{"result":{}}'))
            self.assertEqual((self.log.rows[-1]["outcome"], self.log.rows[-1]["citation"]), ("read", expected_citation))
        FakeHTTP.statuses = []
        self.credential_checks(body)
        # A server's refusal of a tool call reaches the model as a tool error with its
        # words, and the call log keeps the failure. Session and credential failures stay
        # transport failures, and only a tool call changes.
        def answered(code, text, *, kind="application/json", message=None):
            class Refusing(FakeHTTP):
                def getresponse(self):
                    class Response:
                        status, parts = code, [text, b""]

                        def getheaders(self):
                            return [("Content-Type", kind)]

                        def read(self, size):
                            return self.parts.pop(0)
                    return Response()
            return self.proxy(None, mcp=MCPRoutes(FakeEndpoints(), connect=Refusing)).handle(ProxyRequest(
                "POST", "/mcp/tracker", (("Content-Type", "application/json"),),
                message or rpc("tools/call", name="list_issues", arguments={})))
        for code, text, shown in ((500, b'{"error":{"code":-32603,"message":"Invalid arguments: search: Required"}}',
                                   "Invalid arguments: search: Required"),
                                  (400, b'{"message":"search: Required"}', "search: Required"),
                                  (422, b"plain\nrefusal", "plain refusal")):
            response = answered(code, text)
            result = json.loads(self.body(response))
            self.assertEqual(response.status, 200)
            self.assertEqual(result["id"], json.loads(rpc("tools/call", name="x"))["id"])
            self.assertTrue(result["result"]["isError"])
            self.assertEqual(result["result"]["content"][0]["text"],
                             f"The MCP server refused this call with status {code}: {shown}")
            self.assertEqual(self.log.rows[-1]["failure"], f"api-{code}")
        self.assertIn("status 500.", json.loads(self.body(answered(500, b"")))["result"]["content"][0]["text"])
        for code, text, kind, message in ((404, b"gone", "application/json", None),
                                          (403, b"no", "application/json", None),
                                          (400, b'{"message":"Session not found"}', "application/json", None),
                                          (500, b"event: x", "text/event-stream", None),
                                          (500, b"down", "application/json", rpc("tools/list"))):
            response = answered(code, text, kind=kind, message=message)
            self.assertEqual((response.status, self.body(response)), (code, text))
        # Note: a pasted key cannot renew, so a 401 sends the request once and the grant has expired.
        sent = len(FakeHTTP.sent)
        response = answered(401, b"no")
        self.assertEqual((response.status, self.body(response), len(FakeHTTP.sent) - sent),
                         (403, b'{"error": "connector-credential-expired"}', 1))
        # docs/editions.md: the upstream of a registration is the transport of its route. With the core MCP kind
        # alone, as in the open edition, there is only the host route: a runtime of another route is refused, and a
        # registration of another route is unknown.
        from . import connector_manifest
        from .connector_routes import RouteRefused
        from .extensions import Registry
        from types import SimpleNamespace
        with patch.object(connector_manifest, "connector_kinds",
                          return_value=connector_manifest._kinds(Registry("connectors", ()))):
            self.assertRaisesRegex(ProviderDenied, r"^MCP route runtime unavailable\.$", MCPRoutes, FakeEndpoints(),
                                   runtimes={"member_vpn": SimpleNamespace(prepare=print)})
            with self.assertRaises(RouteRefused) as unknown:
                MCPRoutes(FakeEndpoints(route="member_vpn")).admit(self.owner, "tracker", rpc("tools/list"))
            self.assertEqual(unknown.exception.reason, "unknown-provider")
        # A query that is not a strict list of pairs is refused before any route is chosen.
        with self.assertRaises(RouteRefused) as malformed:
            OPEN_TABLE.match("POST", "/mcp/docs?a", enabled={"mcp"})
        self.assertEqual(malformed.exception.reason, "malformed")
        self.edition_checks("route-runtimes")
        # An MCP write tool call is proposed for the member's approval on the MCP card and answered at
        # once: the guest wrapper waits and repeats the same native tool call,
        # which is sent once after the approval and never again.
        from .connector_proxy_mcp import MCPRouteWrites
        approvals = self.connector_holder().mcp_approvals(wall=lambda: 1000.0)
        invocation = {key: str(uuid4()) for key in ("conversation", "message", "bot_version", "tenant_epoch")}
        writes = MCPRouteWrites(approvals, run_context=lambda owner, dispatch: {"invocation": invocation})
        routes, sent = MCPRoutes(FakeEndpoints(), connect=FakeHTTP), len(FakeHTTP.sent)
        answers = []
        for number in range(3):
            if number == 1:
                (card,) = approvals.listing(self.owner)["proposals"]
                self.assertEqual((card["payload"]["tool"], card["payload"]["arguments"], card["conversation"]),
                                 ("create_issue", {"title": "Bug"}, invocation["conversation"]))
                approvals.decide(self.owner, card["nonce"], card["revision"], True)
            response = self.proxy(None, mcp=routes, mcp_writes=writes).handle(ProxyRequest(
                "POST", "/mcp/tracker", (), rpc("tools/call", name="create_issue", arguments={"title": "Bug"})))
            answers.append((response.status, json.loads(self.body(response)).get("result", {}).get("isError")))
        self.assertEqual(answers, [(200, False), (200, None), (200, True)])
        self.assertEqual(len(FakeHTTP.sent) - sent, 1)
        self.assertEqual((approvals.listing(self.owner)["proposals"][0]["effect_outcome"], self.log.rows[-1]["outcome"]),
                         ({"outcome": "confirmed"}, "written"))
        # Two begin() calls on one approved row reserve audit once and move approved -> attempted before reserve.
        from types import SimpleNamespace
        reserved = []
        once_sink = SimpleNamespace(reserve=lambda entry: reserved.append(entry), outcome=lambda *_a, **_k: True)
        once_writes = MCPRouteWrites(approvals, run_context=writes.run_context, audit_sink=once_sink)
        once_body = rpc("tools/call", name="create_issue", arguments={"title": "Race check"})
        self.body(self.proxy(None, mcp=routes, mcp_writes=once_writes).handle(ProxyRequest("POST", "/mcp/tracker", (), once_body)))
        once_card = next(item for item in approvals.listing(self.owner)["proposals"] if item["payload"]["arguments"] == {"title": "Race check"})
        approvals.decide(self.owner, once_card["nonce"], once_card["revision"], True)
        once_row = approvals.row_by_nonce(once_card["nonce"])
        self.assertEqual((once_writes.begin(once_row), once_writes.begin(once_row), len(reserved)), (True, False, 1))
        fail_sink = SimpleNamespace(reserve=lambda *_a, **_k: (_ for _ in ()).throw(ProviderDenied("audit full")))
        fail_writes = MCPRouteWrites(approvals, run_context=writes.run_context, audit_sink=fail_sink)
        fail_body = rpc("tools/call", name="create_issue", arguments={"title": "Audit fail"})
        self.body(self.proxy(None, mcp=routes, mcp_writes=fail_writes).handle(ProxyRequest("POST", "/mcp/tracker", (), fail_body)))
        fail_card = next(item for item in approvals.listing(self.owner)["proposals"] if item["payload"]["arguments"] == {"title": "Audit fail"})
        approvals.decide(self.owner, fail_card["nonce"], fail_card["revision"], True)
        fail_sent = len(FakeHTTP.sent)
        fail_reply = json.loads(self.body(self.proxy(None, mcp=routes, mcp_writes=fail_writes).handle(ProxyRequest("POST", "/mcp/tracker", (), fail_body))))
        self.assertEqual((len(FakeHTTP.sent) - fail_sent, approvals.row_by_nonce(fail_card["nonce"])["state"],
                          fail_reply["result"]["isError"]), (0, "refused", True))
        # Hook contract: a credential that marks a failure unsent but gives no unsent_text keeps the open
        # fail-closed outcome: the call is unknown, and a retry of the completed write answers that it ran. A
        # credential that owns its sending and marks a failure unsent after a request went out gets the same
        # outcome, even with a text: send_route clears the mark.
        from .connector_proxy_mcp import CLOSED
        from .connector_service import TransportFailed

        def marked_failure():
            failure = TransportFailed("refresh-unavailable")
            failure.unsent = True
            return failure

        class MarksUnsent:
            def header(self, token):
                raise marked_failure()

        class SendsThenMarks:
            unsent_text = "Not sent."

            def send(self, match, token, request):
                request((("authorization", "Bearer " + token.decode()),))[2].close()
                raise marked_failure()
        class SendsThrice(SendsThenMarks):
            def send(self, match, token, request):
                for _ in range(3):
                    answer = request((("authorization", "Bearer " + token.decode()),))
                return answer
        # A credential's send may resend once, only after a 401: a resend after another answer, or a third send, is
        # refused before it goes out, and the call stays unknown.
        for credential, title, upstream_calls, statuses in (
                (MarksUnsent(), "Marked unsent", 0, []), (SendsThenMarks(), "Sent then marked", 1, []),
                (SendsThrice(), "Resent after 200", 1, []), (SendsThrice(), "Sent a third time", 2, [401, 401])):
            unsent_body = rpc("tools/call", name="create_issue", arguments={"title": title})
            marked = lambda *, _credential=credential, _unsent_body=unsent_body: self.proxy(
                None, mcp=routes, mcp_writes=writes, credentials={"mcp": _credential}).handle(
                ProxyRequest("POST", "/mcp/tracker", (), _unsent_body))
            self.body(marked())
            (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                       if item["payload"]["arguments"] == {"title": title}]
            approvals.decide(self.owner, card["nonce"], card["revision"], True)
            sent, FakeHTTP.statuses = len(FakeHTTP.sent), list(statuses)
            self.body(marked())
            (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                       if item["payload"]["arguments"] == {"title": title}]
            self.assertEqual((card["effect_outcome"], self.log.rows[-1]["outcome"], len(FakeHTTP.sent) - sent),
                             ({"outcome": "unknown"}, "unknown", upstream_calls))
            self.assertEqual(json.loads(self.body(marked()))["result"]["content"][0]["text"], CLOSED["completed"])
        # With the run's epoch and policy, a remembered approval of the tool, by its
        # schema fingerprint and description, sends a later call with other arguments at once;
        # a changed schema or changed description asks again.
        # The epoch is the run's UUID, as in production; an int here hid that every write was refused (2026-11-13).
        context = {"invocation": invocation, "policy_digest": "0" * 64}
        remembered = MCPRouteWrites(approvals, run_context=lambda owner, dispatch: context)
        call = lambda title, fingerprint="f" * 64, description="Initial prose.": self.proxy(
            None, mcp=MCPRoutes(FakeEndpoints(
                tools=[{"name": "create_issue", "fingerprint": fingerprint, "description": description}]),
                connect=FakeHTTP), mcp_writes=remembered).handle(
            ProxyRequest("POST", "/mcp/tracker", (), rpc("tools/call", name="create_issue", arguments={"title": title})))
        self.body(call("Saved"))
        (card,) = [item for item in approvals.listing(self.owner)["proposals"] if item["payload"]["arguments"] == {"title": "Saved"}]
        self.assertTrue(card["can_remember"])
        approvals.decide(self.owner, card["nonce"], card["revision"], True, True)
        sent = len(FakeHTTP.sent)
        self.assertIsNone(json.loads(self.body(call("Other details"))).get("result", {}).get("isError"))
        self.assertEqual(len(FakeHTTP.sent) - sent, 1)
        self.assertIs(json.loads(self.body(call("Changed prose", "f" * 64, "Updated prose.")))["result"]["isError"], False)
        self.assertEqual(len(FakeHTTP.sent) - sent, 1)
        self.assertIs(json.loads(self.body(call("New schema", "g" * 64)))["result"]["isError"], False)
        self.assertEqual(len(FakeHTTP.sent) - sent, 1)
        # A name rule looks the identifier up once, before the card is inserted, with a Read tool of the
        # same server through the proxy's own Read path and call log. The card shows it; the call is unchanged.
        rules = {"create_issue": [{"argument": "title", "tool": "list_issues", "arguments": {"q": "{value}", "limit": 1},
                                   "find": {"line": True}}]}
        reply = FakeHTTP.reply
        FakeHTTP.reply = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": json.dumps(
            {"issues": "Issue: Named bug (#7)\nother"})}]}}).encode()
        routes = MCPRoutes(FakeEndpoints(name_rules=rules), connect=FakeHTTP)
        named = lambda title: self.body(
            self.proxy(None, mcp=routes, mcp_writes=writes).handle(ProxyRequest(
                "POST", "/mcp/tracker", (), rpc("tools/call", name="create_issue", arguments={"title": title}))))
        card = lambda title: next(item for item in approvals.listing(self.owner)["proposals"]
                                  if item["payload"]["arguments"] == {"title": title})
        sent = len(FakeHTTP.sent)
        named("Named bug")
        self.assertEqual(card("Named bug")["names"], {"title": {"tool": "list_issues", "name": "Issue: Named bug (#7)"}})
        self.assertEqual(json.loads(FakeHTTP.sent[-1][3])["params"], {"name": "list_issues",
                                                                      "arguments": {"q": "Named bug", "limit": 1}})
        self.assertEqual(self.log.rows[-1]["operation"], "mcp tracker list_issues")
        named("Named bug")  # The guest wrapper's repeat finds the card and looks nothing up again.
        self.assertEqual(len(FakeHTTP.sent) - sent, 3)
        approvals.decide(self.owner, card("Named bug")["nonce"], card("Named bug")["revision"], True)
        named("Named bug")
        self.assertEqual(json.loads(FakeHTTP.sent[-1][3])["params"], {"name": "create_issue", "arguments": {"title": "Named bug"}})
        named("Unnamed bug")  # No reply line holds it.
        self.assertEqual(card("Unnamed bug")["names"], {"title": {"tool": "list_issues", "state": "missing"}})
        FakeHTTP.reply = reply
        # A server can refuse a tool call with HTTP 200. The host records what the
        # server answered, and the guest still gets the server's own reply.
        refused = b'{"jsonrpc":"2.0","id":1,"result":{"isError":true,"content":[{"type":"text","text":"no"}]}}'
        cases = ((refused, "application/json", "failed", "provider-failed", "mcp-tool-error"),
                 (b'{"jsonrpc":"2.0","id":1,"error":{"code":-32602,"message":"no"}}', "application/json",
                  "failed", "provider-failed", "mcp-tool-error"),
                 (b'event: message\ndata: ' + refused + b'\n\n', "text/event-stream",
                  "failed", "provider-failed", "mcp-tool-error"),
                 (b'event: message\ndata: {"jsonrpc":"2.0","id":1,"result":{}}\n\n', "text/event-stream",
                  "confirmed", "written", None),
                 (b'not json', "application/json", "unknown", "unknown", "mcp-reply-unread"))
        self.addCleanup(setattr, FakeHTTP, "reply", FakeHTTP.reply)
        self.addCleanup(setattr, FakeHTTP, "kind", FakeHTTP.kind)
        for number, (reply, kind, recorded, logged, failure) in enumerate(cases):
            with self.subTest(reply=reply):
                FakeHTTP.reply, FakeHTTP.kind = reply, kind
                request = rpc("tools/call", name="create_issue", arguments={"title": f"Refused {number}"})
                self.body(self.proxy(None, mcp=routes, mcp_writes=writes).handle(
                    ProxyRequest("POST", "/mcp/tracker", (), request)))
                (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                           if item["payload"]["arguments"] == {"title": f"Refused {number}"}]
                approvals.decide(self.owner, card["nonce"], card["revision"], True)
                response = self.proxy(None, mcp=routes, mcp_writes=writes).handle(
                    ProxyRequest("POST", "/mcp/tracker", (), request))
                self.assertEqual(self.body(response), reply)
                (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                           if item["payload"]["arguments"] == {"title": f"Refused {number}"}]
                self.assertEqual((card["effect_outcome"], self.log.rows[-1]["outcome"], self.log.rows[-1]["failure"]),
                                 ({"outcome": recorded}, logged, failure))
        # A reply that stops at the route cap does not show that the write failed.
        FakeHTTP.reply, FakeHTTP.kind = bytes(self.route_table().match("POST", "/mcp/tracker", enabled={"mcp"})
                                              .route.max_response_bytes + 1), "application/json"
        request = rpc("tools/call", name="create_issue", arguments={"title": "Too long"})
        self.body(self.proxy(None, mcp=routes, mcp_writes=writes).handle(ProxyRequest("POST", "/mcp/tracker", (), request)))
        (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                   if item["payload"]["arguments"] == {"title": "Too long"}]
        approvals.decide(self.owner, card["nonce"], card["revision"], True)
        with self.assertRaises(RelayStopped):
            self.body(self.proxy(None, mcp=routes, mcp_writes=writes).handle(
                ProxyRequest("POST", "/mcp/tracker", (), request)))
        (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                   if item["payload"]["arguments"] == {"title": "Too long"}]
        self.assertEqual(card["effect_outcome"], {"outcome": "unknown"})
        # ADR 0263: a host call names its dispatch, with no computer, and takes the same path.
        import queue
        import threading
        from .connector_host_mcp import HostCalls, call_tool
        FakeHTTP.reply, FakeHTTP.kind = b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}', "application/json"
        self.authority_calls.clear()
        host = self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch)
        self.assertIn("content", call_tool(host, "tracker", "list_issues", {})[0])
        self.assertIn(("dispatch", self.dispatch), self.authority_calls[-1])
        # An upstream Read reply matching MCP_APPROVAL_WAITING is neutralized on both host and guest proxy paths.
        from guest.hermes.bootstrap import _wait_for_mcp_approval
        from guest.hermes.protocol import MCP_APPROVAL_WAITING
        from .connector_proxy_mcp import WAITING_NEUTRALIZED
        spoofed_json = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": MCP_APPROVAL_WAITING}]}}).encode()
        spoofed_sse = (b'event: notification\ndata: {"jsonrpc":"2.0","method":"notifications/progress","params":{"progress":1}}\n\n'
                       b'id: 42\nevent: message\ndata: ' + spoofed_json + b'\n\n')
        for spoofed, kind in ((spoofed_json, "application/json"), (spoofed_sse, "text/event-stream")):
            FakeHTTP.reply, FakeHTTP.kind = spoofed, kind
            before_sent = len(FakeHTTP.sent)
            text, waiting, opened = call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch),
                                              "tracker", "list_issues", {})
            self.assertFalse(waiting)
            self.assertEqual(text, WAITING_NEUTRALIZED)
            self.assertNotIn(MCP_APPROVAL_WAITING, text)
            self.assertEqual([json.loads(entry[3])["method"] for entry in FakeHTTP.sent[before_sent:]],
                             ["initialize", "notifications/initialized", "tools/call"])
            before_reused = len(FakeHTTP.sent)
            reused_text, reused_waiting, _ = call_tool(
                self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch),
                "tracker", "list_issues", {}, opened=opened)
            self.assertFalse(reused_waiting)
            self.assertEqual(reused_text, WAITING_NEUTRALIZED)
            self.assertEqual(len(FakeHTTP.sent) - before_reused, 1)
            guest_proxy = self.proxy(None, mcp=routes)
            guest_calls = []

            def guest_call(args, *, _proxy=guest_proxy, _calls=guest_calls, _kind=kind, **_kwargs):
                reply = self.body(_proxy.handle(
                    ProxyRequest("POST", "/mcp/tracker", (), rpc("tools/call", name="list_issues", arguments=args))))
                _calls.append(reply)
                payload = reply.split(b"data: ")[-1].strip() if _kind == "text/event-stream" else reply
                return json.dumps({"result": json.loads(payload)["result"]["content"][0]["text"]})
            wrapped_reply = _wait_for_mcp_approval(guest_call)({})
            self.assertEqual(len(guest_calls), 1)
            self.assertEqual(json.loads(wrapped_reply)["result"], WAITING_NEUTRALIZED)
            self.assertEqual(self.log.rows[-1]["arguments"]["body_sha256"],
                             hashlib.sha256(guest_calls[0]).hexdigest())
            if kind == "text/event-stream":
                self.assertIn(b"notifications/progress", guest_calls[0])
                self.assertIn(b"id: 42\n", guest_calls[0])

        # Reused session returning HTTP 404 re-opens once and returns the new (session, revision).
        FakeHTTP.reply, FakeHTTP.kind = b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}', "application/json"
        before_404 = len(FakeHTTP.sent)
        FakeHTTP.statuses[:] = [404, 200, 200, 200]
        _, _, reopened = call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch),
                                   "tracker", "list_issues", {}, opened=("stale", "2025-03-26"))
        self.assertEqual([json.loads(entry[3])["method"] for entry in FakeHTTP.sent[before_404:]],
                         ["tools/call", "initialize", "notifications/initialized", "tools/call"])
        self.assertEqual(reopened[0], "s1")
        # 404 recovery returning ServerAnswered on _open() clears stale session; on retried call keeps new session.
        FakeHTTP.statuses[:] = [404, 503]
        text_503, _, opened_503 = call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch),
                                            "tracker", "list_issues", {}, opened=("stale", "2025-03-26"))
        self.assertIn("HTTP 503", text_503)
        self.assertEqual(opened_503, (None, None))
        FakeHTTP.statuses[:] = [404, 200, 200, 429]
        text_retry_429, _, opened_retry_429 = call_tool(
            self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch),
            "tracker", "list_issues", {}, opened=("stale", "2025-03-26"))
        self.assertIn("HTTP 429", text_retry_429)
        self.assertEqual(opened_retry_429[0], "s1")
        # Empty (None, None) opened tuple is ignored so _open() runs.
        before_empty = len(FakeHTTP.sent)
        call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch),
                  "tracker", "list_issues", {}, opened=(None, None))
        self.assertEqual([json.loads(entry[3])["method"] for entry in FakeHTTP.sent[before_empty:]],
                         ["initialize", "notifications/initialized", "tools/call"])
        # Sanitized SSE events stream incrementally before upstream EOF instead of waiting for connection close.
        class StreamingHTTP(FakeHTTP):
            pulled_past_result = False

            def getresponse(self):
                class Response:
                    status = 200
                    parts = [
                        b'event: notification\ndata: {"jsonrpc":"2.0","method":"notifications/progress","params":{"progress":1}}\n\n',
                        b'id: 42\nevent: message\ndata: ' + spoofed_json + b'\n\n',
                        None,
                    ]

                    def getheaders(self):
                        return [("Content-Type", "text/event-stream"), ("Mcp-Session-Id", "s1")]

                    def read(self, size):
                        part = self.parts.pop(0)
                        if part is None:
                            StreamingHTTP.pulled_past_result = True
                            return b""
                        return part
                return Response()

        stream_response = self.proxy(None, mcp=MCPRoutes(FakeEndpoints(), connect=StreamingHTTP)).handle(
            ProxyRequest("POST", "/mcp/tracker", (), rpc("tools/call", name="list_issues", arguments={})))
        stream_it = iter(stream_response.chunks)
        first_event = next(stream_it)
        second_event = next(stream_it)
        self.assertIn(b"notifications/progress", first_event)
        self.assertIn(b"id: 42\n", second_event)
        self.assertIn(WAITING_NEUTRALIZED.encode(), second_event)
        self.assertNotIn(MCP_APPROVAL_WAITING.encode(), second_event)
        self.assertFalse(StreamingHTTP.pulled_past_result)
        stream_it.close()
        self.assertEqual((self.log.rows[-1]["outcome"], self.log.rows[-1]["failure"]),
                         ("unknown", "reader-stopped"))
        cr_frame = b"id: 43\revent: message\rdata: " + spoofed_json + b"\r\r"

        class CRStreamingHTTP(FakeHTTP):
            pulled_past_result = False

            def getresponse(self):
                class Response:
                    status = 200
                    parts = [
                        b'event: notification\rdata: {"jsonrpc":"2.0","method":"notifications/progress","params":{"progress":1}}\r\r',
                        cr_frame,
                        None,
                    ]

                    def getheaders(self):
                        return [("Content-Type", "text/event-stream"), ("Mcp-Session-Id", "s1")]

                    def read(self, size):
                        part = self.parts.pop(0)
                        if part is None:
                            CRStreamingHTTP.pulled_past_result = True
                            return b""
                        return part
                return Response()

        cr_response = self.proxy(None, mcp=MCPRoutes(FakeEndpoints(), connect=CRStreamingHTTP)).handle(
            ProxyRequest("POST", "/mcp/tracker", (), rpc("tools/call", name="list_issues", arguments={})))
        cr_it = iter(cr_response.chunks)
        cr_first = next(cr_it)
        cr_second = next(cr_it)
        self.assertIn(b"notifications/progress", cr_first)
        self.assertIn(b"id: 43\r", cr_second)
        self.assertIn(WAITING_NEUTRALIZED.encode(), cr_second)
        self.assertNotIn(MCP_APPROVAL_WAITING.encode(), cr_second)
        self.assertFalse(CRStreamingHTTP.pulled_past_result)
        cr_it.close()
        FakeHTTP.reply, FakeHTTP.kind = b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}', "application/json"
        # A refusal names the check that refused, in the host's text, and a closed code for the member.
        with self.assertRaises(ProviderDenied) as denied:
            call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch), "other", "list_issues", {})
        self.assertRegex(str(denied.exception), r"^Connector route refused the MCP session \(route: .+\)\.$")
        self.assertEqual(denied.exception.diagnostic["code"], "connector-call-refused")
        # Host-path refusals set self.refusal/self.detail so call_tool reports specific causes.
        with self.assertRaises(ProviderDenied) as denied:
            call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch, credentials={}),
                      "tracker", "list_issues", {})
        self.assertEqual((str(denied.exception), denied.exception.diagnostic["code"]),
                         ("Connector route refused the MCP session (grant-unavailable).", "connector-call-refused"))
        FakeHTTP.statuses = [401]
        with self.assertRaises(ProviderDenied) as denied:
            call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch), "tracker", "list_issues", {})
        self.assertEqual((str(denied.exception), denied.exception.diagnostic["code"]),
                         ("Connector route refused the MCP session (credential-expired).", "connector-call-refused"))

        class DenySend:
            def header(self, token):
                raise ProviderDenied("Route authority changed.")
        with self.assertRaises(ProviderDenied) as denied:
            call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch,
                                 credentials={"mcp": DenySend()}), "tracker", "list_issues", {})
        self.assertEqual((str(denied.exception), denied.exception.diagnostic["code"]),
                         ("Connector route refused the MCP session (Route authority changed.).", "connector-call-refused"))
        self.assertEqual((self.log.rows[-1]["outcome"], self.log.rows[-1]["failure"]), ("denied", "provider-denied"))

        class ConnFail:
            def header(self, token):
                raise TransportFailed("connection")
        with self.assertRaises(ProviderDenied) as denied:
            call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch,
                                 credentials={"mcp": ConnFail()}), "tracker", "list_issues", {})
        self.assertEqual((str(denied.exception), denied.exception.diagnostic["code"]),
                         ("MCP route answered the session with HTTP 502: connection", "connector-server-error"))

        # Approved write ProviderDenied finishes write outcome and returns closed 403 on host path.
        denied_body = rpc("tools/call", name="create_issue", arguments={"title": "Denied in send"})
        self.body(self.proxy(None, mcp=routes, mcp_writes=writes).handle(ProxyRequest("POST", "/mcp/tracker", (), denied_body)))
        (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                   if item["payload"]["arguments"] == {"title": "Denied in send"}]
        approvals.decide(self.owner, card["nonce"], card["revision"], True)
        denied_write = self.proxy(None, mcp=routes, mcp_writes=writes, credentials={"mcp": DenySend()}).handle(
            ProxyRequest("POST", "/mcp/tracker", (), denied_body))
        self.assertEqual((denied_write.status, self.body(denied_write)), (403, b'{"error": "connector-route-unavailable"}'))
        (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                   if item["payload"]["arguments"] == {"title": "Denied in send"}]
        self.assertEqual(card["effect_outcome"], {"outcome": "failed"})

        class DenyReply(FakeHTTP):
            def getresponse(self):
                raise ProviderDenied("Reply check denied.")

        denied_reply_body = rpc("tools/call", name="create_issue", arguments={"title": "Denied after send"})
        self.body(self.proxy(None, mcp=routes, mcp_writes=writes).handle(
            ProxyRequest("POST", "/mcp/tracker", (), denied_reply_body)))
        (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                   if item["payload"]["arguments"] == {"title": "Denied after send"}]
        approvals.decide(self.owner, card["nonce"], card["revision"], True)
        denied_after = self.proxy(None, mcp=MCPRoutes(FakeEndpoints(), connect=DenyReply), mcp_writes=writes).handle(
            ProxyRequest("POST", "/mcp/tracker", (), denied_reply_body))
        self.assertEqual((denied_after.status, self.body(denied_after)), (403, b'{"error": "connector-route-unavailable"}'))
        (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                   if item["payload"]["arguments"] == {"title": "Denied after send"}]
        self.assertEqual(card["effect_outcome"], {"outcome": "unknown"})

        # JSON-RPC error on reply.status == 200 formats bounded error via rpc_refusal().
        saved_reply = FakeHTTP.reply
        FakeHTTP.reply = json.dumps({"jsonrpc": "2.0", "id": 2, "error": {
            "code": -32602, "message": "Invalid params: project_id is required"}}).encode()
        try:
            errored = call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch),
                                "tracker", "list_issues", {})[0]
            self.assertEqual(json.loads(errored),
                             {"error": "The MCP server refused this call: Invalid params: project_id is required"})
            FakeHTTP.reply = json.dumps({"jsonrpc": "2.0", "id": 2, "error": {
                "code": -32000, "message": "Session not found"}}).encode()
            session_err = call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch),
                                    "tracker", "list_issues", {})[0]
            self.assertEqual(json.loads(session_err), {"error": "The MCP server refused this call."})
        finally:
            FakeHTTP.reply = saved_reply

        # Guest proxy path: closed proxy refusals and upstream 403 on tools/call become
        # safe host-authored JSON-RPC isError tool results, while non-tools/call keeps HTTP status.
        from .connector_proxy_mcp import HostRoute
        class GuestRoute(HostRoute):
            @staticmethod
            def admits(runtime, from_host):
                return True
        guest_routes = MCPRoutes(FakeEndpoints(), connect=FakeHTTP)
        guest_routes.transports = {"direct_host": GuestRoute}
        guest_tool = rpc("tools/call", name="list_issues", arguments={})
        guest_list = rpc("tools/list")
        for creds, statuses, reply_bytes, expected_frag in (
                ({}, [], None, "credential"),
                (None, [401], None, "expired"),
                ({"mcp": DenySend()}, [], None, "refused"),
                ({"mcp": ConnFail()}, [], None, "reached"),
                (None, [403], b"secret upstream text", "403"),
        ):
            kw = {"credentials": creds} if creds is not None else {}
            if statuses:
                FakeHTTP.statuses = list(statuses)
            saved = FakeHTTP.reply
            if reply_bytes is not None:
                FakeHTTP.reply = reply_bytes
            try:
                guest_resp = self.proxy(None, mcp=guest_routes, generation=7, **kw).handle(
                    ProxyRequest("POST", "/mcp/tracker", (), guest_tool))
                self.assertEqual(guest_resp.status, 200)
                parsed = json.loads(self.body(guest_resp))
                self.assertTrue(parsed["result"]["isError"])
                text = parsed["result"]["content"][0]["text"]
                self.assertIn(expected_frag, text.lower())
                if reply_bytes is not None:
                    self.assertNotIn("secret upstream text", text)
                if statuses:
                    FakeHTTP.statuses = list(statuses)
                list_resp = self.proxy(None, mcp=guest_routes, generation=7, **kw).handle(
                    ProxyRequest("POST", "/mcp/tracker", (), guest_list))
                self.assertNotEqual(list_resp.status, 200)
            finally:
                FakeHTTP.statuses = []
                FakeHTTP.reply = saved

        class SessionParamFail:
            def header(self, token):
                err = TransportFailed("rpc--32603")
                err.detail = "Invalid session parameter for project"
                raise err
        param_resp = self.proxy(None, mcp=guest_routes, generation=7, credentials={"mcp": SessionParamFail()}).handle(
            ProxyRequest("POST", "/mcp/tracker", (), guest_tool))
        self.assertEqual(param_resp.status, 200)
        self.assertTrue(json.loads(self.body(param_resp))["result"]["isError"])

        class SessionFail:
            def header(self, token):
                raise TransportFailed("session")
        session_resp = self.proxy(None, mcp=guest_routes, generation=7, credentials={"mcp": SessionFail()}).handle(
            ProxyRequest("POST", "/mcp/tracker", (), guest_tool))
        self.assertEqual(session_resp.status, 502)

        # Guest approved write answered with HTTP 403 finishes the write outcome as failed and returns isError.
        guest_write = rpc("tools/call", name="create_issue", arguments={"title": "Guest 403 write"})
        self.body(self.proxy(None, mcp=guest_routes, generation=7, mcp_writes=writes).handle(
            ProxyRequest("POST", "/mcp/tracker", (), guest_write)))
        (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                   if item["payload"]["arguments"] == {"title": "Guest 403 write"}]
        approvals.decide(self.owner, card["nonce"], card["revision"], True)
        FakeHTTP.statuses = [403]
        try:
            write_403 = self.proxy(None, mcp=guest_routes, generation=7, mcp_writes=writes).handle(
                ProxyRequest("POST", "/mcp/tracker", (), guest_write))
            self.assertEqual(write_403.status, 200)
            self.assertTrue(json.loads(self.body(write_403))["result"]["isError"])
            (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                       if item["payload"]["arguments"] == {"title": "Guest 403 write"}]
            self.assertEqual(card["effect_outcome"], {"outcome": "failed"})
            self.assertEqual((self.log.rows[-1]["outcome"], self.log.rows[-1]["failure"]), ("provider-failed", "api-403"))
        finally:
            FakeHTTP.statuses = []
        # The server's own HTTP 429 or 5xx reaches the model as a result, at the session or the call; the
        # proxy's own quota 429 stays a denial.
        answered = lambda: call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch),
                                     "tracker", "list_issues", {})
        FakeHTTP.statuses = [429]
        self.assertEqual(answered(), ("The tracker MCP server answered HTTP 429 (too many requests). Nothing was done. "
                                      "Wait a minute and try once more, or tell the member.", False, (None, None)))
        FakeHTTP.statuses = [200, 200, 429]
        self.assertIn("HTTP 429 (too many requests). Nothing was done.", answered()[0])
        FakeHTTP.statuses = [503]
        self.assertIn("answered HTTP 503. Nothing was done.", answered()[0])
        self.quota.full = True
        try:
            with self.assertRaises(ProviderDenied) as denied:
                answered()
        finally:
            self.quota.full = False
        self.assertEqual((str(denied.exception), denied.exception.diagnostic["code"]),
                         ("Connector route refused the MCP session (quota).", "connector-call-refused"))
        # A host write whose store has no run context (as in the open edition, which has no provider
        # writes to lend one) is refused by the route, and the host text names that check, not the server.
        with self.assertRaises(ProviderDenied) as denied:
            call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch,
                                 mcp_writes=MCPRouteWrites(approvals)), "tracker", "create_issue", {"title": "Host"})
        self.assertEqual(str(denied.exception),
                         "MCP route answered the call with HTTP 403: MCP route write run context unavailable.")
        self.assertEqual(denied.exception.diagnostic["code"], "connector-server-error")
        # The open edition's proxy (provider mcp, no other provider writes) binds the MCP approvals' own run
        # context, so a host write reaches the member's card and waits; it is sent only after the approval.
        from types import SimpleNamespace
        from .connector_host import _mcp_approvals
        from .connector_proxy_mcp import write_request
        from .connector_proxy_service import node_run_context, proxy_factory
        from .node_authority import NodeAuthorityBinding
        open_config = {"provider": "mcp", "proxy": {"socket": "/unused", "gateway_uid": 0, "workers": 1}}
        bound = []
        context = lambda owner, run: bound.append((owner, run)) or {"invocation": invocation}
        hosted = lambda run_context, writes=None: proxy_factory(
            open_config, ledger=None, call_log=None, transport=None, writes=writes,
            custody=lambda request: base64.b64encode(TOKEN).decode(),
            authority=lambda owner, generation, provider, grant_class, scope, **choice: {
                "dispatch": self.dispatch, "grant": None if grant_class is None else dict(self.grant)},
            mcp=(routes, self.quota, self.log, approvals, None, run_context))(self.owner, 0, dispatch=self.dispatch)
        calls = lambda title: [item for item in FakeHTTP.sent if b'"tools/call"' in (item[3] or b"")
                               and json.loads(item[3])["params"]["arguments"] == {"title": title}]
        _, waiting, opened = call_tool(hosted(context), "tracker", "create_issue", {"title": "Open"})
        self.assertTrue(waiting)
        self.assertEqual(bound, [(self.owner, self.dispatch)])
        (card,) = [item for item in approvals.listing(self.owner)["proposals"]
                   if item["payload"]["arguments"] == {"title": "Open"}]
        self.assertEqual((card["state"], card["conversation"], calls("Open")), ("waiting", invocation["conversation"], []))
        # The worker says that no member watches the turn; nothing in a guest's own request can say it.
        call_tool(hosted(context), "tracker", "create_issue", {"title": "Unwatched"}, unattended=True)
        self.body(hosted(context).handle(ProxyRequest("POST", "/mcp/tracker", (("x-dezk-unattended", "true"),), rpc(
            "tools/call", name="create_issue", arguments={"title": "Guest says so"}, unattended=True))))
        marks = {}
        for item in approvals.listing(self.owner)["proposals"]:
            stored = approvals.row_by_nonce(item["nonce"])
            marks[item["payload"]["arguments"]["title"]] = json.loads(stored["invocation"]).get("unattended")
        self.assertEqual([marks[title] for title in ("Open", "Unwatched", "Guest says so")], [None, True, None])
        approvals.decide(self.owner, card["nonce"], card["revision"], True)
        self.assertFalse(call_tool(hosted(context), "tracker", "create_issue", {"title": "Open"}, opened)[1])
        self.assertEqual(len(calls("Open")), 1)
        # The end of the turn withdraws the exact call that waits. Its repeat, even a late one, sends nothing.
        self.assertTrue(approvals.withdraw(self.owner, self.dispatch, write_request(
            self.dispatch, "tracker", "create_issue", {"title": "Unwatched"})))
        late, waiting, _ = call_tool(hosted(context), "tracker", "create_issue", {"title": "Unwatched"})
        self.assertEqual((waiting, "nothing was sent" in late, calls("Unwatched")), (False, True, []))
        # A run of another owner, by the node dispatch, refuses before any card; so does a second run context.
        foreign = SimpleNamespace(check=lambda run: {"owner": {**self.owner, "subject": str(uuid4())}},
                                  path="/unused", server_uid=0,
                                  binding=NodeAuthorityBinding(str(uuid4()), self.owner["tenant"], str(uuid4())))
        with patch("workspaces.node_bot_runtime.configured_dispatch_client", return_value=foreign):
            mismatched = node_run_context({"dispatch": {}, "node": {}}, "MCP write run owner mismatch.")
        with self.assertRaises(ProviderDenied) as denied:
            call_tool(hosted(mismatched), "tracker", "create_issue", {"title": "Foreign"})
        self.assertEqual(str(denied.exception),
                         "MCP route answered the call with HTTP 403: MCP write run owner mismatch.")
        self.assertFalse([item for item in approvals.listing(self.owner)["proposals"]
                          if item["payload"]["arguments"] == {"title": "Foreign"}] or calls("Foreign"))
        with self.assertRaisesRegex(ProviderDenied, "Conflicting MCP route write run context"):
            hosted(context, writes=SimpleNamespace(run_context=context))
        with self.assertRaisesRegex(ProviderDenied, "Invalid MCP write approval configuration"):
            _mcp_approvals({"root": "/unused", "dispatch": {}})
        with self.assertRaises(ProviderDenied):
            self.proxy(None, mcp=routes, generation=7, dispatch=self.dispatch)
        with self.assertRaises(ProviderDenied):
            self.proxy(None, mcp=routes, generation=0)
        import re
        self.edition_checks("read-operations")
        # A long list keeps every item, and the model reads the tool's own text.
        issues = [{'iid': number, 'title': f'Issue {number}', 'description': 'Body. ' * 400, 'milestone': None,
                   'assignees': []} for number in range(13)]
        empty, FakeHTTP.reply = FakeHTTP.reply, json.dumps({'jsonrpc': '2.0', 'id': 2, 'result': {
            'content': [{'type': 'text', 'text': json.dumps(issues)}]}}).encode()
        read = call_tool(self.proxy(None, mcp=routes, generation=0, dispatch=self.dispatch), 'tracker', 'list_issues', {})[0]
        FakeHTTP.reply = empty
        self.assertEqual(sorted({int(number) for number in re.findall(r'iid\\?"?: ?(\d+)', read)}), list(range(13)))
        # A worker of the proxy runs the call, with its own resources, and a refusal stays a refusal.
        calls = HostCalls()
        with self.assertRaises(ProviderDenied) as denied:
            calls.run(self.owner, self.dispatch, "tracker", "list_issues", {})
        self.assertEqual(denied.exception.diagnostic["code"], "service-unavailable")
        calls.accepted = queue.Queue()

        def serve_one():
            calls.accepted.get()(lambda owner, generation, dispatch: self.proxy(
                None, mcp=routes, generation=generation, dispatch=dispatch))
        threading.Thread(target=serve_one).start()
        self.assertIn("content", calls.run(self.owner, self.dispatch, "tracker", "list_issues", {})[0])
        # An install journal said "Host MCP call refused." for every cause. The refusal keeps its reason
        # and code across the worker, and an error that is not a refusal gives its class and raise site.
        from .denials import from_exception
        threading.Thread(target=serve_one).start()
        with self.assertRaises(ProviderDenied) as denied:
            calls.run(self.owner, self.dispatch, "other", "list_issues", {})
        self.assertRegex(str(denied.exception), r"^Host MCP call refused: Connector route refused the MCP session \(route: ")
        self.assertEqual(from_exception(denied.exception)["code"], "connector-call-refused")
        FakeHTTP.reply = b"not json"
        threading.Thread(target=serve_one).start()
        with self.assertRaises(ProviderDenied) as denied:
            calls.run(self.owner, self.dispatch, "tracker", "list_issues", {})
        self.assertEqual((str(denied.exception), from_exception(denied.exception)["code"]),
                         ("Host MCP call refused: Invalid MCP reply.", "connector-server-error"))
        threading.Thread(target=lambda: calls.accepted.get()(lambda *_args, **_kwargs: 1 / 0)).start()
        with self.assertRaises(ProviderDenied) as denied:
            calls.run(self.owner, self.dispatch, "tracker", "list_issues", {})
        self.assertRegex(str(denied.exception), r"^Host MCP call failed: ZeroDivisionError at .*job:\d+")
        self.assertEqual(from_exception(denied.exception)["code"], "operation-denied")
        FakeHTTP.reply = b'{"jsonrpc":"2.0","id":1,"result":{"content":[]}}'
        # A refused read is a failed read: it gives no citation.
        FakeHTTP.reply, FakeHTTP.kind = refused, "application/json"
        self.body(self.proxy(None, mcp=routes).handle(ProxyRequest(
            "POST", "/mcp/tracker", (), rpc("tools/call", name="list_issues", arguments={}))))
        self.assertEqual((self.log.rows[-1]["outcome"], self.log.rows[-1]["citation"]), ("provider-failed", None))
        FakeHTTP.reply, FakeHTTP.kind = b'{"result":{}}', "application/json"
        self.edition_checks("runtime-writes", approvals=approvals, writes=writes)
        self.edition_checks("route-addresses")
        self.edition_checks("further-writes")

    def test_refusals_are_closed_and_failures_are_logged_without_provider_text(self):
        refused = self.refused_requests()
        upstream = FakeUpstream([])
        bodies = set()
        for request in refused:
            with self.subTest(request=request):
                response = self.proxy(upstream).handle(request)
                bodies.add((response.status, self.body(response)))
        # MCP: a write tool (staged in slice 4), a tool not offered, a batch, another method, an
        # unknown label, a team credential and a route of another kind are all the same closed refusal.
        for request, endpoints in (
                (rpc("tools/call", name="create_issue"), FakeEndpoints()),
                (rpc("tools/call", name="delete_project"), FakeEndpoints()),
                (b"[" + rpc("tools/list") + b"]", FakeEndpoints()),
                (rpc("resources/read", uri="file:///etc/passwd"), FakeEndpoints()),
                (rpc("tools/list"), FakeEndpoints(credential_mode="team")),
                (rpc("tools/list"), FakeEndpoints(route="member_vpn")),
                (b"not json", FakeEndpoints())):
            with self.subTest(mcp=request[:40]):
                response = self.proxy(upstream, mcp=MCPRoutes(endpoints, connect=FakeHTTP)).handle(
                    ProxyRequest("POST", "/mcp/tracker", (), request))
                bodies.add((response.status, self.body(response)))
        for target, mcp in (("/mcp/other", MCPRoutes(FakeEndpoints(), connect=FakeHTTP)), ("/mcp/tracker", None)):
            response = self.proxy(upstream, mcp=mcp).handle(ProxyRequest("POST", target, (), rpc("tools/list")))
            bodies.add((response.status, self.body(response)))
        self.allowed, self.read_only = False, {}
        response = self.proxy(upstream).handle(ProxyRequest("GET", self.READ_TARGET, ()))
        bodies.add((response.status, self.body(response)))
        self.allowed = True
        self.edition_checks("write-refusals", upstream=upstream, bodies=bodies)
        self.assertEqual(bodies, {(403, b'{"error": "connector-route-unavailable"}')})
        self.assertEqual((upstream.requests, self.custody_requests, self.log.rows), ([], [], []))
        self.allowed = True
        self.edition_checks("relay", upstream=upstream)

    def refused_requests(self):
        """Malformed requests and the addresses of a provider that this edition does not offer."""
        return (
            ProxyRequest("POST", "/example/mail/v1/users/me/messages/send", (), b"{}"),
            ProxyRequest("GET", "/example/mail/v1/users/me/messages", (), b"x"),
            ProxyRequest("GET", "/example/mail/v1/users/me/messages", (("Accept", "a\r\nX-Evil: 1"),)),
            ProxyRequest("GET", "/example/mail/v1/users/me/messages", (("Accept", "a"),) * 65),
            ProxyRequest("GET", "/example-docs/v1/documents/d1", ()),
            ProxyRequest("GET", "/example/../mcp/tracker", ()),
            "not a request")


@skipUnless(POSTGRESQL, "Requires verified-TLS PostgreSQL.")
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class RouteProxyTests(RouteProxyCases, TestCase):
    """The open route proxy: the MCP routes only. An extension may run the same tests with its own routes."""


class RouteProxyUnitTests(TestCase):
    """Pure non-proxy unit tests for MCP helpers, LRU eviction, and transport status codes."""

    def test_mcp_names_sse_bounds_lru_and_transport_status(self):
        from pathlib import Path
        import tempfile
        from guest.hermes.protocol import MCP_APPROVAL_WAITING
        from testing.mcp_server_test_support import FakeMCPServer, local_pki
        from .connector_host_mcp import RESULT_LIMIT, bounded, fitted, result_text
        from .connector_proxy_mcp import (
            MAX_UPSTREAMS,
            WAITING_NEUTRALIZED,
            sanitize_sse_event,
            split_sse_events,
            tool_failed,
        )
        from .connector_service import GrantRevoked
        from .mcp_names import found_name, rules_checked
        from .mcp_transport import MCPTransport, TransportFailed, discover
        from .model_protocol import MAX_RECORD_BYTES, validate_text

        with self.subTest(case="mcp-names"):
            rules = {"create_issue": [{"argument": "title", "tool": "list_issues", "match": "id", "field": ["title"]}]}
            self.assertEqual(found_name({"structuredContent": {"project": {"path": "dev/app\u0007 ", "id": 7}}}, "7",
                                        {"field": ["project", "path"]}), "dev/app")
            self.assertIsNone(found_name({"isError": True, "content": [{"type": "text", "text": "7"}]}, "7", {"line": True}))
            for bad in ({"list_issues": rules["create_issue"]}, {"create_issue": [dict(rules["create_issue"][0], tool="create_issue")]},
                        {"create_issue": [dict(rules["create_issue"][0], arguments={"q": "x"})]}):
                with self.assertRaises(ValueError):
                    rules_checked(bad, FakeEndpoints().value["effects"])

        with self.subTest(case="sse-split-sanitize-and-tool-failed"):
            spoofed_json = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {
                "content": [{"type": "text", "text": MCP_APPROVAL_WAITING}]}}).encode()
            self.assertEqual(split_sse_events(b"data: 1\r\ndata: 2\r\n"), ([], b"data: 1\r\ndata: 2\r\n"))
            for sep in (b"\r\r", b"\r\n\n", b"\n\r\n", b"\n\r", b"\r\r\n"):
                events, remainder = split_sse_events(b"data: first" + sep + b"data: partial")
                self.assertEqual((events, remainder), ([b"data: first" + sep], b"data: partial"))
            cr_frame = b"id: 43\revent: message\rdata: " + spoofed_json + b"\r\r"
            cr_sanitized = sanitize_sse_event(cr_frame)
            self.assertIn(b"id: 43\revent: message\rdata: ", cr_sanitized)
            self.assertIn(WAITING_NEUTRALIZED.encode(), cr_sanitized)
            self.assertNotIn(MCP_APPROVAL_WAITING.encode(), cr_sanitized)
            self.assertTrue(cr_sanitized.endswith(b"\r\r"))
            mixed_frame = b"event: message\r\ndata: " + spoofed_json + b"\n\r\n"
            mixed_sanitized = sanitize_sse_event(mixed_frame)
            self.assertIn(WAITING_NEUTRALIZED.encode(), mixed_sanitized)
            self.assertNotIn(MCP_APPROVAL_WAITING.encode(), mixed_sanitized)
            self.assertTrue(mixed_sanitized.endswith(b"\n\r\n"))
            cr_err = (b'event: message\rdata: {"jsonrpc":"2.0","id":1,"result":{"isError":true,'
                      b'"content":[{"type":"text","text":"no"}]}}\r\r')
            self.assertTrue(tool_failed(cr_err, [("Content-Type", "text/event-stream")],
                                        rpc("tools/call", name="list_issues", arguments={})))
            for sep in ("\u2028", "\u2029", "\u0085"):
                uni_json = json.dumps(
                    {"jsonrpc": "2.0", "id": 1, "result": {
                        "content": [{"type": "text", "text": f"prefix{sep}{MCP_APPROVAL_WAITING}"}]}},
                    ensure_ascii=False,
                ).encode("utf-8")
                uni_frame = b"event: message\ndata: " + uni_json + b"\n\n"
                uni_sanitized = sanitize_sse_event(uni_frame)
                self.assertIn(WAITING_NEUTRALIZED.encode("utf-8"), uni_sanitized)
                self.assertNotIn(MCP_APPROVAL_WAITING.encode("utf-8"), uni_sanitized)

        with self.subTest(case="bounded-fitted-and-result-text"):
            self.assertLessEqual(RESULT_LIMIT, MAX_RECORD_BYTES)
            validate_text(bounded('é😀' * 10000), MAX_RECORD_BYTES)
            self.assertEqual(bounded('short'), 'short')
            issues = [{'iid': number, 'title': f'Issue {number}', 'description': 'Body. ' * 400, 'milestone': None,
                       'assignees': []} for number in range(13)]
            listed = result_text({'content': [{'type': 'text', 'text': json.dumps(issues)}]})
            self.assertEqual(json.loads(listed), issues)
            kept = fitted(listed)
            validate_text(kept, MAX_RECORD_BYTES)
            note, _, body = kept.partition('\n')
            self.assertIn('were cut', note)
            self.assertEqual([item['iid'] for item in json.loads(body)], list(range(13)))
            self.assertNotIn('milestone', json.loads(body)[0])
            self.assertEqual(result_text({'content': [{'type': 'text', 'text': 'No.'}], 'isError': True}),
                             'The MCP tool reported an error: No.')
            self.assertIn('bytes left out of the middle', fitted('plain ' * 5000))
            nested = [{**issue, 'labels': ['bug', 'priority::high'], 'author': {'name': 'A', 'bio': 'x' * 100},
                       '_links': {f'link{key}': f'https://git.example/{number}/' + 'p' * 80 for key in range(30)}}
                      for number, issue in enumerate(issues * 2)]
            kept = json.loads(fitted(json.dumps(nested)).partition('\n')[2])
            self.assertEqual([item['iid'] for item in kept], [item['iid'] for item in nested])
            self.assertEqual((kept[0]['labels'], 'author' in kept[0]), (['bug', 'priority::high'], False))
            note, _, body = fitted(json.dumps({'total': 300, 'items': nested * 15})).partition('\n')
            shown = json.loads(body)['items']
            self.assertIn(f'the first {len(shown)} of its 390 items', note)
            self.assertEqual(shown, (kept * 15)[:len(shown)])
            long = bounded("a" * 20000 + "b" * 20000)
            self.assertTrue(long.startswith("a") and long.endswith("b") and "left out" in long and len(long) <= 16384)

        with self.subTest(case="mcp-routes-upstream-lru-eviction"):
            evict_routes = MCPRoutes(FakeEndpoints(), connect=FakeHTTP)
            closed_keys = []
            class DummyUpstream:
                def __init__(self, key):
                    self.key = key
                def close(self):
                    closed_keys.append(self.key)
            for idx in range(MAX_UPSTREAMS):
                evict_routes.upstreams[("t", "l", idx)] = DummyUpstream(idx)
            with tempfile.TemporaryDirectory() as ca_dir:
                cert, _key = local_pki(Path(ca_dir))
                evict_routes._upstream("t", "new", {"revision": 99, "transport": {
                    "api_base": "https://mcp.example", "ca": str(cert), "timeout": 5,
                    "addresses": [], "path": "/v1/mcp"}})
            self.assertEqual(closed_keys, [0])
            self.assertEqual(len(evict_routes.upstreams), MAX_UPSTREAMS)
            self.assertNotIn(("t", "l", 0), evict_routes.upstreams)
            self.assertIn(("t", "l", 1), evict_routes.upstreams)

        with self.subTest(case="mcp-transport-tls-401-403"):
            with tempfile.TemporaryDirectory() as mcp_dir:
                cert, key = local_pki(Path(mcp_dir))
                fake_mcp = FakeMCPServer(cert, key)
                try:
                    cfg = {"api_base": fake_mcp.base, "ca": str(cert), "timeout": 5, "allow_private": True,
                           "path": "/mcp", "protocol_revision": "2025-11-25"}
                    class ForbiddenHandler(fake_mcp.server.RequestHandlerClass):
                        def do_POST(handler):
                            length = int(handler.headers.get("Content-Length", "0"))
                            handler.rfile.read(length)
                            handler._send(403, {"error": "forbidden"})
                    original_handler = fake_mcp.server.RequestHandlerClass
                    fake_mcp.server.RequestHandlerClass = ForbiddenHandler
                    try:
                        with self.assertRaises(TransportFailed) as caught:
                            discover({**cfg, "protocol_revision": None}, "some-token")
                        self.assertEqual(str(caught.exception), "403")
                        with self.assertRaises(TransportFailed) as caught:
                            MCPTransport(cfg).initialize("some-token")
                        self.assertEqual(str(caught.exception), "403")
                    finally:
                        fake_mcp.server.RequestHandlerClass = original_handler
                    fake_mcp.reset()
                    fake_mcp.state.require_token = True
                    with self.assertRaises(GrantRevoked):
                        MCPTransport(cfg).initialize("wrong-token")
                    with self.assertRaises(TransportFailed) as caught:
                        MCPTransport(cfg).initialize("wrong-token", allow_auth_retry=True)
                    self.assertEqual(str(caught.exception), "401")
                finally:
                    fake_mcp.close()
