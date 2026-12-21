"""Browser tool refusals, Hermes naming, result shaping, navigation errors, and declarations."""

import copy
import json
import re

from ..errors import ProviderDenied
from ..service_rpc import canonical
from ..tool_provenance import BROWSER_HERMES_NAMES, BROWSER_OPERATIONS
from . import _bc
from .protocol import (
    BROWSER_CONSOLE_V2,
    BROWSER_CONSOLE_V3,
    BROWSER_HERMES,
    BROWSER_SCROLL_END,
    BROWSER_SESSION,
    BROWSER_UPLOAD,
    LINKS_CUT,
    OPEN_BROWSER_FEATURES,
    PRESS_KEYS,
    READ_LINKS_LIMIT,
    READ_PART_LIMIT,
    READ_TEXT_LIMIT,
    SCROLL_SCREENS,
    TAB_LIMIT,
    TOOL_RESULT_LIMIT,
    UNKNOWN_RESULT,
    UPLOAD_TOOL,
    VISION_TOOL,
    _scroll_directions,
)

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
        "That address is not allowed by this workspace's network policy. If the task requires "
        "this site, call egress.propose with the hostname and reason so an administrator can "
        "review it, or use web_search or another allowed source instead."),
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


refusal_text = _refusal_text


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
    "dns": ("The computer could not resolve that site's name (DNS). Check the hostname spelling, "
            "verify whether the site or a redirect host is blocked by network policy (call "
            "egress.propose if needed), or try web_search or another source."),
    "policy": ("That address is blocked by this workspace's network policy. Call egress.propose "
               "with the hostname and reason if the task requires it, or use web_search or "
               "another allowed source instead. Nothing ran."),
    "connect": ("The computer could not connect to that site. Retry once if transient, try "
                "web_extract or another source, or report that the site is unreachable."),
    "timeout": ("The page timed out before loading. Retry browser.navigate once, try "
                "web_extract or another source, or report that the site timed out."),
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


error_page = _error_page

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
    bc = _bc()
    navigate = (tools or {}).get("browser_navigate")
    executor = getattr(navigate.get("execute"), "__self__", None) if navigate else None
    if not isinstance(executor, (bc.BrowserToolExecutor, bc.BrowserToolClient)):
        return {}
    return {VISION_TOOL: {"declaration": copy.deepcopy(VISION_DECLARATION), "execute": executor.vision,
                          "action_class": "computer-use", "review": "executor"}}


def browser_host_tools(executor, features=None):
    """Return the closed host tool table for the ModelBroker.

    The five original tools are declared for every guest image. The tools of
    a relay feature are declared only when trusted host configuration names
    it; an unknown feature fails closed.
    """
    bc = _bc()
    if not isinstance(executor, (bc.BrowserToolExecutor, bc.BrowserToolClient)):
        raise ProviderDenied("Browser tool executor unavailable.")
    if features is None:
        features = getattr(executor, "features", ())
    declarations = _tool_declarations(bc.checked_browser_features(features))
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
        for kind in _bc().browser_tool_kinds():
            if kind["browser"].get("tool_feature") in features:
                declarations.update((item["function"]["name"], item)
                                    for item in kind["declarations"]({"browser_features": frozenset(features)}))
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
