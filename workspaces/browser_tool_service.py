"""Host endpoint for model browser tool calls (ADR 0030).

The model worker cannot reach the guardian, the audit service, or the guest
relay. This service holds them for one workspace generation and executes
one bound run's calls. The launcher binds the run to the guardian's window
and dispatch label; the worker only names a tool and its arguments.

Kernel peer credentials identify both callers, and the console below checks
the guardian and audit peers the same way. Those checks are application
guards. The console's single relay command per call is the broker boundary,
and it proves only that the relay answered, never a website outcome.
"""
import base64
import copy
import math
import time
from uuid import UUID

from .browser_console import (BrowserConsole, BrowserToolExecutor, DISPATCH_LABEL_LIMIT,
                              checked_browser_features)
from .desktop_authority import identity_checked
from .firecracker import ProviderDenied

BIND_FIELDS = frozenset({"action", "run", "window", "dispatch", "deadline", "reviewer"})
REVIEWER_FIELDS = frozenset({"socket", "uid", "binding"})
TOOL_FIELDS = frozenset({"action", "owner", "generation", "run", "call"})
CALL_FIELDS = frozenset({"id", "name", "arguments"})


def _identifier(value):
    if type(value) is not str or str(UUID(value)) != value:
        raise ValueError
    return value


# ADR 0110 (2026-11-14): one step of a run beside the member's desktop, bounded by the run deadline.
STEP_SECONDS = 90


def gateway_input_lock(socket_path, owner, generation):
    """The desktop gateway's input lock for one owner's open desktop, as one call per change."""
    import json
    import socket

    def lock(held, deadline, run):
        request = {'action': 'input_lock', 'owner': copy.deepcopy(owner), 'generation': generation,
                   'held': held, 'deadline': deadline, 'run': run}
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as channel:
            channel.settimeout(5)
            channel.connect(socket_path)
            channel.sendall(json.dumps(request, separators=(',', ':')).encode() + b'\n')
            data = b''
            while not data.endswith(b'\n') and len(data) <= 4096:
                part = channel.recv(4096)
                if not part:
                    break
                data += part
        reply = json.loads(data)
        result = reply.get('result') if isinstance(reply, dict) and reply.get('ok') is True else None
        if not isinstance(result, dict) or result.get('held') is not held:
            raise ProviderDenied('Desktop input lock unconfirmed.')
        return result
    return lock


