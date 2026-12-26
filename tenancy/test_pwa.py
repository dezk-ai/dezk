"""Installation routes for the web application (ADR 0097)."""
import json
import re
from pathlib import Path

from django.test import Client, TestCase

from .models import Membership, Organization, User
from types import SimpleNamespace
from django.test import SimpleTestCase
from django.utils import timezone
from .member_timezone import MemberTimezoneMiddleware
from django.urls import reverse
from unittest.mock import patch
from django.db import connection
from django.test.utils import CaptureQueriesContext


class InstallationTests(TestCase):
    def test_manifest_names_the_application_and_icons_that_resolve(self):
        response = Client().get('/manifest.webmanifest')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/manifest+json')
        body = json.loads(response.content)
        self.assertEqual((body['start_url'], body['scope'], body['display']), ('/', '/', 'standalone'))
        self.assertEqual({icon['purpose'] for icon in body['icons']}, {'any', 'maskable'})
        for icon in body['icons']:
            self.assertTrue(icon['src'].startswith('/static/tenancy/'))
            path = Path(__file__).parent / 'static' / icon['src'].removeprefix('/static/')
            self.assertTrue(path.read_bytes().startswith(b'\x89PNG'))

    def test_service_worker_handles_only_push_and_opens_only_alert_links(self):
        response = Client().get('/sw.js')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'text/javascript')
        self.assertEqual(response['Cache-Control'], 'no-cache')
        script = response.content.decode()
        listeners = set(re.findall(r"addEventListener\('([a-z]+)'", script))
        self.assertEqual(listeners, {'install', 'activate', 'push', 'notificationclick'})
        self.assertNotIn('caches.', script)
        self.assertNotIn('respondWith', script)
        self.assertIn("'/?alert=' + id", script)
        # Open pages are told only that alerts changed; the message names no event or text.
        self.assertIn("client.postMessage({type: 'alerts-changed'})", script)
        self.assertEqual(Client().post('/sw.js').status_code, 405)

    def test_every_alert_kind_has_its_own_push_text(self):
        # Routine alerts fell back to the generic push text.
        from workspaces.alert_notifier import KINDS, _notifier_class
        # F9: the kinds of an extension have their texts in the assets that the route serves after the worker,
        # also the further source kinds of its notifier.
        script = Client().get('/sw.js').content.decode()
        tables = re.findall(r'(?:const TEXT = |Object\.assign\(TEXT, )\{(.*?)\}', script, re.S)
        self.assertEqual(set(re.findall(r"'([a-z-]+)':", ''.join(tables))), set(KINDS) | set(_notifier_class().added_kinds))

    def test_pages_link_the_manifest_without_member_data_in_the_routes(self):
        user = User.objects.create_user(username='alice')
        Membership.objects.create(user=user, organization=Organization.objects.create(name='Private Co', slug='p'))
        client = Client()
        client.force_login(user)
        self.assertContains(client.get('/'), '<link rel="manifest" href="/manifest.webmanifest">')
        self.assertContains(client.get('/?client=standalone'), 'apple-touch-icon.png')
        self.assertContains(client.get('/'), 'tenancy/favicon.svg')
        for path in ('/manifest.webmanifest', '/sw.js'):
            self.assertNotIn(b'Private Co', client.get(path).content)


# --- Merged from tenancy/test_member_timezone.py ---

class MemberTimezoneTests(SimpleTestCase):
    def zone_during(self, user):
        seen = []
        middleware = MemberTimezoneMiddleware(lambda request: seen.append(timezone.get_current_timezone_name()))
        middleware(SimpleNamespace(user=user))
        return seen[0]


    def test_an_unknown_empty_or_signed_out_zone_keeps_the_server_default(self):
        for user in (SimpleNamespace(is_authenticated=True, timezone='Mars/Olympus'),
                     SimpleNamespace(is_authenticated=True, timezone=''),
                     SimpleNamespace(is_authenticated=False, timezone='America/New_York')):
            self.assertEqual(self.zone_during(user), 'UTC')


# --- Merged from tenancy/test_release_notes.py ---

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


# --- Merged from tenancy/test_service_health.py ---

class ServiceHealthTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='probe-user')
        self.client.force_login(self.user)

    @patch('tenancy.views.home_context', side_effect=AssertionError('No page construction'))
    def test_authenticated_probe_keeps_notices_and_has_a_small_query_budget(self, home):
        notices = {name: 'Retain ' + name for name in (
            'settings_notice', 'room_notice', 'network_notice', 'settings_tab',
            'connector_notice', 'models_task', 'model_endpoint_draft')}
        notices['connector_result'] = {'status': 'saved'}
        session = self.client.session
        session.update(notices)
        session.save()
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse('service-health'), HTTP_ACCEPT='application/json')
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.content, b'')
        self.assertIn('no-store', response.headers['Cache-Control'])
        # The database session and authenticated user are sufficient.
        self.assertLessEqual(len(queries), 2)
        self.assertEqual({name: self.client.session[name] for name in notices}, notices)
        home.assert_not_called()
