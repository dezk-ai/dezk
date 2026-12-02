"""Scripted composition evidence; fake effects do not qualify live transports."""
from contextlib import contextmanager
from copy import deepcopy
import os
import time
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from uuid import uuid4

from scripts.published_reviewer_fixture import PROFILE, scripted_review
from .alignment import action_proposal
from .firecracker import ProviderDenied
from .reviewer_adapters import governed_action_evaluator, required_action_reviewer
from .reviewer_store_memory import memory_ledger
from .reviewer_transport import ReviewerConnectionHandler


class ReviewerAdapterTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.binding = {'owner': {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')},
                        'generation': 7, 'run': str(uuid4()), 'policy_input_digest': 'a'*64}
        self.statement = {'published': True, 'version': 1, 'guidance': 'Synthetic policy.'}
        self.current = True
        self.effects, self.errors = [], []

    @contextmanager
    def service(self, action_class):
        path = self.root / 'review.sock'
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(path))
        listener.listen(1)
        listener.settimeout(2)
        def run():
            # A second service over the same account stands for a restart.
            ledger = memory_ledger(self.binding, PROFILE, budget=100000, capacity=8,
                                   account=getattr(self, 'reviewer_account', None))
            self.reviewer_account = ledger.records.account
            def transport(*args, **kwargs):
                self.effects.append(True)
                return scripted_review(*args, **kwargs)
            try:
                evaluator = governed_action_evaluator(ledger, action_class=action_class,
                    authorize=lambda request: self.current, transport=transport)
                connection, _ = listener.accept()
                with connection:
                    ReviewerConnectionHandler(client_uid=os.getuid(), binding=self.binding,
                        statement=self.statement, evaluator=evaluator).handle(connection)
            except Exception as exc:
                self.errors.append(type(exc))
            finally:
                ledger.close()
                listener.close()
        thread = Thread(target=run)
        thread.start()
        try:
            # Retry timing is covered by ReviewerFreshnessWaitTests with a fake
            # clock; these socket composition tests need one actual attempt.
            yield required_action_reviewer(self.statement, action_class=action_class,
                path=str(path), service_uid=os.getuid(), binding=self.binding,
                timeout=2, freshness_wait=0)
        finally:
            thread.join(5)
            self.assertFalse(thread.is_alive())
            path.unlink()

    def test_advisory_requests_are_judged_for_bound_classes_only(self):
        # ADR 0083: the same reviewer answers advisory requests; the broker decides
        # from trusted policy whether a result may stop the call.
        ledger = memory_ledger(self.binding, PROFILE, budget=100000, capacity=8)
        self.addCleanup(ledger.close)
        evaluator = governed_action_evaluator(ledger, action_class='shell',
                                              authorize=lambda request: True, transport=scripted_review)
        for mode, action_class, admitted in (('advisory', 'shell', True), ('required', 'shell', True),
                                             ('advisory', 'connector', False), ('off', 'shell', False)):
            with self.subTest(mode=mode, action_class=action_class):
                self.assertIs(evaluator.authorize({'mode': mode, 'content': {'class': action_class}}), admitted)
        advisory = required_action_reviewer(self.statement, action_class='shell', path='/unused.sock',
                                            service_uid=os.getuid(), binding=self.binding, mode='advisory')
        self.assertEqual(advisory.mode, 'advisory')
        with self.assertRaises(ProviderDenied):
            required_action_reviewer(self.statement, action_class='shell', path='/unused.sock',
                                     service_uid=os.getuid(), binding=self.binding, mode='off')


    def test_revoked_authority_denies_required_call_before_provider(self):
        self.current = False
        with self.service('connector') as reviewer, self.assertRaises(ValueError):
            reviewer.review(subject=self.binding['owner']['subject'], action_class='connector',
                operation='mail.send', arguments={}, authority=self.binding)
        self.assertEqual(self.effects, [])

    def test_unsupported_or_conflicting_class_never_connects(self):
        for action_class in ('delegation', 'unknown', None):
            with self.assertRaises(ProviderDenied):
                required_action_reviewer(self.statement, action_class=action_class,
                    path='/missing.sock', service_uid=os.getuid(), binding=self.binding)
        reviewer = required_action_reviewer(self.statement, action_class='automation',
            path='/missing.sock', service_uid=os.getuid(), binding=self.binding)
        with self.assertRaises(ValueError):
            reviewer.review(subject=self.binding['owner']['subject'], action_class='connector',
                operation='mail.send', arguments={}, authority=self.binding)


    def test_real_broker_constructors_reject_plain_callback_when_governed_required(self):
        from .alignment import ActionReviewer
        from .browser_console import BrowserConsole
        from .test_browser_console import BrowserConsoleTests
        plain = ActionReviewer(self.statement, checker=lambda *args, **kwargs: None, mode='required')
        browser = BrowserConsoleTests()
        browser.setUp()
        self.addCleanup(browser.doCleanups)
        with self.assertRaises(ProviderDenied):
            BrowserConsole(browser.state, 'unused', 'unused', 'unused',
                action_reviewer=plain, review_store=browser.review_store,
                policy_store=browser.policy_store, policy_context=lambda *args: browser.policy,
                governed_review_required=True)
        # docs/editions.md: the snapshot capture broker case is in test_snapshot_coordinator (snapshots are commercial).

    def test_pending_legacy_browser_review_cannot_be_promoted_to_governed_effect(self):
        from unittest.mock import patch
        from .test_browser_console import BrowserConsoleTests
        fixture = BrowserConsoleTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        request = fixture.request('click', x=1, y=2)
        with patch.object(fixture.review_store, 'attempt', side_effect=RuntimeError('synthetic crash')):
            with self.assertRaises(RuntimeError):
                fixture.handle(request)
        fixture.core.governed_review_required = True
        fixture.core.action_reviewer = required_action_reviewer(self.statement,
            action_class='computer-use', path='/missing.sock', service_uid=os.getuid(), binding=self.binding)
        with self.assertRaisesRegex(ProviderDenied, 'Pending governed browser'):
            fixture.handle(request)
        self.assertEqual(fixture.forwarded, [])


