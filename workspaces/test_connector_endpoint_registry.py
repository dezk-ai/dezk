"""ADR 0075: the connector-endpoint registry answers the tenant's current
registration of a remote MCP server, and the per-call resolution follows it."""
from datetime import timedelta
import os
from unittest import TestCase
from uuid import uuid4

from django.test import TestCase as DjangoTestCase
from django.utils import timezone

from .connector_endpoint_registry import (ConnectorEndpointRegistry, EndpointInvalid,
                                          django_current_connector_endpoint, django_egress_requests,
                                          egress_answer_checked, egress_list_checked, endpoint_checked,
                                          endpoint_options, normalized_addresses, normalized_origin,
                                          registry_client, resolve_endpoint)
from .firecracker import ProviderDenied
from tenancy.membership_test_fixtures import cutover_roles

LAUNCH = {'api_base': 'https://mcp.launcher.test', 'ca': '/etc/ssl/certs/ca-certificates.crt', 'timeout': 15,
          'addresses': ['10.1.1.1']}


def answer(tenant, origin='https://mcp.example.test', revision=1, addresses=(), ca='system',
           allow_private=False, enabled=True, operations=None, audience='everyone'):
    return {'tenant': tenant, 'provider': 'docs', 'label': 'docs', 'kind': 'mcp', 'revision': revision,
            'origin': origin, 'path': '', 'ca': ca, 'addresses': list(addresses), 'allow_private': allow_private,
            'operations': list(operations or []), 'effects': {}, 'tools': [],
            'protocol_revision': '',
            'audience': audience, 'credential_mode': 'none', 'enabled': enabled}


class EndpointValidationTests(TestCase):
    def test_an_origin_is_one_https_host_and_optional_port(self):
        self.assertEqual(normalized_origin(' https://git.example.test '), 'https://git.example.test')
        self.assertEqual(normalized_origin('https://git.example.test/'), 'https://git.example.test')
        self.assertEqual(normalized_origin('https://git.example.test:8443'), 'https://git.example.test:8443')
        self.assertEqual(normalized_origin('https://GIT.example.test:443'), 'https://git.example.test')
        for bad in ('', 'git.example.test', 'http://git.example.test', 'https://user@git.example.test',
                    'https://user:pw@git.example.test', 'https://git.example.test/api', 'https://git.example.test?x=1',
                    'https://git.example.test#f', 'https://10.0.0.5', 'https://[::1]:443', 'https://', 'https://-bad.test',
                    'https://a..b', 'https://' + 'a' * 64 + '.test', 'https://' + 'a.' * 130 + 'test', None, 7):
            with self.subTest(bad=bad), self.assertRaises(EndpointInvalid):
                normalized_origin(bad)


    def test_path_variants_never_match_a_wider_path(self):
        """ADR 0120 test 20, pinned: an origin is the scheme, host and port
        only, so any path variant is refused and the host is lowercased."""
        for probe in ('https://h//', 'https://h/%2e', 'https://h/%2E%2E', 'https://h/..', 'https://h/.',
                      'https://h/./', 'https://h/%2F', 'https://h/%00', 'https://h\\x', 'https://h/x/../'):
            with self.subTest(probe=probe), self.assertRaises(EndpointInvalid):
                normalized_origin(probe)
        self.assertEqual(normalized_origin('https://H.Example.TEST/'), 'https://h.example.test')

    def test_pinned_addresses_are_global_or_private_unicast_literals(self):
        self.assertEqual(normalized_addresses('10.0.0.5, 10.0.0.6 203.0.113.9\n10.0.0.5'),
                         ['10.0.0.5', '10.0.0.6', '203.0.113.9'])
        self.assertEqual(normalized_addresses(['2001:db8::1', ' ']), ['2001:db8::1'])
        self.assertEqual(normalized_addresses(''), [])
        for bad in ('127.0.0.1', '169.254.169.254', '224.0.0.1', '0.0.0.0', '::1', 'fe80::1', '240.0.0.1',
                    'git.example.test', '10.0.0.5/32', ['10.0.0.5', 5], 7):
            with self.subTest(bad=bad), self.assertRaises(EndpointInvalid):
                normalized_addresses(bad)
        with self.assertRaises(EndpointInvalid):
            normalized_addresses(','.join(f'10.0.0.{i}' for i in range(1, 18)))

    def test_the_launcher_offers_its_pinned_bundle_and_private_origins_only_when_it_has_them(self):
        self.assertEqual(endpoint_options({}), {'ca_choices': {'system': '/etc/ssl/certs/ca-certificates.crt'},
                                                'private_allowed': False})
        self.assertEqual(endpoint_options({'CONNECTOR_CA': '/etc/ssl/certs/ca-certificates.crt'})['ca_choices'],
                         {'system': '/etc/ssl/certs/ca-certificates.crt'})
        options = endpoint_options({'CONNECTOR_CA': '/run/pki/company.pem', 'CONNECTOR_ALLOW_PRIVATE': '1'})
        self.assertEqual(options, {'ca_choices': {'system': '/etc/ssl/certs/ca-certificates.crt',
                                                  'launcher': '/run/pki/company.pem'}, 'private_allowed': True})


