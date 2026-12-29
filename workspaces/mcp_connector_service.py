"""The connector service for remote MCP servers under ADR 0051 and ADR 0077.

Since ADR 0230 slice 5e-4 (2026-10-31) the guest's own MCP client
reaches each registered server through the host route proxy
(`connector_proxy_mcp`), which admits and logs every call, stages each write for
approval, and gives a write's outcome to the audit sink.
Since ADR 0263 a host-loop turn sends `mcp.call` here, and this service
passes it to the route proxy workers (`host_calls`). This service also keeps
the provider's other duties:

- the call log reader for the web adapter (`calls`);
- the member's MCP write approval cards (`mcp.write.list`, `mcp.write.decide`) and
  remembered approvals (`mcp.write.forget`)
  of the ADR 0127 amendment, which the route proxy's MCP writes use;
- the reconnect and write approval alerts for the notifier (`alerts.since`, `alerts.changes`);
- the run's route proxy MCP calls for the broker's answer check (`proxy.calls`);
- the endpoint resolver, which the diagnostics of a route transport read.

This module is an application guard. It grants no provider authority and
opens no connection to a remote MCP server; the route proxy workers do.
"""
import hashlib
import json
from types import MappingProxyType

from .connector_call_log import ConnectorCallLog
from .connector_service import QuotaLedger, _owner, _uuid
from .edition import EditionRefused
from .errors import ProviderDenied
from .service_rpc import caller_denied
from .mcp_write_approval import MCPWriteApprovals, audit_input

PROVIDER = "mcp"
# The most open alerts that one read of the notifier asks about.
OPEN_ALERT_LIMIT = 200


