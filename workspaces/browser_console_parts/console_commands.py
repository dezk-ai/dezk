"""BrowserConsole policy admission, audit bookkeeping, reply checks, and decomposed _command()."""

import base64
import copy
import hashlib
import logging
import math
from urllib.parse import urlsplit

from ..alignment import action_proposal
from ..desktop_authority import canonical_bytes
from ..edition import audit_accepted
from ..errors import ProviderDenied
from ..policy_decision import compile_policy_input, compile_terminal_outcome
from . import _bc
from .protocol import (
    FIND_LIMIT,
    INPUT_FORMATS,
    OUTLINE_NAME_LIMIT,
    POLICY_CONTEXT_FIELDS,
    READ_LINKS_LIMIT,
    READ_ONLY_VALUE_KINDS,
    READ_PART_LIMIT,
    READ_SOURCE_LIMIT,
    SCROLL_COLLECT_LIMIT,
    SCROLL_END_LOADS,
    SCROLL_SCREENS,
    SCROLL_TEXT_LIMIT,
    TAB_LIMIT,
    _dialog_valid,
    _download_valid,
    _frames_valid,
    _page_url_valid,
    _retained_response,
    _snapshot_checked,
    _upload_reply_valid,
)

_CONSOLE_LOGGER = "workspaces.browser_console"
_NOT_REPLAYED = object()


def _check_screenshot_reply(result):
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


def _check_read_reply(command, result):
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


def _check_navigate_reply(console, result):
    if (set(result) - {"error", "page"} or len(result) > 1
            or ("error" in result and not isinstance(result["error"], str))):
        raise ProviderDenied("Invalid navigation response.")
    if "page" in result:
        # Part 1 of the loaded page, checked exactly as a read of part 1.
        page = result["page"]
        if not isinstance(page, dict) or page.get("part") != 1:
            raise ProviderDenied("Invalid navigation response.")
        console._reply_checked({"action": "read", "part": 1}, page)


def _check_nav_action_reply(action, result):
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


def _check_type_ref_reply(result):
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


def _check_tabs_reply(result):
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


def _check_scroll_end_reply(result):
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


def _check_scroll_reply(result):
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


def _check_find_reply(result):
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


def _check_unknown_replay(console, request_id, unknown_result):
    """Replay a retained uncertain policy outcome without consulting the relay again."""
    if unknown_result is None:
        return _NOT_REPLAYED
    # A retained uncertain outcome replays as uncertain; the relay is
    # never asked again for the same request identifier.
    try:
        existing = console.policy_store.inspect(request_id)
    except ProviderDenied:
        existing = None
    if (existing is not None and existing["state"] == "finished"
            and existing["outcome"]["state"] == "unknown"):
        return copy.deepcopy(unknown_result)
    return _NOT_REPLAYED


def _obtain_command_review(console, authority, command, request_id, policy, policy_record):
    """Inspect or obtain and reserve the action review for one browser command."""
    proposal = action_proposal(
        "computer-use", console._operation(authority, command),
        {key: value for key, value in command.items() if key != "action"},
        destination=command.get("url"), audience=None, authority=authority)
    binding_digest = hashlib.sha256(canonical_bytes({
        "proposal": proposal, "request": request_id,
    })).hexdigest()
    retained = console.review_store.inspect(request_id, binding_digest)
    if (policy_record["state"] == "finished"
            and (retained is None or retained["state"] != "created")):
        raise ProviderDenied("Browser policy and review replay conflict.")
    if (console.governed_review_required and retained is not None
            and retained["state"] == "reviewed"):
        console._finish_policy(
            request_id, policy, "denied", None,
            {"request": request_id, "operation": proposal["operation"],
             "reason": "pending-governed-review-replay"})
        raise ProviderDenied("Pending governed browser review cannot be replayed.")
    if retained is not None:
        return proposal, binding_digest, retained
    if console.action_reviewer is None or console.action_reviewer.mode != "required":
        console._finish_policy(
            request_id, policy, "denied", None,
            {"request": request_id, "operation": proposal["operation"],
             "reason": "reviewer-unavailable"})
        raise ProviderDenied("Required computer-use reviewer unavailable.")
    try:
        if console.governed_review_required:
            _bc().require_broker_reviewer(console.action_reviewer, "computer-use", governed=True)
        reviewed, result = console.action_reviewer.review(
            subject=console.state["owner"]["subject"],
            action_class="computer-use",
            operation=proposal["operation"], arguments=proposal["arguments"],
            destination=proposal["destination"], audience=None,
            authority=authority)
    except Exception as exc:
        console._finish_policy(
            request_id, policy, "denied", None,
            {"request": request_id, "operation": proposal["operation"],
             "reason": "review-denied"})
        raise ProviderDenied("Computer-use action review denied.") from exc
    if reviewed != proposal:
        console._finish_policy(
            request_id, policy, "denied", None,
            {"request": request_id, "operation": proposal["operation"],
             "reason": "review-conflict"})
        raise ProviderDenied("Computer-use action review conflicts.")
    try:
        retained = console.review_store.reserve(request_id, binding_digest, proposal, result)
    except Exception:
        console._finish_policy(
            request_id, policy, "denied", None,
            {"request": request_id, "operation": proposal["operation"],
             "reason": "review-evidence-unavailable"})
        raise
    return proposal, binding_digest, retained


