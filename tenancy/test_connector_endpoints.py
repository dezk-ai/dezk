"""ADR 0075: the Company drawer's Connectors tab registers the tenant's connector
endpoints as entries of the ADR 0077 catalog, each a remote MCP server."""
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from .connector_endpoints import current_connector, register_connector
from .models import Connector, Membership, Organization, User
from testing.membership_test_fixtures import cutover_roles

SYSTEM_CA = '/etc/ssl/certs/ca-certificates.crt'


def register_docs(member, **fields):
    """The catalog registration of the `docs` MCP server, as the drawer posts it."""
    return register_connector(member, **{'label': 'docs', 'kind': 'mcp', 'credential_mode': 'none', **fields})


class ConnectorEndpointTests(TestCase):
    def setUp(self):
        self.admin_user = User.objects.create_user(username='sec', password='synthetic-test-password', first_name='Sam', last_name='Admin')
        self.network_user = User.objects.create_user(username='net', password='synthetic-test-password')
        self.member_user = User.objects.create_user(username='mem', password='synthetic-test-password')
        self.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        self.other = Organization.objects.create(name='Other Company', slug='other')
        self.admin = cutover_roles(Membership.objects.create(user=self.admin_user, organization=self.company, role=Membership.Role.SECURITY_ADMIN))
        self.network = Membership.objects.create(user=self.network_user, organization=self.company, role=Membership.Role.NETWORK_ADMIN)
        self.plain = Membership.objects.create(user=self.member_user, organization=self.company)

    def register(self, **form):
        response = self.client.post(reverse('connector-endpoint-update'),
                                    {'label': 'docs', 'kind': 'mcp', 'path': '/mcp', 'credential_mode': 'none',
                                     'enabled': 'on', **form})
        # ADR 0084 step 4b: after the redirect the page reads its notice from the bootstrap.
        return self.client.get(reverse('api-bootstrap')) if response.status_code == 302 else response

    def test_a_registration_is_an_immutable_revision_by_a_security_administrator(self):
        first = register_docs(self.admin, origin='https://mcp.example.test/', addresses='93.184.216.34, 93.184.216.35')
        second = register_docs(self.admin, origin='https://mcp.example.test:8443', enabled=False)
        self.assertEqual((first.revision, first.label, first.kind, first.origin, first.addresses, first.ca, first.allow_private,
                          first.enabled, first.created_by, first.audience, first.credential_mode, first.operations),
                         (1, 'docs', 'mcp', 'https://mcp.example.test', ['93.184.216.34', '93.184.216.35'], 'system', False,
                          True, self.admin, 'everyone', 'none', []))
        self.assertEqual((second.revision, second.origin, second.addresses, second.enabled),
                         (2, 'https://mcp.example.test:8443', [], False))
        self.assertEqual(current_connector(self.company, 'docs'), second)
        self.assertIsNone(current_connector(self.other, 'docs'))
        self.assertEqual(Connector.objects.count(), 2)
        for member in (self.network, self.plain, None):
            with self.subTest(member=member), self.assertRaises(ValidationError):
                register_docs(member, origin='https://mcp.example.test')
        Membership.objects.filter(pk=self.admin.pk).update(status=Membership.Status.SUSPENDED)
        with self.assertRaises(ValidationError):
            register_docs(Membership.objects.get(pk=self.admin.pk), origin='https://mcp.example.test')
        self.assertEqual(Connector.objects.count(), 2)

    def test_validation_names_the_rule_and_stores_nothing(self):
        cases = (
            ({'kind': 'jira', 'origin': 'https://mcp.example.test'}, 'Choose one of the listed connector types'),
            ({'kind': 'gitlab', 'label': 'gitlab', 'origin': 'https://git.example.test'}, 'Choose one of the listed connector types'),
            ({'origin': 'http://mcp.example.test'}, 'must use https'),
            ({'origin': 'https://mcp.example.test/api/v4'}, 'no path, query or fragment'),
            ({'origin': 'https://sam@mcp.example.test'}, 'user name or password'),
            ({'origin': 'https://10.0.0.5'}, 'not an IP address'),
            ({'origin': ''}, 'Enter the connector origin'),
            ({'origin': 'https://mcp.example.test', 'addresses': '93.184.216.34, docs'}, 'is not an IP address'),
            ({'origin': 'https://mcp.example.test', 'addresses': '127.0.0.1'}, 'cannot be pinned'),
            ({'origin': 'https://mcp.example.test', 'addresses': '169.254.169.254'}, 'cannot be pinned'),
            ({'origin': 'https://mcp.example.test', 'ca': SYSTEM_CA}, 'listed trust stores'),
            ({'origin': 'https://mcp.example.test', 'ca': 'launcher'}, 'company certificate isn'),
            ({'origin': 'https://mcp.example.test', 'allow_private': True}, 'does not reach servers at private addresses'),
        )
        for form, message in cases:
            with self.subTest(form=form), self.assertRaises(ValidationError) as caught:
                register_docs(self.admin, **form)
            self.assertIn(message, '; '.join(caught.exception.messages))
        # Where the operator allows private addresses, the pin rule applies.
        with override_settings(CONNECTOR_PRIVATE_ALLOWED=True), self.assertRaises(ValidationError) as caught:
            register_docs(self.admin, origin='https://mcp.example.test', allow_private=True)
        self.assertIn('needs its addresses pinned', '; '.join(caught.exception.messages))
        self.assertFalse(Connector.objects.exists())


    def test_a_refused_form_reports_the_reason_and_stores_nothing(self):
        self.client.force_login(self.admin_user)
        response = self.register(origin='http://mcp.example.test')
        self.assertContains(response, 'The origin must use https.')
        response = self.register(origin='https://mcp.example.test', addresses='127.0.0.1')
        self.assertContains(response, 'cannot be pinned')
        response = self.register(origin='https://mcp.example.test', ca='launcher')
        self.assertContains(response, 'company certificate isn')
        response = self.register(label='Docs Server', origin='https://mcp.example.test')
        self.assertContains(response, 'A label is up to 32 lowercase letters')
        response = self.register(origin='https://mcp.example.test', audience='teams')
        self.assertContains(response, 'Choose everyone or at least one team.')
        self.assertFalse(Connector.objects.exists())

    def test_only_security_administrators_see_or_post_the_connectors_section(self):
        register_docs(self.admin, origin='https://mcp.example.test')
        form = {'label': 'docs', 'kind': 'mcp', 'origin': 'https://mcp.example.test', 'enabled': 'on'}
        self.client.force_login(self.network_user)
        bootstrap = self.client.get(reverse('api-bootstrap')).json()
        self.assertNotIn('connectors', bootstrap['shell']['company_tabs'])
        self.assertNotIn('connector_catalog', bootstrap['snapshots'])
        self.assertEqual(self.client.post(reverse('connector-endpoint-update'), form).status_code, 404)
        self.client.force_login(self.member_user)
        self.assertEqual(self.client.post(reverse('connector-endpoint-update'), form).status_code, 404)
        self.assertEqual(self.client.post(reverse('connector-enable', args=['docs']), {'enabled': 'on'}).status_code, 404)
        self.assertEqual(Connector.objects.count(), 1)


