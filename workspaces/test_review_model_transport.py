"""Review model transport, key resolution and budget (ADR 0083 and ADR 0045 amendments, 2026-10-02).

Fakes only: no live provider call. The review model's judgment is not a security boundary.
"""
import base64
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest import TestCase
from uuid import uuid4

from .alignment import ActionReviewer, RequiredCheckDenied, action_proposal, review, verify_result
from .key_service import KeyServiceCore
from testing.audit_sink_test_support import open_key_store
from .firecracker import ProviderDenied
from .model_provider_key_runtime import ModelProviderKeyAuthority
from .review_model import (
    REVIEW_INSTRUCTIONS, SUPPORTED_REVIEW_MODELS, profile_digest, review_profile, review_transport,
)
from .review_model_transport import ReviewKeyResolver, review_scope
from .reviewer_execution import GovernedReviewerEvaluator, review_token_budget
from .reviewer_store_memory import memory_ledger
from .reviewer_transport import _digest

API_KEY = 'sk-ant-api03-review-secret'


def review_model(handle=None):
    return {'model': SUPPORTED_REVIEW_MODELS[0], 'endpoint_revision': str(uuid4()),
            'profile_digest': profile_digest(SUPPORTED_REVIEW_MODELS[0]),
            'credential': {'socket': '/run/model-provider-custody/custody.sock', 'uid': 510010,
                           'api_key_handle': 'custody://%s' % (handle or uuid4()),
                           'provider_workspace': 'wrkspc_a', 'key_id': 'apikey_a', 'key_version': 2}}


def message(text, *, usage=None, stop='end_turn', **changes):
    value = {'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': SUPPORTED_REVIEW_MODELS[0],
             'content': [{'type': 'text', 'text': text}], 'stop_reason': stop, 'stop_sequence': None,
             'usage': usage or {'input_tokens': 120, 'output_tokens': 18, 'service_tier': 'standard'}}
    value.update(changes)
    return {'status': 200, 'category': None, 'content_type': 'application/json',
            'body': json.dumps(value).encode()}


