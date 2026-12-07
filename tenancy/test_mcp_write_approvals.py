"""MCP tool writes in the control plane (the amendment of ADR 0127).

An administrator chooses Read or Write for each MCP tool; a tool the server
does not mark read-only and whose name does not read like a read defaults to Write. A company whose operator lockdown
or regulated profile turns connector writes off is served no Write tool,
and the dispatch authority refuses a write capability for it, as an Example
write is refused. The web adapter decides only the signed-in member's own
proposals. Stored revisions from before the change mark unmarked tools Write.
"""
from importlib import import_module
import json
from unittest.mock import patch
from uuid import uuid4

from django.apps import apps
from django.core.exceptions import ValidationError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from workspaces.connector_endpoint_registry import django_connector_catalog, django_current_connector_endpoint
from workspaces.connector_grant_authority import dispatch_callbacks
from workspaces.firecracker import ProviderDenied
from workspaces.mcp_tools import tool_records
from workspaces.models import Workspace
from testing.mcp_server_test_support import READ_PAGE, SEARCH
from .connector_endpoints import (_record_discovery, current_connector, register_connector, set_connector_access,
                                  set_connector_operations)
from .models import Connector, Membership, Organization, RegulatedProfileRevision, User
from .test_connector_catalog import ConnectorCatalogFixture

MCP_PEER = {'CONNECTOR_CALL_LOG_SOCKETS': {'mcp': '/private/mcp.sock'}, 'CONNECTOR_CALL_LOG_UIDS': {'mcp': 4242}}


