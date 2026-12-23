"""ADR 0155: the administrative command service through its supported interface."""
from datetime import timedelta
from unittest import mock

from django.db import transaction
from uuid import uuid4

from django.test import TestCase, override_settings
from django.utils import timezone

from . import audit_sink
from .admin_command_service import MembershipPrincipal, confirm, execute
from .admin_commands import AdminCommandError, Failure, PROPOSALS_PER_HOUR
from .role_authoring import replace_roles
from .models import AdminProposal, Membership, ModelSelection, Organization, CohortInvitation, Team, User
from unittest import skipUnless
from testing.edition_test_support import open_edition


def call(operation, **arguments):
    return {'schema': 1, 'operation': operation, 'arguments': arguments}


def applied(records):
    """The outcomes of the proposal records: the records of the kind or action that this tree makes of a proposal's
    outcome fields (``audit_sink.composed``)."""
    fields = {**dict.fromkeys(('tenant', 'member', 'proposal', 'action', 'command', 'method', 'credential', 'request'),
                              ''), 'outside': [], 'phrase': None}
    probe = audit_sink.composed('admin.proposal', fields, audit_sink.records())
    name = probe.get('kind', probe.get('action'))
    return [r['outcome'] for r in records if r.get('kind', r.get('action')) == name]


def propose(action, **arguments):
    return call('admin.propose', action=action, **arguments)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ServiceFixture(TestCase):
    def setUp(self):
        self.company = Organization.objects.create(name='Admin Co', slug='admin-co')
        self.admin = self.member('admin', Membership.Role.COMPANY_ADMIN)
        self.billing = self.member('billing', Membership.Role.BILLING_ADMIN)
        self.plain = self.member('plain')
        self.team = Team.objects.create(organization=self.company, name='Sales', revision=1)
        self.other = Organization.objects.create(name='Other Co', slug='other-co')
        self.outsider = Membership.objects.create(
            user=User.objects.create_user(username='outsider', email='out@other.example', password='x'),
            organization=self.other)
        self.give(self.outsider, Membership.Role.COMPANY_ADMIN)
        self.foreign_team = Team.objects.create(organization=self.other, name='Sales', revision=1)

    def endpoint(self, label):
        """ADR 0200: a registered model; the company has no built-in choice."""
        from .model_endpoints import register_model_endpoint
        record = register_model_endpoint(Membership.objects.get(pk=self.admin.pk), label=label, kind='openai',
                                         base_url=f'https://{label}.example.test', model=f'{label}-model',
                                         context_tokens=131072, max_output_tokens=4096)
        return record, f'endpoint:{record.pk}'

    def member(self, name, role=Membership.Role.MEMBER):
        user = User.objects.create_user(username=name, email=f'{name}@admin.example', password='x')
        member = Membership.objects.create(user=user, organization=self.company)
        if role != Membership.Role.MEMBER:
            self.give(member, role)
        return member

    def give(self, member, *roles):
        with transaction.atomic():
            replace_roles(member, sorted(roles))

    def principal(self, member):
        return MembershipPrincipal(Membership.objects.get(pk=member.pk))

    def refused(self, principal, value):
        with self.assertRaises(AdminCommandError) as caught:
            execute(principal, value)
        return caught.exception.code


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class AdminCommandServiceTests(ServiceFixture):
    def company_model_checks(self, read):
        """The open edition has no spend caps; an extension's suite gives its own checks of the company model read.
        True: the test goes on with the company prices of the open edition."""
        return True

    def test_reads_are_company_scoped(self):
        admin = self.principal(self.admin)
        subjects = {row['subject'] for row in execute(admin, call('admin.list', kind='members'))['rows']}
        self.assertEqual(subjects, {str(self.admin.pk), str(self.billing.pk), str(self.plain.pk)})
        groups = execute(admin, call('admin.list', kind='groups'))['rows']
        self.assertEqual([row['group'] for row in groups], [str(self.team.pk)])
        # A group without its own model policy follows the company catalog, and says so.
        self.assertTrue(groups[0]['models']['follows_company_catalog'])
        self.assertIs(self.refused(admin, call('admin.inspect', kind='groups', target=str(self.foreign_team.pk))),
                      Failure.NOT_FOUND)
        self.assertIs(self.refused(admin, call('admin.inspect', kind='members', target=str(self.outsider.pk))),
                      Failure.NOT_FOUND)
        self.assertIs(self.refused(admin, call('admin.inspect', kind='members', target='12345')), Failure.NOT_FOUND)

    def test_member_pages_follow_the_cursor(self):
        for index in range(105):
            self.member(f'bulk{index}')
        admin = self.principal(self.admin)
        first = execute(admin, call('admin.list', kind='members'))
        second = execute(admin, call('admin.list', kind='members', cursor=first['cursor']))
        self.assertEqual(len(first['rows']), 100)
        self.assertEqual(len(second['rows']), 8)
        self.assertNotIn('cursor', second)
        self.assertFalse({row['subject'] for row in first['rows']} & {row['subject'] for row in second['rows']})


    def test_a_pending_invitation_is_revoked_only_when_confirmed(self):
        admin = self.principal(self.admin)
        invite = execute(admin, propose('invite_members', changes={'emails': ['gone@admin.example']}))
        confirm(admin, invite['proposal'])
        invitation = CohortInvitation.objects.get()
        listed = execute(admin, call('admin.list', kind='invitations'))['rows']
        self.assertEqual([row['invitation'] for row in listed], [str(invitation.pk)])
        answer = execute(admin, propose('revoke_invitation', target=str(invitation.pk), changes={}))
        self.assertEqual(answer['preview']['target']['name'], 'gone@admin.example')
        self.assertEqual(execute(admin, call('admin.list', kind='invitations'))['rows'], listed)
        receipt, _ = confirm(admin, answer['proposal'])
        self.assertEqual((receipt['state'], receipt['outcome']['revoked']), ('applied', 'gone@admin.example'))
        self.assertEqual(execute(admin, call('admin.list', kind='invitations'))['rows'], [])
        # A revoked, unknown, or foreign invitation appears not to exist.
        for target in (str(invitation.pk), str(uuid4())):
            self.assertIs(self.refused(admin, propose('revoke_invitation', target=target, changes={})),
                          Failure.NOT_FOUND)
        self.assertIs(self.refused(self.principal(self.plain), propose('revoke_invitation', target=str(uuid4()),
                                                                       changes={})), Failure.NOT_PERMITTED)

    def test_existing_members_and_pending_invitations_are_refused(self):
        admin = self.principal(self.admin)
        for email in ('plain@admin.example', 'PLAIN@admin.example'):
            self.assertIs(self.refused(admin, propose('invite_members', changes={'emails': [email]})),
                          Failure.INVALID_ARGUMENTS)
        answer = execute(admin, propose('invite_members', changes={'emails': ['late@admin.example']}))
        other = execute(admin, propose('invite_members', changes={'emails': ['late@admin.example']}))
        confirm(admin, other['proposal'])
        receipt, issued = confirm(admin, answer['proposal'])
        self.assertEqual((receipt['state'], receipt['outcome']['failure'], issued), ('refused', 'invalid_arguments', []))
        self.assertEqual(CohortInvitation.objects.count(), 1)


    def test_expiry_role_change_and_lost_capability_refuse_confirmation(self):
        from workspaces import extensions
        admin = self.principal(self.admin)
        expired = execute(admin, propose('invite_members', changes={'emails': ['a@admin.example']}))
        explicit_now = timezone.now() + timedelta(minutes=16)
        seen_nows = []
        around = extensions.required_around

        def record_confirm_now(event, call):
            inner = around(event, call)
            if event != 'authority.write' or call.__name__ != '_confirm':
                return inner

            def wrapper(*args, **kwargs):
                seen_nows.append(kwargs['now'])
                return inner(*args, **kwargs)

            return wrapper

        with mock.patch.object(extensions, 'required_around', record_confirm_now):
            receipt, _ = confirm(admin, expired['proposal'], now=explicit_now)
            self.assertEqual(receipt['state'], 'expired')
            repeated, _ = confirm(admin, expired['proposal'])
            self.assertEqual(repeated['state'], 'expired')
        self.assertEqual(seen_nows, [explicit_now, None])
        pending = execute(admin, propose('invite_members', changes={'emails': ['b@admin.example']}))
        self.give(Membership.objects.get(pk=self.admin.pk), Membership.Role.MEMBER)
        with self.assertRaises(AdminCommandError) as caught:
            confirm(admin, pending['proposal'])
        self.assertIs(caught.exception.code, Failure.NOT_PERMITTED)
        self.assertFalse(CohortInvitation.objects.exists())

    def test_group_models_bind_the_revision(self):
        admin = self.principal(self.admin)
        _, first = self.endpoint('first')
        _, second = self.endpoint('second')
        stale = execute(admin, propose('set_group_models', target=str(self.team.pk), expected_revision=None,
                                       changes={'allowed_models': [first], 'default_model': ''}))
        fresh = execute(admin, propose('set_group_models', target=str(self.team.pk), expected_revision=None,
                                       changes={'allowed_models': sorted([first, second]),
                                                'default_model': first}))
        receipt, _ = confirm(admin, fresh['proposal'])
        self.assertEqual(receipt['outcome']['publication'], 'pending')
        refused, _ = confirm(admin, stale['proposal'])
        self.assertEqual((refused['state'], refused['outcome']['failure']), ('refused', 'stale_revision'))
        self.assertIs(self.refused(admin, propose('set_group_models', target=str(self.foreign_team.pk),
                                                  expected_revision=None,
                                                  changes={'allowed_models': [], 'default_model': ''})),
                      Failure.NOT_FOUND)
        saved = receipt['outcome']['saved_revision']
        self.assertIs(self.refused(admin, propose('set_group_models', target=str(self.team.pk), expected_revision=saved,
                                                  changes={'allowed_models': ['endpoint:nope'], 'default_model': ''})),
                      Failure.INVALID_ARGUMENTS)
        for removed in ('runtime-default', 'anthropic-direct', 'local:qwen3.8:27b-mtp-q4_K_M'):
            with self.subTest(removed=removed):
                self.assertIs(self.refused(admin, propose('set_group_models', target=str(self.team.pk),
                                                          expected_revision=saved,
                                                          changes={'allowed_models': [removed], 'default_model': ''})),
                              Failure.INVALID_ARGUMENTS)
        # Adding a new model to a group preserves carried unavailable entries without forcing removal,
        # while still refusing any newly added unavailable, removed, or cross-tenant key.
        from .model_endpoints import register_model_endpoint
        from .models import GroupModelPolicy, ModelEndpoint
        third_record, third = self.endpoint('third')
        first_record = self.company.model_endpoints.get(label='first')
        ModelEndpoint.objects.filter(pk=first_record.pk).update(enabled=False)
        inspected = execute(admin, call('admin.inspect', kind='groups', target=str(self.team.pk)))
        self.assertEqual(inspected['models']['unavailable_models'][first]['unavailable'], 'disabled')
        add_third = execute(admin, propose('set_group_models', target=str(self.team.pk), expected_revision=saved,
                                           changes={'allowed_models': sorted([first, second, third]),
                                                    'default_model': first}))
        self.assertEqual(add_third['preview']['after']['default_model'], 'first · first-model (disabled)')
        self.assertIn('first · first-model (disabled)', add_third['preview']['after']['allowed_models'])
        add_receipt, _ = confirm(admin, add_third['proposal'])
        saved = add_receipt['outcome']['saved_revision']
        self.assertEqual(sorted(GroupModelPolicy.objects.get(team=self.team, revision=saved).allowed_models),
                         sorted([first, second, third]))
        # Cross-tenant or uncarried disabled keys are still refused when added.
        foreign_ep = register_model_endpoint(
            Membership.objects.get(pk=self.outsider.pk), label='foreign', kind='openai',
            base_url='https://foreign.example.test', model='foreign-model',
            context_tokens=131072, max_output_tokens=4096)
        fourth_disabled = register_model_endpoint(
            Membership.objects.get(pk=self.admin.pk), label='fourth', kind='openai',
            base_url='https://fourth.example.test', model='fourth-model',
            context_tokens=131072, max_output_tokens=4096)
        ModelEndpoint.objects.filter(pk=fourth_disabled.pk).update(enabled=False)
        for bad_new in (f'endpoint:{foreign_ep.pk}', f'endpoint:{fourth_disabled.pk}', 'endpoint:nope'):
            self.assertIs(self.refused(admin, propose('set_group_models', target=str(self.team.pk),
                                                      expected_revision=saved,
                                                      changes={'allowed_models': sorted([first, second, bad_new]),
                                                               'default_model': ''})),
                          Failure.INVALID_ARGUMENTS)

    def test_company_model_selection(self):
        admin = self.principal(self.admin)
        record, key = self.endpoint('luna')
        read = execute(admin, call('admin.inspect', kind='company_model'))
        self.assertEqual(read['current'], {'key': '', 'label': 'No model'})
        for removed in ('anthropic-direct', 'local', 'default'):
            with self.subTest(removed=removed):
                self.assertIs(self.refused(admin, propose('set_company_model', expected_revision=None,
                                                          changes={'transport': removed})),
                              Failure.INVALID_ARGUMENTS)
        answer = execute(admin, propose('set_company_model', expected_revision=None,
                                        changes={'transport': 'endpoint', 'endpoint': str(record.pk)}))
        self.assertEqual(answer['preview']['before']['model'], 'No model')
        self.assertEqual(answer['preview']['after']['model'], 'luna · luna-model')
        receipt, _ = confirm(admin, answer['proposal'])
        self.assertEqual(receipt['state'], 'applied')
        self.assertEqual(ModelSelection.objects.get(organization=self.company).endpoint, record)
        read = execute(admin, call('admin.inspect', kind='company_model'))
        self.assertEqual(read['current'], {'key': key, 'label': 'luna · luna-model'})
        # Bedrock / OpenAI-compatible model proposal with optional inline key entry, plus model enable/disable.
        from django.core.exceptions import ValidationError
        from .admin_command_service import KeyInputRefused
        from .models import ModelEndpoint, ModelEndpointTest
        bedrock_url = 'https://bedrock-runtime.us-east-2.amazonaws.com/openai/v1'
        with override_settings(MODEL_PROVIDER_KEYS_ENABLED=True, MODEL_PROVIDER_CUSTODY_SOCKET='/synthetic/custody'), \
                mock.patch('tenancy.model_provider_keys.custody', return_value={'ok': True}):
            from .model_provider_keys import register_key
            other_openai_key = register_key(
                Membership.objects.get(pk=self.admin.pk), 'sk-existing-other',
                provider_workspace='Other', key_id='Other', provider='openai', name='Existing OpenAI Compat')
            bedrock = execute(admin, propose('add_model', changes={
                'provider': 'openai_compatible', 'base_url': bedrock_url, 'model': 'global.amazon.ergo-1.0',
                'name': 'Amazon Ergo 1.0', 'context_tokens': 1_000_000, 'max_output_tokens': 32_768}))
            self.assertEqual(bedrock['preview']['after']['base_url'], bedrock_url)
            self.assertEqual(bedrock['preview']['key_entry'], {
                'provider': 'openai', 'provider_label': 'OpenAI-compatible key',
                'suggested_name': 'AWS Bedrock', 'required': False})
            # Invalid key input keeps the proposal pending for retry.
            with self.assertRaises(KeyInputRefused):
                confirm(admin, bedrock['proposal'], key_input={'secret': 'bad key with spaces', 'name': ''})
            self.assertEqual(
                AdminProposal.objects.filter(organization=self.company, action='add_model').latest('created_at').state,
                AdminProposal.State.PENDING)
            # Audit refusal, discarded/stale proposals, and rollback paths never leave an active inline key behind.
            from .admin_command_service import discard
            from .models import ModelKey, ModelProviderKey
            from workspaces.errors import ProviderDenied
            with mock.patch('tenancy.model_provider_keys.custody', return_value={'ok': True}) as custody_mock, \
                    mock.patch.object(audit_sink, 'emit', side_effect=audit_sink.AuditUnavailable('full')):
                with self.assertRaises(AdminCommandError) as ctx:
                    confirm(admin, bedrock['proposal'],
                            key_input={'secret': 'bbbb-bbbb-bbbb-bbbb-bbbb', 'name': 'No Audit Key'})
                self.assertIs(ctx.exception.code, Failure.AUDIT_UNAVAILABLE)
            custody_mock.assert_not_called()
            self.assertFalse(ModelKey.objects.filter(organization=self.company, name='No Audit Key').exists())
            discarded = execute(admin, propose('add_model', changes={
                'provider': 'openai_compatible', 'base_url': bedrock_url, 'model': 'global.amazon.ergo-discard',
                'name': 'Amazon Ergo Discard', 'context_tokens': 1_000_000, 'max_output_tokens': 32_768}))
            discard(admin, discarded['proposal'])
            with mock.patch('tenancy.model_provider_keys.custody', return_value={'ok': True}) as custody_mock:
                discard_receipt, _ = confirm(
                    admin, discarded['proposal'],
                    key_input={'secret': 'bbbb-bbbb-bbbb-bbbb-bbbb', 'name': 'Discarded Key'})
            self.assertEqual((discard_receipt['state'], discard_receipt['outcome'].get('discarded')), ('expired', True))
            custody_mock.assert_not_called()
            self.assertFalse(ModelKey.objects.filter(organization=self.company, name='Discarded Key').exists())
            deny_records = []
            with mock.patch.object(audit_sink, 'emit', side_effect=lambda rec, **_: deny_records.append(rec)), \
                    mock.patch('tenancy.model_provider_keys.custody', side_effect=ProviderDenied('denied')):
                with self.assertRaises(KeyInputRefused):
                    confirm(admin, bedrock['proposal'],
                            key_input={'secret': 'bbbb-bbbb-bbbb-bbbb-bbbb', 'name': 'Denied Custody Key'})
            self.assertEqual([r['outcome'] for r in deny_records], ['reserved', 'failed'])
            self.assertEqual(
                AdminProposal.objects.get(organization=self.company, action='add_model',
                                          arguments__changes__name='Amazon Ergo 1.0').state,
                AdminProposal.State.PENDING)
            self.assertFalse(ModelKey.objects.filter(organization=self.company, name='Denied Custody Key').exists())
            rollback_prop = execute(admin, propose('add_model', changes={
                'provider': 'openai_compatible', 'base_url': bedrock_url, 'model': 'global.amazon.ergo-rb',
                'name': 'Amazon Ergo Rollback', 'context_tokens': 1_000_000, 'max_output_tokens': 32_768}))
            with mock.patch('tenancy.model_provider_keys.custody', return_value={'ok': True}) as custody_mock, \
                    mock.patch('tenancy.model_endpoints.register_model_endpoint', side_effect=ValidationError('boom')):
                rb_receipt, _ = confirm(
                    admin, rollback_prop['proposal'],
                    key_input={'secret': 'bbbb-bbbb-bbbb-bbbb-bbbb', 'name': 'Rollback Key'})
            self.assertEqual(rb_receipt['state'], 'refused')
            self.assertEqual([c.args[0]['action'] for c in custody_mock.call_args_list], ['create', 'retire'])
            self.assertFalse(ModelKey.all_objects.filter(organization=self.company, name='Rollback Key').exists())
            self.assertFalse(ModelProviderKey.objects.filter(
                organization=self.company, key_id='Rollback Key').exists())
            uncertain_prop = execute(admin, propose('add_model', changes={
                'provider': 'openai_compatible', 'base_url': bedrock_url, 'model': 'global.amazon.ergo-unc',
                'name': 'Amazon Ergo Uncertain', 'context_tokens': 1_000_000, 'max_output_tokens': 32_768}))
            uncertain_records = []
            def custody_fail_retire(payload):
                if payload['action'] == 'retire':
                    raise ProviderDenied('retire failed')
                return {'ok': True}
            with mock.patch.object(audit_sink, 'emit', side_effect=lambda rec, **_: uncertain_records.append(rec)), \
                    mock.patch('tenancy.model_provider_keys.custody', side_effect=custody_fail_retire), \
                    mock.patch('tenancy.model_endpoints.register_model_endpoint', side_effect=ValidationError('boom')):
                unc_receipt, _ = confirm(
                    admin, uncertain_prop['proposal'],
                    key_input={'secret': 'bbbb-bbbb-bbbb-bbbb-bbbb', 'name': 'Uncertain Retire Key'})
            self.assertEqual((unc_receipt['state'], unc_receipt['outcome']),
                             ('refused', {'failure': 'unknown_outcome'}))
            self.assertEqual([r['outcome'] for r in uncertain_records], ['reserved', 'unknown'])
            self.assertEqual(ModelProviderKey.objects.filter(
                organization=self.company, key_id='Uncertain Retire Key',
                state=ModelProviderKey.State.RETIRING).count(), 1)
            self.assertFalse(ModelKey.objects.filter(organization=self.company, name='Uncertain Retire Key').exists())
            create_fail_handles = []
            def custody_oserror_both(payload):
                if payload['action'] == 'create':
                    create_fail_handles.append(payload['handle'])
                    raise OSError('lost create reply')
                raise OSError('lost retire reply')
            oserror_prop = execute(admin, propose('add_model', changes={
                'provider': 'openai_compatible', 'base_url': bedrock_url, 'model': 'global.amazon.ergo-oserr',
                'name': 'Amazon Ergo OSErr', 'context_tokens': 1_000_000, 'max_output_tokens': 32_768}))
            oserr_records = []
            with mock.patch.object(audit_sink, 'emit', side_effect=lambda rec, **_: oserr_records.append(rec)), \
                    mock.patch('tenancy.model_provider_keys.custody', side_effect=custody_oserror_both):
                oserr_receipt, _ = confirm(
                    admin, oserror_prop['proposal'],
                    key_input={'secret': 'bbbb-bbbb-bbbb-bbbb-bbbb', 'name': 'Lost Create Key'})
            self.assertEqual((oserr_receipt['state'], oserr_receipt['outcome']),
                             ('refused', {'failure': 'unknown_outcome'}))
            self.assertEqual([r['outcome'] for r in oserr_records], ['reserved', 'unknown'])
            persisted_retiring = ModelProviderKey.objects.get(
                organization=self.company, key_id='Lost Create Key', state=ModelProviderKey.State.RETIRING)
            self.assertEqual(str(persisted_retiring.handle), create_fail_handles[0])
            self.assertFalse(ModelKey.objects.filter(organization=self.company, name='Lost Create Key').exists())
            retired_on_oserr_calls = []
            def custody_oserror_create_retired(payload):
                retired_on_oserr_calls.append((payload['action'], payload['handle']))
                if payload['action'] == 'create':
                    raise OSError('lost create reply')
                return {'ok': True}
            oserr_ret_prop = execute(admin, propose('add_model', changes={
                'provider': 'openai_compatible', 'base_url': bedrock_url, 'model': 'global.amazon.ergo-oserr-ret',
                'name': 'Amazon Ergo OSErrRet', 'context_tokens': 1_000_000, 'max_output_tokens': 32_768}))
            with mock.patch('tenancy.model_provider_keys.custody', side_effect=custody_oserror_create_retired):
                oserr_ret_receipt, _ = confirm(
                    admin, oserr_ret_prop['proposal'],
                    key_input={'secret': 'bbbb-bbbb-bbbb-bbbb-bbbb', 'name': 'Lost Create Retired Key'})
            self.assertEqual((oserr_ret_receipt['state'], oserr_ret_receipt['outcome']),
                             ('refused', {'failure': 'unknown_outcome'}))
            self.assertEqual([a for a, _ in retired_on_oserr_calls], ['create', 'retire'])
            self.assertEqual(retired_on_oserr_calls[0][1], retired_on_oserr_calls[1][1])
            self.assertFalse(ModelProviderKey.objects.filter(
                organization=self.company, key_id='Lost Create Retired Key').exists())
            applied_bedrock, _ = confirm(admin, bedrock['proposal'],
                                         key_input={'secret': 'aaaa-aaaa-aaaa-aaaa-aaaa', 'name': ''})
            self.assertEqual((applied_bedrock['state'], applied_bedrock['outcome']['key_name']), ('applied', 'AWS Bedrock'))
            stored_proposal = AdminProposal.objects.filter(
                organization=self.company, action='add_model').latest('created_at')
            self.assertNotIn('aaaa-aaaa-aaaa-aaaa-aaaa', str(stored_proposal.arguments) + str(stored_proposal.preview) + str(stored_proposal.outcome))
            ergo = ModelEndpoint.objects.get(pk=applied_bedrock['outcome']['endpoint'])
            self.assertEqual((ergo.kind, ergo.base_url, ergo.enabled, ergo.key.named_key.name),
                             ('openai', bedrock_url, False, 'AWS Bedrock'))
            self.assertNotEqual(ergo.key.named_key_id, other_openai_key.named_key_id)
            # Enabling tests the connection first; failure marks the proposal refused, success enables + records test.
            failed_enable = execute(admin, propose('set_model_status', target=str(ergo.pk),
                                                   expected_revision=ergo.revision, changes={'enabled': True}))
            with mock.patch('tenancy.model_endpoints.validated_probe', side_effect=OSError('socket closed')):
                with self.assertRaises(AdminCommandError) as ctx:
                    confirm(admin, failed_enable['proposal'])
                self.assertIs(ctx.exception.code, Failure.UNAVAILABLE)
            with mock.patch('tenancy.model_endpoints.validated_probe', side_effect=ValidationError('Unreachable.')):
                refused_enable, _ = confirm(admin, failed_enable['proposal'])
            self.assertEqual(refused_enable['state'], 'refused')
            self.assertFalse(ModelEndpoint.objects.filter(organization=self.company, label='Amazon Ergo 1.0').order_by('-revision').first().enabled)
            ok_enable = execute(admin, propose('set_model_status', target=str(ergo.pk),
                                               expected_revision=ergo.revision, changes={'enabled': True}))
            with mock.patch('tenancy.model_endpoints.validated_probe',
                            return_value={'outcome': 'reachable', 'server_version': '', 'model_digest': '', 'model_path': ''}):
                enabled_receipt, _ = confirm(admin, ok_enable['proposal'])
            self.assertEqual((enabled_receipt['state'], enabled_receipt['outcome']['enabled']), ('applied', True))
            ergo_v2 = ModelEndpoint.objects.get(pk=enabled_receipt['outcome']['endpoint'])
            self.assertTrue(ergo_v2.enabled)
            self.assertEqual(ModelEndpointTest.objects.filter(endpoint=ergo_v2, outcome='reachable').count(), 1)
            disable_prop = execute(admin, propose('set_model_status', target=str(ergo_v2.pk),
                                                  expected_revision=ergo_v2.revision, changes={'enabled': False}))
            from .admin_command_service import _confirm
            with mock.patch('tenancy.admin_command_service._confirm', wraps=_confirm) as confirm_spy:
                disabled_receipt, _ = confirm(admin, disable_prop['proposal'])
            self.assertIsNone(confirm_spy.call_args.kwargs['now'])
            self.assertEqual((disabled_receipt['state'], disabled_receipt['outcome']['enabled']), ('applied', False))
            stale_prop = execute(admin, propose('add_model', changes={
                'provider': 'openai_compatible', 'base_url': bedrock_url, 'model': 'global.amazon.ergo-stale',
                'name': 'Amazon Ergo Stale', 'context_tokens': 1_000_000, 'max_output_tokens': 32_768}))
            from .model_endpoints import register_model_endpoint
            register_model_endpoint(
                self.admin, label='Amazon Ergo Stale', kind=ModelEndpoint.Kind.OPENAI,
                base_url=bedrock_url, model='global.amazon.ergo-other', context_tokens=128_000,
                max_output_tokens=8_192, use_key=False, enabled=False)
            with mock.patch('tenancy.model_provider_keys.custody', return_value={'ok': True}) as custody_mock:
                stale_receipt, _ = confirm(
                    admin, stale_prop['proposal'],
                    key_input={'secret': 'bbbb-bbbb-bbbb-bbbb-bbbb', 'name': 'Stale Key'})
            self.assertEqual(stale_receipt['state'], 'refused')
            custody_mock.assert_not_called()
            self.assertFalse(ModelKey.all_objects.filter(organization=self.company, name='Stale Key').exists())
        if not self.company_model_checks(read):
            return
        # docs/editions.md owner decision of 2026-11-25: Community has no list price and no spend caps. A company
        # administrator sets the company's own price, and only then a model has a cost tier and a run an estimate.
        from .assistant_routines import cost_estimate
        from .bot_model import company_tiers
        from .company_prices import prices
        self.endpoint('sol')
        self.assertIsNone(cost_estimate(self.company)['estimate_micro_usd'])
        self.assertEqual(company_tiers(self.company, prices(self.company)), {'luna-model': '', 'sol-model': ''})
        self.assertIs(self.refused(self.principal(self.plain), propose(
            'set_model_rate', expected_revision=None, changes={'model': 'luna-model', 'rates': None, 'reason': 'r'})),
            Failure.NOT_PERMITTED)
        luna = {'input': 1_000_000, 'output': 5_000_000, 'cache_read': 0, 'cache_write': 0}
        sol = {**luna, 'input': 4_000_000, 'output': 20_000_000}
        # Before the first price the revision is 0, as the tool schema says ("0 if none").
        revision = 0
        for model, rates in (('luna-model', luna), ('sol-model', sol)):
            price = execute(admin, propose('set_model_rate', expected_revision=revision,
                                           changes={'model': model, 'rates': rates, 'reason': 'Provider price'}))
            self.assertEqual((price['preview']['capability'], price['preview']['after']['rates']), ('models.manage', rates))
            self.assertEqual(confirm(admin, price['proposal'])[0]['state'], 'applied')
            revision = execute(admin, call('admin.inspect', kind='company_model'))['model_prices']['revision']
        self.assertEqual(read['model_prices'], {'revision': 0, 'rates': {},
                                                'unit': 'micro_usd per million tokens; 1,000,000 is 1 US dollar'})
        company = Organization.objects.get(pk=self.company.pk)
        self.assertEqual((revision, prices(company)), (2, {'luna-model': luna, 'sol-model': sol}))
        self.assertEqual(company_tiers(company, prices(company)), {'luna-model': '$', 'sol-model': '$$$$'})
        # 4 steps x (12,000 input x $1 + 600 output x $5) per million tokens = $0.06.
        self.assertEqual(cost_estimate(company)['estimate_micro_usd'], 60_000)
        self.assertIs(self.refused(admin, propose('set_model_rate', expected_revision=1, changes={
            'model': 'luna-model', 'rates': None, 'reason': 'r'})), Failure.STALE_REVISION)
        removal = execute(admin, propose('set_model_rate', expected_revision=2,
                                         changes={'model': 'luna-model', 'rates': None, 'reason': 'No price'}))
        self.assertEqual(removal['preview']['consequence'], 'The model returns to no price, so it shows no cost tier.')
        confirm(admin, removal['proposal'])
        self.assertEqual(prices(Organization.objects.get(pk=self.company.pk)), {'sol-model': sol})
        # ADR 0310: interactive model tuning read and proposal confirmation through the closed command service.
        from types import SimpleNamespace
        from .admin_command_service import access_summary
        from .admin_commands import Adapter
        from .models import ModelEndpoint
        foreign_ep = ModelEndpoint.objects.create(
            organization=self.other, label='foreign-m', kind=ModelEndpoint.Kind.OPENAI,
            base_url='https://api.openai.com', model='gpt-5', context_tokens=262144, max_output_tokens=16384,
            enabled=True, revision=1, created_by=self.outsider)
        fake_test = SimpleNamespace(
            outcome='reachable',
            generation={'status': 'passed', 'message': 'Completed 4 tuning probes: 1 setting change recommended.',
                        'tuning': {'status': 'completed', 'message': 'Completed 4 tuning probes: 1 setting change recommended.',
                                   'rounds_run': 4, 'elapsed_ms': 900,
                                   'probes': [{'id': 'tool_discipline', 'label': 'Tool use', 'status': 'passed',
                                               'elapsed_ms': 200, 'detail': 'ok'}],
                                   'recommendations': [{'field': 'strict_tool_rules', 'current': True,
                                                        'recommended': False, 'changed': True, 'reason': 'Passed.'}],
                                   'advisories': []}})
        with mock.patch('tenancy.model_endpoint_tuning.tune_model_endpoint', return_value=fake_test) as tuned_mock:
            tuned_read = execute(admin, call('admin.inspect', kind='model_tuning', target=str(record.pk)))
        tuned_mock.assert_called_once()
        self.assertEqual((tuned_read['kind'], tuned_read['endpoint'], tuned_read['revision'], tuned_read['status']),
                         ('model_tuning', str(record.pk), record.revision, 'completed'))
        self.assertNotIn('base_url', tuned_read)
        self.assertNotIn('key', tuned_read)
        # Missing and foreign endpoints answer identically with no wire_detail.
        for missing_id in (str(uuid4()), str(foreign_ep.pk)):
            with self.assertRaises(AdminCommandError) as caught:
                execute(admin, call('admin.inspect', kind='model_tuning', target=missing_id))
            self.assertEqual((caught.exception.code, caught.exception.wire_detail), (Failure.NOT_FOUND, None))
            with self.assertRaises(AdminCommandError) as caught:
                execute(admin, propose('apply_model_tuning', target=missing_id, expected_revision=1,
                                       changes={'strict_tool_rules': False}))
            self.assertEqual((caught.exception.code, caught.exception.wire_detail), (Failure.NOT_FOUND, None))
        # Plain member and scheduled routines are refused; routine summary omits model_tuning.
        self.assertIs(self.refused(self.principal(self.plain),
                                   call('admin.inspect', kind='model_tuning', target=str(record.pk))),
                      Failure.NOT_PERMITTED)
        routine = MembershipPrincipal(Membership.objects.get(pk=self.admin.pk), adapter=Adapter.ROUTINE)
        self.assertNotIn('model_tuning', access_summary(routine)['reads'])
        self.assertIs(self.refused(routine, call('admin.inspect', kind='model_tuning', target=str(record.pk))),
                      Failure.NOT_PERMITTED)
        # Disabled model is refused before invoking tuning probes.
        from .model_endpoints import register_model_endpoint
        disabled_ep = register_model_endpoint(
            Membership.objects.get(pk=self.admin.pk), label='off-model', kind='openai',
            base_url='https://off.example.test', model='gpt-5', context_tokens=262144, max_output_tokens=16384,
            enabled=False)
        self.assertIs(self.refused(admin, call('admin.inspect', kind='model_tuning', target=str(disabled_ep.pk))),
                      Failure.INVALID_ARGUMENTS)
        # Propose and confirm ergonomic tuning changes, creating a new ModelEndpoint revision.
        proposed = execute(admin, propose('apply_model_tuning', target=str(record.pk), expected_revision=record.revision,
                                          changes={'strict_tool_rules': False, 'check_ending': True,
                                                   'skill_list': 'matches'}))
        self.assertEqual(proposed['preview']['before'],
                         {'strict_tool_rules': True, 'check_ending': False, 'skill_list': 'described'})
        self.assertEqual(proposed['preview']['after'],
                         {'strict_tool_rules': False, 'check_ending': True, 'skill_list': 'matches'})
        receipt, _ = confirm(admin, proposed['proposal'])
        self.assertEqual(receipt['state'], 'applied', receipt)
        self.assertEqual(receipt['outcome']['publication'], 'next_turn')
        self.assertGreater(receipt['outcome']['saved_revision'], record.revision)
        updated = ModelEndpoint.objects.get(pk=receipt['outcome']['endpoint'])
        self.assertEqual((updated.strict_tool_rules, updated.check_ending, updated.skill_list),
                         (False, True, 'matches'))
        # Superseded endpoint revision is refused as stale, and a no-op proposal is refused.
        self.assertIs(self.refused(admin, propose('apply_model_tuning', target=str(record.pk),
                                                  expected_revision=record.revision,
                                                  changes={'strict_tool_rules': True})),
                      Failure.STALE_REVISION)
        self.assertIs(self.refused(admin, propose('apply_model_tuning', target=str(updated.pk),
                                                  expected_revision=updated.revision,
                                                  changes={'strict_tool_rules': False})),
                      Failure.INVALID_ARGUMENTS)
        # set_model_limits checks platform bounds, cross-tenant hiding, self-hosted warnings, and batch confirm.
        from .model_access import save as save_model_access
        from .model_endpoints import record_test, revise_model_endpoint
        from .model_selection import current_model_selection, select_model
        claude_ep = register_model_endpoint(
            Membership.objects.get(pk=self.admin.pk), label='haiku-3', kind='openai',
            base_url='https://off.example.test', model='claude-3-haiku-20240307',
            context_tokens=65_536, max_output_tokens=2_048, use_key=False, enabled=False)
        ollama_ep = register_model_endpoint(
            Membership.objects.get(pk=self.admin.pk), label='local-ollama', kind='ollama',
            base_url='http://10.0.0.5:11434', model='custom-model',
            context_tokens=32_768, max_output_tokens=4_096, enabled=True)
        record_test(Membership.objects.get(pk=self.admin.pk), ollama_ep, {
            'outcome': 'reachable', 'server_version': '0.6.0', 'model_digest': 'sha256:ollama-1', 'model_path': '',
        })
        select_model(Membership.objects.get(pk=self.admin.pk),
                     transport=ModelSelection.Transport.ENDPOINT, endpoint=ollama_ep.pk)
        self.assertIs(self.refused(admin, propose('set_model_limits', changes={'models': [
            {'endpoint': str(claude_ep.pk), 'expected_revision': claude_ep.revision, 'max_output_tokens': 65_536}]})),
            Failure.INVALID_ARGUMENTS)
        for missing_id in (str(uuid4()), str(foreign_ep.pk)):
            with self.assertRaises(AdminCommandError) as caught:
                execute(admin, propose('set_model_limits', changes={'models': [
                    {'endpoint': missing_id, 'expected_revision': 1, 'context_tokens': 65_536}]}))
            self.assertEqual((caught.exception.code, caught.exception.wire_detail), (Failure.NOT_FOUND, None))
        self.assertIs(self.refused(admin, propose('set_model_limits', changes={'models': [
            {'endpoint': str(claude_ep.pk), 'expected_revision': claude_ep.revision, 'context_tokens': 65_536}]})),
            Failure.INVALID_ARGUMENTS)
        self.assertIs(self.refused(admin, propose('set_model_limits', changes={'models': [
            {'endpoint': str(claude_ep.pk), 'expected_revision': 999, 'context_tokens': 200_000}]})),
            Failure.STALE_REVISION)
        llama_ep = register_model_endpoint(
            Membership.objects.get(pk=self.admin.pk), label='local-llama', kind='llama-server',
            base_url='http://10.0.0.6:8080', model='llama-custom',
            context_tokens=32_768, max_output_tokens=4_096, enabled=True)
        record_test(Membership.objects.get(pk=self.admin.pk), llama_ep, {
            'outcome': 'reachable', 'server_version': 'b5000', 'model_digest': '', 'model_path': '',
        })
        select_model(Membership.objects.get(pk=self.admin.pk),
                     transport=ModelSelection.Transport.ENDPOINT, endpoint=llama_ep.pk)
        batch = execute(admin, propose('set_model_limits', changes={'models': [
            {'endpoint': str(claude_ep.pk), 'expected_revision': claude_ep.revision,
             'context_tokens': 500_000, 'max_output_tokens': 8_192},
            {'endpoint': str(ollama_ep.pk), 'expected_revision': ollama_ep.revision,
             'context_tokens': 131_072, 'max_output_tokens': 16_384},
            {'endpoint': str(llama_ep.pk), 'expected_revision': llama_ep.revision,
             'context_tokens': 65_536, 'max_output_tokens': 8_192},
            {'endpoint': str(disabled_ep.pk), 'expected_revision': disabled_ep.revision,
             'context_tokens': disabled_ep.context_tokens},
        ]}))
        self.assertIn('server’s configured maximum', batch['preview']['warning'])
        self.assertEqual(len(batch['preview']['after']['models']), 3)
        revise_model_endpoint(Membership.objects.get(pk=self.admin.pk), disabled_ep, kind=disabled_ep.kind,
                              base_url=disabled_ep.base_url, model=disabled_ep.model,
                              context_tokens=disabled_ep.context_tokens, max_output_tokens=disabled_ep.max_output_tokens,
                              use_key=False, enabled=False)
        receipt, _ = confirm(admin, batch['proposal'])
        self.assertEqual(receipt['state'], 'applied', receipt)
        self.assertEqual(receipt['outcome']['publication'], 'next_turn')
        self.assertEqual(len(receipt['outcome']['endpoints']), 3)
        updated_claude = ModelEndpoint.objects.get(pk=receipt['outcome']['endpoints'][0]['endpoint'])
        updated_ollama = ModelEndpoint.objects.get(pk=receipt['outcome']['endpoints'][1]['endpoint'])
        updated_llama = ModelEndpoint.objects.get(pk=receipt['outcome']['endpoints'][2]['endpoint'])
        self.assertEqual((updated_claude.context_tokens, updated_claude.max_output_tokens), (500_000, 8_192))
        self.assertEqual((updated_ollama.context_tokens, updated_ollama.max_output_tokens), (131_072, 16_384))
        self.assertEqual((updated_llama.context_tokens, updated_llama.max_output_tokens), (65_536, 8_192))
        self.assertTrue(updated_ollama.tests.filter(outcome='reachable').exists())
        self.assertTrue(updated_llama.tests.filter(outcome='reachable').exists())
        self.assertEqual(current_model_selection(Organization.objects.get(pk=self.company.pk)).endpoint_id,
                         updated_llama.pk)
        restricted = execute(admin, propose('set_model_limits', changes={'models': [
            {'endpoint': str(updated_claude.pk), 'expected_revision': updated_claude.revision,
             'max_output_tokens': 2_048}]}))
        security = self.member('limits-security', Membership.Role.SECURITY_ADMIN)
        save_model_access(Membership.objects.get(pk=security.pk), expected_revision=None,
                          allowed_models=[], allowed_origins=None)
        refused_receipt, _ = confirm(admin, restricted['proposal'])
        self.assertEqual((refused_receipt['state'], refused_receipt['outcome']['failure']), ('refused', 'not_permitted'))


    def test_proposals_are_rate_limited(self):
        admin = self.principal(self.admin)
        for index in range(PROPOSALS_PER_HOUR):
            execute(admin, propose('invite_members', changes={'emails': [f'r{index}@admin.example']}))
        self.assertIs(self.refused(admin, propose('invite_members', changes={'emails': ['over@admin.example']})),
                      Failure.RATE_LIMITED)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class SecondScopePeopleAndGroupTests(ServiceFixture):
    """ADR 0155 second scope: member status, roles, and groups."""

    def setUp(self):
        super().setUp()
        self.security = self.member('security', Membership.Role.SECURITY_ADMIN)


    def test_a_failing_suspension_follow_up_keeps_the_succeeded_audit(self):
        """The follow-up runs after commit; its failure never skips the exact outcome."""
        admin = self.principal(self.admin)
        answer = execute(admin, propose('set_member_status', target=str(self.plain.pk), changes={'status': 'suspended'}))
        records = []
        with mock.patch.object(audit_sink, 'emit', side_effect=lambda record, **_: records.append(record)), \
                mock.patch('tenancy.alert_views.end_alerts', side_effect=RuntimeError('notifier')), \
                mock.patch('tenancy.inbound_apps.stop_member_apps', side_effect=RuntimeError('host')) as stop:
            with self.captureOnCommitCallbacks(execute=True):
                receipt, _ = confirm(admin, answer['proposal'])
        self.assertEqual(receipt['state'], 'applied')
        stop.assert_called_once()
        self.assertEqual(applied(records), ['reserved', 'succeeded'])

    def test_unconfirmed_app_stops_after_suspension_are_reported(self):
        from .member_status import suspended
        with mock.patch('tenancy.alert_views.end_alerts'), \
                mock.patch('tenancy.inbound_apps.stop_member_apps', return_value=['app-1']), \
                mock.patch('builtins.print') as printed:
            self.assertEqual(suspended(self.plain), ['app-1'])
        printed.assert_called_once_with('Suspended member app stop unconfirmed: count=1', flush=True)

    def test_member_status_keeps_the_people_page_protections(self):
        admin = self.principal(self.admin)
        for target, code in ((self.admin, Failure.NOT_PERMITTED), (self.security, Failure.NOT_PERMITTED),
                             (self.outsider, Failure.NOT_FOUND)):
            with self.subTest(target=target.user.username):
                self.assertIs(self.refused(admin, propose('set_member_status', target=str(target.pk),
                                                          changes={'status': 'suspended'})), code)


    def test_a_company_admin_cannot_change_group_membership(self):
        admin = self.principal(self.admin)
        # Refused when proposed, so the administrator never opens a review page that cannot apply.
        with self.assertRaises(AdminCommandError) as caught:
            execute(admin, propose('save_group', expected_revision=None,
                                   changes={'name': 'Sales two', 'add': [str(self.plain.pk)]}))
        self.assertEqual(caught.exception.code, Failure.NOT_PERMITTED)
        self.assertIn('Security administrator', str(caught.exception))
        self.assertFalse(AdminProposal.objects.exists())
        # A group with no members is not a membership change.
        execute(admin, propose('save_group', expected_revision=None, changes={'name': 'Sales two', 'add': []}))


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class SecondScopeCatalogTests(ServiceFixture):
    """ADR 0155 second scope: connectors, plugins, and skills."""

    def discovery_checks(self, admin, read):
        """A connector read or proposal of an extension is a member of the enums of that extension only, so the open
        edition refuses an undeclared one as an unknown operation. An extension's suite gives its own checks."""
        for value in (call('admin.inspect', kind='not_declared', target=str(uuid4())),
                      propose('not_declared', target='docs', expected_revision=self.connector.revision, changes={})):
            with self.assertRaises(AdminCommandError) as caught:
                execute(admin, value)
            self.assertEqual(caught.exception.code, Failure.UNKNOWN_OPERATION)

    def setUp(self):
        super().setUp()
        from .connector_endpoints import register_connector
        from .models import CompanyPlugin, TenantSkillRevision
        admin = Membership.objects.get(pk=self.admin.pk)
        self.connector = register_connector(admin, label='docs', kind='mcp', origin='https://mcp.example.test',
                                            credential_mode='none', enabled=False)
        from .company_plugins import plugin_digest
        from .test_company_plugins import FILES, TOOL
        self.plugin = CompanyPlugin.objects.create(
            organization=self.company, revision=1, name='lint-report', description='Lint', scan_verdict='safe',
            scanner_version='1', digest=plugin_digest(FILES), files=FILES, tools=[TOOL], hooks=[], audience='everyone',
            enabled=True, created_by=admin)
        # A bare row: staging and verification have their own tests; this checks the assistant's wiring.
        self.skill, = TenantSkillRevision.objects.bulk_create([TenantSkillRevision(
            organization=self.company, name='team-guide', revision=1, description='Guide', identifier='x',
            source='text', trust_level='tenant', scan_verdict='safe', digest='b' * 64, files={'SKILL.md': '# g'},
            source_scope='company', source_id='x', source_digest='c' * 64, created_by=admin, audience='everyone',
            state=TenantSkillRevision.State.VERIFIED)])

    def test_catalog_reads(self):
        admin = self.principal(self.admin)
        self.assertEqual(execute(admin, call('admin.list', kind='connectors'))['rows'][0]['label'], 'docs')
        self.assertEqual(execute(admin, call('admin.list', kind='plugins'))['rows'][0]['audience_names'], ['Everyone'])
        self.assertEqual(execute(admin, call('admin.list', kind='skills'))['rows'][0]['state'], 'verified')
        self.assertIs(self.refused(self.principal(self.plain), call('admin.list', kind='connectors')),
                      Failure.NOT_PERMITTED)
        read = call('admin.inspect', kind='connector', target='docs')
        self.discovery_checks(admin, read)

    def test_a_connector_is_enabled_for_one_group_and_keeps_its_other_fields(self):
        from .connector_endpoints import current_connector
        admin = self.principal(self.admin)
        answer = execute(admin, propose('set_connector', target='docs', expected_revision=self.connector.revision,
                                        changes={'enabled': True, 'audience': [str(self.team.pk)]}))
        self.assertEqual(answer['preview']['after']['audience_names'], ['Sales'])
        self.assertIn('More people', answer['preview']['warning'])
        self.assertEqual(confirm(admin, answer['proposal'])[0]['state'], 'applied')
        current = current_connector(self.company, 'docs')
        self.assertEqual((current.enabled, current.audience, current.origin), (True, [str(self.team.pk)],
                                                                              'https://mcp.example.test'))
        self.assertIs(self.refused(admin, propose('set_connector', target='docs', expected_revision=self.connector.revision,
                                                  changes={'enabled': False})), Failure.STALE_REVISION)
        self.assertIs(self.refused(admin, propose('set_connector', target='docs', expected_revision=current.revision,
                                                  changes={'audience': [str(self.foreign_team.pk)]})),
                      Failure.INVALID_ARGUMENTS)
        self.assertIs(self.refused(admin, propose('set_connector', target='nope', expected_revision=1,
                                                  changes={'enabled': True})), Failure.NOT_FOUND)
        from .models import Connector
        Connector.objects.filter(pk=current.pk).update(removed=True)
        with self.assertRaises(AdminCommandError) as caught:
            execute(admin, propose('set_connector', target='docs', expected_revision=current.revision,
                                   changes={'enabled': True}))
        self.assertIn('was removed', str(caught.exception))
        # A removed connector is no longer offered to the model.
        self.assertEqual(execute(admin, call('admin.list', kind='connectors'))['rows'], [])

    def test_a_plugin_is_disabled(self):
        from .company_plugins import current_company_plugin
        admin = self.principal(self.admin)
        answer = execute(admin, propose('set_plugin', target='lint-report', expected_revision=1,
                                        changes={'enabled': False}))
        self.assertEqual(answer['preview']['warning'], '')
        self.assertEqual(confirm(admin, answer['proposal'])[0]['state'], 'applied')
        self.assertFalse(current_company_plugin(self.company, 'lint-report').enabled)

    def test_a_verified_skill_is_published_and_only_a_published_one_retired(self):
        admin = self.principal(self.admin)
        self.assertIs(self.refused(admin, propose('set_skill_state', target=str(self.skill.pk),
                                                  changes={'state': 'retired', 'reason': 'r'})),
                      Failure.INVALID_ARGUMENTS)
        answer = execute(admin, propose('set_skill_state', target=str(self.skill.pk),
                                        changes={'state': 'published', 'reason': 'Ready for the team'}))
        self.assertFalse(answer['preview']['target']['name'].startswith('skill '))
        with mock.patch('tenancy.tenant_skills.publish') as publish:
            self.assertEqual(confirm(admin, answer['proposal'])[0]['state'], 'applied')
        publish.assert_called_once()
        self.assertEqual((publish.call_args.args[1], publish.call_args.kwargs), (str(self.skill.pk),
                                                                                 {'reason': 'Ready for the team'}))


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class SecondScopeNetworkTests(ServiceFixture):
    """ADR 0155 second scope: network policy and the network client setup."""

    def network_setup_checks(self, network):
        """docs/editions.md: the open edition has no network setup of an extension. A read or a proposal of an
        extension is a member of the enums of that extension only, so the open edition refuses an undeclared one as
        an unknown operation. An extension's suite gives its own checks."""
        values = (call('admin.inspect', kind='not_declared'),
                  propose('not_declared', expected_revision=1, changes={'stage': 'disabled'}))
        self.assertEqual([self.refused(network, value) for value in values], [Failure.UNKNOWN_OPERATION] * 2)

    def setUp(self):
        super().setUp()
        from .hostname_policy import create_hostname_policy
        self.network = self.member('network', Membership.Role.NETWORK_ADMIN)
        create_hostname_policy(Membership.objects.get(pk=self.network.pk), mode='defaults-plus-team',
                               company_defaults=['docs.example.com'], company_restrictions=[], company_locks=[],
                               team_grants={})

    def test_a_group_grant_goes_through_the_network_delta(self):
        from .hostname_policy import current_hostname_policy
        network = self.principal(self.network)
        policy = execute(network, call('admin.inspect', kind='network_policy'))
        self.assertEqual(policy['company_defaults'], ['docs.example.com'])
        answer = execute(network, propose('set_network_hosts', target=str(self.team.pk), expected_revision=policy['revision'],
                                          changes={'list': 'group_grants', 'add': ['Crm.Example.com']}))
        self.assertEqual(answer['preview']['after']['hosts'], ['crm.example.com'])
        self.assertTrue(answer['preview']['delta'])
        # The group has no members yet, so the grant changes nobody's access, and the preview says so.
        self.assertEqual(answer['preview']['delta'], 'None: no member gains or loses access.')
        self.assertEqual(confirm(network, answer['proposal'])[0]['state'], 'applied')
        document = current_hostname_policy(self.company)
        self.assertEqual(document.team_grants, {str(self.team.pk): ['crm.example.com']})
        self.assertEqual(document.company_defaults, ['docs.example.com'])
        self.assertIs(self.refused(network, propose('set_network_hosts', expected_revision=policy['revision'],
                                                    changes={'list': 'company_defaults', 'add': ['x.example.com']})),
                      Failure.STALE_REVISION)
        self.assertIs(self.refused(self.principal(self.admin), call('admin.inspect', kind='network_policy')),
                      Failure.NOT_PERMITTED)

    def test_an_allow_all_grant_says_why_access_does_not_change(self):
        from .hostname_policy import create_hostname_policy, current_hostname_policy
        create_hostname_policy(Membership.objects.get(pk=self.network.pk), mode='allow-all', company_defaults=[],
                               company_restrictions=[], company_locks=[], team_grants={})
        answer = execute(self.principal(self.network), propose(
            'set_network_hosts', target=str(self.team.pk), expected_revision=current_hostname_policy(self.company).revision,
            changes={'list': 'group_grants', 'add': ['crm.example.com']}))
        self.assertIn('allow-all mode', answer['preview']['delta'])


    def test_a_policy_changed_after_review_is_refused_at_confirmation(self):
        from .hostname_policy import create_hostname_policy, current_hostname_policy
        network = self.principal(self.network)
        revision = current_hostname_policy(self.company).revision
        answer = execute(network, propose('set_network_hosts', expected_revision=revision,
                                          changes={'list': 'company_locks', 'add': ['locked.example.com']}))
        create_hostname_policy(Membership.objects.get(pk=self.network.pk), mode='defaults-plus-team',
                               company_defaults=[], company_restrictions=[], company_locks=[], team_grants={})
        receipt, _ = confirm(network, answer['proposal'])
        self.assertEqual((receipt['state'], receipt['outcome']['failure']), ('refused', 'stale_revision'))

    def test_the_network_client_setup_reads_and_needs_a_saved_revision(self):
        self.network_setup_checks(self.principal(self.network))


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class Issue110CommandTests(ServiceFixture):
    """Code review findings of an internal issue in the command service."""

    # A stored action of a feature group of an extension is an unknown operation in the open edition. An extension's
    # suite names a stored action of its own.
    STORED_ACTION = 'not_declared'
    STORED_EXTENSION_ACTION_UNKNOWN = True

    def setUp(self):
        super().setUp()
        self.security = self.member('security', Membership.Role.SECURITY_ADMIN)

    def test_every_confirm_failure_records_an_exact_outcome(self):
        admin = self.principal(self.admin)
        for raised, state, outcome in ((AdminCommandError(Failure.NOT_FOUND), 'refused', 'refused'),
                                       (RuntimeError('database'), 'pending', 'failed')):
            answer = execute(admin, propose('invite_members', changes={'emails': [f'{outcome}@admin.example']}))
            records = []
            with self.subTest(outcome=outcome), \
                    mock.patch.object(audit_sink, 'emit', side_effect=lambda record, *, _records=records, **_: _records.append(record)), \
                    mock.patch('tenancy.admin_command_service._apply', side_effect=raised):
                if outcome == 'failed':
                    with self.assertRaises(AdminCommandError) as caught:
                        confirm(admin, answer['proposal'])
                    self.assertIs(caught.exception.code, Failure.UNAVAILABLE)
                else:
                    self.assertEqual(confirm(admin, answer['proposal'])[0]['outcome']['failure'], 'not_found')
            self.assertEqual(applied(records), ['reserved', outcome])
            self.assertEqual(AdminProposal.objects.get(preview__after__invite=[f'{outcome}@admin.example']).state, state)
        self.assertFalse(CohortInvitation.objects.exists())
        # docs/editions.md: a stored action of a feature group of an extension parses only with that extension, whose
        # own checks refuse this row. The open edition refuses it as an unknown operation. Neither reserves audit.
        answer = execute(admin, propose('invite_members', changes={'emails': ['stored@admin.example']}))
        AdminProposal.objects.filter(preview__after__invite=['stored@admin.example']).update(action=self.STORED_ACTION)
        records = []
        with mock.patch.object(audit_sink, 'emit', side_effect=lambda record, **_: records.append(record)):
            receipt, _ = confirm(admin, answer['proposal'])
        self.assertEqual((receipt['state'], receipt['outcome']['failure'] == 'unknown_operation'), ('refused', self.STORED_EXTENSION_ACTION_UNKNOWN))
        self.assertEqual(applied(records), [])

    def test_a_confirmed_revoke_is_audited_once_by_its_proposal(self):
        admin = self.principal(self.admin)
        confirm(admin, execute(admin, propose('invite_members', changes={'emails': ['once@admin.example']}))['proposal'])
        invitation = CohortInvitation.objects.get()
        answer = execute(admin, propose('revoke_invitation', target=str(invitation.pk), changes={}))
        records = []
        with mock.patch.object(audit_sink, 'emit', side_effect=lambda record, **_: records.append(record)), \
                mock.patch.object(audit_sink, 'enabled', return_value=True):
            confirm(admin, answer['proposal'])
        self.assertTrue(records)
        self.assertEqual(len(applied(records)), len(records))


    def test_a_suspended_member_is_removed_from_a_group(self):
        security = self.principal(self.security)
        created = execute(security, propose('save_group', expected_revision=None,
                                            changes={'name': 'Support', 'add': [str(self.plain.pk)]}))
        confirm(security, created['proposal'])
        team = Team.objects.get(organization=self.company, name='Support')
        Membership.objects.filter(pk=self.plain.pk).update(status=Membership.Status.SUSPENDED)
        # A suspended member can be removed, and cannot be added back while suspended.
        removed = execute(security, propose('save_group', target=str(team.pk), expected_revision=team.revision,
                                            changes={'name': 'Support', 'remove': [str(self.plain.pk)]}))
        self.assertEqual(confirm(security, removed['proposal'])[0]['state'], 'applied')
        self.assertEqual(execute(security, call('admin.inspect', kind='groups', target=str(team.pk)))['members'], [])
        self.assertIs(self.refused(security, propose('save_group', target=str(team.pk),
                                                     expected_revision=Team.objects.get(pk=team.pk).revision,
                                                     changes={'name': 'Support', 'add': [str(self.plain.pk)]})),
                      Failure.NOT_FOUND)


    def test_no_op_proposals_and_invalid_addresses_are_refused(self):
        admin = self.principal(self.admin)
        with self.assertRaisesMessage(AdminCommandError, 'Nothing would change'):
            execute(admin, propose('set_group_models', target=str(self.team.pk), expected_revision=None,
                                   changes={'allowed_models': None, 'default_model': ''}))
        for email in ('a..b@admin.example', 'x' * 64 + '@' + 'd' * 185 + '.example'):
            with self.subTest(email=email[:20]):
                self.assertIs(self.refused(admin, propose('invite_members', changes={'emails': [email]})),
                              Failure.INVALID_ARGUMENTS)
        preview = execute(admin, propose('invite_members', changes={'emails': ['fresh@admin.example']}))['preview']
        self.assertEqual(preview['before'], {})
        # CASA 1.1.2: the invitation that the proposal makes expires within 48 hours.
        self.assertEqual(preview['after']['expires_hours'], 48)
