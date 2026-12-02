"""ADR 0209 phase 2: the closed contract of an answered assistant call, through its fakes."""
from unittest import TestCase
from uuid import uuid4

from . import assistant_contract as contract
from .assistant_contract import (ADMIN, ANSWER_DEADLINE_SECONDS, AssistantContractError, _uuid, answer_checked,
                                 company_key, key_checked, same_answer, sign_answer, sign_call, summary_checked,
                                 verify_answer, verify_call)

TENANT = str(uuid4())
OTHER_TENANT = str(uuid4())
NOW = 1_800_000_000_000


class FakeOutstandingCalls:
    """An in-memory `OutstandingCalls` (formerly in workspaces/assistant_contract.py)."""

    def __init__(self, key, tenant):
        self.key, self.tenant = key_checked(key), _uuid(tenant)
        self.calls = {}

    def _owned(self, owner, call):
        found = self.calls.get(call)
        if found is None or found['owner'] != owner:
            raise AssistantContractError('not_found', 'No such call.')
        return found

    def record(self, owner, *, call, kind, bot, conversation, name, arguments, outside, now_ms):
        if owner.get('tenant') != self.tenant:
            raise AssistantContractError('not_found', 'No such call.')
        if call in self.calls:
            return self._owned(owner, call)['event']
        event = sign_call(self.key, self.tenant, owner['subject'], call=call, kind=kind, bot=bot,
                          conversation=conversation, name=name, arguments=arguments,
                          outside=outside, issued_at_ms=now_ms,
                          deadline_at_ms=now_ms + ANSWER_DEADLINE_SECONDS * 1000)
        self.calls[call] = {'owner': dict(owner), 'event': event, 'state': 'pending', 'answer': None}
        return event

    def poll(self, owner, call, *, now_ms):
        found = self._owned(owner, call)
        if found['state'] == 'pending' and now_ms >= found['event']['deadline_at_ms']:
            found['state'] = 'expired'
        return {'event': found['event'], 'state': found['state'], 'answer': found['answer']}

    def pending(self, owner, *, now_ms):
        return [found['event'] for found in self.calls.values()
                if found['owner'] == owner
                and self.poll(owner, found['event']['call'], now_ms=now_ms)['state'] == 'pending']

    def accept(self, owner, answer, *, now_ms):
        answer_checked(answer)
        found = self._owned(owner, answer['call'])
        state = self.poll(owner, answer['call'], now_ms=now_ms)['state']
        if state == 'answered':
            if same_answer(found['answer'], answer):
                return found['answer']
            raise AssistantContractError('answered', 'This call already has an answer.')
        if state in ('expired', 'failed'):
            raise AssistantContractError('expired', 'This call is no longer waiting.')
        verify_answer(self.key, self.tenant, owner['subject'], answer, call=found['event']['call'],
                      name=found['event']['name'])
        found['state'], found['answer'] = 'answered', dict(answer)
        return found['answer']

    def fail(self, owner, call, *, now_ms):
        if self.poll(owner, call, now_ms=now_ms)['state'] == 'pending':
            self.calls[call]['state'] = 'failed'
        return self.poll(owner, call, now_ms=now_ms)


class FakeAnswerer:
    """A `CallAnswerer` that answers every verified call with a fixed result."""

    def __init__(self, key, tenant, content='{"rows":[]}', status='ok'):
        self.key, self.tenant, self.content, self.status = key_checked(key), _uuid(tenant), content, status
        self.events = []

    def answer(self, member, event):
        verify_call(self.key, self.tenant, member, event)
        self.events.append(event)
        return sign_answer(self.key, self.tenant, member, call=event['call'], name=event['name'],
                           status=self.status, content=self.content)


