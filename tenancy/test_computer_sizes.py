"""ADR 0139: a holder of the SIZES capability assigns computer sizes; the host asks at boot."""
from unittest.mock import patch
from uuid import uuid4

from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse

from workspaces.connector_endpoint_registry import (ConnectorEndpointRegistry, computer_size_checked,
                                                    django_computer_size)
from workspaces.firecracker import ProviderDenied

from .computer_sizes import effective_size, set_default_size, set_member_size
from .models import ComputerSizeChange, Membership, Organization, User
from .role_authoring import replace_roles
from .membership_test_fixtures import cutover_roles


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ComputerSizeTests(TestCase):
    def setUp(self):
        self.company = Organization.objects.create(name='Size Company', slug='sizes')
        self.other = Organization.objects.create(name='Elsewhere', slug='elsewhere-sizes')
        self.admin = cutover_roles(Membership.objects.create(user=User.objects.create_user(username='size-admin', password='x'),
                                               organization=self.company, role=Membership.Role.SECURITY_ADMIN))
        self.plain = Membership.objects.create(user=User.objects.create_user(username='size-member', password='x'),
                                               organization=self.company)
        self.auditor = Membership.objects.create(user=User.objects.create_user(username='size-auditor', password='x'),
                                                 organization=self.company, role=Membership.Role.AUDITOR)
        self.stranger = Membership.objects.create(user=User.objects.create_user(username='size-stranger', password='x'),
                                                  organization=self.other)
        self.client.login(username='size-admin', password='x')

    def post(self, name, **data):
        return self.client.post(reverse(name), data, follow=True)

    def notice(self, response):
        # The save redirects to the standalone page, whose bootstrap carries the notice.
        self.assertEqual(response.redirect_chain[-1][0], reverse('home'))
        return self.client.get(reverse('api-bootstrap')).json()['notices']['settings']

    def size(self, member):
        member.refresh_from_db()
        member.organization.refresh_from_db()
        return effective_size(member)

    def test_an_administrator_sizes_a_member_and_the_change_is_recorded(self):
        self.assertEqual(self.size(self.plain), 'small')
        notice = self.notice(self.post('people-computer-size', membership=str(self.plain.pk), size='large'))
        self.assertIn('16 GB memory, 8 processors', notice)
        self.assertIn('next time the computer starts from cold', notice)
        self.assertEqual(self.size(self.plain), 'large')
        change = ComputerSizeChange.objects.get()
        self.assertEqual((change.membership, change.actor, change.previous, change.current),
                         (self.plain, self.admin, '', 'large'))
        self.assertIn('already has', self.notice(self.post('people-computer-size', membership=str(self.plain.pk),
                                                           size='large')))
        self.assertEqual(ComputerSizeChange.objects.count(), 1)
        with self.assertRaises(ValueError):
            change.save()


    def test_members_without_their_own_size_follow_the_company_default(self):
        self.post('people-computer-size', membership=str(self.plain.pk), size='large')
        notice = self.notice(self.post('company-computer-size', size='medium'))
        self.assertIn('Members without their own size follow it', notice)
        self.assertEqual((self.size(self.plain), self.size(self.admin), self.size(self.auditor)),
                         ('large', 'medium', 'medium'))
        self.post('people-computer-size', membership=str(self.plain.pk), size='')
        self.assertEqual(self.size(self.plain), 'medium')
        default = ComputerSizeChange.objects.filter(membership=None).get()
        self.assertEqual((default.actor_id, default.current), (self.admin.pk, 'medium'))
        self.assertEqual(Organization.objects.get(pk=self.other.pk).default_computer_size, 'small')

    def test_only_listed_sizes_are_accepted(self):
        for size in ('tiny', '8192', 'LARGE', ' small'):
            with self.subTest(size=size):
                self.assertIn('listed sizes', self.notice(self.post('people-computer-size',
                                                                    membership=str(self.plain.pk), size=size)))
                self.assertIn('listed sizes', self.notice(self.post('company-computer-size', size=size)))
        self.assertIn('listed sizes', self.notice(self.post('company-computer-size', size='')))
        self.assertFalse(ComputerSizeChange.objects.exists())

    def test_only_a_sizes_holder_of_the_company_can_change_sizes(self):
        self.assertEqual(self.client.post(reverse('people-computer-size'),
                                          {'membership': str(self.stranger.pk), 'size': 'large'}).status_code, 404)
        for username in ('size-member', 'size-auditor'):
            self.client.login(username=username, password='x')
            self.assertEqual(self.client.post(reverse('people-computer-size'),
                                              {'membership': str(self.plain.pk), 'size': 'large'}).status_code, 404)
            self.assertEqual(self.client.post(reverse('company-computer-size'), {'size': 'large'}).status_code, 404)
        self.assertFalse(ComputerSizeChange.objects.exists())
        self.assertEqual(self.size(self.stranger), 'small')

    def test_on_the_current_role_model_the_company_administrator_sizes_and_the_security_administrator_cannot(self):
        company = Organization.objects.create(name='Product Roles', slug='sizes-v1')
        members = {}
        for name, roles in (('v1-company-admin', ['company_admin']), ('v1-security-admin', ['security_admin']),
                            ('v1-member', ['member'])):
            members[name] = Membership.objects.create(user=User.objects.create_user(username=name, password='x'),
                                                      organization=company)
            with transaction.atomic():
                replace_roles(members[name], roles)
        target = members['v1-member']
        self.client.login(username='v1-security-admin', password='x')
        self.assertEqual(self.client.post(reverse('people-computer-size'),
                                          {'membership': str(target.pk), 'size': 'large'}).status_code, 404)
        self.assertEqual(self.client.post(reverse('company-computer-size'), {'size': 'large'}).status_code, 404)
        with self.assertRaises(ValidationError):
            set_member_size(members['v1-security-admin'], target, 'large')
        with self.assertRaises(ValidationError):
            set_default_size(members['v1-security-admin'], 'large')
        self.assertFalse(ComputerSizeChange.objects.filter(organization=company).exists())
        self.client.login(username='v1-company-admin', password='x')
        self.post('people-computer-size', membership=str(target.pk), size='large')
        self.post('company-computer-size', size='medium')
        self.assertEqual(self.size(target), 'large')
        self.assertEqual(self.size(members['v1-security-admin']), 'medium')


