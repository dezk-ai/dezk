"""Application-guard tests for the host browser tool endpoint; fakes qualify no boundary."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from uuid import uuid4

from testing.edition_test_support import commercial_support
from testing.hostname_state_test_support import SelectedHostnameStores
from .browser_console import NAVIGATED
from .alignment import ActionReviewer, check
from .browser_console import (BrowserConsole, BrowserToolClient, GuestCommandRejected, UNKNOWN_RESULT,
                              browser_host_tools)
from .browser_destination import GenerationDestinations
from .browser_review import BrowserReviewStore
from testing.review_fixture_records import fixture_review_store
from .browser_tool_service import BrowserToolService
from .firecracker import ProviderDenied
from .hostname_egress_generation_policy import (GenerationHostnamePolicyStore,
                                                compile_hostname_policy)
from .hostname_egress_runtime import generation_context
from .hostname_policy_binding import HostnamePolicyBindingStore
from testing.policy_fixture_records import fixture_policy_store
from .reviewer_adapters import GovernedActionReviewer

NOW = 1_800_000_000
WORKER, CONTROLLER, GUARDIAN, AUDIT = 5101, 0, 0, 5102
DISPATCH = "fixture-dispatch"


def source(mode="team-only", hostnames=("portal.example.com",)):
    return {
        "schema": 1, "mode": mode, "policy_revision": 1, "platform_revision": 1,
        "evaluated_at": NOW, "expires_at": NOW + 300,
        "company_defaults": [], "company_restrictions": [], "company_locks": [],
        "teams": [{"team": "11111111-1111-4111-8111-111111111111", "restrictions": [],
                   "grants": [{"hostname": name, "protocol": "https", "ports": [443],
                               "starts_at": None, "expires_at": None} for name in hostnames]}],
        "platform_denials": [], "mandatory_mediation": [],
    }


class GenerationStores:
    """Real host stores in a private directory, as the generation lifecycle keeps them."""

    def __init__(self, test, owner, generation=3):
        directory = TemporaryDirectory()
        test.addCleanup(directory.cleanup)
        root = Path(directory.name)
        root.chmod(0o700)
        self.owner, self.generation = owner, generation
        self.policies = GenerationHostnamePolicyStore(root / "policies.sqlite3", initialize=True)
        test.addCleanup(self.policies.close)
        self.bindings = HostnamePolicyBindingStore(root / "bindings.sqlite3", initialize=True)
        test.addCleanup(self.bindings.close)
        self.window = str(uuid4())
        self.policy = self.context = None

    def install(self, mode="team-only", **options):
        state = {"owner": self.owner, "generation": self.generation}
        self.context = generation_context(state, mode)
        self.policy = compile_hostname_policy(source(mode, **options))
        self.policies.install_compiled(self.context, self.policy)
        self.bindings.install(self.policy, owner=self.owner, generation=self.generation,
                              window=self.window, window_expires_at=NOW + 120, now=NOW)
        return self


class GenerationDestinationTests(SelectedHostnameStores, TestCase):
    reuse_hostname_connections = True

    def setUp(self):
        self.owner = {key: str(uuid4()) for key in ("tenant", "subject", "workspace")}
        self.now = NOW + 10
        self.stores = GenerationStores(self, self.owner)
        self.destinations = GenerationDestinations(
            self.stores.policies, self.stores.bindings, wall=lambda: self.now)

    def resolve(self, hostname="portal.example.com", scheme="https", port=443, **overrides):
        values = dict(owner=deepcopy(self.owner), generation=3, scheme=scheme,
                      hostname=hostname, port=port)
        values.update(overrides)
        return self.destinations.resolve(**values)


    def test_missing_fenced_closed_expired_or_foreign_authority_denies(self):
        with self.assertRaisesRegex(ProviderDenied, "not admitted"):
            self.resolve()
        self.stores.install()
        self.resolve()
        for change in ("generation", "owner", "expired"):
            with self.subTest(change=change), self.assertRaisesRegex(ProviderDenied, "not admitted"):
                if change == "generation":
                    self.resolve(generation=4)
                elif change == "owner":
                    self.resolve(owner={**self.owner, "subject": str(uuid4())})
                else:
                    self.now = NOW + 120
                    try:
                        self.resolve()
                    finally:
                        self.now = NOW + 10
        self.stores.bindings.close_window(owner=self.owner, generation=3, window=self.stores.window)
        with self.assertRaisesRegex(ProviderDenied, "not admitted"):
            self.resolve()
        # docs/editions.md (owner decision Q7): the destinations of a computer on another host are the extension's.
        support = commercial_support()
        if support is not None:
            support.host_link_checks.published_destinations(self)


class BrowserToolServiceTests(SelectedHostnameStores, TestCase):
    reuse_hostname_connections = True

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        root.chmod(0o700)
        self.owner = {key: str(uuid4()) for key in ("tenant", "subject", "workspace")}
        self.state = {"owner": self.owner, "generation": 3}
        self.window, self.run = str(uuid4()), str(uuid4())
        self.now = NOW + 10
        self.reviews = []
        self.during_review = None

        def required_pass(statement, *, subject, content, operation, mode):
            self.reviews.append(deepcopy(content))
            if self.during_review is not None:
                self.during_review()
            return {**check(statement, subject=subject, content=content,
                            operation=operation, mode=mode),
                    "decision": "pass", "reason": "Synthetic computer review passed."}
        statement = {"published": True, "version": 2, "guidance": "Protect customer trust."}
        reviews = fixture_review_store(BrowserReviewStore, statement)
        self.addCleanup(reviews.close)
        self.policy_store = fixture_policy_store(capacity=64)
        self.addCleanup(self.policy_store.close)
        policy = {
            "ceiling": ["browser:automate"], "required_capability": "browser:automate",
            "restriction_revision": 1, "current_restriction_revision": 1,
            "policy_revisions": {"company": 1}, "current_policy_revisions": {"company": 1},
            "policy_effect": "allow", "evaluated_at": self.now,
            "reevaluate_at": self.now + 60, "expires_at": self.now + 60,
        }
        self.required_pass, self.statement = required_pass, statement
        self.reviewer_calls = []
        self.reviewer_available = True

        def governed(path, uid, binding):
            self.reviewer_calls.append((path, uid, deepcopy(binding)))
            if not self.reviewer_available:
                raise ProviderDenied("Independent reviewer unavailable.")
            reviewer = GovernedActionReviewer(statement, action_class="computer-use",
                                              path=path, service_uid=uid, binding=binding)
            reviewer.checker = reviewer._configured_checker = required_pass
            return reviewer
        self.governed = governed
        self.console = BrowserConsole(
            self.state, "unused", "unused", "unused",
            action_reviewer=ActionReviewer(statement, checker=required_pass, mode="required"),
            review_store=reviews, policy_store=self.policy_store,
            policy_context=lambda authority, command: deepcopy(policy),
            wall=lambda: self.now, guardian_uid=GUARDIAN, audit_uid=AUDIT)
        self.status = dict(self.state, active=True, window=self.window, mode="automated",
                           dispatch=DISPATCH)
        self.console.guard = lambda request: dict(self.status)
        self.audit, self.forwarded = [], []
        self.console.audit = self.record
        self.console.relay = self.relay
        self.replies = {
            "navigate": {}, "click": {}, "type": {},
            "read": {"url": "https://portal.example.com/", "title": "Portal", "text": "Invoices"},
            "find": {"matches": [{"label": "Invoices", "role": "link", "x": 40, "y": 60}]},
        }
        self.stores = GenerationStores(self, self.owner).install()
        destinations = GenerationDestinations(self.stores.policies, self.stores.bindings,
                                              wall=lambda: self.now)
        self.service = BrowserToolService(self.console, destinations, worker_uid=WORKER,
                                          controller_uid=CONTROLLER, reviewer=governed,
                                          wall=lambda: self.now, shared_visible=False)
        self.bind()

    def record(self, request):
        self.audit.append(deepcopy(request))
        return request["event"] if request["action"] == "reserve" else True

    def relay(self, request):
        self.forwarded.append(deepcopy(request))
        return deepcopy(self.replies[request["action"]])

    def bind(self, **overrides):
        request = {"action": "browser.bind", "run": self.run, "window": self.window,
                   "dispatch": DISPATCH, "deadline": self.now + 100,
                   "reviewer": self.reviewer_handle(), **overrides}
        return self.service.handle(request, CONTROLLER)

    def reviewer_handle(self, run=None):
        return {"socket": "/run/reviewer.sock", "uid": 0,
                "binding": {"owner": deepcopy(self.owner), "generation": 3, "run": run or self.run,
                            "policy_input_digest": "a" * 64}}

    def tool(self, name, uid=WORKER, **arguments):
        request = {"action": "browser.tool", "owner": deepcopy(self.owner), "generation": 3,
                   "run": self.run, "call": {"id": str(uuid4()), "name": name,
                                             "arguments": arguments}}
        reply = self.service.handle(request, uid)
        return json.loads(reply["content"])

    def navigate(self, url="https://portal.example.com/invoices"):
        return self.tool("browser.navigate", url=url)

    def enable_shared_browser(self):
        self.service.handle({'action': 'browser.unbind', 'run': self.run}, CONTROLLER)
        self.service = BrowserToolService(
            self.console, self.service.destinations, worker_uid=WORKER,
            controller_uid=CONTROLLER, reviewer=self.governed, wall=lambda: self.now)
        self.bind()
        self.assertTrue(self.service.executor.shared_visible)


    def test_guest_rejection_during_initial_preflight_refuses_read(self):
        self.enable_shared_browser()
        selected = {'target': 'member-tab', 'url': 'https://portal.example.com/invoices',
                    'selected': True}
        inspections = 0

        def relay(request):
            nonlocal inspections
            self.forwarded.append(deepcopy(request))
            if request['action'] == 'inspect-selected':
                inspections += 1
                if inspections == 3:
                    raise GuestCommandRejected('Guest browser command rejected.')
                return deepcopy(selected)
            return deepcopy(self.replies[request['action']])

        self.console.relay = relay
        self.assertEqual(self.navigate(), NAVIGATED)
        self.assertRefused('Wait for navigation to settle', self.tool('browser.read'))
        self.assertEqual([item['action'] for item in self.forwarded],
                         ['inspect-selected', 'inspect-selected', 'navigate', 'inspect-selected'])
        self.assertEqual(len(self.reviews), 1)
        self.assertEqual(self.tool('browser.read'), self.replies['read'])
        self.assertEqual([item['action'] for item in self.forwarded][-3:],
                         ['inspect-selected', 'inspect-selected', 'read'])
        self.assertEqual(len(self.reviews), 2)

    def test_guest_rejection_after_read_forwarding_remains_unknown(self):
        self.enable_shared_browser()
        selected = {'target': 'member-tab', 'url': 'https://portal.example.com/invoices',
                    'selected': True}

        def relay(request):
            self.forwarded.append(deepcopy(request))
            if request['action'] == 'inspect-selected':
                return deepcopy(selected)
            raise GuestCommandRejected('Guest browser command rejected.')

        self.console.relay = relay
        self.assertEqual(self.tool('browser.read'), UNKNOWN_RESULT)
        self.assertEqual([item['action'] for item in self.forwarded],
                         ['inspect-selected', 'inspect-selected', 'read'])
        self.assertEqual([item['outcome'] for item in self.audit if item['action'] == 'finish'],
                         ['created', 'created', 'unknown'])
        self.check_tool_client_tools()

    def check_tool_client_tools(self):
        """docs/editions.md: a bind that names a tool client entry refuses without the service configuration of a
        tool kind, which the open edition never has. The plugin checks the tools of its tool kind
        (``tool_kind_checks.service_tools``)."""
        with self.assertRaises(ProviderDenied):
            self.bind(client_entry={'bot': str(uuid4()), 'dispatch': str(uuid4())})
        support = commercial_support()
        if support is not None:
            support.tool_kind_checks.service_tools(self, BrowserToolService, WORKER, CONTROLLER, GuestCommandRejected)


    def test_unrestored_blank_page_allows_explicit_navigation_only(self):
        self.enable_shared_browser()
        self.console.relay = lambda request: (
            {'target': 'blank-tab', 'url': 'about:blank', 'selected': False}
            if request['action'] == 'inspect-selected' else
            self.forwarded.append(deepcopy(request)) or {})
        self.assertRefused('Navigate first', self.tool('browser.read'))
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.navigate(), NAVIGATED)
        self.assertEqual(self.forwarded[-1]['target'], 'blank-tab')

    def blank_until_loaded(self):
        """The guest relay's view of a slow navigation: it returns {} before the
        page commits, so the sole tab stays blank until `loaded` is set."""
        self.loaded = False
        blank = {'target': 'blank-tab', 'url': 'about:blank', 'selected': False}
        page = {'target': 'blank-tab', 'url': 'https://portal.example.com/invoices',
                'selected': True}

        def relay(request):
            self.forwarded.append(deepcopy(request))
            if request['action'] == 'inspect-selected':
                return deepcopy(page if self.loaded else blank)
            return deepcopy(self.replies[request['action']])
        self.console.relay = relay

    def test_read_after_this_runs_slow_navigation_says_it_is_still_loading(self):
        """Iteration 462 run cc4ec860: two reads after a slow navigate were told
        the page "could not be confirmed", and the model answered from memory."""
        self.enable_shared_browser()
        self.blank_until_loaded()
        self.assertEqual(self.navigate(), NAVIGATED)
        reviews, decisions = len(self.reviews), len(self.audit)
        for name, arguments in (('browser.read', {}), ('browser.find', {'text': 'Invoices'}),
                                ('browser.click', {'x': 1, 'y': 1}), ('browser.type', {'text': 'x'})):
            with self.subTest(name=name):
                result = self.tool(name, **arguments)
                self.assertRefused('has not loaded yet', result)
                self.assertIn('Call the same browser tool again', result['refused'])
                self.assertEqual(self.forwarded[-1]['action'], 'inspect-selected')
        self.assertEqual(len(self.reviews), reviews)
        # A command reservation carries its review digests; a preflight's does not.
        self.assertFalse(any(item['action'] == 'reserve' and 'review_proposal_digest' in item['metadata']
                             for item in self.audit[decisions:]))
        self.loaded = True
        self.assertEqual(self.tool('browser.read'), self.replies['read'])
        self.assertEqual(self.forwarded[-1]['action'], 'read')

    def test_loading_refusal_needs_this_runs_own_forwarded_navigation(self):
        self.enable_shared_browser()
        self.blank_until_loaded()
        self.assertEqual(self.navigate(), NAVIGATED)
        # A later run binds the same endpoint: the earlier run's navigation is
        # not this run's, so a blank tab means it has not opened a page.
        self.service.handle({'action': 'browser.unbind', 'run': self.run}, CONTROLLER)
        self.run = str(uuid4())
        self.bind()
        self.assertRefused('Navigate first', self.tool('browser.read'))
        # A navigation refused before forwarding does not count either.
        self.assertRefused('Only http and https', self.navigate('file:///etc/passwd'))
        self.assertRefused('Navigate first', self.tool('browser.read'))

    def test_unrestored_member_page_still_cannot_be_confirmed(self):
        self.enable_shared_browser()
        self.console.relay = lambda request: (
            {'target': 'member-tab', 'url': 'https://portal.example.com/', 'selected': False}
            if request['action'] == 'inspect-selected' else self.fail('Relay reached'))
        self.assertRefused('could not be confirmed', self.tool('browser.read'))

    def assertRefused(self, reason, result):
        """A denial before the relay is a result the model reads: nothing ran,
        and the reason says what to do (a read with no navigate first ended a
        member's turn "outcome unconfirmed", 2026-09-24)."""
        value = result if isinstance(result, dict) else json.loads(result)
        self.assertEqual(set(value), {"ran", "refused"})
        self.assertIs(value["ran"], False)
        self.assertIn(reason, value["refused"])
        self.assertTrue(value["refused"].endswith("Nothing ran."))


    def test_a_non_web_address_or_oversized_text_is_a_refusal_the_model_reads(self):
        """file:///etc/passwd ended the turn instead of telling the model
        (iteration 354, 2026-09-27)."""
        for url in ("file:///etc/passwd", "javascript:alert(1)", "chrome://settings",
                    "https://user:secret@portal.example.com/"):
            with self.subTest(url=url):
                self.assertRefused("Only http and https", self.navigate(url))
        self.assertRefused("not valid", self.navigate("https://portal.example.com/\x01"))
        self.assertEqual((self.reviews, self.forwarded, self.audit), ([], [], []))

    def test_navigation_outside_policy_or_to_port_zero_denies_before_any_record(self):
        for url in ("https://other.example.com/", "http://portal.example.com/",
                    "https://portal.example.com:0/", "https://portal.example.com:8443/"):
            with self.subTest(url=url):
                self.assertRefused("not allowed by this workspace's network policy", self.navigate(url))
        self.assertEqual((self.reviews, self.forwarded, self.audit), ([], [], []))
        self.assertRefused("Navigate first", self.tool("browser.read"))

    def test_destination_revoked_during_review_denies_without_forwarding(self):
        def revoke():
            self.stores.bindings.close_window(owner=self.owner, generation=3,
                                              window=self.stores.window)
        self.during_review = revoke
        self.assertRefused("Access to that site changed", self.navigate())
        self.assertEqual(self.forwarded, [])
        self.assertEqual([item["outcome"] for item in self.audit if item["action"] == "finish"],
                         ["denied"])


    def test_a_denied_navigation_keeps_the_previous_admitted_route(self):
        self.navigate()
        self.assertRefused("not allowed by this workspace's network policy", self.navigate("https://other.example.com/"))
        self.assertEqual(self.tool("browser.read"), self.replies["read"])
        self.assertEqual(self.forwarded[-1]["action"], "read")

    def enable_console_v2(self, shared=False, v3=False, extra=()):
        """Rebind the run as for an image labelled browser-console-v2, and v3 if asked."""
        self.service.handle({'action': 'browser.unbind', 'run': self.run}, CONTROLLER)
        self.service = BrowserToolService(
            self.console, self.service.destinations, worker_uid=WORKER,
            controller_uid=CONTROLLER, reviewer=self.governed, wall=lambda: self.now,
            shared_visible=shared,
            features=['browser-console-v2'] + (['browser-console-v3'] if v3 else []) + list(extra))
        self.bind()
        self.replies.update(
            press={"url": "https://portal.example.com/search?q=invoices"},
            scroll={"position": 0.25, "text": "Invoices in view"},
            read={"url": "https://portal.example.com/", "title": "Portal", "text": "Invoices",
                  "part": 1, "parts": 3, "characters": 20000,
                  "links": [{"text": "Next", "url": "https://portal.example.com/2"}]})


    def test_press_is_one_reviewed_decided_audited_relay_command(self):
        self.enable_console_v2()
        self.navigate()
        result = self.tool("browser.press", key="Enter")
        self.assertEqual(result, {"outcome": "pressed", "key": "Enter",
                                  "url": "https://portal.example.com/search?q=invoices"})
        self.assertEqual(self.forwarded[-1], {"action": "press", "key": "Enter"})
        self.assertEqual((self.reviews[-1]["operation"], self.reviews[-1]["class"],
                          self.reviews[-1]["arguments"]), ("browser.press", "computer-use", {"key": "Enter"}))
        request = self.reviews[-1]["authority"]["request"]
        policy = self.policy_store.policy_input(request)
        self.assertEqual((policy["operation"], policy["operation_class"]), ("browser.press", "computer-use"))
        self.assertEqual(self.policy_store.inspect(request)["outcome"]["state"], "confirmed")
        reserve = [item for item in self.audit if item["action"] == "reserve"][-1]
        self.assertEqual((reserve["metadata"]["action"], reserve["metadata"]["run"]), ("press", self.run))
        self.assertEqual([item["outcome"] for item in self.audit if item["action"] == "finish"],
                         ["created", "created"])
        browser_tools = browser_host_tools(self.service.executor)
        self.assertEqual((browser_tools["browser.press"]["action_class"],
                          browser_tools["browser.press"]["review"]), ("computer-use", "executor"))
        # ADR 0110 (2026-11-14): beside the member's desktop, each step holds the member's input.
        locks = []
        self.service.input_lock = lambda held, deadline, run: locks.append((held, len(self.forwarded), deadline, run))
        before = len(self.forwarded)
        self.tool("browser.press", key="Enter")
        self.assertEqual([(held, sent, run) for held, sent, _, run in locks],
                         [(True, before, self.run), (False, before + 1, self.run)])
        self.assertEqual(locks[0][2], min(self.now + 100, self.now + 90))
        def refused(held, deadline, run):
            raise ProviderDenied("Desktop input lock unconfirmed.")
        self.service.input_lock = refused
        from .denials import DiagnosticDenied
        with self.assertRaises(DiagnosticDenied) as busy:
            self.tool("browser.press", key="Enter")
        self.assertEqual(busy.exception.diagnostic["code"], "computer-input-busy")
        self.assertEqual(len(self.forwarded), before + 1)

    def test_only_the_closed_keys_can_be_pressed(self):
        self.enable_console_v2()
        self.navigate()
        before = (len(self.reviews), len(self.forwarded), len(self.audit))
        for key in ("F5", "Control+A", "enter", "a", "", 13, None, ["Enter"]):
            with self.subTest(key=key):
                self.assertRefused("key is not supported", self.tool("browser.press", key=key))
        self.assertRefused("browser.press does not take one of the arguments", self.tool("browser.press", key="Enter", times=2))
        self.assertRefused("browser.press needs key.", self.tool("browser.press"))
        self.assertEqual((len(self.reviews), len(self.forwarded), len(self.audit)), before)
        for key in ("Enter", "Tab", "Shift+Tab", "Escape", "Backspace", "Delete", "ArrowUp",
                    "ArrowDown", "ArrowLeft", "ArrowRight", "Home", "End", "PageUp", "PageDown", "Space"):
            with self.subTest(key=key):
                self.assertEqual(self.tool("browser.press", key=key)["key"], key)
                self.assertEqual(self.forwarded[-1], {"action": "press", "key": key})

    def test_a_press_that_leaves_policy_is_withheld_and_later_actions_refused(self):
        self.enable_console_v2()
        self.navigate()
        self.replies["press"] = {"url": "https://other.example.com/landing"}
        result = self.tool("browser.press", key="Enter")
        self.assertEqual(result["outcome"], "pressed")
        self.assertNotIn("url", result)
        self.assertIn("network policy does not allow", result["moved"])
        self.assertNotIn("other.example.com", json.dumps(result))
        forwarded = len(self.forwarded)
        self.assertRefused("Navigate first", self.tool("browser.read"))
        self.assertEqual(len(self.forwarded), forwarded)
        # A navigation the host admits restores the route.
        self.navigate()
        self.replies["press"] = {}
        self.assertEqual(self.tool("browser.press", key="Tab"), {"outcome": "pressed", "key": "Tab"})
        self.assertEqual(self.tool("browser.read")["text"], "Invoices")

    def test_a_press_that_lands_on_another_admitted_page_keeps_the_host_route(self):
        self.enable_console_v2()
        self.navigate()
        route = self.service.executor.last_route
        self.tool("browser.press", key="Enter")
        self.assertEqual(self.service.executor.last_route, route)


    def test_read_pages_are_bounded_and_an_absent_part_is_a_refusal(self):
        self.enable_console_v2()
        self.navigate()
        first = self.tool("browser.read")
        self.assertEqual(self.forwarded[-1], {"action": "read", "part": 1})
        self.assertEqual((first["part"], first["parts"], first["characters"]), (1, 3, 20000))
        self.assertIn("Part 1 of 3", first["note"])
        self.assertIn("part 2", first["note"])
        self.assertEqual(first["links"], self.replies["read"]["links"])
        for part in (0, 65, -1, "2", True, 1.5, None):
            with self.subTest(part=part):
                self.assertRefused("Ask for a part from 1 to 64", self.tool("browser.read", part=part))
        self.assertEqual(self.forwarded[-1], {"action": "read", "part": 1})
        self.replies["read"] = {"url": "https://portal.example.com/", "title": "Portal", "text": "",
                                "part": 7, "parts": 3, "characters": 20000}
        self.assertRefused("This page has 3 parts", self.tool("browser.read", part=7))
        last = {"url": "https://portal.example.com/", "title": "Portal", "text": "end",
                "part": 3, "parts": 3, "characters": 20000}
        self.replies["read"] = last
        self.assertNotIn("for more", self.tool("browser.read", part=3)["note"])
        # A reply that does not answer the part asked for is uncertain, not a page.
        for reply in ({**last, "part": 2}, {**last, "parts": 0}, {**last, "parts": 65},
                      {**last, "links": [{"text": "x", "url": "https://portal.example.com/"}]},
                      {**last, "part": 3, "parts": 2, "text": "past the end"},
                      {**last, "characters": "many"}, {key: value for key, value in last.items()
                                                       if key != "characters"}):
            with self.subTest(reply=reply):
                self.replies["read"] = reply
                self.assertEqual(self.tool("browser.read", part=3), UNKNOWN_RESULT)
        # A navigation can return part 1 of the page; it is shaped as a read of part 1.
        page = {"url": "https://portal.example.com/invoices", "title": "Invoices", "text": "Invoice 42",
                "part": 1, "parts": 2, "characters": 9000}
        self.replies["navigate"] = {"page": page}
        landed = self.navigate()
        self.assertEqual((landed["outcome"], landed["text"], landed["parts"]), ("navigated", "Invoice 42", 2))
        self.assertIn("do not call browser.read for part 1", landed["next"])
        self.assertIn("part 2", landed["note"])
        # A page that landed outside current policy shows no text, as a read there would not.
        self.replies["navigate"] = {"page": {**page, "url": "https://elsewhere.example.net/"}}
        self.assertEqual(self.navigate(), NAVIGATED)
        for reply in ({"page": {**page, "part": 2}}, {"page": "Invoice 42"}, {"page": page, "error": "x"}):
            with self.subTest(reply=reply):
                self.replies["navigate"] = reply
                self.assertEqual(self.navigate(), UNKNOWN_RESULT)

    def test_scroll_directions_are_closed_and_results_bounded(self):
        self.enable_console_v2()
        self.navigate()
        for direction in ("up", "down", "top", "bottom"):
            with self.subTest(direction=direction):
                result = self.tool("browser.scroll", direction=direction)
                self.assertEqual(self.forwarded[-1], {"action": "scroll", "direction": direction})
                self.assertEqual((result["position"], result["visible_text"]), (0.25, "Invoices in view"))
                self.assertIn("browser.read", result["next"])
        forwarded = len(self.forwarded)
        for direction in ("left", "Down", "", 1):
            with self.subTest(direction=direction):
                self.assertRefused("Scroll up, down, top or bottom",
                                   self.tool("browser.scroll", direction=direction))
        self.assertEqual(len(self.forwarded), forwarded)
        for reply in ({"position": 1.5, "text": ""}, {"position": "top", "text": ""},
                      {"position": 0.5, "text": "x" * 2049}, {"position": 0.5},
                      {"position": float("nan"), "text": ""}):
            with self.subTest(reply=reply):
                self.replies["scroll"] = reply
                self.assertEqual(self.tool("browser.scroll", direction="down"), UNKNOWN_RESULT)
        # Down with screens moves several screens in one call; 1 keeps the earlier command.
        self.replies["scroll"] = {"position": 0.6, "text": "Post 1\nPost 2", "screens": 4}
        result = self.tool("browser.scroll", direction="down", screens=4)
        self.assertEqual(self.forwarded[-1], {"action": "scroll", "direction": "down", "screens": 4})
        self.assertEqual((result["screens"], result["text"], result["position"]), (4, "Post 1\nPost 2", 0.6))
        self.replies["scroll"] = {"position": 0.25, "text": "Invoices in view"}
        self.tool("browser.scroll", direction="up", screens=1)
        self.assertEqual(self.forwarded[-1], {"action": "scroll", "direction": "up"})
        forwarded = len(self.forwarded)
        for direction, screens in (("up", 2), ("down", 9), ("down", 0), ("down", "4"), ("bottom", 3)):
            with self.subTest(screens=screens, direction=direction):
                self.assertRefused("from 1 to 8", self.tool("browser.scroll", direction=direction, screens=screens))
        self.assertEqual(len(self.forwarded), forwarded)
        self.replies["scroll"] = {"position": 0.5, "text": "x" * (12 * 1024 + 1), "screens": 3}
        self.assertEqual(self.tool("browser.scroll", direction="down", screens=3), UNKNOWN_RESULT)
        # End exists only for an image whose relay loads a page to its end; it returns read parts.
        self.assertRefused("Scroll up, down, top or bottom", self.tool("browser.scroll", direction="end"))
        self.enable_console_v2(extra=['browser-scroll-end-v1'])
        self.navigate()
        self.replies["scroll"] = {"position": 1.0, "loads": 9, "complete": True, "parts": 3, "characters": 20000}
        result = self.tool("browser.scroll", direction="end")
        self.assertEqual(self.forwarded[-1], {"action": "scroll", "direction": "end"})
        self.assertEqual((result["parts"], result["complete"]), (3, True))
        self.assertIn("part 1, then each part up to 3", result["next"])
        self.replies["scroll"] = {"position": 1.0, "loads": 4, "complete": False, "parts": 2, "characters": 9000}
        self.assertIn("end again", self.tool("browser.scroll", direction="end")["next"])
        for reply in ({"position": 1.0, "loads": 41, "complete": True, "parts": 3, "characters": 1},
                      {"position": 1.0, "loads": 1, "complete": True, "parts": 3, "characters": 1, "text": "x"},
                      {"position": 1.0, "text": "x"}):
            with self.subTest(reply=reply):
                self.replies["scroll"] = reply
                self.assertEqual(self.tool("browser.scroll", direction="end"), UNKNOWN_RESULT)
        self.assertRefused("from 1 to 8", self.tool("browser.scroll", direction="end", screens=3))

    OUTLINE = {"snapshot": "0123456789abcdef", "url": "https://portal.example.com/form",
               "title": "Form", "part": 1, "parts": 2, "count": 3, "more": False,
               "frames": {"same_origin": 1, "cross_origin": 1},
               "nodes": [{"ref": "e1", "role": "textbox", "name": "User name", "value": "old"},
                         {"ref": "e2", "role": "combobox", "name": "Colour", "value": "Red"}]}

    def outline_service(self, shared=False, v3=False):
        self.enable_console_v2(shared=shared, v3=v3)
        self.replies.update(snapshot=deepcopy(self.OUTLINE), **{
            "click-ref": {}, "type-ref": {}, "select": {"selected": "Green"},
            "back": {"url": "https://portal.example.com/previous"},
            "reload": {"url": "https://portal.example.com/form"}, "dialog": {"handled": True},
            "tabs": {"tabs": [
                {"target": "tab-a", "url": "https://portal.example.com/a", "title": "A", "selected": True},
                {"target": "tab-b", "url": "https://other.example.com/b", "title": "Secret", "selected": False}]},
            "tab": {"url": "https://portal.example.com/a"}})
        if not shared:
            self.navigate()

    def test_an_old_image_refuses_the_outline_navigation_and_dialog_tools(self):
        self.navigate()
        for name, arguments in (("browser.snapshot", {}), ("browser.select", {"ref": "e1", "value": "x"}),
                                ("browser.back", {}), ("browser.reload", {}), ("browser.tabs", {}),
                                ("browser.tab", {"index": 1}), ("browser.dialog", {"action": "accept"})):
            with self.subTest(name=name):
                self.assertRefused("does not exist", self.tool(name, **arguments))
        self.assertRefused("browser.click needs x and y.", self.tool("browser.click", ref="e1"))
        self.assertRefused("browser.type does not take one of the arguments", self.tool("browser.type", ref="e1", text="x"))
        self.assertEqual([item["action"] for item in self.forwarded], ["navigate"])

    def test_snapshot_refs_drive_click_type_and_select_with_their_role_and_name(self):
        self.outline_service()
        first = self.tool("browser.snapshot")
        self.assertEqual(self.forwarded[-1], {"action": "snapshot", "part": 1})
        self.assertEqual([node["ref"] for node in first["nodes"]], ["e1", "e2"])
        self.assertIn("Part 1 of 2", first["note"])
        self.assertIn("other sites are not included", first["note"])
        self.assertEqual(first["frames"], {"same_origin": 1, "cross_origin": 1})
        self.replies["snapshot"] = {**deepcopy(self.OUTLINE), "part": 2,
                                    "nodes": [{"ref": "e3", "role": "button", "name": "Save"}]}
        self.tool("browser.snapshot", part=2)
        self.assertEqual(self.tool("browser.click", ref="e3"), {"outcome": "clicked", "ref": "e3"})
        self.assertEqual(self.forwarded[-1], {"action": "click-ref", "ref": "e3", "role": "button", "name": "Save"})
        # A click that started a download says so, with the folder the policy saves to.
        self.replies["click-ref"] = {"download": {"name": "report.pdf", "bytes": 616, "state": "completed"}}
        self.assertEqual(self.tool("browser.click", ref="e3")["download"],
                         {"name": "report.pdf", "bytes": 616, "state": "completed",
                          "folder": "/run/workspace/home/Downloads"})
        # A download Chrome's check held is reported with a closed note.
        from workspaces.browser_console import DOWNLOAD_HELD_NOTE
        self.replies["click-ref"] = {"download": {"name": "badrep.exe", "bytes": 267, "state": "held"}}
        self.assertEqual(self.tool("browser.click", ref="e3")["download"],
                         {"name": "badrep.exe", "bytes": 267, "state": "held",
                          "folder": "/run/workspace/home/Downloads", "note": DOWNLOAD_HELD_NOTE})
        self.replies["click-ref"] = {"download": {"name": "../report.pdf", "bytes": 616, "state": "completed"}}
        # A name that is not a plain file name fails closed as an unknown outcome.
        self.assertEqual(self.tool("browser.click", ref="e3"), {"outcome": "unknown"})
        self.replies["click-ref"] = {}
        self.assertEqual(self.reviews[-1]["arguments"], {"ref": "e3", "role": "button", "name": "Save"})
        self.assertEqual(self.tool("browser.type", ref="e1", text="new name"), {"outcome": "typed", "ref": "e1"})
        self.assertEqual(self.forwarded[-1], {"action": "type-ref", "ref": "e1", "role": "textbox",
                                              "name": "User name", "text": "new name"})
        self.assertEqual(self.tool("browser.select", ref="e2", value="Green"),
                         {"outcome": "selected", "ref": "e2", "option": "Green"})
        self.assertEqual(self.forwarded[-1]["value"], "Green")
        # The coordinate click and plain type still work beside refs.
        self.assertEqual(self.tool("browser.click", x=1, y=2), {})
        self.assertEqual(self.tool("browser.type", text="plain"), {})
        finishes = [item["outcome"] for item in self.audit if item["action"] == "finish"]
        self.assertEqual([outcome for outcome in finishes if outcome != "created"], ["unknown"])
        self.assertNotIn("new name", json.dumps(self.audit))

    def test_input_hint_refuses_invalid_text_before_console_admission(self):
        for shared in (False, True):
            with self.subTest(shared=shared):
                self.outline_service(shared=shared, v3=True)
                self.replies["inspect-selected"] = {"target": "member-tab",
                    "url": "https://portal.example.com/form", "selected": True}
                self.replies["snapshot"]["nodes"][0]["input_kind"] = "date"
                self.assertEqual(self.tool("browser.snapshot")["nodes"][0]["input_kind"], "date")
                before = (len(self.forwarded), len(self.reviews), len(self.audit))
                with mock.patch.object(self.console, "_command", wraps=self.console._command) as command:
                    for text in ("tomorrow", "2026-02-31", "0000-01-01"):
                        self.assertEqual(self.tool("browser.type", ref="e1", text=text), {
                            "ran": False,
                            "refused": "The text does not match the date input format reported by the last snapshot. "
                                       "Use YYYY-MM-DD, such as 2026-10-23 or refresh the snapshot. The field edit was not forwarded."})
                    command.assert_not_called()
                if shared:
                    probes = self.forwarded[before[0]:]
                    self.assertTrue(probes)
                    self.assertEqual({item["action"] for item in probes}, {"inspect-selected"})
                    self.assertEqual(len(self.reviews), before[1])
                    self.assertTrue(all("phase" in item.get("metadata", {})
                                        for item in self.audit[before[2]:] if item["action"] == "reserve"))
                else:
                    self.assertEqual((len(self.forwarded), len(self.reviews), len(self.audit)), before)
                self.replies["type-ref"] = {"value": "2024-02-29", "kind": "date"}
                self.assertEqual(self.tool("browser.type", ref="e1", text="2024-02-29"),
                                 {"outcome": "typed", "ref": "e1", "value": "2024-02-29"})
                self.assertEqual(self.forwarded[-1]["input_kind"], "date")

    def test_hinted_forwarded_edit_keeps_created_and_unknown_replay(self):
        self.outline_service(v3=True)
        self.replies["snapshot"]["nodes"][0]["input_kind"] = "date"
        self.tool("browser.snapshot")
        for result, outcome in (({"value": "2026-10-23", "kind": "date"}, "created"),
                                ({"value": 7, "kind": "date"}, "unknown")):
            with self.subTest(outcome=outcome):
                self.replies["type-ref"] = result
                request = {"action": "browser.tool", "owner": deepcopy(self.owner),
                           "generation": 3, "run": self.run,
                           "call": {"id": str(uuid4()), "name": "browser.type",
                                    "arguments": {"ref": "e1", "text": "2026-10-23"}}}
                before = len(self.audit)
                reply = self.service.handle(request, WORKER)
                self.assertEqual([item["outcome"] for item in self.audit[before:] if item["action"] == "finish"],
                                 [outcome])
                if outcome == "unknown":
                    self.assertEqual(json.loads(reply["content"]), UNKNOWN_RESULT)
                after = (len(self.forwarded), len(self.reviews))
                self.assertEqual(self.service.handle(request, WORKER), reply)
                self.assertEqual((len(self.forwarded), len(self.reviews)), after)


    def test_input_hint_is_closed_and_new_snapshot_replaces_the_cached_kind(self):
        self.outline_service(v3=True)
        for hint in ("text", [], False, None):
            with self.subTest(hint=hint):
                self.replies["snapshot"]["nodes"][0]["input_kind"] = hint
                self.assertEqual(self.tool("browser.snapshot"), UNKNOWN_RESULT)
        node = self.replies["snapshot"]["nodes"][0]
        node.update(input_kind="date", role="button")
        self.assertEqual(self.tool("browser.snapshot"), UNKNOWN_RESULT)
        node["role"] = "textbox"
        self.tool("browser.snapshot")
        node["input_kind"] = "time"
        self.replies["snapshot"]["snapshot"] = "fedcba9876543210"
        self.tool("browser.snapshot")
        self.replies["type-ref"] = {"value": "14:30", "kind": "time"}
        self.assertEqual(self.tool("browser.type", ref="e1", text="14:30"),
                         {"outcome": "typed", "ref": "e1", "value": "14:30"})
        self.assertEqual(self.forwarded[-1]["input_kind"], "time")
        del node["input_kind"]
        self.replies["snapshot"]["snapshot"] = "1111111111111111"
        self.tool("browser.snapshot")
        self.replies["type-ref"] = {}
        self.assertEqual(self.tool("browser.type", ref="e1", text="ordinary text"),
                         {"outcome": "typed", "ref": "e1"})
        self.assertNotIn("input_kind", self.forwarded[-1])
        self.assertRefused("browser.type does not take one of the arguments", self.tool("browser.type", ref="e1", text="x", input_kind="date"))


    def test_input_rejection_records_forwarding_and_replays_without_another_effect(self):
        from .browser_console import INPUT_FORMATS, is_browser_refusal

        for v3 in (False, True):
            self.outline_service(v3=v3)
            self.tool("browser.snapshot")
            for kind, expected_format in INPUT_FORMATS.items():
                with self.subTest(v3=v3, kind=kind):
                    self.replies["type-ref"] = {"invalid": kind}
                    request = {"action": "browser.tool", "owner": deepcopy(self.owner),
                               "generation": 3, "run": self.run,
                               "call": {"id": str(uuid4()), "name": "browser.type",
                                        "arguments": {"ref": "e1", "text": "bad-format"}}}
                    before = (len(self.forwarded), len(self.audit), len(self.reviews))
                    reply = self.service.handle(request, WORKER)
                    self.assertEqual(json.loads(reply["content"]), {
                        "outcome": "input-rejected", "ref": "e1", "kind": kind,
                        "format": expected_format,
                        "note": "The browser command was forwarded and may have focused the field. "
                                "The relay rejected the input format."})
                    self.assertFalse(is_browser_refusal(reply["content"]))
                    self.assertEqual(self.forwarded[-1], {
                        "action": "type-ref", "ref": "e1", "role": "textbox",
                        "name": "User name", "text": "bad-format"})
                    self.assertEqual(len(self.forwarded), before[0] + 1)
                    self.assertEqual(len(self.reviews), before[2] + 1)
                    self.assertEqual([item["outcome"] for item in self.audit[before[1]:]
                                      if item["action"] == "finish"], ["created"])
                    after = (len(self.forwarded), len(self.audit), len(self.reviews))
                    self.assertEqual(self.service.handle(request, WORKER), reply)
                    self.assertEqual((len(self.forwarded), len(self.reviews)), (after[0], after[2]))
                    # Replay re-acknowledges the same event and outcome, with no new effect.
                    replay_audit = self.audit[after[1]:]
                    first_audit = self.audit[before[1]:after[1]]
                    self.assertEqual(replay_audit, [item for item in first_audit
                                                    if item["action"] != "annotate"])
                    after = (len(self.forwarded), len(self.audit), len(self.reviews))
                    # A host argument failure stays a refusal before forwarding.
                    self.assertRefused("send at most 512 bytes", self.tool("browser.type", ref="e1", text=7))
                    self.assertEqual((len(self.forwarded), len(self.audit), len(self.reviews)), after)

    def test_read_only_reply_records_forwarding_and_retained_replay(self):
        from .browser_console import is_browser_refusal
        for v3 in (False, True):
            self.outline_service(v3=v3)
            self.tool("browser.snapshot")
            for kind in ('date', 'time', 'datetime-local', 'month', 'week'):
                with self.subTest(v3=v3, kind=kind):
                    self.replies["type-ref"] = {"rejected": "read-only", "kind": kind}
                    request = {"action": "browser.tool", "owner": deepcopy(self.owner),
                               "generation": 3, "run": self.run,
                               "call": {"id": str(uuid4()), "name": "browser.type",
                                        "arguments": {"ref": "e1", "text": "2026-10-23"}}}
                    before = (len(self.forwarded), len(self.audit), len(self.reviews))
                    reply = self.service.handle(request, WORKER)
                    self.assertEqual(json.loads(reply["content"]), {
                        "outcome": "input-rejected", "ref": "e1", "kind": kind,
                        "reason": "read-only",
                        "note": "The browser command was forwarded and may have focused the field. "
                                "The relay reported that the field is read-only."})
                    self.assertFalse(is_browser_refusal(reply["content"]))
                    self.assertEqual((len(self.forwarded), len(self.reviews)),
                                     (before[0] + 1, before[2] + 1))
                    first = self.audit[before[1]:]
                    self.assertEqual([item["outcome"] for item in first
                                      if item["action"] == "finish"], ["created"])
                    after = (len(self.forwarded), len(self.audit), len(self.reviews))
                    self.assertEqual(self.service.handle(request, WORKER), reply)
                    self.assertEqual((len(self.forwarded), len(self.reviews)), (after[0], after[2]))
                    self.assertEqual(self.audit[after[1]:],
                                     [item for item in first if item["action"] != "annotate"])

    def test_read_only_reply_has_one_closed_reason_and_applicable_kind(self):
        self.outline_service(v3=True)
        self.tool("browser.snapshot")
        for reply in ({"rejected": "readonly", "kind": "date"},
                      {"rejected": "read-only", "kind": "range"},
                      {"rejected": "read-only", "kind": "color"},
                      {"rejected": "read-only", "kind": ["date"]},
                      {"rejected": "read-only", "kind": "date", "value": "old"},
                      {"rejected": "read-only"}):
            with self.subTest(reply=reply):
                self.replies["type-ref"] = reply
                self.assertEqual(self.tool("browser.type", ref="e1", text="2026-10-23"), UNKNOWN_RESULT)


    def test_unknown_and_stale_refs_are_refused_with_a_snapshot_again_detail(self):
        self.outline_service()
        forwarded = len(self.forwarded)
        self.assertRefused("browser.snapshot again", self.tool("browser.click", ref="e1"))
        for ref in ("e0", "e401", "1", "", 5, "e1 "):
            with self.subTest(ref=ref):
                self.assertRefused("browser.snapshot", self.tool("browser.click", ref=ref))
        self.assertEqual(len(self.forwarded), forwarded)
        self.tool("browser.snapshot")
        self.assertRefused("browser.snapshot again", self.tool("browser.select", ref="e3", value="x"))
        self.replies["click-ref"] = {"stale": True}
        self.assertRefused("changed since the last browser.snapshot", self.tool("browser.click", ref="e1"))
        forwarded = len(self.forwarded)
        self.assertRefused("browser.snapshot again", self.tool("browser.click", ref="e1"))
        self.assertEqual(len(self.forwarded), forwarded)
        # A navigation retires the outline's refs.
        self.tool("browser.snapshot")
        self.navigate()
        self.assertRefused("browser.snapshot again", self.tool("browser.type", ref="e1", text="x"))
        self.tool("browser.snapshot")
        self.replies["select"] = {"missing": True}
        self.assertRefused("no such option", self.tool("browser.select", ref="e2", value="Blue"))
        for value in ("", " ", "x" * 257, "a\nb"):
            with self.subTest(value=value):
                self.assertRefused("visible text or value", self.tool("browser.select", ref="e2", value=value))

    def test_snapshot_parts_and_malformed_outlines(self):
        self.outline_service()
        for part in (0, 65, "1"):
            with self.subTest(part=part):
                self.assertRefused("from 1 to 64", self.tool("browser.snapshot", part=part))
        self.replies["snapshot"] = {**deepcopy(self.OUTLINE), "part": 5, "nodes": []}
        self.assertRefused("This outline has 2 parts", self.tool("browser.snapshot", part=5))
        good = deepcopy(self.OUTLINE)
        for bad in ({**good, "snapshot": "x" * 16}, {**good, "count": 401},
                    {**good, "nodes": [{"ref": "e9", "role": "button", "name": "x"}]},
                    {**good, "nodes": [{"ref": "e1", "role": "iframe", "name": "x"}]},
                    {**good, "nodes": [{"ref": "e1", "role": "link", "name": "x" * 101}]},
                    {**good, "nodes": [{"ref": "e1", "role": "link", "name": "x", "script": "y"}]},
                    {**good, "frames": {"same_origin": -1, "cross_origin": 0}},
                    {key: value for key, value in good.items() if key != "more"}):
            with self.subTest(bad=str(bad)[:80]):
                self.replies["snapshot"] = bad
                self.assertEqual(self.tool("browser.snapshot"), UNKNOWN_RESULT)


    def test_tabs_hide_disallowed_sites_and_tab_selection_is_checked_first(self):
        self.outline_service(shared=True)
        selected = {"target": "tab-a", "url": "https://portal.example.com/a", "selected": True}

        def relay(request):
            self.forwarded.append(deepcopy(request))
            if request["action"] == "inspect-selected":
                return deepcopy(selected)
            return deepcopy(self.replies[request["action"]])
        self.console.relay = relay
        self.assertRefused("Call browser.tabs first", self.tool("browser.tab", index=1))
        listed = self.tool("browser.tabs")
        self.assertEqual(listed["tabs"], [
            {"index": 1, "selected": True, "title": "A", "url": "https://portal.example.com/a"},
            {"index": 2, "selected": False, "allowed": False}])
        self.assertNotIn("Secret", json.dumps(listed))
        forwarded = len(self.forwarded)
        self.assertRefused("not allowed by this workspace's network policy", self.tool("browser.tab", index=2))
        self.assertRefused("Call browser.tabs first", self.tool("browser.tab", index=3))
        self.assertRefused("from 1 to 16", self.tool("browser.tab", index=0))
        self.assertEqual(len(self.forwarded), forwarded)
        self.assertEqual(self.tool("browser.tab", index=1),
                         {"outcome": "tab-selected", "url": "https://portal.example.com/a"})
        executed = self.forwarded[-1]
        self.assertEqual((executed["action"], executed["tab"], executed["tab_url_digest"]),
                         ("tab", "tab-a", hashlib.sha256(b"https://portal.example.com/a").hexdigest()))
        self.replies["tab"] = {"stale": True}
        self.assertRefused("Call browser.tabs again", self.tool("browser.tab", index=1))

    ERROR_PAGE = "chrome-error://chromewebdata/"

    def allow_all(self, shared=False):
        """Rebind the run on a fresh allow-all generation, as on dev."""
        # Fresh stores: the selected policy and binding records are shared by every path.
        self.hostname_groups["state"].seed()
        self.stores = GenerationStores(self, self.owner).install(mode="allow-all", hostnames=())
        self.service.handle({'action': 'browser.unbind', 'run': self.run}, CONTROLLER)
        self.service = BrowserToolService(
            self.console, GenerationDestinations(self.stores.policies, self.stores.bindings,
                                                 wall=lambda: self.now),
            worker_uid=WORKER, controller_uid=CONTROLLER, reviewer=self.governed,
            wall=lambda: self.now, shared_visible=shared, features=['browser-console-v2'])
        self.bind()
        self.outline_service(shared=shared)

    def test_an_error_page_landing_under_allow_all_is_not_a_policy_block(self):
        self.allow_all()
        self.assertEqual(self.navigate("https://news.ycombinator.com/")["outcome"], "navigated")
        self.tool("browser.snapshot")
        for name, arguments, action in (("browser.click", {"ref": "e1"}, "click-ref"),
                                        ("browser.press", {"key": "Enter"}, "press"),
                                        ("browser.back", {}, "back"),
                                        ("browser.reload", {}, "reload")):
            with self.subTest(name=name):
                self.navigate("https://news.ycombinator.com/")
                self.tool("browser.snapshot")
                self.replies[action] = {"url": self.ERROR_PAGE}
                result = self.tool(name, **arguments)
                self.assertEqual(result["code"], "connect")
                self.assertIn("The page did not load.", result["error"])
                self.assertNotIn("moved", result)
                self.assertNotIn("network policy", json.dumps(result))
                self.assertNotIn("chrome-error", json.dumps(result))
                # The error page is not an admitted page: a read still needs a navigation.
                self.assertRefused("Navigate first", self.tool("browser.read"))


    def test_an_error_page_reload_on_a_route_policy_now_denies_is_a_policy_block(self):
        self.outline_service()

        def relay(request):
            self.forwarded.append(deepcopy(request))
            if request["action"] == "reload":
                self.stores.policies.fence(self.stores.context)
                return {"url": self.ERROR_PAGE}
            return deepcopy(self.replies[request["action"]])
        self.console.relay = relay
        result = self.tool("browser.reload")
        self.assertEqual((result["outcome"], result["code"]), ("reloaded", "policy"))
        self.assertEqual(result["error"], "That address is blocked by this workspace's network "
                                          "policy. Nothing ran.")

    def test_shared_error_page_tabs_are_failed_loads_not_policy_blocks(self):
        self.allow_all(shared=True)
        selected = {"target": "tab-a", "url": self.ERROR_PAGE, "selected": True}

        def relay(request):
            self.forwarded.append(deepcopy(request))
            if request["action"] == "inspect-selected":
                return deepcopy(selected)
            return deepcopy(self.replies[request["action"]])
        self.console.relay = relay
        forwarded = len(self.forwarded)
        self.assertRefused("The selected page did not load", self.tool("browser.read"))
        self.assertEqual([item["action"] for item in self.forwarded[forwarded:]], ["inspect-selected"])
        selected["url"] = "https://news.ycombinator.com/"
        self.replies["tabs"] = {"tabs": [
            {"target": "tab-a", "url": "https://news.ycombinator.com/", "title": "HN", "selected": True},
            {"target": "tab-b", "url": self.ERROR_PAGE, "title": "news.ycombinator.com",
             "selected": False}]}
        listed = self.tool("browser.tabs")
        self.assertEqual(listed["tabs"][1], {"index": 2, "selected": False, "loaded": False})
        forwarded = len(self.forwarded)
        refused = self.tool("browser.tab", index=2)
        self.assertRefused("did not load", refused)
        self.assertNotIn("network policy", json.dumps(refused))
        self.assertEqual(len(self.forwarded), forwarded)

    def test_an_empty_outline_suggests_another_navigation(self):
        self.outline_service()
        self.replies["snapshot"] = {**deepcopy(self.OUTLINE), "parts": 1, "count": 0, "nodes": [],
                                    "frames": {"same_origin": 0, "cross_origin": 0}}
        note = self.tool("browser.snapshot")["note"]
        self.assertTrue(note.endswith("The page has no interactive elements; browser.navigate "
                                      "can open another address."), note)
        self.replies["snapshot"] = deepcopy(self.OUTLINE)
        self.assertNotIn("no interactive elements", self.tool("browser.snapshot")["note"])

    def test_tabs_need_the_shared_browser(self):
        self.outline_service()
        self.assertRefused("does not exist", self.tool("browser.tabs"))
        self.assertRefused("does not exist", self.tool("browser.tab", index=1))
        # A run with its agent's own session names it in each relay command, and has one page.
        session, features = str(uuid4()), ("browser-console-v2", "browser-agent-session-v1")
        options = dict(worker_uid=WORKER, controller_uid=CONTROLLER, reviewer=self.governed, wall=lambda: self.now)
        for refused in (dict(session=session, features=("browser-console-v2",)),
                        dict(session=session.upper(), features=features), dict(session=7, features=features),
                        dict(session=session, features=features, input_lock=lambda held, deadline, run: None)):
            with self.subTest(refused=refused), self.assertRaisesRegex(ProviderDenied, "Invalid browser session"):
                BrowserToolService(self.console, self.service.destinations, **options, **refused)
        self.service.handle({'action': 'browser.unbind', 'run': self.run}, CONTROLLER)
        self.service = BrowserToolService(self.console, self.service.destinations, **options,
                                          session=session, features=features)
        self.bind()
        self.assertFalse(self.service.executor.shared_visible)
        del self.forwarded[:]
        self.navigate()
        self.assertEqual({request.get("session") for request in self.forwarded}, {session})
        self.assertRefused("does not exist", self.tool("browser.tabs"))
        # Rule A7: when the guest cannot start the session, the unknown result names the cause for the model.
        # Another guest rejection keeps the bare unknown result, and the next call starts clean.
        from .browser_console import REJECTION_NEXT, SESSION_UNAVAILABLE
        replies = self.replies
        for reason, expected in (("unavailable", {**UNKNOWN_RESULT, "next": SESSION_UNAVAILABLE}),
                                 ("timeout", {**UNKNOWN_RESULT, "next": REJECTION_NEXT["timeout"]}),
                                 ("other", UNKNOWN_RESULT)):
            with self.subTest(reason=reason):
                rejected = GuestCommandRejected("Guest browser command rejected.")
                rejected.reason = reason
                self.replies = mock.MagicMock()
                self.replies.__getitem__.side_effect = rejected
                self.assertEqual(self.navigate(), expected)
        self.replies = replies
        self.assertEqual(self.navigate()["outcome"], "navigated")
        self.check_session_tool_kinds(session, options)

    def check_session_tool_kinds(self, session, options):
        """Owner decision of 2026-11-21: the plugin checks that the tools of its tool kind act on the one page
        of an agent session (docs/editions.md, ``tool_kind_checks.service_session_tools``)."""
        support = commercial_support()
        if support is not None:
            support.tool_kind_checks.service_session_tools(self, BrowserToolService, CONTROLLER, session, options)

    def test_a_pending_dialog_is_reported_and_only_browser_dialog_answers_it(self):
        self.outline_service()
        self.tool("browser.snapshot")
        dialog = {"type": "confirm", "message": "Delete the invoice?"}
        self.replies["click-ref"] = {"dialog": dialog}
        opened = self.tool("browser.click", ref="e1")
        self.assertEqual((opened["outcome"], opened["dialog"]), ("clicked", dialog))
        self.assertIn("browser.dialog", opened["next"])
        for name, arguments, action in (("browser.read", {}, "read"), ("browser.press", {"key": "Tab"}, "press"),
                                        ("browser.snapshot", {}, "snapshot"), ("browser.click", {"x": 1, "y": 1}, "click")):
            with self.subTest(name=name):
                self.replies[action] = {"dialog": dialog, "blocked": True}
                blocked = self.tool(name, **arguments)
                self.assertEqual((blocked["outcome"], blocked["dialog"]), ("dialog-open", dialog))
                self.assertIn("was not sent", blocked["next"])
        self.assertEqual(self.tool("browser.dialog", action="dismiss"), {"outcome": "answered", "action": "dismiss"})
        self.assertEqual(self.forwarded[-1], {"action": "dialog", "accept": False})
        self.tool("browser.dialog", action="accept", text="Ada")
        self.assertEqual(self.forwarded[-1], {"action": "dialog", "accept": True, "text": "Ada"})
        self.replies["dialog"] = {"open": False}
        self.assertEqual(self.tool("browser.dialog", action="accept")["outcome"], "no-dialog")
        self.replies["dialog"] = {"handled": False, "dialog": dialog}
        self.assertRefused("not a prompt", self.tool("browser.dialog", action="accept", text="x"))
        forwarded = len(self.forwarded)
        for arguments in ({"action": "ok"}, {"action": "dismiss", "text": "x"}, {},
                          {"action": "accept", "text": "x" * 513}, {"action": "accept", "extra": 1}):
            with self.subTest(arguments=arguments):
                self.assertRefused("accept or dismiss", self.tool("browser.dialog", **arguments))
        self.assertEqual(len(self.forwarded), forwarded)
        for bad in ({"dialog": {"type": "popup", "message": "x"}}, {"dialog": dialog, "blocked": False},
                    {"dialog": {"type": "alert", "message": "x" * 1025}}, {"dialog": dialog, "url": "https://x.test/"}):
            with self.subTest(bad=str(bad)[:60]):
                self.replies["press"] = bad
                self.assertEqual(self.tool("browser.press", key="Enter"), UNKNOWN_RESULT)


    def test_callers_are_identified_by_kernel_uid(self):
        for uid in (CONTROLLER, AUDIT, 4242):
            with self.subTest(uid=uid), self.assertRaisesRegex(ProviderDenied, "caller denied"):
                self.tool("browser.navigate", uid=uid, url="https://portal.example.com/")
        for uid in (WORKER, 4242):
            with self.subTest(uid=uid), self.assertRaisesRegex(ProviderDenied, "caller denied"):
                self.service.handle({"action": "browser.unbind", "run": self.run}, uid)
        with self.assertRaisesRegex(ProviderDenied, "Unsupported"):
            self.service.handle({"action": "browser.status"}, WORKER)
        self.assertEqual(self.forwarded, [])

    def test_worker_cannot_name_another_owner_generation_or_run(self):
        base = {"action": "browser.tool", "owner": deepcopy(self.owner), "generation": 3,
                "run": self.run, "call": {"id": str(uuid4()), "name": "browser.read",
                                          "arguments": {}}}
        changes = ({"owner": {**self.owner, "subject": str(uuid4())}}, {"generation": 4},
                   {"run": str(uuid4())}, {"window": self.window},
                   {"call": {**base["call"], "window": self.window}})
        for change in changes:
            with self.subTest(change=change), self.assertRaisesRegex(ProviderDenied, "binding denied"):
                self.service.handle({**base, **change}, WORKER)
        self.assertEqual((self.reviews, self.forwarded), ([], []))

    def test_binding_is_exclusive_idempotent_and_bounded(self):
        self.assertEqual(self.bind(), {"bound": True})
        other = str(uuid4())
        with self.assertRaisesRegex(ProviderDenied, "another run"):
            self.bind(run=other, reviewer=self.reviewer_handle(run=other))
        self.now = NOW + 200
        with self.assertRaisesRegex(ProviderDenied, "expired"):
            self.navigate()
        self.now = NOW + 10
        with self.assertRaisesRegex(ProviderDenied, "conflicts"):
            self.service.handle({"action": "browser.unbind", "run": str(uuid4())}, CONTROLLER)
        self.assertEqual(self.service.handle({"action": "browser.unbind", "run": self.run},
                                             CONTROLLER), {"bound": False})
        with self.assertRaisesRegex(ProviderDenied, "binding denied"):
            self.navigate()
        with self.assertRaisesRegex(ProviderDenied, "expired"):
            self.bind(deadline=self.now)
        for field in ("run", "window"):
            with self.subTest(field=field), self.assertRaisesRegex(ProviderDenied, "Invalid"):
                self.bind(**{field: "not-a-uuid"})
        self.assertEqual(self.forwarded, [])


    def test_an_unreachable_relay_is_a_refusal_that_ran_nothing(self):
        # Iterations 585 and 586: every Luna ir-research turn ended when the
        # workspace relay did not answer the handshake.
        def unreachable(request):
            self.forwarded.append(request)
            raise ProviderDenied("Guest relay unreachable.")
        self.console.relay = unreachable
        refused = self.navigate()
        self.assertEqual(refused["ran"], False)
        self.assertIn("not reachable", refused["refused"])
        self.assertTrue(refused["refused"].endswith("Nothing ran."))
        # Nothing was opened, so the next turn step starts from a fresh navigate.
        self.console.relay = self.relay
        self.navigate()
        self.assertEqual(self.tool("browser.read"), self.replies["read"])

    def test_service_requires_an_authenticated_console(self):
        destinations = self.service.destinations
        for uids in ({"guardian_uid": None, "audit_uid": AUDIT},
                     {"guardian_uid": GUARDIAN, "audit_uid": None}):
            console = BrowserConsole(
                self.state, "unused", "unused", "unused",
                action_reviewer=self.console.action_reviewer,
                review_store=self.console.review_store, policy_store=self.policy_store,
                policy_context=self.console.policy_context, **uids)
            with self.subTest(uids=uids), self.assertRaisesRegex(ProviderDenied, "Authenticated"):
                BrowserToolService(console, destinations, worker_uid=WORKER,
                                   controller_uid=CONTROLLER, reviewer=self.governed)
        with self.assertRaisesRegex(ProviderDenied, "distinct"):
            BrowserToolService(self.console, destinations, worker_uid=WORKER, controller_uid=WORKER,
                               reviewer=self.governed)
        with self.assertRaisesRegex(ProviderDenied, "reviewer factory"):
            BrowserToolService(self.console, destinations, worker_uid=WORKER,
                               controller_uid=CONTROLLER, reviewer=None)

    def test_console_checks_guardian_and_audit_peer_uids(self):
        console = BrowserConsole(
            self.state, "/run/guard.sock", "/run/audit.sock", "unused",
            action_reviewer=self.console.action_reviewer,
            review_store=self.console.review_store, policy_store=self.policy_store,
            policy_context=self.console.policy_context, guardian_uid=GUARDIAN, audit_uid=AUDIT)
        with mock.patch("workspaces.browser_console.rpc", return_value={}) as rpc:
            console.guard({"action": "ping"})
            console.audit({"action": "reserve"})
        self.assertEqual([call.kwargs["expected_uid"] for call in rpc.call_args_list],
                         [GUARDIAN, AUDIT])
        with self.assertRaisesRegex(ProviderDenied, "identity"):
            BrowserConsole(
                self.state, "unused", "unused", "unused",
                action_reviewer=self.console.action_reviewer,
                review_store=self.console.review_store, policy_store=self.policy_store,
                policy_context=self.console.policy_context, guardian_uid=-1, audit_uid=AUDIT)

    # Bind-time prerequisites: the run's governed reviewer and a current policy.


    def test_bind_refuses_a_missing_reviewer_or_policy(self):
        self.service.handle({"action": "browser.unbind", "run": self.run}, CONTROLLER)
        foreign = self.reviewer_handle(run=str(uuid4()))
        for reviewer in (None, {}, {**self.reviewer_handle(), "uid": -1}, foreign,
                         {**self.reviewer_handle(), "socket": ""}):
            with self.subTest(reviewer=reviewer), self.assertRaisesRegex(ProviderDenied, "Invalid"):
                self.bind(reviewer=reviewer)
        self.reviewer_available = False
        with self.assertRaisesRegex(ProviderDenied, "reviewer unavailable"):
            self.bind()
        self.assertIsNone(self.console.action_reviewer)
        self.reviewer_available = True
        self.stores.policies.fence(self.stores.context)
        with self.assertRaisesRegex(ProviderDenied, "policy unavailable"):
            self.bind()
        self.assertIsNone(self.service.binding)


class BrowserToolClientTests(TestCase):
    def setUp(self):
        self.grant = {"owner": {key: str(uuid4()) for key in ("tenant", "subject", "workspace")},
                      "generation": 3, "run": str(uuid4()), "message": str(uuid4())}
        self.call = {"type": "tool_call", "id": str(uuid4()), "name": "browser.read",
                     "arguments": {}}
        self.rpc = mock.Mock(return_value={"content": '{"text":"Invoices"}'})
        self.client = BrowserToolClient("/run/browser-tools.sock", service_uid=0, call=self.rpc)


    def test_malformed_or_lost_replies_raise_for_an_unknown_outcome(self):
        for reply in (None, {}, {"content": 1}, {"content": "x", "extra": 1},
                      {"content": "x" * (16 * 1024 + 1)}):
            with self.subTest(reply=reply), self.assertRaises(ProviderDenied):
                self.rpc.return_value = reply
                self.client.execute(self.grant, {}, self.call)
        self.rpc.side_effect = ProviderDenied("Host service unavailable.")
        with self.assertRaises(ProviderDenied):
            self.client.execute(self.grant, {}, self.call)
        # A call that could not connect never reached a service, so it had no effect: the result says that
        # the browser is not available, and the turn goes on. A lost reply after the send still raises.
        refused = ProviderDenied("Host service unavailable.")
        refused.rpc_phase = "connect"
        self.rpc.side_effect = refused
        self.assertEqual(json.loads(self.client.execute(self.grant, {}, self.call))["code"], "unavailable")
        lost = ProviderDenied("Host service unavailable.")
        lost.rpc_phase = "receive"
        self.rpc.side_effect = lost
        with self.assertRaises(ProviderDenied):
            self.client.execute(self.grant, {}, self.call)

    def test_client_backs_the_closed_host_tool_table(self):
        tools = browser_host_tools(self.client)
        self.assertEqual(set(tools), {"browser.navigate", "browser.read", "browser.find",
                                      "browser.click", "browser.type"})
        self.assertTrue(all(entry["action_class"] == "computer-use" for entry in tools.values()))
        with self.assertRaises(ProviderDenied):
            BrowserToolClient("/run/browser-tools.sock", service_uid=-1)