class MCPConnectorService:
    """The remote MCP provider's readers and approval cards behind the broker.

    `endpoints` is an `MCPEndpoints` (or a fake with `registration`,
    `offered_by` and `resolution`), which the diagnostics of a route transport
    read; `quota` is the provider's ledger, which the host process owns and closes; `call_log` holds the rows
    the route proxy and this service record.
    """

    host_calls = None  # ADR 0263: the route proxy workers, once the connector table links them.
    # The further actions of the connector kind, by wire action. Each call takes the service, the request and the
    # caller uid, and checks its own caller. The core kind adds none.
    actions = MappingProxyType({})

    def __init__(self, *, endpoints, quota, call_log=None, export_uid=None, allowed_uid=0, alerts_uid=None,
                 approvals=None, audit_sink=None):
        if not all(callable(getattr(endpoints, method, None)) for method in ("registration", "offered_by")):
            raise ProviderDenied("Invalid connector endpoint resolver.")
        if not isinstance(quota, QuotaLedger):
            raise ProviderDenied("Connector quota ledger required.")
        quota.usable(PROVIDER)
        if call_log is not None and not isinstance(call_log, ConnectorCallLog):
            raise ProviderDenied("Invalid connector call log.")
        if export_uid is not None and (type(export_uid) is not int or type(export_uid) is bool
                                       or export_uid < 0 or export_uid == allowed_uid):
            raise ProviderDenied("Invalid connector call log export identity.")
        self.provider = PROVIDER
        self.endpoints, self.quota = endpoints, quota
        self.call_log, self.export_uid, self.allowed_uid = call_log, export_uid, allowed_uid
        # ADR 0097: the alert notifier's uid reads expired credentials by cursor, and nothing else.
        if alerts_uid is not None and (type(alerts_uid) is not int or type(alerts_uid) is bool or alerts_uid < 0
                                       or alerts_uid in (allowed_uid, export_uid)):
            raise ProviderDenied("Invalid connector alert reader identity.")
        self.alerts_uid = alerts_uid
        # The amendment of ADR 0127: the proposal store the route proxy's MCP
        # writes use; a declined proposal's refused outcome goes to the audit sink when one is configured.
        if approvals is not None and not isinstance(approvals, MCPWriteApprovals):
            raise ProviderDenied("Invalid MCP write approval store.")
        if audit_sink is not None and not all(callable(getattr(audit_sink, name, None))
                                                  for name in ("reserve", "outcome")):
            raise ProviderDenied("Invalid MCP write audit sink.")
        self.approvals, self.audit_sink = approvals, audit_sink

    def handle(self, req, uid):
        if isinstance(req, dict) and req.get("action") in ("alerts.since", "alerts.changes"):
            if getattr(self, "alerts_uid", None) is None or uid != self.alerts_uid:
                raise caller_denied("Connector alert reader denied.", getattr(self, "alerts_uid", None))
            if req["action"] == "alerts.changes":
                from .alert_changes import alert_changes
                return alert_changes(True, req)
            writes = req.get("source") == "write-approvals"
            if (set(req) != {"action", "tenant", "source", "after", *(("open",) if writes else ())}
                    or not writes and req["source"] != "reconnects"
                    or not (req["after"] is None or (type(req["after"]) is int and req["after"] >= 0))
                    or writes and not (type(req["open"]) is list and len(req["open"]) <= OPEN_ALERT_LIMIT
                                       and all(type(row) is int and row > 0 for row in req["open"]))
                    or (self.approvals if writes else self.call_log) is None):
                raise ProviderDenied("Invalid connector alert read.")
            if writes:
                return self.approvals.alert_rows(_uuid(req["tenant"], "tenant"), req["after"], req["open"])
            return self.call_log.alert_rows(_uuid(req["tenant"], "tenant"), req["after"], PROVIDER)
        if isinstance(req, dict) and req.get("action") == "calls":
            if self.export_uid is None or uid != self.export_uid:
                raise caller_denied("Connector call log reader denied.", self.export_uid)
            return self._calls(req)
        if isinstance(req, dict) and type(req.get("action")) is str and req["action"] in self.actions:
            # docs/editions.md: a web adapter action that the connector kind adds; the call checks its own caller.
            return self.actions[req["action"]](self, req, uid)
        if isinstance(req, dict) and req.get("action") in ("mcp.write.list", "mcp.write.decide", "mcp.write.forget"):
            # The web adapter, as the member it authenticated; the same
            # identity that reads the call log, and no other.
            if self.export_uid is None or uid != self.export_uid:
                raise caller_denied("MCP write approval caller denied.", self.export_uid)
            return self._approval(req)
        if uid != self.allowed_uid:
            raise caller_denied("Connector caller denied.", self.allowed_uid)
        if isinstance(req, dict) and req.get("action") == "mcp.call" and self.host_calls is not None:
            # ADR 0263: one call of a host-loop turn. The owner and dispatch are the worker's grant.
            # `opened` is the session of the same call while its write waits for the member.
            # `unattended` marks a turn that no member started, for the alert of a write that waits.
            if (set(req) - {"opened", "unattended"} != {"action", "owner", "dispatch", "label", "tool", "arguments"}
                    or not isinstance(req["label"], str) or not isinstance(req["tool"], str)
                    or not isinstance(req["arguments"], dict)
                    or req.get("unattended", True) is not True
                    or "opened" in req and not (isinstance(req["opened"], list) and len(req["opened"]) == 2)):
                raise ProviderDenied("Invalid connector host call.")
            text, waiting, opened = self.host_calls.run(
                _owner(req["owner"]), _uuid(req["dispatch"], "dispatch"), req["label"], req["tool"],
                req["arguments"], tuple(req["opened"]) if "opened" in req else None,
                unattended="unattended" in req)
            return {"result": text, "waiting": waiting, "opened": list(opened)}
        if isinstance(req, dict) and req.get("action") == "mcp.withdraw" and self.approvals is not None:
            # The turn of a waiting write ended. The dispatch can be over, so this needs no authority: it only ends
            # the wait of the exact call that the worker's own grant and arguments name.
            if (set(req) != {"action", "owner", "dispatch", "label", "tool", "arguments"}
                    or not isinstance(req["label"], str) or not isinstance(req["tool"], str)
                    or not isinstance(req["arguments"], dict)):
                raise ProviderDenied("Invalid connector host call.")
            from .connector_proxy_mcp import write_request
            dispatch = _uuid(req["dispatch"], "dispatch")
            return {"withdrawn": self.approvals.withdraw(
                _owner(req["owner"]), dispatch, write_request(dispatch, req["label"], req["tool"], req["arguments"]))}
        # ADR 0230 slice 5e-4: the host MCP tools are gone; no `tool` call or write runs here otherwise.
        raise ProviderDenied("Invalid connector request.")

    def _approval(self, req):
        if self.approvals is None:
            raise ProviderDenied("MCP write approvals are not configured.")
        if req["action"] == "mcp.write.list":
            if set(req) != {"action", "owner"}:
                raise ProviderDenied("Invalid MCP write listing.")
            return self.approvals.listing(req["owner"])
        if req["action"] == "mcp.write.forget":
            if set(req) != {"action", "owner", "rule"}:
                raise ProviderDenied("Invalid remembered approval removal.")
            return self.approvals.forget(req["owner"], req["rule"])
        if set(req) - {"remember", "marked_read"} != {"action", "owner", "nonce", "revision", "approved"}:
            raise ProviderDenied("Invalid MCP write decision.")
        decided = self.approvals.decide(req["owner"], req["nonce"], req["revision"], req["approved"],
                                        req.get("remember", False), req.get("marked_read", False))
        if not req["approved"]:
            row = self.approvals.row_by_nonce(req["nonce"])
            self._closed(row, "approval-denied")
        return decided

    def _calls(self, req):
        if self.call_log is None:
            raise ProviderDenied("Connector call log is not configured.")
        from .service_rpc import RPC_RESPONSE_LIMIT
        tenant = _uuid(req.get("tenant"), "tenant")
        return self.call_log.page({**req, "tenant": tenant}, response_limit=RPC_RESPONSE_LIMIT)

    def _closed(self, row, code):
        """Record a proposal that ended without running: its call log row and,
        when configured, a refused outcome to the audit sink (best effort)."""
        if row is None:
            return
        value = json.loads(row["value"])
        if self.call_log is not None:
            try:
                self.call_log.record(owner=dict(value["owner"]), dispatch=value["run"], provider=PROVIDER,
                                     operation=f"mcp {value['label']} {value['tool']}"[:128],
                                     arguments=closed_arguments(value), audit_event=row["audit_event"],
                                     outcome="denied", failure=code)
            except ProviderDenied:
                pass
        if self.audit_sink is not None:
            try:
                record = audit_input(value)
                request = self.audit_sink.reserve(record)
            except (ProviderDenied, EditionRefused):
                # Best effort: a refused reservation, or a tree with extensions that lacks its record part, leaves
                # the stored decision as it is.
                return
            self.audit_sink.outcome(record, request, "refused")


def closed_arguments(value):
    """The call log row of an MCP write that did not run, in the shape of a row that ran
    (`RouteProxy._log`): provider `mcp`, the operation `mcp <label> <tool>`, and the method,
    target, status and `body_sha256` arguments. No reply came back, so the status and
    `body_sha256` are None, and the target is the registered origin. The model's arguments
    are kept only as `arguments_sha256`, the digest of their canonical encoding, because
    arguments can hold member content."""
    from .desktop_authority import canonical_bytes
    from .connector_proxy import MAX_LOGGED_TARGET
    return {"method": "POST", "target": value["origin"][:MAX_LOGGED_TARGET], "status": None, "body_sha256": None,
            "arguments_sha256": hashlib.sha256(canonical_bytes(value["arguments"], limit=None)).hexdigest()}