class BrowserToolService:
    """One generation's browser tool endpoint; at most one bound run at a time."""

    def __init__(self, console, destinations, *, worker_uid, controller_uid, reviewer,
                 wall=time.time, shared_visible=True, features=(), client_service=None, input_lock=None,
                 session=None):
        if (not isinstance(console, BrowserConsole)
                or console.guardian_uid is None or console.audit_uid is None):
            raise ProviderDenied("Authenticated browser console required.")
        if (not callable(getattr(destinations, "resolve", None))
                or not callable(getattr(destinations, "available", None)) or not callable(wall)):
            raise ProviderDenied("Browser destination authority unavailable.")
        if not callable(reviewer):
            raise ProviderDenied("Browser tool reviewer factory unavailable.")
        if type(shared_visible) is not bool:
            raise ProviderDenied("Invalid shared browser configuration.")
        self.features = checked_browser_features(features)
        for uid in (worker_uid, controller_uid):
            if type(uid) is not int or uid < 0:
                raise ProviderDenied("Invalid browser tool caller identity.")
        if worker_uid == controller_uid:
            raise ProviderDenied("Browser tool callers must be distinct.")
        self.console, self.destinations = console, destinations
        self.worker_uid, self.controller_uid, self.wall = worker_uid, controller_uid, wall
        self.shared_visible = shared_visible
        # docs/editions.md: the configuration of the service that the tool client of a tool kind calls, or None.
        self.client_service = copy.deepcopy(client_service)
        # reviewer(socket, uid, binding) builds the run's governed reviewer.
        self.reviewer = reviewer
        if input_lock is not None and not callable(input_lock):
            raise ProviderDenied("Invalid browser input lock.")
        # input_lock(held, deadline, run) holds the member's desktop input for one step, or None.
        self.input_lock = input_lock
        if session is not None:
            # This run's commands go to its agent's own hidden Chrome. The launcher names a
            # session only for an image whose relay routes it, and never beside the member's desktop.
            from uuid import UUID
            from .browser_console import BROWSER_SESSION
            try:
                valid = type(session) is str and str(UUID(session)) == session
            except ValueError:
                valid = False
            if not valid or BROWSER_SESSION not in self.features or input_lock is not None:
                raise ProviderDenied("Invalid browser session.")
            relay = console.relay

            def session_relay(request):
                from .browser_console import GuestCommandRejected
                try:
                    return relay({**request, "session": session})
                except GuestCommandRejected as rejected:
                    # Rule A7: the guest could not start or reach this session's Chrome.
                    self.session_unavailable = rejected.reason == "unavailable"
                    raise
            console.relay = session_relay
            self.shared_visible = False
        self.session_unavailable = False
        self.binding = self.executor = None
        console.bind_reviewer(None)

    def _now(self):
        now = self.wall()
        if type(now) not in (int, float) or not math.isfinite(now):
            raise ProviderDenied("Browser tool clock unavailable.")
        return now

    def handle(self, request, uid):
        action = request.get("action") if isinstance(request, dict) else None
        if action in ("browser.bind", "browser.unbind"):
            if uid != self.controller_uid:
                raise ProviderDenied("Browser tool caller denied.")
            return self._bind(request) if action == "browser.bind" else self._unbind(request)
        if action == "browser.tool":
            if uid != self.worker_uid:
                raise ProviderDenied("Browser tool caller denied.")
            return self._tool(request)
        raise ProviderDenied("Unsupported browser tool operation.")

    def _bind(self, request):
        try:
            if set(request) - {"client_entry"} != BIND_FIELDS:
                raise ValueError
            entry = request.get("client_entry")
            if entry is not None and self.client_service is None:
                raise ValueError
            if entry is not None:
                # A tool kind checks the run's entry (its browser part ``service_entry``); the open edition
                # configures no such service.
                from .browser_console import browser_part
                entry = browser_part('service_entry')(entry)
            run, window = _identifier(request["run"]), _identifier(request["window"])
            dispatch, deadline, reviewer = request["dispatch"], request["deadline"], request["reviewer"]
            if (type(dispatch) is not str or not 1 <= len(dispatch) <= DISPATCH_LABEL_LIMIT
                    or type(deadline) not in (int, float) or not math.isfinite(deadline)
                    or type(reviewer) is not dict or set(reviewer) != REVIEWER_FIELDS
                    or type(reviewer["socket"]) is not str or not reviewer["socket"]
                    or type(reviewer["uid"]) is not int or reviewer["uid"] < 0
                    or type(reviewer["binding"]) is not dict
                    or reviewer["binding"].get("run") != run
                    or reviewer["binding"].get("owner") != self.console.state["owner"]
                    or reviewer["binding"].get("generation") != self.console.state["generation"]):
                raise ValueError
        except (ValueError, TypeError, AttributeError) as exc:
            raise ProviderDenied("Invalid browser tool binding.") from exc
        binding = {"run": run, "window": window, "dispatch": dispatch, "deadline": deadline,
                   "reviewer": copy.deepcopy(reviewer), "client_entry": entry}
        if self.binding is not None:
            # A repeated bind is idempotent; any other bound run holds the endpoint.
            if self.binding != binding:
                raise ProviderDenied("Browser tool endpoint is bound to another run.")
            return {"bound": True}
        evidence = getattr(self.console, 'evidence', None)
        if evidence is not None and run != evidence.binding.run:
            raise ProviderDenied('Browser database run conflicts.')
        if deadline <= self._now():
            raise ProviderDenied("Browser tool binding expired.")
        if self.destinations.available(owner=copy.deepcopy(self.console.state["owner"]),
                                       generation=self.console.state["generation"]) is not True:
            # No current hostname policy: the launcher declares no browser tool.
            raise ProviderDenied("Browser destination policy unavailable.")
        from .browser_console import OPEN_BROWSER_FEATURES
        features, client = self.features, None
        if entry is not None or features - OPEN_BROWSER_FEATURES:
            # docs/editions.md: the run's tool client and the features that it keeps, from a tool kind (its browser
            # part ``service_binding``).
            from .browser_console import browser_part, narrowed_browser_features
            from .edition import EditionRefused
            binding_part = browser_part('service_binding')
            if not callable(binding_part):
                raise EditionRefused('The browser service binding is malformed.')
            answer = binding_part(self.client_service, entry, list(features))
            if type(answer) is not tuple or len(answer) != 2:
                raise EditionRefused('The browser service binding must give features and a client.')
            features = narrowed_browser_features(features, answer[0])
            client = answer[1]
            if (client is None) != (entry is None) or client is not None and not callable(getattr(client, 'resolve', None)):
                raise EditionRefused('The browser service binding gives an invalid client.')
        executor = BrowserToolExecutor(self.console, run=run, window=window, dispatch=dispatch,
                                       destinations=self.destinations,
                                       shared_visible=self.shared_visible,
                                       features=features, tool_client=client,
                                       bot=None if entry is None else entry["bot"])
        try:
            governed = self.reviewer(reviewer["socket"], reviewer["uid"],
                                     copy.deepcopy(reviewer["binding"]))
            self.console.bind_reviewer(governed)
        except Exception as exc:
            self.console.bind_reviewer(None)
            raise ProviderDenied("Required browser reviewer unavailable.") from exc
        self.binding, self.executor = binding, executor
        return {"bound": True}

    def _unbind(self, request):
        if (not isinstance(request, dict) or set(request) != {"action", "run"}
                or self.binding is None or request["run"] != self.binding["run"]):
            raise ProviderDenied("Browser tool binding conflicts.")
        self.binding = self.executor = None
        self.console.bind_reviewer(None)
        return {"bound": False}

    def _tool(self, request):
        binding = self.binding
        try:
            if (set(request) != TOOL_FIELDS or not isinstance(request["call"], dict)
                    or set(request["call"]) != CALL_FIELDS):
                raise ValueError
            if (binding is None or request["run"] != binding["run"]
                    or request["owner"] != self.console.state["owner"]
                    or request["generation"] != self.console.state["generation"]):
                raise ValueError
        except (ValueError, TypeError, AttributeError) as exc:
            raise ProviderDenied("Browser tool binding denied.") from exc
        if self._now() >= binding["deadline"]:
            raise ProviderDenied("Browser tool binding expired.")
        grant = {"owner": copy.deepcopy(request["owner"]), "generation": request["generation"],
                 "run": request["run"]}
        if self.input_lock is None:
            return self._reply(grant, request["call"])
        # ADR 0110 (2026-11-14): the step runs only while the member's input is held.
        deadline = min(binding["deadline"], self._now() + STEP_SECONDS)
        try:
            self.input_lock(True, deadline, binding["run"])
        except Exception as exc:
            from .denials import DiagnosticDenied
            raise DiagnosticDenied("computer-input-busy") from exc
        try:
            return self._reply(grant, request["call"])
        finally:
            try:
                self.input_lock(False, deadline, binding["run"])
            except Exception:
                pass  # The gateway returns input at the step deadline.

    def _reply(self, grant, call):
        """One call's result; a browser_vision call's PNG goes with it to the worker only (ADR 0296)."""
        self.session_unavailable = False
        reply = {"content": self.executor.execute(grant, {}, copy.deepcopy(call))}
        if self.session_unavailable:
            from .browser_console import session_unavailable_result
            reply["content"] = session_unavailable_result(reply["content"])
        image = self.executor.take_image(call["id"])
        if image is not None:
            reply["image"] = base64.b64encode(image).decode("ascii")
        return reply


