"""ADR 0030 bounded host browser broker of the model browser tools.

Window checks are application guards. Guest output is untrusted; observed
command completion never establishes semantic website effects or caller receipt.

Protocol constants, validation, declarations, and execution mixins live under
``workspaces.browser_console_parts`` and are re-exported or composed here.
"""

import base64
import copy
import json
from pathlib import Path
import sys
import time
from uuid import UUID, uuid5

from .alignment import ActionReviewer
from .browser_review import BrowserReviewStore
from .errors import ProviderDenied
from .policy_decision import PolicyDecisionStore
from .reviewer_adapters import require_broker_reviewer
from .service_rpc import RPC_BROWSER_VISION_RESPONSE_LIMIT as VISION_RESPONSE_LIMIT, canonical, rpc

from .browser_console_parts.console_commands import ConsoleCommandMixin as _ConsoleCommandMixin
from .browser_console_parts.executor import ExecutorMixin as _ExecutorMixin
from .browser_console_parts.protocol import (  # noqa: F401
    BLANK_URLS,
    BROWSER_CONSOLE_V2,
    BROWSER_CONSOLE_V3,
    BROWSER_FEATURES,
    BROWSER_HERMES,
    BROWSER_SCROLL_END,
    BROWSER_SESSION,
    BROWSER_TOOLS,
    BROWSER_UNAVAILABLE,
    BROWSER_UPLOAD,
    DESTINATION_FIELDS,
    DIALOG_BLOCKED,
    DIALOG_MESSAGE_LIMIT,
    DIALOG_OPENED,
    DIALOG_TEXT_LIMIT,
    DIALOG_TYPES,
    DISPATCH_LABEL_LIMIT,
    DOWNLOAD_FOLDER,
    DOWNLOAD_HELD_NOTE,
    DOWNLOAD_NAME_BYTES,
    DOWNLOAD_STATES,
    FIND_LIMIT,
    FIND_TEXT_LIMIT,
    INPUT_FORMATS,
    INPUT_HINT_PATTERNS,
    INPUT_KINDS,
    LINKS_CUT,
    OPEN_BROWSER_FEATURES,
    OUTLINE_NAME_LIMIT,
    OUTLINE_NODE_FIELDS,
    OUTLINE_NODE_LIMIT,
    OUTLINE_ROLES,
    POLICY_CONTEXT_FIELDS,
    PRESS_KEYS,
    READ_LINKS_LIMIT,
    READ_ONLY_VALUE_KINDS,
    READ_PART_LIMIT,
    READ_SOURCE_LIMIT,
    READ_TEXT_LIMIT,
    REJECTION_NEXT,
    RELAY_EXTENSION_ACTIONS,
    SCROLL_COLLECT_LIMIT,
    SCROLL_DIRECTIONS,
    SCROLL_END_LOADS,
    SCROLL_SCREENS,
    SCROLL_TEXT_LIMIT,
    SELECT_VALUE_LIMIT,
    SESSION_UNAVAILABLE,
    TAB_LIMIT,
    TOOL_NAMESPACE,
    TOOL_RESULT_LIMIT,
    UNKNOWN_RESULT,
    UPLOAD_BLOCKED,
    UPLOAD_BYTES,
    UPLOAD_DIALOG,
    UPLOAD_HOME,
    UPLOAD_NAME_BYTES,
    UPLOAD_NEXT,
    UPLOAD_PATH_BYTES,
    UPLOAD_REFUSALS,
    UPLOAD_TOOL,
    V2_TOOLS,
    VISION_DIMENSION,
    VISION_IMAGE_BYTES,
    VISION_NOT_HELD,
    VISION_NOTE,
    VISION_QUESTION_BYTES,
    VISION_TOOL,
    VISION_TOO_LARGE,
    _dialog_command,
    _dialog_valid,
    _download_valid,
    _frames_valid,
    _outline_text_valid,
    _page_url_valid,
    _ref_checked,
    _retained_response,
    _route,
    _scroll_directions,
    _snapshot_checked,
    _tool_command,
    _typed_text_valid,
    _upload_path_checked,
    _upload_reply_valid,
    browser_part,
    browser_tool_kinds,
    checked_browser_features,
    command_checked,
    input_hint_valid,
    narrowed_browser_features,
    png_size,
    rejection_next_result,
    route,
    session_unavailable_result,
)
from .browser_console_parts.results_and_declarations import (  # noqa: F401
    EMPTY_OUTLINE_HINT,
    ERROR_PAGE_PREFIX,
    EXECUTOR_SHAPED,
    HERMES_REFUSALS,
    HOST_TEXT_KEYS,
    LANDING_FAILED,
    NAVIGATED,
    NAVIGATED_PAGE_NEXT,
    NAVIGATION_FAILURES,
    REFUSALS,
    VISION_DECLARATION,
    _DNS_ERRORS,
    _EARLIER_NAME,
    _TIMEOUT_ERRORS,
    _arguments_refusal,
    _error_page,
    _hermes_call,
    _hermes_declarations,
    _links_cut,
    _listed,
    _named_result,
    _read_shaped,
    _refusal_text,
    _tool_declarations,
    _tool_result,
    browser_host_tools,
    browser_refusal,
    browser_vision_host_tools,
    error_page,
    is_browser_refusal,
    named_text,
    navigation_code,
    navigation_failure,
    refusal_text,
)

RESPONSE_LIMIT = 2 * 1024 * 1024
DEADLINE = 15

# The guest relay's closed rejection reasons (guest/browser/relay.py).
GUEST_REJECTION_REASONS = frozenset({
    "timeout", "selected-unavailable", "selected-changed", "not-restored", "unresponsive",
    "cdp-error", "browser-closed", "invalid-request", "unavailable", "other"})


class GuestCommandRejected(ProviderDenied):
    """The guest returned a closed rejection, not a lost relay response.

    ``reason`` is one of GUEST_REJECTION_REASONS, or "unstated" from an image that sends none."""
    reason = "unstated"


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


class BrowserConsole(_ConsoleCommandMixin):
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
            require_broker_reviewer(action_reviewer, "computer-use", governed=True)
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
        require_broker_reviewer(reviewer, "computer-use", governed=True)
        self.action_reviewer, self.governed_review_required = reviewer, True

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


class BrowserToolExecutor(_ExecutorMixin):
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
        self.hostname_admitted = hostname_admitted or (lambda hostname, **_kwargs: False)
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

    def vision(self, grant, request, call):
        """ADR 0296: one browser_vision call; the PNG waits in ``images`` for the caller."""
        return self.execute(grant, request, call)

    def take_image(self, call_id):
        """The PNG of this executor's browser_vision call, once, or None."""
        return self.images.pop(call_id, None)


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


del (_ConsoleCommandMixin, _ExecutorMixin)
