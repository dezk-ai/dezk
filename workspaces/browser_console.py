"""ADR 0030 bounded host browser broker of the model browser tools.

Window checks are application guards. Guest output is untrusted; observed
command completion never establishes semantic website effects or caller receipt.
"""

import base64
import calendar
import copy
import hashlib
import json
import logging
import math
import os
import posixpath
import re
from pathlib import Path
import sys
import time
from urllib.parse import urlsplit
from uuid import UUID, uuid4, uuid5

from .service_rpc import RPC_BROWSER_VISION_RESPONSE_LIMIT as VISION_RESPONSE_LIMIT, canonical, rpc
from .alignment import ActionReviewer, action_proposal
from .reviewer_adapters import require_broker_reviewer
from .browser_review import BrowserReviewStore
from .desktop_authority import canonical_bytes
from .edition import audit_accepted
from .firecracker import ProviderDenied
from .policy_decision import (PolicyDecisionStore, compile_policy_input,
                              compile_terminal_outcome)
from .tool_provenance import BROWSER_HERMES_NAMES, BROWSER_OPERATIONS, BROWSER_VISION_TOOL
from .unix_peer import peer_uid

RESPONSE_LIMIT = 2 * 1024 * 1024
DEADLINE = 15


# The guest relay's closed rejection reasons (guest/browser/relay.py).
GUEST_REJECTION_REASONS = frozenset({
    'timeout', 'selected-unavailable', 'selected-changed', 'not-restored', 'unresponsive',
    'cdp-error', 'browser-closed', 'invalid-request', 'unavailable', 'other'})


class GuestCommandRejected(ProviderDenied):
    """The guest returned a closed rejection, not a lost relay response.

    ``reason`` is one of GUEST_REJECTION_REASONS, or "unstated" from an image that sends none."""
    reason = "unstated"


POLICY_CONTEXT_FIELDS = {
    "ceiling", "required_capability", "restriction_revision",
    "current_restriction_revision", "policy_revisions",
    "current_policy_revisions", "policy_effect", "evaluated_at",
    "expires_at", "reevaluate_at",
}


def read_line(connection, limit, deadline):
    data = bytearray()
    while len(data) <= limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProviderDenied("Browser deadline expired.")
        connection.settimeout(remaining)
        block = connection.recv(min(65536, limit + 1 - len(data)))
        if not block:
            raise ProviderDenied("Incomplete browser response.")
        data.extend(block)
        if b"\n" in block:
            if not data.endswith(b"\n") or data.count(b"\n") != 1:
                raise ProviderDenied("Unexpected browser framing.")
            return bytes(data)
    raise ProviderDenied("Browser message too large.")


RELAY_ATTEMPTS = 3
RELAY_RETRY_SECONDS = 0.6


def relay_rpc(path, request, *, attempts=RELAY_ATTEMPTS, pause=RELAY_RETRY_SECONDS, sleep=time.sleep, connect=None):
    """One relay command, retried only while the relay is unreachable.

    An unreachable relay took nothing: connect or handshake failed before the
    command was sent, so another attempt cannot repeat an effect. The guest
    relay was not yet listening when a fast model's next turn began browsing
    (Luna's ir-research, iterations 585 and 586)."""
    for attempt in range(attempts):
        try:
            return _relay_once(path, request) if connect is None else _relay_once(path, request, connect=connect)
        except ProviderDenied as exc:
            if str(exc) != "Guest relay unreachable." or attempt == attempts - 1:
                raise
            sleep(pause)


def _vsock_connection(path, deadline):
    """The guest browser relay through the jail's vsock, past its handshake."""
    from .unix_peer import connect_jail_socket
    # Jailer paths exceed sockaddr_un's pathname limit; the helper connects through
    # the pinned directory and checks the socket and its peer.
    connection = connect_jail_socket(path, timeout=DEADLINE)
    try:
        connection.sendall(b"CONNECT 5000\n")
        handshake = bytearray()
        # Read exactly through the handshake, without consuming guest JSON.
        while not handshake.endswith(b"\n") and len(handshake) < 128:
            connection.settimeout(max(0.001, deadline - time.monotonic()))
            piece = connection.recv(1)
            if not piece:
                raise ProviderDenied("Vsock handshake unavailable.")
            handshake.extend(piece)
        if not bytes(handshake).startswith(b"OK ") or not handshake.endswith(b"\n"):
            raise ProviderDenied("Vsock handshake denied.")
    except BaseException:
        connection.close()
        raise
    return connection


def _relay_once(path, request, *, connect=None):
    """The path is trusted generation configuration, never a caller field.

    ``connect(deadline)``, when given, opens the guest browser relay past its
    handshake another way."""
    stage, reason = "connect", None
    try:
        deadline = time.monotonic() + DEADLINE
        opened = connect(deadline) if connect is not None else _vsock_connection(path, deadline)
        with opened as connection:
            connection.settimeout(max(0.001, deadline - time.monotonic()))
            stage = "guest-response"
            connection.sendall(canonical(request).encode() + b"\n")
            response = json.loads(read_line(connection, RESPONSE_LIMIT - 128, deadline))
            if (type(response) is dict and response.get("ok") is False
                    and (set(response) == {"ok"} or set(response) == {"ok", "reason"}
                         and response["reason"] in GUEST_REJECTION_REASONS)):
                stage = "guest-command-rejected"
                # A closed guest reason, logged by the host; images before
                # browser-rejection-reason-v1 send none.
                reason = response.get("reason", "unstated")
                raise ProviderDenied("Guest command failed.")
            if (type(response) is not dict or set(response) != {"ok", "result"}
                    or response["ok"] is not True):
                raise ProviderDenied("Invalid guest response.")
            return response["result"]
    except (OSError, ValueError, TypeError, ProviderDenied) as exc:
        # Only host-defined stages and exception class names; never guest bodies.
        print(f"Browser relay failed: stage={stage}, class={type(exc).__name__}"
              + (f", reason={reason}" if reason else ""), file=sys.stderr, flush=True)
        if stage == "guest-command-rejected":
            rejected = GuestCommandRejected("Guest browser command rejected.")
            rejected.reason = reason
            raise rejected from exc
        if stage in ("connect", "handshake"):
            # Nothing was sent to the guest, so nothing ran: the tool can tell
            # the model so. Every Luna ir-research turn on iterations 585 and
            # 586 ended here when the workspace relay did not answer.
            raise ProviderDenied("Guest relay unreachable.") from exc
        raise ProviderDenied("Guest relay unavailable.") from exc


def _dialog_valid(dialog):
    """A bounded guest-reported page dialog: its type and message, page content."""
    try:
        return (isinstance(dialog, dict) and {"type", "message"} <= set(dialog) <= {"type", "message", "default"}
                and dialog["type"] in DIALOG_TYPES and isinstance(dialog["message"], str)
                and len(dialog["message"].encode("utf-8")) <= DIALOG_MESSAGE_LIMIT
                and ("default" not in dialog or (
                    dialog["type"] == "prompt" and isinstance(dialog["default"], str)
                    and len(dialog["default"].encode("utf-8")) <= DIALOG_TEXT_LIMIT)))
    except UnicodeError:
        return False


def _frames_valid(frames):
    return (isinstance(frames, dict) and set(frames) == {"same_origin", "cross_origin"}
            and all(type(count) is int and 0 <= count <= 1024 for count in frames.values()))


def _outline_text_valid(value):
    try:
        return (isinstance(value, str) and len(value) <= OUTLINE_NAME_LIMIT
                and len(value.encode("utf-8")) <= 4 * OUTLINE_NAME_LIMIT)
    except UnicodeError:
        return False


def _snapshot_checked(command, result):
    """Validate one untrusted outline part; refs are guest values, bounded and in range."""
    fields = {"snapshot", "url", "title", "nodes", "part", "parts", "count", "more", "frames"}
    try:
        if (set(result) != fields or not isinstance(result["snapshot"], str)
                or len(result["snapshot"]) != 16
                or any(character not in "0123456789abcdef" for character in result["snapshot"])
                or not _page_url_valid(result["url"]) or not isinstance(result["title"], str)
                or len(result["title"].encode("utf-8")) > 256
                or result["part"] != command["part"] or type(result["parts"]) is not int
                or not 1 <= result["parts"] <= READ_PART_LIMIT
                or type(result["count"]) is not int or not 0 <= result["count"] <= OUTLINE_NODE_LIMIT
                or type(result["more"]) is not bool or not _frames_valid(result["frames"])
                or not isinstance(result["nodes"], list) or len(result["nodes"]) > OUTLINE_NODE_LIMIT
                or (result["part"] > result["parts"] and result["nodes"])):
            raise ValueError
        for node in result["nodes"]:
            if (not isinstance(node, dict) or not {"ref", "role", "name"} <= set(node) <= OUTLINE_NODE_FIELDS
                    or node["role"] not in OUTLINE_ROLES or not _outline_text_valid(node["name"])
                    or int(_ref_checked(node["ref"])[1:]) > result["count"]
                    or ("value" in node and not _outline_text_valid(node["value"]))
                    or ("input_kind" in node and (node["role"] != "textbox"
                        or not isinstance(node["input_kind"], str) or node["input_kind"] not in INPUT_KINDS))
                    or ("frame" in node and (type(node["frame"]) is not int or not 1 <= node["frame"] <= 1024))
                    or ("level" in node and (type(node["level"]) is not int or not 1 <= node["level"] <= 6))
                    or any(key in node and type(node[key]) is not bool for key in ("checked", "disabled"))):
                raise ValueError
    except (ValueError, UnicodeError, ProviderDenied) as exc:
        raise ProviderDenied("Invalid snapshot response.") from exc


def _page_url_valid(url):
    """A bounded guest-reported page address; it authorizes nothing."""
    try:
        return (isinstance(url, str) and 0 < len(url.encode("utf-8")) <= 2048
                and not any(ord(character) < 32 for character in url))
    except UnicodeError:
        return False


def _retained_response(command, result):
    """The response the review store keeps for a replay of one command.

    ADR 0296: a screenshot keeps no pixels and no page text, only the PNG's size and digest,
    so its replay gives the model no image."""
    if command["action"] != "screenshot" or "png" not in result:
        return result
    data = base64.b64decode(result["png"], validate=True)
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def png_size(data):
    """The width and height in the header of one bounded PNG, or a denial (ADR 0296)."""
    if (len(data) < 33 or not data.startswith(b"\x89PNG\r\n\x1a\n")
            or data[8:16] != b"\x00\x00\x00\rIHDR"):
        raise ProviderDenied("Invalid screenshot encoding.")
    width, height = int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if not (1 <= width <= VISION_DIMENSION and 1 <= height <= VISION_DIMENSION):
        raise ProviderDenied("Invalid screenshot encoding.")
    return width, height


def command_checked(request):
    if not isinstance(request, dict):
        raise ProviderDenied("Invalid browser command.")
    action = request.get("action")
    fields = {"navigate": {"url"}, "type": {"text"}, "click": {"x", "y"},
              "screenshot": set(), "find": {"text"}, "close": set()}
    if (not isinstance(action, str) or action not in fields
            or set(request) != {"action", "request", "window", "generation"} | fields[action]):
        raise ProviderDenied("Unsupported browser command.")
    if (str(UUID(request["window"])) != request["window"]
            or str(UUID(request["request"])) != request["request"]
            or type(request["generation"]) is not int):
        raise ProviderDenied("Invalid browser authority.")
    if action == "navigate":
        url = request["url"]
        if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 32 for c in url):
            raise ProviderDenied("Invalid navigation.")
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
            raise ProviderDenied("Unsupported navigation.")
    if action == "type" and (not isinstance(request["text"], str) or len(request["text"]) > 512):
        raise ProviderDenied("Invalid input.")
    if action == "find":
        text = request["text"]
        try:
            valid = (isinstance(text, str) and text.strip()
                     and len(text.encode("utf-8")) <= FIND_TEXT_LIMIT)
        except UnicodeError:
            valid = False
        if not valid or any(ord(character) < 32 for character in text):
            raise ProviderDenied("Invalid browser search text.")
    if action == "click" and any(type(request[k]) is not int or not 0 <= request[k] < bound for k, bound in (("x", 1024), ("y", 768))):
        raise ProviderDenied("Invalid coordinates.")
    return {key: request[key] for key in {"action"} | fields[action]}