PROCESS_FIELDS = frozenset({
    "socket", "group", "state", "worker_uid", "controller_uid", "guardian", "audit", "vsock",
    "hostname", "statement", "dispatch", "deadline", "features", "database", "database_binding",
    "hostname_database", "hostname_context", "client_service",
})


def _capability(value):
    try:
        identity_checked(value)
    except (TypeError, ValueError):
        return False
    return True


def node_policy_context(dispatch, *, wall=time.time):
    """Current run policy from the node dispatch grant, read for every decision.

    The grant is the shared node record the worker is authorized by; the
    capability must still be in its ceiling and the grant must be unexpired.
    """
    def context(authority, command):
        grant = dispatch.check(authority["run"])
        if (grant.get("owner") != authority["owner"] or grant.get("generation") != authority["generation"]
                or grant.get("run") != authority["run"]):
            raise ProviderDenied("Browser tool grant conflicts.")
        now = wall()
        # The decision pins the run's permission revision, not the node revision.
        # The node revision also advances on every lease renewal, about every
        # 4.5 s, so a browser action whose review took that long was refused as
        # "Current browser policy denied." (iteration 486, 2026-10-02: every
        # navigation Claude Haiku 4.5 reviewed). A restriction still fails
        # closed: ``check`` rechecks the grant against the current node document
        # on every call (session epoch, ceiling within current policy, expiry),
        # and the ceiling and effect below are compared again before the action.
        revision = grant["permission_revision"]
        # The node ceiling mixes capabilities (bot:dispatch, desktop:window)
        # with connector operation grants (connector:<provider>:<operation>).
        # The browser decision rests on the capabilities, and the policy input
        # admits only the capability grammar, so a dotted operation grant made
        # every browser decision refuse as "Invalid frozen broker ceiling" in a
        # world launched with first-party writes (iteration 203, 2026-09-24).
        ceiling = sorted({value for value in grant["ceiling"] if _capability(value)})
        return {
            "ceiling": ceiling, "required_capability": "bot:dispatch",
            "restriction_revision": revision, "current_restriction_revision": revision,
            "policy_revisions": {"node": revision}, "current_policy_revisions": {"node": revision},
            "policy_effect": ("allow" if "bot:dispatch" in ceiling and now < grant["expires_at"]
                              else "deny"),
            "evaluated_at": now, "expires_at": grant["expires_at"], "reevaluate_at": grant["expires_at"],
        }
    return context