def _reserve_command_for_audit(console, authority, command, request_id, policy, policy_record,
                               proposal, retained):
    """Build command audit metadata and reserve capacity before any effect or replay."""
    fields = {
        "action": command["action"],
        "request": request_id,
        "owner": console.state["owner"], "generation": console.state["generation"],
        "window": authority["window"],
        "review_proposal_digest": retained["proposal_digest"],
        "review_result_digest": retained["result_digest"],
        "policy_input_digest": policy_record["policy_input_digest"],
        "policy_result_digest": policy_record["decision"]["result_digest"],
    }
    for key in console.AUTHORITY_FIELDS:
        if key in authority:
            fields[key] = authority[key]
    # The evidence frame and the sink get the same metadata in each edition.
    metadata = console.record("browser-command", fields)
    try:
        return console._reserve_command_audit(request_id, metadata)
    except Exception:
        if policy_record["state"] != "finished":
            console._finish_policy(
                request_id, policy, "denied", None,
                {"request": request_id, "operation": proposal["operation"],
                 "reason": "audit-unavailable"})
        raise


def _replay_retained_command(console, request_id, event, policy, proposal, binding_digest,
                             retained, unknown_result):
    """Handle a retained created, attempted, unknown, or denied command state."""
    if retained["state"] == "created":
        console._finish_policy(
            request_id, policy, "confirmed",
            {"outcome": "created",
             "response_digest": hashlib.sha256(canonical_bytes(retained["response"])).hexdigest()},
            {"request": request_id, "operation": proposal["operation"],
             "review_result_digest": retained["result_digest"]})
        console._finish_command_audit(event, "created")
        return copy.deepcopy(retained["response"])
    if retained["state"] not in {"attempted", "unknown", "denied"}:
        return _NOT_REPLAYED
    if retained["state"] == "attempted":
        console.review_store.finish(request_id, binding_digest, "unknown", None)
        console._finish_policy(
            request_id, policy, "unknown", None,
            {"request": request_id, "operation": proposal["operation"],
             "reason": "interrupted-command"})
        console.audit({"action": "annotate", "event": event,
                       "metadata": {"observation": "uncertain"}})
        console._finish_command_audit(event, "denied")
    if unknown_result is not None and retained["state"] != "denied":
        if retained["state"] == "unknown":
            console._finish_command_audit(event, "denied")
        return copy.deepcopy(unknown_result)
    raise ProviderDenied("Browser command outcome is not replayable.")


def _verify_current_policy_before_attempt(console, authority, command, request_id, event,
                                          policy, proposal, binding_digest):
    """Deny review, policy, and audit if policy became stale before relay attempt."""
    if console._policy_is_current(authority, command, policy):
        return
    console.review_store.finish(request_id, binding_digest, "denied", None)
    console._finish_policy(
        request_id, policy, "denied", None,
        {"request": request_id, "operation": proposal["operation"],
         "reason": "current-policy-changed"})
    console._finish_command_audit(event, "denied")
    raise ProviderDenied("Current browser policy denied.")


def _finalize_unfinished_command(console, request_id, event, policy, proposal, binding_digest,
                                 forwarded, uncertain_stage):
    """Record denied or uncertain terminal state for an unfinished relay attempt."""
    # A current source commit may have succeeded despite a lost
    # reply. Do not overwrite that evidence or mask the failure.
    outcome = "unknown" if forwarded else "denied"
    console.review_store.finish(request_id, binding_digest, outcome, None)
    console._finish_policy(
        request_id, policy, outcome, None,
        {"request": request_id, "operation": proposal["operation"],
         "reason": ("forwarded-" + uncertain_stage + "-uncertain" if forwarded
                    else "not-forwarded")})
    console.audit({"action": "annotate", "event": event,
                   "metadata": ({"observation": "uncertain", "stage": uncertain_stage}
                                if forwarded else {"observation": "not-forwarded"})})
    console._finish_command_audit(event, outcome)


