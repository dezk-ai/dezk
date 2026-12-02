"""Grant custody authority, dispatch answers, and grant lookup over the real stores."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.test import TestCase

from tenancy.models import ConnectorGrant, Membership, Organization, User
from .connector_grant_authority import (AdmissionDispatches, AdmissionQuery, GrantCustodyAuthority,
                                        GrantLookup, RemoteDispatches, authority_additions, dispatch_callbacks, proxy_callback)
from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .firecracker import ProviderDenied
from .models import Workspace

CUSTODY_UID = 300001


class GrantAuthorityFixture(ControllerAdmissionPostgreSQLFixture):
    """The admission store, a member with one stored grant and an admitted bot run, shared with the tests of an
    extension's grant classes, which name their own provider and stored grant."""
    PROVIDER = 'research'
    GRANT = {'provider': 'research', 'scopes': ['notes.read']}
    AUTHORITY = GrantCustodyAuthority

    def setUp(self):
        self.fresh_controller_admission()
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'admission.db'
        user = User.objects.create_user(username='alice', password='synthetic-test-password')
        self.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        self.member = Membership.objects.create(user=user, organization=self.company)
        self.workspace = Workspace.objects.create(subject=self.member, observed_state=Workspace.State.AWAKE)
        self.owner = {'tenant': str(self.company.pk), 'subject': str(self.member.pk),
                      'workspace': str(self.workspace.pk)}
        self.grant = ConnectorGrant.objects.create(organization=self.company, subject=self.member,
                                                   grant_version=2, **self.GRANT)
        self.dispatch = self.admit_bot(self.owner)
        self.dispatches = AdmissionDispatches(self.path, controller=self.controller_source(self.path))
        self.authority = self.AUTHORITY(self.dispatches, CUSTODY_UID)

    def admit_bot(self, owner, *, beside_desktop=False, beside_bot=False, **options):
        with closing(self.admission_queue(self.path, eligible=lambda *args: True, generation=lambda owner: 1,
                                          fenced=lambda proof: False, coexisting=lambda claim: True,
                                          coexisting_use=lambda claim: True,
                                          parallel=lambda claim: beside_bot)) as queue:
            if beside_desktop:
                queue.acquire(owner, 'desktop')
            turn = str(uuid4())
            queue.enqueue(owner, turn, {'conversation': str(uuid4()), 'message': str(uuid4()),
                                        'bot_version': str(uuid4()), 'statement_version': 1,
                                        'session_digest': 'a' * 64,
                                        'permission_revision': 0}, **options)
            return queue.acquire(owner, 'bot')['slot']

    def binding(self, **changes):
        return {'class': 'delegated-token', 'provider': self.PROVIDER, 'grant_version': 2,
                'owner': {'tenant': self.owner['tenant'], 'subject': self.owner['subject']}, **changes}

    def resolve(self, **changes):
        request = {'operation': 'resolve', 'binding': self.binding(), 'dispatch': self.dispatch,
                   'intent': 'dispatch', **changes}
        return self.authority.handle(request, CUSTODY_UID)

    def record_revocation(self, **changes):
        from django.utils import timezone
        values = {'status': ConnectorGrant.Status.REVOKED, 'revoked_at': timezone.now(),
                  'provider_revocation': ConnectorGrant.ProviderRevocation.REQUESTED, **changes}
        ConnectorGrant.objects.filter(pk=self.grant.pk).update(**values)


