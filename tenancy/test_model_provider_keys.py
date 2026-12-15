"""ADR 0070: the Settings drawer registers a tenant's Anthropic key into custody and keeps only the handle."""
import base64
import json
from unittest import skipUnless
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse

from testing.edition_test_support import open_edition
from workspaces.firecracker import ProviderDenied
from .models import Membership, ModelProviderKey, Organization, User, World, WorldAssignment
from testing.membership_test_fixtures import cutover_roles

KEY = "sk-ant-api03-" + "x" * 40


@override_settings(MODEL_PROVIDER_CUSTODY_SOCKET='/private/model-custody.sock', MODEL_PROVIDER_KEYS_ENABLED=True)
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class ModelProviderKeyTests(TestCase):
    def key_refusal(self, state):
        """The notice that refuses a key for a company in the world assignment state ``state``: the open edition's
        words. An extension's suite gives its own."""
        from .model_provider_keys import NOT_SERVED
        return NOT_SERVED

    def setUp(self):
        self.admin_user = User.objects.create_user(username='sec', password='synthetic-test-password', first_name='Sam', last_name='Admin')
        self.network_user = User.objects.create_user(username='net', password='synthetic-test-password')
        self.member_user = User.objects.create_user(username='mem', password='synthetic-test-password')
        self.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        self.admin = cutover_roles(Membership.objects.create(user=self.admin_user, organization=self.company, role=Membership.Role.SECURITY_ADMIN))
        self.network = Membership.objects.create(user=self.network_user, organization=self.company, role=Membership.Role.NETWORK_ADMIN)
        self.plain = Membership.objects.create(user=self.member_user, organization=self.company)

    def register(self, **overrides):
        form = {'provider_workspace': 'Fixture Workspace', 'key_id': 'key-2026-09', 'api_key': KEY}
        form.update(overrides)
        return self.client.post(reverse('model-key-register'), form)

    def boot(self):
        # ADR 0084 step 4b: the standalone page reads its data and notices from the bootstrap.
        return self.client.get(reverse('api-bootstrap')).json()

    def notice(self, response):
        self.assertEqual(response.status_code, 302)
        return self.boot()['notices']['settings'] or ''

    @patch('tenancy.model_provider_keys.rpc')
    def test_the_key_goes_to_custody_once_and_the_page_keeps_only_the_handle(self, rpc):
        self.client.force_login(self.admin_user)
        response = self.register()
        boot = self.client.get(reverse('api-bootstrap'))
        self.assertIn('Anthropic key key-2026-09 saved as Anthropic', boot.json()['notices']['settings'])
        record = ModelProviderKey.objects.get()
        self.assertEqual((record.state, record.key_version, record.registered_by, record.provider_workspace),
                         ('active', 1, self.admin, 'Fixture Workspace'))
        socket, request = rpc.call_args.args
        self.assertEqual(socket, '/private/model-custody.sock')
        self.assertEqual(request['action'], 'create')
        self.assertEqual(request['handle'], str(record.handle))
        self.assertEqual(request['binding'], {
            'class': 'model-provider-key', 'provider': 'anthropic', 'owner': {'tenant': str(self.company.pk)},
            'provider_workspace': 'Fixture Workspace', 'key_id': 'key-2026-09', 'key_version': 1})
        self.assertEqual(base64.b64decode(request['secret']).decode(), KEY)
        # The page's in-place form asks for JSON: the answer names the key that this post saved, and the notice stays
        # out of the session, where another tab or a background read could take it.
        answer = self.client.post(reverse('model-key-register'), {'provider_workspace': 'Fixture Workspace',
                                  'key_id': 'key-2026-10', 'name': 'Second', 'api_key': KEY}, HTTP_ACCEPT='application/json')
        second = ModelProviderKey.objects.get(key_id='key-2026-10')
        self.assertEqual(answer.json(), {'notice': answer.json()['notice'], 'saved_key': str(second.named_key_id)})
        self.assertIn('saved as Second', answer.json()['notice'])
        self.assertNotIn(KEY, answer.content.decode())
        self.assertIsNone(self.boot()['notices']['settings'])
        self.assertNotIn(KEY, response.content.decode())
        self.assertNotIn(KEY, boot.content.decode())
        credential = boot.json()['snapshots']['model_setup']['credentials']['anthropic']
        self.assertEqual(credential, {
            'id': 'key-2026-09', 'workspace': 'Fixture Workspace', 'version': 1,
            'state': 'Active', 'registered': credential['registered'],
        })
        self.assertIn('Sam Admin', credential['registered'])
        self.assertNotContains(boot, f'custody://{record.handle}')
        self.assertNotContains(boot, str(record.handle))
        for field in ModelProviderKey._meta.get_fields():
            self.assertNotEqual(str(getattr(record, field.name, '')), KEY)
        # AWS Bedrock keys store compact JSON in custody and keep only a masked Access Key ID hint.
        bedrock_payload = {
            'mode': 'access_key',
            'access_key_id': 'AKIAIOSFODNN7EXAMPLE',
            'secret_access_key': 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY',
            'session_token': 'FwoGZXIvYXdzESyntheticSessionToken',
            'role_arn': 'arn:aws:iam::123456789012:role/BedrockConverseRole',
            'external_id': 'tenant-external-id',
        }
        bedrock_answer = self.client.post(
            reverse('model-key-register'),
            {
                'provider': 'aws-bedrock',
                'name': 'Bedrock Prod',
                'api_key': json.dumps(bedrock_payload, separators=(',', ':')),
            },
            HTTP_ACCEPT='application/json',
        )
        bedrock_record = ModelProviderKey.objects.get(provider='aws-bedrock')
        self.assertEqual(bedrock_record.key_id, 'AKIA…MPLE')
        self.assertEqual(bedrock_answer.json()['saved_key'], str(bedrock_record.named_key_id))
        self.assertIn('AWS Bedrock key AKIA…MPLE saved as Bedrock Prod', bedrock_answer.json()['notice'])
        for secret_text in (
            bedrock_payload['access_key_id'],
            bedrock_payload['secret_access_key'],
            bedrock_payload['session_token'],
            bedrock_payload['role_arn'],
            bedrock_payload['external_id'],
        ):
            self.assertNotIn(secret_text, bedrock_answer.content.decode())
        _, bedrock_req = rpc.call_args.args
        self.assertEqual(bedrock_req['binding']['provider'], 'aws-bedrock')
        self.assertEqual(bedrock_req['binding']['key_id'], 'AKIA…MPLE')
        self.assertEqual(
            base64.b64decode(bedrock_req['secret']).decode(),
            json.dumps(bedrock_payload, separators=(',', ':')),
        )
        bedrock_boot = self.client.get(reverse('api-bootstrap'))
        self.assertEqual(
            bedrock_boot.json()['snapshots']['model_setup']['credentials']['aws-bedrock']['id'],
            'AKIA…MPLE',
        )
        for secret_text in (
            bedrock_payload['access_key_id'],
            bedrock_payload['secret_access_key'],
            bedrock_payload['session_token'],
        ):
            self.assertNotIn(secret_text, bedrock_boot.content.decode())


    @patch('tenancy.model_provider_keys.rpc')
    def test_a_company_its_world_has_not_made_ready_is_refused_and_custody_is_not_asked(self, rpc):
        """A pending or refused company is refused in the edition's words (``key_refusal``), never with
        the world's reason; a ready one saves."""
        world = World.objects.create(pk='fixture-world')
        assignment = WorldAssignment.objects.create(organization=self.company, world=world, reason='World seat capacity reached.')
        self.client.force_login(self.admin_user)
        for state in (WorldAssignment.State.REFUSED, WorldAssignment.State.PENDING):
            WorldAssignment.objects.filter(pk=assignment.pk).update(state=state)
            notice = self.notice(self.register())
            self.assertIn(self.key_refusal(state), notice)
            self.assertNotIn('seat capacity', notice)
            self.assertNotIn('finish saving the key', notice)
        rpc.assert_not_called()
        self.assertFalse(ModelProviderKey.objects.exists())
        WorldAssignment.objects.filter(pk=assignment.pk).update(state=WorldAssignment.State.READY)
        self.assertIn('Anthropic key key-2026-09 saved as Anthropic', self.notice(self.register()))

    @patch('tenancy.model_provider_keys.rpc', side_effect=ProviderDenied('frozen'))
    def test_custody_refusal_stores_nothing_and_keeps_the_previous_key(self, rpc):
        self.client.force_login(self.admin_user)
        self.assertIn('finish saving the key', self.notice(self.register()))
        answer = self.client.post(reverse('model-key-register'), {'provider_workspace': 'W', 'key_id': 'k', 'api_key': KEY},
                                  HTTP_ACCEPT='application/json').json()
        self.assertEqual((answer['saved_key'], 'finish saving the key' in answer['notice']), (None, True))
        self.assertFalse(ModelProviderKey.objects.exists())

    @patch('tenancy.model_provider_keys.rpc')
    def test_a_retire_custody_does_not_confirm_leaves_the_old_key_retiring(self, rpc):
        self.client.force_login(self.admin_user)
        self.register()
        rpc.side_effect = [None, ProviderDenied('down')]
        self.assertIn('finish saving the key', self.notice(self.register(key_id='next', api_key=KEY + 'c')))
        old, new = ModelProviderKey.objects.order_by('key_version')
        self.assertEqual((old.state, new.state), ('retiring', 'active'))

    @patch('tenancy.model_provider_keys.rpc')
    def test_disable_retires_the_current_key(self, rpc):
        self.client.force_login(self.admin_user)
        self.register()
        self.client.post(reverse('model-key-disable'))
        boot = self.boot()
        self.assertIn('retired. Models using it are unavailable', boot['notices']['settings'])
        self.assertEqual(ModelProviderKey.objects.get().state, 'retired')
        self.assertIsNone(boot['snapshots']['model_setup']['credentials']['anthropic'])
        self.assertIn('There is no active key to disable.',
                      self.notice(self.client.post(reverse('model-key-disable'))))

    @patch('tenancy.model_provider_keys.rpc')
    def test_malformed_keys_and_labels_are_refused_without_touching_custody(self, rpc):
        self.client.force_login(self.admin_user)
        for bad in ({'api_key': 'not-a-key'}, {'api_key': 'sk-ant-short'}, {'api_key': KEY + ' with space'},
                    {'provider_workspace': ''}, {'key_id': 'tab\there'}, {'key_id': 'k' * 257},
                    {'provider': 'aws-bedrock', 'api_key': 'not-json'},
                    {'provider': 'aws-bedrock', 'api_key': json.dumps({'mode': 'imds', 'access_key_id': 'AKIAIOSFODNN7EXAMPLE', 'secret_access_key': 'secret'})},
                    {'provider': 'aws-bedrock', 'api_key': json.dumps({'mode': 'access_key', 'access_key_id': 'AKIA_SHORT', 'secret_access_key': 'secret'})},
                    {'provider': 'aws-bedrock', 'api_key': json.dumps({'mode': 'access_key', 'access_key_id': 'AKIAIOSFODNN7EXAMPLE', 'secret_access_key': 'secret', 'role_arn': 'not-an-arn'})},
                    {'provider': 'aws-bedrock', 'api_key': json.dumps({'mode': 'access_key', 'access_key_id': 'AKIAIOSFODNN7EXAMPLE', 'secret_access_key': 'secret', 'external_id': 'ext-only'})}):
            notice = self.notice(self.register(**bad))
            self.assertIn('Nothing was stored' if 'api_key' in bad else 'must be one line of printable text', notice)
            if bad.get('provider') == 'aws-bedrock':
                self.assertNotIn('AKIAIOSFODNN7EXAMPLE', notice)
                self.assertNotIn('ext-only', notice)
        rpc.assert_not_called()
        self.assertFalse(ModelProviderKey.objects.exists())

    @patch('tenancy.model_provider_keys.rpc')
    def test_only_security_administrators_see_or_post_the_keys_form(self, rpc):
        # ADR 0076: the keys form lives on the Company drawer's Models tab.
        self.client.force_login(self.admin_user)
        home = self.boot()
        self.assertTrue(home['shell']['settings'])
        self.assertTrue(home['snapshots']['model_setup']['can_register_keys'])
        self.assertIn('network', home['shell']['company_tabs'])
        self.client.force_login(self.network_user)
        home = self.boot()
        self.assertIn('network', home['shell']['company_tabs'])
        self.assertNotIn('model_setup', home['snapshots'])
        self.assertNotIn('models', home['shell']['company_tabs'])
        self.assertEqual(self.register().status_code, 404)
        self.client.force_login(self.member_user)
        self.assertFalse(self.boot()['shell']['settings'])
        self.assertEqual(self.register().status_code, 404)
        self.assertEqual(self.client.post(reverse('model-key-disable')).status_code, 404)
        rpc.assert_not_called()

    @override_settings(MODEL_PROVIDER_CUSTODY_SOCKET='', MODEL_PROVIDER_KEYS_ENABLED=False)
    def test_without_a_custody_socket_the_form_is_absent_and_posts_are_refused(self):
        self.client.force_login(self.admin_user)
        home = self.boot()
        self.assertFalse(home['snapshots']['model_setup']['can_register_keys'])
        self.assertIn('models', home['shell']['company_tabs'])  # the Models tab needs no custody socket
        self.assertEqual(self.register().status_code, 404)

    def test_the_shell_names_the_tenant(self):
        self.client.force_login(self.member_user)
        home = self.boot()
        self.assertEqual(home['member']['organization'], 'Fixture Company')


@override_settings(MODEL_PROVIDER_CUSTODY_SOCKET='/private/model-custody.sock', MODEL_PROVIDER_KEYS_ENABLED=True)
class ModelProviderKeyReservationTests(TestCase):
    """Concurrent registrations could orphan a custody secret and 500."""

    def setUp(self):
        user = User.objects.create_user(username='sec', password='synthetic-test-password')
        self.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        self.admin = cutover_roles(Membership.objects.create(user=user, organization=self.company,
                                               role=Membership.Role.SECURITY_ADMIN))

    def register(self):
        from .model_provider_keys import register_key
        return register_key(self.admin, KEY, provider_workspace='Fixture Workspace', key_id='fixture')


    @patch('tenancy.model_provider_keys.rpc')
    def test_a_version_collision_is_refused_before_custody(self, rpc):
        from django.core.exceptions import ValidationError
        from django.db import IntegrityError
        with patch.object(ModelProviderKey.objects, 'create', side_effect=IntegrityError('taken')):
            with self.assertRaisesRegex(ValidationError, 'Another key registration'):
                self.register()
        rpc.assert_not_called()
