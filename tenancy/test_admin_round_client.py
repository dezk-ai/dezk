"""ADR 0155: the control plane's side of an administrative model round."""
import time
from unittest import mock, skipUnless
from uuid import uuid4

from django.db import transaction
from django.test import TestCase, override_settings

from workspaces.denials import diagnostic
from testing.edition_test_support import open_edition
from workspaces.firecracker import ProviderDenied

from .admin_command_service import MembershipPrincipal
from .admin_commands import AdminCommandError, Failure
from .admin_round_client import ROUND_RESERVE_CAP, ServiceModelRound, issue_grant, new_task, wire_grant
from .models import Membership, ModelSelection, Organization, User
from .role_authoring import replace_roles

NOW = 1_800_000_000
CONTEXT = {'instructions': 'Help.', 'messages': [{'role': 'user', 'content': 'Hi'}], 'tools': []}


@override_settings(ADMIN_ROUND_SOCKET='/run/admin-round.sock', ADMIN_ROUND_UID=6001,
                   PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class AdministrativeRoundClientTests(TestCase):
    # docs/editions.md owner decision of 2026-11-25: the open edition has no list price, so the company's own price of its
    # model reserves each round. An extension's suite reserves at its list price.
    COMPANY_RATES = True

    def save_company_price(self):
        """The company sets its own price of its model, here the Opus 5.5 list price."""
        from .company_prices import save
        save(self.admin, model=self.endpoint.model, expected_revision=None,
             rates={'input': 4_000_000, 'output': 20_000_000, 'cache_read': 200_000, 'cache_write': 5_000_000})

    def grant_wire_checks(self, grant, wire):
        """docs/editions.md: the open edition gives a grant no further field, so its wire has only the
        open grant fields. An extension's suite checks its own fields."""
        from workspaces.admin_model_round import GRANT_FIELDS
        self.assertEqual((grant.further, set(wire)), ({}, GRANT_FIELDS))

    def setUp(self):
        self.company = Organization.objects.create(name='Round Co', slug='round-co')
        user = User.objects.create_user(username='round-admin', email='admin@round.example', password='x')
        self.admin = Membership.objects.create(user=user, organization=self.company)
        with transaction.atomic():
            replace_roles(self.admin, ['billing_admin', 'company_admin'])
        self.admin.refresh_from_db()
        self.principal = MembershipPrincipal(self.admin)

    def select(self):
        """ADR 0200: the company model is a registered Anthropic endpoint with the company's key."""
        from workspaces.anthropic_model import AnthropicProfileV2
        from .test_review_model import anthropic_key, review_endpoint
        if not hasattr(self, 'endpoint'):
            anthropic_key(self.admin)
            self.endpoint = review_endpoint(self.admin, label='Sonnet', model=AnthropicProfileV2().model, tested=None)
        return ModelSelection.objects.create(organization=self.company, revision=1, transport='endpoint',
                                             endpoint=self.endpoint, created_by=self.admin)


    def test_no_selection_or_a_changed_role_refuses_a_grant(self):
        with self.assertRaises(AdminCommandError) as caught:
            issue_grant(self.principal, task=new_task(), round_number=1)
        self.assertIs(caught.exception.code, Failure.UNAVAILABLE)
        self.assertIn('Your company has no model yet', str(caught.exception))
        # ADR 0200: a saved built-in selection is no model.
        for revision, transport in enumerate(('anthropic-direct', 'local', 'default'), start=10):
            ModelSelection.objects.create(organization=self.company, revision=revision, transport=transport,
                                          local_model='qwen' if transport == 'local' else '', created_by=self.admin)
            with self.subTest(transport=transport), self.assertRaises(AdminCommandError) as caught:
                issue_grant(self.principal, task=new_task(), round_number=1)
            self.assertIs(caught.exception.code, Failure.UNAVAILABLE)
        ModelSelection.objects.filter(organization=self.company).delete()
        self.select()
        Membership.objects.filter(pk=self.admin.pk).update(role_revision=99)
        with self.assertRaises(AdminCommandError) as caught:
            issue_grant(self.principal, task=new_task(), round_number=1)
        self.assertIs(caught.exception.code, Failure.NOT_PERMITTED)

    def test_the_round_sends_the_grant_selection_and_key_and_maps_refusals(self):
        self.select()
        grant = issue_grant(self.principal, task=new_task(), round_number=1)
        key = {'handle': str(uuid4()), 'binding': {'class': 'model-provider-key'}}
        with mock.patch('workspaces.model_key_registry.django_current_model_key', return_value=lambda tenant: key), \
                mock.patch('workspaces.service_rpc.rpc', return_value={'text': 'ok'}) as rpc:
            self.assertEqual(ServiceModelRound().round(grant, CONTEXT), {'text': 'ok'})
        path, request = rpc.call_args.args
        self.assertEqual(path, '/run/admin-round.sock')
        self.assertEqual(rpc.call_args.kwargs['expected_uid'], 6001)
        # The endpoint answer carries its own key reference; the request names no other key.
        self.assertEqual((request['grant']['membership'], request['selection']['transport'], request['key']),
                         (str(self.admin.pk), 'endpoint', None))
        self.assertEqual(request['selection']['endpoint']['label'], 'Sonnet')
        self.grant_wire_checks(grant, request['grant'])
        # Review S4: a further field never replaces a field of the grant or its rates.
        from dataclasses import replace
        for name in ('company', 'reserve_micro_usd', 'rates'):
            with self.subTest(name=name), self.assertRaises(AdminCommandError):
                wire_grant(replace(grant, further={name: 'x'}))
        for raised, expected in ((ProviderDenied('x'), Failure.UNAVAILABLE),
                                 (self.denied('budget-exhausted'), Failure.BUDGET)):
            with mock.patch('workspaces.model_key_registry.django_current_model_key',
                            return_value=lambda tenant: key), \
                    mock.patch('workspaces.service_rpc.rpc', side_effect=raised), \
                    self.assertRaises(AdminCommandError) as caught:
                ServiceModelRound().round(grant, CONTEXT)
            self.assertIs(caught.exception.code, expected)

    def test_a_changed_selection_or_no_service_sends_nothing(self):
        record = self.select()
        grant = issue_grant(self.principal, task=new_task(), round_number=1)
        ModelSelection.objects.create(organization=self.company, revision=record.revision + 1,
                                      transport='endpoint', endpoint=self.endpoint, created_by=self.admin)
        with mock.patch('workspaces.service_rpc.rpc') as rpc, self.assertRaises(AdminCommandError):
            ServiceModelRound().round(grant, CONTEXT)
        rpc.assert_not_called()
        with override_settings(ADMIN_ROUND_SOCKET=''), mock.patch('workspaces.service_rpc.rpc') as rpc, \
                self.assertRaises(AdminCommandError):
            ServiceModelRound().round(grant, CONTEXT)
        rpc.assert_not_called()

    def test_the_reserve_follows_the_model_bound_and_price_up_to_the_cap(self):
        from workspaces.admin_model_round import AdministrativeRoundService
        from workspaces.anthropic_model import AnthropicProfileV2
        from .admin_assistant import _context
        from .company_prices import rate_of
        self.select()
        if self.COMPANY_RATES:
            self.save_company_price()
        context = _context([{'role': 'user', 'content': 'Who is here?'}])
        now = int(time.time())
        rates = rate_of(Organization.objects.get(pk=self.company.pk), self.endpoint.model)
        self.assertEqual(rates is None, not self.COMPANY_RATES)

        def estimate(profile):
            _, bound, total = profile.request(context)
            return AdministrativeRoundService._reserve(profile.model, bound, total, now, rates)
        # The company model reserves its own estimate, with a tenth to spare.
        from workspaces.model_endpoint_transport import select_endpoint_profile
        from .model_endpoints import endpoint_answer
        grant = issue_grant(self.principal, task=new_task(), round_number=1, context=context, now=now)
        expected = estimate(select_endpoint_profile(endpoint_answer(self.endpoint)))
        self.assertGreater(expected, 0)
        self.assertEqual((grant.reserve_micro_usd, grant.rates), (expected + expected // 10, rates))
        # The service gets the company price with the grant; a grant at the list price names none.
        self.assertEqual(wire_grant(grant).get('rates', 'absent'), 'absent' if rates is None else rates)
        # A model with a large output bound needed more than the old fixed $2 on every round.
        large = AnthropicProfileV2(model='claude-opus-5-5', max_output_tokens=128_000)
        self.assertGreater(estimate(large), 2_000_000)
        with mock.patch('tenancy.admin_round_client._profile', return_value=large):
            grant = issue_grant(self.principal, task=new_task(), round_number=1, context=context, now=now)
        self.assertGreaterEqual(grant.reserve_micro_usd, estimate(large))
        self.assertLessEqual(grant.reserve_micro_usd, ROUND_RESERVE_CAP)
        huge = AnthropicProfileV2(model='claude-opus-5-5', context_tokens=2_000_000, max_output_tokens=1_500_000)
        with mock.patch('tenancy.admin_round_client._profile', return_value=huge), \
                self.assertRaises(AdminCommandError) as caught:
            issue_grant(self.principal, task=new_task(), round_number=1, context=context, now=now)
        self.assertIs(caught.exception.code, Failure.BUDGET)

    def test_a_timeout_or_socket_failure_is_a_closed_refusal(self):
        self.select()
        grant = issue_grant(self.principal, task=new_task(), round_number=1)
        key = {'handle': str(uuid4()), 'binding': {'class': 'model-provider-key'}}
        for raised in (TimeoutError('slow'), ConnectionResetError('reset'), OSError('gone')):
            with mock.patch('workspaces.model_key_registry.django_current_model_key', return_value=lambda tenant: key), \
                    mock.patch('workspaces.service_rpc.rpc', side_effect=raised), \
                    self.assertRaises(AdminCommandError) as caught:
                ServiceModelRound().round(grant, CONTEXT)
            self.assertIs(caught.exception.code, Failure.UNAVAILABLE)
        for reply in ('text', {'text': 3}, {'tool_calls': [{'id': 1}]}):
            with mock.patch('workspaces.model_key_registry.django_current_model_key', return_value=lambda tenant: key), \
                    mock.patch('workspaces.service_rpc.rpc', return_value=reply), self.assertRaises(AdminCommandError):
                ServiceModelRound().round(grant, CONTEXT)

    @staticmethod
    def denied(code):
        error = ProviderDenied('Host service denied the operation.')
        error.diagnostic = diagnostic(code)
        return error
