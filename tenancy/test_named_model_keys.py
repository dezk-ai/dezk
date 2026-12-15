"""ADR 0199: named company model keys, their endpoints, rotation, authority and publication."""
import json
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from workspaces.firecracker import ProviderDenied
from workspaces.model_key_registry import ModelKeyRegistry, django_current_model_key, django_current_model_key_for
from .test_model_endpoints import reachable_registry
from .model_endpoints import (register_model_endpoint, selectable)
from .group_model_policy import current_group_model_policy, save_group_model_policy
from .model_provider_keys import current_key, current_version, disable_key, key_binding, register_key
from .models import Membership, ModelEndpoint, ModelKey, ModelProviderKey, Organization, Team, User
from testing.membership_test_fixtures import cutover_roles

VLLM = {'kind': 'openai', 'model': 'qwen3.8-flash-next', 'context_tokens': 65536, 'max_output_tokens': 1024}


@override_settings(MODEL_PROVIDER_KEYS_ENABLED=True, MODEL_PROVIDER_CUSTODY_SOCKET='/synthetic/custody')
@patch('tenancy.model_provider_keys.custody')
class NamedModelKeyTests(TestCase):
    def setUp(self):
        reachable_registry(self)
        self.user = User.objects.create_user(username='keys-admin')
        self.company = Organization.objects.create(name='Keys', slug='keys')
        self.admin = cutover_roles(Membership.objects.create(user=self.user, organization=self.company, role='security_admin'))
        other = Organization.objects.create(name='Other', slug='other-keys')
        self.outsider = cutover_roles(Membership.objects.create(user=User.objects.create_user(username='other-admin'),
                                                  organization=other, role='security_admin'))
        self.client.force_login(self.user)

    def key(self, name=None, provider='openai', member=None, named_key=None):
        return register_key(member or self.admin, 'b' * 32, provider_workspace='ws', key_id='k', provider=provider,
                            name=name, named_key=named_key)

    def endpoint(self, label, host, named_key, **fields):
        return register_model_endpoint(self.admin, label=label, base_url=f'http://{host}:8888', use_key=True,
                                       model_key=None if named_key is None else named_key.pk, **{**VLLM, **fields})

    def resolve(self, record):
        """The key authority's question: is this exact binding a named key's current version?"""
        binding = key_binding(record)
        answer = django_current_model_key_for()(str(self.company.pk), binding['provider'], binding['key_version'])
        return answer is not None and answer['binding'] == binding


    def test_versions_stay_unique_per_provider_so_a_binding_names_one_version(self, custody):
        a, b = self.key('a'), self.key('b')
        self.assertEqual((a.key_version, b.key_version), (1, 2))
        self.assertNotEqual(key_binding(a), key_binding(b))
        unknown = {**key_binding(a), 'key_version': 99}
        self.assertIsNone(django_current_model_key_for()(str(self.company.pk), 'openai', unknown['key_version']))

    def test_an_endpoint_refuses_another_type_another_company_or_a_retired_key(self, custody):
        register_key(self.admin, 'sk-ant-' + 'a' * 30, provider_workspace='ws', key_id='k',
                     provider='anthropic', name='Anthropic production')
        anthropic = ModelKey.objects.get(name='Anthropic production')
        foreign = self.key('theirs', member=self.outsider).named_key
        retired = self.key('old').named_key
        disable_key(self.admin, named_key=retired)
        for named in (anthropic, foreign, retired):
            with self.subTest(key=named.name), self.assertRaises(ValidationError):
                self.endpoint('qwen', '192.0.2.10', named)
        self.assertFalse(ModelEndpoint.objects.exists())
        # The OpenAI API origin derives its own type, so a compatible-server key is refused there.
        compatible = self.key('spark').named_key
        with self.assertRaises(ValidationError):
            register_model_endpoint(self.admin, label='gpt', base_url='https://api.openai.com', use_key=True,
                                    model_key=compatible.pk, **{**VLLM, 'model': 'gpt-5.5'})


    def test_the_registry_answers_current_for_only_in_its_closed_shape(self, custody):
        record = self.key('spark')
        core = ModelKeyRegistry(django_current_model_key(), allowed_uid=7, current_for=django_current_model_key_for())
        request = {'action': 'current-for', 'tenant': str(self.company.pk), 'provider': 'openai',
                   'key_version': record.key_version}
        self.assertEqual(core.handle(request, 7)['binding'], key_binding(record))
        for bad in ({**request, 'extra': 1}, {**request, 'key_version': '1'}, {**request, 'provider': 'other'},
                    {**request, 'tenant': 'not-a-uuid'}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                core.handle(bad, 7)
        with self.assertRaises(ProviderDenied):
            core.handle(request, 8)
        self.assertIsNone(core.handle({**request, 'tenant': str(uuid4())}, 7))
        with self.assertRaises(ProviderDenied):
            ModelKeyRegistry(django_current_model_key(), allowed_uid=7).handle(request, 7)

    def test_a_new_key_from_the_model_form_is_bound_and_a_custody_refusal_stores_nothing(self, custody):
        form = {'label': 'qwen', 'kind': 'openai', 'base_url': 'http://192.0.2.10:8888/v1',
                'model': 'qwen3.8-flash-next', 'context_tokens': 65536, 'max_output_tokens': 1024, 'enabled': 'on',
                'model_key': 'new', 'new_key_name': 'GPU vLLM', 'new_key': 's' * 40}
        custody.side_effect = ProviderDenied('refused')
        self.client.post(reverse('model-endpoint-update'), form)
        self.assertFalse(ModelKey.objects.exists() or ModelProviderKey.objects.exists() or ModelEndpoint.objects.exists())
        custody.side_effect = None
        response = self.client.post(reverse('model-endpoint-update'), form)
        self.assertEqual(response.status_code, 302)
        endpoint = ModelEndpoint.objects.get()
        self.assertEqual((endpoint.key.named_key.name, endpoint.key.provider), ('GPU vLLM', 'openai'))
        boot = self.client.get(reverse('api-bootstrap'))
        self.assertNotIn('s' * 40, boot.content.decode())
        keys = boot.json()['snapshots']['model_setup']['model_keys']
        self.assertEqual([(k['name'], k['provider'], k['models'], k['stale_models']) for k in keys],
                         [('GPU vLLM', 'openai', ['qwen'], [])])
        self.assertNotIn(str(endpoint.key.handle), json.dumps(keys))
        # Choosing no key registers a keyless model.
        self.client.post(reverse('model-endpoint-update'), {**form, 'label': 'open', 'model_key': ''})
        self.assertIsNone(ModelEndpoint.objects.get(label='open').key)
        # Adding a Bedrock endpoint with an inline AWS Bedrock key validates, masks key_id, and rotates cleanly.
        bedrock_secret = json.dumps({
            'mode': 'access_key',
            'access_key_id': 'AKIAIOSFODNN7EXAMPLE',
            'secret_access_key': 'wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY',
        })
        bedrock_form = {
            'label': 'bedrock-claude', 'kind': 'bedrock',
            'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com',
            'model': 'us.anthropic.claude-sonnet-4-5-20250929-v1:0',
            'context_tokens': 200000, 'max_output_tokens': 4096, 'enabled': 'on',
            'model_key': 'new', 'new_key_name': 'Bedrock IAM', 'new_key': bedrock_secret,
        }
        bedrock_resp = self.client.post(reverse('model-endpoint-update'), bedrock_form)
        self.assertEqual(bedrock_resp.status_code, 302)
        bedrock_ep = ModelEndpoint.objects.get(label='bedrock-claude')
        self.assertEqual((bedrock_ep.kind, bedrock_ep.key.provider, bedrock_ep.key.key_id),
                         ('bedrock', 'aws-bedrock', 'AKIA…MPLE'))
        rotated_secret = json.dumps({
            'mode': 'access_key',
            'access_key_id': 'TESTBEDROCKKEY000002',
            'secret_access_key': 'rotated-synthetic-bedrock-secret',
        })
        self.client.post(reverse('model-key-register'), {
            'model_key': str(bedrock_ep.key.named_key_id),
            'api_key': rotated_secret,
        })
        self.assertEqual(current_version(bedrock_ep.key.named_key).key_id, 'TEST…0002')

    def test_a_rotation_from_the_page_moves_the_models_before_it_retires_the_previous_version(self, custody):
        spark = self.key('spark')
        qwen = self.endpoint('qwen', '192.0.2.10', spark.named_key)
        # A group that lists two models of this key moves to both new revisions.
        second = self.endpoint('llama', '192.0.2.11', spark.named_key)
        team = Team.objects.create(organization=self.company, name='Models', revision=1)
        save_group_model_policy(self.admin, team, allowed_models=[f'endpoint:{qwen.pk}', f'endpoint:{second.pk}'],
                                default_model=f'endpoint:{second.pk}')
        from .model_selection import current_model_selection, select_model
        select_model(self.admin, transport='endpoint', endpoint=qwen.pk)
        with override_settings(MODEL_SELECTION_REGISTRY_SOCKET='/synthetic/registry'), \
                patch('tenancy.model_endpoints.registry_probe', return_value={'outcome': 'reachable'}):
            self.client.post(reverse('model-key-register'), {'model_key': str(spark.named_key_id),
                                                             'provider_workspace': 'ws', 'key_id': 'k2',
                                                             'api_key': 'c' * 32})
        # No model is left on the retired version, so the next turn needs no Save models.
        boot = self.client.get(reverse('api-bootstrap')).json()
        self.assertIn('version 2.', boot['notices']['settings'])
        self.assertNotIn('still use', boot['notices']['settings'])
        self.assertEqual(boot['snapshots']['model_setup']['model_keys'][0]['stale_models'], [])
        spark.refresh_from_db()
        self.assertEqual(spark.state, ModelProviderKey.State.RETIRED)
        new = current_version(spark.named_key)
        newest = {label: ModelEndpoint.objects.filter(label=label).order_by('-revision').first()
                  for label in ('qwen', 'llama')}
        self.assertEqual({label: (record.key, selectable(record)) for label, record in newest.items()},
                         {'qwen': (new, (True, '')), 'llama': (new, (True, ''))})
        self.assertEqual(current_model_selection(self.company).endpoint_id, newest['qwen'].pk)
        policy = current_group_model_policy(team)
        self.assertEqual(sorted(policy.allowed_models), sorted(f'endpoint:{r.pk}' for r in newest.values()))
        self.assertEqual(policy.default_model, f"endpoint:{newest['llama'].pk}")
        self.client.post(reverse('model-key-rebind'), {'model_key': str(spark.named_key_id)})
        boot = self.client.get(reverse('api-bootstrap')).json()
        self.assertIn('Saved 0 models with the new key version', boot['notices']['settings'])

    def test_a_name_is_unique_in_the_company_and_the_company_limit_holds(self, custody):
        self.key('spark')
        with self.assertRaises(ValidationError):
            self.key('spark', provider='openai-api')
        self.assertEqual(self.key('spark', member=self.outsider).named_key.name, 'spark')
        with patch.object(ModelKey, 'MAX_PER_COMPANY', 2):
            self.key('second')
            with self.assertRaises(ValidationError):
                self.key('third')

    def test_a_rename_changes_only_the_name(self, custody):
        from .model_provider_keys import rename_key
        version = self.key('OpenAI-compatible')
        record = self.endpoint('qwen', '192.0.2.10', version.named_key)
        binding = key_binding(version)
        self.client.post(reverse('model-key-rename'), {'model_key': str(version.named_key_id), 'name': 'GPU vLLM'})
        version.refresh_from_db()
        self.assertEqual(version.named_key.name, 'GPU vLLM')
        self.assertEqual(key_binding(version), binding)
        self.assertEqual(ModelEndpoint.objects.filter(label='qwen').count(), 1)
        self.assertTrue(selectable(ModelEndpoint.objects.get(pk=record.pk))[0])
        self.key('lab')
        for name in ('lab', '', 'x' * 65):
            with self.subTest(name=name), self.assertRaises(ValidationError):
                rename_key(self.admin, version.named_key, name)
        with self.assertRaises(ValidationError):
            rename_key(self.outsider, version.named_key, 'mine')

    def test_the_default_moves_and_the_legacy_answer_follows_it(self, custody):
        from .model_provider_keys import make_default
        spark = self.key('spark')
        lab = self.key('lab')
        bound = self.endpoint('qwen', '192.0.2.10', spark.named_key)
        self.client.post(reverse('model-key-default'), {'model_key': str(lab.named_key_id)})
        self.assertEqual(current_key(self.company, 'openai'), lab)
        self.assertEqual(list(ModelKey.objects.filter(organization=self.company, default=True)), [lab.named_key])
        self.assertEqual(django_current_model_key()(str(self.company.pk), provider='openai')['binding'], key_binding(lab))
        # A model keeps the key it binds.
        self.assertEqual(ModelEndpoint.objects.get(pk=bound.pk).key, spark)
        self.assertTrue(self.resolve(spark))
        retired = self.key('old')
        disable_key(self.admin, named_key=retired.named_key)
        with self.assertRaises(ValidationError):
            make_default(self.admin, retired.named_key)
        with self.assertRaises(ValidationError):
            make_default(self.outsider, spark.named_key)
        self.assertEqual(current_key(self.company, 'openai'), lab)
        # Owner, 2026-11-12: only a key that no current model uses and that is not the default can be
        # deleted. Its versions are retired in custody first; the row stays for history and frees its name.
        from .model_provider_keys import delete_key
        for named, reason in ((lab.named_key, 'is the default'), (spark.named_key, 'qwen uses spark')):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValidationError, reason):
                delete_key(self.admin, named)
        with self.assertRaises(ValidationError):
            delete_key(self.outsider, retired.named_key)
        spare = self.key('spare')
        custody.side_effect = ProviderDenied('refused')
        self.client.post(reverse('model-key-delete'), {'model_key': str(spare.named_key_id)})
        custody.side_effect = None
        self.assertTrue(ModelKey.objects.filter(pk=spare.named_key_id).exists())
        self.client.post(reverse('model-key-delete'), {'model_key': str(spare.named_key_id)})
        self.assertFalse(ModelKey.objects.filter(pk=spare.named_key_id).exists())
        self.assertIsNotNone(ModelKey.all_objects.get(pk=spare.named_key_id).deleted_at)
        spare.refresh_from_db()
        self.assertEqual(spare.state, 'retired')
        self.assertEqual(self.key('spare').named_key.name, 'spare')


