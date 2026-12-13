"""Composed scripted reviewer evidence, without a live provider or guest."""
from copy import deepcopy
import os
import socket
from threading import Thread
import time
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from scripts.published_reviewer_fixture import PROFILE, evaluator_for, reviewer_binding, scripted_review
from .alignment import action_proposal
from .bot_dispatch import ROLES, grant_binding_fields, grant_checked
from .firecracker import ProviderDenied
from .model_session import ModelSession
from .reviewer_store_memory import memory_ledger
from .reviewer_transport import ReviewerConnectionHandler, _receive, _send, REQUEST_LIMIT, RESPONSE_LIMIT


class CheckedSession(ModelSession):
    """Test double for the node session: one admission read through the fixture call."""
    def _authorize_once(self):
        grant = self.call(self.targets['dispatcher'], {'action': 'check', 'run': self.binding['run']})
        grant_checked(grant)
        if any(grant[key] != self.binding[key] for key in grant_binding_fields(self.binding)):
            raise ProviderDenied('Model admission binding changed.')
        return grant


def checked_sessions(test):
    """Serve reviewer sessions from the test double; an internal change removed the legacy session selection."""
    patcher = patch('scripts.published_reviewer_fixture.configured_model_session',
                    lambda config, call, **options: CheckedSession(
                        config['binding'], config['targets'], call, **options))
    patcher.start()
    test.addCleanup(patcher.stop)


# ADR 0194: a review setting with protection off, and one of a clear conversation.
REVIEW_SETTINGS = ({'protection': False, 'state': 'required'}, {'protection': True, 'state': 'clear'})


class PublishedReviewerFixtureTests(TestCase):
    def setUp(self):
        checked_sessions(self)
        now = time.time()
        grant = {'kind': 'bot-dispatch', 'schema': 1,
                 'owner': {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')},
                 'consumers': {r: {'id': r, 'incarnation': str(uuid4())} for r in ROLES},
                 'session_digest': 'a' * 64, 'issued_at': now, 'expires_at': now + 25,
                 'run_deadline': now + 100}
        grant.update({k: str(uuid4()) for k in ('run', 'bot_version', 'conversation', 'message', 'issuer_incarnation')})
        grant.update({k: 1 for k in ('generation', 'session_epoch', 'sequence', 'eligibility_revision',
                                   'permission_revision', 'manifest_revision', 'restriction_hwm',
                                   'statement_version')})
        self.config = {'binding': grant, 'targets': {r: {'id': r} for r in ROLES},
                       'company_statement': {'published': True, 'version': 1, 'guidance': 'Protect trust.'}}
        self.binding = reviewer_binding(self.config)
        self.request = {'schema': 1, 'nonce': str(uuid4()), 'binding': self.binding,
                        'statement': self.config['company_statement'], 'subject': grant['owner']['subject'],
                        'content': action_proposal('shell', 'terminal', {'command': 'true'}, authority=self.binding),
                        'operation': 'action.propose', 'mode': 'required'}
        self.calls, self.effects = [], []
        self.ledger = self.open(True)

    def open(self, initialize=False):
        ledger = memory_ledger(self.binding, PROFILE, budget=100000, capacity=4,
                               account=None if initialize else self.ledger.records.account)
        self.addCleanup(ledger.close)
        return ledger

    def call(self, target, request):
        self.calls.append(target['id'])
        self.assertEqual(request, {'action': 'check', 'run': self.config['binding']['run']})
        return deepcopy(self.config['binding'])

    def transport(self, *args, **kwargs):
        self.effects.append(True)
        self.assertEqual(self.ledger.records.account.first('state')[0], 'unknown')
        return scripted_review(*args, **kwargs)

    def evaluate(self, call=None, transport=None):
        return evaluator_for(self.config, self.ledger, call or self.call, transport or self.transport)

    def test_socket_round_trip_checks_authority_and_persists_before_effect(self):
        host, client = socket.socketpair()
        replies = []
        def exchange():
            with client:
                _send(client, self.request, REQUEST_LIMIT, time.monotonic() + 5)
                replies.append(_receive(client, RESPONSE_LIMIT, time.monotonic() + 5))
        thread = Thread(target=exchange)
        thread.start()
        try:
            with host:
                ReviewerConnectionHandler(client_uid=os.getuid(), binding=self.binding,
                    statement=self.request['statement'], evaluator=self.evaluate()).handle(host)
        finally:
            thread.join(6)
        self.assertFalse(thread.is_alive())
        self.assertEqual(replies[0]['result']['decision'], 'pass')
        self.assertEqual(len(self.effects), 1)
        self.assertEqual(self.calls, ['dispatcher'] * 3)

    def test_conflicting_and_expired_grants_deny_without_provider(self):
        for change in ({'generation': 2}, {'issued_at': time.time()-30, 'expires_at': time.time()-1}):
            def call(target, request, *, _change=change):
                grant = self.call(target, request)
                grant.update(_change)
                return grant
            with self.assertRaises(ProviderDenied):
                self.evaluate(call=call).evaluate_request(self.request)
        self.assertEqual(self.effects, [])
        self.assertEqual(len(self.ledger.records.account.reviews), 0)

    def test_non_shell_proposal_denied_before_reservation(self):
        self.request['content'] = action_proposal('computer-use', 'browser.click', {}, authority=self.binding)
        with self.assertRaises(ProviderDenied):
            self.evaluate().evaluate_request(self.request)
        self.assertEqual(self.effects, [])
        # ADR 0194: the hold before an Anthropic review model. Without a review setting the inner review runs
        # (moved from test_sovereign_policy, docs/editions.md).
        from scripts.published_reviewer_fixture import protected_review
        reviewed = []

        def inner(profile, request, **limits):
            reviewed.append(request)
            return {'outcome': 'completed', 'result': {'decision': 'pass'}}
        self.assertEqual(protected_review(inner, self.config), inner)
        # docs/editions.md: the class routing is of an extension; the open edition refuses review settings that name
        # it. The suite of an extension reviews them.
        from testing.edition_test_support import as_open_edition
        from workspaces.extensions import NotOffered
        for value in REVIEW_SETTINGS:
            with self.subTest(value=value), as_open_edition(), self.assertRaises(NotOffered):
                protected_review(inner, dict(self.config, routing=value))

    def test_current_authority_loss_after_effect_prevents_pass(self):
        def revoked(*args, **kwargs):
            result = self.transport(*args, **kwargs)
            self.config['binding']['generation'] += 1
            return result
        with self.assertRaises(ProviderDenied):
            self.evaluate(transport=revoked).evaluate_request(self.request)
        self.assertEqual(len(self.effects), 1)
        self.assertEqual(self.ledger.records.account.first('state', 'terminal'), ('completed', 1))