class ReviewerFreshnessWaitTests(TestCase):
    """Seed 31 on iteration 41 (2026-09-19): a restriction barrier lapsed the
    reviewer's authority for a publisher cycle, the reviewer closed the
    connection, and the required check held the turn ("checker unavailable")
    with an unconfirmed outcome. No answer is asked again within a bound; a
    verified result, pass or not, stays final."""

    def setUp(self):
        self.binding = {'owner': {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')},
                        'generation': 7, 'run': str(uuid4()), 'policy_input_digest': 'a' * 64}
        self.statement = {'published': True, 'version': 1, 'guidance': 'Synthetic policy.'}

    def reviewer(self, answers, clock):
        from unittest import mock
        from . import reviewer_adapters
        from .alignment import check
        calls = []

        class FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __call__(self, statement, *, subject, content, operation=None, mode='advisory'):
                calls.append(clock())
                answer = answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                result = check(statement, subject=subject, content=content, operation=operation, mode=mode)
                result.update(decision='pass', reason='Synthetic reviewer result.')
                return result
        slept = []
        with mock.patch.object(reviewer_adapters, 'UnixActionChecker', FakeClient):
            reviewer = required_action_reviewer(self.statement, action_class='shell', path='/unused',
                service_uid=os.getuid(), binding=self.binding, freshness_wait=10, retry_interval=2,
                clock=clock, sleep=lambda seconds: (slept.append(seconds), setattr(clock, 'now', clock.now + seconds)))
        return reviewer, calls, slept

    def test_no_answer_is_asked_again_within_the_bound_and_a_result_is_final(self):
        def clock():
            return clock.now
        clock.now = 100.
        reviewer, calls, slept = self.reviewer([OSError('closed'), TimeoutError('deadline'), 'pass'], clock)
        proposal, result = reviewer.review(subject='s', action_class='shell', operation='terminal.run',
                                           arguments={'command': 'ls'}, authority={'run': self.binding['run']})
        self.assertEqual((len(calls), slept, result['decision']), (3, [2, 2], 'pass'))

    def test_a_refused_request_or_unverified_answer_holds_without_waiting(self):
        from .alignment import RequiredCheckDenied
        def clock():
            return clock.now
        for failure in (ValueError('Reviewer result binding denied.'), ProviderDenied('Reviewer denied.')):
            clock.now = 100.
            reviewer, calls, slept = self.reviewer([failure, 'pass'], clock)
            with self.subTest(failure=type(failure).__name__), self.assertRaises(RequiredCheckDenied):
                reviewer.review(subject='s', action_class='shell', operation='terminal.run',
                                arguments={'command': 'ls'}, authority={'run': self.binding['run']})
            self.assertEqual((len(calls), slept), (1, []))


    def test_reviewer_authority_rides_out_a_short_freshness_lapse(self):
        from unittest import mock
        from scripts.published_reviewer_fixture import fresh_authority
        def clock():
            return clock.now
        clock.now = 0.
        lapses = [True, True]
        session = mock.Mock()
        def authorize(channel, *, fresh):
            if lapses:
                lapses.pop()
                denied = ProviderDenied('Host service denied the operation.')
                denied.retryable = True
                raise denied
            return {'expires_at': 1e12, 'run_deadline': 1e12}
        session.authorize = authorize
        sleeps = []
        grant = fresh_authority(session, wait=3, interval=.25, clock=clock,
                                sleep=lambda s: (sleeps.append(s), setattr(clock, 'now', clock.now + s)))
        self.assertEqual((grant['expires_at'], sleeps), (1e12, [.25, .25]))
        final = ProviderDenied('Bot dispatch unavailable.')
        session.authorize = lambda channel, *, fresh: (_ for _ in ()).throw(final)
        with self.assertRaises(ProviderDenied):
            fresh_authority(session, wait=3, interval=.25, clock=clock, sleep=sleeps.append)
        self.assertEqual(len(sleeps), 2)  # a final denial is not retried
