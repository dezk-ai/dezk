"""The assistant's settings reads, and the tool list that
follows the administrator's current access. Application guards."""
import json
from unittest import mock, skipUnless


from .admin_assistant import tools_for
from .admin_command_service import MembershipPrincipal, access_summary, execute
from .admin_commands import AdminCommandError
from .models import ModelProviderKey, RetentionPolicy
from .test_admin_assistant_access import AccessFixture
from testing.edition_test_support import open_edition

INSPECT = ('model_access', 'computer_sizes', 'retention', 'security_profile', 'activity_settings')
LIST = ('model_endpoints', 'model_keys')
SECRETS = ('apikey_01SecretKeyIdentifier', 'wrkspc_SecretWorkspace', 'api.anthropic.com')


def read(member, kind):
    operation = 'admin.list' if kind in LIST else 'admin.inspect'
    return execute(MembershipPrincipal(member), {'schema': 1, 'operation': operation, 'arguments': {'kind': kind}})


class SettingsReadFixture(AccessFixture):
    def setUp(self):
        super().setUp()
        # A Company administrator and a Security administrator in one membership: the roles compose.
        self.owner, self.owner_user = self.member('settings-both', ['company_admin', 'security_admin'])
        self.secrets()

    # The secret values that no read shows. An extension's suite adds the secrets of its own rows.
    SECRETS = SECRETS

    def secrets(self):
        key = ModelProviderKey.objects.filter(organization=self.company).first()
        ModelProviderKey.objects.filter(pk=key.pk).update(key_id=SECRETS[0], provider_workspace=SECRETS[1])
        self.extension_rows()
        RetentionPolicy.objects.create(organization=self.company, revision=1, conversation_days=120,
                                       reason='Policy', created_by=self.owner)

    def extension_rows(self):
        """docs/editions.md: the settings rows of an extension, with their secrets. The open edition has none."""


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class SettingsReadTests(SettingsReadFixture):
    def retention_hold_checks(self, retention, foreign=None):
        """docs/editions.md owner decision of 2026-11-25: Community offers no hold. An extension's suite checks the hold
        fields of the retention read, also that another company's hold does not count."""

    def model_class_checks(self, endpoints):
        """An internal issue, docs/editions.md: Community has no model class, so its reads name no class and no file protection.
        An extension's suite gives its own checks."""
        self.assertFalse({'model_class', 'class_label'} & set(endpoints[0]))
        self.assertFalse({'model_classes', 'file_protection'} & set(read(self.owner, 'model_access')))

    def profile_read_checks(self, profile):
        """docs/editions.md: the sign-in provider, the directory, the export tokens, the provider-only sign-in flag and
        the sign-in domains come from an extension. The open read has the inbound apps switch and no
        entry of an extension."""
        self.assertIs(profile['published_apps'], False)
        self.assertFalse({key for key in profile if key.startswith(('identity', 'audit', 'federated', 'domains'))})
    def foreign_profile_checks(self, foreign):
        """The security read of each company names nothing of the other. An extension's suite checks its own rows."""
        self.assertNotIn(str(foreign.organization_id), json.dumps(read(self.owner, 'security_profile')))
        self.assertNotIn(str(self.company.pk), json.dumps(read(foreign, 'security_profile')))

    def test_each_read_returns_metadata_without_secrets(self):
        for kind in (*INSPECT, *LIST):
            with self.subTest(kind=kind):
                answer = read(self.owner, kind)
                self.assertEqual(answer['kind'], kind)
                text = json.dumps(answer)
                for secret in self.SECRETS:
                    self.assertNotIn(secret, text)
                for field in ('handle', 'key_id', 'provider_workspace', 'base_url', 'token', 'token_sha256',
                              'client_id', 'reason'):
                    self.assertNotIn(f'"{field}"', text)

    def test_reads_show_the_settings_the_pages_show(self):
        endpoints_answer = read(self.owner, 'model_endpoints')
        endpoints = endpoints_answer['rows']
        self.assertEqual([(row['name'], row['company_default'], row['model_key']['name'] != '') for row in endpoints],
                         [('Sonnet', True, True)])
        # Ergonomic settings, tuning_state, and last tuning summary are readable without running tune_model.
        self.assertEqual((endpoints[0]['strict_tool_rules'], endpoints[0]['check_ending'],
                          endpoints[0]['skill_list'], endpoints[0]['effort'], endpoints[0]['cache_warmup'],
                          endpoints[0]['context_tokens'], endpoints[0]['max_output_tokens'],
                          endpoints[0]['known_max_context_tokens'], endpoints[0]['known_max_output_tokens'],
                          endpoints[0]['last_tuning'], endpoints[0]['tuning_state']['status'],
                          endpoints_answer['untuned_enabled_count'],
                          endpoints_answer['platform_limits']),
                         (True, False, 'described', '', False, 200000, 4096, 1000000, 128000,
                          None, 'untuned', 1, {'context_tokens': [4096, 2097152], 'max_output_tokens': [128, 32768]}))
        from .model_endpoint_tuning import TUNING_SUITE_VERSION, tuning_config_fingerprint
        from .models import ModelEndpoint, ModelEndpointTest
        sonnet = ModelEndpoint.objects.get(pk=endpoints[0]['endpoint'])
        ModelEndpointTest.objects.create(
            organization=self.company, endpoint=sonnet, tested_by=self.owner, outcome='reachable',
            generation={'status': 'passed', 'message': 'Completed 4 tuning probes: 1 setting change recommended.',
                        'tuning': {'status': 'completed', 'rounds_run': 4, 'elapsed_ms': 800,
                                   'suite_version': TUNING_SUITE_VERSION,
                                   'config_fingerprint': tuning_config_fingerprint(sonnet),
                                   'message': 'Completed 4 tuning probes: 1 setting change recommended.',
                                   'probes': [], 'advisories': [],
                                   'recommendations': [{'field': 'strict_tool_rules', 'label': 'Strict tool rules',
                                                        'current': True, 'recommended': False, 'changed': True,
                                                        'reason': 'Passed without strict rules.'}]}})
        tuned_read = read(self.owner, 'model_endpoints')
        self.assertNotIn('"reason"', json.dumps(tuned_read))
        self.assertEqual(tuned_read['rows'][0]['last_tuning']['pending_changes'], ['strict_tool_rules'])
        self.assertEqual(tuned_read['rows'][0]['last_tuning']['status'], 'completed')
        self.assertEqual(tuned_read['rows'][0]['tuning_state']['status'], 'recommendations')
        self.assertEqual(tuned_read['untuned_enabled_count'], 0)
        self.assertEqual(read(self.owner, 'model_keys')['rows'][0]['models'], ['Sonnet'])
        self.model_class_checks(endpoints)
        profile = read(self.owner, 'security_profile')
        self.profile_read_checks(profile)
        sessions = profile['sign_in_sessions']
        self.assertEqual((sessions['idle_seconds'], sessions['company_chose'], sessions['idle_choices'][-1]),
                         (8 * 3600, False, 48 * 3600))
        retention = read(self.owner, 'retention')
        self.assertEqual(retention['conversation_days'], 120)
        self.retention_hold_checks(retention)
        self.assertIn('presence', read(self.owner, 'activity_settings'))
        self.assertIsNone(read(self.owner, 'model_access')['allowed_models'])
        self.admin.computer_size = 'large'
        self.admin.save(update_fields=['computer_size'])
        sizes = read(self.owner, 'computer_sizes')
        self.assertEqual([(row['subject'], row['size']) for row in sizes['members_with_own_size']],
                         [(str(self.admin.pk), 'large')])


    def test_another_companys_settings_never_appear(self):
        from .models import Organization
        other = Organization.objects.create(name='Other Co', slug='other-settings')
        foreign, _ = self.member('settings-foreign', ['company_admin', 'security_admin'], company=other)
        from .test_review_model import anthropic_key, review_endpoint
        anthropic_key(foreign, key_id='foreign')
        review_endpoint(foreign, label='Foreign model')
        foreign.computer_size = 'medium'
        foreign.save(update_fields=['computer_size'])
        self.assertEqual([row['name'] for row in read(self.owner, 'model_endpoints')['rows']], ['Sonnet'])
        self.assertEqual(read(self.owner, 'computer_sizes')['members_with_own_size'], [])
        self.retention_hold_checks(read(self.owner, 'retention'), foreign=foreign)
        # The foreign company sees only its own.
        self.assertEqual([row['name'] for row in read(foreign, 'model_endpoints')['rows']], ['Foreign model'])
        self.foreign_profile_checks(foreign)


    def test_bounded_lists_say_when_they_are_truncated(self):
        for name in ('size-a', 'size-b', 'size-c'):
            member, _ = self.member(name, ['member'])
            member.computer_size = 'medium'
            member.save(update_fields=['computer_size'])
        with mock.patch('tenancy.admin_settings_reads.SIZE_ROWS', 2):
            sizes = read(self.owner, 'computer_sizes')
        self.assertEqual(len(sizes['members_with_own_size']), 2)
        self.assertTrue(sizes['truncated'])
        self.assertNotIn('truncated', read(self.owner, 'computer_sizes'))
        from .test_review_model import review_endpoint
        review_endpoint(self.owner, label='Second', model='claude-haiku-4-5-20251001')
        with mock.patch('tenancy.admin_settings_reads.ENDPOINT_ROWS', 1):
            endpoints = read(self.owner, 'model_endpoints')
        self.assertEqual((len(endpoints['rows']), endpoints['truncated']), (1, True))


class ToolListTests(SettingsReadFixture):
    def tool_names(self, member):
        return {tool['function']['name']: tool for tool in tools_for(access_summary(MembershipPrincipal(member)))}

    def kinds(self, tools, name):
        return tools[name]['function']['parameters']['properties']['kind']['enum']


    def test_a_hidden_tool_is_still_refused_by_the_service(self):
        network, _ = self.member('settings-hidden', ['network_admin'])
        with self.assertRaises(AdminCommandError) as caught:
            execute(MembershipPrincipal(network), {'schema': 1, 'operation': 'admin.list',
                                                   'arguments': {'kind': 'members'}})
        self.assertEqual(caught.exception.wire_detail['reason'], 'missing_capability')