class LocalComputer:
    """How a run's browser tool service reaches its computer on this host: the guardian socket, the jail's vsock and
    the generation's hostname stores. The launcher of a computer that it reaches another way starts the service with
    its own class (``main``)."""
    # The configuration fields that this way of reaching the computer adds: none.
    FIELDS = frozenset()

    def __init__(self, config):
        if any(path is None for path in (config["guardian"]["socket"], config["vsock"])):
            raise ProviderDenied("Invalid browser tool service configuration.")
        self.config = config

    def destinations(self, hostname):
        """The run's destinations and the stores to close. The hostname stores are the selected
        PostgreSQL records of the generation's world, reached through the launcher's protected channel."""
        from pathlib import Path
        from .browser_destination import GenerationDestinations
        from .hostname_egress_generation_policy import GenerationHostnamePolicyStore
        from .hostname_policy_binding import HostnamePolicyBindingStore
        from .hostname_state import selected_child
        config = self.config
        hostname_records = hostname.enter_context(selected_child(config["hostname_database"],
                                                                 config["hostname_context"]))
        policies = GenerationHostnamePolicyStore(Path(config["hostname"]["policies"]),
                                                 records=hostname_records.world_records('policy'))
        bindings = HostnamePolicyBindingStore(Path(config["hostname"]["bindings"]),
                                              records=hostname_records.world_records('bindings'))
        return GenerationDestinations(policies, bindings), (policies, bindings)

    @staticmethod
    def console(*arguments, **options):
        return BrowserConsole(*arguments, **options)


