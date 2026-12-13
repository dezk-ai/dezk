"""ADR 0074 and ADR 0200: the Company drawer's Models tab selects one of the
company's registered models; no built-in choice remains."""
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from .model_endpoints import register_model_endpoint
from .model_selection import current_model_selection, select_model
from .models import Membership, ModelSelection, Organization, User
from testing.membership_test_fixtures import cutover_roles
from unittest import skipUnless
from testing.edition_test_support import open_edition

NO_MODEL = 'Your company has no model yet. An administrator can add one in Admin \u203a Models.'
VLLM = dict(label='gpu-vllm', kind='openai', base_url='https://vllm.example.test', model='qwen3.8-flash-next',
            context_tokens=131072, max_output_tokens=4096)


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class ModelSelectionTests(TestCase):
    # docs/editions.md: the model class comes from an extension; a Community choice names no class. An
    # extension's suite gives the class fields and the label of its choices.
    CLASS_FIELDS = set()
    CLASS_LABEL = ''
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

    def select(self, **form):
        self.client.post(reverse('model-selection-update'), form)
        return self.boot()

    def boot(self):
        # ADR 0084 step 4b: the standalone page reads its data and notices from the bootstrap.
        return self.client.get(reverse('api-bootstrap')).json()

    def endpoint(self, **fields):
        return register_model_endpoint(self.admin, **{**VLLM, **fields})

    def test_a_selection_is_an_immutable_revision_of_a_registered_endpoint(self):
        first_endpoint, second_endpoint = self.endpoint(), self.endpoint(label='other')
        first = select_model(self.admin, transport='endpoint', endpoint=first_endpoint.pk)
        second = select_model(self.admin, transport='endpoint', endpoint=second_endpoint.pk)
        self.assertEqual((first.revision, first.transport, first.endpoint, first.created_by),
                         (1, 'endpoint', first_endpoint, self.admin))
        self.assertEqual((second.revision, second.endpoint), (2, second_endpoint))
        self.assertEqual(current_model_selection(self.company), second)
        self.assertIsNone(current_model_selection(self.other))
        for member in (self.network, self.plain, None):
            with self.subTest(member=member), self.assertRaises(ValidationError):
                select_model(member, transport='endpoint', endpoint=first_endpoint.pk)


    def test_a_refused_form_reports_the_reason_and_stores_nothing(self):
        self.client.force_login(self.admin_user)
        for form in ({'transport': 'local', 'local_model': 'gemma4:latest'}, {'transport': 'default'},
                     {'transport': 'anthropic-direct'}):
            response = self.select(**form)
            self.assertIn('Choose one of the registered models', response['notices']['settings'])
        self.assertFalse(ModelSelection.objects.exists())


    def test_replaced_endpoint_stays_visible_but_cannot_be_resaved_and_other_tenants_are_absent(self):
        from .model_endpoints import register_model_endpoint
        settings = dict(label='team-server', kind='llama-server', base_url='https://model.example.test',
                        model='/models/qwen.gguf', context_tokens=65536, max_output_tokens=1024, enabled=True)
        first = register_model_endpoint(self.admin, **settings)
        select_model(self.admin, transport='endpoint', endpoint=first.pk)
        second = register_model_endpoint(self.admin, **settings)
        other_admin = cutover_roles(Membership.objects.create(user=self.admin_user, organization=self.other, role=Membership.Role.SECURITY_ADMIN))
        foreign = register_model_endpoint(other_admin, **{**settings, 'label': 'private-other-company'})
        self.client.force_login(self.admin_user)
        snapshot = self.boot()['snapshots']['models']
        self.assertEqual(snapshot['selected'], f'endpoint:{first.pk}')
        choices = {row['id']: row for row in snapshot['choices']}
        self.assertTrue(choices[f'endpoint:{first.pk}']['disabled'])
        self.assertFalse(choices[f'endpoint:{second.pk}']['disabled'])
        self.assertNotIn(f'endpoint:{foreign.pk}', choices)
        self.assertEqual(set(snapshot), {'selected', 'choices', 'action', 'notices', 'no_model'})
        classes = self.CLASS_FIELDS
        self.assertEqual(set(choices[f'endpoint:{second.pk}']),
                         {'id', 'label', 'source', 'transport', 'local_model', 'endpoint', 'warning', 'disabled',
                          *classes, 'kind', 'model', 'base_url', 'tier'})
        # A model with no price, here the only kind, shows no cost tier.
        self.assertEqual(choices[f'endpoint:{second.pk}']['tier'], '')
        self.assertEqual(choices[f'endpoint:{second.pk}'].get('class_label', ''), self.CLASS_LABEL)
        with override_settings(FEATURES=frozenset()):
            snapshot = self.boot()['snapshots']
        self.assertEqual({row.get('class_label', '') for row in snapshot['models']['choices']}, {''})
        self.assertEqual({row.get('class_label', '') for row in snapshot['model_setup']['endpoints']}, {''})
        self.assertEqual({'model_class', 'class_label'} & set(snapshot['model_setup']['endpoints'][0]), classes)
