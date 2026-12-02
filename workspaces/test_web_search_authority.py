"""The search key custody authority (ADR 0080, ADR 0015 amendment 2026-10-24)."""
from unittest import TestCase
from uuid import uuid4

from .firecracker import ProviderDenied
from .web_search_authority import SearchKeyAuthority

CUSTODY = 300


class Dispatches:
    def __init__(self):
        self.rows = {}

    def active(self, dispatch):
        return self.rows.get(dispatch)


class SearchKeyCustodyAuthorityTests(TestCase):
    def setUp(self):
        self.tenant, self.subject, self.dispatch, self.handle = (str(uuid4()) for _ in range(4))
        self.binding = {'class': 'search-provider-key', 'owner': {'tenant': self.tenant}, 'provider': 'brave',
                        'key_id': str(uuid4()), 'key_version': 3}
        self.dispatches = Dispatches()
        self.dispatches.rows[self.dispatch] = {'owner': {'tenant': self.tenant, 'subject': self.subject,
                                                         'workspace': str(uuid4())},
                                               'generation': 4, 'dispatch': self.dispatch}
        self.entry = {'provider': 'brave', 'handle': self.handle, 'key_version': 3,
                      'key_id': self.binding['key_id'], 'daily_cap': 500}
        self.authority = SearchKeyAuthority(
            self.dispatches, CUSTODY, entry=lambda tenant, subject: (
                self.entry if (tenant, subject) == (self.tenant, self.subject) else None),
            tenant_exists=lambda tenant: tenant == self.tenant)

    def resolve(self, **changes):
        return self.authority.handle({'operation': 'resolve', 'binding': self.binding, 'handle': self.handle,
                                      'reason': 'web.search', 'dispatch': self.dispatch, 'subject': self.subject,
                                      **changes}, CUSTODY)

    def test_create_and_retire_need_the_company(self):
        for operation in ('create', 'retire'):
            answer = self.authority.handle({'operation': operation, 'binding': self.binding,
                                            'handle': self.handle}, CUSTODY)
            self.assertEqual(answer['tenant'], self.tenant)
        with self.assertRaises(ProviderDenied):
            self.authority.handle({'operation': 'create', 'handle': self.handle,
                                   'binding': {**self.binding, 'owner': {'tenant': str(uuid4())}}}, CUSTODY)

    def test_resolve_needs_the_admitted_dispatch_and_the_current_entry(self):
        answer = self.resolve()
        self.assertEqual((answer['dispatch'], answer['subject'], answer['generation']),
                         (self.dispatch, self.subject, 4))
        self.assertEqual(self.resolve(), answer)
        for changes in ({'subject': str(uuid4())}, {'dispatch': str(uuid4())}, {'handle': str(uuid4())},
                        {'binding': {**self.binding, 'key_version': 2}}, {'reason': 'model.respond'}):
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                self.resolve(**changes)
        self.entry = None
        with self.assertRaises(ProviderDenied):
            self.resolve()


    def test_only_custody_asks_with_a_closed_request(self):
        with self.assertRaises(ProviderDenied):
            self.authority.handle({'operation': 'create', 'binding': self.binding, 'handle': self.handle}, 1)
        with self.assertRaises(ProviderDenied):
            self.authority.handle({'operation': 'create', 'binding': self.binding}, CUSTODY)
        with self.assertRaises(ProviderDenied):
            self.authority.handle({'operation': 'resolve', 'binding': self.binding, 'handle': self.handle}, CUSTODY)

    def test_only_exact_current_administrator_tests_are_authorized(self):
        request_id = str(uuid4())
        request = {'operation': 'resolve', 'binding': self.binding, 'handle': self.handle,
            'reason': 'web.search.test', 'request': request_id, 'member': self.subject}
        seen = []
        def authorized(binding, handle, member, request):
            seen.append((binding, handle, member, request))
            return binding == self.binding and handle == self.handle and member == self.subject and request == request_id
        self.authority.key_test = authorized
        answer = self.authority.handle(request, CUSTODY)
        self.assertEqual((answer['member'], answer['request']), (self.subject, request_id))
        for change in ({'member': str(uuid4())}, {'handle': str(uuid4())}, {'request': 'invalid'}):
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                self.authority.handle({**request, **change}, CUSTODY)
        with self.assertRaises(ProviderDenied):
            self.authority.handle(request, CUSTODY + 1)
        self.assertTrue(seen)
