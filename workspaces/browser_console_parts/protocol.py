"""Browser relay protocol constants, feature checks, command/reply validation, and URL routing."""

import base64
import calendar
import hashlib
import json
import math
import posixpath
import re
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from ..errors import ProviderDenied
from ..service_rpc import canonical
from ..tool_provenance import BROWSER_VISION_TOOL
from . import _bc

POLICY_CONTEXT_FIELDS = {
    "ceiling", "required_capability", "restriction_revision",
    "current_restriction_revision", "policy_revisions",
    "current_policy_revisions", "policy_effect", "evaluated_at",
    "expires_at", "reevaluate_at",
}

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


# Closed recovery hints for guest relay rejections whose outcome stays unknown (never echoes guest text).
# `"unavailable"` is intentionally omitted so browser_tool_service's SESSION_UNAVAILABLE handling stays intact.
REJECTION_NEXT = {
    "timeout": (
        "The browser tab timed out before confirming this step. Check whether any action already "
        "took effect before retrying; otherwise call browser.navigate to reload or open a fresh "
        "page and try once more, or use web_extract."
    ),
    "unresponsive": (
        "The browser tab stopped responding before confirming this step. Check whether any action "
        "already took effect before retrying; otherwise call browser.navigate to open a fresh "
        "page and try once more, or use web_extract."
    ),
    "cdp-error": (
        "The browser session hit an internal error before confirming this step. Check whether "
        "any action already took effect, or call browser.navigate to reload before continuing."
    ),
    "browser-closed": (
        "The browser closed before confirming this step. Call browser.navigate to reopen the "
        "page before continuing, and check whether any action already took effect."
    ),
    "selected-changed": (
        "The active browser tab changed before confirming this step. Check whether any action "
        "already took effect before retrying; otherwise call browser.tabs or browser.navigate "
        "to select an allowed page, then try again."
    ),
    "selected-unavailable": (
        "The selected browser tab is no longer available to confirm this step. Check whether "
        "any action already took effect before retrying; otherwise call browser.tabs or "
        "browser.navigate to select an allowed page, then try again."
    ),
}


def rejection_next_result(content, reason):
    """An unknown tool result with REJECTION_NEXT[reason] as its next step; any other result unchanged."""
    if not isinstance(reason, str) or reason not in REJECTION_NEXT:
        return content
    try:
        value = json.loads(content)
    except (TypeError, ValueError):
        return content
    return canonical({**UNKNOWN_RESULT, "next": REJECTION_NEXT[reason]}) if value == UNKNOWN_RESULT else content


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
    from ..extensions import registry
    return tuple(kind for kind in registry("tools").entries() if kind["surface"] == "agent" and "browser" in kind)


def browser_part(name):
    """The browser part ``name`` of the first tool kind that has it; NotOffered when none has it."""
    from ..extensions import NotOffered
    for kind in browser_tool_kinds():
        if name in kind["browser"]:
            return kind["browser"][name]
    raise NotOffered()


BROWSER_FEATURES = OPEN_BROWSER_FEATURES.union(*(kind["browser"].get("features", ()) for kind in browser_tool_kinds()))
RELAY_EXTENSION_ACTIONS = {action: check for kind in browser_tool_kinds()
                           for action, check in kind["browser"].get("relay_replies", {}).items()}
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
    "date": re.compile(r"[0-9]{4,}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])"),
    "time": re.compile(r"([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9](\.[0-9]{1,3})?)?"),
    "datetime-local": re.compile(r"[0-9]{4,}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])"
                                 r"T([01][0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9](\.[0-9]{1,3})?)?"),
    "month": re.compile(r"[0-9]{4,}-(0[1-9]|1[0-2])"),
    "week": re.compile(r"[0-9]{4,}-W(0[1-9]|[1-4][0-9]|5[0-3])"),
    "color": re.compile(r"#[0-9a-fA-F]{6}"),
    "range": re.compile(r"-?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"),
}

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

# Chrome's blank pages, as the guest relay names them (guest/browser/relay.py).
BLANK_URLS = frozenset({"about:blank", "chrome://newtab/"})
DESTINATION_FIELDS = ("scheme", "hostname", "port", "policy_digest", "binding_window")
DISPATCH_LABEL_LIMIT = 128

# The result of a browser call that found no browser service for its run. A deferred turn declares the
# browser tools before its computer exists, and the host may then bind no browser (no window on the computer).
BROWSER_UNAVAILABLE = {"error": "The browser is not available in this turn, so this step did not run. Answer without "
                                "the browser, and tell the member that you could not use it.",
                       "code": "unavailable"}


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


def _page_url_valid(url):
    """A bounded guest-reported page address; it authorizes nothing."""
    try:
        return (isinstance(url, str) and 0 < len(url.encode("utf-8")) <= 2048
                and not any(ord(character) < 32 for character in url))
    except UnicodeError:
        return False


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


def input_hint_valid(kind, text):
    """Reject only invalid supported values from an untrusted cached input hint."""
    if not text:
        return True
    if INPUT_HINT_PATTERNS[kind].fullmatch(text) is None:
        return False
    if kind == "range":
        return math.isfinite(float(text))
    if kind in {"date", "datetime-local", "month", "week"}:
        year = int(text.split("-", 1)[0])
        if year == 0:
            return False
        if kind == "week":
            january_day = calendar.weekday(year, 1, 1)
            last_week = 53 if january_day == 3 or (january_day == 2 and calendar.isleap(year)) else 52
            return int(text.rsplit("W", 1)[1]) <= last_week
        if kind in {"date", "datetime-local"}:
            date = text.split("T", 1)[0]
            _, month, day = map(int, date.split("-"))
            return day <= calendar.monthrange(year, month)[1]
    return True


def checked_browser_features(features) -> frozenset[str]:
    """Check the closed relay feature set without adding an implied feature."""
    bc = _bc()
    if (not isinstance(features, (list, tuple, set, frozenset))
            or any(type(name) is not str for name in features)):
        raise ProviderDenied("Invalid browser relay features.")
    selected = frozenset(features)
    if (not selected <= bc.BROWSER_FEATURES
            or (BROWSER_CONSOLE_V3 in selected or BROWSER_HERMES in selected)
            and BROWSER_CONSOLE_V2 not in selected
            or BROWSER_UPLOAD in selected and BROWSER_HERMES not in selected
            or (BROWSER_SCROLL_END in selected or BROWSER_SESSION in selected)
            and BROWSER_CONSOLE_V2 not in selected):
        raise ProviderDenied("Invalid browser relay features.")
    if selected - OPEN_BROWSER_FEATURES:
        from ..edition import EditionRefused
        from ..extensions import exact
        for kind in bc.browser_tool_kinds():
            browser = kind["browser"]
            if selected & browser.get("features", frozenset()):
                valid = browser.get("valid_features")
                if not callable(valid):
                    raise EditionRefused("A browser tool kind gives no feature check.")
                if not exact(valid(selected), "bool", "a browser feature decision"):
                    raise ProviderDenied("Invalid browser relay features.")
    return selected


def narrowed_browser_features(offered, selected):
    """Check the features kept by one run filter against the features it was offered."""
    from ..edition import EditionRefused
    if (type(selected) not in (list, tuple, set, frozenset)
            or any(type(name) is not str or name not in offered for name in selected)):
        raise EditionRefused("A browser feature filter must return only offered features.")
    try:
        return _bc().checked_browser_features(selected)
    except ProviderDenied as exc:
        raise EditionRefused("A browser feature filter returned an invalid combination.") from exc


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


route = _route
