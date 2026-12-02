"""Who has access to one resource, and what one member can
use, resolved as the runtime resolves it. Application guards."""
from unittest import mock
from uuid import uuid4

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from .admin_command_service import MembershipPrincipal, execute
from .admin_commands import (
    AdminCommandError, Failure, authorize, checked_call,
)
from .test_admin_commands import FakeAdminPrincipal
from .models import (
    CompanyPlugin, GroupModelPolicy, Organization, PolicyTeamMembership, Team, TenantSkillRevision,
)
from .test_admin_assistant_access import AccessFixture

CATALOG = 'Manage connector and skill catalogs'
MODELS = 'Manage models and provider keys'
PEOPLE = 'Manage ordinary company members'


def inspect(member, kind, target):
    return execute(MembershipPrincipal(member), {'schema': 1, 'operation': 'admin.inspect',
                                                 'arguments': {'kind': kind, 'target': target}})


class AccessReadFixture(AccessFixture):
    def setUp(self):
        super().setUp()
        from .company_plugins import plugin_digest
        from .connector_endpoints import register_connector
        from .model_selection import current_model_selection
        from .test_company_plugins import FILES, TOOL
        from .test_review_model import review_endpoint
        self.sonnet = current_model_selection(self.company).endpoint
        self.haiku = review_endpoint(self.admin, label='Haiku', model='claude-haiku-4-5-20251001')
        self.sales = Team.objects.create(organization=self.company, name='Sales', revision=1)
        self.ops = Team.objects.create(organization=self.company, name='Ops', revision=1)
        self.alice, _ = self.member('alice', ['member'])
        self.bob, _ = self.member('bob', ['member'])
        self.carol, _ = self.member('carol', ['member'])
        self.dave, _ = self.member('dave', ['member'])
        self.join(self.alice, self.sales)
        self.join(self.bob, self.ops)
        self.join(self.carol, self.sales)
        self.join(self.carol, self.ops)
        sonnet, haiku = f'endpoint:{self.sonnet.pk}', f'endpoint:{self.haiku.pk}'
        GroupModelPolicy.objects.create(organization=self.company, team=self.sales, revision=1,
                                        allowed_models=sorted([sonnet, haiku]), created_by=self.admin)
        GroupModelPolicy.objects.create(organization=self.company, team=self.ops, revision=2,
                                        allowed_models=[sonnet], created_by=self.admin)
        self.connector = register_connector(self.admin, label='docs', kind='mcp', origin='https://mcp.example.test',
                                            credential_mode='none', audience=[str(self.sales.pk)], enabled=True)
        self.plugin = CompanyPlugin.objects.create(
            organization=self.company, revision=1, name='lint-report', description='Lint', scan_verdict='safe',
            scanner_version='1', digest=plugin_digest(FILES), files=FILES, tools=[TOOL], hooks=[],
            audience=[str(self.ops.pk)], enabled=True, created_by=self.admin)
        self.skill, = TenantSkillRevision.objects.bulk_create([TenantSkillRevision(
            organization=self.company, name='team-guide', revision=1, description='Guide', identifier='x',
            source='text', trust_level='tenant', scan_verdict='safe', digest='b' * 64, files={'SKILL.md': '# g'},
            source_scope='company', source_id='x', source_digest='c' * 64, created_by=self.admin,
            audience=[str(self.sales.pk), str(self.ops.pk)], state=TenantSkillRevision.State.PUBLISHED)])

    def join(self, member, team):
        PolicyTeamMembership.objects.create(team=team, subject=member, revision=1,
                                            starts_at=timezone.now() - timezone.timedelta(minutes=1))

    def subjects(self, answer):
        return sorted(row['subject'] for row in answer['members'])

    def active(self):
        return [self.admin, self.alice, self.bob, self.carol, self.dave]


