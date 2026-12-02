"""The review model launcher contract (ADR 0083 amendment, 2026-10-02), without a provider."""
from copy import deepcopy
from pathlib import Path
import time
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import workspaces.review_model as contract
from scripts.published_reviewer_fixture import (PROFILE, evaluator_for, review_transport_for, reviewer_binding,
                                                reviewer_profile, scripted_review)
from scripts.reusable_reviewer import CONFIG_FIELDS, configuration
from .alignment import action_proposal
from .bot_dispatch import ROLES
from .firecracker import ProviderDenied
from .review_model import (SUPPORTED_REVIEW_MODELS, launcher_review_model, profile_digest,
                           published_review_model_checked, review_model_checked, review_profile)
from .reviewer_execution import profile_checked
from .reviewer_store_memory import memory_ledger
from .reviewer_transport import _digest
from .worker_assembly import resolve_statement

HAIKU = 'claude-haiku-4-5-20251001'


def published(model=HAIKU):
    return {'endpoint_revision': str(uuid4()), 'model': model, 'profile_digest': profile_digest(model),
            'key': {'handle': str(uuid4()), 'provider_workspace': 'workspace', 'key_id': 'first', 'key_version': 2}}


def run_config():
    now = time.time()
    grant = {'kind': 'bot-dispatch', 'schema': 1,
             'owner': {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')},
             'consumers': {r: {'id': r, 'incarnation': str(uuid4())} for r in ROLES},
             'session_digest': 'a' * 64, 'issued_at': now, 'expires_at': now + 25, 'run_deadline': now + 100}
    grant.update({k: str(uuid4()) for k in ('run', 'bot_version', 'conversation', 'message', 'issuer_incarnation')})
    grant.update({k: 1 for k in ('generation', 'session_epoch', 'sequence', 'eligibility_revision',
                               'permission_revision', 'manifest_revision', 'restriction_hwm', 'statement_version')})
    return {'binding': grant, 'targets': {r: {'id': r} for r in ROLES}, 'uid': 1000, 'gid': 1000,
            'company_statement': {'published': True, 'version': 1, 'guidance': 'Protect trust.'}}


class ReviewModelContractTests(TestCase):
    def setUp(self):
        self.published = published()
        self.config = launcher_review_model(self.published, socket='/run/custody.sock', uid=990)


    def test_launcher_configuration_mirrors_the_worker_credential_and_carries_no_key(self):
        import sys
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
        from published_bot_model_fixture import anthropic_credential
        key = self.published['key']
        worker = anthropic_credential({'transport': 'endpoint', 'endpoint': {'kind': 'anthropic', 'key': key}},
                                      '/run/custody.sock', 990)
        self.assertEqual(self.config['credential'], worker)
        self.assertEqual(self.config, {'model': HAIKU, 'endpoint_revision': self.published['endpoint_revision'],
                                       'profile_digest': profile_digest(HAIKU), 'credential': worker})
        self.assertEqual(review_model_checked(self.config), self.config)
        self.assertIsNone(review_model_checked(None))
        self.assertIsNone(launcher_review_model(None, socket=None, uid=990))
        with self.assertRaisesRegex(ProviderDenied, 'custody'):
            launcher_review_model(self.published, socket=None, uid=990)

    def test_closed_shapes_refuse_other_models_profiles_fields_and_handles(self):
        credential = self.config['credential']
        for value in ({**self.config, 'model': 'claude-opus-4-1'}, {**self.config, 'profile_digest': 'a' * 64},
                      {**self.config, 'api_key': 'sk-ant-x'}, {k: v for k, v in self.config.items() if k != 'credential'},
                      {**self.config, 'endpoint_revision': 3},
                      {**self.config, 'credential': {**credential, 'api_key_handle': credential['api_key_handle'][10:]}},
                      {**self.config, 'credential': {**credential, 'uid': -1}},
                      {**self.config, 'credential': {**credential, 'key_version': 0}},
                      {**self.config, 'credential': {**credential, 'secret': 'sk-ant-x'}}, HAIKU, []):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                review_model_checked(value)
        for value in ({**self.published, 'model': 'claude-opus-4-1'}, {**self.published, 'profile_digest': 'Z' * 64},
                      {**self.published, 'profile_digest': 7},
                      {**self.published, 'key': {**self.published['key'], 'handle': 'custody://x'}}, {}):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                published_review_model_checked(value)


class ReviewModelEvaluatorTests(TestCase):
    """The no-model path keeps the scripted fixture for every class; a failed model review never passes."""

    def setUp(self):
        from .test_published_reviewer_fixture import checked_sessions
        checked_sessions(self)

    def ledger(self, config):
        ledger = memory_ledger(reviewer_binding(config), reviewer_profile(config), budget=100000, capacity=4)
        self.addCleanup(ledger.close)
        return ledger

    def request(self, config, action_class, mode='required'):
        binding = reviewer_binding(config)
        return {'schema': 1, 'nonce': str(uuid4()), 'binding': binding, 'statement': config['company_statement'],
                'subject': config['binding']['owner']['subject'],
                'content': action_proposal(action_class, 'operation', {}, authority=binding),
                'operation': 'action.propose', 'mode': mode}

    def call(self, config):
        return lambda target, request: deepcopy(config['binding'])


    def test_a_selected_model_whose_key_cannot_be_resolved_never_passes(self):
        config = {**run_config(), 'reviewer_action_class': ['shell', 'automation'],
                  'review_model': launcher_review_model(published(), socket='/run/custody.sock', uid=990)}
        ledger = self.ledger(config)
        self.assertEqual(ledger.profile, review_profile(config['review_model']))
        # No custody listens on the configured socket: the key is unresolvable.
        evaluator = evaluator_for(config, ledger, self.call(config))
        for action_class, mode, expected in (('shell', 'required', 'hold'), ('shell', 'advisory', 'unavailable'),
                                             ('automation', 'required', 'hold')):
            with self.subTest(action_class=action_class, mode=mode):
                result = evaluator.evaluate_request(self.request(config, action_class, mode))
                self.assertEqual((result['decision'], result['mode']), (expected, mode))
