"""ADR 0200: saved settings that name a removed built-in model choice are read as absent.

The notices of such settings and their drop are commercial upgrade code (docs/editions.md, owner decision ND-TB-1 of
2026-12-01): only older installs hold such a setting, so this open test has no audit double. These are application
guard tests.
"""
from django.test import TestCase

from .group_model_policy import effective_group_model
from .model_endpoints import register_model_endpoint
from .models import (BotModelChoice, GroupModelPolicy, Membership, ModelAccessPolicy, ModelSelection,
                     Organization, PolicyTeamMembership, Team, User)
from testing.membership_test_fixtures import cutover_roles
from unittest import skipUnless
from testing.edition_test_support import open_edition

LOCAL = 'local:qwen3.8:27b-mtp-q4_K_M'


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class RemovedModelSettingsTests(TestCase):
    # The Admin › Models notices: none in the open edition; an extension's suite gives the settings that its notices
    # name (docs/editions.md, owner decision ND-TB-1).
    NOTICES = set()

    def saved_pin_settings(self):
        """The settings of an extension that name a removed pin; the open edition has none."""

    def setUp(self):
        self.company = Organization.objects.create(name='Example Co', slug='example-co')
        self.other = Organization.objects.create(name='Other', slug='other')
        self.admin = cutover_roles(Membership.objects.create(user=User.objects.create_user(username='admin', password='x'),
                                               organization=self.company, role=Membership.Role.SECURITY_ADMIN))
        self.person = Membership.objects.create(user=User.objects.create_user(username='person', password='x'),
                                                organization=self.company)
        self.endpoint = register_model_endpoint(self.admin, label='gpu-vllm', kind='openai',
                                                base_url='https://vllm.example.test', model='qwen3.8-flash-next',
                                                context_tokens=131072, max_output_tokens=4096)
        self.team = Team.objects.create(organization=self.company, name='Engineering', revision=1)
        from django.utils import timezone
        PolicyTeamMembership.objects.create(team=self.team, subject=self.person, revision=1, starts_at=timezone.now())
        # The authority revisions the saved policies below were written at.
        from publication.models import TenantAuthority
        TenantAuthority.objects.update_or_create(organization=self.company, defaults={'current_revision': 6})
        # The settings of 2026-10-20, saved before ADR 0200.
        ModelSelection.objects.create(organization=self.company, revision=1, transport='anthropic-direct', created_by=self.admin)
        GroupModelPolicy.objects.create(organization=self.company, team=self.team, revision=5,
                                        allowed_models=sorted([LOCAL, f'endpoint:{self.endpoint.pk}']), default_model=LOCAL,
                                        created_by=self.admin)
        ModelAccessPolicy.objects.create(organization=self.company, revision=6,
                                         allowed_models=sorted(['anthropic-direct', f'endpoint:{self.endpoint.pk}']),
                                         created_by=self.admin)
        self.bot = '7d1c3c0e-4c4f-4a39-8f0b-3b8c8f6f4a10'
        BotModelChoice.objects.create(organization=self.company, membership=self.person, bot=self.bot,
                                      model_key='runtime-default')
        self.saved_pin_settings()

    def test_each_saved_setting_is_read_as_absent(self):
        from .views import _models_page_notices
        self.assertEqual({notice['setting'] for notice in _models_page_notices(self.company, None)}, self.NOTICES)
        # The open edition has no former label of a further removed transport, so it shows the stored value.
        self.assertEqual([ModelSelection(transport=value).get_transport_display() for value in ('former-pin', 'endpoint')],
                         ['former-pin', 'A registered model endpoint'])
        # The removed group default is ignored; with no company model, the member has no model.
        effective = effective_group_model(self.person)
        self.assertTrue(effective['available'])
        self.assertIsNone(effective['selection'])
        self.assertEqual(effective['source'], 'company-default')
