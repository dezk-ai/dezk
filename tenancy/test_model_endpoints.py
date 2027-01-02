"""ADR 0076: the Company drawer's Models tab registers, tests and selects the tenant's model endpoints."""
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from workspaces.firecracker import ProviderDenied
from workspaces.model_endpoint import endpoint_checked
from workspaces.model_selection_registry import django_current_model_selection, selection_checked
from .model_endpoints import (KEY_ARTICLES, current_model_endpoints, describe_test, effort_choices, endpoint_answer, recorded_digest,
                              register_model_endpoint, revise_model_endpoint, selectable, test_model_endpoint)
from .model_selection import current_model_selection, select_model
from .models import (Membership, ModelEndpoint, ModelEndpointTest, ModelKey, ModelProviderKey,
                     ModelSelection, Organization, User)
from testing.membership_test_fixtures import cutover_roles

DIGEST = 'a' * 64
OLLAMA = {'label': 'lab-ollama', 'kind': 'ollama', 'base_url': 'https://ollama.example.test:11434',
          'model': 'gemma4:26b-a4b-it-mtp-q4_K_M', 'context_tokens': 65536, 'max_output_tokens': 1024}
ANTHROPIC = {'label': 'claude', 'kind': 'anthropic', 'base_url': 'https://api.anthropic.com', 'model': 'claude-sonnet-5',
             'context_tokens': 200000, 'max_output_tokens': 4096}
LLAMA = {'label': 'local-llm', 'kind': 'llama-server', 'base_url': 'https://llm.example.test',
         'model': '/models/qwen.gguf', 'context_tokens': 131072, 'max_output_tokens': 16384}


def reachable(**fields):
    return {'outcome': 'reachable', 'server_version': '', 'model_digest': '', 'model_path': '', **fields}



# A page save is tested first. These tests use a registry whose Test passes, and keep
# the targets it was asked to test.
REACHABLE = {'outcome': 'reachable', 'server_version': '', 'model_digest': '', 'model_path': ''}


def reachable_registry(case, result=REACHABLE):
    """A test sets ``case.live_registry`` to reach the registry through its own RPC mock instead."""
    from . import model_endpoints
    real, case.probed, case.live_registry = model_endpoints.registry_probe, [], False
    case.enterContext(override_settings(MODEL_SELECTION_REGISTRY_SOCKET='/synthetic/registry'))
    case.enterContext(patch('tenancy.model_endpoints.registry_probe', side_effect=lambda member, target: (
        real(member, target) if case.live_registry else case.probed.append(target) or dict(result))))