class WhoHasAccessTests(AccessReadFixture):
    def test_each_resource_matches_the_runtime_resolution(self):
        from .company_plugins import plugins_for_subject
        from .connector_endpoints import member_mcp_connectors
        from .group_model_policy import effective_group_model

        def runtime_models(member):
            effective = effective_group_model(member)
            return {effective['key'], *effective['choosable']} if effective['available'] else set()
        cases = {
            'connector:docs': lambda m: 'docs' in {row['label'] for row in member_mcp_connectors(m)},
            'plugin:lint-report': lambda m: 'lint-report' in {row.name for row in plugins_for_subject(self.company, m)},
            f'model:{self.haiku.pk}': lambda m: f'endpoint:{self.haiku.pk}' in runtime_models(m),
            f'model:{self.sonnet.pk}': lambda m: f'endpoint:{self.sonnet.pk}' in runtime_models(m),
        }
        for target, uses in cases.items():
            with self.subTest(target=target):
                answer = inspect(self.admin, 'who_has_access', target)
                expected = sorted(str(m.pk) for m in self.active() if uses(m))
                self.assertEqual(self.subjects(answer), expected)
                self.assertEqual(answer['member_count'], len(expected))
        # Group and direct membership: the connector reaches Sales, so Alice and Carol.
        self.assertEqual(self.subjects(inspect(self.admin, 'who_has_access', 'connector:docs')),
                         sorted([str(self.alice.pk), str(self.carol.pk)]))
        # Carol is in Sales and Ops; Ops does not allow Haiku, so Bob and Carol cannot use it.
        # The admin and Dave inherit the company catalog, so they can.
        self.assertEqual(self.subjects(inspect(self.admin, 'who_has_access', f'model:{self.haiku.pk}')),
                         sorted(str(m.pk) for m in (self.admin, self.alice, self.dave)))
        skill = inspect(self.admin, 'who_has_access', f'skill:{self.skill.pk}')
        self.assertEqual(self.subjects(skill), sorted(str(m.pk) for m in (self.alice, self.bob, self.carol)))
        self.assertEqual(sorted(skill['audience']), ['Ops', 'Sales'])

    def test_a_disabled_or_suspended_case_has_no_access(self):
        from .connector_endpoints import set_connector_enabled
        set_connector_enabled(self.admin, self.connector, False)
        self.assertEqual(inspect(self.admin, 'who_has_access', 'connector:docs')['members'], [])
        self.carol.status = 'suspended'
        self.carol.save(update_fields=['status'])
        answer = inspect(self.admin, 'who_has_access', 'plugin:lint-report')
        self.assertEqual(self.subjects(answer), [str(self.bob.pk)])
        self.assertEqual(inspect(self.admin, 'member_access', str(self.carol.pk))['connectors'], [])

    def test_foreign_and_missing_targets_are_not_found(self):
        other = Organization.objects.create(name='Other Co', slug='other-access-reads')
        foreign, _ = self.member('foreign-access', ['company_admin'], company=other)
        foreign_team = Team.objects.create(organization=other, name='Sales', revision=1)
        from .connector_endpoints import register_connector
        register_connector(foreign, label='secret', kind='mcp', origin='https://other.example.test',
                           credential_mode='none', audience=[str(foreign_team.pk)], enabled=True)
        for kind, target in (('who_has_access', 'connector:secret'), ('who_has_access', 'connector:missing'),
                             ('who_has_access', f'model:{uuid4()}'), ('who_has_access', f'skill:{uuid4()}'),
                             ('who_has_access', 'plugin:missing'), ('member_access', str(foreign.pk)),
                             ('member_access', str(uuid4()))):
            with self.subTest(target=target), self.assertRaises(AdminCommandError) as caught:
                inspect(self.admin, kind, target)
            self.assertIs(caught.exception.code, Failure.NOT_FOUND)
            self.assertIsNone(caught.exception.wire_detail)


    def test_lists_are_bounded_and_say_so(self):
        with mock.patch('tenancy.admin_access_reads.MEMBER_ROWS', 1):
            answer = inspect(self.admin, 'who_has_access', f'model:{self.sonnet.pk}')
        self.assertEqual((len(answer['members']), answer['member_count'], answer['truncated']), (1, 5, True))
        with mock.patch('tenancy.admin_access_reads.MEMBER_SCAN', 2):
            answer = inspect(self.admin, 'who_has_access', f'model:{self.sonnet.pk}')
        self.assertEqual((answer['members_checked'], answer['truncated']), (2, True))
        self.assertNotIn('truncated', inspect(self.admin, 'who_has_access', 'connector:docs'))