class BrowserConsole:
    # The authority fields that a command record copies, in this order, when the caller's authority has them.
    AUTHORITY_FIELDS = ("run", "call_id")

    def __init__(self, state, guardian_socket, audit_socket, vsock_path,
                 *, action_reviewer, review_store, policy_store, policy_context,
                 wall=time.time, governed_review_required=False,
                 guardian_uid=None, audit_uid=None, evidence=None):
        if (not isinstance(action_reviewer, ActionReviewer)
                or action_reviewer.mode != "required"):
            raise ProviderDenied("Required computer-use reviewer unavailable.")
        if type(governed_review_required) is not bool:
            raise ProviderDenied("Invalid governed review requirement.")
        if governed_review_required:
            require_broker_reviewer(action_reviewer, 'computer-use', governed=True)
        self.governed_review_required = governed_review_required
        if not isinstance(review_store, BrowserReviewStore):
            raise ProviderDenied("Durable computer-use review store unavailable.")
        if (not isinstance(policy_store, PolicyDecisionStore)
                or not callable(policy_context) or not callable(wall)):
            raise ProviderDenied("Trusted computer-use policy is unavailable.")
        for uid in (guardian_uid, audit_uid):
            if uid is not None and (type(uid) is not int or uid < 0):
                raise ProviderDenied("Invalid browser host service identity.")
        from .desktop_node_guardian import channel_records
        # Note: the record composer of the preflight and command records, before any effect.
        self.records = channel_records()
        self.evidence = evidence
        self.state = copy.deepcopy(state)
        # A named uid makes every guardian and audit call check its peer's
        # kernel credentials; the tool path requires both (ADR 0030).
        self.guardian_uid, self.audit_uid = guardian_uid, audit_uid
        self.audit = lambda request: rpc(audit_socket, request, expected_uid=audit_uid)
        self.guard = lambda request: rpc(guardian_socket, request, expected_uid=guardian_uid)
        self.relay = lambda request: relay_rpc(vsock_path, request)
        self.action_reviewer = action_reviewer
        self.review_store = review_store
        self.policy_store = policy_store
        self.policy_context = policy_context
        self.wall = wall

    def bind_reviewer(self, reviewer):
        """Use one run's governed reviewer; None returns to denying every call.

        The tool service binds the run's independent reviewer here so the
        console's single review covers the exact command it forwards.
        """
        if reviewer is None:
            self.action_reviewer, self.governed_review_required = None, True
            return
        require_broker_reviewer(reviewer, 'computer-use', governed=True)
        self.action_reviewer, self.governed_review_required = reviewer, True

    @staticmethod
    def _operation(authority, command):
        return authority.get("operation", "browser." + command["action"])

    def _policy_parts(self, authority, command):
        operation = self._operation(authority, command)
        arguments = {key: value for key, value in command.items()
                     if key != "action"}
        destination = {"kind": "browser-window",
                       "window": authority["window"]}
        if command["action"] == "navigate":
            parsed = urlsplit(command["url"])
            destination.update(scheme=parsed.scheme, hostname=parsed.hostname,
                               port=parsed.port)
        if "destination" in authority:
            # The host-resolved route this call is admitted against, never a
            # guest-reported page address.
            destination["admitted"] = authority["destination"]
        audience = {"kind": "private",
                    "tenant": authority["owner"]["tenant"],
                    "subject": authority["owner"]["subject"]}
        return operation, arguments, destination, audience

    def _policy_source(self, authority, command):
        try:
            context = self.policy_context(
                copy.deepcopy(authority), copy.deepcopy(command))
        except Exception as exc:
            raise ProviderDenied("Trusted computer-use policy is unavailable.") from exc
        if not isinstance(context, dict) or set(context) != POLICY_CONTEXT_FIELDS:
            raise ProviderDenied("Trusted computer-use policy is unavailable.")
        return context

    def _policy_input(self, authority, command):
        context = self._policy_source(authority, command)
        operation, arguments, destination, audience = self._policy_parts(
            authority, command)
        retained = self.policy_store.find_policy_input(authority["request"])
        expected = {
            "owner": authority["owner"],
            "generation": authority["generation"],
            "run": authority.get("run", authority["window"]),
            "dispatch": authority.get("run", authority["window"]),
            "request": authority["request"],
            "operation_class": "computer-use", "operation": operation,
            "arguments_digest": hashlib.sha256(
                canonical_bytes(arguments)).hexdigest(),
            "destination_digest": hashlib.sha256(
                canonical_bytes(destination)).hexdigest(),
            "audience_digest": hashlib.sha256(
                canonical_bytes(audience)).hexdigest(),
            "ceiling": context["ceiling"],
            "required_capability": context["required_capability"],
        }
        if retained is not None:
            current = {
                "restriction_revision": context["restriction_revision"],
                "current_restriction_revision": context[
                    "current_restriction_revision"],
                "policy_revisions": context["policy_revisions"],
                "current_policy_revisions": context[
                    "current_policy_revisions"],
                "policy_effect": context["policy_effect"],
            }
            if (any(retained[name] != value for name, value in expected.items())
                    or any(retained[name] != value
                           for name, value in current.items())):
                raise ProviderDenied("Conflicting browser policy replay.")
            return retained
        return compile_policy_input(
            owner=authority["owner"], generation=authority["generation"],
            run=authority.get("run", authority["window"]),
            dispatch=authority.get("run", authority["window"]),
            request=authority["request"], operation_class="computer-use",
            operation=operation, arguments=arguments, destination=destination,
            audience=audience, ceiling=context["ceiling"],
            required_capability=context["required_capability"],
            restriction_revision=context["restriction_revision"],
            current_restriction_revision=context[
                "current_restriction_revision"],
            policy_revisions=context["policy_revisions"],
            current_policy_revisions=context["current_policy_revisions"],
            policy_effect=context["policy_effect"], obligations=(),
            obligation_receipts=(), evaluated_at=context["evaluated_at"],
            expires_at=context["expires_at"],
            reevaluate_at=context["reevaluate_at"])

    def _finish_policy(self, request, value, state, result, evidence):
        return self.policy_store.finish(
            request, value, compile_terminal_outcome(
                state=state, result=result, evidence=evidence))

    def _admit_policy(self, authority, command):
        value = self._policy_input(authority, command)
        record = self.policy_store.decide(authority["request"], value)
        decision = record["decision"]
        if (record["state"] == "finished"
                and record["outcome"]["state"] != "confirmed"):
            raise ProviderDenied("Browser policy outcome is not replayable.")
        try:
            now = self.wall()
        except Exception:
            now = None
        timely = (type(now) in (int, float) and math.isfinite(now)
                  and now < decision["expires_at"]
                  and now < decision["reevaluate_at"])
        if record["state"] == "finished":
            if not timely or decision["decision"] != "allow":
                raise ProviderDenied("Browser policy outcome is not replayable.")
            return value, record
        if decision["decision"] != "allow" or not timely:
            self._finish_policy(
                authority["request"], value, "denied", None,
                {"request": authority["request"],
                 "operation": self._operation(authority, command),
                 "reason": ("policy-denied"
                            if decision["decision"] == "deny"
                            else "policy-expired")})
            raise ProviderDenied("Browser policy decision denied.")
        return value, record

    def _policy_is_current(self, authority, command, value):
        context = self._policy_source(authority, command)
        try:
            now = self.wall()
        except Exception:
            return False
        return (type(now) in (int, float) and math.isfinite(now)
                and now < value["expires_at"] and now < value["reevaluate_at"]
                and context["restriction_revision"]
                == value["restriction_revision"]
                and context["current_restriction_revision"]
                == value["current_restriction_revision"]
                and context["policy_revisions"] == value["policy_revisions"]
                and context["current_policy_revisions"]
                == value["current_policy_revisions"]
                and context["policy_effect"] == "allow"
                and context["ceiling"] == value["ceiling"]
                and context["required_capability"]
                == value["required_capability"])

    def current(self, request):
        if request["generation"] != self.state["generation"]:
            raise ProviderDenied("Stale browser generation.")
        status = self.guard({"action": "status", "window": request["window"],
                             "generation": request["generation"]})
        if (status.get("active") is not True or status.get("window") != request["window"]
                or status.get("generation") != self.state["generation"]
                or status.get("owner") != self.state["owner"]):
            raise ProviderDenied("Browser window unavailable.")
        # The guardian names its dispatch with a host-defined label; the
        # launcher maps one run to it. Without a label the run is the label.
        # ADR 0110 (2026-11-14): the member's user-interactive window is automated only while the
        # guardian says a bot channel shares it; the gateway's input lock holds the member's input.
        shared = status.get("mode") == "user-interactive" and status.get("shared") is True
        if "run" in request and ((status.get("mode") not in ("automated", "held") and not shared)
                                  or status.get("dispatch") != request.get("dispatch", request["run"])):
            raise ProviderDenied("Browser automated dispatch unavailable.")

    def record(self, kind, fields):
        """The reservation metadata of this console's record ``kind`` from its outcome ``fields`` (owner decision
        Q43): the fields in an open tree, whose sink (NullAudit) records nothing, and the record that the composer
        resolved at the start (``records``) composes in a commercial tree. The reservation before each effect stays
        here."""
        from .desktop_node_guardian import channel_record
        return channel_record(self.records, kind, fields)

    def inspect_selected(self, authority, phase):
        """Reserve with the record sink before the guest can inspect or start Chrome."""
        if phase not in ("initial", "current"):
            raise ProviderDenied("Invalid browser preflight phase.")
        probe = {key: authority[key] for key in ("window", "generation", "run", "dispatch")}
        event_id = str(uuid5(TOOL_NAMESPACE, authority["request"] + "\0preflight\0" + phase))
        event = self.audit({"action": "reserve", "event": event_id,
                            "metadata": self.record("browser-preflight", {
                                "phase": phase, "request": authority["request"], "owner": self.state["owner"],
                                "window": authority["window"], "generation": authority["generation"],
                                "run": authority["run"]})})
        forwarded = False
        try:
            self.current(probe)
            forwarded = True
            try:
                reply = self.relay({"schema": 1, "action": "inspect-selected",
                                    "window": authority["window"],
                                    "generation": authority["generation"],
                                    "request": authority["request"]})
            except GuestCommandRejected as exc:
                # Inspection cannot run the proposed browser action. A rejected
                # preflight is a correctable unavailable tab, while an
                # uncertain fixed action remains unknown below.
                raise ProviderDenied("Selected browser page unavailable.") from exc
            if (not isinstance(reply, dict) or set(reply) != {"target", "url", "selected"}
                    or not isinstance(reply["target"], str)
                    or not 1 <= len(reply["target"]) <= 128
                    or not reply["target"].isascii() or not reply["target"].isprintable()
                    or not isinstance(reply["url"], str)
                    or not 1 <= len(reply["url"].encode("utf-8")) <= 2048
                    or any(ord(character) < 32 for character in reply["url"])
                    or type(reply["selected"]) is not bool):
                raise ProviderDenied("Selected browser page unavailable.")
            self.current(probe)
            self.audit({"action": "finish", "event": event, "outcome": "created"})
            return reply
        except Exception:
            self.audit({"action": "annotate", "event": event,
                        "metadata": {"observation": "uncertain" if forwarded else "not-forwarded"}})
            self.audit({"action": "finish", "event": event,
                        "outcome": "unknown" if forwarded else "denied"})
            raise

    def _reply_checked(self, command, result):
        """Validate one untrusted relay reply for the fixed command it answers."""
        if not isinstance(result, dict):
            raise ProviderDenied("Invalid guest response.")
        action = command["action"]
        if "dialog" in result and action != "dialog":
            # A page dialog: it blocked this action, or this action opened it.
            if (set(result) - {"blocked"} != {"dialog"} or result.get("blocked", True) is not True
                    or not _dialog_valid(result["dialog"])):
                raise ProviderDenied("Invalid dialog response.")
        elif action == "screenshot":
            if (set(result) - {"png", "text", "url", "title"} or not {"png", "text"} <= set(result)
                    or not isinstance(result["text"], str) or not isinstance(result["png"], str)
                    or any(not isinstance(result[key], str) or len(result[key]) > 2048
                           for key in ("url", "title") if key in result)):
                raise ProviderDenied("Invalid screenshot response.")
            try:
                png = base64.b64decode(result["png"], validate=True)
            except (ValueError, TypeError) as exc:
                raise ProviderDenied("Invalid screenshot encoding.") from exc
            if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ProviderDenied("Invalid screenshot encoding.")
        elif action == "read":
            limits = {"text": 8192, "url": 2048, "title": 256}
            paging = {"part", "parts", "characters"} if "part" in command else set()
            # links is optional so a guest image without it still reads (ADR 0030, 2026-10-06).
            if set(result) - {"links", "frames"} != set(limits) | paging:
                raise ProviderDenied("Invalid read response.")
            if "frames" in result and (not paging or not _frames_valid(result["frames"])):
                raise ProviderDenied("Invalid read response.")
            if paging and (result["part"] != command["part"]
                           or type(result["parts"]) is not int
                           or not 1 <= result["parts"] <= READ_PART_LIMIT
                           or type(result["characters"]) is not int
                           or not 0 <= result["characters"] <= READ_SOURCE_LIMIT
                           or (result["part"] > result["parts"] and (result["text"] or "links" in result))
                           or (result["part"] != 1 and "links" in result)):
                raise ProviderDenied("Invalid read response.")
            try:
                if any(not isinstance(result[key], str) or len(result[key].encode("utf-8")) > limit
                       for key, limit in limits.items()):
                    raise ValueError
                links = result.get("links", [])
                if not isinstance(links, list) or len(links) > READ_LINKS_LIMIT:
                    raise ValueError
                for link in links:
                    if (not isinstance(link, dict) or set(link) != {"text", "url"}
                            or not isinstance(link["text"], str) or not link["text"]
                            or len(link["text"].encode("utf-8")) > 512
                            or not isinstance(link["url"], str) or len(link["url"].encode("utf-8")) > 2048
                            or not link["url"].startswith(("http://", "https://"))):
                        raise ValueError
            except (ValueError, UnicodeError) as exc:
                raise ProviderDenied("Invalid read response.") from exc
        elif action == "navigate":
            if (set(result) - {"error", "page"} or len(result) > 1
                    or ("error" in result and not isinstance(result["error"], str))):
                raise ProviderDenied("Invalid navigation response.")
            if "page" in result:
                # Part 1 of the loaded page, checked exactly as a read of part 1.
                page = result["page"]
                if not isinstance(page, dict) or page.get("part") != 1:
                    raise ProviderDenied("Invalid navigation response.")
                self._reply_checked({"action": "read", "part": 1}, page)
        elif action in ("press", "back", "reload", "click-ref"):
            optional = {"url"} | ({"moved"} if action == "back" else set())
            # A click or key that started a download says so, in a closed shape.
            if action in ("press", "click-ref") and "download" in result:
                if not _download_valid(result["download"]):
                    raise ProviderDenied("Invalid browser response.")
                optional = optional | {"download"}
            if (set(result) - optional or ("url" in result and not _page_url_valid(result["url"]))
                    or result.get("moved", False) is not False
                    or ("moved" in result and "url" in result)):
                if not (action == "click-ref" and result in ({"stale": True}, {"outside": True})):
                    raise ProviderDenied("Invalid browser response.")
        elif action == "type-ref":
            # browser-console-v3 relays also answer for a field set by value:
            # the value it holds, or the field type whose format the text missed.
            if result not in ({}, {"stale": True}) and not (
                    (set(result) == {"value", "kind"} and isinstance(result["kind"], str)
                     and result["kind"] in INPUT_FORMATS
                     and isinstance(result["value"], str)
                     and len(result["value"]) <= OUTLINE_NAME_LIMIT)
                    or (set(result) == {"invalid"} and isinstance(result["invalid"], str)
                        and result["invalid"] in INPUT_FORMATS)
                    or (set(result) == {"rejected", "kind"} and result["rejected"] == "read-only"
                        and isinstance(result["kind"], str) and result["kind"] in READ_ONLY_VALUE_KINDS)):
                raise ProviderDenied("Invalid browser response.")
        elif action == "upload":
            if result != {"stale": True} and not _upload_reply_valid(result):
                raise ProviderDenied("Invalid upload response.")
        elif action == "select":
            if result not in ({"stale": True}, {"missing": True}) and not (
                    set(result) == {"selected"} and isinstance(result["selected"], str)
                    and len(result["selected"]) <= OUTLINE_NAME_LIMIT):
                raise ProviderDenied("Invalid select response.")
        elif action == "snapshot":
            _snapshot_checked(command, result)
        elif action == "tabs":
            tabs = result.get("tabs")
            if set(result) != {"tabs"} or not isinstance(tabs, list) or len(tabs) > TAB_LIMIT:
                raise ProviderDenied("Invalid tabs response.")
            for tab in tabs:
                if (not isinstance(tab, dict) or set(tab) != {"target", "url", "title", "selected"}
                        or not isinstance(tab["target"], str) or not 1 <= len(tab["target"]) <= 128
                        or not tab["target"].isascii() or not tab["target"].isprintable()
                        or not _page_url_valid(tab["url"]) or not isinstance(tab["title"], str)
                        or len(tab["title"].encode("utf-8")) > 256 or type(tab["selected"]) is not bool):
                    raise ProviderDenied("Invalid tabs response.")
        elif action == "tab":
            if result != {"stale": True} and (set(result) != {"url"} or not _page_url_valid(result["url"])):
                raise ProviderDenied("Invalid tab response.")
        elif action == "dialog":
            if result not in ({"handled": True}, {"open": False}) and not (
                    set(result) == {"handled", "dialog"} and result["handled"] is False
                    and _dialog_valid(result["dialog"])):
                raise ProviderDenied("Invalid dialog response.")
        elif action == "scroll" and command.get("direction") == "end":
            # No text; the page's read parts after it stopped growing.
            try:
                if (set(result) != {"position", "loads", "complete", "parts", "characters"}
                        or type(result["position"]) not in (int, float) or not math.isfinite(result["position"])
                        or not 0 <= result["position"] <= 1
                        or type(result["loads"]) is not int or not 0 <= result["loads"] <= SCROLL_END_LOADS
                        or type(result["complete"]) is not bool
                        or type(result["parts"]) is not int or not 0 <= result["parts"] <= READ_PART_LIMIT
                        or type(result["characters"]) is not int or not 0 <= result["characters"] <= READ_SOURCE_LIMIT):
                    raise ValueError
            except ValueError as exc:
                raise ProviderDenied("Invalid scroll response.") from exc
        elif action == "scroll":
            position = result.get("position")
            # A scroll of several screens also says how many it moved.
            screens = result.get("screens", 1)
            try:
                if (set(result) - {"screens"} != {"position", "text"} or type(position) not in (int, float)
                        or not math.isfinite(position) or not 0 <= position <= 1
                        or type(screens) is not int or not 1 <= screens <= SCROLL_SCREENS
                        or not isinstance(result["text"], str)
                        or len(result["text"].encode("utf-8")) > (
                            SCROLL_COLLECT_LIMIT if "screens" in result else SCROLL_TEXT_LIMIT)):
                    raise ValueError
            except (ValueError, UnicodeError) as exc:
                raise ProviderDenied("Invalid scroll response.") from exc
        elif action == "find":
            matches = result.get("matches")
            if set(result) != {"matches"} or not isinstance(matches, list) or len(matches) > FIND_LIMIT:
                raise ProviderDenied("Invalid find response.")
            for match in matches:
                if (not isinstance(match, dict) or set(match) != {"label", "role", "x", "y"}
                        or not isinstance(match["label"], str) or len(match["label"]) > 256
                        or not isinstance(match["role"], str) or len(match["role"]) > 64
                        or any(type(match[k]) is not int or not 0 <= match[k] < bound
                               for k, bound in (("x", 1024), ("y", 768)))):
                    raise ProviderDenied("Invalid find response.")
        elif action in RELAY_EXTENSION_ACTIONS:
            # docs/editions.md: a relay action that a tool kind adds; the kind checks its reply.
            RELAY_EXTENSION_ACTIONS[action](result)
        elif result:
            raise ProviderDenied("Unexpected guest response.")
        if len(canonical({"ok": True, "result": result}).encode()) + 1 > RESPONSE_LIMIT:
            raise ProviderDenied("Guest response too large.")
        return result

    def _reserve_command_audit(self, request, metadata):
        if self.evidence is not None:
            self.evidence.prepare_audit(request=request, metadata=metadata)
            if self.evidence.acknowledged(request, metadata=metadata):
                return request
        event = self.audit({"action": "reserve", "event": request, "metadata": metadata})
        if self.evidence is not None and event != request:
            raise ProviderDenied("Browser audit reservation conflicts.")
        return event

    def _finish_command_audit(self, event, outcome):
        try:
            if self.evidence is not None and self.evidence.acknowledged(event, outcome=outcome):
                return True
        except Exception:
            # A failed source read cannot change the known independent outcome.
            # Preserve its error; no source acknowledgement follows this path.
            try:self.audit({"action":"finish","event":event,"outcome":outcome})
            except Exception as error:
                logging.getLogger(__name__).warning('Known browser audit outcome remains unconfirmed: %s',type(error).__name__)
            raise
        accepted = self.audit({"action": "finish", "event": event, "outcome": outcome})
        if self.evidence is not None and audit_accepted(accepted):
            try:self.evidence.acknowledge(request=event, event=event, outcome=outcome)
            except Exception as error:
                logging.getLogger(__name__).warning('Browser retirement acknowledgement remains unconfirmed: %s',type(error).__name__)
        return accepted

    def _finish_known_command_after_source_error(self, request, event, policy, proposal, retained, binding, result):
        """Keep the verified relay outcome independent of source uncertainty.

        Never retry the uncertain review write. A source read is used only for
        acknowledgement after exact policy persistence and an accepted finish
        (edition.audit_accepted).
        Any failure here leaves source evidence protected and cannot replace
        the primary source exception.
        """
        logger = logging.getLogger(__name__)
        policy_saved = False
        try:
            self._finish_policy(request, policy, 'confirmed',
                dict(outcome='created',response_digest=hashlib.sha256(canonical_bytes(result)).hexdigest()),
                dict(request=request,operation=proposal['operation'],review_result_digest=retained['result_digest']))
            policy_saved = True
        except Exception as error:
            logger.warning('Known browser policy outcome remains unconfirmed: %s',type(error).__name__)
        accepted = False
        try:
            accepted = audit_accepted(self.audit(dict(action='finish',event=event,outcome='created')))
        except Exception as error:
            logger.warning('Known browser audit outcome remains unconfirmed: %s',type(error).__name__)
        if policy_saved and accepted:
            try:
                saved = self.review_store.inspect(request,binding)
                if saved is not None and saved['state']=='created' and canonical_bytes(saved['response'])==canonical_bytes(result):
                    self.evidence.acknowledge(request=request,event=event,outcome='created')
            except Exception as error:
                logger.warning('Browser retirement acknowledgement remains unconfirmed: %s',type(error).__name__)

    def _command(self, command, authority, *, unknown_result=None, destination_current=None,
                 relay_command=None):
        """Shared core of the dispatch-bound tool path.

        `authority` is trusted host state plus the caller binding; nothing in
        it comes from the guest or the model. When `unknown_result` is given, a
        forwarded command whose outcome is uncertain returns it after recording
        `unknown` instead of raising, so a tool caller receives an explicit
        unknown result rather than a retry opportunity. `destination_current`
        re-resolves the admitted route immediately before the relay; anything
        but True denies without forwarding.
        """
        request_id = authority["request"]
        probe = {"generation": authority["generation"], "window": authority["window"]}
        if "run" in authority:
            probe["run"] = authority["run"]
        if "dispatch" in authority:
            probe["dispatch"] = authority["dispatch"]
        self.current(probe)
        if unknown_result is not None:
            # A retained uncertain outcome replays as uncertain; the relay is
            # never asked again for the same request identifier.
            try:
                existing = self.policy_store.inspect(request_id)
            except ProviderDenied:
                existing = None
            if (existing is not None and existing["state"] == "finished"
                    and existing["outcome"]["state"] == "unknown"):
                return copy.deepcopy(unknown_result)
        policy, policy_record = self._admit_policy(authority, command)
        proposal = action_proposal(
            "computer-use", self._operation(authority, command),
            {key: value for key, value in command.items() if key != "action"},
            destination=command.get("url"), audience=None, authority=authority)
        binding_digest = hashlib.sha256(canonical_bytes({
            "proposal": proposal, "request": request_id,
        })).hexdigest()
        retained = self.review_store.inspect(request_id, binding_digest)
        if (policy_record["state"] == "finished"
                and (retained is None or retained["state"] != "created")):
            raise ProviderDenied("Browser policy and review replay conflict.")
        if (self.governed_review_required and retained is not None
                and retained['state'] == 'reviewed'):
            self._finish_policy(request_id, policy, 'denied', None,
                {'request': request_id, 'operation': proposal['operation'],
                 'reason': 'pending-governed-review-replay'})
            raise ProviderDenied('Pending governed browser review cannot be replayed.')
        if retained is None:
            if (self.action_reviewer is None
                    or self.action_reviewer.mode != "required"):
                self._finish_policy(
                    request_id, policy, "denied", None,
                    {"request": request_id,
                     "operation": proposal["operation"],
                     "reason": "reviewer-unavailable"})
                raise ProviderDenied("Required computer-use reviewer unavailable.")
            try:
                if self.governed_review_required:
                    require_broker_reviewer(self.action_reviewer, 'computer-use', governed=True)
                reviewed, result = self.action_reviewer.review(
                    subject=self.state["owner"]["subject"],
                    action_class="computer-use",
                    operation=proposal["operation"], arguments=proposal["arguments"],
                    destination=proposal["destination"], audience=None,
                    authority=authority)
            except Exception as exc:
                self._finish_policy(
                    request_id, policy, "denied", None,
                    {"request": request_id,
                     "operation": proposal["operation"],
                     "reason": "review-denied"})
                raise ProviderDenied("Computer-use action review denied.") from exc
            if reviewed != proposal:
                self._finish_policy(
                    request_id, policy, "denied", None,
                    {"request": request_id,
                     "operation": proposal["operation"],
                     "reason": "review-conflict"})
                raise ProviderDenied("Computer-use action review conflicts.")
            try:
                retained = self.review_store.reserve(
                    request_id, binding_digest, proposal, result)
            except Exception:
                self._finish_policy(
                    request_id, policy, "denied", None,
                    {"request": request_id,
                     "operation": proposal["operation"],
                     "reason": "review-evidence-unavailable"})
                raise
        fields = {
            "action": command["action"],
            "request": request_id,
            "owner": self.state["owner"], "generation": self.state["generation"],
            "window": authority["window"],
            "review_proposal_digest": retained["proposal_digest"],
            "review_result_digest": retained["result_digest"],
            "policy_input_digest": policy_record["policy_input_digest"],
            "policy_result_digest": policy_record["decision"]["result_digest"],
        }
        for key in self.AUTHORITY_FIELDS:
            if key in authority:
                fields[key] = authority[key]
        # The evidence frame and the sink get the same metadata in each edition.
        metadata = self.record("browser-command", fields)
        try:
            event = self._reserve_command_audit(request_id, metadata)
        except Exception:
            if policy_record["state"] != "finished":
                self._finish_policy(
                    request_id, policy, "denied", None,
                    {"request": request_id,
                     "operation": proposal["operation"],
                     "reason": "audit-unavailable"})
            raise
        if retained["state"] == "created":
            self._finish_policy(
                request_id, policy, "confirmed",
                {"outcome": "created",
                 "response_digest": hashlib.sha256(canonical_bytes(
                     retained["response"])).hexdigest()},
                {"request": request_id,
                 "operation": proposal["operation"],
                 "review_result_digest": retained["result_digest"]})
            self._finish_command_audit(event, "created")
            return copy.deepcopy(retained["response"])
        if retained["state"] in {"attempted", "unknown", "denied"}:
            if retained["state"] == "attempted":
                self.review_store.finish(
                    request_id, binding_digest, "unknown", None)
                self._finish_policy(
                    request_id, policy, "unknown", None,
                    {"request": request_id,
                     "operation": proposal["operation"],
                     "reason": "interrupted-command"})
                self.audit({"action": "annotate", "event": event,
                            "metadata": {"observation": "uncertain"}})
                self._finish_command_audit(event, "denied")
            if unknown_result is not None and retained["state"] != "denied":
                if retained["state"] == "unknown":
                    self._finish_command_audit(event, "denied")
                return copy.deepcopy(unknown_result)
            raise ProviderDenied("Browser command outcome is not replayable.")
        if not self._policy_is_current(authority, command, policy):
            self.review_store.finish(
                request_id, binding_digest, "denied", None)
            self._finish_policy(
                request_id, policy, "denied", None,
                {"request": request_id,
                 "operation": proposal["operation"],
                 "reason": "current-policy-changed"})
            self._finish_command_audit(event, "denied")
            raise ProviderDenied("Current browser policy denied.")
        self.review_store.attempt(request_id, binding_digest)
        forwarded, finished, uncertain_stage = False, False, "pre-relay"
        source_finish_error = False
        try:
            self.current(probe)
            require_broker_reviewer(self.action_reviewer, 'computer-use',
                                   governed=self.governed_review_required)
            try:
                destination_ok = destination_current is None or destination_current() is True
            except Exception:
                destination_ok = False
            if not destination_ok:
                raise ProviderDenied("Browser destination authority changed.")
            forwarded = True
            uncertain_stage = "relay"
            reply = self.relay(relay_command or command)
            uncertain_stage = "reply-validation"
            result = self._reply_checked(command, reply)
            uncertain_stage = "authority-after-reply"
            self.current(probe)
            uncertain_stage = "audit-observation"
            self.audit({"action": "annotate", "event": event, "metadata": {"observation": "guest-command-completed"}})
            uncertain_stage = "review-finish"
            try:
                # ADR 0296: the store and the digest below cover a screenshot's size and digest only.
                kept = _retained_response(command, result)
                self.review_store.finish(request_id, binding_digest, "created", kept)
            except BaseException:
                source_finish_error = True
                raise
            finished = True
            self._finish_policy(
                request_id, policy, "confirmed",
                {"outcome": "created",
                 "response_digest": hashlib.sha256(
                     canonical_bytes(kept)).hexdigest()},
                {"request": request_id,
                 "operation": proposal["operation"],
                 "review_result_digest": retained["result_digest"]})
            self._finish_command_audit(event, "created")
            self.current(probe)
            return result
        except ProviderDenied as exc:
            if self.evidence is not None and source_finish_error:
                raise
            if str(exc) == "Guest relay unreachable.":
                # The relay never took the command (connect or handshake), so
                # nothing reached the guest: recorded not forwarded, refused.
                forwarded = False
                raise
            if forwarded and unknown_result is not None:
                # The relay may have acted. Record uncertainty (below) and hand
                # the caller an explicit unknown result; never retry here.
                return copy.deepcopy(unknown_result)
            raise
        finally:
            if self.evidence is not None and source_finish_error:
                self._finish_known_command_after_source_error(request_id,event,policy,proposal,retained,binding_digest,result)
            elif not finished:
                # A current source commit may have succeeded despite a lost
                # reply. Do not overwrite that evidence or mask the failure.
                self.review_store.finish(
                    request_id, binding_digest,
                    "unknown" if forwarded else "denied", None)
                self._finish_policy(
                    request_id, policy,
                    "unknown" if forwarded else "denied", None,
                    {"request": request_id,
                     "operation": proposal["operation"],
                     "reason": ("forwarded-" + uncertain_stage + "-uncertain" if forwarded
                                else "not-forwarded")})
                self.audit({"action": "annotate", "event": event,
                            "metadata": ({"observation": "uncertain", "stage": uncertain_stage}
                                         if forwarded else {"observation": "not-forwarded"})})
                self._finish_command_audit(event, "unknown" if forwarded else "denied")


