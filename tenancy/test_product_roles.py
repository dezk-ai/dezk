"""Behavioral product-role, reviewed migration, and metadata-only reader checks."""
from datetime import timedelta
from unittest.mock import Mock, patch
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import override_settings
from django.utils import timezone
from workspaces.chat_service import ChatCoordinator
from workspaces.firecracker import ProviderDenied
from .capability_contract import Capability as C
from .capabilities import capabilities
from .models import Membership, Organization, Team
from .role_authoring import replace_roles, set_roles
from .skill_test_fixtures import SkillCatalogFixture
from .test_model_endpoints import LLAMA
from unittest import skipUnless
from testing.edition_test_support import open_edition


class ProductRoleFixture(SkillCatalogFixture):
    def assign(self, member, roles):
        with transaction.atomic():
            replace_roles(member, sorted(roles))


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class ProductRoleTests(ProductRoleFixture):
    def extension_role_checks(self):
        """docs/editions.md: the open edition offers no role of an extension, so none can be saved. An extension's
        suite gives the checks of its own roles."""
        for actor,target,roles,revision in ((self.admin,self.admin,['auditor','company_owner'],1),
                                            (self.admin,self.inside,['auditor'],0),
                                            (self.admin,self.inside,['billing_admin'],0)):
            with self.assertRaisesMessage(ValidationError,f'This edition does not offer the {roles[0]} role.'):
                set_roles(actor,target.pk,roles=roles,expected_revision=revision,acknowledged=True)
        self.assertEqual(Membership.objects.get(pk=self.inside.pk).assigned_roles,['member'])

    def owner_permission_checks(self):
        """docs/editions.md: the open edition offers no role of an extension, so a company owner holds only open
        permissions. An extension's suite gives the checks of its own permissions."""
        from .capabilities import OPEN_CAPABILITIES
        self.assertLessEqual(capabilities(self.admin), OPEN_CAPABILITIES)

    def test_owner_must_explicitly_confirm_self_auditor_and_permission_stays_revoked(self):
        self.assign(self.admin,['company_owner'])
        self.assertTrue(self.admin.has_capability(C.MODELS))
        self.owner_permission_checks()
        with self.assertRaises(ValidationError):
            set_roles(self.admin,self.admin.pk,roles=['auditor','company_owner'],expected_revision=1)
        self.extension_role_checks()

    def test_current_authority_fails_closed(self):
        self.assign(self.inside,['company_admin'])
        self.assertFalse(self.inside.has_capability('models.manage'))
        Membership.objects.filter(pk=self.inside.pk).update(status='suspended')
        self.assertFalse(self.inside.has_capability(C.MODELS))
        Membership.objects.filter(pk=self.inside.pk).update(status='active')
        Organization.objects.filter(pk=self.company.pk).update(locked_at=timezone.now())
        self.assertFalse(self.inside.has_capability(C.MODELS))

    def test_company_admin_cannot_assign_roles_or_mutate_security_group_membership(self):
        from .groups import save_group, remove_group
        self.assign(self.inside,['company_admin'])
        with self.assertRaises(ValidationError):
            set_roles(self.inside,self.outside.pk,roles=['company_admin'],expected_revision=0)
        with self.assertRaises(ValidationError):
            save_group(self.inside,name='Engineering',subjects=[],group=self.engineering.pk,expected_revision=1)
        with self.assertRaises(ValidationError):
            remove_group(self.inside,self.engineering.pk,expected_revision=1)
        self.assertEqual(self.engineering.memberships.count(),1)

    def test_company_admin_assigns_models_to_existing_groups_without_security_changes(self):
        from .group_model_policy import save_group_model_policy
        from .model_endpoints import register_model_endpoint
        self.assign(self.admin,['company_admin','security_admin'])
        key=f'endpoint:{register_model_endpoint(self.admin,**LLAMA).pk}'
        self.assign(self.inside,['company_admin'])
        record=save_group_model_policy(self.inside,self.engineering,allowed_models=[key],default_model=key)
        self.assertEqual(record.created_by_id,self.inside.pk)
        from .review_policy import save_review_policy
        with self.assertRaises(ValidationError):
            save_review_policy(self.inside,team=self.engineering,modes={'shell':'required'})
        with self.assertRaises(ValidationError):
            save_group_model_policy(self.inside,self.foreign,allowed_models=[key])


    def test_model_policy_create_is_one_insert_and_rewrites_are_refused(self):
        from .models import ModelAccessPolicy
        from django.db import IntegrityError
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        # One INSERT; an audited save may wrap it in a savepoint, and nothing else runs.
        with CaptureQueriesContext(connection) as queries:
            policy = ModelAccessPolicy.objects.create(organization=self.company,
                revision=1, created_by=self.admin)
        statements = [query['sql'].split()[0].upper() for query in queries.captured_queries]
        self.assertEqual([word for word in statements if word not in ('SAVEPOINT', 'RELEASE')], ['INSERT'])
        policy.allowed_models = []
        with self.assertRaises(ValidationError):
            policy.save()
        with self.assertRaises(IntegrityError), transaction.atomic():
            ModelAccessPolicy(id=policy.pk, organization=self.company,
                revision=1, created_by=self.admin, allowed_models=[]).save()
        policy.refresh_from_db()
        self.assertIsNone(policy.allowed_models)


    def test_security_model_ceiling_blocks_product_selection_groups_and_provider_test(self):
        from .model_access import save
        from .model_endpoints import register_model_endpoint,test_model_endpoint
        from .model_selection import select_model
        from .group_model_policy import save_group_model_policy,effective_group_model
        self.assign(self.admin,['company_admin','security_admin'])
        endpoint=register_model_endpoint(self.admin,**LLAMA)
        other=register_model_endpoint(self.admin,**{**LLAMA,'label':'other'})
        select_model(self.admin,transport='endpoint',endpoint=other.pk)
        self.assign(self.inside,['company_admin'])
        policy=save(self.admin,expected_revision=None,allowed_models=[f'endpoint:{other.pk}'],allowed_origins=['https://llm.example.test'])
        with self.assertRaises(ValidationError):
            save(self.inside,expected_revision=policy.revision,allowed_models=None,allowed_origins=None)
        with self.assertRaises(ValidationError):
            register_model_endpoint(self.inside,**{**LLAMA,'base_url':'https://unapproved.example.test'})
        with self.assertRaises(ValidationError):
            select_model(self.inside,transport='endpoint',endpoint=endpoint.pk)
        with self.assertRaises(ValidationError):
            save_group_model_policy(self.inside,self.engineering,allowed_models=[f'endpoint:{endpoint.pk}'])
        with patch('tenancy.model_endpoints.rpc') as broker:
            with self.assertRaises(ValidationError):test_model_endpoint(self.inside,record=endpoint)
        broker.assert_not_called()
        self.assertTrue(effective_group_model(self.inside)['available'])
        policy=save(self.admin,expected_revision=policy.revision,allowed_models=[],allowed_origins=None)
        self.assertFalse(effective_group_model(self.inside)['available'])
        # Path-prefixed OpenAI-compatible endpoints (e.g. OpenRouter) match their canonical origin on both registration and selection.
        from .model_access import allowed, origin_allowed
        save(self.admin,expected_revision=policy.revision,allowed_models=None,allowed_origins=['https://openrouter.ai'])
        prefixed=register_model_endpoint(self.admin,label='OpenRouter Test',kind='openai',
            base_url='https://openrouter.ai/api/v1',model='openai/gpt-5',
            context_tokens=65536,max_output_tokens=2048,use_key=False)
        self.assertTrue(origin_allowed(self.company,prefixed.base_url))
        self.assertTrue(allowed(self.company,f'endpoint:{prefixed.pk}',endpoint=prefixed))
        select_model(self.admin,transport='endpoint',endpoint=prefixed.pk)

    def test_provider_restriction_cannot_silently_turn_selected_reviewer_off(self):
        from .test_review_model import select_supported_review_model
        from .review_model import published_review_model
        from .model_access import save
        from .model_endpoints import register_model_endpoint
        self.assign(self.admin,['company_admin','security_admin'])
        select_supported_review_model(self.admin)
        other=register_model_endpoint(self.admin,**{**LLAMA,'label':'other'})
        save(self.admin,expected_revision=None,allowed_models=[f'endpoint:{other.pk}'],allowed_origins=None)
        with self.assertRaises(ProviderDenied):published_review_model(self.company)

    def test_product_app_sharing_preserves_security_settings_and_company_ceiling(self):
        from .models import PolicyProfile
        from publication.models import TenantAuthority
        from .computer_features import enable_inbound_apps,save_group_access_policy
        dimensions=[{'name':'operations','type':'allowed-set','value':['bot:dispatch']}]
        PolicyProfile.objects.create(organization=self.company,revision=1,platform_envelope=dimensions,
            company_defaults=dimensions,team_delegation_ceiling=dimensions)
        TenantAuthority.objects.create(organization=self.company,current_revision=1)
        enable_inbound_apps(self.admin)
        self.assign(self.inside,['company_admin'])
        policy=save_group_access_policy(self.inside,self.engineering,apps=True,expected_revision=None)
        self.assertTrue(policy.apps_enabled)
        self.assertFalse(policy.ssh_enabled)
        with self.assertRaises(ValidationError):
            save_group_access_policy(self.inside,self.engineering,ssh=True,standing=False,apps=True,expected_revision=policy.revision)
        with self.assertRaises(ValidationError):enable_inbound_apps(self.inside)

    def test_product_model_selection_cannot_disable_existing_review(self):
        from .test_review_model import select_supported_review_model
        from .review_model import select_review_model
        self.assign(self.admin,['company_admin','security_admin'])
        current=select_supported_review_model(self.admin)
        self.assign(self.inside,['company_admin'])
        with self.assertRaisesMessage(ValidationError,'Security administrator'):
            select_review_model(self.inside,endpoint=None,expected_revision=current.revision)

    @override_settings(MODEL_PROVIDER_CUSTODY_SOCKET='/private/synthetic-custody.sock',MODEL_PROVIDER_KEYS_ENABLED=True)
    def test_product_key_registration_uses_custody_and_demoted_actor_cannot_write(self):
        from .model_provider_keys import register_key
        self.assign(self.inside,['company_admin'])
        secret='sk-ant-api03-'+40*'x'
        with patch('tenancy.model_provider_keys.rpc') as custody:
            key=register_key(self.inside,secret,provider_workspace='Synthetic',key_id='test')
        self.assertEqual(key.registered_by_id,self.inside.pk)
        self.assertEqual(custody.call_args.args[1]['action'],'create')
        self.assign(self.inside,['member'])
        with patch('tenancy.model_provider_keys.rpc') as custody:
            with self.assertRaises(ValidationError):
                register_key(self.inside,secret,provider_workspace='Synthetic',key_id='denied')
        custody.assert_not_called()

    def test_company_admin_invites_members_but_not_privileged_roles(self):
        from .enrollment import issue_invitation, EnrollmentDenied
        self.assign(self.inside,['company_admin'])
        args=dict(organization=self.company,actor=self.inside_user,email='new@example.test',expires_at=timezone.now()+timedelta(hours=1))
        invitation,_=issue_invitation(**args,roles=['member'])
        self.assertEqual(invitation.roles,['member'])
        for roles in (['security_admin'],['company_admin'],['auditor'],['company_owner']):
            with self.assertRaises(EnrollmentDenied):
                issue_invitation(**args,roles=roles)