class ComputerSizeAnswerTests(TestCase):
    """The host asks the control plane through the endpoint registry when a computer boots."""

    def setUp(self):
        self.company = Organization.objects.create(name='Answer Company', slug='answer', default_computer_size='medium')
        self.member = Membership.objects.create(user=User.objects.create_user(username='answer-member'),
                                                organization=self.company)

    def test_the_answer_is_the_active_members_size_and_nothing_else(self):
        size = django_computer_size()
        self.assertEqual(size(str(self.company.pk), str(self.member.pk)), {'size': 'medium'})
        self.member.computer_size = 'large'
        self.member.save(update_fields=['computer_size'])
        self.assertEqual(size(str(self.company.pk), str(self.member.pk)), {'size': 'large'})
        other = Organization.objects.create(name='Other', slug='answer-other')
        for tenant, subject in ((str(other.pk), str(self.member.pk)), (str(self.company.pk), str(uuid4()))):
            with self.subTest(tenant=tenant), self.assertRaises(ProviderDenied):
                size(tenant, subject)
        self.member.status = Membership.Status.SUSPENDED
        self.member.save(update_fields=['status'])
        with self.assertRaises(ProviderDenied):
            size(str(self.company.pk), str(self.member.pk))

    def test_the_registry_passes_only_a_catalog_size(self):
        registry = ConnectorEndpointRegistry(lambda tenant, provider: None, allowed_uids=[7],
                                             computer_size=lambda tenant, subject: {'size': 'large'})
        ids = {'tenant': str(uuid4()), 'subject': str(uuid4())}
        self.assertEqual(registry.handle({'action': 'computer_size', **ids}, 7), {'size': 'large'})
        with self.assertRaises(ProviderDenied):
            registry.handle({'action': 'computer_size', **ids}, 8)
        with self.assertRaises(ProviderDenied):
            registry.handle({'action': 'computer_size', **ids, 'size': 'large'}, 7)
        for bad in ({'size': 'huge'}, {'size': 'large', 'memory': 1}, {'size': 8192}, None):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                computer_size_checked(bad)
        unavailable = ConnectorEndpointRegistry(lambda tenant, provider: None, allowed_uids=[7])
        with self.assertRaises(ProviderDenied):
            unavailable.handle({'action': 'computer_size', **ids}, 7)