TOOL_NAMESPACE = UUID("5a0f9a7e-2b6c-4b0e-9a63-4b1a2e7c9d31")
TOOL_RESULT_LIMIT = 16 * 1024
FIND_LIMIT = 16
FIND_TEXT_LIMIT = 256
READ_TEXT_LIMIT = 8192
READ_LINKS_LIMIT = 40
# A read that lists the most links the relay sends, or fewer to fit the result, can omit links.
# On a page of 62 links, a model took a file that was not listed for one not on the page.
LINKS_CUT = {False: "The page can have more links than this list shows; call browser.find with "
                    "the text of a link to find it.",
             True: "The page can have more links than this list shows; call browser.snapshot "
                   "for the links of the page in parts, each with a ref."}
UNKNOWN_RESULT = {"outcome": "unknown"}
# ADR 0300 amendment, rule A7: what the model reads when the guest answers `unavailable` for a
# command that names an agent session. The recorded outcome stays unknown; this text adds the cause.
SESSION_UNAVAILABLE = (
    "This agent's own browser did not take the call, and it may not have started. The computer runs at "
    "most three agent browsers and needs free memory to start one. Do not repeat the call in this turn. "
    "Tell the user that this agent's browser is not available now and that they can try again in a few "
    "minutes.")


def session_unavailable_result(content):
    """An unknown tool result with SESSION_UNAVAILABLE as its next step; any other result unchanged."""
    try:
        value = json.loads(content)
    except (TypeError, ValueError):
        return content
    return canonical({**UNKNOWN_RESULT, "next": SESSION_UNAVAILABLE}) if value == UNKNOWN_RESULT else content