def _check_destination_current(destination_current):
    """Re-verify the admitted destination immediately before forwarding to the relay."""
    try:
        destination_ok = destination_current is None or destination_current() is True
    except Exception:
        destination_ok = False
    if not destination_ok:
        raise ProviderDenied("Browser destination authority changed.")


def _record_confirmed_command(console, probe, request_id, event, policy, proposal, retained, kept):
    """Record confirmed policy and audit completion after review_store.finish succeeds."""
    console._finish_policy(
        request_id, policy, "confirmed",
        {"outcome": "created",
         "response_digest": hashlib.sha256(canonical_bytes(kept)).hexdigest()},
        {"request": request_id, "operation": proposal["operation"],
         "review_result_digest": retained["result_digest"]})
    console._finish_command_audit(event, "created")
    console.current(probe)


def _forward_command_to_relay(console, command, probe, request_id, event, policy, proposal,
                              binding_digest, retained, unknown_result, destination_current,
                              relay_command):
    """Mark command attempted, forward to relay, validate reply, and record exact outcome."""
    console.review_store.attempt(request_id, binding_digest)
    forwarded, finished, uncertain_stage = False, False, "pre-relay"
    source_finish_error = False
    result = None
    try:
        console.current(probe)
        _bc().require_broker_reviewer(console.action_reviewer, "computer-use",
                                      governed=console.governed_review_required)
        _check_destination_current(destination_current)
        forwarded = True
        uncertain_stage = "relay"
        reply = console.relay(relay_command or command)
        uncertain_stage = "reply-validation"
        result = console._reply_checked(command, reply)
        uncertain_stage = "authority-after-reply"
        console.current(probe)
        uncertain_stage = "audit-observation"
        console.audit({"action": "annotate", "event": event,
                       "metadata": {"observation": "guest-command-completed"}})
        uncertain_stage = "review-finish"
        try:
            # ADR 0296: the store and the digest below cover a screenshot's size and digest only.
            kept = _retained_response(command, result)
            console.review_store.finish(request_id, binding_digest, "created", kept)
        except BaseException:
            source_finish_error = True
            raise
        finished = True
        _record_confirmed_command(
            console, probe, request_id, event, policy, proposal, retained, kept)
        return result
    except ProviderDenied as exc:
        if console.evidence is not None and source_finish_error:
            raise
        if str(exc) == "Guest relay unreachable.":
            # The relay never took the command (connect or handshake), so
            # nothing reached the guest: recorded not forwarded, refused.
            forwarded = False
            raise
        if forwarded and unknown_result is not None:
            # The relay may have acted. Record uncertainty (below) and hand
            # the caller an explicit unknown result; never retry here.
            if isinstance(exc, _bc().GuestCommandRejected):
                reason = getattr(exc, "reason", None)
                if reason is not None:
                    console.__dict__.setdefault("_rejection_reasons", {})[request_id] = reason
            return copy.deepcopy(unknown_result)
        raise
    finally:
        if console.evidence is not None and source_finish_error:
            console._finish_known_command_after_source_error(
                request_id, event, policy, proposal, retained, binding_digest, result)
        elif not finished:
            _finalize_unfinished_command(
                console, request_id, event, policy, proposal, binding_digest,
                forwarded, uncertain_stage)