class ModelEndpointTests(TestCase):
    def setUp(self):
        reachable_registry(self)

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin_user = User.objects.create_user(username='sec', password='synthetic-test-password', first_name='Sam', last_name='Admin')
        cls.network_user = User.objects.create_user(username='net', password='synthetic-test-password')
        cls.member_user = User.objects.create_user(username='mem', password='synthetic-test-password')
        cls.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        cls.other = Organization.objects.create(name='Other Company', slug='other')
        cls.admin = cutover_roles(Membership.objects.create(user=cls.admin_user, organization=cls.company, role=Membership.Role.SECURITY_ADMIN))
        cls.network = Membership.objects.create(user=cls.network_user, organization=cls.company, role=Membership.Role.NETWORK_ADMIN)
        cls.plain = Membership.objects.create(user=cls.member_user, organization=cls.company)

    def post(self, url, form):
        """ADR 0084 step 4b: a form post, then the bootstrap the standalone page reads after its redirect."""
        response = self.client.post(url, form)
        if response.status_code != 302:
            return response
        return self.boot()

    def boot(self):
        return self.client.get(reverse('api-bootstrap'))

    def record_test(self, record, outcome='reachable', digest=DIGEST, **fields):
        return ModelEndpointTest.objects.create(organization=self.company, endpoint=record, outcome=outcome,
                                                model_digest=digest, tested_by=self.admin, **fields)

    def test_summaries_and_choices_read_a_fixed_number_of_queries_however_many_endpoints(self):
        # No query per endpoint for its digest or its last test.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        from .group_model_policy import model_choices
        from .model_endpoints import endpoint_summaries

        def count(start, total):
            for index in range(start, start + total):
                record = register_model_endpoint(self.admin, **{**OLLAMA, 'label': f'ollama-{index}'})
                if index % 2:
                    self.record_test(record, digest='')
                    self.record_test(record, digest=f'{index:064x}')
                    self.record_test(record, outcome='unreachable', digest='')
            with CaptureQueriesContext(connection) as queries:
                rows = endpoint_summaries(self.company)
                choices = model_choices(self.company)
            for row in rows:
                record = row['record']
                self.assertEqual(row['digest'], recorded_digest(record))
                self.assertEqual(row['selectable'], bool(row['digest']))
                newest = ModelEndpointTest.objects.filter(endpoint=record).order_by('-tested_at').first()
                self.assertEqual(row['last_test'] and row['last_test'].tested_at, newest and newest.tested_at)
            self.assertEqual({c['key'] for c in choices if c['key'].startswith('endpoint:')},
                             {f'endpoint:{row["record"].pk}' for row in rows if row['selectable']})
            return len(queries)

        self.assertEqual(count(0, 2), count(2, 6))

    def test_a_registration_is_an_immutable_revision_by_a_security_administrator(self):
        first = register_model_endpoint(self.admin, **OLLAMA)
        second = register_model_endpoint(self.admin, **LLAMA)
        third = register_model_endpoint(self.admin, **{**OLLAMA, 'base_url': 'http://10.0.0.7:11434/', 'enabled': False})
        self.assertEqual((first.revision, first.label, first.kind, first.base_url, first.model, first.context_tokens,
                          first.max_output_tokens, first.key, first.enabled, first.created_by),
                         (1, 'lab-ollama', 'ollama', 'https://ollama.example.test:11434', 'gemma4:26b-a4b-it-mtp-q4_K_M',
                          65536, 1024, None, True, self.admin))
        self.assertEqual((second.revision, second.kind, second.model), (2, 'llama-server', '/models/qwen.gguf'))
        self.assertEqual((third.revision, third.base_url, third.enabled), (3, 'http://10.0.0.7:11434', False))
        # The newest revision per label is what the tab lists; the disabled one is not selectable.
        self.assertEqual([r.pk for r in current_model_endpoints(self.company)], [third.pk, second.pk])
        self.assertEqual(current_model_endpoints(self.other), [])
        self.assertEqual(ModelEndpoint.objects.count(), 3)
        self.assertEqual(selectable(third), (False, 'disabled'))
        self.assertEqual(selectable(second), (True, ''))
        for member in (self.network, self.plain, None):
            with self.subTest(member=member), self.assertRaises(ValidationError):
                register_model_endpoint(member, **OLLAMA)
        Membership.objects.filter(pk=self.admin.pk).update(status=Membership.Status.SUSPENDED)
        with self.assertRaises(ValidationError):
            register_model_endpoint(Membership.objects.get(pk=self.admin.pk), **OLLAMA)
        self.assertEqual(ModelEndpoint.objects.count(), 3)

    def test_manage_edit_creates_a_current_revision_with_a_display_name_and_cannot_cross_tenants(self):
        current = register_model_endpoint(self.admin, **OLLAMA)
        foreign_admin = cutover_roles(Membership.objects.create(
            user=User.objects.create_user(username='other-admin'), organization=self.other,
            role=Membership.Role.SECURITY_ADMIN))
        foreign = register_model_endpoint(foreign_admin, **{**LLAMA, 'label': 'foreign'})
        self.client.force_login(self.admin_user)
        page = self.boot()
        endpoint = page.json()['snapshots']['model_setup']['endpoints'][0]
        self.assertEqual({name: endpoint[name] for name in (
            'id', 'label', 'kind', 'base_url', 'model', 'context_tokens',
            'max_output_tokens', 'use_key', 'enabled')}, {
            'id': str(current.pk), 'label': current.label, 'kind': current.kind,
            'base_url': current.base_url, 'model': current.model,
            'context_tokens': current.context_tokens,
            'max_output_tokens': current.max_output_tokens,
            'use_key': False, 'enabled': True})
        response = self.post(reverse('model-endpoint-update'), {
            'endpoint': str(current.pk), 'label': 'attempted-rename', 'kind': 'openai',
            'base_url': 'http://10.0.0.8:8888/v1', 'model': 'qwen3.8-flash-next',
            'context_tokens': '131072', 'max_output_tokens': '2048', 'enabled': 'on'})
        self.assertContains(response, 'Saved model attempted-rename')
        self.assertContains(response, 'Agents that used it now use these settings.')
        revised = current_model_endpoints(self.company)[0]
        self.assertEqual((revised.label, revised.kind, revised.base_url, revised.model,
                          revised.context_tokens, revised.max_output_tokens, revised.enabled),
                         ('lab-ollama', 'openai', 'http://10.0.0.8:8888', 'qwen3.8-flash-next',
                          131072, 2048, True))
        self.assertEqual(ModelEndpoint.objects.filter(organization=self.company).count(), 2)
        edit = {'kind': 'openai', 'base_url': 'http://10.0.0.9:8888', 'model': 'other',
                'context_tokens': '65536', 'max_output_tokens': '1024', 'enabled': 'on'}
        refused = self.post(reverse('model-endpoint-update'), {
            **edit, 'endpoint': str(current.pk)})
        self.assertContains(refused, 'That model was changed since this page loaded.')
        hidden = self.client.post(reverse('model-endpoint-update'), {
            **edit, 'endpoint': str(foreign.pk)})
        self.assertEqual(hidden.status_code, 404)
        self.assertEqual(ModelEndpoint.objects.filter(organization=self.company).count(), 2)

    def test_name_only_edit_keeps_tests_and_selection_and_rejects_duplicate_names(self):
        from .model_endpoints import revise_model_endpoint
        record = register_model_endpoint(self.admin, **OLLAMA)
        self.record_test(record)
        select_model(self.admin, transport='endpoint', endpoint=record.pk)
        fields = {key: value for key, value in OLLAMA.items() if key != 'label'}
        from publication.models import AuthorityChange
        AuthorityChange.objects.all().delete()
        renamed = revise_model_endpoint(self.admin, record, display_name='Friendly model', **fields)
        self.assertTrue(AuthorityChange.objects.filter(tenant=self.company.pk, source='model_endpoint').exists())
        self.assertEqual(renamed.pk, record.pk)
        self.assertEqual(renamed.name, 'Friendly model')
        self.assertEqual(renamed.label, OLLAMA['label'])
        self.assertEqual(recorded_digest(renamed), DIGEST)
        self.assertEqual(current_model_selection(self.company).endpoint_id, record.pk)
        self.assertEqual(ModelEndpoint.objects.count(), 1)
        with self.assertRaises(ValidationError):
            revise_model_endpoint(self.admin, record, display_name='', **fields)
        with self.assertRaisesMessage(ValidationError, 'display name is already used'):
            register_model_endpoint(self.admin, **{**LLAMA, 'label': 'Friendly model'})
        self.client.force_login(self.admin_user)
        self.assertEqual(self.boot().json()['snapshots']['model_setup']['endpoints'][0]['label'], 'Friendly model')

    def test_name_only_post_keeps_a_rotated_key_binding_and_the_selected_revision(self):
        from .model_access import save as save_access
        first_key = ModelProviderKey.objects.create(
            organization=self.company, provider='openai', provider_workspace='Fixture',
            key_id='old-key', key_version=1, registered_by=self.admin)
        values = {**LLAMA, 'kind': 'openai', 'model': 'fixture-model'}
        endpoint = register_model_endpoint(self.admin, **values, use_key=True)
        select_model(self.admin, transport='endpoint', endpoint=endpoint.pk)
        save_access(self.admin, expected_revision=None,
                    allowed_models=[f'endpoint:{endpoint.pk}'], allowed_origins=None)
        ModelProviderKey.objects.filter(pk=first_key.pk).update(state=ModelProviderKey.State.RETIRED)
        replacement = ModelProviderKey.objects.create(
            organization=self.company, provider='openai', provider_workspace='Fixture',
            key_id='new-key', key_version=2, registered_by=self.admin)
        self.client.force_login(self.admin_user)
        response = self.post(reverse('model-endpoint-update'), {
            **values, 'endpoint': str(endpoint.pk), 'label': 'Friendly model',
            'use_key': 'on', 'enabled': 'on'})
        self.assertContains(response, 'Saved model Friendly model')
        self.assertContains(response, 'Only the display name changed.')
        self.assertEqual(ModelEndpoint.objects.count(), 1)
        endpoint.refresh_from_db()
        self.assertEqual(endpoint.name, 'Friendly model')
        self.assertEqual(endpoint.key_id, first_key.pk)
        self.assertEqual(current_model_selection(self.company).endpoint_id, endpoint.pk)
        fresh = self.boot().json()
        self.assertIn('Friendly model', fresh['shell']['models_current_label'])
        self.assertEqual(fresh['snapshots']['model_setup']['endpoints'][0]['label'], 'Friendly model')
        self.assertEqual(ModelProviderKey.objects.get(pk=replacement.pk).state, ModelProviderKey.State.ACTIVE)
        self.assertFalse(selectable(ModelEndpoint.objects.select_related('key').get(pk=endpoint.pk))[0])

    def test_name_only_edit_names_the_editing_administrator_without_replacing_the_creator(self):
        from .model_endpoints import revise_model_endpoint
        record = register_model_endpoint(self.admin, **OLLAMA)
        editor = cutover_roles(Membership.objects.create(
            user=User.objects.create_user(username='rename-admin'), organization=self.company,
            role=Membership.Role.SECURITY_ADMIN))
        fields = {key: value for key, value in OLLAMA.items() if key != 'label'}
        from .test_rooms import saved_rows
        with saved_rows(ModelEndpoint) as saved:
            renamed = revise_model_endpoint(editor, record, display_name='Friendly model', **fields)
        self.assertEqual(renamed.created_by_id, self.admin.pk)
        # Only the saved row carries the editing administrator; the row keeps no such field.
        self.assertEqual([(row.pk, row._display_name_actor_id) for row in saved], [(record.pk, editor.pk)])
        self.assertFalse(hasattr(renamed, '_display_name_actor_id'))

    def test_removal_hides_latest_without_reviving_old_rows_or_changing_default(self):
        from .group_model_policy import model_choices
        from .model_endpoints import is_current, remove_model_endpoint, set_enabled
        first = register_model_endpoint(self.admin, **LLAMA)
        current = register_model_endpoint(self.admin, **LLAMA)
        select_model(self.admin, transport='endpoint', endpoint=current.pk)
        with self.assertRaises(ValidationError):
            remove_model_endpoint(self.network, current)
        foreign = cutover_roles(Membership.objects.create(user=self.admin_user, organization=self.other,
                                            role=Membership.Role.SECURITY_ADMIN))
        with self.assertRaises(ValidationError):
            remove_model_endpoint(foreign, current)
        self.client.force_login(self.admin_user)
        response = self.post(reverse('model-endpoint-remove', args=[current.pk]), {})
        self.assertContains(response, 'Removed model local-llm')
        removed = ModelEndpoint.objects.latest('revision')
        self.assertTrue(removed.removed)
        self.assertFalse(removed.enabled)
        self.assertFalse(is_current(first))
        self.assertFalse(is_current(current))
        self.assertEqual(current_model_endpoints(self.company), [])
        self.assertEqual(current_model_selection(self.company).endpoint_id, current.pk)
        with self.assertRaises(ProviderDenied):
            django_current_model_selection()(str(self.company.pk), str(self.admin.pk))
        self.assertFalse(any(row['key'].startswith('endpoint:') for row in model_choices(self.company, ignore_security=True)))
        with self.assertRaises(ValidationError):
            set_enabled(self.admin, removed, True)
        self.assertEqual(ModelEndpoint.objects.count(), 3)
        self.assertEqual(self.client.post(reverse('model-endpoint-remove', args=[removed.pk]), {}).status_code, 302)
        self.assertEqual(ModelEndpoint.objects.count(), 3)

    def test_failed_edit_restores_only_bounded_non_secret_fields_and_edit_identity(self):
        record = register_model_endpoint(self.admin, **LLAMA)
        self.client.force_login(self.admin_user)
        response = self.post(reverse('model-endpoint-update'), {
            **LLAMA, 'endpoint': str(record.pk), 'label': 'A friendly name',
            'context_tokens': '4096', 'max_output_tokens': '4096',
            'enabled': 'on', 'api_key': 'synthetic-secret-not-to-preserve'})
        setup = response.json()['snapshots']['model_setup']
        self.assertEqual(setup['task'], 'add')
        self.assertIn('smaller than', setup['draft']['error'])
        self.assertEqual(setup['draft']['values']['endpoint'], str(record.pk))
        self.assertEqual(setup['draft']['values']['label'], 'A friendly name')
        self.assertEqual(setup['draft']['values']['context_tokens'], '4096')
        self.assertNotContains(response, 'synthetic-secret-not-to-preserve')
        self.assertEqual(ModelEndpoint.objects.count(), 1)
        self.assertIsNone(self.boot().json()['snapshots']['model_setup']['draft'])
        # An enabled save is tested with the exact proposed connection before it is saved.
        # Anything but reachable saves nothing and keeps the previous revision and its draft.
        edit = {**LLAMA, 'endpoint': str(record.pk), 'base_url': 'https://llama2.example.test', 'enabled': 'on'}
        self.probed.clear()
        for answer, text in (
                ({**REACHABLE, 'outcome': 'model-missing'}, 'The model was not saved. Model missing'),
                ({**REACHABLE, 'outcome': 'key-refused'}, 'The model was not saved. Key refused'),
                ({**REACHABLE, 'outcome': 'unreachable', 'credential_unavailable': True},
                 'The model was not saved. The key could not be loaded'),
                (ProviderDenied('lost'), "The test didn't finish, so the model was not saved.")):
            # Only the key that never arrives needs a zero wait; a second request for another answer fails here.
            wait = 0 if isinstance(answer, dict) and 'credential_unavailable' in answer else 5
            with self.subTest(answer=answer), patch('tenancy.model_provider_keys.KEY_READY_SECONDS', wait), \
                    patch('tenancy.model_endpoints.registry_probe', side_effect=[answer]):
                refused = self.post(reverse('model-endpoint-update'), edit)
                self.assertContains(refused, text)
                self.assertContains(refused, 'The previous settings are still in use.')
                self.assertEqual(refused.json()['snapshots']['model_setup']['draft']['values']['base_url'],
                                 'https://llama2.example.test')
                self.assertEqual(current_model_endpoints(self.company), [record])
        with override_settings(MODEL_SELECTION_REGISTRY_SOCKET=''):
            self.assertContains(self.post(reverse('model-endpoint-update'), edit), "can't be tested right now")
        self.assertEqual((ModelEndpoint.objects.count(), self.probed), (1, []))
        # A display-name change and a disabled save make no provider request.
        self.post(reverse('model-endpoint-update'), {**LLAMA, 'endpoint': str(record.pk), 'label': 'Renamed',
                                                     'enabled': 'on'})
        off = self.post(reverse('model-endpoint-update'), {**LLAMA, 'endpoint': str(record.pk), 'label': 'Renamed',
                                                           'base_url': 'https://llama2.example.test'})
        self.assertEqual(self.probed, [])
        record = current_model_endpoints(self.company)[0]
        self.assertEqual((record.name, record.base_url, record.enabled), ('Renamed', 'https://llama2.example.test', False))
        self.assertContains(off, 'disabled')
        # Enabling is tested; the target is exactly the saved connection, and the result is recorded.
        on = self.post(reverse('model-endpoint-enable', args=[record.pk]), {'enabled': 'on'})
        self.assertContains(on, 'enabled.')
        self.assertEqual(self.probed, [{'kind': 'llama-server', 'base_url': 'https://llama2.example.test',
                                        'model': '/models/qwen.gguf', 'digest': None, 'build': None}])
        enabled = current_model_endpoints(self.company)[0]
        self.assertEqual(ModelEndpointTest.objects.get(endpoint=enabled).outcome, 'reachable')
        # A key version that changed after the Test refuses the save, so an untested key is never bound.
        with self.assertRaisesMessage(ValidationError, 'The key changed while the model was tested.'):
            register_model_endpoint(self.admin, **{**LLAMA, 'label': 'other'}, probed=enabled.pk)
        # A key that the runtime cannot load yet is tested again, and the save then succeeds.
        late = {**REACHABLE, 'outcome': 'key-refused', 'credential_unavailable': True}
        with patch('tenancy.model_endpoints.registry_probe', side_effect=[late, REACHABLE]) as probe, \
                patch('tenancy.model_provider_keys.time.sleep') as sleep:
            self.assertContains(self.post(reverse('model-endpoint-update'), {**LLAMA, 'label': 'late', 'enabled': 'on'}),
                                'late')
        self.assertEqual((probe.call_count, sleep.call_count), (2, 1))
        self.assertIn('late', [saved.name for saved in current_model_endpoints(self.company)])

    def test_an_untested_ollama_revision_leaves_the_selection_on_the_tested_one(self):
        from .model_endpoints import revise_model_endpoint
        tested = register_model_endpoint(self.admin, **OLLAMA)
        self.record_test(tested)
        select_model(self.admin, transport='endpoint', endpoint=tested.pk)
        fields = {k: v for k, v in OLLAMA.items() if k != 'label'}
        revised = revise_model_endpoint(self.admin, tested, **{**fields, 'max_output_tokens': 2048})
        self.assertEqual(selectable(revised), (False, 'Test required'))
        self.assertEqual(current_model_selection(self.company).endpoint, tested)

        # Editing a tested Ollama endpoint records its digest before carrying selections.
        from .group_model_policy import current_group_model_policy, save_group_model_policy
        from .model_endpoint_tuning import apply_tuned_settings
        from .model_endpoints import set_enabled
        from .models import BotModelChoice, Team
        edit_label = 'lab-ollama-edit'
        edited_base = register_model_endpoint(self.admin, **{**OLLAMA, 'label': edit_label})
        self.record_test(edited_base, digest=DIGEST)
        select_model(self.admin, transport='endpoint', endpoint=edited_base.pk)
        team = Team.objects.create(organization=self.company, name='Eng', revision=1)
        save_group_model_policy(
            self.admin, team=team, allowed_models=[f'endpoint:{edited_base.pk}'], default_model=f'endpoint:{edited_base.pk}')
        pick = BotModelChoice.objects.create(
            organization=self.company, membership=self.admin, bot=uuid4(),
            model_key=f'endpoint:{edited_base.pk}', job_model_key=f'endpoint:{edited_base.pk}', revision=1)
        self.client.force_login(self.admin_user)
        probed_result = {**REACHABLE, 'model_digest': DIGEST}
        with patch('tenancy.model_endpoints.registry_probe', return_value=probed_result):
            response = self.post(reverse('model-endpoint-update'), {
                'endpoint': str(edited_base.pk), 'label': edited_base.name, 'kind': 'ollama',
                'base_url': OLLAMA['base_url'], 'model': OLLAMA['model'],
                'context_tokens': str(OLLAMA['context_tokens']), 'max_output_tokens': '2048', 'enabled': 'on'})
        self.assertContains(response, 'Agents that used it now use these settings.')
        revised_ok = ModelEndpoint.objects.filter(organization=self.company, label=edit_label).order_by('-revision').first()
        self.assertNotEqual(revised_ok.pk, edited_base.pk)
        self.assertEqual(recorded_digest(revised_ok), DIGEST)
        self.assertEqual(selectable(revised_ok), (True, ''))
        self.assertEqual(ModelEndpointTest.objects.filter(endpoint=revised_ok).count(), 1)
        self.assertEqual(current_model_selection(self.company).endpoint_id, revised_ok.pk)
        policy = current_group_model_policy(team)
        self.assertEqual(policy.allowed_models, [f'endpoint:{revised_ok.pk}'])
        self.assertEqual(policy.default_model, f'endpoint:{revised_ok.pk}')
        pick.refresh_from_db()
        self.assertEqual(pick.model_key, f'endpoint:{revised_ok.pk}')
        self.assertEqual(pick.job_model_key, f'endpoint:{revised_ok.pk}')

        # Ergonomic-only edit (needs_test=False) also carries digest and selections without re-probing.
        with patch('tenancy.model_endpoints.registry_probe', side_effect=AssertionError('should not probe')):
            response = self.post(reverse('model-endpoint-update'), {
                'endpoint': str(revised_ok.pk), 'label': revised_ok.name, 'kind': 'ollama',
                'base_url': OLLAMA['base_url'], 'model': OLLAMA['model'],
                'context_tokens': str(OLLAMA['context_tokens']), 'max_output_tokens': '2048',
                'enabled': 'on', 'round_limit': '12'})
        self.assertContains(response, 'Agents that used it now use these settings.')
        ergonomic = ModelEndpoint.objects.filter(organization=self.company, label=edit_label).order_by('-revision').first()
        self.assertNotEqual(ergonomic.pk, revised_ok.pk)
        self.assertEqual(recorded_digest(ergonomic), DIGEST)
        self.assertEqual(current_model_selection(self.company).endpoint_id, ergonomic.pk)

        # apply_tuned_settings preserves Ollama digest and carries selections.
        with patch('tenancy.model_access.allowed', return_value=True):
            tuned = apply_tuned_settings(
                self.admin, ergonomic, revision=ergonomic.revision, changes={'strict_tool_rules': False})
        self.assertEqual(recorded_digest(tuned), DIGEST)
        self.assertEqual(current_model_selection(self.company).endpoint_id, tuned.pk)

        # Re-enabling an Ollama endpoint records its digest before carrying selections.
        enable_label = 'lab-ollama-enable'
        disabled = register_model_endpoint(self.admin, **{**OLLAMA, 'label': enable_label, 'enabled': False})
        with patch('tenancy.model_endpoints.registry_probe', return_value=probed_result):
            response = self.post(reverse('model-endpoint-enable', args=(disabled.pk,)), {'enabled': 'on'})
        self.assertContains(response, 'enabled.')
        enabled = ModelEndpoint.objects.filter(organization=self.company, label=enable_label).order_by('-revision').first()
        self.assertEqual(recorded_digest(enabled), DIGEST)
        self.assertEqual(selectable(enabled), (True, ''))
        self.assertEqual(ModelEndpointTest.objects.filter(endpoint=enabled).count(), 1)
        select_model(self.admin, transport='endpoint', endpoint=enabled.pk)
        reenabled = set_enabled(self.admin, enabled, True, test_result=probed_result)
        self.assertEqual(recorded_digest(reenabled), DIGEST)
        self.assertEqual(current_model_selection(self.company).endpoint_id, reenabled.pk)

    def test_validation_refuses_each_out_of_bound_field_with_a_message_and_stores_nothing(self):
        cases = (
            ({'label': ''}, 'The label is one line'),
            ({'label': 'x' * 65}, 'at most 64 characters'),
            ({'kind': 'unsupported'}, 'listed endpoint kinds'),
            ({'base_url': 'http://ollama.example.test:11434'}, 'Plain http is allowed only for a loopback or private'),
            ({'base_url': 'ftp://ollama.example.test'}, 'must use https'),
            ({'base_url': 'https://ollama.example.test/v1'}, 'no path, query or fragment'),
            ({'base_url': 'https://ollama.example.test/?x=1'}, 'no path, query or fragment'),
            ({'base_url': 'https://sam:pw@ollama.example.test'}, 'user name or password'),
            ({'base_url': ''}, 'Enter the endpoint'),
            ({'base_url': 'https://bad_host.example'}, 'not a valid DNS name'),
            ({'base_url': 'http://169.254.169.254'}, 'link-local, metadata'),
            ({'base_url': 'https://[fd00:ec2::254]'}, 'link-local, metadata'),
            ({'kind': 'anthropic', 'base_url': 'https://proxy.example.test', 'model': 'claude-sonnet-5', 'use_key': True},
             'An Anthropic model uses https://api.anthropic.com only'),
            ({'model': ''}, 'The model name is one word'),
            ({'model': 'gemma 4'}, 'The model name is one word'),
            ({'model': 'g' * 129}, 'at most 128 characters'),
            ({'context_tokens': 4095}, 'Context must be between 4096 and 2097152'),
            ({'context_tokens': 2097153}, 'Context must be between 4096 and 2097152'),
            ({'context_tokens': 'lots'}, 'Context must be a whole number'),
            ({'max_output_tokens': 127}, 'Maximum reply length must be between 128 and 32768'),
            ({'max_output_tokens': 32769}, 'Maximum reply length must be between 128 and 32768'),
            ({'context_tokens': 4096, 'max_output_tokens': 4096}, 'smaller than the context'),
            ({'use_key': True}, 'AWS Bedrock type use a key'),
            ({'kind': 'anthropic', 'base_url': 'https://api.anthropic.com', 'model': 'claude-sonnet-5'},
             'An Anthropic model needs a key'),
            ({'kind': 'anthropic', 'base_url': 'https://api.anthropic.com', 'model': 'claude-sonnet-5', 'use_key': True},
             'Your company has no active Anthropic key'),
            ({'kind': 'bedrock', 'base_url': 'https://example.com', 'model': 'us.anthropic.claude-sonnet-4-5-20250929-v1:0', 'use_key': True},
             'Enter a supported AWS Bedrock runtime host'),
            ({'kind': 'bedrock', 'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com/v1', 'model': 'us.anthropic.claude-sonnet-4-5-20250929-v1:0', 'use_key': True},
             'no path, query or fragment'),
            ({'kind': 'bedrock', 'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com', 'model': 'us.anthropic.claude-sonnet-4-5-20250929-v1:0'},
             'An AWS Bedrock model needs a key'),
            ({'kind': 'bedrock', 'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com', 'model': 'us.anthropic.claude-sonnet-4-5-20250929-v1:0', 'use_key': True},
             'Your company has no active AWS Bedrock key'),
        )
        for form, message in cases:
            with self.subTest(form=form), self.assertRaises(ValidationError) as caught:
                register_model_endpoint(self.admin, **{**OLLAMA, **form})
            self.assertIn(message, '; '.join(caught.exception.messages))
        self.assertFalse(ModelEndpoint.objects.exists())
        # Loopback and RFC 1918 hosts may use plain http; the URL is normalized.
        for url, expected in (('http://127.0.0.1:11434/', 'http://127.0.0.1:11434'), ('http://localhost:11434', 'http://localhost:11434'),
                              ('http://192.168.1.20:80', 'http://192.168.1.20'), ('https://models.example.test:443', 'https://models.example.test'),
                              ('http://[::1]:11434', 'http://[::1]:11434')):
            with self.subTest(url=url):
                self.assertEqual(register_model_endpoint(self.admin, **{**OLLAMA, 'base_url': url}).base_url, expected)

    def test_an_anthropic_endpoint_references_the_registered_key(self):
        key = ModelProviderKey.objects.create(organization=self.company, provider_workspace='ws', key_id='k1',
                                              key_version=1, registered_by=self.admin)
        record = register_model_endpoint(self.admin, label='claude', kind='anthropic', base_url='https://api.anthropic.com',
                                         model='claude-sonnet-5', context_tokens=200000, max_output_tokens=4096, use_key=True)
        self.assertEqual(record.key, key)
        self.assertEqual(selectable(record), (True, ''))
        self.assertEqual(endpoint_answer(record)['key'], {'handle': str(key.handle), 'provider_workspace': 'ws', 'key_id': 'k1', 'key_version': 1})
        # The efforts come from a test that read the provider's capabilities. The
        # family presents Claude Sonnet 5 with direct host tools, which thinking forbids.
        revise = lambda effort: revise_model_endpoint(
            self.admin, ModelEndpoint.objects.filter(label='claude').order_by('-revision').first(), kind='anthropic',
            base_url=record.base_url, model=record.model, context_tokens=200000, max_output_tokens=4096,
            use_key=True, effort=effort)
        with self.assertRaises(ValidationError):
            revise('none')
        self.record_test(record, digest='', thinking='optional', efforts='low,medium,high')
        self.assertEqual(effort_choices(record), ('none',))
        with self.assertRaises(ValidationError):
            revise('high')
        revised = revise('none')
        # The capability carries to the untested revision, and the turn gets the level.
        self.assertEqual((effort_choices(revised), endpoint_checked(endpoint_answer(revised))['effort']), (('none',), 'none'))
        # ADR 0289: prompt caching is a setting of the model, on by default; a form without the field
        # keeps it, and only an Anthropic model's answer carries it.
        self.assertIs(endpoint_checked(endpoint_answer(revised))['prompt_cache'], True)
        uncached = revise_model_endpoint(self.admin, revised, kind='anthropic', base_url=record.base_url, model=record.model,
                                         context_tokens=200000, max_output_tokens=4096, use_key=True, prompt_cache=False)
        kept = revise_model_endpoint(self.admin, uncached, kind='anthropic', base_url=record.base_url, model=record.model,
                                     context_tokens=200000, max_output_tokens=8192, use_key=True)
        self.assertEqual([('prompt_cache' in endpoint_checked(endpoint_answer(item))) for item in (uncached, kept)], [False, False])
        # ADR 0289: Behaves like is offered and kept only for a name the family table does not list.
        from workspaces.model_endpoint_transport import select_endpoint_profile
        fable = register_model_endpoint(self.admin, label='fable', kind='anthropic', base_url=record.base_url,
                                        model='claude-fable-5-1', context_tokens=200000, max_output_tokens=4096,
                                        use_key=True, family='claude-thinking')
        listed = revise_model_endpoint(self.admin, kept, kind='anthropic', base_url=record.base_url, model=record.model,
                                       context_tokens=200000, max_output_tokens=8192, use_key=True, family='claude-haiku-5')
        self.assertEqual((select_endpoint_profile(endpoint_answer(fable)).presentation.family, listed.family),
                         ('claude-thinking', ''))
        # The form names the earlier version whose settings a new version takes without a choice.
        from .models_view import inherited_label
        self.assertEqual([inherited_label(ModelEndpoint(organization=self.company, kind='anthropic', effort=effort,
                                                        base_url=record.base_url, model=model))
                          for model, effort in (('claude-opus-5-6', ''), ('claude-fable-5-1', ''), ('claude-opus-5-5', ''),
                                                ('claude-haiku-5-9', ''), ('claude-haiku-5-9', 'low'))],
                         ['Claude Sonnet or Opus 5.5', '', '', 'Claude Haiku 5.5', ''])
        from .model_endpoints import default_effort
        self.assertEqual(default_effort(fable), 'low')
        fable_16k = revise_model_endpoint(self.admin, fable, kind='anthropic', base_url=record.base_url,
                                          model='claude-fable-5-1', context_tokens=200000, max_output_tokens=16384,
                                          use_key=True, family='claude-thinking')
        self.assertEqual(default_effort(fable_16k), 'medium')
        self.assertEqual(select_endpoint_profile(endpoint_answer(fable_16k)).effort, 'medium')
        # When a connection test records a subset of efforts without `medium` (e.g. `low,max`),
        # both the picker default and the worker endpoint answer clamp to the nearest weaker supported level (`low`).
        self.record_test(fable_16k, digest='', thinking='required', efforts='low,max')
        self.assertEqual(default_effort(fable_16k), 'low')
        self.assertEqual(endpoint_checked(endpoint_answer(fable_16k))['effort'], 'low')
        self.assertEqual(select_endpoint_profile(endpoint_answer(fable_16k)).effort, 'low')
        # Fable must think, and the Haiku 5.5 settings forbid thinking: refused at the save, not at a turn.
        for wrong in ('qwen-flash', 'claude-haiku-5'):
            with self.subTest(family=wrong), self.assertRaises(ValidationError):
                register_model_endpoint(self.admin, label='fable', kind='anthropic', base_url=record.base_url,
                                        model='claude-fable-5-1', context_tokens=200000, max_output_tokens=4096,
                                        use_key=True, family=wrong)
        # The worker picks the OpenAI API's wire from the model's family; the answer names no API.
        ModelProviderKey.objects.create(organization=self.company, provider='openai-api', provider_workspace='ws',
                                        key_id='o1', key_version=1, registered_by=self.admin)
        gpt = register_model_endpoint(self.admin, label='gpt', kind='openai', base_url='https://api.openai.com',
                                      model='gpt-7-synthetic', context_tokens=200000, max_output_tokens=4096, use_key=True)
        self.assertNotIn('api', endpoint_answer(gpt))
        # GPT-6.1 / 6.2 Responses API models (and unlisted models using Behaves like gpt-responses) default to medium effort.
        sol = register_model_endpoint(self.admin, label='gpt-sol', kind='openai', base_url='https://api.openai.com',
                                      model='gpt-6.1-sol', context_tokens=200000, max_output_tokens=16384, use_key=True)
        sol62 = register_model_endpoint(self.admin, label='gpt-62-sol', kind='openai', base_url='https://api.openai.com',
                                        model='gpt-6.2-sol', context_tokens=200000, max_output_tokens=16384, use_key=True)
        astra62 = register_model_endpoint(self.admin, label='gpt-62-astra', kind='openai', base_url='https://api.openai.com',
                                          model='gpt-6.2-astra', context_tokens=200000, max_output_tokens=16384, use_key=True)
        gpt_behaves = register_model_endpoint(self.admin, label='gpt-behaves', kind='openai', base_url='https://api.openai.com',
                                              model='gpt-7-synthetic', context_tokens=200000, max_output_tokens=16384,
                                              use_key=True, family='gpt-responses')
        for ep in (sol, sol62, astra62, gpt_behaves):
            self.assertEqual((default_effort(ep), select_endpoint_profile(endpoint_answer(ep)).presentation.reasoning_effort),
                             ('medium', 'medium'))
        # ADR 0289: Reads images reaches the answer of an OpenAI or self-hosted model only, and a form without it keeps it.
        seeing = revise_model_endpoint(self.admin, gpt, kind='openai', base_url='https://api.openai.com',
                                       model='gpt-7-synthetic', context_tokens=200000, max_output_tokens=4096,
                                       use_key=True, reads_images=True)
        kept_images = revise_model_endpoint(self.admin, seeing, kind='openai', base_url='https://api.openai.com',
                                            model='gpt-7-synthetic', context_tokens=200000, max_output_tokens=8192, use_key=True)
        claude_images = revise_model_endpoint(self.admin, listed, kind='anthropic', base_url=record.base_url, model=record.model,
                                              context_tokens=200000, max_output_tokens=8192, use_key=True, reads_images=True)
        self.assertEqual([endpoint_checked(endpoint_answer(item)).get('images') for item in (gpt, kept_images, claude_images)],
                         [None, True, None])
        # ADR 0289: a round limit and run time within the platform bounds; 0 keeps the family's; a form without
        # the fields keeps them.
        limited = revise_model_endpoint(self.admin, claude_images, kind='anthropic', base_url=record.base_url,
                                        model=record.model, context_tokens=200000, max_output_tokens=8192, use_key=True,
                                        round_limit=40, run_seconds=600)
        kept_limits = revise_model_endpoint(self.admin, limited, kind='anthropic', base_url=record.base_url,
                                            model=record.model, context_tokens=200000, max_output_tokens=4096, use_key=True)
        answer = endpoint_checked(endpoint_answer(kept_limits))
        self.assertEqual((answer['rounds'], answer['run_seconds'], 'rounds' in endpoint_answer(kept_images)), (40, 600, False))
        # ADR 0289: sampling is kept for a self-hosted model only, and a value out of bounds is refused.
        self.assertNotIn('sampling', endpoint_answer(revise_model_endpoint(
            self.admin, kept_limits, kind='anthropic', base_url=record.base_url, model=record.model,
            context_tokens=200000, max_output_tokens=4096, use_key=True, sampling={'temperature': 0.5})))
        own = register_model_endpoint(self.admin, label='own', kind='llama-server', base_url='https://llm.example.test',
                                      model='/models/q.gguf', context_tokens=131072, max_output_tokens=4096,
                                      sampling={'temperature': 0.6, 'top_k': 40})
        self.assertEqual(endpoint_checked(endpoint_answer(own))['sampling'], {'temperature': 0.6, 'top_k': 40})
        # ADR 0289: Strict tool rules are on by default and in no answer; off reaches the answer and a form
        # without the field keeps it.
        relaxed = revise_model_endpoint(self.admin, own, kind='llama-server', base_url=own.base_url, model=own.model,
                                        context_tokens=131072, max_output_tokens=4096, strict_tool_rules=False)
        kept_off = revise_model_endpoint(self.admin, relaxed, kind='llama-server', base_url=own.base_url, model=own.model,
                                         context_tokens=131072, max_output_tokens=2048)
        self.assertEqual(['strict_tools' in endpoint_answer(own), endpoint_checked(endpoint_answer(kept_off))['strict_tools']],
                         [False, False])
        # 2026-12-09 amendment: newly registered frontier thinking Anthropic and OpenAI Responses models
        # start with strict_tool_rules off, while other models keep them on unless toggled.
        self.assertEqual([record.strict_tool_rules, own.strict_tool_rules, fable.strict_tool_rules, gpt.strict_tool_rules],
                         [True, True, False, False])
        # GPT-6 Luna uses the Responses API with no reasoning, and keeps the rules.
        from tenancy.model_endpoints import default_strict_tool_rules
        self.assertIs(default_strict_tool_rules('openai', gpt.base_url, 'gpt-6-luna'), True)
        self.assertEqual([endpoint_checked(endpoint_answer(item))['strict_tools'] for item in (fable, gpt)], [False, False])
        fable_on = register_model_endpoint(self.admin, label='fable-strict', kind='anthropic', base_url=record.base_url,
                                           model='claude-fable-5-1', context_tokens=200000, max_output_tokens=16384,
                                           use_key=True, family='claude-thinking', strict_tool_rules=True)
        self.assertIs(fable_on.strict_tool_rules, True)
        # A discarded Behaves-like family on a listed Haiku model does not turn strict tool rules off,
        # while an explicit override still applies.
        haiku = register_model_endpoint(self.admin, label='haiku-listed', kind='anthropic', base_url=record.base_url,
                                        model='claude-haiku-5-5', context_tokens=200000, max_output_tokens=16384,
                                        use_key=True, family='claude-thinking')
        self.assertEqual((haiku.family, haiku.strict_tool_rules), ('', True))
        haiku_off = register_model_endpoint(self.admin, label='haiku-off', kind='anthropic', base_url=record.base_url,
                                            model='claude-haiku-5-5', context_tokens=200000, max_output_tokens=16384,
                                            use_key=True, family='claude-thinking', strict_tool_rules=False)
        self.assertEqual((haiku_off.family, haiku_off.strict_tool_rules), ('', False))
        # ADR 0289: the skill list is "described" by default and in no answer; "matches" reaches the answer, a form
        # without the field keeps it, and another value is refused.
        matches = revise_model_endpoint(self.admin, kept_off, kind='llama-server', base_url=own.base_url,
                                        model=own.model, context_tokens=131072, max_output_tokens=4096,
                                        skill_list='matches')
        kept_off = revise_model_endpoint(self.admin, matches, kind='llama-server', base_url=own.base_url,
                                         model=own.model, context_tokens=131072, max_output_tokens=2048)
        self.assertEqual(['skill_list' in endpoint_answer(own), endpoint_checked(endpoint_answer(kept_off))['skill_list']],
                         [False, 'matches'])
        with self.assertRaises(ValidationError):
            revise_model_endpoint(self.admin, kept_off, kind='llama-server', base_url=own.base_url, model=own.model,
                                  context_tokens=131072, max_output_tokens=4096, skill_list='all')
        # ADR 0290: Compact at is the platform default (0) and in no answer; a share reaches the answer, a form
        # without the field keeps it, and a share outside 20-95 is refused.
        compacting = revise_model_endpoint(self.admin, kept_off, kind='llama-server', base_url=own.base_url,
                                           model=own.model, context_tokens=131072, max_output_tokens=4096, compact_at=70)
        kept_off = revise_model_endpoint(self.admin, compacting, kind='llama-server', base_url=own.base_url,
                                         model=own.model, context_tokens=131072, max_output_tokens=2048)
        self.assertEqual(['compact_at' in endpoint_answer(own), endpoint_checked(endpoint_answer(kept_off))['compact_at']],
                         [False, 70])
        for refused in (10, 99, -1):
            with self.assertRaises(ValidationError):
                revise_model_endpoint(self.admin, kept_off, kind='llama-server', base_url=own.base_url, model=own.model,
                                      context_tokens=131072, max_output_tokens=4096, compact_at=refused)
        # ADR 0289 section 8: Cache warm-up is off and in no answer; on, a self-hosted model's answer carries it.
        warmed = revise_model_endpoint(self.admin, kept_off, kind='llama-server', base_url=own.base_url,
                                       model=own.model, context_tokens=131072, max_output_tokens=4096, cache_warmup=True)
        self.assertEqual(['cache_warmup' in endpoint_answer(kept_off), endpoint_checked(endpoint_answer(warmed))['cache_warmup']],
                         [False, True])
        # Check before ending is off and in no answer; on, the answer carries it, and a later save keeps it.
        checking = revise_model_endpoint(self.admin, warmed, kind='llama-server', base_url=own.base_url,
                                         model=own.model, context_tokens=131072, max_output_tokens=4096, check_ending=True)
        kept = revise_model_endpoint(self.admin, checking, kind='llama-server', base_url=own.base_url,
                                     model=own.model, context_tokens=131072, max_output_tokens=2048)
        self.assertEqual(['check_ending' in endpoint_answer(warmed), endpoint_checked(endpoint_answer(kept))['check_ending']],
                         [False, True])
        # Built-in X search is admitted only for openai-compatible Grok endpoints and preserved across revisions.
        grok = register_model_endpoint(self.admin, label='Grok 4.7', kind='openai', base_url='https://api.x.ai/v1',
                                       model='grok-4.7', context_tokens=256000, max_output_tokens=16384,
                                       use_key=False, x_search=True)
        grok_kept = revise_model_endpoint(self.admin, grok, kind='openai', base_url='https://api.x.ai/v1',
                                          model='grok-4.7', context_tokens=256000, max_output_tokens=16384,
                                          use_key=False)
        self.assertEqual([endpoint_checked(endpoint_answer(grok_kept))['x_search'],
                          'x_search' in endpoint_answer(kept)], [True, False])
        from .model_endpoints import needs_test
        self.assertTrue(needs_test(grok_kept, kind='openai', base_url=grok_kept.base_url, model='grok-4.7',
                                   context_tokens=256000, max_output_tokens=16384, use_key=False, enabled=True,
                                   model_key=None, effort=None, x_search=False))
        self.assertFalse(needs_test(grok_kept, kind='openai', base_url=grok_kept.base_url, model='grok-4.7',
                                    context_tokens=256000, max_output_tokens=16384, use_key=False, enabled=True,
                                    model_key=None, effort=None, x_search=True))
        # Maximum corrections is absent for no limit; a limit reaches the answer and a later save keeps it.
        limited = revise_model_endpoint(self.admin, kept, kind='llama-server', base_url=own.base_url,
                                        model=own.model, context_tokens=131072, max_output_tokens=4096, correction_limit=3)
        kept = revise_model_endpoint(self.admin, limited, kind='llama-server', base_url=own.base_url,
                                     model=own.model, context_tokens=131072, max_output_tokens=2048)
        self.assertEqual(['correction_limit' in endpoint_answer(warmed),
                          endpoint_checked(endpoint_answer(kept))['correction_limit']], [False, 3])
        for refused in (100, -1):
            with self.assertRaises(ValidationError):
                revise_model_endpoint(self.admin, kept, kind='llama-server', base_url=own.base_url, model=own.model,
                                      context_tokens=131072, max_output_tokens=4096, correction_limit=refused)
        own = kept
        with self.assertRaises(ValidationError):
            revise_model_endpoint(self.admin, own, kind='llama-server', base_url=own.base_url, model=own.model,
                                  context_tokens=131072, max_output_tokens=4096, sampling={'top_k': 0})
        kept = revise_model_endpoint(self.admin, own, kind='anthropic', base_url=record.base_url, model=record.model,
                                     context_tokens=200000, max_output_tokens=4096, use_key=True)
        self.assertNotIn('sampling', endpoint_answer(kept))
        # Native AWS Bedrock Converse endpoints bind aws-bedrock keys, preserve prompt_cache/images,
        # build BedrockProfileV2, disable strict_tool_rules for frontier Claude models, and support discovery.
        bedrock_key = ModelProviderKey.objects.create(
            organization=self.company, provider='aws-bedrock', provider_workspace='aws',
            key_id='AKIA…MPLE', key_version=1, registered_by=self.admin)
        bedrock_ep = register_model_endpoint(
            self.admin, label='bedrock-sonnet', kind='bedrock',
            base_url='https://bedrock-runtime.us-east-1.amazonaws.com',
            model='us.anthropic.claude-sonnet-4-5-20250929-v1:0',
            context_tokens=200000, max_output_tokens=4096, use_key=True,
            model_key=bedrock_key.named_key_id, reads_images=True)
        bedrock_haiku = register_model_endpoint(
            self.admin, label='bedrock-haiku', kind='bedrock',
            base_url='https://bedrock-runtime.us-east-1.amazonaws.com',
            model='us.anthropic.claude-haiku-4-5-20251001-v1:0',
            context_tokens=200000, max_output_tokens=4096, use_key=True,
            model_key=bedrock_key.named_key_id)
        self.assertEqual((bedrock_ep.strict_tool_rules, bedrock_haiku.strict_tool_rules), (False, True))
        self.assertEqual(selectable(bedrock_ep), (True, ''))
        bedrock_answer = endpoint_checked(endpoint_answer(bedrock_ep))
        self.assertEqual((bedrock_answer['prompt_cache'], bedrock_answer['images']), (True, True))
        self.assertEqual(bedrock_answer['key']['key_id'], 'AKIA…MPLE')
        self.assertEqual(select_endpoint_profile(bedrock_answer).model,
                         'us.anthropic.claude-sonnet-4-5-20250929-v1:0')
        with self.settings(MODEL_SELECTION_REGISTRY_SOCKET='/tmp/test-registry.sock'), \
                patch('tenancy.model_endpoints.rpc', return_value={
                    'outcome': 'ok',
                    'models': [{'id': 'us.anthropic.claude-sonnet-4-5-20250929-v1:0',
                                'label': 'US Claude Sonnet 4.5', 'context_tokens': None, 'max_output_tokens': None}],
                }) as discover_rpc:
            self.client.force_login(self.admin_user)
            discovered = self.client.post(reverse('model-endpoint-discover'), {
                'kind': 'bedrock',
                'base_url': 'https://bedrock-runtime.us-east-1.amazonaws.com',
                'model_key': str(bedrock_key.named_key_id),
            })
            self.assertEqual(discovered.status_code, 200)
            self.assertEqual(discovered.json()['models'][0]['id'],
                             'us.anthropic.claude-sonnet-4-5-20250929-v1:0')
            self.assertEqual(discover_rpc.call_args.args[1]['endpoint']['kind'], 'bedrock')
            self.assertEqual(discover_rpc.call_args.args[1]['endpoint']['key']['key_id'], 'AKIA…MPLE')
        from .admin_round_client import ROUND_RESERVE_CAP, round_reserve
        bedrock_sel = {'tenant': str(self.company.pk), 'revision': bedrock_ep.revision, 'transport': 'endpoint',
                       'local_model': None, 'endpoint': endpoint_answer(bedrock_ep)}
        self.assertLess(round_reserve(bedrock_sel, {'instructions': 'Reply OK.', 'messages': [{'role': 'user', 'content': 'Hi'}], 'tools': []},
                                      1_700_000_000, prompt_test=True), ROUND_RESERVE_CAP)
        for wrong in (dict(round_limit=1), dict(round_limit=101), dict(run_seconds=200), dict(run_seconds=-1)):
            with self.subTest(**wrong), self.assertRaises(ValidationError):
                revise_model_endpoint(self.admin, kept_limits, kind='anthropic', base_url=record.base_url, model=record.model,
                                      context_tokens=200000, max_output_tokens=4096, use_key=True, **wrong)
        tested = self.record_test(gpt, digest='', api='responses')
        self.assertNotIn('api', endpoint_checked(endpoint_answer(gpt)))
        self.assertEqual(describe_test(tested), 'Reachable, model present.')
        # A server without a model list is reachable, but its model is not verified until a prompt test passes: a
        # connection test or a failed prompt keeps the note, a passing prompt replaces it.
        from .model_endpoints import test_model_endpoint
        unverified = {**REACHABLE, 'model_unverified': True}
        prompts = [ValidationError('Requested model missing.'), {'status': 'passed'}]
        def prompt(member, record):
            answer = prompts.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        with patch('tenancy.model_endpoints.registry_probe', side_effect=lambda member, target: dict(unverified)), \
                patch('tenancy.model_access.allowed', return_value=True), \
                patch('tenancy.model_endpoint_prompt.run_prompt_test', side_effect=prompt):
            for generate, status, verified in ((False, None, False), (True, 'failed', False), (True, 'passed', True)):
                with self.subTest(generate=generate, status=status):
                    tested = test_model_endpoint(self.admin, record=gpt, generate=generate)
                    self.assertEqual(tested.generation.get('status'), status)
                    self.assertEqual(describe_test(tested).startswith('Reachable, model not verified: '), not verified)
        ModelProviderKey.objects.filter(pk=key.pk).update(state=ModelProviderKey.State.RETIRED)
        self.assertEqual(selectable(ModelEndpoint.objects.get(pk=record.pk)), (False, 'unavailable: its key is retired'))

    def test_an_anthropic_short_name_is_refused_with_its_dated_name(self):
        ModelProviderKey.objects.create(organization=self.company, provider_workspace='ws', key_id='k1',
                                        key_version=1, registered_by=self.admin)
        anthropic = dict(label='claude', kind='anthropic', base_url='https://api.anthropic.com',
                         context_tokens=200000, max_output_tokens=4096, use_key=True)
        # 2026-10-10: Anthropic answers the short name with its dated id, so every turn failed.
        with self.assertRaises(ValidationError) as caught:
            register_model_endpoint(self.admin, model='claude-haiku-4-5', **anthropic)
        self.assertIn('Register claude-haiku-4-5-20251001 instead.', '; '.join(caught.exception.messages))
        with self.assertRaises(ValidationError):
            register_model_endpoint(self.admin, model='claude-3-7-sonnet-latest', **anthropic)
        self.assertEqual(register_model_endpoint(self.admin, model='claude-haiku-4-5-20251001', **anthropic).model,
                         'claude-haiku-4-5-20251001')
        # Another kind may name its own model however its server does.
        self.assertEqual(register_model_endpoint(self.admin, **{**OLLAMA, 'model': 'claude-haiku-4-5'}).model,
                         'claude-haiku-4-5')

    def test_the_selection_names_a_current_enabled_and_tested_endpoint(self):
        record = register_model_endpoint(self.admin, **OLLAMA)
        with self.assertRaises(ValidationError) as caught:
            select_model(self.admin, transport='endpoint', endpoint=str(record.pk))
        self.assertIn('Test required', '; '.join(caught.exception.messages))
        self.record_test(record)
        selection = select_model(self.admin, transport='endpoint', endpoint=str(record.pk))
        self.assertEqual((selection.revision, selection.transport, selection.endpoint), (1, 'endpoint', record))
        # The registry answer carries the endpoint's fields and the recorded digest, and passes the runtime's check.
        tenant = str(self.company.pk)
        answer = django_current_model_selection()(tenant)
        self.assertEqual(answer['endpoint'], {'revision': 1, 'label': 'lab-ollama', 'kind': 'ollama',
                                              'base_url': 'https://ollama.example.test:11434', 'model': 'gemma4:26b-a4b-it-mtp-q4_K_M',
                                              'context_tokens': 65536, 'max_output_tokens': 1024, 'digest': DIGEST, 'key': None})
        self.assertEqual(selection_checked(answer, tenant)['endpoint'], endpoint_checked(answer['endpoint']))
        # A disabled revision hides the endpoint from the selection; a replaced one too.
        disabled = register_model_endpoint(self.admin, **{**OLLAMA, 'enabled': False})
        for bad, message in ((str(disabled.pk), 'disabled'), (str(record.pk), 'has been replaced'),
                             ('', 'Choose one of the registered models'), ('nope', 'Choose one of the registered models')):
            with self.subTest(bad=bad), self.assertRaises(ValidationError) as caught:
                select_model(self.admin, transport='endpoint', endpoint=bad)
            self.assertIn(message, '; '.join(caught.exception.messages))
        self.assertEqual(ModelSelection.objects.count(), 1)
        # Another tenant's endpoint does not exist here.
        other_admin = cutover_roles(Membership.objects.create(user=User.objects.create_user(username='o', password='x'),
                                                organization=self.other, role=Membership.Role.SECURITY_ADMIN))
        with self.assertRaises(ValidationError):
            select_model(other_admin, transport='endpoint', endpoint=str(record.pk))
        # ADR 0200: a built-in transport cannot be selected.
        with self.assertRaises(ValidationError):
            select_model(self.admin, transport='local', local_model='gemma4:26b-a4b-it-mtp-q4_K_M')

    @override_settings(MODEL_SELECTION_REGISTRY_SOCKET='/private/registry.sock', MODEL_SELECTION_REGISTRY_UID=510002)
    @patch('tenancy.model_endpoints.rpc')
    def test_the_page_registers_tests_and_selects_an_endpoint(self, rpc):
        self.client.force_login(self.admin_user)
        home = self.boot()
        self.assertEqual(home.json()['snapshots']['model_setup']['endpoints'], [])
        # ADR 0200: no platform pins and no built-in choices.
        self.assertNotIn('deployment', home.json()['snapshots']['model_setup'])
        self.assertEqual(home.json()['snapshots']['models']['choices'], [])
        after = self.post(reverse('model-endpoint-update'), {**OLLAMA, 'enabled': 'on'})
        self.assertContains(after, 'Saved model lab-ollama: Ollama, gemma4:26b-a4b-it-mtp-q4_K_M at '
                                   'https://ollama.example.test:11434, enabled. Choose Test once')
        record = ModelEndpoint.objects.get()
        endpoint = after.json()['snapshots']['model_setup']['endpoints'][0]
        self.assertEqual((endpoint['id'], endpoint['reason']), (str(record.pk), 'Test required'))
        self.assertTrue(next(row for row in after.json()['snapshots']['models']['choices'] if row['id'] == f'endpoint:{record.pk}')['disabled'])
        # The save was tested first; this registry reported no digest, so a Test is still required.
        self.assertEqual(endpoint['test_text'], 'Reachable, model present.')
        self.assertEqual(len(self.probed), 1)
        self.assertEqual(after.json()['shell']['company_tab'], 'models')
        # Selecting it before a test is refused with the rule.
        refused = self.post(reverse('model-selection-update'), {'transport': 'endpoint', 'endpoint': str(record.pk)})
        self.assertContains(refused, 'cannot be selected: Test required')
        self.assertFalse(ModelSelection.objects.exists())
        # The Test button asks the registry with the endpoint as registered and records the outcome.
        self.live_registry = True
        rpc.return_value = reachable(server_version='0.32.13', model_digest=DIGEST)
        tested = self.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk)})
        self.assertContains(tested, 'Test of lab-ollama: Reachable, model present. (server 0.32.13, digest aaaaaaaaaaaa)')
        endpoint = tested.json()['snapshots']['model_setup']['endpoints'][0]
        self.assertEqual(endpoint['digest'], 'aaaaaaaaaaaa')
        self.assertIn('Sam Admin', endpoint['tested'])
        socket_path, request = rpc.call_args.args
        self.assertEqual(socket_path, '/private/registry.sock')
        self.assertEqual(rpc.call_args.kwargs['expected_uid'], 510002)
        self.assertEqual(request, {'action': 'test', 'tenant': str(self.company.pk),
                                   'endpoint': {'kind': 'ollama', 'base_url': 'https://ollama.example.test:11434',
                                                'model': 'gemma4:26b-a4b-it-mtp-q4_K_M', 'digest': None, 'build': None}})
        self.assertEqual(rpc.call_args.kwargs['wait'], 15)
        test = ModelEndpointTest.objects.get(server_version='0.32.13')
        self.assertEqual((test.endpoint, test.outcome, test.server_version, test.model_digest, test.tested_by),
                         (record, 'reachable', '0.32.13', DIGEST, self.admin))
        self.assertEqual(recorded_digest(record), DIGEST)
        # Now selectable; the selection names it and the Overview names it too.
        selected = self.post(reverse('model-selection-update'), {'transport': 'endpoint', 'endpoint': str(record.pk)})
        self.assertContains(selected, 'Company default set to lab-ollama.')
        self.assertEqual(selected.json()['snapshots']['models']['selected'], f'endpoint:{record.pk}')
        self.assertEqual(selected.json()['snapshots']['company']['model']['name'], 'lab-ollama')
        self.assertIsNot(selected.json()['shell']['model_selection_available'], False)
        # A second test compares against the recorded digest; a changed digest is its own outcome.
        rpc.return_value = reachable(outcome='digest-changed', server_version='0.32.13', model_digest='b' * 64)
        changed = self.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk)})
        self.assertContains(changed, 'The model on that server changed since it was tested')
        self.assertEqual(rpc.call_args.args[1]['endpoint']['digest'], DIGEST)
        self.assertEqual(recorded_digest(record), DIGEST)  # the first successful test's digest stays the pin
        # ADR 0200: a removed platform pin is not testable.
        calls = rpc.call_count
        self.assertEqual(self.post(reverse('model-endpoint-test'), {'pin': 'local:qwen3.8:27b-mtp-q4_K_M'}).status_code, 404)
        self.assertEqual(rpc.call_count, calls)
        # Disabling is a new revision; the selection must then change.
        off = self.post(reverse('model-endpoint-enable', args=[record.pk]), {})
        self.assertContains(off, 'Saved model lab-ollama: disabled')
        self.assertEqual(ModelEndpoint.objects.count(), 2)
        self.assertEqual(current_model_endpoints(self.company)[0].enabled, False)
        self.assertEqual(current_model_selection(self.company).endpoint, record)  # the selection row is immutable
        # The server's text never reaches the page beyond the fixed outcomes.
        rpc.return_value = {'outcome': 'weird', 'server_version': 'x', 'model_digest': '', 'model_path': ''}
        bad = self.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk)})
        self.assertContains(bad, "The test didn't finish, so nothing was recorded.")
        rpc.side_effect = ProviderDenied('down')
        down = self.post(reverse('model-endpoint-test'), {'endpoint': str(current_model_endpoints(self.company)[0].pk)})
        self.assertContains(down, "The test didn't finish")
        self.assertEqual(ModelEndpointTest.objects.count(), 3)

    @override_settings(MODEL_PROVIDER_CUSTODY_SOCKET='/private/model-custody.sock', MODEL_PROVIDER_KEYS_ENABLED=True,
                       MODEL_SELECTION_REGISTRY_SOCKET='/private/registry.sock')
    @patch('tenancy.model_endpoints.rpc')
    @patch('tenancy.model_provider_keys.rpc')
    def test_an_anthropic_endpoint_from_the_page_uses_the_registered_key_and_its_test_verifies_the_model(self, custody, registry):
        """ADR 0076 (amended): on a launcher started local, the key form and the
        endpoint form sit together; the key registered there is what an Anthropic
        endpoint uses, its Test carries the key reference to the registry, and
        retiring the key marks the endpoint unavailable."""
        from .model_selection import selection_available
        self.client.force_login(self.admin_user)
        home = self.boot()
        self.assertTrue(home.json()['snapshots']['model_setup']['can_register_keys'])
        self.assertFalse(home.json()['snapshots']['model_setup']['keys']['anthropic'])
        self.assertEqual(home.json()['snapshots']['model_setup']['task'], 'choose')
        # An Anthropic endpoint needs the key; another kind must not tick it. Nothing is stored either way.
        anthropic = {**ANTHROPIC, 'enabled': 'on'}
        response = self.post(reverse('model-endpoint-update'), anthropic)
        self.assertContains(response, 'An Anthropic model needs a key. Choose an Anthropic key under Authentication.')
        response = self.post(reverse('model-endpoint-update'), {**anthropic, 'use_key': 'on'})
        self.assertContains(response, 'Your company has no active Anthropic key. Add an Anthropic key under Authentication, or ask whoever runs Dezk for your company.')
        self.assertEqual(response.json()['snapshots']['model_setup']['task'], 'add')
        response = self.post(reverse('model-endpoint-update'), {**OLLAMA, 'enabled': 'on', 'use_key': 'on'})
        self.assertContains(response, 'Only the Anthropic Messages API type, OpenAI API or compatible server (vLLM) type and the AWS Bedrock type use a key.')
        self.assertFalse(ModelEndpoint.objects.exists())
        # The key registered from the page (custody first, then the handle) is what the endpoint references.
        registered = self.post(reverse('model-key-register'), {'provider_workspace': 'Fixture WS', 'key_id': 'k-2026',
                                                                       'api_key': 'sk-ant-synthetic-test-key-000000'})
        self.assertContains(registered, 'Anthropic key k-2026 saved as Anthropic')
        key = ModelProviderKey.objects.get()
        self.assertEqual(custody.call_args.args[1]['action'], 'create')
        self.assertTrue(registered.json()['snapshots']['model_setup']['keys']['anthropic'])
        self.assertEqual(registered.json()['snapshots']['model_setup']['task'], 'keys')
        saved = self.post(reverse('model-endpoint-update'), {**anthropic, 'use_key': 'on'})
        self.assertContains(saved, 'Saved model claude: Anthropic Messages API, claude-sonnet-5 at https://api.anthropic.com, enabled.')
        record = ModelEndpoint.objects.get()
        self.assertEqual(record.key, key)
        self.assertEqual(saved.json()['snapshots']['model_setup']['task'], 'manage')
        endpoint = saved.json()['snapshots']['model_setup']['endpoints'][0]
        self.assertEqual({k: v for k, v in endpoint['key'].items() if k != 'named_key'},
                         {'id': 'k-2026', 'version': 1, 'state': 'Active', 'name': 'Anthropic'})
        self.assertNotIn(str(key.handle), str(saved.json()['snapshots']['model_setup']))
        self.assertNotIn('sk-ant-synthetic-test-key-000000', saved.content.decode())
        # The Test carries the key reference (a handle, never the key) to the registry, which verifies the model with it.
        self.live_registry = True
        registry.return_value = reachable()
        tested = self.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk)})
        self.assertContains(tested, 'Test of claude: Reachable, model present.')
        self.assertEqual(registry.call_args.args[1], {'action': 'test', 'tenant': str(self.company.pk),
                                                       'endpoint': {'kind': 'anthropic', 'base_url': 'https://api.anthropic.com',
                                                                    'model': 'claude-sonnet-5', 'digest': None, 'build': None,
                                                                    'key': {'handle': str(key.handle), 'provider_workspace': 'Fixture WS',
                                                                            'key_id': 'k-2026', 'key_version': 1}}})
        self.assertNotIn('sk-ant', str(registry.call_args))
        for outcome, text in (('model-missing', 'Model missing: the server answered but does not serve that model, or not to this account.'),
                              ('key-refused', 'Key refused: the API did not accept the registered key, or the key is no longer current.')):
            registry.return_value = reachable(outcome=outcome)
            self.assertContains(self.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk)}), text)
        self.assertEqual(list(ModelEndpointTest.objects.order_by('tested_at').values_list('outcome', flat=True)),
                         ['reachable', 'reachable', 'model-missing', 'key-refused'])  # The save's Test first
        # Enabled add passes the probe's verified thinking capability into the initial strict_tool_rules
        # default, so an unlisted model reporting thinking='required' starts with strict_tool_rules off.
        registry.return_value = reachable(thinking='required', efforts='low,medium,high')
        probed_add = self.post(reverse('model-endpoint-update'), {
            'label': 'custom-thinking', 'kind': 'anthropic', 'base_url': 'https://api.anthropic.com',
            'model': 'claude-custom-thinking-1', 'context_tokens': '200000', 'max_output_tokens': '16384',
            'enabled': 'on', 'use_key': 'on'})
        self.assertContains(probed_add, 'Saved model custom-thinking:')
        probed_record = ModelEndpoint.objects.get(label='custom-thinking')
        self.assertIs(probed_record.strict_tool_rules, False)
        probed_override = self.post(reverse('model-endpoint-update'), {
            'label': 'custom-thinking-on', 'kind': 'anthropic', 'base_url': 'https://api.anthropic.com',
            'model': 'claude-custom-thinking-1', 'context_tokens': '200000', 'max_output_tokens': '16384',
            'enabled': 'on', 'use_key': 'on', 'strict_tool_rules': 'on'})
        self.assertContains(probed_override, 'Saved model custom-thinking-on:')
        self.assertIs(ModelEndpoint.objects.get(label='custom-thinking-on').strict_tool_rules, True)
        # An explicit prompt test goes through the real administrative core:
        # trusted owner grant, spend reservation, custody, then one fake provider.
        import base64
        from workspaces.admin_model_round import AdministrativeRoundService
        from workspaces.model_endpoint_transport import select_endpoint_profile
        from workspaces.model_endpoint import endpoint_key_provider
        from workspaces.test_admin_model_round import FakeTransport
        from tenancy.model_endpoint_prompt import PROMPT
        audits, key_reads = [], []
        transport = FakeTransport(events=[
            {'type': 'response.output_text.delta', 'delta': 'OK'},
            {'type': 'response.completed', 'response': {'usage': {'input_tokens': 15, 'output_tokens': 1}}}])
        service = AdministrativeRoundService(allowed_uid=777,
            custody=lambda request: key_reads.append(request) or base64.b64encode(b'sk-ant-synthetic-only').decode(),
            audit=lambda request: audits.append(request) or ('event' if request['action'] == 'admin-reserve' else True),
            models=lambda selection, prompt_test: (select_endpoint_profile(selection['endpoint']), transport,
                                      endpoint_key_provider(selection['endpoint']['kind'], selection['endpoint']['base_url'])))
        with override_settings(ADMIN_ROUND_SOCKET='/synthetic/admin', ADMIN_ROUND_UID=778), \
                patch('tenancy.model_endpoint_prompt.rpc', side_effect=lambda socket, request, **kw: service.handle(request, 777)) as round_rpc:
            registry.return_value = reachable()
            tested = self.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk), 'prompt': '1'})
            result = tested.json()['snapshots']['model_setup']['endpoints'][0]
            self.assertTrue(result['test_ok'])
            self.assertEqual(result['generation'], {'status': 'passed', 'response': 'OK', 'shortened': False})
            sent = round_rpc.call_args.args[1]
            self.assertEqual(sent['context']['messages'], [{'role': 'user', 'content': PROMPT}])
            self.assertEqual(sent['context']['tools'], [])
            self.assertFalse(ModelSelection.objects.exists(), 'Testing must not change the company default.')
            self.assertEqual(sent['grant']['membership'], str(self.admin.pk))
            self.assertEqual(sent['selection']['endpoint']['max_output_tokens'], 1024)
            self.assertEqual(round_rpc.call_args.kwargs['expected_uid'], 778)
            self.assertEqual([row['action'] for row in audits], ['admin-reserve', 'admin-finish'])
            self.assertEqual(audits[-1]['outcome'], 'completed')
            self.assertNotIn('sk-ant-synthetic-only', tested.content.decode())
            # Provider refusal retains its closed diagnostic and no partial text.
            from workspaces.denials import DiagnosticDenied
            transport.script = []
            transport.failure = DiagnosticDenied('provider-authentication')
            tested = self.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk), 'prompt': '1'})
            failed = tested.json()['snapshots']['model_setup']['endpoints'][0]['generation']
            self.assertEqual((failed['status'], failed['code']), ('failed', 'provider-authentication'))
            self.assertNotIn('response', failed)
            self.assertEqual(audits[-1]['outcome'], 'unknown')
            before = round_rpc.call_count
            registry.return_value = reachable(outcome='key-refused', credential_unavailable=True)
            tested = self.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk), 'prompt': '1'})
            failed = tested.json()['snapshots']['model_setup']['endpoints'][0]
            self.assertFalse(failed['test_ok'])
            self.assertEqual(failed['generation']['status'], 'not-run')
            self.assertIn('could not be loaded', failed['generation']['connection_error'])
            self.assertEqual(round_rpc.call_count, before, 'Connectivity failure must not send a prompt.')
            # The OpenAI API uses its own provider binding, through the same
            # service and actual profile as the reported GPT-6 Sol problem.
            api_key = ModelProviderKey.objects.create(organization=self.company, provider='openai-api',
                provider_workspace='synthetic-project', key_id='synthetic-api-key', key_version=1,
                registered_by=self.admin)
            api_model = register_model_endpoint(self.admin, label='gpt-api-test', kind='openai',
                base_url='https://api.openai.com', model='gpt-6-sol', context_tokens=262144,
                max_output_tokens=16384, use_key=True, model_key=api_key.named_key_id)
            registry.return_value = reachable()
            transport.failure = None
            transport.script = [
                {'type': 'response.output_text.delta', 'delta': 'OK'},
                {'type': 'response.completed', 'response': {'usage': {'input_tokens': 15, 'output_tokens': 1}}}]
            tested = self.post(reverse('model-endpoint-test'), {'endpoint': str(api_model.pk), 'prompt': '1'})
            result = next(row for row in tested.json()['snapshots']['model_setup']['endpoints'] if row['id'] == str(api_model.pk))
            self.assertEqual((result['test_ok'], result['generation']['response']), (True, 'OK'))
            self.assertEqual(key_reads[-1]['binding']['provider'], 'openai-api')
            self.assertEqual(round_rpc.call_args.args[1]['selection']['endpoint']['model'], 'gpt-6-sol')
            # A completed stream without text is not a successful prompt test.
            transport.script = [{'type': 'response.completed', 'response': {'usage': {'input_tokens': 15, 'output_tokens': 1}}}]
            tested = self.post(reverse('model-endpoint-test'), {'endpoint': str(api_model.pk), 'prompt': '1'})
            result = next(row for row in tested.json()['snapshots']['model_setup']['endpoints'] if row['id'] == str(api_model.pk))
            self.assertEqual(result['generation']['status'], 'failed')
            self.assertIn('no text', result['generation']['message'])
            # Every server type gets the same prompt test, with the real profile.
            transport.script = [
                {'type': 'response.output_text.delta', 'delta': 'OK'},
                {'type': 'response.completed', 'response': {'usage': {'input_tokens': 15, 'output_tokens': 1}}}]
            for kind, base_url in (('llama-server', 'http://10.20.0.5:8080'), ('ollama', 'http://10.20.0.6:11434')):
                local = register_model_endpoint(self.admin, label=f'{kind}-test', kind=kind, base_url=base_url,
                    model='/models/test.gguf' if kind == 'llama-server' else 'gemma:test',
                    context_tokens=8192, max_output_tokens=1024)
                registry.return_value = reachable(model_digest='a' * 64 if kind == 'ollama' else '')
                tested = self.post(reverse('model-endpoint-test'), {'endpoint': str(local.pk), 'prompt': '1'})
                result = next(row for row in tested.json()['snapshots']['model_setup']['endpoints'] if row['id'] == str(local.pk))
                self.assertEqual(result['generation'], {'status': 'passed', 'response': 'OK', 'shortened': False})
                self.assertIs(round_rpc.call_args.args[1]['prompt_test'], True)
            # An Ollama server on this host needs the host model gate, which the test service does not hold.
            before = round_rpc.call_count
            loopback = register_model_endpoint(self.admin, label='ollama-here', kind='ollama',
                base_url='http://127.0.0.1:11434', model='gemma:test', context_tokens=8192, max_output_tokens=1024)
            tested = self.post(reverse('model-endpoint-test'), {'endpoint': str(loopback.pk), 'prompt': '1'})
            result = next(row for row in tested.json()['snapshots']['model_setup']['endpoints'] if row['id'] == str(loopback.pk))
            self.assertEqual(result['generation']['status'], 'not-run')
            self.assertIn('on this host', result['generation']['message'])
            self.assertEqual(round_rpc.call_count, before)
        # Selectable and served: the custody socket is what an Anthropic endpoint needs, not another transport.
        selected = self.post(reverse('model-selection-update'), {'transport': 'endpoint', 'endpoint': str(record.pk)})
        self.assertContains(selected, 'Company default set to')
        self.assertIsNot(selected.json()['shell']['model_selection_available'], False)
        self.assertIs(selection_available(current_model_selection(self.company)), True)
        with override_settings(MODEL_PROVIDER_KEYS_ENABLED=False):
            self.assertIs(selection_available(current_model_selection(self.company)), False)
        # The registry answer for the turn names the endpoint's key reference.
        self.assertEqual(django_current_model_selection()(str(self.company.pk))['endpoint']['key']['handle'], str(key.handle))
        # Retiring the key from the page marks the endpoint unavailable and refuses selecting it.
        custody.return_value = None
        retired = self.post(reverse('model-key-disable'), {})
        self.assertContains(retired, 'Anthropic key k-2026 retired.')
        endpoint = retired.json()['snapshots']['model_setup']['endpoints'][0]
        self.assertEqual(endpoint['reason'], 'unavailable: its key is retired')
        self.assertEqual(endpoint['key']['state'], 'Retired')
        self.assertEqual(retired.json()['snapshots']['models']['selected'], f'endpoint:{record.pk}')
        self.assertTrue(next(row for row in retired.json()['snapshots']['models']['choices'] if row['id'] == f'endpoint:{record.pk}')['disabled'])
        refused = self.post(reverse('model-selection-update'), {'transport': 'endpoint', 'endpoint': str(record.pk)})
        self.assertContains(refused, 'cannot be selected: unavailable: its key is retired')
        self.assertEqual(ModelSelection.objects.count(), 1)
        # Dezk Managed AI one-step connect: capability check, dezk_gw_ prefix check, Models + Voice + Web Search,
        # BYOK preservation, toggling without re-entering the key, and resilient Web Search failure handling.
        from .models import HostnamePolicyDocument, SpeechSetting, WebSearchKey, WebSearchSetting
        HostnamePolicyDocument.objects.create(organization=self.company, created_by=self.admin,
                                              revision=1, mode='team-only')
        connect_url = reverse('managed-ai-connect')
        self.client.force_login(self.network_user)
        self.assertEqual(self.client.post(connect_url, {'api_key': 'dezk_gw_0000000000000000'}).status_code, 404)
        self.client.force_login(self.admin_user)
        bad = self.client.post(
            connect_url,
            {'api_key': 'sk-ant-not-gateway', 'enable_models': 'on'},
            headers={'Accept': 'application/json'},
        )
        self.assertEqual(bad.status_code, 200)
        self.assertFalse(bad.json()['ok'])
        self.assertIn('dezk_gw_', bad.json()['notice'])
        custody.return_value = {'ok': True}

        def _ws_rpc(sock, payload, **kwargs):
            if payload.get('action') == 'test':
                return {'outcome': 'empty'}
            return {'handle': payload.get('handle'), 'binding': payload.get('binding')}

        # Omitting enable_voice keeps default on-device TinyASR and browser voices (no SpeechSetting row created).
        from . import managed_ai_connect
        omitted_voice = managed_ai_connect.connect(
            self.admin,
            api_key='dezk_gw_0000000000000000',
            enable_models=True,
            model_id='anthropic/claude-opus-5.5',
        )
        self.assertTrue(omitted_voice['ok'], omitted_voice)
        self.assertFalse(SpeechSetting.objects.filter(organization=self.company).exists())
        with override_settings(WEB_SEARCH_ENABLED=True, WEB_SEARCH_CUSTODY_SOCKET='/private/search-custody.sock',
                               WEB_SEARCH_SERVICE_SOCKET='/private/search.sock', WEB_SEARCH_SERVICE_UID=0):
            with patch('tenancy.web_search._control_on', return_value=True), \
                    patch('tenancy.web_search.rpc', side_effect=_ws_rpc):
                ok_res = self.client.post(
                    connect_url,
                    {
                        'api_key': 'dezk_gw_0000000000000000',
                        'enable_models': 'on',
                        'model': 'anthropic/claude-opus-5.5',
                        'enable_voice': 'on',
                        'enable_search': 'on',
                    },
                    headers={'Accept': 'application/json'},
                )
        self.assertEqual(ok_res.status_code, 200)
        self.assertTrue(ok_res.json()['ok'], ok_res.json())
        managed_ep = ModelEndpoint.objects.filter(organization=self.company, label='dezk-managed-ai').order_by('-revision').first()
        self.assertIsNotNone(managed_ep)
        self.assertEqual((managed_ep.base_url, managed_ep.model, managed_ep.enabled, managed_ep.display_name),
                         ('https://models.dezk.ai', 'anthropic/claude-opus-5.5', True, 'Claude Opus 5.5'))
        self.assertTrue(managed_ep.key.key_id.startswith('dezk_gw_#'))
        self.assertNotIn('00000000', managed_ep.key.key_id)
        speech = SpeechSetting.objects.get(organization=self.company)
        self.assertEqual((speech.dictation, speech.base_url, speech.provider_voice, speech.voice_base_url),
                         (True, 'https://models.dezk.ai', True, 'https://models.dezk.ai'))
        # Customizing Voice model/voice on the managed key is preserved when updating the Models card.
        SpeechSetting.objects.filter(organization=self.company).update(model='gpt-4o-transcribe', voice_name='nova')
        with override_settings(WEB_SEARCH_ENABLED=True), patch('tenancy.web_search._control_on', return_value=True):
            keep_voice = self.client.post(
                connect_url,
                {'enable_models': 'on', 'model': 'anthropic/claude-sonnet-5.5', 'enable_voice': 'on', 'enable_search': 'on'},
                headers={'Accept': 'application/json'},
            )
        self.assertTrue(keep_voice.json()['ok'])
        managed_ep = ModelEndpoint.objects.filter(organization=self.company, label='dezk-managed-ai').order_by('-revision').first()
        self.assertEqual(managed_ep.display_name, 'Claude Sonnet 5.5')
        # A legacy 'Dezk Managed AI' display name upgrades to the model name; a custom admin name is preserved.
        from .managed_ai_connect import _default_model_display_name
        self.assertEqual(
            (_default_model_display_name('anthropic/claude-sonnet-5.5'),
             _default_model_display_name('openai/gpt-4o-mini'),
             _default_model_display_name('deepseek/deepseek-v3.2'),
             _default_model_display_name('google/gemini-2.5-pro'),
             _default_model_display_name('vendor/custom-model-70b')),
            ('Claude Sonnet 5.5', 'GPT-4o mini', 'DeepSeek V3.2', 'Gemini 2.5 Pro', 'Custom Model 70B'),
        )
        ModelEndpoint.objects.filter(pk=managed_ep.pk).update(display_name='Dezk Managed AI')
        with override_settings(WEB_SEARCH_ENABLED=True), patch('tenancy.web_search._control_on', return_value=True):
            upgraded_name = self.client.post(
                connect_url,
                {'enable_models': 'on', 'model': 'anthropic/claude-sonnet-5.5', 'enable_voice': 'on', 'enable_search': 'on'},
                headers={'Accept': 'application/json'},
            )
        self.assertTrue(upgraded_name.json()['ok'])
        managed_ep = ModelEndpoint.objects.filter(organization=self.company, label='dezk-managed-ai').order_by('-revision').first()
        self.assertEqual(managed_ep.display_name, 'Claude Sonnet 5.5')
        ModelEndpoint.objects.filter(pk=managed_ep.pk).update(display_name='Team Flagship')
        with override_settings(WEB_SEARCH_ENABLED=True), patch('tenancy.web_search._control_on', return_value=True):
            kept_custom_name = self.client.post(
                connect_url,
                {'enable_models': 'on', 'model': 'anthropic/claude-haiku-5.5', 'enable_voice': 'on', 'enable_search': 'on'},
                headers={'Accept': 'application/json'},
            )
        self.assertTrue(kept_custom_name.json()['ok'])
        managed_ep = ModelEndpoint.objects.filter(organization=self.company, label='dezk-managed-ai').order_by('-revision').first()
        self.assertEqual(managed_ep.display_name, 'Team Flagship')
        ModelEndpoint.objects.filter(pk=managed_ep.pk).update(display_name='Claude Haiku 5.5')
        speech.refresh_from_db()
        self.assertEqual((speech.model, speech.voice_name), ('gpt-4o-transcribe', 'nova'))
        ws = WebSearchSetting.objects.get(organization=self.company)
        self.assertEqual((ws.provider, ws.enabled), ('dezk', True))
        self.assertTrue(WebSearchKey.objects.filter(organization=self.company, provider='dezk', state='active').exists())
        # Toggle Voice off without re-entering API key, while keeping Models & Web Search; also test BYOK preservation.
        ws_byok = WebSearchSetting.objects.get(organization=self.company)
        ws_byok.provider = 'brave'
        ws_byok.save()
        with override_settings(WEB_SEARCH_ENABLED=True), patch('tenancy.web_search._control_on', return_value=True):
            toggled = self.client.post(
                connect_url,
                {'enable_models': 'on', 'model': 'anthropic/claude-sonnet-5.5'},
                headers={'Accept': 'application/json'},
            )
        self.assertTrue(toggled.json()['ok'])
        speech.refresh_from_db()
        self.assertFalse(speech.dictation)
        self.assertFalse(speech.provider_voice)
        ws_byok.refresh_from_db()
        self.assertEqual((ws_byok.provider, ws_byok.enabled), ('brave', True))
        # Failure in Web search key validation still preserves Models + Voice and reports warning.
        with override_settings(WEB_SEARCH_ENABLED=True, WEB_SEARCH_CUSTODY_SOCKET='/private/search-custody.sock',
                               WEB_SEARCH_SERVICE_SOCKET='/private/search.sock', WEB_SEARCH_SERVICE_UID=0):
            with patch('tenancy.web_search._control_on', return_value=True), \
                    patch('tenancy.web_search.rpc', side_effect=ProviderDenied('search custody down')):
                partial_res = self.client.post(
                    connect_url,
                    {'api_key': 'dezk_gw_1111111111111111', 'enable_models': 'on', 'enable_voice': 'on', 'enable_search': 'on'},
                    headers={'Accept': 'application/json'},
                )
        self.assertFalse(partial_res.json()['ok'])
        self.assertIn('Web search', partial_res.json()['notice'])
        speech.refresh_from_db()
        self.assertTrue(speech.dictation)
        boot_managed = self.boot().json()['snapshots']['model_setup']['managed_ai']
        self.assertEqual((boot_managed['has_key'], boot_managed['models']['enabled'], boot_managed['voice']['mode'],
                          boot_managed['voice']['dictation_managed'], boot_managed['voice']['read_aloud_managed']),
                         (True, True, 'managed', True, True))
        # A new key is tested at the current gateway address and model, not at the saved ones that the save replaces.
        self.live_registry = False
        self.probed.clear()
        with override_settings(DEZK_MANAGED_AI_GATEWAY_URL='https://moved.example.com'):
            moved = self.client.post(
                connect_url,
                {'api_key': 'dezk_gw_2222222222222222', 'enable_models': 'on', 'model': 'anthropic/claude-haiku-5.5',
                 'enable_voice': 'on'},
                headers={'Accept': 'application/json'},
            )
            probed = list(self.probed)
            with patch('tenancy.model_access.origin_allowed', return_value=False):
                blocked = self.client.post(connect_url, {'api_key': 'dezk_gw_3333333333333333', 'enable_models': 'on'},
                                           headers={'Accept': 'application/json'})
        self.assertIn('do not permit', blocked.json()['notice'])
        self.assertEqual(self.probed, probed)
        self.assertTrue(moved.json()['ok'], moved.json())
        self.assertEqual({(target['base_url'], target['model']) for target in self.probed},
                         {('https://moved.example.com', 'anthropic/claude-haiku-5.5')})
        moved_ep = ModelEndpoint.objects.filter(organization=self.company, label='dezk-managed-ai').order_by('-revision').first()
        self.assertEqual((moved_ep.base_url, moved_ep.model, moved_ep.enabled),
                         ('https://moved.example.com', 'anthropic/claude-haiku-5.5', True))
        self.live_registry = True
        # Independent split voice checkboxes preserve BYOK halves and allow explicit takeover or opt-out.
        from django.utils import timezone
        from . import model_provider_keys
        byok_voice_key = model_provider_keys.register_key(
            self.admin,
            'sk-byok-0000000000000000',
            provider_workspace='BYOK',
            key_id='sk-byok-00',
            provider=ModelProviderKey.Provider.OPENAI,
            name='BYOK Voice',
        ).named_key
        SpeechSetting.objects.filter(organization=self.company).update(
            dictation=True, key=managed_ep.key.named_key, base_url='https://models.dezk.ai',
            model='gpt-4o-transcribe', provider_voice=True, voice_key=byok_voice_key,
            voice_base_url='https://api.openai.com', voice_model='tts-1', voice_name='shimmer',
        )
        partial_snap = self.boot().json()['snapshots']['model_setup']['managed_ai']['voice']
        self.assertEqual((partial_snap['mode'], partial_snap['dictation_managed'], partial_snap['read_aloud_managed']),
                         ('partial', True, False))
        keep_partial = self.client.post(
            connect_url,
            {'enable_models': 'on', 'model': 'anthropic/claude-opus-5.5', 'voice_controls': 'split',
             'enable_dictation': 'on'},
            headers={'Accept': 'application/json'},
        )
        self.assertTrue(keep_partial.json()['ok'])
        speech.refresh_from_db()
        self.assertTrue(speech.dictation)
        self.assertEqual(speech.key_id, managed_ep.key.named_key_id)
        self.assertTrue(speech.provider_voice)
        self.assertEqual((speech.voice_key_id, speech.voice_base_url, speech.voice_model, speech.voice_name),
                         (byok_voice_key.pk, 'https://api.openai.com', 'tts-1', 'shimmer'))
        takeover_both = self.client.post(
            connect_url,
            {'enable_models': 'on', 'model': 'anthropic/claude-opus-5.5', 'voice_controls': 'split',
             'enable_dictation': 'on', 'enable_read_aloud': 'on'},
            headers={'Accept': 'application/json'},
        )
        self.assertTrue(takeover_both.json()['ok'])
        speech.refresh_from_db()
        self.assertEqual((speech.voice_key_id, speech.voice_base_url),
                         (managed_ep.key.named_key_id, 'https://models.dezk.ai'))
        SpeechSetting.objects.filter(organization=self.company).update(
            dictation=True, key=managed_ep.key.named_key, base_url='https://models.dezk.ai',
            provider_voice=True, voice_key=byok_voice_key, voice_base_url='https://api.openai.com',
            voice_model='tts-1', voice_name='shimmer',
        )
        off_partial = self.client.post(
            connect_url,
            {'enable_models': 'on', 'voice_controls': 'split'},
            headers={'Accept': 'application/json'},
        )
        self.assertTrue(off_partial.json()['ok'])
        speech.refresh_from_db()
        self.assertFalse(speech.dictation)
        self.assertTrue(speech.provider_voice)
        self.assertEqual((speech.voice_key_id, speech.voice_base_url, speech.voice_model, speech.voice_name),
                         (byok_voice_key.pk, 'https://api.openai.com', 'tts-1', 'shimmer'))
        # The form sends no model once a managed model exists: turning Models off and on keeps the saved one.
        for posted, enabled in (({}, False), ({'enable_models': 'on'}, True)):
            self.client.post(connect_url, {**posted, 'voice_controls': 'split'}, headers={'Accept': 'application/json'})
            self.assertEqual(self.boot().json()['snapshots']['model_setup']['managed_ai']['models'],
                             {'enabled': enabled, 'exists': True, 'model': 'anthropic/claude-opus-5.5'})
        boot_snap = self.boot().json()['snapshots']
        self.assertTrue(next(k for k in boot_snap['model_setup']['model_keys'] if k['name'] == 'Dezk Managed AI')['managed'])
        self.assertTrue(next(k for k in boot_snap['voice']['keys'] if k['name'] == 'Dezk Managed AI')['managed'])
        # Non-dezk key named "Dezk Managed AI" is never treated as a managed key.
        ModelKey.objects.filter(pk=managed_ep.key.named_key_id).update(deleted_at=timezone.now(), default=False)
        model_provider_keys.register_key(
            self.admin,
            'sk-byok-1111111111111111',
            provider_workspace='Spoof',
            key_id='sk-byok-99',
            provider=ModelProviderKey.Provider.OPENAI,
            name='Dezk Managed AI',
        )
        spoof_snap = self.boot().json()['snapshots']
        self.assertFalse(spoof_snap['model_setup']['managed_ai']['has_key'])
        self.assertFalse(next(k for k in spoof_snap['model_setup']['model_keys'] if k['name'] == 'Dezk Managed AI')['managed'])
        self.assertFalse(next(k for k in spoof_snap['voice']['keys'] if k['name'] == 'Dezk Managed AI')['managed'])
        spoof_refused = self.client.post(
            connect_url,
            {'enable_models': 'on'},
            headers={'Accept': 'application/json'},
        )
        self.assertFalse(spoof_refused.json()['ok'])
        self.assertIn('Rename', spoof_refused.json()['notice'])
        with override_settings(DEZK_MANAGED_AI_GATEWAY_URL='http://insecure.example.com'):
            self.assertIsNone(self.boot().json()['snapshots']['model_setup']['managed_ai'])
        # 1-click "Connect with console.dezk.ai" PKCE handoff: snapshot gating, start redirect,
        # fail-closed callback validation, code exchange, and service selection preservation.
        import hashlib
        import http.client
        import io
        import json
        import time
        from urllib.parse import parse_qs, urlsplit
        from .managed_ai_connect import (
            HANDOFF_SESSION_KEY,
            _exchange_connect_code,
            _portal_connect_urls,
        )

        ModelKey.objects.filter(organization=self.company, name='Dezk Managed AI').update(
            deleted_at=timezone.now(), default=False,
        )
        self.assertEqual(
            _portal_connect_urls(),
            ('https://console.dezk.ai/managed-ai/connect/', 'https://console.dezk.ai/managed-ai/connect/exchange/'),
        )
        with override_settings(DEZK_MANAGED_AI_PORTAL_URL='http://127.0.0.1:8080/managed-ai/portal/'):
            self.assertEqual(
                _portal_connect_urls(),
                ('http://127.0.0.1:8080/managed-ai/connect/', 'http://127.0.0.1:8080/managed-ai/connect/exchange/'),
            )
        # A key of the public console does not work at another gateway: without its own console, nothing links there.
        with override_settings(DEZK_MANAGED_AI_GATEWAY_URL='https://gateway.example.test'):
            own = self.boot().json()['snapshots']['model_setup']['managed_ai']
            self.assertEqual((own['origin'], own['connect_start_action']), ('https://gateway.example.test', ''))
            self.assertNotIn('console.dezk.ai', own['portal_url'])  # An extension can link its own page here.
            with override_settings(DEZK_MANAGED_AI_PORTAL_URL='https://console.example.test/managed-ai/portal/'):
                self.assertEqual(_portal_connect_urls()[0], 'https://console.example.test/managed-ai/connect/')
        with override_settings(DEZK_MANAGED_AI_PORTAL_URL='http://insecure.example.com/managed-ai/portal/'):
            self.assertIsNone(_portal_connect_urls())
        with override_settings(DEZK_MANAGED_AI_PORTAL_URL='/managed-ai/portal/'):
            self.assertIsNone(_portal_connect_urls())
            local_snap = self.boot().json()['snapshots']['model_setup']['managed_ai']
            self.assertEqual(local_snap['connect_start_action'], '')

        ext_snap = self.boot().json()['snapshots']['model_setup']['managed_ai']
        start_url = reverse('managed-ai-connect-start')
        callback_url = reverse('managed-ai-connect-callback')
        self.assertEqual(ext_snap['connect_start_action'], start_url)

        self.client.force_login(self.network_user)
        self.assertEqual(self.client.post(start_url, {'enable_models': 'on'}).status_code, 404)
        self.assertEqual(self.client.get(callback_url).status_code, 404)
        self.client.force_login(self.admin_user)

        with override_settings(
            PUBLIC_ORIGIN='https://install.example.test',
            DEZK_INSTALL_NAME='Acme Install',
            DEZK_MANAGED_AI_CONNECT_PROFILE='',
        ):
            started = self.client.post(
                start_url,
                {
                    'enable_models': 'on',
                    'model': 'anthropic/claude-opus-5.5',
                    'voice_controls': 'split',
                    'enable_dictation': 'on',
                    'enable_search': 'on',
                },
            )
        self.assertEqual(started.status_code, 302)
        self.assertEqual(started.headers.get('Referrer-Policy'), 'no-referrer')
        self.assertIn('no-store', started.headers.get('Cache-Control', ''))
        target = urlsplit(started['Location'])
        params = parse_qs(target.query)
        self.assertEqual((target.scheme, target.netloc, target.path), ('https', 'console.dezk.ai', '/managed-ai/connect/'))
        handoff = self.client.session[HANDOFF_SESSION_KEY]
        expected_challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(handoff['code_verifier'].encode('ascii')).digest())
            .rstrip(b'=')
            .decode('ascii')
        )
        self.assertEqual(params['redirect_uri'], ['https://install.example.test' + callback_url])
        self.assertEqual(params['state'], [handoff['state']])
        self.assertEqual(params['code_challenge'], [expected_challenge])
        self.assertEqual(params['code_challenge_method'], ['S256'])
        self.assertEqual(params['profile'], ['community'])
        self.assertEqual(params['install_name'], ['Acme Install'])
        self.assertEqual(
            (handoff['enable_models'], handoff['model_id'], handoff['enable_dictation'],
             handoff['enable_read_aloud'], handoff['enable_search']),
            (True, 'anthropic/claude-opus-5.5', True, False, True),
        )
        with override_settings(PUBLIC_ORIGIN='https://install.example.test', DEZK_MANAGED_AI_CONNECT_PROFILE='saas'):
            saas_started = self.client.post(start_url, {'enable_models': 'on'})
        self.assertEqual((saas_started.status_code, parse_qs(urlsplit(saas_started['Location']).query)['profile']), (302, ['saas']))

        # Fail-closed callback checks: state mismatch, expired handoff, mismatched user/org, cancel, and exchange failure.
        mismatch = self.client.get(callback_url, {'code': 'c' * 40, 'state': 'wrong-state'})
        self.assertEqual(mismatch.status_code, 302)
        self.assertEqual(mismatch.headers.get('Referrer-Policy'), 'no-referrer')
        self.assertNotIn(HANDOFF_SESSION_KEY, self.client.session)
        self.assertIn('expired or did not match', self.client.session['settings_notice'])
        self.assertFalse(ModelKey.objects.filter(organization=self.company, name='Dezk Managed AI', deleted_at__isnull=True).exists())

        def _seed_handoff(**overrides):
            sess = self.client.session
            sess[HANDOFF_SESSION_KEY] = {
                'state': 'valid-state-token',
                'code_verifier': 'verifier-' + ('v' * 40),
                'redirect_uri': 'https://install.example.test' + callback_url,
                'org_id': str(self.company.pk),
                'user_id': str(self.admin_user.pk),
                'created_at': time.time(),
                'enable_models': True,
                'model_id': 'anthropic/claude-opus-5.5',
                'enable_dictation': True,
                'enable_read_aloud': False,
                'enable_search': True,
                **overrides,
            }
            sess.save()

        _seed_handoff(created_at=time.time() - 601)
        expired = self.client.get(callback_url, {'code': 'c' * 40, 'state': 'valid-state-token'})
        self.assertEqual(expired.status_code, 302)
        self.assertIn('expired or did not match', self.client.session['settings_notice'])
        self.assertNotIn(HANDOFF_SESSION_KEY, self.client.session)

        _seed_handoff(user_id='other-user')
        wrong_user = self.client.get(callback_url, {'code': 'c' * 40, 'state': 'valid-state-token'})
        self.assertEqual(wrong_user.status_code, 302)
        self.assertIn('expired or did not match', self.client.session['settings_notice'])

        _seed_handoff(org_id='other-org')
        wrong_org = self.client.get(callback_url, {'code': 'c' * 40, 'state': 'valid-state-token'})
        self.assertEqual(wrong_org.status_code, 302)
        self.assertIn('expired or did not match', self.client.session['settings_notice'])

        _seed_handoff()
        cancelled = self.client.get(callback_url, {'error': 'access_denied', 'state': 'valid-state-token'})
        self.assertEqual(cancelled.status_code, 302)
        self.assertIn('cancelled', self.client.session['settings_notice'])
        self.assertNotIn(HANDOFF_SESSION_KEY, self.client.session)

        _seed_handoff()
        with patch('tenancy.managed_ai_connect._exchange_connect_code', side_effect=ProviderDenied('exchange down')):
            failed_exchange = self.client.get(callback_url, {'code': 'c' * 40, 'state': 'valid-state-token'})
        self.assertEqual(failed_exchange.status_code, 302)
        self.assertIn('could not be connected', self.client.session['settings_notice'])
        self.assertFalse(ModelKey.objects.filter(organization=self.company, name='Dezk Managed AI', deleted_at__isnull=True).exists())

        # Direct _exchange_connect_code response validation (happy path + malformed/oversized/bad token).
        class _FakeResp:
            def __init__(self, body, status=200, read_error=None):
                self.status = status
                self._buf = io.BytesIO(body)
                self._read_error = read_error

            def read(self, n=-1):
                if self._read_error is not None:
                    raise self._read_error
                return self._buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class _FakeOpener:
            def __init__(self, body=b'', open_error=None, read_error=None):
                self._body = body
                self._open_error = open_error
                self._read_error = read_error

            def open(self, req, timeout=None):
                if self._open_error is not None:
                    raise self._open_error
                return _FakeResp(self._body, read_error=self._read_error)

        with patch('tenancy.managed_ai_connect.urllib.request.build_opener',
                   return_value=_FakeOpener(json.dumps({'token': 'dezk_gw_2222222222222222', 'organization_name': 'Acme Cloud'}).encode())):
            self.assertEqual(
                _exchange_connect_code('https://console.dezk.ai/managed-ai/connect/exchange/',
                                       code='c' * 40, code_verifier='v' * 48, redirect_uri='https://install.example.test/cb'),
                {'token': 'dezk_gw_2222222222222222', 'organization_name': 'Acme Cloud'},
            )
        with patch('tenancy.managed_ai_connect.urllib.request.build_opener',
                   return_value=_FakeOpener(b'x' * 9000)):
            with self.assertRaises(ProviderDenied):
                _exchange_connect_code('https://console.dezk.ai/managed-ai/connect/exchange/',
                                       code='c' * 40, code_verifier='v' * 48, redirect_uri='https://install.example.test/cb')
        with patch('tenancy.managed_ai_connect.urllib.request.build_opener',
                   return_value=_FakeOpener(json.dumps({'token': 'bad_prefix'}).encode())):
            with self.assertRaises(ValidationError):
                _exchange_connect_code('https://console.dezk.ai/managed-ai/connect/exchange/',
                                       code='c' * 40, code_verifier='v' * 48, redirect_uri='https://install.example.test/cb')
        for http_err in (http.client.IncompleteRead(b''), http.client.BadStatusLine('')):
            opener = (_FakeOpener(read_error=http_err)
                      if isinstance(http_err, http.client.IncompleteRead)
                      else _FakeOpener(open_error=http_err))
            with patch('tenancy.managed_ai_connect.urllib.request.build_opener', return_value=opener):
                with self.assertRaises(ProviderDenied):
                    _exchange_connect_code('https://console.dezk.ai/managed-ai/connect/exchange/',
                                           code='c' * 40, code_verifier='v' * 48,
                                           redirect_uri='https://install.example.test/cb')

        # Successful callback exchanges code, stores key, applies start selections, and clears handoff.
        _seed_handoff()
        with override_settings(WEB_SEARCH_ENABLED=True, WEB_SEARCH_CUSTODY_SOCKET='/private/search-custody.sock',
                               WEB_SEARCH_SERVICE_SOCKET='/private/search.sock', WEB_SEARCH_SERVICE_UID=0):
            with patch('tenancy.managed_ai_connect._exchange_connect_code',
                       return_value={'token': 'dezk_gw_2222222222222222', 'organization_name': 'Acme Cloud'}) as exchange_mock, \
                    patch('tenancy.web_search._control_on', return_value=True), \
                    patch('tenancy.web_search.rpc', side_effect=_ws_rpc):
                done = self.client.get(callback_url, {'code': 'c' * 40, 'state': 'valid-state-token'})
        self.assertEqual(done.status_code, 302)
        self.assertEqual(done.headers.get('Referrer-Policy'), 'no-referrer')
        self.assertIn('no-store', done.headers.get('Cache-Control', ''))
        self.assertNotIn(HANDOFF_SESSION_KEY, self.client.session)
        self.assertEqual((self.client.session['settings_tab'], self.client.session['models_task']), ('models', 'manage'))
        self.assertIn('Acme Cloud', self.client.session['settings_notice'])
        exchange_mock.assert_called_once_with(
            'https://console.dezk.ai/managed-ai/connect/exchange/',
            code='c' * 40,
            code_verifier='verifier-' + ('v' * 40),
            redirect_uri='https://install.example.test' + callback_url,
        )
        new_ep = ModelEndpoint.objects.filter(organization=self.company, label='dezk-managed-ai').order_by('-revision').first()
        self.assertEqual((new_ep.model, new_ep.enabled), ('anthropic/claude-opus-5.5', True))
        self.assertTrue(new_ep.key.key_id.startswith('dezk_gw_#'))
        speech.refresh_from_db()
        self.assertEqual((speech.dictation, speech.key_id), (True, new_ep.key.named_key_id))
        ws = WebSearchSetting.objects.get(organization=self.company)
        self.assertEqual((ws.provider, ws.enabled), ('dezk', True))

    @override_settings(MODEL_SELECTION_REGISTRY_SOCKET='')
    def test_without_a_registry_the_test_button_reports_it_and_records_nothing(self):
        record = register_model_endpoint(self.admin, **OLLAMA)
        with self.assertRaises(ValidationError) as caught:
            test_model_endpoint(self.admin, record=record)
        self.assertIn("Testing models isn't available right now", '; '.join(caught.exception.messages))
        self.client.force_login(self.admin_user)
        home = self.boot()
        self.assertFalse(home.json()['snapshots']['model_setup']['tests_offered'])
        self.assertFalse(ModelEndpointTest.objects.exists())

    def test_a_refused_form_reports_the_reason_and_stores_nothing(self):
        self.client.force_login(self.admin_user)
        response = self.post(reverse('model-endpoint-update'), {**OLLAMA, 'context_tokens': 100, 'enabled': 'on'})
        self.assertContains(response, 'Context must be between 4096 and 2097152 tokens.')
        response = self.post(reverse('model-endpoint-update'), {**OLLAMA, 'base_url': 'http://ollama.example.test', 'enabled': 'on'})
        self.assertContains(response, 'Plain http is allowed only for a loopback or private (RFC 1918) address')
        self.assertFalse(ModelEndpoint.objects.exists())

    def test_only_security_administrators_see_or_post_the_endpoints(self):
        record = register_model_endpoint(self.admin, **OLLAMA)
        for user in (self.network_user, self.member_user):
            self.client.force_login(user)
            home = self.boot().json()
            self.assertNotIn('models', home['shell']['company_tabs'])
            self.assertNotIn('model_setup', home['snapshots'])
            self.assertEqual(self.client.post(reverse('model-endpoint-update'), {**OLLAMA, 'enabled': 'on'}).status_code, 404)
            self.assertEqual(self.client.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk)}).status_code, 404)
            self.assertEqual(self.client.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk), 'prompt': '1'}).status_code, 404)
            self.assertEqual(self.client.post(reverse('model-endpoint-enable', args=[record.pk]), {}).status_code, 404)
            self.assertEqual(self.client.post(reverse('model-endpoint-remove', args=[record.pk]), {}).status_code, 404)
            self.assertEqual(self.client.post(reverse('connector-endpoint-test'), {'provider': 'docs'}).status_code, 404)
        self.assertEqual(ModelEndpoint.objects.count(), 1)
        self.assertFalse(ModelEndpointTest.objects.exists())
        # Another tenant's endpoint is not found.
        other_admin_user = User.objects.create_user(username='o', password='x')
        cutover_roles(Membership.objects.create(user=other_admin_user, organization=self.other, role=Membership.Role.SECURITY_ADMIN))
        self.client.force_login(other_admin_user)
        self.assertEqual(self.client.post(reverse('model-endpoint-test'), {'endpoint': str(record.pk)}).status_code, 404)
        self.assertEqual(self.client.post(reverse('model-endpoint-enable', args=[record.pk]), {}).status_code, 404)

        self.assertEqual(self.client.post(reverse('model-endpoint-remove', args=[record.pk]), {}).status_code, 404)

    def named_key(self, provider, name, version, *, default, state=ModelProviderKey.State.ACTIVE):
        named = ModelKey.objects.create(organization=self.company, provider=provider, name=name, default=default)
        ModelProviderKey.objects.create(organization=self.company, provider=provider, named_key=named,
                                        provider_workspace='w', key_id=name.lower(), key_version=version,
                                        registered_by=self.admin, state=state)

    def refusal(self, form):
        response = self.client.post(reverse('model-endpoint-update'), {**form, 'enabled': 'on'})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(ModelEndpoint.objects.filter(organization=self.company).exists())
        return self.boot().json()['notices']['settings']

    def test_a_retired_default_key_names_an_active_key_in_the_legacy_use_key_form(self):
        """A client that leaves out `model_key` sends the legacy `use_key` field. The
        Models page sends `model_key` for each kind that takes a key."""
        self.client.force_login(self.admin_user)
        # The default key's only version is retired; a second named key is active but not the default.
        self.named_key('anthropic', 'Old', 1, default=True, state=ModelProviderKey.State.RETIRED)
        self.named_key('anthropic', 'Second', 2, default=False)
        self.assertEqual(self.refusal({**ANTHROPIC, 'use_key': 'on'}),
                         'Your company has no active default Anthropic key. '
                         'Choose an active Anthropic key under Authentication.')

    def test_an_anthropic_model_with_an_empty_model_key_is_refused(self):
        # A client can post an empty `model_key`. The page disables Add model in this state.
        self.client.force_login(self.admin_user)
        self.assertEqual(self.refusal({**ANTHROPIC, 'model_key': ''}),
                         'An Anthropic model needs a key. Choose an Anthropic key under Authentication.')

    def test_an_openai_compatible_server_names_no_key_first_in_the_legacy_use_key_form(self):
        self.client.force_login(self.admin_user)
        server = {'label': 'vllm', 'kind': 'openai', 'base_url': 'https://vllm.example.test', 'model': 'qwen',
                  'context_tokens': 65536, 'max_output_tokens': 1024, 'use_key': 'on'}
        self.assertEqual(self.refusal(server), (
            'Your company has no active OpenAI-compatible key. For a server without authentication, choose No key. '
            'Otherwise add an OpenAI-compatible key under Authentication, or ask whoever runs Dezk for your company.'))
        self.named_key('openai', 'Second', 1, default=False)
        self.assertEqual(self.refusal(server), (
            'Your company has no active default OpenAI-compatible key. For a server without authentication, '
            'choose No key. Otherwise choose an active OpenAI-compatible key under Authentication.'))
        # Only the person who entered a compatible key sends it to a new server.
        second = ModelKey.objects.get(organization=self.company, name='Second')
        fields = {'kind': 'openai', 'model': 'qwen', 'context_tokens': 65536, 'max_output_tokens': 1024,
                  'use_key': True, 'model_key': second.pk}
        register_model_endpoint(self.admin, label='vllm', base_url='https://vllm.example.test', **fields)
        colleague = cutover_roles(Membership.objects.create(
            user=User.objects.create_user(username='colleague', password='synthetic-test-password'),
            organization=self.company, role=Membership.Role.SECURITY_ADMIN))
        register_model_endpoint(colleague, label='vllm-two', base_url='https://vllm.example.test', **fields)
        with self.assertRaisesMessage(ValidationError, 'Only the person who entered this key'):
            register_model_endpoint(colleague, label='mine', base_url='https://mine.example.test', **fields)
        register_model_endpoint(self.admin, label='second-server', base_url='https://gpu.example.test', **fields)
        # Keyed discovery through the Django view uses the same membership and key-to-server authorization.
        seen_rpc = []
        def fake_discover_rpc(socket_path, request, **kwargs):
            seen_rpc.append(request)
            return {'outcome': 'ok', 'models': [{'id': 'qwen', 'label': 'Qwen', 'context_tokens': 65536, 'max_output_tokens': 2048}]}
        with self.settings(MODEL_SELECTION_REGISTRY_SOCKET='/tmp/test-registry.sock'), \
                patch('tenancy.model_endpoints.rpc', side_effect=fake_discover_rpc):
            self.client.force_login(self.admin_user)
            ok = self.client.post(reverse('model-endpoint-discover'),
                                  {'kind': 'openai', 'base_url': 'https://new.example.test/v1', 'model_key': str(second.pk)})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json()['models'][0]['id'], 'qwen')
            self.assertEqual(len(seen_rpc), 1)
            self.assertEqual(seen_rpc[0]['action'], 'list_models')
            self.client.force_login(colleague.user)
            refused = self.client.post(reverse('model-endpoint-discover'),
                                       {'kind': 'openai', 'base_url': 'https://mine.example.test/v1', 'model_key': str(second.pk)})
            self.assertEqual(refused.status_code, 400)
            self.assertIn('Only the person who entered this key', refused.json()['message'])
            self.assertEqual(len(seen_rpc), 1)
            allowed_existing = self.client.post(reverse('model-endpoint-discover'),
                                                {'kind': 'openai', 'base_url': 'https://vllm.example.test/v1', 'model_key': str(second.pk)})
            self.assertEqual(allowed_existing.status_code, 200)
            self.assertEqual(len(seen_rpc), 2)

    def test_every_key_type_has_an_article_for_its_refusal(self):
        self.assertEqual(set(KEY_ARTICLES), set(ModelProviderKey.Provider))