class MCPToolClassTests(ConnectorCatalogFixture):
    def discovered(self):
        tools = tool_records([{**SEARCH, 'annotations': {'readOnlyHint': True}}, READ_PAGE])
        record, _ = _record_discovery(self.admin, self.docs(), tools, '2025-11-25', {})
        return record


    def test_the_page_offers_read_or_write_per_tool_and_saves_the_choice(self):
        self.discovered()
        self.client.force_login(self.admin_user)
        rows = self.client.get(reverse('settings-panel-data', args=['connectors'])).json()['rows']
        tools = {tool['name']: tool for tool in next(row for row in rows if row['label'] == 'docs')['tools']}
        # The server's readOnlyHint (search) and a read-like name (read_page) are only hints: both start as Write.
        self.assertEqual((tools['search']['effect'], tools['search']['read_only'], tools['read_page']['effect']),
                         ('write', True, 'write'))
        self.assertEqual(self.client.post(reverse('connector-operations', args=['docs']), {
            'operations': ['search', 'read_page'], 'effect:search': 'write', 'effect:read_page': 'write'}).status_code, 302)
        response = self.client.get(reverse('api-bootstrap'))
        self.assertContains(response, '2 tools turned on (search, read_page). 2 marked Write: the member approves each use.')
        self.assertEqual(current_connector(self.company, 'docs').effects, {'search': 'write', 'read_page': 'write'})
        # A Company administrator marks one tool Read from its card, through the same save.
        before = current_connector(self.company, 'docs').revision
        mark = lambda tool: self.client.post(reverse('mcp-write-mark-read'), {'connector': 'docs', 'tool': tool},
                                             content_type='application/json')
        self.assertEqual(mark('read_page').json(), {'connector': 'docs', 'tool': 'read_page', 'effect': 'read',
                                                     'approved': False})
        after = current_connector(self.company, 'docs')
        self.assertEqual((after.effects, after.revision), ({'search': 'write', 'read_page': 'read'}, before + 1))
        # A list loaded before that change cannot undo it; the page reads the catalog again.
        stale = {'operations': ['search', 'read_page'], 'effect:search': 'read', 'effect:read_page': 'write',
                 'revision': str(before)}
        self.client.post(reverse('connector-operations', args=['docs']), stale)
        self.assertEqual(current_connector(self.company, 'docs').effects, {'search': 'write', 'read_page': 'read'})
        self.assertContains(self.client.get(reverse('api-bootstrap')), 'This server changed after the page loaded')
        self.client.post(reverse('connector-operations', args=['docs']), {**stale, 'revision': str(after.revision)})
        self.assertEqual(current_connector(self.company, 'docs').effects, {'search': 'read', 'read_page': 'write'})
        self.assertEqual(self.client.get(reverse('settings-panel-data', args=['connectors'])).json()['refresh'],
                         reverse('settings-panel-data', args=['connectors']))
        self.assertEqual(mark('not_enabled').status_code, 404)
        # The card's own request is approved as marked Read; without the MCP service it cannot be.
        card = {'connector': 'docs', 'tool': 'search', 'nonce': '1' * 32, 'revision': 1}
        with patch('tenancy.mcp_write_approvals._call') as call:
            call.return_value.status_code = 200
            self.assertIs(self.client.post(reverse('mcp-write-mark-read'), card, content_type='application/json')
                          .json()['approved'], True)
        self.assertEqual(call.call_args.args[1], {'action': 'mcp.write.decide', 'nonce': '1' * 32, 'revision': 1,
                                                  'approved': True, 'marked_read': True})
        self.assertEqual(self.client.post(reverse('mcp-write-mark-read'), {**card, 'revision': 0},
                                          content_type='application/json').status_code, 400)


    def served_operations(self):
        tenant = str(self.company.pk)
        current = django_current_connector_endpoint()(tenant, 'docs')
        catalog = django_connector_catalog()(tenant)
        self.assertEqual(catalog[0]['operations'], current['operations'])
        return current['operations'], current['effects']

    def test_lockdown_and_a_regulated_profile_with_writes_off_serve_no_write_tool(self):
        record = set_connector_operations(self.admin, self.discovered(), ['search', 'read_page'],
                                          {'search': 'read', 'read_page': 'write'})
        self.assertEqual(self.served_operations(), (['search', 'read_page'], {'search': 'read', 'read_page': 'write'}))
        self.company.workspace_profile = Organization.WorkspaceProfile.LOCKDOWN
        self.company.save(update_fields=['workspace_profile'])
        self.assertEqual(self.served_operations(), (['search'], {'search': 'read'}))
        self.company.workspace_profile = Organization.WorkspaceProfile.BASELINE
        self.company.save(update_fields=['workspace_profile'])
        from .models import ConnectorReadOnlyAttestation
        ConnectorReadOnlyAttestation.objects.create(organization=self.company, label='docs', revision=record.revision,
                                                    attested_by=self.admin)
        profile = RegulatedProfileRevision.objects.create(
            organization=self.company, revision=1, state=RegulatedProfileRevision.State.ON,
            connector_writes=RegulatedProfileRevision.ConnectorWrites.APPROVAL, reason='Regulated', created_by=self.admin)
        # Approval-only: the write tool is served and each call waits for an approval.
        self.assertEqual(self.served_operations()[0], ['search', 'read_page'])
        RegulatedProfileRevision.objects.create(
            organization=self.company, revision=profile.revision + 1, state=RegulatedProfileRevision.State.ON,
            connector_writes=RegulatedProfileRevision.ConnectorWrites.OFF, reason='Writes off', created_by=self.admin)
        self.assertEqual(self.served_operations()[0], ['search'])

    def test_the_dispatch_authority_refuses_a_write_where_connector_writes_are_denied(self):
        owner = self.owner(self.inside)
        dispatch = str(uuid4())

        class Dispatches:
            def active(self, value):
                return {'owner': owner, 'generation': 1, 'dispatch': value} if value == dispatch else None
        dispatch_active, _ = dispatch_callbacks(Dispatches())
        self.assertTrue(dispatch_active(owner, dispatch, 'connector:write:docs.read_page'))
        self.assertTrue(dispatch_active(owner, dispatch, 'connector:read:docs.search'))
        self.assertFalse(dispatch_active(owner, dispatch, 'connector:write:gmail.send'))
        self.assertFalse(dispatch_active(owner, str(uuid4()), 'connector:write:docs.read_page'))
        self.company.workspace_profile = Organization.WorkspaceProfile.LOCKDOWN
        self.company.save(update_fields=['workspace_profile'])
        self.assertFalse(dispatch_active(owner, dispatch, 'connector:write:docs.read_page'))
        self.assertTrue(dispatch_active(owner, dispatch, 'connector:read:docs.search'))