@override_settings(MODEL_PROVIDER_KEYS_ENABLED=True, MODEL_PROVIDER_CUSTODY_SOCKET='/synthetic/custody',
                   MODEL_SELECTION_REGISTRY_SOCKET='/synthetic/registry')
@patch('tenancy.model_endpoints.registry_probe')
@patch('tenancy.model_provider_keys.custody')
class ValidatedRotationTests(TestCase):
    """A rotation retires the previous version only after the new one works."""

    def setUp(self):
        self.user = User.objects.create_user(username='rotation-admin')
        self.company = Organization.objects.create(name='Rotation', slug='rotation')
        self.admin = cutover_roles(Membership.objects.create(user=self.user, organization=self.company, role='security_admin'))
        self.client.force_login(self.user)

    def key(self, name=None, named_key=None):
        return register_key(self.admin, 'b' * 32, provider_workspace='ws', key_id='k', provider='openai',
                            name=name, named_key=named_key)

    def endpoint(self, label, host, named_key, **fields):
        return register_model_endpoint(self.admin, label=label, base_url=f'http://{host}:8888', use_key=True,
                                       model_key=named_key.pk, **{**VLLM, **fields})

    def actions(self, custody):
        return [call.args[0]['action'] for call in custody.call_args_list]

    def test_a_working_key_replaces_the_previous_version(self, custody, probe):
        spark = self.key('spark')
        self.endpoint('qwen', '192.0.2.10', spark.named_key)
        # The real key authority sees the old published current version while
        # the new version is already current in the control plane.
        from workspaces.model_provider_key_runtime import ModelProviderKeyAuthority
        from workspaces.model_selection_registry import ModelSelectionRegistry
        published = {'current': {'handle': str(spark.handle), 'binding': key_binding(spark)}}
        authority = ModelProviderKeyAuthority(lambda *args: self.fail('A Test needs no workspace dispatch.'),
            allowed_uid=444, tenant=str(self.company.pk), registry=lambda tenant: published['current'],
            current_for=lambda tenant, provider, version: published['current']
            if published['current']['binding']['key_version'] == version else None)
        provider_calls = []
        def credential(tenant, key, provider='anthropic'):
            authority.handle({'operation': 'resolve', 'reason': 'model.test', 'binding': {
                'class': 'model-provider-key', 'provider': provider, 'owner': {'tenant': tenant},
                **{field: key[field] for field in ('provider_workspace', 'key_id', 'key_version')}}}, 444)
            return 'synthetic-test-key'
        def provider_test(target, credential):
            spark.refresh_from_db()
            self.assertEqual(spark.state, ModelProviderKey.State.ACTIVE)
            provider_calls.append(target)
            return {'outcome': 'reachable', 'server_version': '', 'model_digest': '', 'model_path': ''}
        core = ModelSelectionRegistry(lambda tenant, subject: None, allowed_uid=0, tester_uid=777,
                                      credential=credential, probe=provider_test)
        probe.side_effect = lambda member, target: core.handle(
            {'action': 'test', 'tenant': str(member.organization_id), 'endpoint': target}, 777)
        def publish_candidate(_delay):
            candidate = current_version(spark.named_key)
            published['current'] = {'handle': str(candidate.handle), 'binding': key_binding(candidate)}
        custody.reset_mock()
        with patch('tenancy.model_provider_keys.time.sleep', side_effect=publish_candidate):
            new = self.key(named_key=spark.named_key)
        self.assertEqual(len(provider_calls), 1, 'No provider request may precede publication readiness.')
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(probe.call_args_list[0], probe.call_args_list[1])
        member, target = probe.call_args.args
        self.assertEqual(member, self.admin)
        self.assertEqual((target['base_url'], target['model']), ('http://192.0.2.10:8888', VLLM['model']))
        self.assertEqual(target['key'], {'handle': str(new.handle), 'provider_workspace': 'ws', 'key_id': 'k',
                                         'key_version': new.key_version})
        spark.refresh_from_db()
        self.assertEqual(spark.state, ModelProviderKey.State.RETIRED)
        self.assertEqual(current_version(spark.named_key), new)
        self.assertEqual(self.actions(custody), ['create', 'retire'])
        self.assertEqual(custody.call_args_list[1].args[0]['handle'], str(spark.handle))

    def test_a_refused_key_is_retired_and_the_previous_version_stays_current(self, custody, probe):
        spark = self.key('spark')
        self.endpoint('qwen', '192.0.2.10', spark.named_key)
        probe.return_value = {'outcome': 'key-refused'}
        custody.reset_mock()
        self.client.post(reverse('model-key-register'), {'model_key': str(spark.named_key_id), 'api_key': 'c' * 32})
        notice = self.client.get(reverse('api-bootstrap')).json()['notices']['settings']
        self.assertIn('did not work with qwen: Key refused', notice)
        self.assertIn('The previous key is still in use.', notice)
        self.assertEqual(probe.call_count, 1, 'A provider refusal must not be retried.')
        new = spark.named_key.versions.exclude(pk=spark.pk).get()
        self.assertEqual(new.state, ModelProviderKey.State.RETIRED)
        self.assertEqual(current_version(spark.named_key), spark)
        self.assertEqual(self.actions(custody), ['create', 'retire'])
        self.assertEqual(custody.call_args_list[1].args[0]['handle'], str(new.handle))

    def test_no_registry_answer_or_an_unconfirmed_retire_keeps_the_previous_version(self, custody, probe):
        spark = self.key('spark')
        self.endpoint('qwen', '192.0.2.10', spark.named_key)
        probe.side_effect = ProviderDenied('no answer')
        with self.assertRaisesMessage(ValidationError, "couldn't test it"):
            self.key(named_key=spark.named_key)
        custody.side_effect = [None, ProviderDenied('custody busy')]
        with self.assertRaisesMessage(ValidationError, "couldn't test it"):
            self.key(named_key=spark.named_key)
        states = list(spark.named_key.versions.order_by('key_version').values_list('state', flat=True))
        self.assertEqual(states, [ModelProviderKey.State.ACTIVE, ModelProviderKey.State.RETIRED,
                                  ModelProviderKey.State.RETIRING])
        self.assertEqual(current_version(spark.named_key), spark)
        self.assertTrue(self.resolve_current(spark))
        custody.side_effect = None
        probe.side_effect = None
        probe.return_value = {'outcome': 'key-refused', 'credential_unavailable': True}
        with patch('tenancy.model_provider_keys.ROTATION_READY_SECONDS', 0):
            with self.assertRaisesMessage(ValidationError, "couldn't test it"):
                self.key(named_key=spark.named_key)
        self.assertEqual(current_version(spark.named_key), spark)

    def resolve_current(self, record):
        binding = key_binding(record)
        answer = django_current_model_key_for()(str(self.company.pk), binding['provider'], binding['key_version'])
        return answer is not None and answer['binding'] == binding

    def test_without_a_registry_a_rotation_is_refused_before_custody(self, custody, probe):
        spark = self.key('spark')
        self.endpoint('qwen', '192.0.2.10', spark.named_key)
        custody.reset_mock()
        with override_settings(MODEL_SELECTION_REGISTRY_SOCKET=''), \
                self.assertRaisesMessage(ValidationError, "can't be tested right now"):
            self.key(named_key=spark.named_key)
        custody.assert_not_called()
        probe.assert_not_called()
        self.assertEqual(list(spark.named_key.versions.all()), [spark])

    def test_only_enabled_models_of_this_key_are_probed_once_per_server_and_model(self, custody, probe):
        spark, lab = self.key('spark'), self.key('lab')
        self.endpoint('qwen', '192.0.2.10', spark.named_key)
        self.endpoint('qwen-long', '192.0.2.10', spark.named_key, context_tokens=32768)
        off = self.endpoint('other', '192.0.2.11', spark.named_key)
        from .model_endpoints import set_enabled
        set_enabled(self.admin, off, False)
        self.endpoint('lab', '192.0.2.12', lab.named_key)
        probe.return_value = {'outcome': 'reachable'}
        self.key(named_key=spark.named_key)
        self.assertEqual([call.args[1]['base_url'] for call in probe.call_args_list], ['http://192.0.2.10:8888'])

    def test_a_key_without_enabled_models_rotates_without_a_probe(self, custody, probe):
        spark = self.key('spark')
        with override_settings(MODEL_SELECTION_REGISTRY_SOCKET=''):
            new = self.key(named_key=spark.named_key)
        probe.assert_not_called()
        spark.refresh_from_db()
        self.assertEqual((spark.state, current_version(spark.named_key)), (ModelProviderKey.State.RETIRED, new))