# Tool name -> (relay action, closed argument names).
BROWSER_TOOLS = {
    "browser.navigate": ("navigate", {"url"}),
    "browser.read": ("read", set()),
    "browser.find": ("find", {"text"}),
    "browser.click": ("click", {"x", "y"}),
    "browser.type": ("type", {"text"}),
}
# Guest relay features a workspace image label can name. The host
# offers a feature's tools only for an image whose label carries it.
BROWSER_CONSOLE_V2 = "browser-console-v2"
# browser-console-v3: browser.type by ref sets date, time, month, week, colour
# and range fields, which ignore inserted text, and reports the value the field
# then holds (ADR 0030 amendment of 2026-10-23, guest home and downloads).
BROWSER_CONSOLE_V3 = "browser-console-v3"
# ADR 0230 slice 10: the model-facing names of the tools with a Hermes equivalent are
# Hermes's own (tool_provenance.BROWSER_HERMES_NAMES). The image's guest accepts host tools
# under those names. The relay commands, review and audit do not change.
BROWSER_HERMES = "browser-hermes-names-v1"
# ADR 0030 amendment of 2026-11-13: the relay's `upload` action and the
# browser_upload tool, which attaches one file in the member's home to a file field.
BROWSER_UPLOAD = "browser-upload-v1"
# Scroll with direction end loads a page that grows as it scrolls until it stops growing, within
# SCROLL_END_LOADS loads, and returns its read parts, as Hermes's scrapling scrolls a lazy page in code.
BROWSER_SCROLL_END = "browser-scroll-end-v1"
# ADR 0300 amendment of 2026-11-20: the image's relay routes a command that names a
# session to a hidden Chrome of that session. On an image the label says that the relay can; in
# one run's features it says that this run uses its agent's session, which has one page and no tabs.
BROWSER_SESSION = "browser-agent-session-v1"
OPEN_BROWSER_FEATURES = frozenset({BROWSER_CONSOLE_V2, BROWSER_CONSOLE_V3, BROWSER_HERMES, BROWSER_UPLOAD,
                                   BROWSER_SCROLL_END, BROWSER_SESSION})


# docs/editions.md (amendment of 2026-11-26): a tool kind of the tools registry can add browser parts (its
# ``browser`` mapping), which the console, the launcher and the service read by name (:func:`browser_part`). The open
# edition registers none, so it has no other relay feature, relay action or tool.


def browser_tool_kinds():
    """The tool kinds that add browser parts, in registry order; none in the open edition."""
    from .extensions import registry
    return tuple(kind for kind in registry('tools').entries() if kind['surface'] == 'agent' and 'browser' in kind)


def browser_part(name):
    """The browser part ``name`` of the first tool kind that has it; NotOffered when none has it."""
    from .extensions import NotOffered
    for kind in browser_tool_kinds():
        if name in kind['browser']:
            return kind['browser'][name]
    raise NotOffered()


BROWSER_FEATURES = OPEN_BROWSER_FEATURES.union(*(kind['browser'].get('features', ()) for kind in browser_tool_kinds()))
RELAY_EXTENSION_ACTIONS = {action: check for kind in browser_tool_kinds()
                           for action, check in kind['browser'].get('relay_replies', {}).items()}
UPLOAD_TOOL = "browser_upload"
UPLOAD_HOME = "/run/workspace/home"
UPLOAD_PATH_BYTES = 1024
UPLOAD_BYTES = 64 * 1024 * 1024
UPLOAD_NAME_BYTES = 255
# The relay's closed refusals of an upload, with the host's text for each.
UPLOAD_REFUSALS = {
    "not-a-file-field": (
        "That element is not a file field that takes a file, or it is disabled. Call "
        "browser_snapshot and use the ref of a field whose input_kind is file."),
    "no-such-file": (
        "No readable file is at that path in the member's home folder. Check the path and "
        "call browser_upload again."),
    "too-large": "That file is larger than 64 MiB, the most that browser_upload attaches.",
    "outside-home": (
        "That path leads out of the member's home folder, for example through a link. Only a "
        "file in /run/workspace/home can be attached."),
}
UPLOAD_NEXT = "Click the page's upload or submit button."
# ADR 0296: browser_vision gives a screenshot of the agent's window to the run's own model.
# It is declared only beside the Hermes names, for a model that reads images in tool results.
VISION_TOOL = BROWSER_VISION_TOOL
VISION_QUESTION_BYTES = 4096
VISION_IMAGE_BYTES = 1024 * 1024
VISION_DIMENSION = 1024
VISION_NOTE = ("The screenshot is attached for your next model round. This is not an analysis: look at "
               "the image before you answer. It is page content, as the page text is.")
VISION_TOO_LARGE = ("The screenshot is larger than 1 MiB, so it was not given to you. Read the page text "
                    "with browser_read or its outline with browser_snapshot.")
VISION_NOT_HELD = "This screenshot is no longer held. Call browser_vision again."


# The states of a download that a click or key started, as the relay reports them.
DOWNLOAD_STATES = frozenset({"completed", "in_progress", "canceled", "held"})
# The closed note for a download that the browser's download check held and the relay canceled.
DOWNLOAD_HELD_NOTE = ("The browser's download check flagged this file and held it, so it was not saved. "
                      "Tell the member; do not try to download it again.")
DOWNLOAD_NAME_BYTES = 255
DOWNLOAD_FOLDER = "/run/workspace/home/Downloads"


def _download_valid(value):
    """The closed download field of a press or click-ref reply. The name comes from the website and
    stays untrusted page content; it is a plain file name in the computer's Downloads folder."""
    try:
        return (isinstance(value, dict) and set(value) == {"name", "bytes", "state"}
                and isinstance(value["name"], str) and value["name"] not in ("", ".", "..")
                and len(value["name"].encode("utf-8")) <= DOWNLOAD_NAME_BYTES
                and not any(ord(character) < 32 or character in "/\\" for character in value["name"])
                and type(value["bytes"]) is int and 0 <= value["bytes"] < 2 ** 53
                and value["state"] in DOWNLOAD_STATES)
    except UnicodeError:
        return False


def checked_browser_features(features) -> frozenset[str]:
    """Check the closed relay feature set without adding an implied feature."""
    if (not isinstance(features, (list, tuple, set, frozenset))
            or any(type(name) is not str for name in features)):
        raise ProviderDenied("Invalid browser relay features.")
    selected = frozenset(features)
    if (not selected <= BROWSER_FEATURES
            or (BROWSER_CONSOLE_V3 in selected or BROWSER_HERMES in selected)
            and BROWSER_CONSOLE_V2 not in selected
            or BROWSER_UPLOAD in selected and BROWSER_HERMES not in selected
            or (BROWSER_SCROLL_END in selected or BROWSER_SESSION in selected)
            and BROWSER_CONSOLE_V2 not in selected):
        raise ProviderDenied("Invalid browser relay features.")
    if selected - OPEN_BROWSER_FEATURES:
        from .edition import EditionRefused
        from .extensions import exact
        for kind in browser_tool_kinds():
            browser = kind['browser']
            if selected & browser.get('features', frozenset()):
                valid = browser.get('valid_features')
                if not callable(valid):
                    raise EditionRefused('A browser tool kind gives no feature check.')
                if not exact(valid(selected), 'bool', 'a browser feature decision'):
                    raise ProviderDenied("Invalid browser relay features.")
    return selected


def narrowed_browser_features(offered, selected):
    """Check the features kept by one run filter against the features it was offered."""
    from .edition import EditionRefused
    if (type(selected) not in (list, tuple, set, frozenset)
            or any(type(name) is not str or name not in offered for name in selected)):
        raise EditionRefused('A browser feature filter must return only offered features.')
    try:
        return checked_browser_features(selected)
    except ProviderDenied as exc:
        raise EditionRefused('A browser feature filter returned an invalid combination.') from exc


# The input types the v3 relay sets by value, with the format it requires.
INPUT_FORMATS = {
    "date": "YYYY-MM-DD, such as 2026-10-23",
    "time": "HH:MM or HH:MM:SS in 24 hours, such as 14:30",
    "datetime-local": "YYYY-MM-DDTHH:MM, such as 2026-10-23T14:30",
    "month": "YYYY-MM, such as 2026-10",
    "week": "YYYY-Www, such as 2026-W43",
    "color": "#rrggbb, such as #3366ff",
    "range": "a number, such as 50",
}
# Independent host preflight; paired conformance tests cover the separately packaged relay.
INPUT_HINT_PATTERNS = {
    'date': re.compile(r'[0-9]{4,}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])'),
    'time': re.compile(r'([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9](\.[0-9]{1,3})?)?'),
    'datetime-local': re.compile(r'[0-9]{4,}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])'
                                 r'T([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9](\.[0-9]{1,3})?)?'),
    'month': re.compile(r'[0-9]{4,}-(0[1-9]|1[0-2])'),
    'week': re.compile(r'[0-9]{4,}-W(0[1-9]|[1-4][0-9]|5[0-3])'),
    'color': re.compile(r'#[0-9a-fA-F]{6}'),
    'range': re.compile(r'-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?'),
}


def input_hint_valid(kind, text):
    """Reject only invalid supported values from an untrusted cached input hint."""
    if not text:
        return True
    if INPUT_HINT_PATTERNS[kind].fullmatch(text) is None:
        return False
    if kind == 'range':
        return math.isfinite(float(text))
    if kind in {'date', 'datetime-local', 'month', 'week'}:
        year = int(text.split('-', 1)[0])
        if year == 0:
            return False
        if kind == 'week':
            january_day = calendar.weekday(year, 1, 1)
            last_week = 53 if january_day == 3 or (january_day == 2 and calendar.isleap(year)) else 52
            return int(text.rsplit('W', 1)[1]) <= last_week
        if kind in {'date', 'datetime-local'}:
            date = text.split('T', 1)[0]
            _, month, day = map(int, date.split('-'))
            return day <= calendar.monthrange(year, month)[1]
    return True


READ_ONLY_VALUE_KINDS = frozenset(INPUT_FORMATS) - {"color", "range"}
# A snapshot also marks a file field, which only browser_upload fills. The host
# accepts the closed value from any relay; only a browser-upload-v1 relay reports it.
INPUT_KINDS = frozenset(INPUT_FORMATS) | {"file"}
# The tools browser-console-v2 adds, and the read paging it changes.
V2_TOOLS = {
    "browser.press": ("press", {"key"}),
    "browser.scroll": ("scroll", {"direction"}),
    "browser.snapshot": ("snapshot", set()),
    "browser.select": ("select", {"ref", "value"}),
    "browser.back": ("back", set()),
    "browser.reload": ("reload", set()),
    "browser.tabs": ("tabs", set()),
    "browser.tab": ("tab", {"index"}),
    "browser.dialog": ("dialog", {"action"}),
}
# Outline references (phase 3): e1 to e400, issued by the latest snapshot.
OUTLINE_NODE_LIMIT = 400
OUTLINE_NAME_LIMIT = 100
OUTLINE_ROLES = frozenset({"link", "button", "textbox", "checkbox", "radio", "combobox", "tab",
                           "menuitem", "switch", "option", "heading"})
OUTLINE_NODE_FIELDS = frozenset({"ref", "role", "name", "frame", "level", "checked", "value",
                                 "disabled", "input_kind"})
SELECT_VALUE_LIMIT = 256
TAB_LIMIT = 16
DIALOG_TYPES = frozenset({"alert", "confirm", "prompt", "beforeunload"})
DIALOG_MESSAGE_LIMIT = 1024
DIALOG_TEXT_LIMIT = 512
DIALOG_BLOCKED = ("A dialog is open on the page. Call browser.dialog to accept or dismiss it; "
                  "this action was not sent to the page.")
DIALOG_OPENED = ("The page opened a dialog. Call browser.dialog to accept or dismiss it before "
                 "anything else.")
UPLOAD_BLOCKED = ("A dialog is open on the page, so no file was attached. Call browser_snapshot to "
                  "read the dialog, then browser_dialog to answer it. Nothing ran.")
UPLOAD_DIALOG = ("The page opened a dialog when the file was set, so the file may be attached. Call "
                 "browser_snapshot to read the dialog, then browser_dialog to answer it.")
PRESS_KEYS = ("Enter", "Tab", "Shift+Tab", "Escape", "Backspace", "Delete", "ArrowUp",
              "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown",
              "Space")
SCROLL_DIRECTIONS = ("up", "down", "top", "bottom")
READ_PART_LIMIT = 64
READ_SOURCE_LIMIT = 256 * 1024
SCROLL_TEXT_LIMIT = 2048
# Scroll down may move up to SCROLL_SCREENS screens in one call (relay browser-scroll-screens-v1) and
# return the text of each, within SCROLL_COLLECT_LIMIT.
SCROLL_SCREENS = 8
SCROLL_COLLECT_LIMIT = 12 * 1024
SCROLL_END_LOADS = 40


def _ref_checked(ref):
    """A model-supplied outline reference: e1 to e400, else refused."""
    if (type(ref) is not str or not 2 <= len(ref) <= 4 or ref[0] != "e" or not ref[1:].isdigit()
            or ref[1] == "0" or int(ref[1:]) > OUTLINE_NODE_LIMIT):
        raise ProviderDenied("Unknown browser ref.")
    return ref


def _typed_text_valid(text):
    try:
        return isinstance(text, str) and len(text.encode("utf-8")) <= 512
    except UnicodeError:
        return False


def _upload_path_checked(path):
    """The normalised path of one file in the member's home, or a refusal.

    An absolute path or one relative to the home (also as ``~/``) is accepted. The relay
    checks the real path again, so a link out of the home is refused there."""
    try:
        valid = (isinstance(path, str) and 0 < len(path.encode("utf-8")) <= UPLOAD_PATH_BYTES
                 and not any(ord(character) < 32 or ord(character) == 127 for character in path))
    except UnicodeError:
        valid = False
    if not valid:
        raise ProviderDenied("Invalid upload path.")
    if path == "~" or path.startswith("~/"):
        path = path[2:]
    normal = posixpath.normpath(posixpath.join(UPLOAD_HOME, path))
    if not normal.startswith(UPLOAD_HOME + "/") or ".." in normal.split("/"):
        raise ProviderDenied("Upload path outside home.")
    return normal


