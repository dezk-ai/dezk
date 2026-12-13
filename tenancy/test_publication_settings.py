"""Behavioral parity and freshness for the per-pass publication batch."""
from uuid import uuid4

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from publication.node_authority import _review_modes, _subject_models
from workspaces.firecracker import ProviderDenied
from workspaces.review_modes import REVIEW_CLASSES
from .bot_model import choose
from .group_model_policy import save_group_model_policy
from .groups import save_group
from .model_selection import select_model
from .models import (GroupModelPolicy, Membership, ModelAccessPolicy, Organization,
                     PolicyProfile, ReviewPolicy, User)
from .publication_settings import PublicationSettings
from .review_policy import save_review_policy
from .test_review_model import select_supported_review_model
from testing.membership_test_fixtures import cutover_roles


class PublicationSettingsTests(TestCase):
    def setUp(self):
        from publication.models import TenantAuthority
        self.org = Organization.objects.create(name='Batch', slug='batch')
        self.admin = cutover_roles(Membership.objects.create(organization=self.org,
            role=Membership.Role.SECURITY_ADMIN, user=User.objects.create_user(username='admin')))
        self.people = [Membership.objects.create(organization=self.org,
            user=User.objects.create_user(username=f'p{i}')) for i in range(4)]
        TenantAuthority.objects.create(organization=self.org, current_revision=1)
        dims = [{'name': 'operations', 'type': 'allowed-set', 'value': ['bot:dispatch']}]
        PolicyProfile.objects.create(organization=self.org, revision=1, company_defaults=dims,
            platform_envelope=dims, team_delegation_ceiling=dims)
        # ADR 0200: two registered endpoints stand in for the removed built-in choices.
        from .model_endpoints import register_model_endpoint
        self.first_model = register_model_endpoint(
            self.admin, label='first', kind='openai', base_url='https://spark.example.test',
            model='qwen3.8-flash-next', context_tokens=131072, max_output_tokens=4096)
        self.second_model = register_model_endpoint(
            self.admin, label='second', kind='openai', base_url='https://lab.example.test',
            model='gemma4-26b', context_tokens=65536, max_output_tokens=4096)
        self.A, self.B = f'endpoint:{self.first_model.pk}', f'endpoint:{self.second_model.pk}'
        select_model(self.admin, transport='endpoint', endpoint=self.first_model.pk)

    def batch(self, people=None):
        return PublicationSettings(str(self.org.pk), [str(p.pk) for p in people or self.people])

    def assert_parity(self):
        batch = self.batch()
        for member in self.people:
            subject = str(member.pk)
            try:
                expected = _subject_models(str(self.org.pk), subject)
            except ProviderDenied:
                with self.assertRaises(ProviderDenied):
                    batch.models(subject)
            else:
                self.assertEqual(batch.models(subject), expected)
            self.assertEqual(batch.review(subject), _review_modes(str(self.org.pk), subject))
        return batch

    def test_company_defaults_and_distinct_group_combinations_match(self):
        first = save_group(self.admin, name='First', subjects=[str(p.pk) for p in self.people[:3]])
        second = save_group(self.admin, name='Second', subjects=[str(p.pk) for p in self.people[1:]])
        save_group_model_policy(self.admin, first, allowed_models=[self.A, self.B], default_model=self.A)
        save_group_model_policy(self.admin, second, allowed_models=[self.A], default_model=self.A)
        choose(self.people[0], str(uuid4()), self.B)
        select_supported_review_model(self.admin)
        save_review_policy(self.admin, modes=dict.fromkeys(REVIEW_CLASSES, 'off'))
        save_review_policy(self.admin, team=first, modes={'shell': 'advisory'})
        save_review_policy(self.admin, team=second, modes={'shell': 'required'})
        self.assert_parity()

    def test_new_pass_uses_latest_model_policy_for_the_same_group(self):
        team = save_group(self.admin, name='Revised models', subjects=[str(self.people[0].pk)])
        first = save_group_model_policy(self.admin, team, allowed_models=[self.A], default_model=self.A)
        subject = str(self.people[0].pk)
        before = self.assert_parity()
        self.assertEqual(before.models(subject)[0]['endpoint']['label'], 'first')
        blocked = save_group_model_policy(self.admin, team, allowed_models=[], expected_revision=first.revision)
        denied = self.assert_parity()
        with self.assertRaises(ProviderDenied):
            denied.models(subject)
        self.assertEqual(before.models(subject)[0]['endpoint']['label'], 'first')
        restored = save_group_model_policy(self.admin, team, allowed_models=[self.A],
            default_model=self.A, expected_revision=blocked.revision)
        fresh = self.assert_parity()
        self.assertEqual(fresh.models(subject)[0]['endpoint']['label'], 'first')
        self.assertEqual(fresh.models(subject)[0]['revision'], restored.revision)
        with self.assertRaises(ProviderDenied):
            denied.models(subject)
        self.assertEqual(fresh.models(str(self.people[1].pk))[0]['endpoint']['label'], 'first')

    def test_new_pass_uses_latest_review_policy_for_the_same_group(self):
        team = save_group(self.admin, name='Revised review', subjects=[str(self.people[0].pk)])
        select_supported_review_model(self.admin)
        save_review_policy(self.admin, modes=dict.fromkeys(REVIEW_CLASSES, 'off'))
        first = save_review_policy(self.admin, team=team, modes={'shell': 'required'})
        subject = str(self.people[0].pk)
        before = self.assert_parity()
        self.assertEqual(before.review(subject)['shell'], 'required')
        second = save_review_policy(self.admin, team=team, modes={'shell': 'advisory'}, expected_revision=first.revision)
        fresh = self.assert_parity()
        self.assertEqual(fresh.review(subject)['shell'], 'advisory')
        self.assertEqual(fresh.review(str(self.people[1].pk))['shell'], 'off')
        self.assertEqual(before.review(subject)['shell'], 'required')
        save_review_policy(self.admin, team=team, modes={'shell': 'off'}, expected_revision=second.revision)
        self.assertEqual(self.assert_parity().review(subject)['shell'], 'off')
        self.assertEqual(fresh.review(subject)['shell'], 'advisory')

    def test_fresh_pass_sees_suspension_and_security_restriction(self):
        before = self.batch()
        self.assertIsNotNone(before.models(str(self.people[0].pk))[0])
        Membership.objects.filter(pk=self.people[0].pk).update(status=Membership.Status.SUSPENDED)
        ModelAccessPolicy.objects.create(organization=self.org, revision=900,
            allowed_models=[], allowed_origins=None, created_by=self.admin)
        fresh = self.assert_parity()
        for member in self.people:
            with self.assertRaises(ProviderDenied):
                fresh.models(str(member.pk))
        self.assertEqual(fresh.review(str(self.people[0].pk)), dict.fromkeys(REVIEW_CLASSES, 'required'))

    def test_corrupt_group_model_and_review_sources_keep_scalar_denials(self):
        team = save_group(self.admin, name='Corrupt', subjects=[str(p.pk) for p in self.people])
        row = save_group_model_policy(self.admin, team, allowed_models=[self.A])
        GroupModelPolicy.objects.filter(pk=row.pk).update(allowed_models={'bad': 'anthropic-direct'})
        select_supported_review_model(self.admin)
        review = save_review_policy(self.admin, team=team, modes={'shell': 'required'})
        ReviewPolicy.objects.filter(pk=review.pk).update(modes={'shell': 'unknown'})
        self.assert_parity()

    def test_missing_foreign_and_unrequested_subjects_deny(self):
        foreign = Organization.objects.create(name='Other', slug='other')
        member = Membership.objects.create(organization=foreign,
            user=User.objects.create_user(username='foreign'))
        batch = self.batch()
        for subject in (str(member.pk), str(self.admin.pk), str(uuid4())):
            with self.assertRaises(ProviderDenied):
                batch.models(subject)
            self.assertEqual(batch.review(subject), dict.fromkeys(REVIEW_CLASSES, 'required'))

    def test_same_group_population_does_not_add_queries_per_member(self):
        def queries(people):
            with CaptureQueriesContext(connection) as captured:
                batch = self.batch(people)
                for member in people:
                    batch.models(str(member.pk))
                    batch.review(str(member.pk))
            return len(captured)
        self.assertEqual(queries(self.people[:1]), queries(self.people))

    def test_returned_selection_cannot_change_another_subject(self):
        batch = self.batch()
        first = batch.models(str(self.people[0].pk))[0]
        first['transport'] = 'invalid'
        self.assertEqual(batch.models(str(self.people[1].pk))[0]['endpoint']['label'], 'first')

    def test_endpoint_revision_and_security_origin_restrictions_match(self):
        from .model_endpoints import register_model_endpoint, revise_model_endpoint
        fields = dict(kind='openai', base_url='https://api.openai.com', model='gpt-5.6-luna',
                      context_tokens=262144, max_output_tokens=1024)
        endpoint = register_model_endpoint(self.admin, label='luna', **fields)
        select_model(self.admin, transport='endpoint', endpoint=endpoint.pk)
        before = self.assert_parity()
        revised = revise_model_endpoint(self.admin, endpoint, **{**fields, 'max_output_tokens': 4096})
        fresh = self.assert_parity()
        subject = str(self.people[0].pk)
        self.assertNotEqual(before.models(subject), fresh.models(subject))
        self.assertEqual(fresh.models(subject)[0]['endpoint']['max_output_tokens'], 4096)
        ModelAccessPolicy.objects.create(organization=self.org, revision=900,
            allowed_models=[f'endpoint:{revised.pk}'], allowed_origins=[], created_by=self.admin)
        self.assert_parity()
        with self.assertRaises(ProviderDenied):
            self.batch().models(subject)

    def test_expired_and_inactive_groups_do_not_contribute(self):
        from datetime import timedelta
        from django.utils import timezone
        from .models import PolicyTeamMembership, Team
        first = save_group(self.admin, name='Expired', subjects=[str(p.pk) for p in self.people])
        second = save_group(self.admin, name='Inactive', subjects=[str(p.pk) for p in self.people])
        for team in (first, second):
            save_group_model_policy(self.admin, team, allowed_models=[])
        now = timezone.now()
        PolicyTeamMembership.objects.filter(team=first).update(
            starts_at=now-timedelta(days=2), expires_at=now-timedelta(days=1))
        Team.objects.filter(pk=second.pk).update(active=False)
        batch = self.assert_parity()
        self.assertEqual(batch.models(str(self.people[0].pk))[0]['endpoint']['label'], 'first')

    def test_bot_choice_limit_remains_per_subject(self):
        from .models import BotModelChoice
        from workspaces.node_model_registry import MAX_BOT_PICKS
        team = save_group(self.admin, name='Picks', subjects=[str(p.pk) for p in self.people])
        save_group_model_policy(self.admin, team, allowed_models=[self.A, self.B], default_model=self.A)
        BotModelChoice.objects.bulk_create([
            BotModelChoice(organization=self.org, membership=person, bot=uuid4(), model_key=self.B, revision=1)
            for person in self.people for _ in range(MAX_BOT_PICKS+1)])
        batch = self.assert_parity()
        for person in self.people:
            self.assertEqual(len(batch.models(str(person.pk))[1]), MAX_BOT_PICKS)
