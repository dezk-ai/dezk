"""ADR 0077: the connector catalog with team assignment.

A connector assigned to teams is offered to a member's bot only while the
member holds an active policy team membership in one of them; the GitLab
registration of ADR 0075 migrated into the catalog as the `gitlab` label,
whose rows answer nothing since the adapter was removed (ADR 0128); a
loopback or private origin is refused for the `mcp` kind.
"""
import base64
from datetime import timedelta
from pathlib import Path
import tempfile
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from workspaces.connector_endpoint_registry import (ConnectorEndpointRegistry, django_current_connector_endpoint,
                                                    django_team_memberships)
from workspaces.firecracker import ProviderDenied
from .connector_endpoints import (active_team_ids, register_connector, set_connector_enabled, team_connectors)
from .models import Connector, PolicyTeamMembership, Team
from .membership_test_fixtures import CompanyMembershipFixture, cutover_roles

# The operations the ADR 0075 GitLab registration migrated with (migration 0020).
MIGRATED_GITLAB_OPERATIONS = ['gitlab.issues.search', 'gitlab.issue.read', 'gitlab.merge_requests.search',
                              'gitlab.merge_request.read', 'gitlab.file.read', 'gitlab.pipelines.list']


class ConnectorCatalogFixture(CompanyMembershipFixture):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cutover_roles(cls.admin)
        cls.engineering = Team.objects.create(organization=cls.company, name='Engineering', revision=1)
        cls.support = Team.objects.create(organization=cls.company, name='Support', revision=1)
        cls.foreign = Team.objects.create(organization=cls.other, name='Engineering', revision=1)
        PolicyTeamMembership.objects.create(team=cls.engineering, subject=cls.inside, revision=1, starts_at=timezone.now())

    def owner(self, member):
        return {'tenant': str(self.company.pk), 'subject': str(member.pk), 'workspace': str(uuid4())}

    def docs(self, **fields):
        return register_connector(self.admin, **{'label': 'docs', 'kind': 'mcp', 'origin': 'https://mcp.example.test',
                                                 'credential_mode': 'none', **fields})


