"""Installation routes for the web application (ADR 0097)."""
import json
import re
from pathlib import Path

from django.test import Client, TestCase

from .models import Membership, Organization, User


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
