"""ADR 0159: the source fingerprint and the publisher and poll that use it."""
import builtins
import re
import socket
from unittest import mock
from uuid import uuid4

from django.apps import apps
from django.db import connection
from django.test import TestCase

from tenancy.models import Connector, ConnectorGrant, Membership, PolicyProfile
from workspaces.node_authority import NodeAuthorityDocument
from . import node_authority, node_sources
from .models import NodeAuthorityPublication, TenantAuthority
from .test_publisher_query_counts import PublisherFixture
from testing.membership_test_fixtures import assign_roles, cutover_roles


def tables_of(models):
    return {apps.get_model(name)._meta.db_table for name in models}


class RichFixture(PublisherFixture):
    @classmethod
    def extension_settings(cls, admin):
        """The settings of an extension that the published documents carry; Community has none (docs/editions.md)."""

    """The basic company plus a group model policy, a bot's pick, a provider key, the settings of an extension,
    a subject policy profile with a personal MCP grant, and an observed network candidate, so the build reads every
    kind of source. docs/editions.md: the open rows are neutral; an extension's suite gives its own connector rows
    (:meth:`connector_rows`) and their operations and destinations."""

    extra_operations = ('bot:dispatch',)
    destinations = ('connector:docs',)

    @classmethod
    def connector_rows(cls, admin, member):
        """The connector and the personal grant of the policy profile: an MCP connector on the host network."""
        Connector.objects.create(organization=cls.organization, label='docs', revision=1, kind=Connector.Kind.MCP,
            origin='https://git.example.test', created_by=admin)
        ConnectorGrant.objects.create(organization=cls.organization, subject=member, provider='docs',
                                      account='user@example.test', grant_version=2)

    @classmethod
    def seed_company(cls):
        super().seed_company()
        from tenancy.groups import save_group
        from tenancy.group_model_policy import save_group_model_policy
        from tenancy.model_provider_keys import register_key
        from tenancy.model_selection import select_model
        from tenancy.network_observation import start_observation
        from tenancy.bot_model import choose
        organization = cls.organization
        admin = cls.admin = cutover_roles(assign_roles(Membership.objects.get(pk=cls.members[3][0].pk),
                                                       Membership.Role.SECURITY_ADMIN))
        with mock.patch('tenancy.model_provider_keys.custody'):
            register_key(admin, 'sk-ant-' + 'x' * 40, provider_workspace='test', key_id='first')
        # ADR 0200: two registered endpoints stand in for the removed built-in choices.
        from tenancy.model_endpoints import register_model_endpoint
        spark = register_model_endpoint(
            admin, label='gpu-vllm', kind='openai', base_url='https://spark.example.test',
            model='qwen3.8-flash-next', context_tokens=131072, max_output_tokens=4096)
        cls.other_model = register_model_endpoint(
            admin, label='lab', kind='openai', base_url='https://lab.example.test',
            model='gemma4-26b', context_tokens=65536, max_output_tokens=4096)
        # Keep the two revisions apart, so the column test's revision change stays unique.
        from tenancy.models import ModelEndpoint
        ModelEndpoint.objects.filter(pk=cls.other_model.pk).update(revision=50)
        cls.other_model.refresh_from_db()
        select_model(admin, transport='endpoint', endpoint=spark.pk)
        member = Membership.objects.get(pk=cls.members[1][0].pk)
        cls.group = save_group(admin, name='Research', subjects=[str(member.pk), str(cls.members[2][0].pk)])
        other = f'endpoint:{cls.other_model.pk}'
        save_group_model_policy(admin, cls.group, allowed_models=[other, f'endpoint:{spark.pk}'],
                                default_model=f'endpoint:{spark.pk}')
        choose(member, str(uuid4()), other)
        cls.extension_settings(admin)
        dimensions = sorted([{'name': 'operations', 'type': 'allowed-set', 'value': list(cls.extra_operations)},
                             {'name': 'destinations', 'type': 'destination-set', 'value': list(cls.destinations)}],
                            key=lambda item: item['name'])
        authority = TenantAuthority.objects.get(organization=organization)
        PolicyProfile.objects.create(organization=organization, revision=authority.current_revision,
            platform_envelope=dimensions, company_defaults=dimensions, team_delegation_ceiling=dimensions)
        cls.connector_rows(admin, member)
        start_observation(cls.members[0][0], mode='defaults-plus-team', company_defaults=['docs.example.com'],
                          company_restrictions=[], company_locks=[], team_grants={})

    def document(self):
        return NodeAuthorityDocument.decode(bytes(NodeAuthorityPublication.objects.get().document))


class Traced:
    def full_reads(self):
        """The tables, files and sockets one full build and one full poll check read."""
        tables, outside = set(), []

        def collect(execute, sql, params, many, context):
            tables.update(re.findall(r'(?:FROM|JOIN)\s+"([^"]+)"', sql))
            return execute(sql, params, many, context)
        real_open, real_socket = builtins.open, socket.socket

        def opened(*args, **kwargs):
            outside.append(('open', str(args[0]) if args else ''))
            return real_open(*args, **kwargs)

        def connected(*args, **kwargs):
            outside.append(('socket', args))
            return real_socket(*args, **kwargs)
        node_authority._published.clear()
        node_authority._checked.clear()
        # The fingerprint's own query reads every source table; it is not traced.
        with mock.patch('publication.node_authority._renewal_due', return_value=True), \
                mock.patch('publication.node_authority._sources', return_value=None), \
                connection.execute_wrapper(collect), \
                mock.patch('builtins.open', opened), mock.patch('socket.socket', connected):
            self.publisher.company_network(str(self.organization.pk)).publish()
            node_authority._checked.clear()
            node_authority.current_node_authority(self.binding)
        return tables, outside


class SessionBoundTests(PublisherFixture, TestCase):
    def test_a_login_session_bounds_the_fingerprint_at_its_idle_and_absolute_limits(self):
        from django.conf import settings
        from django.contrib.sessions.models import Session
        from tenancy.sign_in import AUTH_AT, AUTH_SEEN
        rows = [{'session_data': row.session_data} for row in Session.objects.all()]
        data = Session.objects.first().get_decoded()
        bounds = sorted(node_sources._session_bounds(rows[:1]))
        self.assertEqual([item.timestamp() for item in bounds], sorted([
            data[AUTH_AT] + settings.SIGN_IN_ABSOLUTE_SECONDS, data[AUTH_SEEN] + settings.SIGN_IN_IDLE_SECONDS]))
        # A session whose company turned both limits off has no time bound.
        off = {**data, 'auth_limits': [None, None, None]}
        self.assertEqual(list(node_sources._session_bounds([{'session_data': Session.objects.encode(off)}])), [])
        # The statement is compiled once and binds the company and the time; each fingerprint, the bound
        # included, equals the one of a fresh compilation, in one query, and a missing company has none.
        from datetime import timedelta
        since = min(bounds) - timedelta(seconds=1)
        for renewable in (True, False):
            with mock.patch.dict(node_sources._STATEMENTS, {(connection.vendor, connection.alias, renewable): None}):
                fresh = node_sources.fingerprint(self.organization.pk, since=since, renewable_bounds=renewable)
            self.assertIsNotNone(node_sources._statement(renewable))
            with self.assertNumQueries(1):
                cached = node_sources.fingerprint(str(self.organization.pk), since=since, renewable_bounds=renewable)
            self.assertEqual((cached, cached.bound), (fresh, min(bounds)))
            self.assertIsNone(node_sources.fingerprint(uuid4(), since=since, renewable_bounds=renewable))