class MemberAccessTests(AccessReadFixture):
    def test_one_member_matches_the_runtime(self):
        from .company_plugins import plugins_for_subject
        from .connector_endpoints import member_mcp_connectors
        for member in self.active():
            with self.subTest(member=member.user.username):
                answer = inspect(self.admin, 'member_access', str(member.pk))
                self.assertEqual([row['label'] for row in answer['connectors']],
                                 [row['label'] for row in member_mcp_connectors(member)])
                self.assertEqual([row['name'] for row in answer['plugins']],
                                 [row.name for row in plugins_for_subject(self.company, member)])
        carol = inspect(self.admin, 'member_access', str(self.carol.pk))
        self.assertEqual([row['name'] for row in carol['groups']], ['Ops', 'Sales'])
        self.assertEqual([row['name'] for row in carol['skills']], ['team-guide'])
        self.assertEqual(carol['models']['can_choose'], [])
        alice = inspect(self.admin, 'member_access', str(self.alice.pk))
        self.assertEqual(len(alice['models']['can_choose']), 2)
        dave = inspect(self.admin, 'member_access', str(self.dave.pk))
        self.assertEqual((dave['groups'], dave['connectors'], dave['plugins'], dave['skills']), ([], [], [], []))
        self.assertEqual(dave['models']['source'], 'company-default')


class AccessCapabilityTests(AccessReadFixture):
    def refused(self, member, kind, target):
        with self.assertRaises(AdminCommandError) as caught:
            inspect(member, kind, target)
        self.assertIs(caught.exception.code, Failure.NOT_PERMITTED)
        return caught.exception.wire_detail

    def test_both_the_member_read_and_the_resource_read_are_required(self):
        security, _ = self.member('access-security', ['security_admin'])
        billing, _ = self.member('access-billing', ['billing_admin'])
        self.assertEqual(self.refused(security, 'who_has_access', 'connector:docs')['capabilities'], [CATALOG])
        self.assertEqual(self.refused(security, 'who_has_access', f'model:{self.haiku.pk}')['capabilities'], [MODELS])
        self.assertEqual(self.refused(security, 'member_access', str(self.alice.pk))['capabilities'], [CATALOG])
        self.assertEqual(self.refused(billing, 'member_access', str(self.alice.pk))['capabilities'], [PEOPLE])

        def check(capabilities, target, kind='who_has_access'):
            call = checked_call({'schema': 1, 'operation': 'admin.inspect',
                                 'arguments': {'kind': kind, 'target': target}})
            try:
                authorize(FakeAdminPrincipal(capabilities=capabilities), call)
            except AdminCommandError as error:
                return error.wire_detail['capabilities']
            return None
        # The resource read alone is not enough; the member read is needed too.
        self.assertEqual(check(['catalog.manage'], 'connector:docs'), [PEOPLE])
        self.assertEqual(check(['models.manage'], f'model:{uuid4()}'), [PEOPLE])
        self.assertEqual(check(['models.manage', 'people.manage'], 'connector:docs'), [CATALOG])
        self.assertIsNone(check(['catalog.manage', 'people.manage'], 'plugin:x'))
        self.assertEqual(check(['people.manage', 'catalog.manage'], str(uuid4()), 'member_access'), [MODELS])
        self.assertIsNone(check(['people.manage', 'catalog.manage', 'models.manage'], str(uuid4()), 'member_access'))