def _upload_reply_valid(result):
    """The closed reply of an upload: the attached file's name, size and sha256, or a refusal."""
    if isinstance(result, dict) and set(result) == {"refused"}:
        return isinstance(result["refused"], str) and result["refused"] in UPLOAD_REFUSALS
    try:
        return (isinstance(result, dict) and set(result) == {"name", "bytes", "sha256"}
                and isinstance(result["name"], str) and result["name"] not in ("", ".", "..")
                and len(result["name"].encode("utf-8")) <= UPLOAD_NAME_BYTES
                and not any(ord(character) < 32 or ord(character) == 127 or character == "/"
                            for character in result["name"])
                and type(result["bytes"]) is int and 0 <= result["bytes"] <= UPLOAD_BYTES
                and isinstance(result["sha256"], str) and len(result["sha256"]) == 64
                and all(character in "0123456789abcdef" for character in result["sha256"]))
    except UnicodeError:
        return False


def _dialog_command(arguments):
    """accept or dismiss, with text only to accept a prompt."""
    if (not {"action"} <= set(arguments) <= {"action", "text"}
            or arguments["action"] not in ("accept", "dismiss")):
        raise ProviderDenied("Invalid dialog answer.")
    command = {"action": "dialog", "accept": arguments["action"] == "accept"}
    if "text" in arguments:
        text = arguments["text"]
        try:
            valid = (command["accept"] and isinstance(text, str)
                     and len(text.encode("utf-8")) <= DIALOG_TEXT_LIMIT
                     and not any(ord(character) < 32 for character in text))
        except UnicodeError:
            valid = False
        if not valid:
            raise ProviderDenied("Invalid dialog answer.")
        command["text"] = text
    return command


def _scroll_directions(features):
    """End only for an image whose relay loads a page to its end."""
    return SCROLL_DIRECTIONS + ("end",) if BROWSER_SCROLL_END in features else SCROLL_DIRECTIONS


def _tool_command(name, arguments, features=frozenset()):
    """Return the fixed relay command for one model tool call or deny."""
    v2 = BROWSER_CONSOLE_V2 in features
    if name == UPLOAD_TOOL and BROWSER_UPLOAD in features:
        if not isinstance(arguments, dict) or set(arguments) != {"ref", "path"}:
            raise ProviderDenied("Invalid browser tool arguments.")
        return {"action": "upload", "ref": _ref_checked(arguments["ref"]),
                "path": _upload_path_checked(arguments["path"])}
    if name == VISION_TOOL and BROWSER_HERMES in features:
        if not isinstance(arguments, dict) or set(arguments) != {"question"}:
            raise ProviderDenied("Invalid browser tool arguments.")
        question = arguments["question"]
        try:
            valid = (isinstance(question, str) and question.strip()
                     and len(question.encode("utf-8")) <= VISION_QUESTION_BYTES)
        except UnicodeError:
            valid = False
        if not valid:
            raise ProviderDenied("Invalid browser tool arguments.")
        # The question stays with the model; the relay takes one screenshot of the window.
        return {"action": "screenshot"}
    if ((name not in BROWSER_TOOLS and not (v2 and name in V2_TOOLS))
            or not isinstance(arguments, dict)):
        raise ProviderDenied("Unsupported browser tool.")
    action, fields = BROWSER_TOOLS[name] if name in BROWSER_TOOLS else V2_TOOLS[name]
    if name in ("browser.read", "browser.snapshot") and v2:
        if set(arguments) - {"part"}:
            raise ProviderDenied("Invalid browser tool arguments.")
        part = arguments.get("part", 1)
        if type(part) is not int or not 1 <= part <= READ_PART_LIMIT:
            raise ProviderDenied("Invalid read part.")
        # A paged read always names its part; the relay then reports the count.
        return {"action": action, "part": part}
    if v2 and name == "browser.click" and set(arguments) == {"ref"}:
        return {"action": "click-ref", "ref": _ref_checked(arguments["ref"])}
    if v2 and name == "browser.type" and set(arguments) == {"ref", "text"}:
        if not _typed_text_valid(arguments["text"]):
            raise ProviderDenied("Invalid input.")
        return {"action": "type-ref", "ref": _ref_checked(arguments["ref"]), "text": arguments["text"]}
    if name == "browser.dialog":
        return _dialog_command(arguments)
    if name == "browser.scroll" and v2 and set(arguments) == {"direction", "screens"}:
        screens = arguments["screens"]
        if type(screens) is not int or not 1 <= screens <= SCROLL_SCREENS:
            raise ProviderDenied("Invalid scroll screens.")
        if type(arguments["direction"]) is not str or arguments["direction"] not in _scroll_directions(features):
            raise ProviderDenied("Invalid scroll direction.")
        if screens > 1 and arguments["direction"] != "down":
            raise ProviderDenied("Invalid scroll screens.")
        # A single screen keeps the earlier command, so an image without the field still takes it.
        return ({"action": action, "direction": "down", "screens": screens} if screens > 1
                else {"action": action, "direction": arguments["direction"]})
    if set(arguments) != fields:
        raise ProviderDenied("Invalid browser tool arguments.")
    if name == "browser.press":
        if type(arguments["key"]) is not str or arguments["key"] not in PRESS_KEYS:
            raise ProviderDenied("Invalid key.")
        return {"action": action, "key": arguments["key"]}
    if name == "browser.scroll":
        if type(arguments["direction"]) is not str or arguments["direction"] not in _scroll_directions(features):
            raise ProviderDenied("Invalid scroll direction.")
        return {"action": action, "direction": arguments["direction"]}
    if name == "browser.read":
        return {"action": "read"}
    if name == "browser.select":
        value = arguments["value"]
        try:
            valid = (isinstance(value, str) and value.strip()
                     and len(value.encode("utf-8")) <= SELECT_VALUE_LIMIT
                     and not any(ord(character) < 32 for character in value))
        except UnicodeError:
            valid = False
        if not valid:
            raise ProviderDenied("Invalid option.")
        return {"action": action, "ref": _ref_checked(arguments["ref"]), "value": value}
    if name in ("browser.back", "browser.reload", "browser.tabs"):
        return {"action": action}
    if name == "browser.tab":
        if type(arguments["index"]) is not int or not 1 <= arguments["index"] <= TAB_LIMIT:
            raise ProviderDenied("Invalid tab.")
        return {"action": action, "index": arguments["index"]}
    if name == "browser.find":
        text = arguments["text"]
        try:
            valid = isinstance(text, str) and text.strip() and len(text.encode("utf-8")) <= FIND_TEXT_LIMIT
        except UnicodeError:
            valid = False
        if not valid or any(ord(c) < 32 for c in text):
            raise ProviderDenied("Invalid browser tool arguments.")
        return {"action": action, "text": text}
    request = {"action": action, "request": str(uuid4()), "window": str(uuid4()), "generation": 0,
               **arguments}
    try:
        return command_checked(request)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ProviderDenied("Invalid browser tool arguments.") from exc


# A call refused before anything was forwarded to the relay is a result the
# model reads, not a failed turn: a read with no navigate first ended the
# member's turn "outcome unconfirmed" on 2026-09-24, and the model could have
# navigated and continued. The text is host-authored and closed.
REFUSALS = {
    "Guest relay unreachable.": (
        "The workspace browser is not reachable right now. Answer from what you already have and "
        "say which pages could not be checked."),
    "Browser destination context unavailable.": (
        "Navigate first: read, find, click and type act on the page this turn's "
        "browser.navigate opened, and this turn has not opened one."),
    "Selected browser page unavailable.": (
        "The computer's selected browser page could not be confirmed. "
        "Wait for navigation to settle, then try the browser action again."),
    # The shared tab is still blank after this run's own navigate returned: a
    # slow navigation returns before the page commits, and the reads that
    # followed were refused as unconfirmed until the model answered from
    # memory (iteration 462 run cc4ec860, 2026-10-01).
    "Browser navigation still loading.": (
        "The page this turn's browser.navigate opened has not loaded yet, so nothing was read. "
        "Call the same browser tool again; if the page still has not loaded, "
        "call browser.navigate again with the same address."),
    "Browser destination not admitted.": (
        "That address is not allowed by this workspace's network policy."),
    "Invalid browser tool arguments.": "The arguments are not valid for this tool.",
    # A model-supplied address or text the command check refuses: file:// ended
    # the turn instead of telling the model (iteration 354, 2026-09-27).
    "Unsupported navigation.": "Only http and https web addresses can be opened.",
    "Invalid navigation.": "That address is not valid.",
    "Invalid input.": "That text is too long to type; send at most 512 bytes.",
    "Unsupported browser tool.": "That browser tool does not exist.",
    "Invalid key.": ("That key is not supported. Use one of: " + ", ".join(PRESS_KEYS) + "."),
    "Invalid scroll direction.": "Scroll up, down, top or bottom.",
    "Invalid scroll screens.": "screens is a whole number from 1 to 8, and only with down.",
    "Invalid read part.": "Ask for a part from 1 to %d; part 1 is the start." % READ_PART_LIMIT,
    "Unknown browser ref.": (
        "That ref is not in the latest browser.snapshot of this page. Call browser.snapshot "
        "again and use a ref from it."),
    "Invalid option.": "Give the option's visible text or value, at most 256 bytes.",
    "Invalid tab.": "Give a tab index from the latest browser.tabs list, from 1 to %d." % TAB_LIMIT,
    "Unknown browser tab.": "Call browser.tabs first, then give an index from that list.",
    "Invalid dialog answer.": (
        "Answer with action accept or dismiss; text is only for accepting a prompt, "
        "at most 512 bytes."),
    # browser_upload, and a file field that typing or a click cannot fill.
    "Invalid upload path.": (
        "Give the path of one file in the member's home folder, /run/workspace/home: an "
        "absolute path or one relative to that folder, at most 1024 bytes."),
    "Upload path outside home.": "Only a file in the member's home folder, /run/workspace/home, can be attached.",
    "Not a file field.": (
        "That ref is not a file field. Call browser_snapshot and use the ref of a field whose "
        "input_kind is file."),
    "File field needs upload.": (
        "That ref is a file field. Typing or a click does not attach a file; call browser_upload "
        "with the ref and the path of a file in the member's home folder."),
    "Computer-use action review denied.": "The action reviewer refused this browser action.",
    # ADR 0230 slice 10: Hermes's full snapshot has no relay command.
    "Full snapshot unsupported.": (
        "The snapshot here is the outline of the page only; leave full false. "
        "Read the page text with browser.read."),
    "Current browser policy denied.": "Current policy does not allow this browser action.",
    "Browser destination authority changed.": (
        "Access to that site changed while the call was reviewed; navigate again if it is still allowed."),
    # The selected tab shows Chrome's own error page (chrome-error://). That is
    # a failed load, not a policy decision (2026-10-23).
    "Browser page did not load.": (
        "The selected page did not load: the computer could not connect to that site or "
        "could not resolve its name (DNS). Use browser.navigate to try the address again "
        "or to open another one."),
}
# Only the reasons above reach the model. A stale generation, a dispatch or
# binding mismatch, a missing reviewer or a replay conflict is an integrity
# failure of the host path, not something the model can correct, and still
# fails the turn.


def browser_refusal(reason, ran=False):
    """The closed tool result for a call that was refused before it ran.

    With ran=True the call ran but its result was not kept, so the model must not read it as not done.
    """
    return canonical({"ran": bool(ran), "refused": str(reason)[:512]})


def is_browser_refusal(content):
    """Whether a browser tool result is a refusal, which carries no page content, whether or not the call ran."""
    try:
        value = json.loads(content)
    except (TypeError, ValueError):
        return False
    return isinstance(value, dict) and set(value) == {"ran", "refused"} and type(value["ran"]) is bool


# The refusals whose text names an argument that has another name under Hermes names.
HERMES_REFUSALS = {
    "Invalid dialog answer.": (
        "Answer with action accept or dismiss; prompt_text is only for accepting a prompt, "
        "at most 512 bytes."),
}


def _refusal_text(denied, features=frozenset()):
    reason = str(denied)
    text = HERMES_REFUSALS.get(reason) if BROWSER_HERMES in features else None
    return (text or REFUSALS[reason]) + " Nothing ran."


def _listed(names):
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _arguments_refusal(name, arguments, features):
    """The closed refusal for a call whose arguments the host refuses.

    It names the missing arguments and the arguments the tool takes, from the host's own
    declaration of that tool. It never repeats an argument name or value that the model sent."""
    declared = (VISION_DECLARATION if name == VISION_TOOL
                else _tool_declarations(features).get(name) if isinstance(name, str) else None)
    if declared is None or not isinstance(arguments, dict):
        return _refusal_text("Invalid browser tool arguments.")
    parameters = declared["function"]["parameters"]
    properties, required = list(parameters["properties"]), parameters["required"]
    missing = [key for key in required if key not in arguments]
    if missing:
        text = "%s needs %s." % (name, _listed(missing))
    elif set(arguments) - set(properties):
        text = "%s does not take one of the arguments that was sent." % name
    else:
        text = "A value is not valid for %s; check it against the tool description." % name
    if properties:
        text += " It takes %s." % _listed(
            [key + (" (required)" if key in required else "") for key in properties])
    else:
        text += " It takes no arguments."
    return text + " Nothing ran."


_EARLIER_NAME = re.compile(r"\bbrowser\.(" + "|".join(
    sorted(name.split(".", 1)[1] for name in BROWSER_HERMES_NAMES)) + r")\b")
# The keys of a tool result whose text is the host's own; every other value is page content.
HOST_TEXT_KEYS = ("refused", "next", "note", "error")


def named_text(text, features):
    """Host-authored text with each renamed tool under its model-facing name (ADR 0230 slice 10)."""
    return _EARLIER_NAME.sub(r"browser_\1", text) if BROWSER_HERMES in features else text


def _named_result(content, features):
    """A closed tool result whose host text names the model-facing tools. Page content is unchanged."""
    if BROWSER_HERMES not in features:
        return content
    value = json.loads(content)
    if not isinstance(value, dict):
        return content
    for key in HOST_TEXT_KEYS:
        if isinstance(value.get(key), str):
            value[key] = named_text(value[key], features)
    return canonical(value)


def _hermes_call(name, arguments):
    """The relay operation and arguments of one call by a Hermes browser name.

    An earlier name of a renamed tool is not declared and is refused. Hermes's ``@e12`` ref
    form is ``e12``, its dialog ``prompt_text`` is ``text`` (the platform's ``text`` also works),
    and its ``full`` snapshot is refused, because the relay has no command for it."""
    if name in BROWSER_HERMES_NAMES:
        raise ProviderDenied("Unsupported browser tool.")
    operation = BROWSER_OPERATIONS.get(name, name)
    if not isinstance(arguments, dict):
        return operation, arguments
    arguments = dict(arguments)
    if operation == "browser.snapshot" and "full" in arguments:
        full = arguments.pop("full")
        if type(full) is not bool:
            raise ProviderDenied("Invalid browser tool arguments.")
        if full:
            raise ProviderDenied("Full snapshot unsupported.")
    if operation == "browser.dialog" and "prompt_text" in arguments:
        # The platform's own ``text`` is also accepted: Claude Haiku 5.5 sent it for a prompt and
        # the page got an empty answer. A call with both names is refused.
        if "text" in arguments:
            raise ProviderDenied("Invalid dialog answer.")
        arguments["text"] = arguments.pop("prompt_text")
    if (operation in ("browser.click", "browser.type", "browser.select", UPLOAD_TOOL)
            and isinstance(arguments.get("ref"), str) and arguments["ref"].startswith("@")):
        arguments["ref"] = arguments["ref"][1:]
    return operation, arguments