class RegulatedProfileAttestationTests(TestCase):
    """ADR 0157: under the regulated profile an MCP connector is served only with a read-only attestation."""
    setUp = ConnectorEndpointTests.setUp

    def test_an_unattested_connector_is_served_disabled_until_its_revision_is_attested(self):
        from unittest import mock
        from .connector_endpoints import registration_answer
        from .models import RegulatedProfileRevision
        from .company_control_guards import attest_read_only
        record = register_docs(self.admin, origin='https://mcp.example.test')
        self.assertTrue(registration_answer(record)['enabled'])
        RegulatedProfileRevision.objects.create(organization=self.company, revision=100, state='on',
                                                reason='Examiner', created_by=self.admin)
        self.assertFalse(registration_answer(record)['enabled'])
        for member in (self.network, self.plain):
            with self.subTest(member=member), self.assertRaisesMessage(ValidationError, 'security administrator'):
                attest_read_only(member, label='docs', revision=record.revision)
        with self.assertRaisesMessage(ValidationError, 'Reload'):
            attest_read_only(self.admin, label='docs', revision=record.revision + 1)
        with mock.patch('tenancy.audit_sink.reserve_then_record') as audit:
            attest_read_only(self.admin, label='docs', revision=record.revision)
        # The record that this tree makes of the outcome fields (audit_sink.composed).
        from .audit_sink import composed, records
        self.assertEqual(audit.call_args.args[0], composed('connector.read-only', {
            'tenant': str(self.company.pk), 'member': str(self.admin.pk), 'label': 'docs', 'revision': record.revision},
            records()))
        self.assertTrue(registration_answer(record)['enabled'])
        # A new revision (for example more tools) needs its own attestation.
        changed = register_docs(self.admin, origin='https://mcp.example.test:8443')
        self.assertFalse(registration_answer(changed)['enabled'])
        # Another company's identical label is unaffected.
        other_admin = cutover_roles(Membership.objects.create(user=User.objects.create_user(username='other-sec'),
                                                organization=self.other, role=Membership.Role.SECURITY_ADMIN))
        self.assertTrue(registration_answer(register_docs(other_admin, origin='https://mcp.example.test'))['enabled'])