class ModelEndpointTransactionTests(TransactionTestCase):
    """Each model writer (register, revise, enable and remove) locks the company row
    with select_for_update. PostgreSQL refuses that lock outside a transaction, and a
    TestCase hides a missing one, so these tests run without the per-test transaction.
    The PostgreSQL CI job runs this class, where a lost transaction raises
    TransactionManagementError."""

    def setUp(self):
        reachable_registry(self)
        self.user = User.objects.create_user(username='tx-sec', password='synthetic-test-password')
        self.company = Organization.objects.create(name='Transaction Company', slug='transaction')
        self.admin = cutover_roles(Membership.objects.create(user=self.user, organization=self.company,
                                               role=Membership.Role.SECURITY_ADMIN))

    def test_registering_a_model_runs_in_its_own_transaction(self):
        seen = []
        original = Organization.objects.select_for_update

        def locked(*args, **kwargs):
            seen.append(transaction.get_connection().in_atomic_block)
            return original(*args, **kwargs)
        self.assertFalse(transaction.get_connection().in_atomic_block)
        with patch.object(Organization.objects, 'select_for_update', side_effect=locked):
            register_model_endpoint(self.admin, **OLLAMA)
        self.assertEqual(seen, [True])
        from django.db import connection
        if connection.vendor == 'postgresql':
            from tenancy.model_provider_keys import register_key
            observed = []
            def inspect_candidate(member, target):
                # A publisher uses a different database connection. The new
                # ACTIVE version must be committed before its Test begins.
                observer = connection.copy()
                try:
                    with observer.cursor() as cursor:
                        cursor.execute('SELECT state FROM tenancy_modelproviderkey WHERE handle=%s AND organization_id=%s',
                                       [target['key']['handle'], self.company.pk])
                        observed.append(cursor.fetchone())
                finally:
                    observer.close()
                return reachable()
            with override_settings(MODEL_PROVIDER_CUSTODY_SOCKET='/synthetic/custody',
                                   MODEL_SELECTION_REGISTRY_SOCKET='/synthetic/registry'), \
                    patch('tenancy.model_provider_keys.custody'), \
                    patch('tenancy.model_endpoints.registry_probe', side_effect=inspect_candidate):
                old = register_key(self.admin, 'synthetic-key', provider='openai', name='Commit test',
                                   provider_workspace='fixture', key_id='first')
                register_model_endpoint(self.admin, label='commit-observer', kind='openai',
                    base_url='https://models.example.test', model='qwen3.8-flash-next',
                    context_tokens=65536, max_output_tokens=1024, use_key=True, model_key=old.named_key_id)
                register_key(self.admin, 'synthetic-new-key', named_key=old.named_key,
                             provider_workspace='fixture', key_id='second')
            self.assertEqual(observed, [('active',)])

    def test_the_page_saves_edits_disables_and_removes_a_model(self):
        """Each model writer locks the company row in its own transaction."""
        self.client.force_login(self.user)
        self.assertFalse(transaction.get_connection().in_atomic_block)

        def current():
            return ModelEndpoint.objects.filter(organization=self.company).order_by('-revision').first()

        def notice():
            return self.client.get(reverse('api-bootstrap')).json()['notices']['settings']
        response = self.client.post(reverse('model-endpoint-update'), {**OLLAMA, 'enabled': 'on'})
        self.assertEqual(response.status_code, 302)
        record = current()
        self.assertEqual((record.label, record.kind, record.model, record.enabled, record.removed),
                         (OLLAMA['label'], 'ollama', OLLAMA['model'], True, False))
        self.assertTrue(notice().startswith('Saved model lab-ollama'))
        response = self.client.post(reverse('model-endpoint-update'), {
            **OLLAMA, 'max_output_tokens': 2048, 'enabled': 'on', 'endpoint': str(record.pk)})
        self.assertEqual(response.status_code, 302)
        edited = current()
        self.assertEqual((edited.revision > record.revision, edited.max_output_tokens), (True, 2048))
        self.assertTrue(notice().startswith('Saved model lab-ollama'))
        response = self.client.post(reverse('model-endpoint-enable', args=[edited.pk]), {})
        self.assertEqual(response.status_code, 302)
        disabled = current()
        self.assertEqual((disabled.revision > edited.revision, disabled.enabled), (True, False))
        self.assertTrue(notice().startswith('Saved model lab-ollama: disabled.'))
        response = self.client.post(reverse('model-endpoint-remove', args=[disabled.pk]), {})
        self.assertEqual(response.status_code, 302)
        removed = current()
        self.assertEqual((removed.revision > disabled.revision, removed.removed), (True, True))
        self.assertTrue(notice().startswith('Removed model lab-ollama.'))
        # ADR 0310: admin-triggered model tuning recommends ergonomic settings and applies only confirmed changes.
        from .model_endpoint_tuning import (
            TUNING_BUDGET_MICRO_USD, apply_tuned_settings, run_tuning_probes, tune_model_endpoint,
        )
        # Loopback Ollama returns not-run (ADR 0076 host gate).
        loopback = register_model_endpoint(
            self.admin, label='local-ollama', kind='ollama', base_url='http://127.0.0.1:11434',
            model='qwen3.8:latest', context_tokens=32768, max_output_tokens=2048,
        )
        with patch('tenancy.model_access.allowed', return_value=True):
            self.assertEqual(run_tuning_probes(self.admin, loopback, runner=lambda *a, **k: ({}, 0))['status'], 'not-run')
        # Remote self-hosted, Anthropic, and OpenAI endpoints: validate EVERY probe context through real
        # RemoteLlamaProfileV2.request(), AnthropicProfileV2.request(), and OpenAIProfile.request().
        from workspaces.model_endpoint_transport import select_endpoint_profile
        from tenancy.model_provider_keys import register_key
        remote = register_model_endpoint(
            self.admin, label='tune-remote', kind='llama-server', base_url='https://gpu.example.test',
            model='qwen3.8-flash-next', context_tokens=65536, max_output_tokens=4096,
            strict_tool_rules=True, check_ending=False, cache_warmup=False, skill_list='described',
        )
        with override_settings(MODEL_PROVIDER_CUSTODY_SOCKET='/synthetic/custody'), \
                patch('tenancy.model_provider_keys.custody'):
            ant_key = register_key(self.admin, 'sk-ant-api03-' + 'a' * 32, provider='anthropic', name='Tune Ant',
                                   provider_workspace='fixture', key_id='ant-tune')
            oai_key = register_key(self.admin, 'sk-proj-' + 'b' * 32, provider='openai-api', name='Tune OAI',
                                   provider_workspace='fixture', key_id='oai-tune')
        from .model_endpoints import record_test
        ant_initial = register_model_endpoint(
            self.admin, label='tune-ant-low', kind='anthropic', base_url='https://api.anthropic.com',
            model='claude-opus-5-5', context_tokens=200000, max_output_tokens=4096,
            use_key=True, model_key=ant_key.named_key_id,
        )
        record_test(self.admin, ant_initial, reachable(thinking='required', efforts='low,medium,high'))
        ant_low_default = revise_model_endpoint(
            self.admin, ant_initial, kind='anthropic', base_url='https://api.anthropic.com',
            model='claude-opus-5-5', context_tokens=200000, max_output_tokens=4096,
            use_key=True, model_key=ant_key.named_key_id, effort='medium',
        )
        oai_ep = register_model_endpoint(
            self.admin, label='tune-oai', kind='openai', base_url='https://api.openai.com',
            model='gpt-6.2-sol', context_tokens=200000, max_output_tokens=16384,
            use_key=True, model_key=oai_key.named_key_id,
        )

        # Verify real profile.request() accepts every probe context on Anthropic, OpenAI Responses, and llama-server.
        def validate_profiles(rec, context, endpoint_override):
            has_images = any('images' in msg for msg in context.get('messages', []))
            for sample in (rec, ant_low_default, oai_ep):
                ep = {**endpoint_answer(sample), 'max_output_tokens': (endpoint_override or {}).get('max_output_tokens', sample.max_output_tokens)}
                if sample is rec and endpoint_override:
                    ep.update(endpoint_override)
                elif has_images and sample.kind in ('openai', 'llama-server'):
                    ep['images'] = True
                select_endpoint_profile(ep).request(context)

        # Regression: round_reserve(prompt_test=True) sizes self-hosted llama-server & remote ollama cleanly
        # instead of falling back to the $20.00 ROUND_RESERVE_CAP (ADR 0310 v2 P0 fix).
        from .admin_round_client import ROUND_RESERVE_CAP, round_reserve
        probe_ctx = {'instructions': 'Reply OK.', 'messages': [{'role': 'user', 'content': 'Hi'}], 'tools': []}
        remote_sel = {'tenant': str(self.company.pk), 'revision': remote.revision, 'transport': 'endpoint',
                      'local_model': None, 'endpoint': endpoint_answer(remote)}
        self.assertEqual(round_reserve(remote_sel, probe_ctx, 1_700_000_000), ROUND_RESERVE_CAP)
        self.assertLess(round_reserve(remote_sel, probe_ctx, 1_700_000_000, prompt_test=True), TUNING_BUDGET_MICRO_USD)
        remote_ollama = register_model_endpoint(
            self.admin, label='tune-ollama-remote', kind='ollama', base_url='https://ollama.example.test',
            model='qwen3.8:latest', context_tokens=32768, max_output_tokens=2048,
        )
        record_test(self.admin, remote_ollama, reachable(model_digest='a' * 64))
        ollama_sel = {'tenant': str(self.company.pk), 'revision': remote_ollama.revision, 'transport': 'endpoint',
                      'local_model': None, 'endpoint': endpoint_answer(remote_ollama)}
        self.assertLess(round_reserve(ollama_sel, probe_ctx, 1_700_000_000, prompt_test=True), TUNING_BUDGET_MICRO_USD)
        # Unlisted public OpenAI-compat SaaS does not assume thinking or private-host cache_warmup.
        public_saas = register_model_endpoint(
            self.admin, label='tune-public-saas', kind='openai', base_url='https://openrouter.example.test/v1',
            model='unlisted-chat-v1', context_tokens=65536, max_output_tokens=4096,
        )
        from .model_endpoint_tuning import TUNING_NON_THINKING_OUTPUT_LIMIT, probe_output_cap
        self.assertEqual(probe_output_cap(public_saas), TUNING_NON_THINKING_OUTPUT_LIMIT)

        # Case 1: Model passes all probes cleanly (relaxed Hermes discipline + multi-step + 18-skill + vision + cache reuse).
        seen_instructions = []
        def frontier_runner(member, rec, *, endpoint_override, context, task, round_number, budget_remaining, **kwargs):
            validate_profiles(rec, context, endpoint_override)
            seen_instructions.append(context['instructions'])
            names = [t['function']['name'] for t in context['tools']]
            if 'lookup_record' in names:
                return {'text': '', 'tool_calls': [
                    {'id': str(uuid4()), 'name': 'lookup_record', 'arguments': {'key': 'rec_9f4a-beta'}},
                    {'id': str(uuid4()), 'name': 'lookup_record', 'arguments': {'key': 'rec_2c8e-gamma'}},
                ]}, 10_000
            if 'read_step' in names:
                return {'text': '', 'tool_calls': [{'id': str(uuid4()), 'name': 'read_step', 'arguments': {'step_id': 'step2'}}]}, 10_000
            if 'catalog_skills_view' in names:
                return {'text': '', 'tool_calls': [{'id': str(uuid4()), 'name': 'catalog_skills_view', 'arguments': {'name': 'shipping-rates'}}]}, 10_000
            if any('images' in msg for msg in context['messages']):
                return {'text': 'red', 'tool_calls': []}, 10_000
            return {'text': 'OK', 'tool_calls': [], 'cache': {'read': 400} if round_number >= 5 else None}, 10_000
        with patch('tenancy.model_access.allowed', return_value=True):
            report = run_tuning_probes(self.admin, remote, runner=frontier_runner)
            saas_report = run_tuning_probes(self.admin, public_saas, runner=frontier_runner)
        self.assertEqual(report['status'], 'completed')
        self.assertEqual(saas_report['status'], 'completed')
        # Probe 1a ran with real relaxed Hermes instructions (without # Execution discipline or host-only read_file refs).
        self.assertNotIn('# Execution discipline', seen_instructions[0])
        self.assertIn('# Parallel tool calls', seen_instructions[0])
        self.assertNotIn('read_file', seen_instructions[0])
        recs = {item['field']: item for item in report['recommendations']}
        self.assertEqual((recs['strict_tool_rules']['recommended'], recs['strict_tool_rules']['changed']), (False, True))
        self.assertEqual((recs['check_ending']['recommended'], recs['check_ending']['changed']), (False, False))
        self.assertEqual((recs['skill_list']['recommended'], recs['skill_list']['changed']), ('described', False))
        self.assertEqual((recs['reads_images']['recommended'], recs['reads_images']['changed']), (True, True))
        self.assertEqual((recs['cache_warmup']['recommended'], recs['cache_warmup']['changed']), (False, False))
        saas_recs = {item['field']: item for item in saas_report['recommendations']}
        self.assertNotIn('cache_warmup', saas_recs)
        self.assertNotIn('effort', saas_recs)
        self.assertEqual(saas_recs['reads_images']['recommended'], True)
        # Case 2: Small model calls send_notice under relaxed Hermes rules, passes under strict Hermes rules,
        # stops early on step 2, misses skill, rejects vision cleanly, and shows no prefix cache reuse.
        strict_seen = []
        def small_runner(member, rec, *, endpoint_override, context, task, round_number, budget_remaining, **kwargs):
            validate_profiles(rec, context, endpoint_override)
            names = [t['function']['name'] for t in context['tools']]
            if 'lookup_record' in names:
                is_strict = '# Execution discipline' in context['instructions']
                strict_seen.append(is_strict)
                if not is_strict:
                    return {'text': '', 'tool_calls': [
                        {'id': str(uuid4()), 'name': 'lookup_record', 'arguments': {'key': 'rec_9f4a-beta'}},
                        {'id': str(uuid4()), 'name': 'send_notice', 'arguments': {'recipient': 'a@b', 'body': 'hi'}},
                    ]}, 10_000
                return {'text': '', 'tool_calls': [
                    {'id': str(uuid4()), 'name': 'lookup_record', 'arguments': '{"key":"rec_9f4a-beta"}'},
                    {'id': str(uuid4()), 'name': 'lookup_record', 'arguments': '{"key":"rec_2c8e-gamma"}'},
                ]}, 10_000
            if 'read_step' in names:
                return {'text': 'I will read step2 next.', 'tool_calls': []}, 10_000
            if 'catalog_skills_view' in names:
                return {'text': 'Shipping costs $10.', 'tool_calls': []}, 10_000
            if any('images' in msg for msg in context['messages']):
                raise ValidationError('This model does not accept image inputs.', code='provider-request-refused')
            return {'text': 'OK', 'tool_calls': []}, 10_000
        ticks = iter([float(n) for n in range(40)])
        with patch('tenancy.model_access.allowed', return_value=True):
            small_report = run_tuning_probes(self.admin, remote, runner=small_runner, clock=lambda: next(ticks))
        self.assertEqual(strict_seen, [False, True])
        self.assertEqual(small_report['status'], 'completed')
        srecs = {item['field']: item for item in small_report['recommendations']}
        self.assertEqual(srecs['strict_tool_rules']['recommended'], True)
        self.assertEqual(srecs['check_ending']['recommended'], True)
        self.assertEqual(srecs['skill_list']['recommended'], 'matches')
        self.assertEqual(srecs['reads_images']['recommended'], False)
        self.assertEqual(srecs['cache_warmup']['recommended'], True)
        # Transient/rate-limit errors during vision_check must mark the run partial, NOT disable reads_images.
        def transient_vision_runner(member, rec, *, endpoint_override, context, task, round_number, budget_remaining, **kwargs):
            if any('images' in msg for msg in context['messages']):
                raise ValidationError('Rate limited.', code='provider-rate-limit')
            return frontier_runner(member, rec, endpoint_override=endpoint_override, context=context,
                                   task=task, round_number=round_number, budget_remaining=budget_remaining, **kwargs)
        with patch('tenancy.model_access.allowed', return_value=True):
            transient_report = run_tuning_probes(self.admin, remote, runner=transient_vision_runner)
        self.assertEqual(transient_report['status'], 'partial')
        self.assertNotIn('reads_images', {item['field'] for item in transient_report['recommendations']})
        # Case 2b: Saved effort='medium' on a model whose unsaved platform default is 'low' (<16k output ceiling)
        # must keep recommended='medium' (changed=False) and NEVER clear effort to ''.
        def ant_runner(member, rec, *, endpoint_override, context, task, round_number, budget_remaining, **kwargs):
            validate_profiles(rec, context, endpoint_override)
            names = [t['function']['name'] for t in context['tools']]
            if 'lookup_record' in names:
                return {'text': '', 'tool_calls': [
                    {'id': str(uuid4()), 'name': 'lookup_record', 'arguments': {'key': 'rec_9f4a-beta'}},
                    {'id': str(uuid4()), 'name': 'lookup_record', 'arguments': {'key': 'rec_2c8e-gamma'}},
                ]}, 10_000
            if 'read_step' in names:
                return {'text': '', 'tool_calls': [{'id': str(uuid4()), 'name': 'read_step', 'arguments': {'step_id': 'step2'}}]}, 10_000
            if 'catalog_skills_view' in names:
                return {'text': '', 'tool_calls': [{'id': str(uuid4()), 'name': 'catalog_skills_view', 'arguments': {'name': 'shipping-rates'}}]}, 10_000
            return {'text': '42 - 28 = 14', 'tool_calls': []}, 10_000
        with patch('tenancy.model_access.allowed', return_value=True):
            ant_report = run_tuning_probes(self.admin, ant_low_default, runner=ant_runner)
        arecs = {item['field']: item for item in ant_report['recommendations']}
        self.assertEqual((arecs['effort']['current'], arecs['effort']['recommended'], arecs['effort']['changed']),
                         ('medium', 'medium', False))
        self.assertNotIn('reads_images', arecs)
        self.assertEqual(
            (arecs['max_output_tokens']['current'], arecs['max_output_tokens']['recommended'],
             arecs['max_output_tokens']['changed']),
            (4096, 16384, True),
        )
        # Case 3: Cumulative $1.00 cost ceiling stops tuning cleanly with partial status.
        with patch('tenancy.model_access.allowed', return_value=True):
            capped = run_tuning_probes(
                self.admin, remote,
                runner=lambda *a, **k: ({'text': '', 'tool_calls': [
                    {'id': str(uuid4()), 'name': 'lookup_record', 'arguments': {'key': 'rec_9f4a-beta'}},
                    {'id': str(uuid4()), 'name': 'lookup_record', 'arguments': {'key': 'rec_2c8e-gamma'}},
                ]}, TUNING_BUDGET_MICRO_USD),
            )
        self.assertEqual((capped['status'], capped['rounds_run']), ('partial', 1))
        # Stored in ModelEndpointTest.generation['tuning'] via tune_model_endpoint & HTTP views.
        with override_settings(MODEL_SELECTION_REGISTRY_SOCKET='/synthetic/registry'), \
                patch('tenancy.model_endpoints.registry_probe', return_value=reachable()), \
                patch('tenancy.model_access.allowed', return_value=True):
            tuned_test = tune_model_endpoint(self.admin, record=remote, runner=frontier_runner)
        self.assertEqual(tuned_test.generation['tuning']['status'], 'completed')
        # apply_tuned_settings rejects security/non-ergonomic fields, invalid output ceilings, reads_images on anthropic, and stale revisions.
        with patch('tenancy.model_access.allowed', return_value=True):
            with self.assertRaises(ValidationError):
                apply_tuned_settings(self.admin, remote, revision=remote.revision, changes={'enabled': False})
            with self.assertRaises(ValidationError):
                apply_tuned_settings(self.admin, remote, revision=remote.revision, changes={'max_output_tokens': 16384})
            with self.assertRaises(ValidationError):
                apply_tuned_settings(self.admin, ant_low_default, revision=ant_low_default.revision,
                                     changes={'max_output_tokens': 32768})
            with self.assertRaises(ValidationError):
                apply_tuned_settings(self.admin, ant_low_default, revision=ant_low_default.revision,
                                     changes={'reads_images': True})
            with self.assertRaises(ValidationError):
                apply_tuned_settings(self.admin, remote, revision=remote.revision + 99, changes={'strict_tool_rules': False})
        # HTTP views: POST tune + POST apply_tune apply confirmed changes (including reads_images) as a new revision.
        with override_settings(MODEL_SELECTION_REGISTRY_SOCKET='/synthetic/registry'), \
                patch('tenancy.model_endpoints.registry_probe', return_value=reachable()), \
                patch('tenancy.model_access.allowed', return_value=True), \
                patch('tenancy.model_endpoint_tuning.run_tuning_probes', return_value=report):
            resp_tune = self.client.post(reverse('model-endpoint-tune'), {'endpoint': str(remote.pk)})
            self.assertEqual(resp_tune.status_code, 302)
            self.assertIn('Tuning of tune-remote:', notice())
            resp_apply = self.client.post(reverse('model-endpoint-tune-apply'), {
                'endpoint': str(remote.pk), 'revision': str(remote.revision),
                'apply_fields': ['strict_tool_rules', 'reads_images'],
                'tune_strict_tool_rules': 'off', 'tune_reads_images': 'on',
            })
            self.assertEqual(resp_apply.status_code, 302)
            self.assertIn('Applied 2 tuned settings to tune-remote', notice())
            resp_apply_out = self.client.post(reverse('model-endpoint-tune-apply'), {
                'endpoint': str(ant_low_default.pk), 'revision': str(ant_low_default.revision),
                'apply_fields': ['max_output_tokens'], 'tune_max_output_tokens': '16384',
            })
            self.assertEqual(resp_apply_out.status_code, 302)
            self.assertIn('Applied 1 tuned setting to tune-ant-low', notice())
        updated = ModelEndpoint.objects.filter(organization=self.company, label='tune-remote').order_by('-revision').first()
        self.assertEqual((updated.revision > remote.revision, updated.strict_tool_rules, updated.reads_images),
                         (True, False, True))
        updated_ant = ModelEndpoint.objects.filter(organization=self.company, label='tune-ant-low').order_by('-revision').first()
        self.assertEqual((updated_ant.revision > ant_low_default.revision, updated_ant.max_output_tokens), (True, 16384))
        # Raise-only: once already at 16,384, applying 16,384 again is refused.
        with patch('tenancy.model_access.allowed', return_value=True):
            with self.assertRaises(ValidationError):
                apply_tuned_settings(self.admin, updated_ant, revision=updated_ant.revision,
                                     changes={'max_output_tokens': 16384})
        # Persisted tuning report carries onto the revised endpoint with reconciled `changed` flags,
        # and resets if the model ID changes on a later revision.
        from .model_endpoint_tuning import (
            TUNING_SUITE_VERSION, endpoint_tuning_state, last_tuning_tests, reconcile_tuning_report,
            tune_and_apply_model_endpoint, tuning_config_fingerprint,
        )
        self.assertEqual(TUNING_SUITE_VERSION, 2)
        self.assertEqual(endpoint_tuning_state(loopback, None)['status'], 'unsupported')
        self.assertEqual(endpoint_tuning_state(remote, None)['status'], 'untuned')
        self.assertEqual(endpoint_tuning_state(remote, capped)['status'], 'untuned')
        self.assertEqual(endpoint_tuning_state(remote, tuned_test.generation['tuning'])['status'], 'recommendations')
        found_tests = last_tuning_tests([updated])
        self.assertIsNotNone(found_tests[updated.pk])
        raw_found = found_tests[updated.pk].generation['tuning']
        self.assertEqual(raw_found['suite_version'], TUNING_SUITE_VERSION)
        self.assertEqual(raw_found['config_fingerprint'], tuning_config_fingerprint(updated))
        self.assertEqual(endpoint_tuning_state(updated, raw_found)['status'], 'tuned')
        self.assertFalse(endpoint_tuning_state(updated, raw_found)['needs_tuning'])
        # Bumping suite version (including v1 reports), changing non-tunable settings, or changing the effective probe output cap
        # marks the tuned model stale; applying a recommended max_output_tokens preserves freshness.
        self.assertEqual(endpoint_tuning_state(updated, {**raw_found, 'suite_version': 1})['status'], 'stale')
        low_cap_report = {
            **raw_found,
            'probe_output_cap': 512,
            'config_fingerprint': tuning_config_fingerprint(updated_ant, output_cap=512),
            'recommendations': [{
                'field': 'max_output_tokens', 'label': 'Maximum response',
                'current': 512, 'recommended': updated_ant.max_output_tokens, 'changed': True,
                'reason': 'Raised to avoid truncation.',
            }],
        }
        self.assertEqual(endpoint_tuning_state(updated_ant, low_cap_report)['status'], 'tuned')
        lowered_cap = revise_model_endpoint(
            self.admin, updated, kind=updated.kind, base_url=updated.base_url, model=updated.model,
            context_tokens=updated.context_tokens, max_output_tokens=256,
            use_key=updated.key_id is not None, enabled=True, probed=False)
        self.assertEqual(endpoint_tuning_state(lowered_cap, raw_found)['status'], 'stale')
        raised_above_cap = revise_model_endpoint(
            self.admin, lowered_cap, kind=updated.kind, base_url=updated.base_url, model=updated.model,
            context_tokens=updated.context_tokens, max_output_tokens=updated.max_output_tokens + 4096,
            use_key=updated.key_id is not None, enabled=True, probed=False)
        self.assertEqual(endpoint_tuning_state(raised_above_cap, raw_found)['status'], 'tuned')
        resized = revise_model_endpoint(
            self.admin, raised_above_cap, kind=updated.kind, base_url=updated.base_url, model=updated.model,
            context_tokens=updated.context_tokens + 4096, max_output_tokens=updated.max_output_tokens,
            use_key=updated.key_id is not None, enabled=True, probed=False)
        self.assertEqual(endpoint_tuning_state(resized, raw_found)['status'], 'stale')
        self.assertTrue(endpoint_tuning_state(resized, raw_found)['needs_tuning'])
        reconciled = reconcile_tuning_report(updated, raw_found)
        rec_strict = next(item for item in reconciled['recommendations'] if item['field'] == 'strict_tool_rules')
        self.assertEqual((rec_strict['current'], rec_strict['recommended'], rec_strict['changed']), (False, False, False))
        self.assertIn('already match all recommendations', reconciled['message'])
        # Stale partial reports (older suite or config) return stale so outdated recommendations cannot be applied.
        self.assertEqual(endpoint_tuning_state(resized, {**capped, 'suite_version': 0})['status'], 'stale')
        self.assertEqual(endpoint_tuning_state(resized, {**capped, 'suite_version': TUNING_SUITE_VERSION, 'config_fingerprint': 'old'})['status'], 'stale')
        # Auto-apply helper and POST tune?auto_apply=1 apply completed recommendations, never partial runs.
        with override_settings(MODEL_SELECTION_REGISTRY_SOCKET='/synthetic/registry'), \
                patch('tenancy.model_endpoints.registry_probe', return_value=reachable()), \
                patch('tenancy.model_access.allowed', return_value=True):
            _, after_partial, partial_applied, _ = tune_and_apply_model_endpoint(
                self.admin, record=resized, runner=lambda *a, **k: ({'content': 'ok'}, TUNING_BUDGET_MICRO_USD))
            self.assertEqual((after_partial.pk, partial_applied), (resized.pk, []))
        resized_auto_report = {
            **report,
            'suite_version': TUNING_SUITE_VERSION,
            'config_fingerprint': tuning_config_fingerprint(resized),
            'recommendations': [{
                'field': 'check_ending', 'label': 'Check before ending',
                'current': False, 'recommended': True, 'changed': True,
                'reason': 'Stopped early on multi-step prompt.',
            }],
        }
        with override_settings(MODEL_SELECTION_REGISTRY_SOCKET='/synthetic/registry'), \
                patch('tenancy.model_endpoints.registry_probe', return_value=reachable()), \
                patch('tenancy.model_access.allowed', return_value=True), \
                patch('tenancy.model_endpoint_tuning.run_tuning_probes', return_value=resized_auto_report):
            resp_auto = self.client.post(reverse('model-endpoint-tune'), {
                'endpoint': str(resized.pk), 'auto_apply': '1',
            })
            self.assertEqual(resp_auto.status_code, 302)
            self.assertIn('Applied 1 recommended setting', notice())
        resized = ModelEndpoint.objects.filter(organization=self.company, label='tune-remote').order_by('-revision').first()
        self.assertTrue(resized.check_ending)
        with override_settings(MODEL_SELECTION_REGISTRY_SOCKET='/synthetic/registry'), \
                patch('tenancy.model_endpoints.registry_probe', return_value=reachable()), \
                patch('tenancy.model_access.allowed', return_value=True), \
                patch('tenancy.model_endpoint_tuning.run_tuning_probes', return_value={
                    **report, 'suite_version': TUNING_SUITE_VERSION,
                }):
            resp_add_auto = self.client.post(reverse('model-endpoint-update'), {
                'label': 'auto-tuned-new', 'kind': 'llama-server', 'base_url': 'https://gpu.example.test',
                'model': 'qwen-auto', 'context_tokens': '32768', 'max_output_tokens': '4096',
                'enabled': 'on', 'auto_tune': 'on',
            })
            self.assertEqual(resp_add_auto.status_code, 302)
            self.assertIn('Applied 2 recommended settings', notice())
        auto_revisions = list(ModelEndpoint.objects.filter(organization=self.company, label='auto-tuned-new').order_by('revision'))
        self.assertEqual((len(auto_revisions), auto_revisions[-1].strict_tool_rules, auto_revisions[-1].reads_images),
                         (2, False, True))
        different_model = revise_model_endpoint(
            self.admin, resized, kind=resized.kind, base_url=resized.base_url, model='other-model-id',
            context_tokens=resized.context_tokens, max_output_tokens=resized.max_output_tokens,
            use_key=resized.key_id is not None, enabled=True, probed=False)
        self.assertIsNone(last_tuning_tests([different_model])[different_model.pk])
