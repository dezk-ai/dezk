"""ADR 0074 and ADR 0200: the model-selection registry answers the tenant's current
selection, and a turn runs on that registered endpoint, or ends with a plain notice."""
from unittest import TestCase
from uuid import uuid4

from django.test import TestCase as DjangoTestCase

from .denials import DiagnosticDenied, from_exception
from .firecracker import ProviderDenied
from .model_selection_registry import (ModelSelectionRegistry, django_current_model_selection,
                                       launch_model, selection_checked)
from testing.membership_test_fixtures import cutover_roles
from .model_key_registry import ModelKeyRegistry, current_checked, django_current_model_key

ENDPOINT = {'revision': 3, 'label': 'gpu-vllm', 'kind': 'openai', 'base_url': 'https://gpu.example.test',
            'model': 'qwen3.8-flash-next', 'context_tokens': 131072, 'max_output_tokens': 4096,
            'digest': None, 'key': None}


def answer(tenant, transport='endpoint', revision=1, endpoint=ENDPOINT, local_model=None):
    return {'tenant': tenant, 'revision': revision, 'transport': transport,
            'local_model': local_model, 'endpoint': endpoint if transport == 'endpoint' else None}


class ModelSelectionRegistryTests(TestCase):
    def setUp(self):
        self.tenant = str(uuid4())
        self.subject = str(uuid4())
        self.answers = {}
        self.core = ModelSelectionRegistry(lambda tenant, subject: self.answers.get((tenant, subject)), allowed_uid=100)

    def test_current_answers_this_tenants_selection_or_none(self):
        request = {'action': 'current', 'tenant': self.tenant, 'subject': self.subject}
        self.assertIsNone(self.core.handle(request, 100))
        self.answers[(self.tenant, self.subject)] = answer(self.tenant, revision=3)
        self.assertEqual(self.core.handle(request, 100), answer(self.tenant, revision=3))
        # ADR 0200: an answer that still names a removed built-in transport is no selection.
        for transport in ('local', 'anthropic-direct', 'default'):
            self.answers[(self.tenant, self.subject)] = answer(self.tenant, transport, revision=4)
            self.assertIsNone(self.core.handle(request, 100))

    def test_a_run_names_its_bot_for_that_bots_pick(self):
        # ADR 0083 amendment 2026-10-11.
        bot = str(uuid4())
        core = ModelSelectionRegistry(
            lambda tenant, subject, bot=None: answer(tenant, revision=5 if bot else 4), allowed_uid=100)
        request = {'action': 'current', 'tenant': self.tenant, 'subject': self.subject}
        self.assertEqual(core.handle(request, 100)['revision'], 4)
        self.assertEqual(core.handle({**request, 'bot': bot}, 100)['revision'], 5)
        with self.assertRaises(ProviderDenied):
            core.handle({**request, 'bot': 'not-a-bot'}, 100)

    def test_wrong_caller_shape_tenant_or_answer_fail_closed(self):
        with self.assertRaises(ProviderDenied):
            self.core.handle({'action': 'current', 'tenant': self.tenant, 'subject': self.subject}, 101)
        for bad in ({'action': 'list', 'tenant': self.tenant}, {'action': 'current'},
                    {'action': 'current', 'tenant': 'not-a-uuid'},
                    {'action': 'current', 'tenant': self.tenant, 'subject': 'bad'},
                    {'action': 'current', 'tenant': self.tenant, 'subject': self.subject, 'x': 1}, 'current'):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                self.core.handle(bad, 100)
        other = str(uuid4())
        for bad in (answer(other), {**answer(self.tenant), 'revision': 0},
                    {**answer(self.tenant), 'transport': 'other'},
                    {**answer(self.tenant), 'local_model': 'qwen'}, {**answer(self.tenant), 'endpoint': {}},
                    {**answer(self.tenant), 'extra': 1}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                selection_checked(bad, self.tenant)


class FixtureTurnModelTests(TestCase):
    """The live model fixture consults the registry per turn (ADR 0200: no launch default)."""


    def fixture(self, launch, registry=None):
        import sys
        from pathlib import Path
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
        from published_bot_model_fixture import LiveModelFixture
        fixture = object.__new__(LiveModelFixture)
        fixture.launch, fixture.model_selection = launch, registry
        return fixture

    def test_the_registry_selection_runs_and_no_selection_ends_with_the_notice(self):
        tenant = str(uuid4())
        binding = {'owner': {'tenant': tenant, 'subject': str(uuid4())}}
        answers = {}
        launch = launch_model(key_store=True)
        fixture = self.fixture(launch, lambda tenant_id, subject_id: answers.get(tenant_id))
        with self.assertRaises(DiagnosticDenied) as caught:
            fixture.turn_model(binding)
        self.assertEqual(from_exception(caught.exception)['code'], 'no-company-model')
        answers[tenant] = selection_checked(answer(tenant, revision=7), tenant)
        self.assertEqual(fixture.turn_model(binding),
                         {'transport': 'endpoint', 'local_model': None, 'source': 'selected', 'revision': 7,
                          'endpoint': ENDPOINT})
        # Without a registry (no web shell) there is no company model either.
        with self.assertRaises(DiagnosticDenied):
            self.fixture(launch).turn_model(binding)

        def unreachable(tenant_id, subject_id):
            raise ProviderDenied('registry down')
        with self.assertRaises(ProviderDenied):
            self.fixture(launch, unreachable).turn_model(binding)


class DjangoCurrentModelSelectionTests(DjangoTestCase):
    def test_the_control_plane_answer_is_the_newest_endpoint_revision_or_none(self):
        from tenancy.model_endpoints import register_model_endpoint
        from tenancy.model_selection import select_model
        from tenancy.models import Membership, ModelSelection, Organization, User
        user = User.objects.create_user(username='sec', password='x')
        company = Organization.objects.create(name='Fixture', slug='fixture')
        member = cutover_roles(Membership.objects.create(user=user, organization=company, role=Membership.Role.SECURITY_ADMIN))
        current = django_current_model_selection()
        tenant = str(company.pk)
        self.assertIsNone(current(tenant))
        self.assertIsNone(current(str(uuid4())))
        endpoint = register_model_endpoint(member, label='vllm', kind='openai', base_url='https://vllm.example.test',
                                           model='qwen3.8-flash-next', context_tokens=131072, max_output_tokens=4096)
        select_model(member, transport='endpoint', endpoint=endpoint.pk)
        value = selection_checked(current(tenant), tenant)
        self.assertEqual((value['revision'], value['transport'], value['endpoint']['model']),
                         (1, 'endpoint', 'qwen3.8-flash-next'))
        # A saved built-in selection (written before ADR 0200) is no selection.
        ModelSelection.objects.create(organization=company, revision=2, transport='anthropic-direct', created_by=member)
        self.assertIsNone(current(tenant))


# --- Merged from workspaces/test_model_key_registry.py ---

def binding(tenant, version=1):
    return {"class": "model-provider-key", "owner": {"tenant": tenant}, "provider": "anthropic",
            "provider_workspace": "ws", "key_id": "k", "key_version": version}

class ModelKeyRegistryTests(TestCase):
    def setUp(self):
        self.tenant = str(uuid4())
        self.answers = {}
        self.core = ModelKeyRegistry(lambda tenant: self.answers.get(tenant), allowed_uid=100)

    def test_current_answers_this_tenants_registration_or_none(self):
        self.assertIsNone(self.core.handle({"action": "current", "tenant": self.tenant}, 100))
        handle = str(uuid4())
        self.answers[self.tenant] = {"handle": handle, "binding": binding(self.tenant, 3)}
        self.assertEqual(self.core.handle({"action": "current", "tenant": self.tenant}, 100),
                         {"handle": handle, "binding": binding(self.tenant, 3)})

    def test_wrong_caller_shape_tenant_or_answer_fail_closed(self):
        with self.assertRaises(ProviderDenied):
            self.core.handle({"action": "current", "tenant": self.tenant}, 101)
        for bad in ({"action": "list", "tenant": self.tenant}, {"action": "current"},
                    {"action": "current", "tenant": "not-a-uuid"}, {"action": "current", "tenant": self.tenant, "x": 1}):
            with self.assertRaises(ProviderDenied):
                self.core.handle(bad, 100)
        other = str(uuid4())
        for answer in ({"handle": "h", "binding": binding(self.tenant)},
                       {"handle": str(uuid4()), "binding": binding(other)},
                       {"handle": str(uuid4()), "binding": {**binding(self.tenant), "provider": "openai"}},
                       {"handle": str(uuid4())}, "nope"):
            with self.subTest(answer=answer), self.assertRaises(ProviderDenied):
                current_checked(answer, self.tenant)

class DjangoCurrentModelKeyTests(DjangoTestCase):
    def test_the_control_plane_answer_is_the_active_row_and_none_otherwise(self):
        from tenancy.models import Membership, ModelProviderKey, Organization, User
        user = User.objects.create_user(username='sec', password='x')
        company = Organization.objects.create(name='Fixture', slug='fixture')
        member = Membership.objects.create(user=user, organization=company, role=Membership.Role.SECURITY_ADMIN)
        current = django_current_model_key()
        self.assertIsNone(current(str(company.pk)))
        self.assertIsNone(current(str(uuid4())))
        old = ModelProviderKey.objects.create(organization=company, provider_workspace='ws', key_id='k1',
                                              key_version=1, state='retired', registered_by=member)
        new = ModelProviderKey.objects.create(organization=company, provider_workspace='ws', key_id='k2',
                                              key_version=2, registered_by=member)
        answer = current(str(company.pk))
        self.assertEqual(answer["handle"], str(new.handle))
        self.assertEqual(answer["binding"], {"class": "model-provider-key", "owner": {"tenant": str(company.pk)},
                                             "provider": "anthropic", "provider_workspace": "ws",
                                             "key_id": "k2", "key_version": 2})
        self.assertNotEqual(answer["handle"], str(old.handle))
