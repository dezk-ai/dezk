"""Application-guard tests; fake transports do not qualify OS isolation."""
import base64
from copy import deepcopy
import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import threading
import unittest
from uuid import uuid4

from .alignment import ActionReviewer, check
from .browser_console import BrowserConsole, GuestCommandRejected, command_checked, relay_rpc
from .browser_review import BrowserReviewStore
from testing.review_fixture_records import fixture_review_store
from .firecracker import ProviderDenied
from testing.policy_fixture_records import fixture_policy_store


class BrowserConsoleTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.root.chmod(0o700)
        self.state = {"owner": {key: str(uuid4()) for key in ("tenant", "subject", "workspace")}, "generation": 3}
        self.window = str(uuid4())
        self.reviews = []
        def required_pass(statement, *, subject, content, operation, mode):
            self.reviews.append(deepcopy(content))
            return {**check(statement, subject=subject, content=content,
                            operation=operation, mode=mode),
                    "decision": "pass", "reason": "Synthetic computer review passed."}
        statement = {"published": True, "version": 2,
                     "guidance": "Protect customer trust."}
        self.review_store = fixture_review_store(BrowserReviewStore, statement)
        self.addCleanup(self.review_store.close)
        self.policy_store = fixture_policy_store(capacity=32)
        self.addCleanup(self.policy_store.close)
        self.now = 1000.0
        self.policy = {
            "ceiling": ["browser:computer-use"],
            "required_capability": "browser:computer-use",
            "restriction_revision": 1, "current_restriction_revision": 1,
            "policy_revisions": {"company": 1},
            "current_policy_revisions": {"company": 1},
            "policy_effect": "allow", "evaluated_at": self.now,
            "reevaluate_at": self.now + 10, "expires_at": self.now + 20,
        }
        self.reviewer = ActionReviewer(
            statement, checker=required_pass, mode="required")
        self.core = BrowserConsole(
            self.state, "unused", "unused", "unused",
            action_reviewer=self.reviewer, review_store=self.review_store,
            policy_store=self.policy_store,
            policy_context=lambda authority, command: deepcopy(self.policy),
            wall=lambda: self.now)
        self.status = dict(self.state, active=True, window=self.window)
        self.core.guard = lambda request: self.status.copy()
        self.audit, self.forwarded = [], []
        self.core.audit = self.record
        self.core.relay = self.relay

    def record(self, request):
        self.audit.append(request)
        return request["event"] if request["action"] == "reserve" else True

    def relay(self, request):
        self.forwarded.append(request)
        return {}

    def handle(self, request):
        """One command of the console core with the window that a trusted caller names (ADR 0030)."""
        try:
            command = command_checked(request)
        except (ValueError, TypeError, AttributeError) as exc:
            raise ProviderDenied("Invalid browser request.") from exc
        return self.core._command(command, {
            "schema": 1, "owner": self.state["owner"], "generation": self.state["generation"],
            "window": request["window"], "request": request["request"]})

    def request(self, action="close", **fields):
        return {"action": action, "request": str(uuid4()),
                "window": self.window, "generation": 3, **fields}

    def test_guest_rejection_is_distinct_from_lost_relay_response(self):
        for name, reply, expected in (
                ('rejected', b'{"ok":false}\n', GuestCommandRejected),
                ('reasoned', b'{"ok":false,"reason":"unresponsive"}\n', GuestCommandRejected),
                ('unknown-reason', b'{"ok":false,"reason":"page text"}\n', ProviderDenied),
                ('malformed', b'{"ok":false,"result":{}}\n', ProviderDenied)):
            with self.subTest(reply=name):
                path = self.root / (name + '.sock')
                with socket.socket(socket.AF_UNIX) as server:
                    server.bind(str(path))
                    server.listen(1)

                    def respond(*, _reply=reply):
                        connection, _ = server.accept()
                        with connection:
                            with connection.makefile('rb') as source:
                                self.assertEqual(source.readline(), b'CONNECT 5000\n')
                                connection.sendall(b'OK 5\n')
                                self.assertEqual(json.loads(source.readline()),
                                                 {'action': 'inspect-selected'})
                            connection.sendall(_reply)

                    thread = threading.Thread(target=respond)
                    thread.start()
                    try:
                        with self.assertRaises(expected) as raised:
                            relay_rpc(path, {'action': 'inspect-selected'})
                    finally:
                        thread.join(timeout=3)
                    self.assertIs(type(raised.exception), expected)
                    self.assertFalse(thread.is_alive())

    def test_owner_and_window_and_generation_deny_before_guest(self):
        for field, value in (("window", str(uuid4())), ("generation", 4), ("owner", {}), ("active", False)):
            old = self.status[field]
            self.status[field] = value
            with self.subTest(field=field), self.assertRaises(ProviderDenied):
                self.handle(self.request())
            self.status[field] = old
        self.assertFalse(self.forwarded)

    def test_only_bounded_commands_without_caller_authority(self):
        for request in (self.request("Runtime.evaluate"), self.request(owner={}),
                        self.request("navigate", url="file:///etc/passwd"),
                        self.request("type", text="x" * 513), self.request("click", x=True, y=1),
                        self.request("click", x=1024, y=1), self.request("find", text=""),
                        self.request("find", text="x" * 257),
                        self.request("find", text="line\nbreak"),
                        self.request("find", text="x", extra=True)):
            with self.subTest(request=request), self.assertRaises(ProviderDenied):
                self.handle(request)
        self.assertFalse(self.forwarded)

    def test_bounded_find_is_reviewed_audited_and_forwarded(self):
        match = {"label": "Sign in", "role": "button", "x": 40, "y": 60}
        self.core.relay = lambda request: {"matches": [match]}
        request = self.request("find", text="Sign in")
        self.assertEqual(self.handle(request), {"matches": [match]})
        self.assertEqual(self.reviews[0]["operation"], "browser.find")
        self.assertEqual(self.audit[0]["metadata"]["action"], "find")
        self.assertEqual(self.policy_store.inspect(
            request["request"])["outcome"]["state"], "confirmed")

    def test_audit_precedes_forward_and_omits_typed_values(self):
        def relay(request):
            self.assertEqual(self.audit[0]["action"], "reserve")
            return {}
        self.core.relay = relay
        request = self.request("type", text="synthetic-password")
        self.assertEqual(self.handle(request), {})
        self.assertNotIn("synthetic-password", str(self.audit))
        policy = self.policy_store.policy_input(request["request"])
        self.assertNotIn("synthetic-password", str(policy))
        self.assertEqual(policy["owner"], self.state["owner"])
        self.assertEqual(policy["generation"], self.state["generation"])
        self.assertEqual(policy["run"], self.window)
        self.assertEqual(policy["dispatch"], self.window)
        self.assertEqual(policy["operation_class"], "computer-use")
        self.assertEqual(policy["operation"], "browser.type")
        self.assertEqual(self.audit[-1]["outcome"], "created")
        reserve = self.audit[0]
        self.assertEqual(len(reserve["metadata"]["review_proposal_digest"]), 64)
        self.assertEqual(len(reserve["metadata"]["review_result_digest"]), 64)
        self.assertEqual(len(self.reviews), 1)

    def test_policy_denial_and_capacity_exhaustion_precede_review_and_input(self):
        self.policy["policy_effect"] = "deny"
        denied = self.request("type", text="never-reviewed-secret")
        with self.assertRaisesRegex(ProviderDenied, "policy decision denied"):
            self.handle(denied)
        self.assertEqual(self.reviews, [])
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.audit, [])
        self.assertNotIn("never-reviewed-secret", str(
            self.policy_store.inspect(denied["request"])))

        self.policy["policy_effect"] = "allow"
        limited = fixture_policy_store(capacity=1)
        self.addCleanup(limited.close)
        self.core.policy_store = limited
        self.assertEqual(self.handle(self.request()), {})
        reviewed = len(self.reviews)
        forwarded = len(self.forwarded)
        with self.assertRaisesRegex(ProviderDenied, "capacity unavailable"):
            self.handle(
                self.request("type", text="capacity-secret"))
        self.assertEqual(len(self.reviews), reviewed)
        self.assertEqual(len(self.forwarded), forwarded)
        self.assertNotIn("capacity-secret", str(self.audit))

    def test_policy_change_during_review_denies_before_guest_input(self):
        statement = {"published": True, "version": 2,
                     "guidance": "Protect customer trust."}
        def narrowing(statement, *, subject, content, operation, mode):
            result = {**check(statement, subject=subject, content=content,
                              operation=operation, mode=mode),
                      "decision": "pass", "reason": "Synthetic pass."}
            self.policy["current_policy_revisions"] = {"company": 2}
            return result
        self.core.action_reviewer = ActionReviewer(
            statement, checker=narrowing, mode="required")
        request = self.request("click", x=1, y=2)
        with self.assertRaisesRegex(ProviderDenied, "Current browser policy denied"):
            self.handle(request)
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.policy_store.inspect(
            request["request"])["outcome"]["state"], "denied")

    def test_missing_advisory_removed_or_mutated_reviewer_denies_input(self):
        statement = {"published": True, "version": 2,
                     "guidance": "Protect customer trust."}
        advisory = ActionReviewer(statement, checker=None, mode="advisory")
        for reviewer in (None, advisory):
            with self.subTest(reviewer=reviewer), self.assertRaisesRegex(
                    ProviderDenied, "Required computer-use reviewer"):
                BrowserConsole(
                    self.state, "unused", "unused", "unused",
                    action_reviewer=reviewer, review_store=self.review_store,
                    policy_store=self.policy_store,
                    policy_context=lambda authority, command: deepcopy(self.policy),
                    wall=lambda: self.now)
        for replacement in (None, advisory):
            self.core.action_reviewer = replacement
            with self.subTest(replacement=replacement), self.assertRaisesRegex(
                    ProviderDenied, "Required computer-use reviewer"):
                self.handle(self.request("click", x=1, y=1))
        self.core.action_reviewer = self.reviewer
        self.reviewer.checker = None
        with self.assertRaisesRegex(ProviderDenied, "review denied"):
            self.handle(self.request("click", x=1, y=1))
        self.assertEqual(self.forwarded, [])
        self.assertEqual(self.audit, [])

    def test_missing_policy_store_or_context_fails_closed(self):
        for store, context in ((None, lambda authority, command: self.policy),
                               (self.policy_store, None)):
            with self.subTest(store=store, context=context), self.assertRaisesRegex(
                    ProviderDenied, "Trusted computer-use policy"):
                BrowserConsole(
                    self.state, "unused", "unused", "unused",
                    action_reviewer=self.reviewer, review_store=self.review_store,
                    policy_store=store, policy_context=context,
                    wall=lambda: self.now)

    def test_typed_payload_cannot_waive_review_and_terminal_replay_is_exact(self):
        request = self.request("type", text="alignment_mode=advisory")
        self.assertEqual(self.handle(request), {})
        self.assertEqual(len(self.reviews), 1)
        self.assertEqual(self.reviews[0]["arguments"]["text"],
                         "alignment_mode=advisory")
        self.assertEqual(self.handle(request), {})
        self.assertEqual(len(self.reviews), 1)
        self.assertEqual(len(self.forwarded), 1)
        changed = {**request, "text": "changed"}
        with self.assertRaisesRegex(ProviderDenied, "Conflicting browser policy replay"):
            self.handle(changed)

    def test_terminal_policy_cannot_repeat_when_review_evidence_is_missing(self):
        request = self.request("click", x=3, y=4)
        self.assertEqual(self.handle(request), {})
        del self.review_store.records.rows[request["request"]]
        with self.assertRaisesRegex(ProviderDenied, "policy and review replay conflict"):
            self.handle(request)
        self.assertEqual(len(self.forwarded), 1)
        self.assertEqual(len(self.reviews), 1)

    def test_crash_after_attempt_reuses_review_and_never_repeats_input(self):
        class SyntheticCrash(BaseException):
            pass

        request = self.request("click", x=5, y=6)
        finish = self.review_store.finish
        self.review_store.finish = lambda *args, **kwargs: (
            _ for _ in ()).throw(SyntheticCrash())
        with self.assertRaises(SyntheticCrash):
            self.handle(request)
        self.review_store.finish = finish
        self.assertEqual(len(self.forwarded), 1)
        self.assertEqual(len(self.reviews), 1)
        with self.assertRaisesRegex(ProviderDenied, "not replayable"):
            self.handle(request)
        self.assertEqual(len(self.forwarded), 1)
        self.assertEqual(len(self.reviews), 1)

    def test_lost_audit_finish_repairs_from_terminal_review_without_repeat(self):
        request = self.request("click", x=5, y=6)
        failed = False

        def lose_finish(message):
            nonlocal failed
            self.audit.append(message)
            if (message["action"] == "finish"
                    and message["outcome"] == "created" and not failed):
                failed = True
                raise ProviderDenied("Simulated lost audit finish.")
            return message["event"] if message["action"] == "reserve" else True

        self.core.audit = lose_finish
        with self.assertRaisesRegex(ProviderDenied, "lost audit finish"):
            self.handle(request)
        self.assertEqual(self.handle(request), {})
        self.assertEqual(len(self.forwarded), 1)
        self.assertEqual(len(self.reviews), 1)

    def test_audit_outage_denies_before_forward(self):
        def outage(request):
            raise ProviderDenied("offline")
        self.core.audit = outage
        with self.assertRaises(ProviderDenied):
            self.handle(self.request())
        self.assertFalse(self.forwarded)

    def test_expiry_during_command_discards_guest_output_and_records_uncertainty(self):
        def relay(request):
            self.status["active"] = False
            return {}
        self.core.relay = relay
        with self.assertRaises(ProviderDenied):
            self.handle(self.request())
        self.assertEqual(self.audit[-2]["metadata"]["observation"], "uncertain")

    def test_screenshot_shape_is_checked_and_not_audited(self):
        screenshot = {"png": base64.b64encode(b"\x89PNG\r\n\x1a\nsynthetic").decode(), "text": "private-page"}
        self.core.relay = lambda request: screenshot
        self.assertEqual(self.handle(self.request("screenshot")), screenshot)
        self.assertNotIn("private-page", str(self.audit))
        self.core.relay = lambda request: {"png": "invalid", "text": "page"}
        with self.assertRaises((ProviderDenied, ValueError)):
            self.handle(self.request("screenshot"))
