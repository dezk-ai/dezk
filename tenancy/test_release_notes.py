"""Product updates are available to signed-in company members only."""

from django.test import TestCase
from django.urls import reverse

from .models import Membership, Organization, User


class ProductUpdatesTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='updates-member')
        company = Organization.objects.create(name='Updates Company', slug='updates-company')
        self.member = Membership.objects.create(user=self.user, organization=company)

    def test_member_sees_updates_and_returns_to_the_selected_client(self):
        self.client.force_login(self.user)
        page = self.client.get(reverse('updates') + '?client=standalone')
        self.assertContains(page, "What's new")
        self.assertContains(page, 'Changes since the previous release')
        self.assertContains(page, 'Work together')
        self.assertNotContains(page, '24 hours')
        self.assertContains(page, 'Updates Company')
        self.assertContains(page, 'href="/?client=standalone"')
        self.assertEqual(page['Cache-Control'], 'max-age=0, no-cache, no-store, must-revalidate, private')

    def test_signed_out_or_unselected_user_cannot_read_updates(self):
        self.assertEqual(self.client.get(reverse('updates')).status_code, 302)
        self.client.force_login(self.user)
        self.member.delete()
        self.assertEqual(self.client.get(reverse('updates')).status_code, 404)