class ConsoleCommandMixin:
    """Policy admission, reply checks, audit bookkeeping, and command execution for BrowserConsole."""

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

    def _reply_checked(self, command, result):
        """Validate one untrusted relay reply for the fixed command it answers."""
        if not isinstance(result, dict):
            raise ProviderDenied("Invalid guest response.")
        bc = _bc()
        action = command["action"]
        if "dialog" in result and action != "dialog":
            # A page dialog: it blocked this action, or this action opened it.
            if (set(result) - {"blocked"} != {"dialog"} or result.get("blocked", True) is not True
                    or not _dialog_valid(result["dialog"])):
                raise ProviderDenied("Invalid dialog response.")
        elif action == "screenshot":
            _check_screenshot_reply(result)
        elif action == "read":
            _check_read_reply(command, result)
        elif action == "navigate":
            _check_navigate_reply(self, result)
        elif action in ("press", "back", "reload", "click-ref"):
            _check_nav_action_reply(action, result)
        elif action == "type-ref":
            _check_type_ref_reply(result)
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
            _check_tabs_reply(result)
        elif action == "tab":
            if result != {"stale": True} and (set(result) != {"url"} or not _page_url_valid(result["url"])):
                raise ProviderDenied("Invalid tab response.")
        elif action == "dialog":
            if result not in ({"handled": True}, {"open": False}) and not (
                    set(result) == {"handled", "dialog"} and result["handled"] is False
                    and _dialog_valid(result["dialog"])):
                raise ProviderDenied("Invalid dialog response.")
        elif action == "scroll" and command.get("direction") == "end":
            _check_scroll_end_reply(result)
        elif action == "scroll":
            _check_scroll_reply(result)
        elif action == "find":
            _check_find_reply(result)
        elif action in bc.RELAY_EXTENSION_ACTIONS:
            # docs/editions.md: a relay action that a tool kind adds; the kind checks its reply.
            bc.RELAY_EXTENSION_ACTIONS[action](result)
        elif result:
            raise ProviderDenied("Unexpected guest response.")
        if len(bc.canonical({"ok": True, "result": result}).encode()) + 1 > bc.RESPONSE_LIMIT:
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
            try:
                self.audit({"action": "finish", "event": event, "outcome": outcome})
            except Exception as error:
                logging.getLogger(_CONSOLE_LOGGER).warning(
                    "Known browser audit outcome remains unconfirmed: %s", type(error).__name__)
            raise
        accepted = self.audit({"action": "finish", "event": event, "outcome": outcome})
        if self.evidence is not None and audit_accepted(accepted):
            try:
                self.evidence.acknowledge(request=event, event=event, outcome=outcome)
            except Exception as error:
                logging.getLogger(_CONSOLE_LOGGER).warning(
                    "Browser retirement acknowledgement remains unconfirmed: %s", type(error).__name__)
        return accepted

    def _finish_known_command_after_source_error(self, request, event, policy, proposal, retained, binding, result):
        """Keep the verified relay outcome independent of source uncertainty.

        Never retry the uncertain review write. A source read is used only for
        acknowledgement after exact policy persistence and an accepted finish
        (edition.audit_accepted).
        Any failure here leaves source evidence protected and cannot replace
        the primary source exception.
        """
        logger = logging.getLogger(_CONSOLE_LOGGER)
        policy_saved = False
        try:
            self._finish_policy(
                request, policy, "confirmed",
                dict(outcome="created", response_digest=hashlib.sha256(canonical_bytes(result)).hexdigest()),
                dict(request=request, operation=proposal["operation"],
                     review_result_digest=retained["result_digest"]))
            policy_saved = True
        except Exception as error:
            logger.warning("Known browser policy outcome remains unconfirmed: %s", type(error).__name__)
        accepted = False
        try:
            accepted = audit_accepted(self.audit(dict(action="finish", event=event, outcome="created")))
        except Exception as error:
            logger.warning("Known browser audit outcome remains unconfirmed: %s", type(error).__name__)
        if policy_saved and accepted:
            try:
                saved = self.review_store.inspect(request, binding)
                if (saved is not None and saved["state"] == "created"
                        and canonical_bytes(saved["response"]) == canonical_bytes(result)):
                    self.evidence.acknowledge(request=request, event=event, outcome="created")
            except Exception as error:
                logger.warning("Browser retirement acknowledgement remains unconfirmed: %s", type(error).__name__)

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
        getattr(self, "_rejection_reasons", {}).pop(request_id, None)
        probe = {"generation": authority["generation"], "window": authority["window"]}
        if "run" in authority:
            probe["run"] = authority["run"]
        if "dispatch" in authority:
            probe["dispatch"] = authority["dispatch"]
        self.current(probe)
        replayed = _check_unknown_replay(self, request_id, unknown_result)
        if replayed is not _NOT_REPLAYED:
            return replayed
        policy, policy_record = self._admit_policy(authority, command)
        proposal, binding_digest, retained = _obtain_command_review(
            self, authority, command, request_id, policy, policy_record)
        event = _reserve_command_for_audit(
            self, authority, command, request_id, policy, policy_record, proposal, retained)
        replayed = _replay_retained_command(
            self, request_id, event, policy, proposal, binding_digest, retained, unknown_result)
        if replayed is not _NOT_REPLAYED:
            return replayed
        _verify_current_policy_before_attempt(
            self, authority, command, request_id, event, policy, proposal, binding_digest)
        return _forward_command_to_relay(
            self, command, probe, request_id, event, policy, proposal, binding_digest,
            retained, unknown_result, destination_current, relay_command)
