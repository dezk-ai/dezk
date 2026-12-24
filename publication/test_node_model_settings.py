"""Control-plane settings become node documents that pass the audit sink, never runtime DB reads."""
import json
from unittest import skipUnless
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings

from tenancy.models import Membership, ModelProviderKey
from tenancy.model_provider_keys import register_key, disable_key
from tenancy.groups import save_group
from workspaces.firecracker import ProviderDenied
from workspaces.node_authority import AtomicNodeAuthority
from workspaces.test_node_authority import Enforcer
from .node_authority import current_node_authority
from .test_node_publication import PublicationFixture
from testing.membership_test_fixtures import assign_roles, cutover_roles
from testing.edition_test_support import open_edition

# Without a review model the configurable classes are off (ADR 0083 amendment, 2026-10-02).
OFF = {'connector': 'off', 'shell': 'off'}


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class NodeModelPublicationTests(PublicationFixture, TestCase):
    def setUp(self):
        super().setUp()
        cutover_roles(assign_roles(self.member, Membership.Role.SECURITY_ADMIN))
        # ADR 0200: registered endpoints stand in for the removed built-in choices.
        from tenancy.model_endpoints import register_model_endpoint
        self.spark = register_model_endpoint(
            self.member, label='gpu-vllm', kind='openai', base_url='https://spark.example.test',
            model='qwen3.8-flash-next', context_tokens=131072, max_output_tokens=4096)
        self.lab = register_model_endpoint(
            self.member, label='lab', kind='openai', base_url='https://lab.example.test',
            model='gemma4-26b', context_tokens=65536, max_output_tokens=4096)
        self.SPARK, self.LAB = f'endpoint:{self.spark.pk}', f'endpoint:{self.lab.pk}'

    def settings(self, document):
        return json.loads(document.model_settings)

    # ADR 0162: checked database fallbacks do not read a fingerprint.


    def test_subject_review_modes_publish_and_reach_the_runtime_reader(self):
        from tenancy.review_policy import save_review_policy
        from tenancy.test_review_model import select_supported_review_model
        from workspaces.node_model_registry import settings_checked
        select_supported_review_model(self.member)
        save_review_policy(self.member, modes={'shell': 'off', 'connector': 'off'})
        team = save_group(self.member, name='Strict', subjects=[self.policy.subject])
        save_review_policy(self.member, team=team, modes={'connector': 'required'})
        document = self.publish_candidate()
        entry = self.settings(document)['subjects'][self.policy.subject]
        self.assertEqual(entry['review'], {'connector': 'required', 'shell': 'off'})
        node = AtomicNodeAuthority(self.binding)
        node.install(document.encode(), Enforcer())
        self.assertEqual(node.model_settings()['settings']['subjects'][self.policy.subject]['review'],
                         entry['review'])
        tenant = str(self.organization.pk)
        for review in ({'shell': 'off'}, {'shell': 'off', 'connector': 'none'},
                       {'shell': 'off', 'connector': 'off', 'browser': 'off'}, ['off']):
            settings = self.settings(document)
            settings['subjects'][self.policy.subject]['review'] = review
            with self.subTest(review=review), self.assertRaises(ProviderDenied):
                settings_checked(settings, tenant)
        legacy = self.settings(document)
        del legacy['subjects'][self.policy.subject]['review']
        self.assertNotIn('review', settings_checked(legacy, tenant)['subjects'][self.policy.subject])
        self.assertNotIn('prices', self.settings(document))
        own = {'qwen3.8-flash-next': {'input': 1, 'output': 2, 'cache_read': 0, 'cache_write': 1}}
        type(self.organization).objects.filter(pk=self.organization.pk).update(model_prices=own, model_prices_revision=1)
        self.price_publication_checks(tenant, own)

    def price_publication_checks(self, tenant, own):
        """docs/editions.md decision 2g: the open edition publishes the company's own prices (``own``) for the cost of each
        answer, with one query, and the node reads them. An extension's suite gives its own checks."""
        from tenancy import company_prices
        from workspaces.node_model_registry import settings_checked
        with self.assertNumQueries(1):
            published = company_prices.published(tenant)
        document = self.publish_candidate()
        self.assertEqual((published, self.settings(document)['prices']), (own, own))
        node = AtomicNodeAuthority(self.binding)
        node.install(document.encode(), Enforcer())
        self.assertEqual(node.model_settings()['settings']['prices'], own)
        # docs/editions.md amendment of 2026-11-26: an entry that the core does not read and that no policy.reading hook
        # names refuses, at the top and in a subject entry, also in the closed shape of a commercial build.
        settings = self.settings(document)
        settings['subjects'][self.policy.subject]['caps'] = dict.fromkeys(('monthly', 'weekly', 'daily'))
        for value in ({**self.settings(document), 'sovereign': {'schema': 1, 'protection': 'off'}}, settings):
            with self.subTest(value=sorted(value)), self.assertRaises(ProviderDenied):
                settings_checked(value, tenant)

    def test_review_model_publishes_a_closed_reference_and_reaches_the_runtime_reader(self):
        from tenancy.review_model import select_review_model
        from tenancy.test_review_model import select_supported_review_model
        from workspaces.node_model_registry import settings_checked
        from workspaces.review_model import profile_digest
        selected = select_supported_review_model(self.member)
        with self.assertRaises(ProviderDenied):
            current_node_authority(self.binding)  # A selection is a restriction.
        document = self.publish_candidate()
        entry = self.settings(document)['subjects'][self.policy.subject]
        key = selected.endpoint.key
        self.assertEqual(entry['review'], {'connector': 'required', 'shell': 'required'})
        self.assertEqual(entry['review_model'], {
            'endpoint_revision': str(selected.endpoint.pk), 'model': 'claude-haiku-4-5-20251001',
            'profile_digest': profile_digest('claude-haiku-4-5-20251001'),
            'key': {'handle': str(key.handle), 'provider_workspace': key.provider_workspace,
                    'key_id': key.key_id, 'key_version': key.key_version}})
        node = AtomicNodeAuthority(self.binding)
        node.install(document.encode(), Enforcer())
        self.assertEqual(node.model_settings()['settings']['subjects'][self.policy.subject]['review_model'],
                         entry['review_model'])
        tenant = str(self.organization.pk)
        invalid = [{**entry['review_model'], 'model': 'claude-opus-4-1'},
                   {**entry['review_model'], 'profile_digest': 'not-a-digest'},
                   {**entry['review_model'], 'key': {**entry['review_model']['key'], 'secret': 'sk-ant-x'}},
                   {**entry['review_model'], 'api_key': 'sk-ant-x'},
                   {**entry['review_model'], 'endpoint_revision': 7}, 'claude-haiku-4-5-20251001']
        for value in invalid:
            settings = self.settings(document)
            settings['subjects'][self.policy.subject]['review_model'] = value
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                settings_checked(settings, tenant)
        # A document written before the setting has no entry and means no review model.
        legacy = self.settings(document)
        del legacy['subjects'][self.policy.subject]['review_model']
        self.assertNotIn('review_model', settings_checked(legacy, tenant)['subjects'][self.policy.subject])
        select_review_model(self.member, endpoint=None, expected_revision=selected.revision)
        entry = self.settings(self.publish_candidate())['subjects'][self.policy.subject]
        self.assertEqual((entry['review'], entry['review_model']), (OFF, None))

    def test_named_keys_are_published_only_once_a_company_has_a_second_key(self):
        """ADR 0199: default-only documents keep the current active version."""
        from tenancy.model_endpoints import register_model_endpoint
        from tenancy.model_provider_keys import current_version
        from workspaces.key_protocol import MODEL_PROVIDERS
        from workspaces.node_model_registry import SETTINGS_KEY_FIELDS
        defaults = {}
        initial = self.settings(self.publish_candidate())
        self.assertEqual(initial['key'], {'state': 'never-registered', 'current': None})
        self.assertNotIn('openai_key', initial)
        self.assertNotIn('openai_api_key', initial)
        self.assertNotIn('aws_bedrock_key', initial)
        cases = (
            ('anthropic', 'key', 'anthropic', 'https://api.anthropic.com', 'claude-haiku-4-5-20251001'),
            ('openai', 'openai_key', 'openai', 'https://spark.example.test', 'qwen3.8-flash-next'),
            ('openai-api', 'openai_api_key', 'openai', 'https://api.openai.com', 'gpt-5.6-luna'),
            ('aws-bedrock', 'aws_bedrock_key', 'bedrock', 'https://bedrock-runtime.us-east-1.amazonaws.com',
             'us.amazon.nova-2-lite-v1:0'),
        )
        # Each provider whose key a company can save reaches the node.
        self.assertEqual({case[0] for case in cases}, set(MODEL_PROVIDERS))
        self.assertEqual({field: provider for provider, field, *_ in cases}, SETTINGS_KEY_FIELDS)

        def secret_text(provider, letter):
            if provider != 'aws-bedrock':
                return 'sk-ant-' + letter * 48
            return json.dumps({'mode': 'access_key', 'access_key_id': 'AKIA' + letter.upper() * 16,
                               'secret_access_key': letter * 40})
        with patch('tenancy.model_provider_keys.custody'), \
                override_settings(MODEL_SELECTION_REGISTRY_SOCKET='/synthetic/registry'), \
                patch('tenancy.model_endpoints.registry_probe', return_value={'outcome': 'key-refused'}):
            for provider, field, kind, origin, model in cases:
                with self.subTest(provider=provider):
                    old = register_key(self.member, secret_text(provider, 'b'), provider=provider,
                                       provider_workspace='us-east-1', key_id='old', name=provider)
                    defaults[provider] = old
                    register_model_endpoint(
                        self.member, label=provider + '-bound', kind=kind, base_url=origin,
                        model=model, context_tokens=65536, max_output_tokens=1024,
                        use_key=True, model_key=old.named_key_id)
                    settings = self.settings(self.publish_candidate())
                    self.assertNotIn('model_keys', settings)
                    self.assertEqual(settings[field]['current']['handle'], str(old.handle))
                    with self.assertRaisesMessage(ValidationError, 'The previous key is still in use.'):
                        register_key(self.member, secret_text(provider, 'c'), provider=provider,
                                     provider_workspace='us-east-1', key_id='refused', named_key=old.named_key)
                    candidate = old.named_key.versions.exclude(pk=old.pk).get()
                    self.assertEqual(candidate.state, ModelProviderKey.State.RETIRED)
                    self.assertEqual(current_version(old.named_key), old)
                    for state in (ModelProviderKey.State.RETIRED, ModelProviderKey.State.RETIRING):
                        # The rollback can also retain a candidate whose custody retire is unconfirmed.
                        ModelProviderKey.objects.filter(pk=candidate.pk).update(state=state)
                        document = self.publish_candidate()
                        settings = self.settings(document)
                        self.assertNotIn('model_keys', settings)
                        self.assertEqual(settings[field]['state'], 'active')
                        self.assertEqual(settings[field]['current']['handle'], str(old.handle))
                        node = AtomicNodeAuthority(self.binding)
                        node.install(document.encode(), Enforcer())
                        self.assertEqual(node.model_settings()['settings'][field], settings[field])
            lab = register_key(self.member, 'd' * 32, provider='openai', provider_workspace='ws', key_id='lab',
                               name='lab vLLM')
            settings = self.settings(self.publish_candidate())
            expected = {(provider, True): str(key.handle) for provider, key in defaults.items()}
            expected[('openai', False)] = str(lab.handle)
            self.assertEqual({(item['provider'], item['default']): item['current']['handle']
                              for item in settings['model_keys']}, expected)
            for provider, field, *_ in cases:
                self.assertEqual(settings[field]['current']['handle'], str(defaults[provider].handle))
            # A true retirement must not fall back to a different named key.
            for provider, field, *_ in cases:
                disable_key(self.member, provider=provider)
                settings = self.settings(self.publish_candidate())
                self.assertEqual(settings[field], {'state': 'retired', 'current': None})
                self.assertIsNone(next(item['current'] for item in settings['model_keys']
                                       if item['provider'] == provider and item['default']))
        for secret in ('b' * 32, 'c' * 32, 'd' * 32):
            self.assertNotIn(secret, json.dumps(settings))