class ConnectorEndpointRegistryTests(TestCase):
    def setUp(self):
        self.tenant = str(uuid4())
        self.answers = {}
        self.core = ConnectorEndpointRegistry(lambda tenant, provider: self.answers.get((tenant, provider)),
                                              allowed_uids=[100, 0])

    def request(self, **overrides):
        return {'action': 'current', 'tenant': self.tenant, 'provider': 'docs', **overrides}

    def test_current_answers_this_tenants_registration_or_none(self):
        self.assertIsNone(self.core.handle(self.request(), 100))
        self.answers[(self.tenant, 'docs')] = answer(self.tenant, revision=3, addresses=['10.0.0.5'])
        self.assertEqual(self.core.handle(self.request(), 0), answer(self.tenant, revision=3, addresses=['10.0.0.5']))
        self.answers[(self.tenant, 'docs')] = answer(self.tenant, revision=4, enabled=False)
        self.assertFalse(self.core.handle(self.request(), 100)['enabled'])

    def test_wrong_caller_shape_tenant_provider_or_answer_fail_closed(self):
        with self.assertRaises(ProviderDenied):
            self.core.handle(self.request(), 101)
        for bad in (self.request(action='list'), {'action': 'current', 'tenant': self.tenant},
                    self.request(tenant='not-a-uuid'), self.request(provider='Example'),
                    self.request(x=1), 'current'):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                self.core.handle(bad, 100)
        other = str(uuid4())
        for bad in (answer(other), {**answer(self.tenant), 'provider': 'example'},
                    {**answer(self.tenant), 'revision': 0}, {**answer(self.tenant), 'revision': '1'},
                    answer(self.tenant, origin='http://mcp.example.test'),
                    answer(self.tenant, origin='https://mcp.example.test/'),  # not normalized
                    answer(self.tenant, addresses=['127.0.0.1']), answer(self.tenant, addresses='10.0.0.5'),
                    answer(self.tenant, ca='/etc/ssl/certs/ca-certificates.crt'),
                    {**answer(self.tenant), 'allow_private': 1}, {**answer(self.tenant), 'enabled': 'yes'},
                    {**answer(self.tenant), 'label': 'corp'}, {**answer(self.tenant), 'kind': 'jira'},
                    {**answer(self.tenant), 'kind': 'gitlab'}, answer(self.tenant, operations=['Not A Tool']),
                    answer(self.tenant, operations=['search', 'search']),
                    answer(self.tenant, audience=[]), answer(self.tenant, audience='nobody'),
                    answer(self.tenant, audience=['team']), answer(self.tenant, audience=[str(uuid4())] * 2),
                    {'tenant': self.tenant, 'origin': 'https://mcp.example.test'}, 'nope'):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                endpoint_checked(bad, self.tenant, 'docs')
        for bad in ([], [1.5], [-1], ['100']):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                ConnectorEndpointRegistry(lambda t, p: None, allowed_uids=bad)