@override_settings(**MCP_PEER)
class MCPWriteApprovalViewsTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='mcp-approval-owner')
        self.organization = Organization.objects.create(name='MCP approval company', slug='mcp-approval-company')
        self.member = Membership.objects.create(user=self.user, organization=self.organization)
        self.workspace = Workspace.objects.create(subject=self.member)
        self.client.force_login(self.user)
        self.owner = {'tenant': str(self.organization.pk), 'subject': str(self.member.pk),
                      'workspace': str(self.workspace.pk)}
        self.values = {'nonce': str(uuid4()), 'revision': 1, 'approved': True}
        patcher = patch('tenancy.mcp_write_approvals.rpc', return_value={'proposals': [], 'rules': []})
        self.rpc = patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, **changes):
        return self.client.post(reverse('mcp-write-decide'), {**self.values, **changes}, content_type='application/json')

    def test_list_and_decision_name_the_signed_in_member_only(self):
        response = self.client.get(reverse('mcp-write-approvals'))
        self.assertEqual(response.status_code, 200)
        self.assertIn('no-store', response['Cache-Control'])
        self.assertEqual(self.rpc.call_args.args, ('/private/mcp.sock', {'action': 'mcp.write.list', 'owner': self.owner}))
        self.assertEqual(self.rpc.call_args.kwargs['expected_uid'], 4242)
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.rpc.call_args.args[1], {'action': 'mcp.write.decide', 'owner': self.owner, **self.values})
        # The member may remember an approval and remove a remembered one, as themselves.
        self.assertEqual(self.post(remember=True).status_code, 200)
        self.assertEqual(self.rpc.call_args.args[1], {'action': 'mcp.write.decide', 'owner': self.owner, **self.values,
                                                      'remember': True})
        rule = str(uuid4())
        self.assertEqual(self.client.post(reverse('mcp-write-forget'), {'rule': rule},
                                          content_type='application/json').status_code, 200)
        self.assertEqual(self.rpc.call_args.args[1], {'action': 'mcp.write.forget', 'owner': self.owner, 'rule': rule})
        # A member who is not a Company administrator gets no "Mark this tool Read" choice or route.
        self.assertIs(self.client.get(reverse('mcp-write-approvals')).json()['can_mark_read'], False)
        self.assertEqual(self.client.post(reverse('mcp-write-mark-read'), {'connector': 'docs', 'tool': 'x'},
                                          content_type='application/json').status_code, 404)

    def test_the_browser_cannot_supply_identity_remember_or_arguments(self):
        for changes in ({'owner': self.owner}, {'tenant': str(uuid4())}, {'arguments': {}}, {'approved': 'yes'},
                        {'remember': 'yes'}, {'revision': 0}):
            with self.subTest(changes=changes):
                self.assertEqual(self.post(**changes).status_code, 400)
        self.rpc.assert_not_called()

    def test_csrf_login_membership_and_configuration_are_required(self):
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(reverse('mcp-write-decide'), self.values,
                                   content_type='application/json').status_code, 403)
        self.assertEqual(Client().get(reverse('mcp-write-approvals')).status_code, 302)
        with override_settings(CONNECTOR_CALL_LOG_SOCKETS={}):
            self.assertEqual(self.client.get(reverse('mcp-write-approvals')).status_code, 404)
        self.member.status = Membership.Status.SUSPENDED
        self.member.save(update_fields=['status'])
        self.assertEqual(self.post().status_code, 404)
        self.rpc.assert_not_called()

    def test_an_unknown_nonce_answers_the_same_fixed_refusal(self):
        self.rpc.side_effect = ProviderDenied('MCP write approval unavailable.')
        response = self.post()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(json.loads(response.content), {'error': 'This approval is unavailable or access has ended.'})


class ChangedToWriteTests(ConnectorCatalogFixture):
    """The tools migration 0114 made Write are marked for review."""

    def pre_change(self, member):
        tools = tool_records([{**SEARCH, 'annotations': {'readOnlyHint': True}}, READ_PAGE])
        record, _ = _record_discovery(member, self.docs() if member == self.admin else register_connector(
            member, label='docs', kind='mcp', origin='https://mcp.example.test', credential_mode='none'),
            tools, '2025-11-25', {})
        return set_connector_operations(member, record, ['search', 'read_page'], {'search': 'read', 'read_page': 'write'})

    def mark(self, applied):
        import_module('tenancy.migrations.0116_mcp_changed_to_write').mark_changed(apps, applied)


    def test_the_mark_survives_new_revisions_until_a_choice_is_saved(self):
        from django.utils import timezone
        self.pre_change(self.admin)
        self.mark(timezone.now())
        record = current_connector(self.company, 'docs')
        marks = dict(record.changed_to_write)
        self.assertEqual(list(marks), ['read_page'])
        record = set_connector_access(self.admin, record, enabled=True, audience='everyone')
        record, _ = _record_discovery(self.admin, record, [dict(tool) for tool in record.tools], '2025-11-25', {})
        self.assertEqual(record.changed_to_write, marks)
        # A save that names another tool's class only keeps this tool's mark.
        record = set_connector_operations(self.admin, record, ['search', 'read_page'], {'search': 'read'})
        self.assertEqual(record.changed_to_write, marks)
        # The administrator's saved choice, even Write, ends it.
        record = set_connector_operations(self.admin, record, ['search', 'read_page'],
                                          {'search': 'read', 'read_page': 'write'})
        self.assertEqual(record.changed_to_write, {})

    def test_turning_the_tool_off_or_read_ends_the_mark(self):
        from django.utils import timezone
        self.pre_change(self.admin)
        self.mark(timezone.now())
        record = set_connector_operations(self.admin, current_connector(self.company, 'docs'), ['search'])
        self.assertEqual(record.changed_to_write, {})
        with self.assertRaises(ValidationError):
            Connector(**{f.name: getattr(record, f.name) for f in Connector._meta.fields
                         if f.name not in ('id', 'created_at', 'revision', 'changed_to_write')},
                      revision=record.revision + 1, changed_to_write={'search': '2026-10-13'}).save()