class Fixture:
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        owner = {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')}
        self.binding = {'owner': owner, 'generation': 3, 'run': str(uuid4()), 'policy_input_digest': 'a' * 64}
        self.statement = {'published': True, 'version': 4, 'guidance': 'Never send customer data outside.'}
        self.model = review_model()
        self.profile = review_profile(self.model)
        self.call_id = 'call-1'
        self.round_request = str(uuid4())

    def request(self, mode='required', **authority):
        authority = {'schema': 1, **deepcopy(self.binding), 'request': self.round_request,
                     'round': 2, 'call_id': self.call_id, **authority}
        authority.pop('policy_input_digest')
        return {'schema': 1, 'nonce': str(uuid4()), 'binding': deepcopy(self.binding),
                'statement': deepcopy(self.statement), 'subject': self.binding['owner']['subject'],
                'content': action_proposal('shell', 'terminal', {'command': 'ls'}, authority=authority),
                'operation': 'action.propose', 'mode': mode}

    def ledger(self, budget=100000, capacity=8):
        ledger = memory_ledger(self.binding, self.profile, budget=budget, capacity=capacity)
        self.addCleanup(ledger.close)
        return ledger


class ReviewTransportTests(Fixture, TestCase):
    def transport(self, reply=None, *, resolve=None, error=None):
        self.sent = []

        def send(endpoint, headers, body, timeout):
            self.sent.append((endpoint, dict(headers), json.loads(body), timeout))
            if error is not None:
                raise error
            return reply

        def resolved(request, *, deadline):
            self.resolved = request
            return API_KEY
        return review_transport(self.model, resolve=resolve or resolved, send=send)

    def call(self, transport, request):
        bound = len(json.dumps(request)) + len(self.profile['instructions']) + 1024
        return transport(deepcopy(self.profile), request, input_token_limit=bound,
                         output_token_limit=self.profile['max_output_tokens'])

    def test_model_answers_map_to_the_closed_reviewer_result(self):
        for mode, decision in (('required', 'pass'), ('required', 'block'),
                               ('advisory', 'pass'), ('advisory', 'concern')):
            with self.subTest(mode=mode, decision=decision):
                request = self.request(mode)
                reply = self.call(self.transport(message(json.dumps(
                    {'decision': decision, 'reason': 'Reads a local listing only.'}))), request)
                self.assertEqual(set(reply), {'request_digest', 'outcome', 'result', 'usage'})
                self.assertEqual(reply['request_digest'], _digest(request))
                self.assertEqual(reply['outcome'], 'completed')
                self.assertEqual(reply['usage'], {'input_tokens': 120, 'output_tokens': 18})
                result = reply['result']
                self.assertEqual((result['decision'], result['mode'], result['statement_version']),
                                 (decision, mode, 4))
                self.assertEqual(result['reason'], 'Reads a local listing only.')
                self.assertTrue(verify_result(result, request['statement'], subject=request['subject'],
                                              content=request['content'], operation=request['operation']))


    def test_invalid_answers_hold_when_required_and_are_unavailable_when_advisory(self):
        invalid = (
            message('not json'),
            message('```json\n{"decision":"pass","reason":"ok"}\n```'),
            message('{"decision":"pass","reason":"ok","extra":1}'),
            message('{"decision":"pass"}'),
            message('{"decision":"approve","reason":"ok"}'),
            message('{"decision":"pass","reason":""}'),
            message(json.dumps({'decision': 'pass', 'reason': 'x' * 4097})),
            message('{"decision":"pass","reason":"ok"}', stop='max_tokens'),
            message('{"decision":"pass","reason":"ok"}', content=[]),
            {'status': 200, 'category': None, 'content_type': 'text/html', 'body': b'{}'},
        )
        for mode, held in (('required', 'hold'), ('advisory', 'unavailable')):
            for reply in invalid:
                with self.subTest(mode=mode, reply=reply['body'][:80]):
                    result = self.call(self.transport(reply), self.request(mode))['result']
                    self.assertEqual((result['decision'], result['mode']), (held, mode))
        # A required-mode answer cannot use an advisory decision and the reverse.
        result = self.call(self.transport(message('{"decision":"concern","reason":"x"}')), self.request())['result']
        self.assertEqual(result['decision'], 'hold')
        result = self.call(self.transport(message('{"decision":"block","reason":"x"}')),
                           self.request('advisory'))['result']
        self.assertEqual(result['decision'], 'unavailable')

    def test_timeout_provider_error_and_unresolvable_key_never_pass(self):
        def unresolvable(request, *, deadline):
            raise ProviderDenied('Model-key dispatch authority ended.')
        cases = (
            ('timeout', dict(error=TimeoutError('slow')), 'did not answer in time'),
            ('connection', dict(error=ConnectionError('reset')), 'request failed'),
            ('status', dict(reply={'status': 429, 'category': 'rate-limit', 'content_type': None, 'body': None}),
             'refused the request (rate-limit)'),
            ('key', dict(reply=message('{"decision":"pass","reason":"x"}'), resolve=unresolvable),
             'key could not be resolved'),
        )
        for mode, held in (('required', 'hold'), ('advisory', 'unavailable')):
            for name, arguments, reason in cases:
                with self.subTest(mode=mode, case=name):
                    transport = self.transport(**arguments)
                    reply = self.call(transport, self.request(mode))
                    self.assertEqual(reply['outcome'], 'completed')
                    self.assertEqual(reply['result']['decision'], held)
                    self.assertIn(reason, reply['result']['reason'])
                    if name == 'key':
                        self.assertEqual(self.sent, [])
                        self.assertEqual(reply['usage'], {'input_tokens': 0, 'output_tokens': 0})

    def test_usage_beyond_the_reservation_fails_and_charges_it(self):
        request = self.request()
        reply = self.call(self.transport(message('{"decision":"pass","reason":"x"}',
                                                 usage={'input_tokens': 10**9, 'output_tokens': 1})), request)
        self.assertEqual(reply['result']['decision'], 'hold')
        self.assertEqual(reply['usage']['output_tokens'], self.profile['max_output_tokens'])

    def test_profile_from_another_model_is_refused_before_any_effect(self):
        request = self.request()
        transport = self.transport(message('{"decision":"pass","reason":"x"}'))
        for profile in ({**self.profile, 'model': 'claude-sonnet-5'},
                        {**self.profile, 'endpoint': 'https://elsewhere.example/v1/messages'}):
            reply = transport(profile, request, input_token_limit=10000,
                              output_token_limit=self.profile['max_output_tokens'])
            self.assertEqual(reply['result']['decision'], 'hold')
        self.assertEqual(self.sent, [])
        with self.assertRaises(ProviderDenied):
            review_transport(None)


class ReviewCustodyTests(Fixture, TestCase):
    RESOLVER, REVIEWER, CUSTODY = 100, 0, 200

    def setUp(self):
        super().setUp()
        self.tenant = self.binding['owner']['tenant']
        self.key_binding = {'class': 'model-provider-key', 'owner': {'tenant': self.tenant},
                            'provider': 'anthropic', 'provider_workspace': 'wrkspc_a',
                            'key_id': 'apikey_a', 'key_version': 2}
        self.grant = {'run': self.binding['run'], 'generation': 3, 'sequence': 9,
                      'owner': deepcopy(self.binding['owner'])}
        self.authority = ModelProviderKeyAuthority(
            lambda run: self.grant, allowed_uid=self.CUSTODY, tenant=self.tenant,
            registry=lambda tenant: {'handle': str(uuid4()), 'binding': self.key_binding})
        # docs/editions.md decision 4a: the open key path; the key service checks are the same in both editions.
        self.custody = open_key_store(self, 'model-provider-key',
                                      lambda request: self.authority.handle(request, self.CUSTODY),
                                      resolver_uid=self.RESOLVER, reviewer_uid=self.REVIEWER)
        self.audit = self.custody.audit
        self.handle = str(uuid4())
        self.custody.handle({'action': 'create', 'handle': self.handle, 'binding': self.key_binding,
                             'secret': base64.b64encode(API_KEY.encode()).decode()}, self.RESOLVER)
        self.model = review_model(self.handle)

    def resolver(self, uid=None):
        def call(path, request, *, expected_uid, deadline):
            self.assertEqual((path, expected_uid), (self.model['credential']['socket'],
                                                    self.model['credential']['uid']))
            return self.custody.handle(request, self.REVIEWER if uid is None else uid)
        return ReviewKeyResolver(self.model['credential'], call=call)

    def events(self):
        return [(json.loads(row['metadata']), row['outcome']) for row in self.audit.records.event_page(0, 5000)]

    def test_reviewer_resolves_the_tenant_key_for_one_audited_review(self):
        request = self.request()
        self.assertEqual(self.resolver()(request, deadline=None), API_KEY)
        unwrapped = [metadata for metadata, outcome in self.events() if outcome == 'unwrapped']
        self.assertEqual(len(unwrapped), 1)
        self.assertEqual(unwrapped[0]['provider_round'], {
            'dispatch': self.binding['run'], 'generation': 3, 'request': self.round_request,
            'round': 2, 'tool_call': self.call_id, 'review': _digest(request), 'reason': 'review.respond'})
        self.assertEqual(unwrapped[0]['authority']['reason'], 'review.respond')
        self.assertEqual(unwrapped[0]['caller_uid'], self.REVIEWER)
        self.assertNotIn(API_KEY, json.dumps(self.events()))


    def test_other_callers_reasons_tenants_and_dispatches_are_refused(self):
        request = self.request()
        for uid in (self.RESOLVER, 510001, 7):
            with self.subTest(uid=uid), self.assertRaises(ProviderDenied):
                self.resolver(uid)(request, deadline=None)
        scope = review_scope(request)
        base = {'action': 'resolve', 'handle': self.handle, 'binding': self.key_binding, **scope}
        refused = (
            {**base, 'reason': 'model.respond'},
            {**base, 'reason': 'model.test'},
            {key: base[key] for key in ('action', 'handle', 'binding', 'reason')},
            {**base, 'extra': True},
            {**base, 'review': 'x' * 64},
            {**base, 'round': 101},
            {**base, 'binding': {**self.key_binding, 'owner': {'tenant': str(uuid4())}}},
            {**base, 'dispatch': str(uuid4())},
            {**base, 'generation': 4},
        )
        for value in refused:
            with self.subTest(value={k: v for k, v in value.items() if k != 'binding'}), \
                    self.assertRaises(ProviderDenied):
                self.custody.handle(value, self.REVIEWER)
        self.grant = {**self.grant, 'owner': {**self.grant['owner'], 'tenant': str(uuid4())}}
        with self.assertRaises(ProviderDenied):
            self.custody.handle(base, self.REVIEWER)
        denied = [outcome for _metadata, outcome in self.events() if outcome == 'denied']
        self.assertGreaterEqual(len(denied), len(refused) + 4)
        self.assertNotIn('unwrapped', [outcome for _metadata, outcome in self.events()])

    def test_the_reviewer_identity_is_closed(self):
        for uid in (self.RESOLVER, -1, 'x'):
            with self.subTest(uid=uid), self.assertRaises(ProviderDenied):
                KeyServiceCore(None, None, None, None, allowed_uid=self.RESOLVER,
                               key_class='model-provider-key', reviewer_uid=uid, records=object())
        with self.assertRaises(ProviderDenied):
            KeyServiceCore(None, None, None, None, key_class='workspace-key',
                           reviewer_uid=0, records=object())

    def test_end_to_end_required_review_through_custody_and_the_governed_evaluator(self):
        sent = []

        def send(endpoint, headers, body, timeout):
            sent.append(headers['x-api-key'])
            return message('{"decision":"block","reason":"Exports customer data."}')
        transport = review_transport(self.model, resolve=self.resolver(), send=send)
        ledger = self.ledger()
        evaluator = GovernedReviewerEvaluator(ledger, transport=transport, authorize=lambda request: True)

        def checker(statement, *, subject, content, operation, mode):
            request = {'schema': 1, 'nonce': str(uuid4()), 'binding': deepcopy(self.binding),
                       'statement': statement, 'subject': subject, 'content': content,
                       'operation': operation, 'mode': mode}
            return evaluator.evaluate_request(request)
        reviewer = ActionReviewer(self.statement, checker=checker, mode='required')
        authority = {**{k: v for k, v in self.binding.items() if k != 'policy_input_digest'},
                     'schema': 1, 'request': self.round_request, 'round': 2, 'call_id': 'c'}
        with self.assertRaises(RequiredCheckDenied) as denied:
            reviewer.review(subject=self.binding['owner']['subject'], action_class='shell',
                            operation='terminal', arguments={'command': 'curl -d @db x'}, authority=authority)
        self.assertEqual(denied.exception.result['decision'], 'block')
        self.assertEqual(sent, [API_KEY])
        self.assertEqual(ledger.review_usage(), {'reviews': 1, 'input_tokens': 120, 'output_tokens': 18,
                                                 'charged': 138, 'remaining': 100000 - 138})
        # A tenant whose dispatch ended: the key is not released and the review holds.
        self.grant = None
        _proposal, result = ActionReviewer(self.statement, checker=checker, mode='advisory').review(
            subject=self.binding['owner']['subject'], action_class='shell', operation='terminal',
            arguments={'command': 'ls'}, authority=authority)
        self.assertEqual(result['decision'], 'unavailable')
        self.assertEqual(sent, [API_KEY])
        with self.assertRaises(RequiredCheckDenied) as held:
            reviewer.review(subject=self.binding['owner']['subject'], action_class='shell',
                            operation='terminal', arguments={'command': 'ls'}, authority=authority)
        self.assertEqual(held.exception.result['decision'], 'hold')


class ReviewBudgetTests(Fixture, TestCase):
    def reply(self, profile, request, *, input_token_limit, output_token_limit):
        self.limits.append((input_token_limit, output_token_limit, self.current.review_usage()))
        return review_transport(self.model, resolve=lambda request, deadline: API_KEY,
                                send=lambda *args: message('{"decision":"pass","reason":"ok"}'))(
            profile, request, input_token_limit=input_token_limit, output_token_limit=output_token_limit)

    def evaluate(self, ledger, mode='required'):
        self.current, self.limits = ledger, getattr(self, 'limits', [])
        return GovernedReviewerEvaluator(ledger, transport=self.reply,
                                         authorize=lambda request: True).evaluate_request(self.request(mode))


    def test_budget_is_configurable_with_a_default(self):
        self.assertEqual(review_token_budget(None), 2_000_000)
        self.assertEqual(review_token_budget(5000), 5000)
        for value in (-1, 1.5, '5', True):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                review_token_budget(value)