class ContractFixture(TestCase):
    def setUp(self):
        self.key = company_key('control-plane-secret', TENANT)
        self.owner = {'tenant': TENANT, 'subject': str(uuid4())}
        self.other = {'tenant': TENANT, 'subject': str(uuid4())}
        self.calls = FakeOutstandingCalls(self.key, TENANT)
        self.answerer = FakeAnswerer(self.key, TENANT)

    def record(self, owner=None, name='list_records', arguments=None, outside=(), now=NOW):
        return self.calls.record(owner or self.owner, call=str(uuid4()), kind=ADMIN, bot=str(uuid4()),
                                 conversation=str(uuid4()), name=name,
                                 arguments={'kind': 'members'} if arguments is None else arguments,
                                 outside=list(outside), now_ms=now)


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
    def test_the_owner_page_relays_a_call_and_the_answer_is_accepted_once(self):
        event = self.record(outside=['file', 'skill'])
        self.assertEqual(self.calls.pending(self.owner, now_ms=NOW + 1), [event])
        self.assertEqual(event['deadline_at_ms'] - event['issued_at_ms'], ANSWER_DEADLINE_SECONDS * 1000)
        answer = self.answerer.answer(self.owner['subject'], event)
        self.assertEqual(self.calls.accept(self.owner, answer, now_ms=NOW + 2), answer)
        self.assertEqual(self.calls.poll(self.owner, event['call'], now_ms=NOW + 3)['state'], 'answered')
        # An exact repeat returns the record and changes nothing.
        self.assertEqual(self.calls.accept(self.owner, dict(answer), now_ms=NOW + 4), answer)
        # Any other answer for the same call is refused.
        other = sign_answer(self.key, TENANT, self.owner['subject'], call=event['call'], name=event['name'],
                            status='ok', content='{"rows":[1]}')
        with self.assertRaises(AssistantContractError) as caught:
            self.calls.accept(self.owner, other, now_ms=NOW + 5)
        self.assertEqual(caught.exception.code, 'answered')
        self.assertEqual(self.calls.pending(self.owner, now_ms=NOW + 6), [])


    def test_a_forged_moved_or_misshapen_answer_is_refused(self):
        event, second = self.record(), self.record()
        good = self.answerer.answer(self.owner['subject'], event)
        cases = {
            'forged content': ({**good, 'content': '{"rows":["forged"]}'}, 'signature'),
            'forged signature': ({**good, 'signature': 'a' * 64}, 'signature'),
            'another member': (sign_answer(self.key, TENANT, self.other['subject'], call=event['call'],
                                           name=event['name'], status='ok', content='{}'), 'signature'),
            'extra field': ({**good, 'held': False}, 'invalid'),
            'wrong status': ({**good, 'status': 'done'}, 'invalid'),
            'empty content': ({**good, 'content': ''}, 'invalid'),
            'too long': ({**good, 'content': 'x' * (contract.MAX_CONTENT_CHARS + 1)}, 'invalid'),
        }
        for label, (answer, code) in cases.items():
            with self.subTest(label), self.assertRaises(AssistantContractError) as caught:
                self.calls.accept(self.owner, answer, now_ms=NOW + 1)
            self.assertEqual(caught.exception.code, code)
        # An answer moved to another call names that call and fails.
        moved = {**good, 'call': second['call']}
        with self.assertRaises(AssistantContractError) as caught:
            self.calls.accept(self.owner, moved, now_ms=NOW + 1)
        self.assertEqual(caught.exception.code, 'signature')
        self.assertEqual(self.calls.poll(self.owner, event['call'], now_ms=NOW + 1)['state'], 'pending')

    def test_an_unanswered_call_expires_at_its_deadline_and_refuses_a_late_answer(self):
        event = self.record()
        answer = self.answerer.answer(self.owner['subject'], event)
        late = event['deadline_at_ms']
        self.assertEqual(self.calls.poll(self.owner, event['call'], now_ms=late - 1)['state'], 'pending')
        self.assertEqual(self.calls.poll(self.owner, event['call'], now_ms=late)['state'], 'expired')
        with self.assertRaises(AssistantContractError) as caught:
            self.calls.accept(self.owner, answer, now_ms=late + 1)
        self.assertEqual(caught.exception.code, 'expired')
        self.assertEqual(self.calls.pending(self.owner, now_ms=late), [])

    def test_a_control_plane_outage_ends_only_that_call(self):
        event, other = self.record(), self.record()
        self.assertEqual(self.calls.fail(self.owner, event['call'], now_ms=NOW + 1)['state'], 'failed')
        answer = self.answerer.answer(self.owner['subject'], event)
        with self.assertRaises(AssistantContractError) as caught:
            self.calls.accept(self.owner, answer, now_ms=NOW + 2)
        self.assertEqual(caught.exception.code, 'expired')
        self.assertEqual(self.calls.pending(self.owner, now_ms=NOW + 2), [other])
        # An answered call is not failed afterwards, and another member cannot fail a call.
        self.calls.accept(self.owner, self.answerer.answer(self.owner['subject'], other), now_ms=NOW + 3)
        self.assertEqual(self.calls.fail(self.owner, other['call'], now_ms=NOW + 4)['state'], 'answered')
        with self.assertRaises(AssistantContractError):
            self.calls.fail(self.other, other['call'], now_ms=NOW + 4)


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
