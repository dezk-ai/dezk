"""ADR 0209 phase 2: the closed contract of an answered assistant call."""
from unittest import TestCase
from uuid import uuid4

from . import assistant_contract as contract
from .assistant_contract import (ADMIN, ANSWER_DEADLINE_SECONDS, AssistantContractError,
                                 company_key, same_answer, sign_answer, sign_call, summary_checked,
                                 verify_answer, verify_call)

TENANT = str(uuid4())
OTHER_TENANT = str(uuid4())
NOW = 1_800_000_000_000


class ContractFixture(TestCase):
    def setUp(self):
        self.key = company_key('control-plane-secret', TENANT)
        self.owner = {'tenant': TENANT, 'subject': str(uuid4())}
        self.other = {'tenant': TENANT, 'subject': str(uuid4())}

    def record(self, owner=None, name='list_records', arguments=None, outside=(), now=NOW):
        subject = (owner or self.owner)['subject']
        return sign_call(self.key, TENANT, subject, call=str(uuid4()), kind=ADMIN, bot=str(uuid4()),
                         conversation=str(uuid4()), name=name,
                         arguments={'kind': 'members'} if arguments is None else arguments,
                         outside=list(outside), issued_at_ms=now,
                         deadline_at_ms=now + ANSWER_DEADLINE_SECONDS * 1000)

    def answer(self, event, *, member=None, status='ok', content='{"rows":[]}'):
        return sign_answer(self.key, TENANT, member or self.owner['subject'],
                           call=event['call'], name=event['name'], status=status, content=content)


class KeyTests(ContractFixture):
    def test_the_key_is_per_company_and_per_secret(self):
        self.assertEqual(company_key('control-plane-secret', TENANT), self.key)
        self.assertNotEqual(company_key('control-plane-secret', OTHER_TENANT), self.key)
        self.assertNotEqual(company_key('another-secret', TENANT), self.key)
        self.assertRegex(self.key, r'^[0-9a-f]{64}$')
        with self.assertRaises(AssistantContractError):
            company_key('', TENANT)
        with self.assertRaises(AssistantContractError):
            company_key('secret', 'not-a-company')


class CallTests(ContractFixture):
    def test_a_forged_moved_or_misshapen_answer_is_refused(self):
        event, second = self.record(), self.record()
        good = self.answer(event)
        self.assertEqual(verify_answer(self.key, TENANT, self.owner['subject'], good,
                                       call=event['call'], name=event['name']), good)
        self.assertTrue(same_answer(good, dict(good)))
        changed = self.answer(event, content='{"rows":[1]}')
        self.assertFalse(same_answer(good, changed))
        cases = {
            'forged content': ({**good, 'content': '{"rows":["forged"]}'}, 'signature'),
            'forged signature': ({**good, 'signature': 'a' * 64}, 'signature'),
            'another member': (self.answer(event, member=self.other['subject'], content='{}'), 'signature'),
            'extra field': ({**good, 'held': False}, 'invalid'),
            'wrong status': ({**good, 'status': 'done'}, 'invalid'),
            'empty content': ({**good, 'content': ''}, 'invalid'),
            'too long': ({**good, 'content': 'x' * (contract.MAX_CONTENT_CHARS + 1)}, 'invalid'),
        }
        for label, (answer, code) in cases.items():
            with self.subTest(label), self.assertRaises(AssistantContractError) as caught:
                verify_answer(self.key, TENANT, self.owner['subject'], answer,
                              call=event['call'], name=event['name'])
            self.assertEqual(caught.exception.code, code)
        # An answer moved to another call names that call and fails.
        moved = {**good, 'call': second['call']}
        with self.assertRaises(AssistantContractError) as caught:
            verify_answer(self.key, TENANT, self.owner['subject'], moved,
                          call=second['call'], name=second['name'])
        self.assertEqual(caught.exception.code, 'signature')

    def test_the_event_shape_is_closed_and_bounded(self):
        with self.assertRaises(AssistantContractError):
            self.record(name='Not A Tool')
        with self.assertRaises(AssistantContractError):
            self.record(outside=['browser'])
        with self.assertRaises(AssistantContractError):
            self.record(outside=['skill', 'file'])  # not sorted
        with self.assertRaises(AssistantContractError):
            self.record(arguments={'text': 'x' * contract.MAX_ARGUMENTS_BYTES})
        event = self.record()
        with self.assertRaises(AssistantContractError):
            verify_call(self.key, TENANT, self.owner['subject'], {**event, 'company': TENANT})


class SummaryTests(TestCase):
    def test_the_published_summary_is_closed(self):
        admin = {'section': 'Your access (from the server, current for this step):', 'tools': ['list_records'],
                 'read_kinds': ['members', 'my_access']}
        self.assertEqual(summary_checked({ADMIN: admin}), {ADMIN: admin})
        refused = [
            {}, {'operator_assistant': admin}, {ADMIN: {**admin, 'role': 'company_admin'}},
            {ADMIN: {'tools': ['list_records']}}, {ADMIN: {**admin, 'tools': ['b', 'a']}},
            {ADMIN: {**admin, 'findings_on_computer': 'allowed'}}, {ADMIN: {**admin, 'routine_tools': ['list_records']}},
            {ADMIN: {**admin, 'section': 'x' * (contract.MAX_SECTION + 1)}},
        ]
        for value in refused:
            with self.subTest(value=value), self.assertRaises(AssistantContractError):
                summary_checked(value)
