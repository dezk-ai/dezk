"""Dispatch-bound execution, shared-tab preflight, and result shaping for BrowserToolExecutor."""

import base64
import copy
import hashlib
from uuid import UUID

from ..errors import ProviderDenied
from ..service_rpc import canonical
from . import _bc
from .protocol import (
    BLANK_URLS,
    BROWSER_CONSOLE_V3,
    BROWSER_HERMES,
    BROWSER_UPLOAD,
    DESTINATION_FIELDS,
    DIALOG_BLOCKED,
    DIALOG_OPENED,
    DOWNLOAD_FOLDER,
    DOWNLOAD_HELD_NOTE,
    INPUT_FORMATS,
    OPEN_BROWSER_FEATURES,
    UNKNOWN_RESULT,
    UPLOAD_BLOCKED,
    UPLOAD_DIALOG,
    UPLOAD_NEXT,
    UPLOAD_REFUSALS,
    VISION_IMAGE_BYTES,
    VISION_NOT_HELD,
    VISION_NOTE,
    VISION_TOOL,
    VISION_TOO_LARGE,
)
from .results_and_declarations import EMPTY_OUTLINE_HINT, LANDING_FAILED


class ExecutorMixin:
    """Execution, destination checks, preflight, and reply shaping for BrowserToolExecutor."""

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
        bc = _bc()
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
        request_id = self.request_id(call_id)
        getattr(self.console, "_rejection_reasons", {}).pop(request_id, None)
        reason = None
        try:
            if self.features - OPEN_BROWSER_FEATURES:
                # docs/editions.md: the tools of a relay feature that a tool kind adds, and their executors.
                # The open edition has no such feature.
                for kind in bc.browser_tool_kinds():
                    if kind["browser"].get("tool_feature") in self.features and name in kind["executors"]:
                        return kind["executors"][name](self, name, call_id, arguments)
            if BROWSER_HERMES in self.features:
                name, arguments = bc._hermes_call(name, arguments)
            content = self._execute_bound(name, call_id, arguments)
        except ProviderDenied as denied:
            if str(denied) not in bc.REFUSALS:
                raise
            content = bc.browser_refusal(
                bc._arguments_refusal(called, sent, self.features)
                if str(denied) == "Invalid browser tool arguments."
                else bc._refusal_text(denied, self.features))
        finally:
            reason = getattr(self.console, "_rejection_reasons", {}).pop(request_id, None)
        if called == VISION_TOOL and self.screenshot is not None:
            self.images[call_id] = self.screenshot
        self.screenshot = None
        if reason is not None:
            content = bc.rejection_next_result(content, reason)
        return bc._named_result(content, self.features)

    def _landing_admitted(self, url):
        """Check a guest-reported landing address exactly as a navigation is checked.

        It returns the route when current policy admits it, else None. The
        address only ever narrows what the host offers; it never widens it.
        """
        try:
            route = _bc()._route(url)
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
        bc = _bc()
        code = bc.navigation_code(error)
        if code == "dns" and route is not None and self._admits(route) is None:
            code = "policy"
        return bc.navigation_failure(code)

    def _landed(self, name, command, result, route=None):
        """Shape a result whose page may have moved; check where it landed."""
        bc = _bc()
        if result == UNKNOWN_RESULT or "url" not in result:
            return result
        shaped = {key: value for key, value in result.items() if key != "url"}
        if bc._error_page(result["url"]):
            # Chrome's error page is a failed load, not a policy decision. Only
            # a reload has a known intended route; policy is named only when
            # current policy denies it. Later actions still need a navigation.
            self.last_route = None
            if (command["action"] == "reload" and route is not None
                    and self._admits(route) is None):
                shaped.update(bc.navigation_failure("policy"))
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
            if _bc()._error_page(url):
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
        bc = _bc()
        action = command["action"]
        if action in ("navigate", "back", "reload", "tab"):
            # A page that may have changed: earlier refs no longer apply.
            self.outline = None
        if result == UNKNOWN_RESULT:
            return bc._tool_result(name, result)
        if action == "navigate" and "error" in result:
            return canonical(self._navigation_failed(result["error"], route))
        if action == "navigate" and "page" in result and self._landing_admitted(result["page"]["url"]) is None:
            # The page text is shown only from an address current policy admits, as a read's is.
            result = {}
        if result.get("blocked") is True:
            if action == "upload":
                return bc.browser_refusal(UPLOAD_BLOCKED)
            return bc._tool_result(name, {"outcome": "dialog-open", "dialog": result["dialog"],
                                          "next": DIALOG_BLOCKED})
        if "dialog" in result and action != "dialog":
            if action == "upload":
                # The dialog's message is page content, and an upload result holds none.
                return bc._tool_result(name, {"outcome": "dialog-opened", "next": UPLOAD_DIALOG})
            outcome = {"press": "pressed", "click-ref": "clicked", "type-ref": "typed",
                       "select": "selected", "reload": "reloaded", "back": "back"}.get(action, "sent")
            return bc._tool_result(name, {"outcome": outcome, "dialog": result["dialog"],
                                          "next": DIALOG_OPENED})
        stale = ("The page changed since the last browser.snapshot. Call browser.snapshot again "
                 "and use a new ref. Nothing ran.")
        if result.get("stale") is True:
            if action == "tab":
                self.tab_list = None
                return bc.browser_refusal("The tab list changed. Call browser.tabs again. Nothing ran.")
            self.outline = None
            return bc.browser_refusal(stale)
        if action == "screenshot":
            return self._screenshot_shaped(name, result)
        if action == "press":
            result = {"outcome": "pressed", "key": command["key"], **self._landed(name, command, result, route)}
        elif action == "click-ref":
            if result.get("outside") is True:
                return bc.browser_refusal("That element could not be brought into view. "
                                          "Call browser.snapshot again. Nothing ran.")
            result = {"outcome": "clicked", "ref": command["ref"], **self._landed(name, command, result, route)}
        if action in ("press", "click-ref") and isinstance(result.get("download"), dict):
            # The managed policy saves every download in this folder (ADR 0030).
            result["download"] = {**result["download"], "folder": DOWNLOAD_FOLDER}
            if result["download"]["state"] == "held":
                result["download"]["note"] = DOWNLOAD_HELD_NOTE
        elif action == "type-ref":
            if "rejected" in result:
                return bc._tool_result(name, {
                    "outcome": "input-rejected", "ref": command["ref"],
                    "kind": result["kind"], "reason": "read-only",
                    "note": "The browser command was forwarded and may have focused the field. "
                            "The relay reported that the field is read-only."})
            if "invalid" in result:
                return bc._tool_result(name, {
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
                return bc.browser_refusal(UPLOAD_REFUSALS[result["refused"]] + " Nothing ran.")
            result = {"outcome": "attached", "ref": command["ref"],
                      "file": {key: result[key] for key in ("name", "bytes", "sha256")},
                      "next": UPLOAD_NEXT}
        elif action == "select":
            if result.get("missing") is True:
                return bc.browser_refusal("That list has no such option; give the option's visible "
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
                return bc.browser_refusal("This dialog is not a prompt; answer it without text. "
                                          "Nothing ran.")
            else:
                result = {"outcome": "answered", "action": "accept" if command["accept"] else "dismiss"}
        return bc._tool_result(name, result)

    def _screenshot_shaped(self, name, result):
        """ADR 0296: the closed result of one screenshot, with no pixels and no page text.

        The PNG waits in ``images`` for the call's caller; the result keeps its size and digest."""
        bc = _bc()
        if not isinstance(result.get("png"), str):
            # A replayed outcome: the review store keeps no pixels (_retained_response).
            return bc.browser_refusal(VISION_NOT_HELD + " Nothing ran.")
        data = base64.b64decode(result["png"], validate=True)
        if len(data) > VISION_IMAGE_BYTES:
            return bc.browser_refusal(VISION_TOO_LARGE)
        width, height = bc.png_size(data)
        shaped = {"outcome": "ready", "media_type": "image/png", "width": width, "height": height,
                  "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(), "note": VISION_NOTE}
        url = result.get("url")
        if isinstance(url, str) and self._landing_admitted(url) is not None:
            # The address and title are shown only from an address current policy admits.
            shaped["url"] = url
            if isinstance(result.get("title"), str):
                shaped["title"] = result["title"][:256]
        self.screenshot = data
        return bc._tool_result(name, shaped)

    def _tabs_shaped(self, result):
        """List tabs by index; a tab policy does not admit shows no title or address."""
        bc = _bc()
        self.tab_list, tabs = [], []
        for index, tab in enumerate(result["tabs"], 1):
            self.tab_list.append((tab["target"], tab["url"]))
            if bc._error_page(tab["url"]):
                tabs.append({"index": index, "selected": tab["selected"], "loaded": False})
            elif self._landing_admitted(tab["url"]) is not None:
                tabs.append({"index": index, "selected": tab["selected"], "title": tab["title"],
                             "url": tab["url"]})
            else:
                tabs.append({"index": index, "selected": tab["selected"], "allowed": False})
        return {"tabs": tabs, "next": "Call browser.tab with an index to bring that tab to the front."}

    def _snapshot_shaped(self, result):
        """Keep the outline's refs, then shape the part the model asked for."""
        bc = _bc()
        if result["part"] > result["parts"]:
            return bc.browser_refusal(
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
        bc = _bc()
        if command["action"] != "type-ref":
            return command, None
        self.console.current(authority)
        node = self.outline["refs"][command["ref"]]
        if len(node) < 3:
            return command, None
        kind = node[2]
        if not bc.input_hint_valid(kind, command["text"]):
            return command, bc.browser_refusal(
                "The text does not match the %s input format reported by the last snapshot. "
                "Use %s or refresh the snapshot. The field edit was not forwarded."
                % (kind, INPUT_FORMATS[kind]))
        return {**command, "input_kind": kind}, None

    def _execute_bound(self, name, call_id, arguments):
        bc = _bc()
        command = self._resolved(bc._tool_command(name, arguments, self.features))
        if self.shared_visible:
            return self._execute_shared(name, call_id, command)
        route = bc._route(command["url"]) if command["action"] == "navigate" else self.last_route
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
        bc = _bc()
        request_id = self.request_id(call_id)
        authority = {
            "schema": 1, "owner": self.console.state["owner"],
            "generation": self.console.state["generation"], "window": self.window,
            "request": request_id, "run": self.run, "dispatch": self.dispatch,
            "call_id": call_id, "operation": name,
        }
        # An explicit navigation has its own destination. Check it before a
        # preflight can start Chrome; all other actions use the member's tab.
        route = bc._route(command["url"]) if command["action"] == "navigate" else None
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
            if bc._error_page(selected["url"]):
                raise ProviderDenied("Browser page did not load.")
            route = bc._route(selected["url"])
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