def browser_tool_process(config, reach=LocalComputer):
    """Serve one run's browser tool endpoint until its deadline; run as the launcher's uid. ``reach`` is how the
    service reaches the run's computer (:class:`LocalComputer`)."""
    import os
    from pathlib import Path
    import resource
    import signal

    from .alignment import ActionReviewer
    from .browser_review import BrowserReviewStore
    from .service_rpc import serve
    from .node_authority import NodeAuthorityBinding
    from .node_dispatch import NodeDispatchClient
    from .policy_decision import PolicyDecisionStore
    from .reviewer_adapters import required_action_reviewer

    # Review and policy evidence live only in the PostgreSQL browser namespace
    # (ADR 0198); a configuration without it refuses before any effect.
    if type(config) is not dict:
        raise ProviderDenied("Invalid browser tool service configuration.")
    if set(config) - {"input_lock", "session", *reach.FIELDS} != PROCESS_FIELDS:
        raise ProviderDenied("Invalid browser tool service configuration.")
    computer = reach(config)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    statement = config["statement"]
    from .browser_execution_contract import BrowserNamespace
    from .browser_execution_database import BrowserConnectionFactory
    from .browser_execution_records import BrowserReviewRecords, BrowserPolicyRecords
    binding = config['database_binding']
    if (type(binding) is not dict or set(binding) != {'owner','run','generation'}
            or binding['owner'] != config['state']['owner']
            or binding['generation'] != config['state']['generation']):
        raise ProviderDenied('Browser database owner conflicts.')
    factory = BrowserConnectionFactory(config['database'], expected_uid=os.geteuid())
    evidence = factory.open_namespace(BrowserNamespace(statement=statement, **binding))
    reviews = BrowserReviewStore(BrowserReviewRecords(evidence), statement)
    decisions = PolicyDecisionStore.from_records(BrowserPolicyRecords(evidence), capacity=128)
    from contextlib import ExitStack
    hostname = ExitStack()
    destinations, stores = computer.destinations(hostname)
    dispatch = NodeDispatchClient(config["dispatch"]["socket"],
        binding=NodeAuthorityBinding(**config["dispatch"]["binding"]),
        server_uid=config["dispatch"]["server_uid"])

    def deny(statement, **request):
        raise ProviderDenied("No run reviewer is bound.")
    console = computer.console(
        config["state"], config["guardian"]["socket"],
        config["audit"]["socket"], config["vsock"],
        action_reviewer=ActionReviewer(statement, checker=deny, mode="required"),
        review_store=reviews, policy_store=decisions,
        policy_context=node_policy_context(dispatch), wall=time.time,
        guardian_uid=config["guardian"]["uid"], audit_uid=config["audit"]["uid"], evidence=evidence)
    service = BrowserToolService(
        console, destinations,
        worker_uid=config["worker_uid"], controller_uid=config["controller_uid"],
        features=config["features"], client_service=config["client_service"], session=config.get("session"),
        input_lock=(None if "input_lock" not in config else gateway_input_lock(
            config["input_lock"]["socket"], config["state"]["owner"], config["state"]["generation"])),
        reviewer=lambda path, uid, binding: required_action_reviewer(
            statement, action_class="computer-use", path=path, service_uid=uid, binding=binding))
    path = Path(config["socket"])
    try:
        with serve(path, service, group=config["group"]) as server:
            server.timeout = 0.2
            # The run deadline ends the endpoint even if the launcher never unbinds.
            while time.time() < config["deadline"] and os.getppid() != 1:
                server.handle_request()
    finally:
        path.unlink(missing_ok=True)
        for store in (reviews, decisions, *stores):
            store.close()
        hostname.close()
        evidence.close()
        factory.close()


def main(argv=None, reach=LocalComputer):
    """Run one service from its launcher's config file.

    A release ships this module compiled (ADR 0301), and `python -m` cannot run an extension
    module, so the launcher imports it and calls this function.
    """
    import argparse
    import json
    from pathlib import Path
    parser = argparse.ArgumentParser(description="Host endpoint for model browser tool calls.")
    parser.add_argument("--config", type=Path, required=True)
    arguments = parser.parse_args(argv)
    browser_tool_process(json.loads(arguments.config.read_text()), reach)


if __name__ == "__main__":
    main()
