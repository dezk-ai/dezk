"""The colleagues a member may share a bot with (ADR 0052 amendment 2026-10-12)."""
from django.test import TestCase

from .models import Membership, Organization, User

URL = '/account/colleagues/api/'


class ColleagueListTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name='Company', slug='company')
        self.other_org = Organization.objects.create(name='Other', slug='other')
        member = lambda org, name, **fields: Membership.objects.create(
            organization=org, user=User.objects.create_user(username=name, email=f'{name}@example.com', first_name=name.title()), **fields)
        self.me = member(self.org, 'me')
        self.ada = member(self.org, 'ada')
        self.suspended = member(self.org, 'gone', status=Membership.Status.SUSPENDED)
        self.foreign = member(self.other_org, 'foreign')


    def test_lists_only_active_colleagues_of_the_same_company(self):
        self.client.force_login(self.me.user)
        answer = self.client.get(URL)
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer['Cache-Control'].count('no-store'), 1)
        self.assertEqual(answer.json(), {'colleagues': [
            {'subject': str(self.ada.pk), 'name': 'Ada', 'handle': 'ada@example.com'}]})

    def test_an_inactive_member_reads_nothing(self):
        self.client.force_login(self.suspended.user)
        self.assertEqual(self.client.get(URL).status_code, 404)