class GrantAuthorityTests(GrantAuthorityFixture, TestCase):
    """The core authority with no grant class of an extension (docs/editions.md, R3-W4). Its bindings name the
    company's MCP server that takes a member key, the only grant class that the open edition's core admits."""
    PROVIDER = 'notes'

    def setUp(self):
        from unittest import mock
        self.enterContext(mock.patch('workspaces.connector_grant_authority._grant_classes', return_value=None))
        super().setUp()
        from tenancy.models import Connector
        Connector.objects.create(organization=self.company, label='notes', kind='mcp', revision=1,
                                 origin='https://mcp.example.test', path='/mcp', ca='system', audience='everyone',
                                 credential_mode=Connector.CredentialMode.PER_USER, created_by=self.member)
        self.key = ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider='notes',
                                                 grant_version=2)

    def test_resolution_needs_the_admitted_bot_run_for_the_same_subject_and_the_active_version(self):
        answer = self.resolve()
        self.assertEqual(answer, {'operation': 'resolve', 'subject': self.owner['subject'], 'grant_version': 2,
                                  'dispatch': self.dispatch, 'generation': 1})
        self.assertEqual(self.resolve(), answer)
        for change in ({'dispatch': str(uuid4())}, {'intent': 'revoke'},
                       {'binding': self.binding(grant_version=1)}):
            with self.subTest(change=list(change)), self.assertRaises(ProviderDenied):
                self.resolve(**change)
        ConnectorGrant.objects.filter(pk=self.key.pk).update(status=ConnectorGrant.Status.REVOKED)
        with self.assertRaisesRegex(ProviderDenied, 'not active'):
            self.resolve()
        # R3-W4: with no grant class of an extension, the core admits only a member key, whatever its
        # configuration says, and never a built-in provider's stored grant, even under a company MCP server's label.
        from tenancy.models import Connector
        Connector.objects.create(organization=self.company, label='microsoft', kind='mcp', revision=1,
                                 origin='https://mcp.example.test', path='/mcp', ca='system', audience='everyone',
                                 credential_mode=Connector.CredentialMode.PER_USER, created_by=self.member)
        ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider='microsoft',
                                      grant_version=2, account='a@contoso.test')
        for provider in ('google', 'microsoft'):
            with self.subTest(provider=provider), self.assertRaisesRegex(ProviderDenied, 'member key'):
                self.resolve(binding=self.binding(provider=provider))

    def test_diagnostic_intent_cannot_borrow_an_admitted_bot_dispatch(self):
        with self.assertRaises(ProviderDenied):
            self.resolve(intent='diagnostic', diagnostic_owner=self.owner)
        # docs/editions.md (R3-W4): the core resolves a token only for the dispatch of a run; an extension's subclass
        # gives every further intent and its request fields.
        for intent in ('diagnostic', 'revoke', 'admin-read', 'other'):
            with self.subTest(intent=intent), self.assertRaisesRegex(ProviderDenied, 'Unsupported grant custody'):
                self.resolve(intent=intent, dispatch=None)
        with self.assertRaisesRegex(ProviderDenied, 'Invalid grant custody'):
            self.resolve(intent='diagnostic', dispatch=None, diagnostic_owner=self.owner)

    def test_creation_and_retirement_need_an_active_member_and_the_custody_caller(self):
        for operation in ('create', 'retire'):
            self.assertEqual(self.authority.handle({'operation': operation, 'binding': self.binding()},
                                                   CUSTODY_UID)['operation'], operation)
        with self.assertRaises(ProviderDenied):
            self.authority.handle({'operation': 'create', 'binding': self.binding()}, CUSTODY_UID + 1)
        for request in ({'operation': 'create', 'binding': self.binding(), 'dispatch': None},
                        {'operation': 'delete', 'binding': self.binding()},
                        {'operation': 'create', 'binding': self.binding(provider='Microsoft')},
                        {'operation': 'create', 'binding': self.binding(owner={'tenant': str(uuid4()),
                                                                              'subject': self.owner['subject']})}):
            with self.assertRaises(ProviderDenied):
                self.authority.handle(request, CUSTODY_UID)
        # The open edition's authority admits only the company's MCP server that takes a member key.
        from tenancy.models import Connector
        keys = GrantCustodyAuthority(self.dispatches, CUSTODY_UID, mcp_keys_only=True)
        server = lambda label, **fields: Connector.objects.create(**{
            'organization': self.company, 'label': label, 'kind': 'mcp', 'revision': 1,
            'origin': 'https://mcp.example.test', 'path': '/mcp', 'ca': 'system', 'audience': 'everyone',
            'credential_mode': Connector.CredentialMode.PER_USER, 'created_by': self.member, **fields})
        server('docs')
        server('open-docs', credential_mode=Connector.CredentialMode.NONE)
        server('gone')
        server('gone', revision=2, removed=True, enabled=False)
        self.assertEqual(keys.handle({'operation': 'create', 'binding': self.binding(provider='docs')},
                                     CUSTODY_UID)['operation'], 'create')
        self.assertEqual(keys.handle({'operation': 'retire', 'binding': self.binding(provider='gone')},
                                     CUSTODY_UID)['operation'], 'retire')
        for provider, operation in (('google', 'create'), ('microsoft', 'create'), ('open-docs', 'create'),
                                    ('gone', 'create'), ('unknown', 'retire'), ('docs-x', 'resolve')):
            request = {'operation': operation, 'binding': self.binding(provider=provider),
                       **({'dispatch': self.dispatch, 'intent': 'dispatch'} if operation == 'resolve' else {})}
            with self.subTest(provider=provider), self.assertRaisesRegex(ProviderDenied, 'member key'):
                keys.handle(request, CUSTODY_UID)
        Membership.objects.filter(pk=self.member.pk).update(status=Membership.Status.SUSPENDED)
        with self.assertRaisesRegex(ProviderDenied, 'subject unknown'):
            self.authority.handle({'operation': 'create', 'binding': self.binding()}, CUSTODY_UID)

    def test_dispatch_answers_bind_the_whole_owner_and_never_authorize_revocation(self):
        from unittest import mock
        from tenancy.models import Connector
        # docs/editions.md (R3-W4): the core with no grant class of an extension, in each edition; the commercial
        # tests check the Google and Microsoft 365 grant classes.
        dispatch_active, revocation_allowed = dispatch_callbacks(self.dispatches)
        # The first-party read families refuse without a service of their own (a fail-closed refusal).
        self.assertFalse(dispatch_active(self.owner, self.dispatch, 'connector:read:gmail.read'))
        self.assertFalse(dispatch_active(self.owner, self.dispatch, 'connector:write:gmail.send'))
        # Note: a manifest read of a kind with its own service needs that kind's active grant, which no grant
        # class gives here; and with no kind service a stored family read is refused in either edition.
        plugin = {'plugin': {'operations': {'plugin.items': {'scope': 'items.read'}}}}
        from .connector_grant_authority import STORED_FAMILIES
        family = 'connector:read:' + min(STORED_FAMILIES) + '.read'
        for kinds, capability in ((plugin, 'connector:read:plugin.items'), ({}, family)):
            with self.subTest(capability=capability), mock.patch('workspaces.connector_manifest.manifests',
                                                                  return_value=kinds):
                self.assertFalse(dispatch_active(self.owner, self.dispatch, capability))
        self.record_revocation()
        self.assertFalse(revocation_allowed(self.owner, str(uuid4()), {'handle': str(self.grant.handle),
                                                                       'grant_version': 2}))
        ConnectorGrant.objects.filter(pk=self.grant.pk).update(status=ConnectorGrant.Status.ACTIVE)
        # No `proxy-accounts` action and no `account` choice.
        self.assertEqual(authority_additions(self.dispatches), {})
        # ADR 0230: the route proxy asks by owner and generation for the current run and grant.
        proxy = proxy_callback(self.dispatches)
        # A grant class is the company's MCP server that takes a member key; every other one answers none.
        for label in ('docs', 'microsoft'):
            Connector.objects.create(organization=self.company, label=label, kind='mcp', revision=1,
                                     origin='https://mcp.example.test', path='/mcp', ca='system', audience='everyone',
                                     credential_mode=Connector.CredentialMode.PER_USER, created_by=self.member)
        ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider='microsoft',
                                      grant_version=1, account='a@contoso.test', scopes=['mail.read'])
        docs = ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider='docs',
                                             grant_version=1, account='a@example.test')
        ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider='gitlab',
                                      grant_version=1, account='a@example.test')
        self.assertEqual(proxy(self.owner, 1, 'docs', None),
                         {'dispatch': self.dispatch, 'grant': {'handle': str(docs.handle), 'grant_version': 1}})
        for owner, generation, grant_class, scope in (
                (self.owner, 2, 'docs', None), ({**self.owner, 'workspace': str(uuid4())}, 1, 'docs', None),
                (self.owner, 1, 'google', 'gmail.readonly'),
                (self.owner, 1, 'gitlab', None), (self.owner, 1, 'microsoft', 'mail.read'),
                (self.owner, 1, 'microsoft', None)):
            with self.subTest(generation=generation, grant_class=grant_class, scope=scope):
                self.assertIsNone(proxy(owner, generation, grant_class, scope))
        for field in ({'account': 'a@example.test'}, {'grant_version': 1}):  # No connection choice.
            self.assertIsNone(proxy(self.owner, 1, 'docs', None, **field))
        # ADR 0263: a host call names its dispatch; another owner or a dispatch that ended gets nothing.
        self.assertEqual(proxy(self.owner, 0, None, None, dispatch=self.dispatch),
                         {'dispatch': self.dispatch, 'grant': None})
        self.assertIsNone(proxy({**self.owner, 'workspace': str(uuid4())}, 0, None, None, dispatch=self.dispatch))
        self.assertIsNone(proxy(self.owner, 0, None, None, dispatch=str(uuid4())))
        # ADR 0260 section 6: the stored turn names a read-only dispatch to both questions.
        self.assertEqual(set(self.dispatches.active(self.dispatch)), {'owner', 'generation', 'dispatch'})
        member = Membership.objects.create(user=User.objects.create_user(username='reader', password='synthetic-test-password'),
                                           organization=self.company)
        reader = {'tenant': self.owner['tenant'], 'subject': str(member.pk), 'workspace': str(
            Workspace.objects.create(subject=member, observed_state=Workspace.State.AWAKE).pk)}
        ConnectorGrant.objects.create(organization=self.company, subject=member, provider='docs', grant_version=2)
        read_only = self.admit_bot(reader, read_only=True)
        self.assertIs(self.dispatches.active(read_only)['read_only'], True)
        self.assertIs(proxy(reader, 1, 'docs', None)['read_only'], True)
        self.assertEqual(proxy(reader, 1, None, None), {'dispatch': read_only, 'grant': None, 'read_only': True})
        # A run beside the member's open desktop (ADR 0047) reads too, as the route proxy already let it.
        member = Membership.objects.create(user=User.objects.create_user(username='viewer', password='synthetic-test-password'),
                                           organization=self.company)
        viewer = {'tenant': self.owner['tenant'], 'subject': str(member.pk), 'workspace': str(
            Workspace.objects.create(subject=member, observed_state=Workspace.State.AWAKE).pk)}
        beside = self.admit_bot(viewer, beside_desktop=True)
        self.assertEqual(self.dispatches.active(beside), {'owner': viewer, 'generation': 1, 'dispatch': beside})
        self.assertEqual(proxy(viewer, 0, None, None, dispatch=beside), {'dispatch': beside, 'grant': None})
        self.assertTrue(dispatch_active(viewer, beside, 'connector:read:web.search'))
        self.assertFalse(dispatch_active(reader, beside, 'connector:read:web.search'))
        with mock.patch('workspaces.connector_grant_authority._writes_permitted', return_value=True):
            self.assertTrue(dispatch_active(self.owner, self.dispatch, 'connector:write:tracker.create'))
            self.assertFalse(dispatch_active(reader, read_only, 'connector:write:tracker.create'))
        with mock.patch('workspaces.connector_grant_authority._writes_permitted', return_value=False):
            self.assertFalse(dispatch_active(self.owner, self.dispatch, 'connector:write:tracker.create'))
        ConnectorGrant.objects.filter(pk=docs.pk).update(status=ConnectorGrant.Status.REVOKED)
        self.assertIsNone(proxy(self.owner, 1, 'docs', None))
        # An MCP server with no credential needs only the current dispatch.
        self.assertEqual(proxy(self.owner, 1, None, None), {'dispatch': self.dispatch, 'grant': None})
        self.assertIsNone(proxy(self.owner, 2, None, None))

    def test_a_retired_or_missing_admission_store_denies_rather_than_answers(self):
        with self.assertRaises(ProviderDenied):
            self.dispatches.active('not-a-uuid')
        self.assertIsNone(self.dispatches.active(str(uuid4())))
        # No selected controller source, or a foreign locator, refuses; no local file is read.
        for controller in (None, self.controller_source(self.path.with_name('missing.db'))):
            with self.subTest(controller=controller), self.assertRaisesRegex(ProviderDenied, 'controller admission source'):
                AdmissionDispatches(self.path, controller=controller)
        source = self.controller_source(self.path)
        retired = AdmissionDispatches(self.path, controller=source)
        source.selected = False
        with self.assertRaises(ProviderDenied):
            retired.active(self.dispatch)

    def test_the_admission_query_serves_one_caller_the_same_row_the_local_view_reads(self):
        query = AdmissionQuery(self.dispatches, allowed_uid=200)
        self.assertEqual(query.handle({'action': 'dispatch', 'dispatch': self.dispatch}, 200),
                         self.dispatches.active(self.dispatch))
        self.assertIsNone(query.handle({'action': 'dispatch', 'dispatch': str(uuid4())}, 200))
        current = {'owner': self.owner, 'generation': 1, 'dispatch': self.dispatch}
        self.assertEqual(query.handle({'action': 'current', 'owner': self.owner, 'generation': 1}, 200), current)
        self.assertIsNone(query.handle({'action': 'current', 'owner': self.owner, 'generation': 2}, 200))
        with self.assertRaises(ProviderDenied):
            query.handle({'action': 'current', 'owner': {'tenant': self.owner['tenant']}, 'generation': 1}, 200)
        # ADR 0300 step 4: with a second bot turn in the generation, only a request that names a live turn
        # of this owner and generation gets an answer.
        beside = self.admit_bot(self.owner, beside_bot=True)
        self.assertIsNone(query.handle({'action': 'current', 'owner': self.owner, 'generation': 1}, 200))
        for named in (self.dispatch, beside):
            self.assertEqual(query.handle({'action': 'current', 'owner': self.owner, 'generation': 1,
                                           'dispatch': named}, 200)['dispatch'], named)
        for request in ({'dispatch': str(uuid4())}, {'dispatch': beside, 'generation': 2}):
            self.assertIsNone(query.handle({'action': 'current', 'owner': self.owner, 'generation': 1,
                                            **request}, 200))
        for request, uid in (({'action': 'dispatch', 'dispatch': self.dispatch}, 201),
                             ({'action': 'rows'}, 200), ({'action': 'dispatch', 'dispatch': 'x'}, 200)):
            with self.assertRaises(ProviderDenied):
                query.handle(request, uid)
        answers = []
        remote = RemoteDispatches('/nonexistent.sock')
        remote_rpc = lambda path, request: answers.pop(0)
        from . import connector_grant_authority
        original = connector_grant_authority.rpc
        connector_grant_authority.rpc = remote_rpc
        try:
            answers[:] = [self.dispatches.active(self.dispatch), None, {'owner': {}, 'generation': 1,
                                                                        'dispatch': str(uuid4())}]
            self.assertEqual(remote.active(self.dispatch), self.dispatches.active(self.dispatch))
            self.assertIsNone(remote.active(self.dispatch))
            with self.assertRaisesRegex(ProviderDenied, 'Invalid admission answer'):
                remote.active(self.dispatch)
            answers[:] = [current, None, {**current, 'generation': 2}, current]
            self.assertEqual(remote.current(self.owner, 1), current)
            self.assertIsNone(remote.current(self.owner, 1))
            with self.assertRaisesRegex(ProviderDenied, 'Invalid admission answer'):
                remote.current(self.owner, 1)
            with self.assertRaisesRegex(ProviderDenied, 'Invalid admission answer'):
                remote.current(self.owner, 1, beside)  # an answer for another turn than the one named
        finally:
            connector_grant_authority.rpc = original

    def test_lookup_names_the_single_active_grant_for_the_owner_or_none(self):
        # docs/editions.md (R3-W4): the core with no grant class of an extension names each provider; a request that
        # names none refuses.
        from tenancy.models import Connector
        lookup = GrantLookup(allowed_uid=0)
        self.assertTrue(lookup.handle({'action': 'ping'}, 0))
        with self.assertRaisesRegex(ProviderDenied, 'Invalid grant lookup provider'):
            lookup.handle({'action': 'grant', 'owner': self.owner}, 0)
        self.assertEqual(lookup.handle({'action': 'grant', 'owner': self.owner, 'provider': 'notes'}, 0),
                         {'handle': str(self.key.handle), 'grant_version': 2})
        # A second active grant: 'grant' names the newest. The open lookup has no other action.
        second = ConnectorGrant.objects.create(organization_id=self.owner['tenant'], subject_id=self.owner['subject'],
                                               provider='notes', grant_version=3, scopes=['read', 7],
                                               account='second@example.test', status=ConnectorGrant.Status.ACTIVE)
        with self.assertRaisesRegex(ProviderDenied, 'Invalid grant lookup request'):
            lookup.handle({'action': 'grants', 'owner': self.owner, 'provider': 'notes'}, 0)
        self.assertEqual(lookup.handle({'action': 'grant', 'owner': self.owner, 'provider': 'notes'}, 0)['grant_version'], 3)
        second.delete()
        with self.assertRaises(ProviderDenied):
            lookup.handle({'action': 'grant', 'owner': self.owner, 'provider': 'notes'}, 1)
        for owner in ({**self.owner, 'subject': str(uuid4())}, {'tenant': self.owner['tenant']}, 'x'):
            with self.subTest(owner=str(owner)[:30]):
                if isinstance(owner, dict) and len(owner) == 3:
                    self.assertIsNone(lookup.handle({'action': 'grant', 'owner': owner, 'provider': 'notes'}, 0))
                else:
                    with self.assertRaises(ProviderDenied):
                        lookup.handle({'action': 'grant', 'owner': owner, 'provider': 'notes'}, 0)
        # ADR 0064: a lookup names the provider; each provider's grant is its own.
        self.assertIsNone(lookup.handle({'action': 'grant', 'owner': self.owner, 'provider': 'tracker'}, 0))
        tracker = ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider='tracker',
                                                grant_version=1, scopes=['read_api'], account='a@b.test')
        self.assertEqual(lookup.handle({'action': 'grant', 'owner': self.owner, 'provider': 'tracker'}, 0),
                         {'handle': str(tracker.handle), 'grant_version': 1})
        self.assertEqual(lookup.handle({'action': 'grant', 'owner': self.owner, 'provider': 'notes'}, 0)['handle'],
                         str(self.key.handle))
        with self.assertRaises(ProviderDenied):
            lookup.handle({'action': 'grant', 'owner': self.owner, 'provider': 'Other Hub'}, 0)
        # R3-W4: a stored grant of a built-in provider appears not to exist, even under a company MCP server's
        # label.
        Connector.objects.create(organization=self.company, label='microsoft', kind='mcp', revision=1,
                                 origin='https://mcp.example.test', path='/mcp', ca='system', audience='everyone',
                                 credential_mode=Connector.CredentialMode.PER_USER, created_by=self.member)
        for provider in ('microsoft', 'gitlab', 'google-admin'):
            ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider=provider,
                                          grant_version=1, scopes=['mail.read'], account='a@contoso.test')
        for provider in ('google', 'microsoft', 'gitlab', 'google-admin'):
            with self.subTest(provider=provider):
                self.assertIsNone(lookup.handle({'action': 'grant', 'owner': self.owner, 'provider': provider}, 0))
        ConnectorGrant.objects.filter(pk=self.key.pk).update(status=ConnectorGrant.Status.REVOKED)
        self.assertIsNone(lookup.handle({'action': 'grant', 'owner': self.owner, 'provider': 'notes'}, 0))
        self.assertIsNotNone(lookup.handle({'action': 'grant', 'owner': self.owner, 'provider': 'tracker'}, 0))