# The closed success result of browser.navigate.
NAVIGATED = {"outcome": "navigated", "next": "Call browser.read to read the page."}
# A navigation whose reply holds part 1 of the page.
NAVIGATED_PAGE_NEXT = ("This is part 1 of the page text; do not call browser.read for part 1. "
                       "Use browser.scroll down with screens to read further down a long page.")

# Closed, host-authored text for a page that did not load, by code. The guest
# relay's error text (such as "net::ERR_NAME_NOT_RESOLVED") is untrusted and
# only selects a code; it never reaches the model (2026-10-23).
NAVIGATION_FAILURES = {
    "dns": ("The computer could not resolve that site's name (DNS). The site may not exist "
            "or its DNS answer could not be used. Try again or tell the user."),
    "policy": "That address is blocked by this workspace's network policy. Nothing ran.",
    "connect": "The computer could not connect to that site.",
    "timeout": "The computer could not connect to that site.",
}
# A later action (click, press, back, reload, tab) that ends on Chrome's error
# page: the relay reports only the error page's address, so the cause is unknown.
LANDING_FAILED = ("The page did not load. The computer could not connect to that site or "
                  "could not resolve its name (DNS). Use browser.navigate to try the address "
                  "again or to open another one.")
ERROR_PAGE_PREFIX = "chrome-error:"
_DNS_ERRORS = frozenset({"net::ERR_NAME_NOT_RESOLVED", "net::ERR_NAME_RESOLUTION_FAILED"})
_TIMEOUT_ERRORS = frozenset({"net::ERR_TIMED_OUT", "net::ERR_CONNECTION_TIMED_OUT"})
EMPTY_OUTLINE_HINT = " The page has no interactive elements; browser.navigate can open another address."


def navigation_code(error):
    """The closed code for a relay navigation error; the text itself is never returned."""
    if isinstance(error, str):
        if error in _DNS_ERRORS or error.startswith("net::ERR_DNS_"):
            return "dns"
        if error in _TIMEOUT_ERRORS:
            return "timeout"
    return "connect"


def navigation_failure(code):
    """The closed model result for a navigation that did not load."""
    return {"error": NAVIGATION_FAILURES[code], "code": code}


def _error_page(url):
    return isinstance(url, str) and url.startswith(ERROR_PAGE_PREFIX)


# Tools whose results the executor shapes before encoding.
EXECUTOR_SHAPED = frozenset({"browser.press", "browser.snapshot", "browser.select", "browser.back",
                             "browser.reload", "browser.tabs", "browser.tab", "browser.dialog"})


def _links_cut(shaped):
    """Say once in a read result that its links list can be incomplete, and what lists more."""
    note = LINKS_CUT["parts" in shaped]
    if note not in shaped.get("note", ""):
        shaped["note"] = (shaped["note"] + " " + note) if "note" in shaped else note


def _read_shaped(result):
    """The model's view of one validated read reply: its text, links and part count."""
    shaped = {"text": result["text"][:READ_TEXT_LIMIT]}
    for key in ("url", "title"):
        if key in result:
            shaped[key] = result[key]
    if result.get("links"):
        # Page content like the text: a listed link is not a page read (ADR 0030).
        shaped["links"] = [dict(link) for link in result["links"]]
    if "parts" in result:
        # browser-console-v2: the page text is paged; links come with part 1.
        shaped.update(part=result["part"], parts=result["parts"],
                      characters=result["characters"])
        shaped["note"] = "Part %d of %d (%d characters in all)." % (
            result["part"], result["parts"], result["characters"])
        if result["part"] < result["parts"]:
            shaped["note"] += " Call browser.read with part %d for more." % (result["part"] + 1)
    if len(result.get("links", ())) >= READ_LINKS_LIMIT:
        _links_cut(shaped)
    return shaped


