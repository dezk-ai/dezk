"""Model picker registration with separate tenant bearer-key custody."""
from unittest.mock import patch
from django.test import TestCase, override_settings
from django.urls import reverse
from .test_model_endpoints import reachable_registry
from .models import Membership, Organization, User, ModelProviderKey, ModelEndpoint
from .model_provider_keys import current_key
from .model_endpoints import selectable, endpoint_answer
from .membership_test_fixtures import assign_roles, cutover_roles
from workspaces.model_endpoint import endpoint_checked


@override_settings(MODEL_PROVIDER_KEYS_ENABLED=True, MODEL_PROVIDER_CUSTODY_SOCKET='/synthetic/custody')
class OpenAIEndpointTests(TestCase):
    def setUp(self):
        reachable_registry(self)
        self.user = User.objects.create_user(username='vllm-admin')
        self.organization = Organization.objects.create(name='Test', slug='vllm-test')
        self.member = cutover_roles(Membership.objects.create(user=self.user, organization=self.organization, role='security_admin'))
        self.client.force_login(self.user)

    def key(self, provider, secret):
        return self.post(reverse('model-key-register'), {'provider': provider, 'provider_workspace': 'gpu-lab',
                         'key_id': 'test-key', 'api_key': secret})

    def post(self, url, form):
        """ADR 0084 step 4b: a form post, then the bootstrap the standalone page reads after its redirect."""
        response = self.client.post(url, form)
        if response.status_code != 302:
            return response
        return self.client.get(reverse('api-bootstrap'))

    def notice(self, response):
        return response.json()['notices']['settings'] or ''


    @patch('tenancy.model_provider_keys.custody')
    def test_unknown_provider_and_non_admin_cannot_store_a_bearer(self, custody):
        response = self.key('unknown', 'b' * 32)
        self.assertIn('supported model key provider', self.notice(response))
        self.assertFalse(ModelProviderKey.objects.exists())
        custody.assert_not_called()
        assign_roles(self.member, Membership.Role.MEMBER)
        self.assertEqual(self.key('openai', 'b' * 32).status_code, 404)
        custody.assert_not_called()

    def endpoint_form(self, label, base_url, use_key='on'):
        return {'label': label, 'kind': 'openai', 'base_url': base_url, 'model': 'gpt-5.2',
                'context_tokens': 65536, 'max_output_tokens': 1024, 'enabled': 'on', 'use_key': use_key}


    @patch('tenancy.model_provider_keys.custody')
    def test_endpoint_row_bound_to_another_providers_key_fails_closed(self, custody):
        self.key('openai', 'b' * 32)
        self.key('openai-api', 'sk-proj-' + 'c' * 32)
        self.client.post(reverse('model-endpoint-update'), self.endpoint_form('gpt', 'https://api.openai.com'))
        endpoint = ModelEndpoint.objects.get(label='gpt')
        ModelEndpoint.objects.filter(pk=endpoint.pk).update(key=current_key(self.organization, 'openai'))
        endpoint.refresh_from_db()
        self.assertEqual(selectable(endpoint), (False, 'unavailable: its key belongs to another provider'))
        response = self.post(reverse('model-selection-update'), {'transport': 'endpoint', 'endpoint': str(endpoint.pk)})
        self.assertNotEqual(response.json()['snapshots']['models']['selected'], 'endpoint:' + str(endpoint.pk))