class EgressRegistryTests(TestCase):
    """ADR 0120: the registry's one workflow write and its read-back, closed on both sides."""

    def setUp(self):
        self.tenant, self.subject, self.bot, self.run = (str(uuid4()) for _ in range(4))
        self.proposals = []
        self.answer = {'id': str(uuid4()), 'state': 'pending', 'destination': 'example.org'}
        self.listing = [{**self.answer, 'note': ''}]

        def propose(tenant, subject, *, bot, run, destination, reason):
            self.proposals.append((tenant, subject, bot, run, destination, reason))
            return self.answer

        self.core = ConnectorEndpointRegistry(lambda tenant, provider: None, allowed_uids=[100, 0],
                                              egress_propose=propose, egress_list=lambda tenant, subject: self.listing)

    def request(self, **overrides):
        return {'action': 'egress_propose', 'tenant': self.tenant, 'subject': self.subject, 'bot': self.bot,
                'run': self.run, 'destination': 'example.org', 'reason': 'docs', **overrides}

    def test_propose_passes_the_identities_through_and_answers_the_checked_request(self):
        self.assertEqual(self.core.handle(self.request(), 100), self.answer)
        self.assertEqual(self.proposals, [(self.tenant, self.subject, self.bot, self.run, 'example.org', 'docs')])
        self.answer = {'refused': 'wildcard'}
        self.assertEqual(self.core.handle(self.request(destination='*.example.org'), 0), {'refused': 'wildcard'})
        self.assertEqual(self.core.handle({'action': 'egress_list', 'tenant': self.tenant, 'subject': self.subject}, 100),
                         self.listing)
        # Without a lookup the write is refused as unavailable and the list is empty.
        bare = ConnectorEndpointRegistry(lambda tenant, provider: None, allowed_uids=[100])
        self.assertEqual(bare.handle(self.request(), 100), {'refused': 'unavailable'})
        self.assertEqual(bare.handle({'action': 'egress_list', 'tenant': self.tenant, 'subject': self.subject}, 100), [])
        # ADR 0280: a new version reaches a following share in parts under the request line; the last
        # part applies it once its digest matches. Nothing travels for a file that no share follows.
        import hashlib
        from unittest.mock import patch
        from .connector_endpoint_registry import SHARE_PART_BYTES, RegistryClient
        followed, applied, sent = {'out/plan.md'}, [], []
        shares = ConnectorEndpointRegistry(lambda tenant, provider: None, allowed_uids=[100], shares=(
            lambda tenant, subject, conversation, path: path in followed,
            lambda *args: applied.append(args) or {'updated': 1, 'kept': 0}))
        conversation, body = str(uuid4()), os.urandom(2 * SHARE_PART_BYTES + 5)
        client = RegistryClient('/run/registry.sock', 100)
        with patch('workspaces.connector_endpoint_registry.rpc',
                   lambda path, request, **kw: sent.append(request['action']) or shares.handle(request, 100)):
            self.assertEqual(client.share_update(self.tenant, self.subject, conversation, 'out/plan.md', 'plan.md', body),
                             {'updated': 1, 'kept': 0})
            self.assertEqual(client.share_update(self.tenant, self.subject, conversation, 'out/other.md', 'o.md', body),
                             {'updated': 0, 'kept': 0})
        self.assertEqual(sent, ['share_follows', 'share_part', 'share_part', 'share_part', 'share_follows'])
        self.assertEqual(applied, [(self.tenant, self.subject, conversation, 'out/plan.md', 'plan.md', body)])
        part = {'action': 'share_part', 'tenant': self.tenant, 'subject': self.subject, 'conversation': conversation,
                'path': 'out/plan.md', 'name': 'plan.md', 'size': 4, 'sha256': hashlib.sha256(b'abcd').hexdigest(),
                'part': 0, 'parts': 1, 'data': 'YWJjZA=='}
        for bad in ({**part, 'part': 1}, {**part, 'parts': 2}, {**part, 'sha256': '0' * 64}, {**part, 'size': 10 * 2**20 + 1},
                    {**part, 'data': '!!'}, {key: value for key, value in part.items() if key != 'name'}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                shares.handle(bad, 100)
        self.assertEqual(len(applied), 1)
        self.assertEqual(shares.handle(part, 100), {'updated': 1, 'kept': 0})
        self.assertEqual(bare.handle(part, 100), {'updated': 0, 'kept': 0})
        self.assertEqual(bare.handle({key: part[key] for key in ('action', 'tenant', 'subject', 'conversation', 'path')}
                                     | {'action': 'share_follows'}, 100), {'follows': False})

    def test_wrong_caller_shape_text_or_answer_fail_closed(self):
        with self.assertRaises(ProviderDenied):
            self.core.handle(self.request(), 101)
        with self.assertRaises(ProviderDenied):
            self.core.handle({'action': 'egress_list', 'tenant': self.tenant, 'subject': self.subject}, 101)
        for bad in (self.request(tenant='not-a-uuid'), self.request(subject=self.subject.upper()),
                    self.request(bot='bot'), self.request(run=7), self.request(team=str(uuid4())),
                    {key: value for key, value in self.request().items() if key != 'reason'},
                    self.request(destination='x' * 301), self.request(reason='r' * 513),
                    self.request(destination='example\x00.org'), self.request(reason='line\nbreak'),
                    self.request(destination=''), self.request(reason=' '), self.request(destination=['example.org']),
                    {'action': 'egress_list', 'tenant': self.tenant},
                    {'action': 'egress_list', 'tenant': self.tenant, 'subject': self.subject, 'bot': self.bot}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                self.core.handle(bad, 100)
        self.assertEqual(self.proposals, [])
        for bad in ({'id': 'x', 'state': 'pending', 'destination': 'example.org'},
                    {**self.answer, 'state': 'approved'}, {**self.answer, 'tenant': self.tenant},
                    {'refused': 'self-approval'}, {'refused': ''}, {'refused': 7}, [], None, 'pending',
                    {**self.answer, 'destination': 'd' * 301}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                egress_answer_checked(bad)
        self.assertEqual(egress_answer_checked({'refused': 'invalid-arguments'}), {'refused': 'invalid-arguments'})
        row = {'id': str(uuid4()), 'state': 'rejected', 'destination': 'example.org', 'note': 'No.'}
        self.assertEqual(egress_list_checked([row]), [row])
        for bad in ({}, [{**row, 'state': 'pending', 'reason': 'docs'}], [{**row, 'state': 'open'}],
                    [{**row, 'note': 'n' * 201}], [{**row, 'note': 'tab\t'}], [{**row, 'id': 'x'}], [row, row],
                    [{**row, 'id': str(uuid4())} for _ in range(33)]):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                egress_list_checked(bad)
        for bad in ({'egress_propose': 'propose'}, {'egress_list': 7}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                ConnectorEndpointRegistry(lambda t, p: None, allowed_uids=[100], **bad)


class EndpointResolutionTests(TestCase):
    """The per-call choice: the registration over the launcher's environment, or a refusal."""
    choices = {'system': '/etc/ssl/certs/ca-certificates.crt', 'launcher': '/run/pki/company.pem'}

    def test_no_registration_means_the_launcher_or_nothing(self):
        self.assertEqual(resolve_endpoint(LAUNCH, None, ca_choices=self.choices, private_allowed=False),
                         {'source': 'launch', 'transport': LAUNCH, 'revision': None})
        self.assertEqual(resolve_endpoint(None, None, ca_choices=self.choices, private_allowed=False),
                         {'source': 'none', 'transport': None, 'revision': None})


class DjangoConnectorEndpointLookupTests(DjangoTestCase):
    def test_the_control_plane_answers_the_newest_revision_or_none(self):
        from tenancy.connector_endpoints import register_connector
        from tenancy.models import Membership, Organization, User
        company = Organization.objects.create(name='Fixture Company', slug='fixture')
        admin = cutover_roles(Membership.objects.create(user=User.objects.create_user(username='sec', password='synthetic-test-password'),
                                          organization=company, role=Membership.Role.SECURITY_ADMIN))
        current = django_current_connector_endpoint()
        tenant = str(company.pk)
        self.assertIsNone(current(tenant, 'docs'))
        self.assertIsNone(current(str(uuid4()), 'docs'))
        register_connector(admin, label='docs', origin='https://mcp.example.test', addresses='93.184.216.34',
                           credential_mode='none')
        self.assertEqual(current(tenant, 'docs'), answer(tenant, addresses=['93.184.216.34']))
        register_connector(admin, label='docs', origin='https://mcp.example.test', enabled=False, credential_mode='none')
        self.assertEqual(current(tenant, 'docs'), answer(tenant, revision=2, enabled=False))
        # Exactly what the registry admits: the answer passes its own check.
        self.assertEqual(endpoint_checked(current(tenant, 'docs'), tenant, 'docs'), current(tenant, 'docs'))
        client = registry_client('/nonexistent/registry.sock', 100)
        with self.assertRaises(ProviderDenied):
            client(tenant, 'docs')
        with self.assertRaises(ProviderDenied):
            client('nope', 'docs')


class DjangoEgressRequestLookupTests(DjangoTestCase):
    def test_the_control_plane_records_the_request_for_an_active_member_only(self):
        from tenancy.hostname_policy import create_hostname_policy
        from tenancy.models import EgressAccessRequest, Membership, Organization, PolicyTeamMembership, Team, User
        company = Organization.objects.create(name='Fixture Company', slug='fixture')
        admin = Membership.objects.create(user=User.objects.create_user(username='net', password='synthetic-test-password'),
                                          organization=company, role=Membership.Role.NETWORK_ADMIN)
        member = Membership.objects.create(user=User.objects.create_user(username='bot-owner', password='synthetic-test-password'),
                                           organization=company)
        team = Team.objects.create(organization=company, name='Engineering', revision=1)
        PolicyTeamMembership.objects.create(team=team, subject=member, revision=1,
                                            starts_at=timezone.now() - timedelta(days=1))
        create_hostname_policy(admin, mode='defaults-plus-team', company_defaults=['docs.example.com'],
                               company_restrictions=[], company_locks=[], team_grants={})
        propose, listing = django_egress_requests()
        tenant, subject, bot, run = str(company.pk), str(member.pk), str(uuid4()), str(uuid4())
        self.assertEqual(listing(tenant, subject), [])
        answer = propose(tenant, subject, bot=bot, run=run, destination='Example.org', reason='docs')
        self.assertEqual((answer['state'], answer['destination']), ('pending', 'example.org'))
        row = EgressAccessRequest.objects.get(pk=answer['id'])
        self.assertEqual((str(row.organization_id), str(row.subject_id), str(row.bot), str(row.run), str(row.team_id)),
                         (tenant, subject, bot, run, str(team.pk)))
        self.assertEqual(listing(tenant, subject), [{**answer, 'note': ''}])
        # Exactly what the registry admits: the answers pass their own checks.
        self.assertEqual(egress_answer_checked(answer), answer)
        self.assertEqual(egress_list_checked(listing(tenant, subject)), listing(tenant, subject))
        # The service's closed refusals and its caller errors are answers, never exceptions.
        self.assertEqual(propose(tenant, subject, bot=bot, run=run, destination='*.example.org', reason='docs'),
                         {'refused': 'wildcard'})
        self.assertEqual(propose(tenant, subject, bot='not-a-uuid', run=run, destination='other.org', reason='docs'),
                         {'refused': 'invalid-arguments'})
        self.assertEqual(EgressAccessRequest.objects.count(), 1)
        # A foreign tenant, an unknown member, and an inactive member appear not to exist.
        for foreign_tenant, foreign_subject in ((str(uuid4()), subject), (tenant, str(uuid4())),
                                                (tenant, str(admin.pk))):
            with self.subTest(tenant=foreign_tenant, subject=foreign_subject):
                self.assertEqual(listing(foreign_tenant, foreign_subject), [])
        member.status = Membership.Status.SUSPENDED
        member.save()
        self.assertEqual(propose(tenant, subject, bot=bot, run=run, destination='other.org', reason='docs'),
                         {'refused': 'unavailable'})
        self.assertEqual(listing(tenant, subject), [])
        self.assertEqual(EgressAccessRequest.objects.count(), 1)
