"""ADR 0070: the model-key registry answers the tenant's current registration and nothing else."""
from unittest import TestCase
from uuid import uuid4

from django.test import TestCase as DjangoTestCase

from .firecracker import ProviderDenied
from .model_key_registry import ModelKeyRegistry, current_checked, django_current_model_key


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
