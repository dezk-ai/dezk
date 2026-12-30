"""Delegated grants in the control plane under ADR 0035; custody is patched.

docs/editions.md: the provider connection cases are commercial; the commercial suite keeps them.
"""
from unittest import skipUnless
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from workspaces.firecracker import ProviderDenied
from workspaces.models import Workspace
from .models import ConnectorGrant, Membership, Organization, User
from testing.edition_test_support import open_edition


@override_settings(MCP_TOKEN_CUSTODY_SOCKET='/private/custody.sock')
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class ConnectorGrantTests(TestCase):
    def extension_answer_checks(self, answers, fallback):
        """The answers of the hooks of an extension; the open edition registers none, so it gives the fallback. An
        extension's suite gives its own checks."""
        self.assertEqual(answers(), fallback)

    # The answers of the provider connections of an extension without its hooks (provider_answers); none in the open
    # edition.
    PROVIDER_FALLBACK = ()

    def provider_answers(self):
        """The answers of the provider connections of an extension, in the order of :data:`PROVIDER_FALLBACK`; the open
        edition has none. An extension's suite gives its own."""
        return ()

    def provider_refusals(self):
        """The refusals of the provider connections of an extension without its hooks; the open edition has none."""

    def custody_checks(self):
        """Note: the open edition's MCP keys go only to its own store. An extension's suite checks its
        own custody."""
        from .connector_grants import mcp_token_socket
        self.assertEqual(mcp_token_socket(), '/private/custody.sock')

    def provider_settings(self):
        """Note: the settings of the provider connections of an extension for the answer checks; the
        open edition has none."""
        from contextlib import nullcontext
        return nullcontext()

    def setUp(self):
        self.user = User.objects.create_user(username='alice', password='synthetic-test-password')
        self.other = User.objects.create_user(username='bob', password='synthetic-test-password')
        self.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        self.member = Membership.objects.create(user=self.user, organization=self.company)
        self.foreign = Membership.objects.create(user=self.other, organization=self.company)
        Workspace.objects.create(subject=self.member, observed_state=Workspace.State.AWAKE)
        self.client.force_login(self.user)
        self.refresh = b'1//refresh-secret-bytes'


    @patch('tenancy.connector_grants.rpc')
    def test_slow_reconnect_cannot_replace_a_newer_completed_reconnect(self, rpc):
        from tenancy.connector_grants import store_grant
        second = None
        def custody_response(socket, request):
            nonlocal second
            if request['action'] == 'create' and request['binding']['grant_version'] == 1:
                second = store_grant(self.member, b'newer', ['mcp'], 'alice@example.test', provider='research')
            return {}
        rpc.side_effect = custody_response
        with self.assertRaisesRegex(ProviderDenied, 'newer'):
            store_grant(self.member, b'older', ['mcp'], 'alice@example.test', provider='research')
        self.assertEqual(ConnectorGrant.objects.get(status='active').pk, second.pk)
        self.assertEqual(ConnectorGrant.objects.get(grant_version=1).status, 'revoked')

    @patch('tenancy.connector_grants.rpc')
    def test_departure_during_custody_create_prevents_publication(self, rpc):
        from django.db.models import QuerySet
        from tenancy.connector_grants import store_grant
        locks = []
        original_select_for_update = QuerySet.select_for_update

        def record_lock(queryset, *args, **kwargs):
            locks.append(queryset.model._meta.model_name)
            return original_select_for_update(queryset, *args, **kwargs)

        def custody_response(socket, request):
            if request['action'] == 'create':
                Membership.objects.filter(pk=self.member.pk).update(status=Membership.Status.SUSPENDED)
            return {}
        rpc.side_effect = custody_response
        with patch.object(QuerySet, 'select_for_update', record_lock):
            with self.assertRaisesRegex(ProviderDenied, 'not active'):
                store_grant(self.member, b'token', ['mcp'], 'alice@example.test', provider='research')
        self.assertEqual(locks, ['organization', 'membership', 'organization', 'membership'])
        self.assertFalse(ConnectorGrant.objects.filter(status='active').exists())

    @patch('tenancy.connector_grants.rpc')
    def test_an_mcp_grant_is_retired_in_custody_without_a_provider_service(self, rpc):
        grant = ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider='research',
                                              scopes=['mcp'])
        # docs/editions.md: open connections have no offer/withhold route; only an extension adds it.
        from control_plane import urls, web_extensions
        from django.urls import Resolver404, URLResolver
        from django.urls.resolvers import RegexPattern
        open_count = len(urls.urlpatterns) - len(web_extensions.urlpatterns())
        self.assertRaises(Resolver404, URLResolver(RegexPattern(r'^/'), urls.urlpatterns[:open_count]).resolve,
                          f'/connectors/{grant.pk}/offer')
        if open_edition():
            self.assertEqual(self.client.post(f'/connectors/{grant.pk}/offer', {'action': 'withhold'}).status_code, 404)
            grant.refresh_from_db()
            self.assertTrue(grant.offered)
        rpc.return_value = None
        self.client.post(reverse('connector-grant-revoke', args=[grant.pk]))
        grant.refresh_from_db()
        self.assertEqual((grant.status, grant.provider_revocation), ('revoked', ''))
        self.assertEqual([(c.args[0], c.args[1]['action']) for c in rpc.call_args_list],
                         [('/private/custody.sock', 'retire')])
        self.custody_checks()
        history = self.client.get(reverse('api-bootstrap')).json()['snapshots']['connections']['history']
        self.assertEqual([row['hint'] for row in history], [''])
        # docs/editions.md: the provider connections and the MCP sign-in parts come from the hooks registry. The
        # open edition, like a registry with no hooks, answers as a company that has no such connection.
        from workspaces import extensions
        from . import views
        from .connector_endpoints import _no_sign_in

        def answers():
            return (extensions.contribute('security.reading', member=self.member),
                    extensions.contribute('security.history', organization=self.company),
                    extensions.around('connector.settings', _no_sign_in)(sign_in), *self.provider_answers())

        def refusals():
            self.provider_refusals()
            self.assertIs(extensions.around('grant.revoking', views._revoke_here), views._revoke_here)
        # The MCP sign-in settings of a connector revision (ADR 0264); the open edition refuses every one.
        idp = 'https://idp.example.test'
        sign_in = {'issuer': idp, 'resource': 'https://mcp.example.test', 'authorization_endpoint': f'{idp}/authorize',
                   'token_endpoint': f'{idp}/token', 'revocation_endpoint': None, 'registration_endpoint': None,
                   'metadata_document': False, 'auth_methods': ['none'], 'scopes': ['read'], 'digest': '0' * 64,
                   'approved': ['read'], 'client': 'preregistered', 'changed': False}
        fallback = ({}, {}, False, *self.PROVIDER_FALLBACK)
        with self.provider_settings(), patch.object(type(self.member), 'has_capability', return_value=True):
            self.extension_answer_checks(answers, fallback)
            # Without the hooks of an extension each answer is the fallback, and each action refuses.
            registry = extensions.registry
            with patch.object(extensions, 'registry', side_effect=lambda kind, environment=None: (
                    extensions.Registry('hooks', ()) if kind == 'hooks' else registry(kind, environment))):
                self.assertEqual(answers(), fallback)
                refusals()