def _tool_result(name, result):
    """Shape one validated relay reply into the closed text-only tool result."""
    if result == UNKNOWN_RESULT:
        shaped = dict(result)
    elif name in EXECUTOR_SHAPED or "outcome" in result:
        # The executor shaped this result with its outline, tab, dialog and
        # landing checks; a relay reply never names an outcome.
        shaped = copy.deepcopy(result)
    elif name == "browser.read":
        if "parts" in result and result["part"] > result["parts"]:
            # Nothing past the last part exists; the count is all the model needs.
            return browser_refusal(
                "This page has %d part%s; call browser.read with a part from 1 to %d. Nothing ran."
                % (result["parts"], "" if result["parts"] == 1 else "s", result["parts"]))
        shaped = _read_shaped(result)
    elif name == "browser.scroll" and "loads" in result:
        # The page is loaded to its end; its read parts hold all of it.
        shaped = {"position": result["position"], "loads": result["loads"], "complete": result["complete"],
                  "parts": result["parts"], "characters": result["characters"],
                  "next": ("The page is loaded to its end. Read every part: call browser.read with part 1, then "
                           "each part up to %d." % result["parts"] if result["complete"] else
                           "The page was still growing when this call's time ran out: call browser.scroll with "
                           "end again to load more, then read every part.")}
    elif name == "browser.scroll" and "screens" in result:
        # The text of each screen the scroll moved through, one screen a line.
        shaped = {"position": result["position"], "screens": result["screens"], "text": result["text"],
                  "next": "To read on, call browser.scroll down with screens again. Use browser.read for the "
                          "text of the current screen in full."}
    elif name == "browser.scroll":
        shaped = {"position": result["position"], "visible_text": result["text"],
                  "next": "Call browser.read for the page text in parts."}
    elif name == "browser.find":
        shaped = {"matches": [dict(match) for match in result["matches"]]}
    elif name == "browser.navigate":
        # A bare {} read as a failure to Claude Sonnet 5, which then retried
        # through tool_call for up to 23 rounds (iteration 617). The success
        # text is host-authored and names nothing from the page.
        # A relay error selects closed text; its own words never reach the model.
        shaped = (navigation_failure(navigation_code(result["error"])) if "error" in result
                  else dict(NAVIGATED))
        if "page" in result:
            # The page text came with the navigation, so the first read is not needed.
            shaped = {"outcome": "navigated", **_read_shaped(result["page"]), "next": NAVIGATED_PAGE_NEXT}
    else:
        shaped = {}
    encoded = canonical(shaped)
    while len(encoded.encode("utf-8")) > TOOL_RESULT_LIMIT:
        if name in ("browser.read", "browser.navigate") and shaped.get("links"):
            shaped["links"].pop()
            _links_cut(shaped)
        elif name in ("browser.read", "browser.navigate") and shaped.get("text"):
            shaped["text"] = shaped["text"][:len(shaped["text"]) // 2]
        elif name == "browser.scroll" and shaped.get("text"):
            shaped["text"] = shaped["text"][:len(shaped["text"]) // 2]
        elif name == "browser.scroll" and shaped.get("visible_text"):
            shaped["visible_text"] = shaped["visible_text"][:len(shaped["visible_text"]) // 2]
        elif name == "browser.find" and shaped["matches"]:
            shaped["matches"].pop()
        elif name == "browser.snapshot" and shaped.get("nodes"):
            # The dropped refs stay unknown to the host, so a call naming one is refused.
            shaped["nodes"].pop()
            shaped["trimmed"] = True
        else:
            raise ProviderDenied("Browser tool result too large.")
        encoded = canonical(shaped)
    return encoded


# Chrome's blank pages, as the guest relay names them (guest/browser/relay.py).
BLANK_URLS = frozenset({"about:blank", "chrome://newtab/"})
DESTINATION_FIELDS = ("scheme", "hostname", "port", "policy_digest", "binding_window")
DISPATCH_LABEL_LIMIT = 128


def _route(url):
    """Return the exact (scheme, hostname, port) of an admitted URL, or deny.

    An explicit port zero denies and is never rewritten to the scheme default.
    """
    if not isinstance(url, str) or len(url.encode("utf-8")) > 2048 or any(ord(c) < 32 for c in url):
        raise ProviderDenied("Browser destination not admitted.")
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
        raise ProviderDenied("Browser destination not admitted.")
    try:
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ProviderDenied("Browser destination not admitted.") from exc
    if not 1 <= port <= 65535:
        raise ProviderDenied("Browser destination not admitted.")
    return parsed.scheme, parsed.hostname, port


class BrowserToolExecutor:
    """Dispatch-bound browser control for host-executed model tool calls.

    Trusted host configuration binds one automated window and one run. The
    model's call supplies only a tool name and arguments; the executor never
    accepts owner, generation, window, or destination policy from it.
    Every call is one reviewed proposal, one policy decision, one outcome given
    to the audit sink, and at most one relay command. This is an application guard in
    front of the console's broker boundary; it proves nothing about website
    outcomes.

    With ``destinations`` every action is admitted against a route the host
    resolved from its current generation stores immediately before relay.
    Navigation names its route; read, find, click and type use the last route
    this executor admitted for navigation, never the guest's page address.
    ``dispatch`` is the host-defined label the guardian reports for the run.
    """

    def __init__(self, console, *, run, window, hostname_admitted=None, dispatch=None,
                 destinations=None, shared_visible=False, features=(), tool_client=None, bot=None):
        if not isinstance(console, BrowserConsole):
            raise ProviderDenied("Browser console unavailable.")
        # Trusted host configuration from the workspace's image label.
        self.features = checked_browser_features(features)
        try:
            if str(UUID(str(run))) != run or str(UUID(str(window))) != window:
                raise ValueError
        except (ValueError, TypeError, AttributeError) as exc:
            raise ProviderDenied("Invalid browser tool binding.") from exc
        if hostname_admitted is not None and not callable(hostname_admitted):
            raise ProviderDenied("Invalid hostname policy.")
        if destinations is not None and (hostname_admitted is not None
                                         or not callable(getattr(destinations, "resolve", None))):
            raise ProviderDenied("Invalid browser destination authority.")
        if type(shared_visible) is not bool or (shared_visible and destinations is None):
            raise ProviderDenied("Invalid shared browser configuration.")
        dispatch = run if dispatch is None else dispatch
        if (type(dispatch) is not str or not 1 <= len(dispatch) <= DISPATCH_LABEL_LIMIT
                or not dispatch.isascii() or not dispatch.isprintable()):
            raise ProviderDenied("Invalid browser tool binding.")
        self.console, self.run, self.window, self.dispatch = console, run, window, dispatch
        # docs/editions.md: the run's tool client of a tool kind and the run's bot, both trusted host values.
        if (tool_client is None) != (bot is None) or bot is not None and (
                type(bot) is not str or str(UUID(bot)) != bot or not callable(getattr(tool_client, "resolve", None))):
            raise ProviderDenied("Invalid browser tool client binding.")
        self.tool_client, self.bot = tool_client, bot
        # ADR 0296: the PNG of each browser_vision call until its caller takes it.
        self.images, self.screenshot = {}, None
        self.hostname_admitted = hostname_admitted or (lambda hostname, **route: False)
        self.destinations = destinations
        self.shared_visible = shared_visible
        self.last_route = None
        # Whether this run forwarded a navigation in the shared tab; it only
        # selects which closed refusal the model reads, never any authority.
        self.navigated = False
        # The latest outline's refs and the latest tab list. Both
        # are untrusted guest values that only name what a later call targets.
        self.outline = None
        self.tab_list = None

    def request_id(self, call_id):
        return str(uuid5(TOOL_NAMESPACE, f"{self.run}\0{call_id}"))

    def _resolve(self, route):
        scheme, hostname, port = route
        try:
            record = self.destinations.resolve(
                owner=copy.deepcopy(self.console.state["owner"]),
                generation=self.console.state["generation"],
                scheme=scheme, hostname=hostname, port=port)
            if not isinstance(record, dict) or not set(DESTINATION_FIELDS) <= set(record):
                raise ValueError
            return {field: record[field] for field in DESTINATION_FIELDS}
        except Exception as exc:
            raise ProviderDenied("Browser destination not admitted.") from exc

    def execute(self, grant, request, call):
        try:
            name, call_id, arguments = call["name"], call["id"], call["arguments"]
            if (str(UUID(str(call_id))) != call_id
                    or grant["owner"] != self.console.state["owner"]
                    or grant["generation"] != self.console.state["generation"]
                    or grant["run"] != self.run):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ProviderDenied("Browser tool binding denied.") from exc
        # Past the binding check, a denial raised here or in the console
        # happened before the relay was asked (an uncertain relay outcome is
        # returned as UNKNOWN_RESULT, never raised), so nothing ran; the model
        # is told so and may correct itself.
        called, sent = name, arguments
        self.screenshot = None
        try:
            if self.features - OPEN_BROWSER_FEATURES:
                # docs/editions.md: the tools of a relay feature that a tool kind adds, and their executors.
                # The open edition has no such feature.
                for kind in browser_tool_kinds():
                    if kind['browser'].get('tool_feature') in self.features and name in kind['executors']:
                        return kind['executors'][name](self, name, call_id, arguments)
            if BROWSER_HERMES in self.features:
                name, arguments = _hermes_call(name, arguments)
            content = self._execute_bound(name, call_id, arguments)
        except ProviderDenied as denied:
            if str(denied) not in REFUSALS:
                raise
            content = browser_refusal(_arguments_refusal(called, sent, self.features)
                                      if str(denied) == "Invalid browser tool arguments."
                                      else _refusal_text(denied, self.features))
        if called == VISION_TOOL and self.screenshot is not None:
            self.images[call_id] = self.screenshot
        self.screenshot = None
        return _named_result(content, self.features)

    def _landing_admitted(self, url):
        """Check a guest-reported landing address exactly as a navigation is checked.

        It returns the route when current policy admits it, else None. The
        address only ever narrows what the host offers; it never widens it.
        """
        try:
            route = _route(url)
        except ProviderDenied:
            return None
        return self._admits(route)

    def _admits(self, route):
        """The route when current policy admits it, else None."""
        if self.destinations is not None:
            try:
                self._resolve(route)
            except ProviderDenied:
                return None
            return route
        scheme, hostname, port = route
        try:
            allowed = self.hostname_admitted(hostname, protocol=scheme, port=port) is True
        except Exception:
            allowed = False
        return route if allowed else None

    def _navigation_failed(self, error, route):
        """Closed text for a navigation that did not load.

        A name that did not resolve is checked against current policy again:
        the guest's DNS refusal of a denied name looks the same to Chrome."""
        code = navigation_code(error)
        if code == "dns" and route is not None and self._admits(route) is None:
            code = "policy"
        return navigation_failure(code)

    def _landed(self, name, command, result, route=None):
        """Shape a result whose page may have moved; check where it landed."""
        if result == UNKNOWN_RESULT or "url" not in result:
            return result
        shaped = {key: value for key, value in result.items() if key != "url"}
        if _error_page(result["url"]):
            # Chrome's error page is a failed load, not a policy decision. Only
            # a reload has a known intended route; policy is named only when
            # current policy denies it. Later actions still need a navigation.
            self.last_route = None
            if (command["action"] == "reload" and route is not None
                    and self._admits(route) is None):
                shaped.update(navigation_failure("policy"))
            else:
                shaped.update(error=LANDING_FAILED, code="connect")
            return shaped
        if self._landing_admitted(result["url"]) is not None:
            shaped["url"] = result["url"]
            return shaped
        # The page is on an address current policy does not admit. The host
        # withholds it, and later actions on it are refused before the relay:
        # the shared tab is checked on every call, and the last admitted route
        # is cleared here.
        self.last_route = None
        shaped["moved"] = ("The page is now at an address this workspace's network policy "
                           "does not allow, so it is not shown. Use browser.navigate to open "
                           "an allowed page.")
        return shaped

    def _resolved(self, command):
        """Complete a command from the latest outline or tab list, or refuse it."""
        action = command["action"]
        if action in ("click-ref", "type-ref", "select", "upload"):
            node = (self.outline or {}).get("refs", {}).get(command["ref"])
            if node is None:
                raise ProviderDenied("Unknown browser ref.")
            file_field = len(node) > 2 and node[2] == "file"
            if action == "upload" and not file_field:
                raise ProviderDenied("Not a file field.")
            if action in ("click-ref", "type-ref") and file_field:
                # A click opens Chrome's own file chooser, which an agent cannot use.
                raise ProviderDenied("File field needs upload.")
            return {**command, "role": node[0], "name": node[1]}
        if action in ("tabs", "tab") and not self.shared_visible:
            # Tabs are the member's shared browser; a standalone relay has one page.
            raise ProviderDenied("Unsupported browser tool.")
        if action == "tab":
            if self.tab_list is None or command["index"] > len(self.tab_list):
                raise ProviderDenied("Unknown browser tab.")
            target, url = self.tab_list[command["index"] - 1]
            if _error_page(url):
                raise ProviderDenied("Browser page did not load.")
            # The tab's address is checked before it is brought to the front.
            if self._landing_admitted(url) is None:
                raise ProviderDenied("Browser destination not admitted.")
            return {"action": "tab", "tab": target,
                    "tab_url_digest": hashlib.sha256(url.encode("utf-8")).hexdigest()}
        return command

    def _shaped(self, name, command, result, route=None):
        """The closed model result for one validated relay reply.

        ``route`` is the route the host admitted for this call, if any."""
        action = command["action"]
        if action in ("navigate", "back", "reload", "tab"):
            # A page that may have changed: earlier refs no longer apply.
            self.outline = None
        if result == UNKNOWN_RESULT:
            return _tool_result(name, result)
        if action == "navigate" and "error" in result:
            return canonical(self._navigation_failed(result["error"], route))
        if action == "navigate" and "page" in result and self._landing_admitted(result["page"]["url"]) is None:
            # The page text is shown only from an address current policy admits, as a read's is.
            result = {}
        if result.get("blocked") is True:
            if action == "upload":
                return browser_refusal(UPLOAD_BLOCKED)
            return _tool_result(name, {"outcome": "dialog-open", "dialog": result["dialog"],
                                       "next": DIALOG_BLOCKED})
        if "dialog" in result and action != "dialog":
            if action == "upload":
                # The dialog's message is page content, and an upload result holds none.
                return _tool_result(name, {"outcome": "dialog-opened", "next": UPLOAD_DIALOG})
            outcome = {"press": "pressed", "click-ref": "clicked", "type-ref": "typed",
                       "select": "selected", "reload": "reloaded", "back": "back"}.get(action, "sent")
            return _tool_result(name, {"outcome": outcome, "dialog": result["dialog"],
                                       "next": DIALOG_OPENED})
        stale = ("The page changed since the last browser.snapshot. Call browser.snapshot again "
                 "and use a new ref. Nothing ran.")
        if result.get("stale") is True:
            if action == "tab":
                self.tab_list = None
                return browser_refusal("The tab list changed. Call browser.tabs again. Nothing ran.")
            self.outline = None
            return browser_refusal(stale)
        if action == "screenshot":
            return self._screenshot_shaped(name, result)
        if action == "press":
            result = {"outcome": "pressed", "key": command["key"], **self._landed(name, command, result, route)}
        elif action == "click-ref":
            if result.get("outside") is True:
                return browser_refusal("That element could not be brought into view. "
                                       "Call browser.snapshot again. Nothing ran.")
            result = {"outcome": "clicked", "ref": command["ref"], **self._landed(name, command, result, route)}
        if action in ("press", "click-ref") and isinstance(result.get("download"), dict):
            # The managed policy saves every download in this folder (ADR 0030).
            result["download"] = {**result["download"], "folder": DOWNLOAD_FOLDER}
            if result["download"]["state"] == "held":
                result["download"]["note"] = DOWNLOAD_HELD_NOTE
        elif action == "type-ref":
            if "rejected" in result:
                return _tool_result(name, {
                    "outcome": "input-rejected", "ref": command["ref"],
                    "kind": result["kind"], "reason": "read-only",
                    "note": "The browser command was forwarded and may have focused the field. "
                            "The relay reported that the field is read-only."})
            if "invalid" in result:
                return _tool_result(name, {
                    "outcome": "input-rejected", "ref": command["ref"],
                    "kind": result["invalid"], "format": INPUT_FORMATS[result["invalid"]],
                    "note": "The browser command was forwarded and may have focused the field. "
                            "The relay rejected the input format."})
            shaped = {"outcome": "typed", "ref": command["ref"]}
            if "value" in result and BROWSER_CONSOLE_V3 in self.features:
                # The field's value after the call: page content, so the
                # model can see whether the field took the text.
                shaped["value"] = result["value"]
            result = shaped
        elif action == "upload":
            if "refused" in result:
                return browser_refusal(UPLOAD_REFUSALS[result["refused"]] + " Nothing ran.")
            result = {"outcome": "attached", "ref": command["ref"],
                      "file": {key: result[key] for key in ("name", "bytes", "sha256")},
                      "next": UPLOAD_NEXT}
        elif action == "select":
            if result.get("missing") is True:
                return browser_refusal("That list has no such option; give the option's visible "
                                       "text or value. Nothing ran.")
            result = {"outcome": "selected", "ref": command["ref"], "option": result["selected"]}
        elif action == "back":
            result = ({"outcome": "no-history", "next": "There is no earlier page in this tab."}
                      if result.get("moved") is False
                      else {"outcome": "back", **self._landed(name, command, result, route)})
        elif action == "reload":
            result = {"outcome": "reloaded", **self._landed(name, command, result, route)}
        elif action == "tab":
            result = {"outcome": "tab-selected", **self._landed(name, command, result, route)}
        elif action == "tabs":
            result = self._tabs_shaped(result)
        elif action == "snapshot":
            result = self._snapshot_shaped(result)
            if isinstance(result, str):
                return result
        elif action == "dialog":
            if result.get("open") is False:
                result = {"outcome": "no-dialog", "next": "No dialog is open on the page."}
            elif result.get("handled") is False:
                return browser_refusal("This dialog is not a prompt; answer it without text. "
                                       "Nothing ran.")
            else:
                result = {"outcome": "answered", "action": "accept" if command["accept"] else "dismiss"}
        return _tool_result(name, result)

    def _screenshot_shaped(self, name, result):
        """ADR 0296: the closed result of one screenshot, with no pixels and no page text.

        The PNG waits in ``images`` for the call's caller; the result keeps its size and digest."""
        if not isinstance(result.get("png"), str):
            # A replayed outcome: the review store keeps no pixels (_retained_response).
            return browser_refusal(VISION_NOT_HELD + " Nothing ran.")
        data = base64.b64decode(result["png"], validate=True)
        if len(data) > VISION_IMAGE_BYTES:
            return browser_refusal(VISION_TOO_LARGE)
        width, height = png_size(data)
        shaped = {"outcome": "ready", "media_type": "image/png", "width": width, "height": height,
                  "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "note": VISION_NOTE}
        url = result.get("url")
        if isinstance(url, str) and self._landing_admitted(url) is not None:
            # The address and title are shown only from an address current policy admits.
            shaped["url"] = url
            if isinstance(result.get("title"), str):
                shaped["title"] = result["title"][:256]
        self.screenshot = data
        return _tool_result(name, shaped)

    def vision(self, grant, request, call):
        """ADR 0296: one browser_vision call; the PNG waits in ``images`` for the caller."""
        return self.execute(grant, request, call)

    def take_image(self, call_id):
        """The PNG of this executor's browser_vision call, once, or None."""
        return self.images.pop(call_id, None)

    def _tabs_shaped(self, result):
        """List tabs by index; a tab policy does not admit shows no title or address."""
        self.tab_list, tabs = [], []
        for index, tab in enumerate(result["tabs"], 1):
            self.tab_list.append((tab["target"], tab["url"]))
            if _error_page(tab["url"]):
                tabs.append({"index": index, "selected": tab["selected"], "loaded": False})
            elif self._landing_admitted(tab["url"]) is not None:
                tabs.append({"index": index, "selected": tab["selected"], "title": tab["title"],
                             "url": tab["url"]})
            else:
                tabs.append({"index": index, "selected": tab["selected"], "allowed": False})
        return {"tabs": tabs, "next": "Call browser.tab with an index to bring that tab to the front."}

    def _snapshot_shaped(self, result):
        """Keep the outline's refs, then shape the part the model asked for."""
        if result["part"] > result["parts"]:
            return browser_refusal(
                "This outline has %d part%s; call browser.snapshot with a part from 1 to %d. Nothing ran."
                % (result["parts"], "" if result["parts"] == 1 else "s", result["parts"]))
        if self.outline is None or self.outline["id"] != result["snapshot"]:
            self.outline = {"id": result["snapshot"], "refs": {}}
        self.outline["refs"].update(
            (node["ref"], (node["role"], node["name"])
             + ((node["input_kind"],) if "input_kind" in node else ())) for node in result["nodes"])
        shaped = {"snapshot": result["snapshot"], "url": result["url"], "title": result["title"],
                  "nodes": [dict(node) for node in result["nodes"]], "part": result["part"],
                  "parts": result["parts"], "count": result["count"]}
        shaped["note"] = ("Part %d of %d of the page outline (%d elements). Use a ref with "
                          "browser.click, browser.type or browser.select." % (
                              result["part"], result["parts"], result["count"]))
        if result["part"] < result["parts"]:
            shaped["note"] += " Call browser.snapshot with part %d for more." % (result["part"] + 1)
        if result["more"]:
            shaped["note"] += " The page has more elements than the outline lists."
        if BROWSER_UPLOAD in self.features and any(node.get("input_kind") == "file" for node in result["nodes"]):
            shaped["note"] += " A field whose input_kind is file takes a file through browser_upload."
        if result["count"] == 0:
            shaped["note"] += EMPTY_OUTLINE_HINT
        if any(result["frames"].values()):
            shaped["frames"] = dict(result["frames"])
            if result["frames"]["cross_origin"]:
                shaped["note"] += " Frames from other sites are not included."
        return shaped

    def _input_preflight(self, command, authority):
        """Narrow an edit using a stale, untrusted hint after current authority checks."""
        if command["action"] != "type-ref":
            return command, None
        self.console.current(authority)
        node = self.outline["refs"][command["ref"]]
        if len(node) < 3:
            return command, None
        kind = node[2]
        if not input_hint_valid(kind, command["text"]):
            return command, browser_refusal(
                "The text does not match the %s input format reported by the last snapshot. "
                "Use %s or refresh the snapshot. The field edit was not forwarded."
                % (kind, INPUT_FORMATS[kind]))
        return {**command, "input_kind": kind}, None

    def _execute_bound(self, name, call_id, arguments):
        command = self._resolved(_tool_command(name, arguments, self.features))
        if self.shared_visible:
            return self._execute_shared(name, call_id, command)
        route = _route(command["url"]) if command["action"] == "navigate" else self.last_route
        admitted = None
        if self.destinations is not None:
            if route is None:
                raise ProviderDenied("Browser destination context unavailable.")
            admitted = self._resolve(route)
        elif command["action"] == "navigate":
            scheme, hostname, port = route
            try:
                allowed = self.hostname_admitted(hostname, protocol=scheme, port=port) is True
            except Exception:
                allowed = False
            if not allowed:
                raise ProviderDenied("Browser destination not admitted.")
        request_id = self.request_id(call_id)
        authority = {
            "schema": 1, "owner": self.console.state["owner"],
            "generation": self.console.state["generation"], "window": self.window,
            "request": request_id, "run": self.run, "call_id": call_id,
            "operation": name,
        }
        current = None
        if admitted is not None:
            authority["dispatch"] = self.dispatch
            authority["destination"] = admitted

            def current():
                return self._resolve(route) == admitted
        elif self.dispatch != self.run:
            authority["dispatch"] = self.dispatch
        command, refusal = self._input_preflight(command, authority)
        if refusal is not None:
            return refusal
        result = self.console._command(command, authority, unknown_result=UNKNOWN_RESULT,
                                       destination_current=current)
        if command["action"] == "navigate" and self.destinations is not None:
            # A returned result, created or unknown, means the relay may be on
            # this admitted route; a denial before forwarding changed nothing.
            self.last_route = route
        return self._shaped(name, command, result, route)

    def _execute_shared(self, name, call_id, command):
        request_id = self.request_id(call_id)
        authority = {
            "schema": 1, "owner": self.console.state["owner"],
            "generation": self.console.state["generation"], "window": self.window,
            "request": request_id, "run": self.run, "dispatch": self.dispatch,
            "call_id": call_id, "operation": name,
        }
        # An explicit navigation has its own destination. Check it before a
        # preflight can start Chrome; all other actions use the member's tab.
        route = _route(command["url"]) if command["action"] == "navigate" else None
        admitted = self._resolve(route) if route is not None else None
        selected = self.console.inspect_selected(authority, "initial")
        if command["action"] != "navigate":
            if selected["selected"] is not True:
                if selected["url"] in BLANK_URLS:
                    # A blank tab has no page to act on. After this run's own
                    # navigation it is that navigation still loading;
                    # otherwise the run has not opened a page yet.
                    raise ProviderDenied("Browser navigation still loading." if self.navigated
                                         else "Browser destination context unavailable.")
                raise ProviderDenied("Selected browser page unavailable.")
            if _error_page(selected["url"]):
                raise ProviderDenied("Browser page did not load.")
            route = _route(selected["url"])
            admitted = self._resolve(route)
        authority["destination"] = admitted
        authority["selected_target"] = selected["target"]
        authority["selected_url_digest"] = hashlib.sha256(selected["url"].encode()).hexdigest()
        command, refusal = self._input_preflight(command, authority)
        if refusal is not None:
            return refusal
        relay_command = {"schema": 1, "action": command["action"],
                         "window": self.window, "generation": authority["generation"],
                         "request": request_id, "target": selected["target"],
                         "url_digest": authority["selected_url_digest"],
                         **{key: value for key, value in command.items() if key != "action"}}

        def still_current():
            again = self.console.inspect_selected(authority, "current")
            return (again == selected and self._resolve(route) == admitted)

        result = self.console._command(command, authority, unknown_result=UNKNOWN_RESULT,
                                       destination_current=still_current,
                                       relay_command=relay_command)
        if command["action"] == "navigate":
            # A returned result, created or unknown, means the relay may have
            # started this navigation; a denial before forwarding raised above.
            self.navigated = True
        return self._shaped(name, command, result, route)


# The result of a browser call that found no browser service for its run. A deferred turn declares the
# browser tools before its computer exists, and the host may then bind no browser (no window on the computer).
BROWSER_UNAVAILABLE = {"error": "The browser is not available in this turn, so this step did not run. Answer without "
                                "the browser, and tell the member that you could not use it.",
                       "code": "unavailable"}


class BrowserToolClient:
    """Worker-side executor for the host browser tool service.

    The service's kernel uid is checked on every call. A lost or malformed
    reply raises, so the broker records the call as unknown and never retries.
    A call that could not connect to the service never reached it, so it has
    no effect, and its result says that the browser is not available.
    """

    WAIT_SECONDS = 90  # A required review may wait 60 s on freshness, then one 15 s relay.

    def __init__(self, path, *, service_uid, call=None):
        if (not isinstance(path, (str, Path)) or not str(path)
                or type(service_uid) is not int or service_uid < 0):
            raise ProviderDenied("Browser tool service unavailable.")
        self.path, self.service_uid = str(path), service_uid
        self.call = call or rpc
        self.images = {}

    def execute(self, grant, request, call):
        try:
            message = {"action": "browser.tool", "owner": grant["owner"],
                       "generation": grant["generation"], "run": grant["run"],
                       "call": {"id": call["id"], "name": call["name"],
                                "arguments": call["arguments"]}}
        except (KeyError, TypeError) as exc:
            raise ProviderDenied("Browser tool binding denied.") from exc
        vision = message["call"]["name"] == VISION_TOOL
        try:
            reply = self.call(self.path, message, expected_uid=self.service_uid, wait=self.WAIT_SECONDS,
                              **({"response_profile": "browser-vision", "response_limit": VISION_RESPONSE_LIMIT}
                                 if vision else {}))
        except ProviderDenied as exc:
            # Before this, the turn failed with "A service the agent needs is not responding".
            if getattr(exc, "rpc_phase", None) == "connect":
                return json.dumps(BROWSER_UNAVAILABLE)
            raise
        if (not isinstance(reply, dict) or set(reply) - {"image"} != {"content"}
                or "image" in reply and not (vision and isinstance(reply["image"], str))
                or not isinstance(reply["content"], str)
                or len(reply["content"].encode("utf-8")) > TOOL_RESULT_LIMIT):
            raise ProviderDenied("Invalid browser tool service reply.")
        if "image" in reply:
            try:
                data = base64.b64decode(reply["image"], validate=True)
            except (ValueError, TypeError) as exc:
                raise ProviderDenied("Invalid browser tool service reply.") from exc
            if len(data) > VISION_IMAGE_BYTES:
                raise ProviderDenied("Invalid browser tool service reply.")
            self.images[call["id"]] = data
        return reply["content"]

    def vision(self, grant, request, call):
        """ADR 0296: one browser_vision call; the PNG waits in ``images`` for the turn's reader."""
        return self.execute(grant, request, call)

    def take_image(self, call_id):
        return self.images.pop(call_id, None)


VISION_DECLARATION = {"type": "function", "function": {
    "name": VISION_TOOL,
    "description": (
        "Take a screenshot of the page in the agent's browser window, the visible part at 1,024 by 768 "
        "pixels, and look at it in your next model round. Use it when the page shows what you need only "
        "as pixels: a chart, a map, a canvas, an image of text or a layout. Read text with browser_read "
        "and find elements with browser_snapshot. At most four screenshots in a turn. The result is "
        "not an analysis; look at the image before you answer."),
    "parameters": {"type": "object", "properties": {
        "question": {"type": "string", "description": "What to look for on the page, at most 4,096 UTF-8 bytes."}},
        "required": ["question"], "additionalProperties": False}}}


def browser_vision_host_tools(tools):
    """ADR 0296: browser_vision beside the browser tools under Hermes's names, or nothing.

    The worker adds it only for a model that reads images in tool results; the
    caller of the run's browser tools also takes the screenshot."""
    navigate = (tools or {}).get("browser_navigate")
    executor = getattr(navigate.get("execute"), "__self__", None) if navigate else None
    if not isinstance(executor, (BrowserToolExecutor, BrowserToolClient)):
        return {}
    return {VISION_TOOL: {"declaration": copy.deepcopy(VISION_DECLARATION), "execute": executor.vision,
                          "action_class": "computer-use", "review": "executor"}}


def browser_host_tools(executor, features=None):
    """Return the closed host tool table for the ModelBroker.

    The five original tools are declared for every guest image. The tools of
    a relay feature are declared only when trusted host configuration names
    it; an unknown feature fails closed.
    """
    if not isinstance(executor, (BrowserToolExecutor, BrowserToolClient)):
        raise ProviderDenied("Browser tool executor unavailable.")
    if features is None:
        features = getattr(executor, "features", ())
    declarations = _tool_declarations(checked_browser_features(features))
    # The console reviews each exact relay command itself (ADR 0030 step 4),
    # so the broker records the call without a second review.
    return {name: {"declaration": value, "execute": executor.execute,
                   "action_class": "computer-use", "review": "executor"}
            for name, value in declarations.items()}


def _tool_declarations(features):
    """The model-facing declarations of the browser tools for one checked feature set."""
    v2 = BROWSER_CONSOLE_V2 in features

    def declaration(name, description, properties, required):
        return {"type": "function", "function": {
            "name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(required), "additionalProperties": False}}}

    declarations = {
        "browser.navigate": declaration(
            "browser.navigate", "Open an http or https URL in the agent's browser. It is the agent's own window "
            "on the member's browser profile, so sites the member signed into are signed in, but it is not "
            "the member's desktop window and starts on no page: navigate before read, find, click or type. "
            "When the page loads in time, the result holds part 1 of its text, so a read of part 1 is not needed.",
            {"url": {"type": "string", "description": "Absolute http or https URL."}}, ["url"]),
        "browser.read": declaration(
            "browser.read", "Read the URL, title, visible text and labelled links of the page this turn's "
            "browser.navigate opened, or a page reached from it. A listed link is not a page you read.", {}, []),
        "browser.find": declaration(
            "browser.find", "Find elements whose text matches and return click coordinates; the first "
            "match below the visible area is scrolled into view.",
            {"text": {"type": "string", "description": "Visible text to match."}}, ["text"]),
        "browser.click": declaration(
            "browser.click", "Click at viewport coordinates from browser.find.",
            {"x": {"type": "integer", "description": "Horizontal pixel, 0 to 1023."},
             "y": {"type": "integer", "description": "Vertical pixel, 0 to 767."}}, ["x", "y"]),
        "browser.type": declaration(
            "browser.type", "Type text into the focused element.",
            {"text": {"type": "string", "description": "Text to insert, at most 512 bytes."}},
            ["text"]),
    }
    if v2:
        declarations["browser.read"] = declaration(
            "browser.read", "Read the URL, title and visible text of the page this turn's browser.navigate "
            "opened, or a page reached from it, with frames from the same site. Long pages come in parts "
            "of about 8 KB: the result says 'Part N of M'; call again with the next part to read further. "
            "Part 1 also lists labelled links. A listed link is not a page you read.",
            {"part": {"type": "integer",
                      "description": "Which part to read, from 1 to %d; default 1." % READ_PART_LIMIT}}, [])
        declarations["browser.snapshot"] = declaration(
            "browser.snapshot", "Outline the page this turn opened: its links, buttons, fields, lists "
            "and headings, each with a ref such as e12, its role, name and current value, including "
            "frames from the same site. Prefer this with refs over browser.find and coordinates. "
            "Long outlines come in parts; call again with the next part. Call it again after the "
            "page changes, because refs only name elements of the latest outline.",
            {"part": {"type": "integer",
                      "description": "Which part to show, from 1 to %d; default 1." % READ_PART_LIMIT}}, [])
        declarations["browser.click"] = declaration(
            "browser.click", "Click an element: give its ref from browser.snapshot (preferred), or x "
            "and y from browser.find. If the page moves to another address, the result names it.",
            {"ref": {"type": "string", "description": "A ref from the latest browser.snapshot, such as e12."},
             "x": {"type": "integer", "description": "Horizontal pixel, 0 to 1023."},
             "y": {"type": "integer", "description": "Vertical pixel, 0 to 767."}}, [])
        declarations["browser.type"] = declaration(
            "browser.type", "Type text. With a ref from browser.snapshot, the field's text is "
            "replaced; without one, the text goes into the focused element. To submit a form or "
            "search box afterwards, call browser.press with Enter." + (
                " For a date, time, month, week, colour or range field, give the ref and the "
                "value in the field's format, such as 2026-10-23, 14:30, 2026-10-23T14:30, "
                "2026-10, 2026-W43, #3366ff or 50; the result shows the value the field now "
                "holds." if BROWSER_CONSOLE_V3 in features else ""),
            {"text": {"type": "string", "description": "Text to insert, at most 512 bytes."},
             "ref": {"type": "string", "description": "A field's ref from the latest browser.snapshot."}},
            ["text"])
        declarations["browser.select"] = declaration(
            "browser.select", "Choose an option in a drop-down list by its visible text or value.",
            {"ref": {"type": "string", "description": "The list's ref from the latest browser.snapshot."},
             "value": {"type": "string", "description": "The option's visible text or value."}},
            ["ref", "value"])
        declarations["browser.back"] = declaration(
            "browser.back", "Go back to the previous page in this tab. The result names the address "
            "if policy allows it.", {}, [])
        declarations["browser.reload"] = declaration(
            "browser.reload", "Reload the current page.", {}, [])
        if BROWSER_SESSION not in features:
            # An agent session has one page; tabs are the shared visible browser's.
            declarations["browser.tabs"] = declaration(
                "browser.tabs", "List the browser's tabs by index. A tab on a site that policy does not "
                "allow shows no title or address.", {}, [])
            declarations["browser.tab"] = declaration(
                "browser.tab", "Bring one tab from the latest browser.tabs list to the front; later "
                "actions use that tab.",
                {"index": {"type": "integer", "description": "The tab's index from browser.tabs."}},
                ["index"])
        declarations["browser.dialog"] = declaration(
            "browser.dialog", "Answer the page's open dialog (an alert, confirmation or prompt). "
            "While one is open, other browser actions only report it.",
            {"action": {"type": "string", "enum": ["accept", "dismiss"],
                        "description": "accept (OK) or dismiss (Cancel)."},
             "text": {"type": "string", "description": "Text to enter, only to accept a prompt."}},
            ["action"])
        declarations["browser.press"] = declaration(
            "browser.press", "Press one key on the page: Enter submits a form or search box, Tab and "
            "Shift+Tab move between fields, Escape closes a menu, and the arrow, Home, End, PageUp "
            "and PageDown keys move within the page or a list. If the page moves to another address, "
            "the result names it.",
            {"key": {"type": "string", "enum": list(PRESS_KEYS), "description": "The key to press."}},
            ["key"])
        declarations["browser.scroll"] = declaration(
            # GPT-6 Sol scrolled a LinkedIn feed with down, bottom, bottom, skipped every post in between,
            # and the feed then loaded more, so the page looked half scrolled each time (dev, 2026-11-17).
            "browser.scroll", "Scroll the page one screen up or down, or to the top or bottom. To read a long "
            "page or a feed, scroll down with screens, such as 6, which moves that many screens in one call "
            "and returns the text of each; call it again to read on. bottom jumps to the end and skips "
            "everything in between. The result gives the position from 0 (top) to 1 (bottom); use "
            "browser.read for the full text of the current screen. A feed that loads more as you scroll "
            "grows, so its position can go down after a scroll."
            + (" To read all of such a page, such as a company's posts, scroll with end: it loads the page to "
               "its end and gives its read parts, then read each part." if BROWSER_SCROLL_END in features else ""),
            {"direction": {"type": "string", "enum": list(_scroll_directions(features)),
                           "description": ("down for the next screens; up, top or bottom; end loads a page "
                                           "that grows as it scrolls until it stops growing, then read its "
                                           "parts." if BROWSER_SCROLL_END in features else
                                           "down for the next screens; up, top or bottom.")},
             # One call reads several screens of a long page or a feed.
             "screens": {"type": "integer", "enum": list(range(1, SCROLL_SCREENS + 1)),
                         "description": "With down only: how many screens to move, 1 to 8. Default 1."}},
            ["direction"])
    if BROWSER_HERMES in features:
        declarations = _hermes_declarations(declarations, features)
    if BROWSER_UPLOAD in features:
        declarations[UPLOAD_TOOL] = declaration(
            UPLOAD_TOOL, "Attach one file from the member's computer to a file field on the page, "
            "such as an upload or attachment field. Then click the page's own upload or submit "
            "button with browser_click. The file goes to the website when the page sends it. "
            "Typing a path into a file field does not attach the file.",
            {"ref": {"type": "string", "description": (
                "The file field's ref from the latest browser_snapshot, where its input_kind is "
                "file, such as e12. Hermes's form @e12 also works.")},
             "path": {"type": "string", "description": (
                 "The file's path in the member's home folder: absolute under /run/workspace/home "
                 "or relative to it, such as Documents/report.pdf. At most 64 MiB.")}},
            ["ref", "path"])
    if set(features) - OPEN_BROWSER_FEATURES:
        # docs/editions.md: the tools of a relay feature that a tool kind adds.
        for kind in browser_tool_kinds():
            if kind['browser'].get('tool_feature') in features:
                declarations.update((item['function']['name'], item)
                                    for item in kind['declarations']({'browser_features': frozenset(features)}))
    return declarations


def _hermes_declarations(declarations, features):
    """ADR 0230 slice 10: the tools with a Hermes equivalent under Hermes's name and parameter
    names. Each keeps the platform's description and its closed bounds; the others keep theirs.

    browser_snapshot takes Hermes's ``full``, of which only false runs. browser_dialog takes
    Hermes's ``prompt_text``; its ``dialog_id`` is not offered, as one dialog is open at a time.
    browser_click and browser_type keep the platform's optional coordinates and focused field,
    and a ref may have Hermes's ``@`` form."""
    result = {}
    for operation, declaration in declarations.items():
        declaration = copy.deepcopy(declaration)
        function = declaration["function"]
        name = BROWSER_HERMES_NAMES.get(operation, operation)
        function["name"] = name
        function["description"] = named_text(function["description"], features)
        properties = function["parameters"]["properties"]
        for item in properties.values():
            item["description"] = named_text(item["description"], features)
        if name == "browser_snapshot":
            properties["full"] = {"type": "boolean", "description": named_text(
                "Leave false: the snapshot is the outline of interactive elements. "
                "Read the page text with browser.read.", features)}
        elif name in ("browser_click", "browser_type"):
            properties["ref"]["description"] += " Hermes's form @e12 also works."
        elif name == "browser_dialog":
            properties["prompt_text"] = properties.pop("text")
        result[name] = declaration
    return result