class TeamAssignmentTests(ConnectorCatalogFixture):
    """ADR 0077: the audience names this tenant's active teams, and a member's
    teams are the ones whose membership is in force now."""

    def test_a_membership_ending_or_not_yet_started_counts_for_no_team(self):
        tenant = str(self.company.pk)
        now = timezone.now()
        PolicyTeamMembership.objects.create(team=self.support, subject=self.outside, revision=1,
                                            starts_at=now - timedelta(minutes=1), expires_at=now + timedelta(hours=1))
        self.assertEqual(active_team_ids(self.outside), [str(self.support.pk)])
        with patch('tenancy.teams.timezone.now', return_value=now + timedelta(hours=2)):
            self.assertEqual(active_team_ids(self.outside), [])
        PolicyTeamMembership.objects.create(team=self.support, subject=self.inside, revision=1,
                                            starts_at=now + timedelta(hours=1))
        self.assertEqual(active_team_ids(self.inside), [str(self.engineering.pk)])
        Team.objects.filter(pk=self.support.pk).update(active=False)
        self.assertEqual(active_team_ids(self.outside), [])
        # The registry core answers the memberships as the control plane sees them, to admitted callers only.
        core = ConnectorEndpointRegistry(django_current_connector_endpoint(), allowed_uids=[100],
                                         memberships=django_team_memberships())
        self.assertEqual(core.handle({'action': 'memberships', 'tenant': tenant, 'subject': str(self.inside.pk)}, 100),
                         [str(self.engineering.pk)])
        self.assertEqual(core.handle({'action': 'memberships', 'tenant': str(self.other.pk), 'subject': str(self.inside.pk)}, 100), [])
        for bad in ({'action': 'memberships', 'tenant': tenant}, {'action': 'memberships', 'tenant': tenant, 'subject': 'x'}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                core.handle(bad, 100)
        with self.assertRaises(ProviderDenied):
            core.handle({'action': 'memberships', 'tenant': tenant, 'subject': str(self.inside.pk)}, 101)

    def test_the_audience_names_this_tenants_active_teams_only(self):
        for audience, message in (([str(self.foreign.pk)], 'teams of this company only'),
                                  ([str(uuid4())], 'teams of this company only'),
                                  (['nope'], 'everyone or at least one team'), ([], 'everyone or at least one team'),
                                  ('nobody', 'everyone or at least one team')):
            with self.subTest(audience=audience), self.assertRaises(ValidationError) as caught:
                self.docs(audience=audience)
            self.assertIn(message, '; '.join(caught.exception.messages))
        self.assertFalse(Connector.objects.exists())
        record = self.docs(audience=[str(self.engineering.pk), str(self.support.pk)])
        self.assertEqual(team_connectors(self.company), {str(self.engineering.pk): ['docs'], str(self.support.pk): ['docs']})
        # Rows are immutable; a change is a revision, and disabling keeps the audience.
        record.audience = 'everyone'
        with self.assertRaises(ValidationError):
            record.save()
        off = set_connector_enabled(self.admin, record, False)
        self.assertEqual((off.revision, off.enabled, off.audience), (2, False, [str(self.engineering.pk), str(self.support.pk)]))
        self.assertEqual(team_connectors(self.company), {str(self.engineering.pk): [], str(self.support.pk): []})
        with self.assertRaises(ValidationError):
            set_connector_enabled(self.admin, record, True)  # not the current revision

    def test_a_removed_group_stays_with_the_connector_but_reaches_no_one_and_cannot_be_added(self):
        from .teams import team_names
        engineering, support = str(self.engineering.pk), str(self.support.pk)
        record = self.docs(audience=[engineering, support])
        # A group removed before removal checked audiences left itself here.
        Team.objects.filter(pk=self.support.pk).update(active=False)
        self.assertEqual(team_names(self.company.pk, record.audience),
                         ['Engineering', f'Removed group {support[:8]} (applies to no one)'])
        # Unrelated changes still save; the removed group is carried, never widened.
        off = set_connector_enabled(self.admin, record, False)
        on = set_connector_enabled(self.admin, off, True)
        self.assertEqual((on.revision, on.audience), (3, [engineering, support]))
        self.assertEqual(team_connectors(self.company), {engineering: ['docs']})
        with self.assertRaisesMessage(ValidationError, 'A removed group cannot be added'):
            self.docs(label='wiki', audience=[support])
        self.assertEqual(self.docs(audience=[engineering]).audience, [engineering])

    def test_the_built_in_gitlab_kind_is_not_registrable(self):
        with self.assertRaisesRegex(ValidationError, 'listed connector types'):
            register_connector(self.admin, label='gitlab', kind='gitlab', origin='https://git.example.test')
        self.assertFalse(Connector.objects.exists())


class McpOriginTests(ConnectorCatalogFixture):
    """ADR 0077 test 6, at the model level: the reserved `mcp` kind refuses a
    loopback, local or private origin whoever writes the row."""

    def connector(self, **fields):
        return Connector(**{'organization': self.company, 'revision': 1, 'label': 'docs', 'kind': Connector.Kind.MCP,
                            'origin': 'https://mcp.example.test', 'operations': [], 'audience': 'everyone',
                            'credential_mode': Connector.CredentialMode.NONE, 'created_by': self.admin, **fields})


    def test_a_loopback_or_private_origin_is_refused_for_mcp(self):
        for fields, message in (({'origin': 'https://localhost'}, 'loopback, local and metadata names'),
                                ({'origin': 'https://mcp.localhost:8443'}, 'loopback, local and metadata names'),
                                ({'origin': 'https://mcp.internal'}, 'loopback, local and metadata names'),
                                ({'origin': 'https://metadata.google.internal'}, 'loopback, local and metadata names'),
                                ({'origin': 'https://printer.local'}, 'loopback, local and metadata names'),
                                ({'addresses': ['10.0.0.5']}, 'private addresses are refused'),
                                ({'addresses': ['192.168.1.9']}, 'private addresses are refused'),
                                ({'allow_private': True}, 'needs its addresses pinned'),
                                ({'allow_private': True, 'addresses': ['93.184.216.34']}, 'may pin only private'),
                                ({'origin': 'http://mcp.example.test', 'addresses': ['10.0.0.5']}, 'must use https'),
                                ({'origin': 'https://127.0.0.1'}, 'not an IP address'),
                                ({'origin': 'http://mcp.example.test'}, 'must use https'),
                                ({'addresses': ['169.254.169.254']}, 'cannot be pinned'),
                                ({'label': 'Docs'}, 'A label is up to 32 lowercase'),
                                ({'kind': 'jira'}, 'listed connector kinds'),
                                ({'label': 'google'}, 'names a built-in connector'),
                                # Step two: an operation is a discovered, offerable tool of the revision.
                                ({'operations': ['search']}, 'discovered, offerable tools')):
            with self.subTest(fields=fields), self.assertRaises(ValidationError) as caught:
                self.connector(**fields).save()
            self.assertIn(message, '; '.join(caught.exception.messages))
        self.assertFalse(Connector.objects.exists())
        # ADR 0126: a server on the company network, pinned, over https or plain http.
        for origin in ('https://git.example.test', 'http://git.example.test:18090'):
            with self.subTest(origin=origin):
                self.connector(origin=origin, allow_private=True, addresses=['192.0.2.33']).save()
                self.assertEqual(Connector.objects.get().origin, origin)
                Connector.objects.all().delete()
        # A public origin with a public pinned address is accepted for the reserved kind.
        self.connector(addresses=['93.184.216.34']).save()
        self.assertEqual(Connector.objects.get().origin, 'https://mcp.example.test')
        # Step two: a registration starts with no discovered tool and no enabled operation.
        record = register_connector(self.admin, label='wiki', kind='mcp', origin='https://mcp.example.test',
                                    credential_mode='none')
        self.assertEqual((record.revision, record.operations, record.tools, record.credential_mode), (1, [], [], 'none'))
