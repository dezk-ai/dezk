"""The alert adapter (ADR 0097): the owner is the session's, never the page's."""
import hashlib
import json
from unittest.mock import patch
from uuid import uuid4

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from workspaces.firecracker import ProviderDenied
from .models import ConnectorGrant, Membership, Organization, User

SUBSCRIPTION = {'endpoint': 'https://fcm.googleapis.com/fcm/send/x', 'keys': {'p256dh': 'p', 'auth': 'a'}}


@override_settings(ALERT_NOTIFIER_SOCKET='/private/alerts.sock', ALERT_NOTIFIER_UID=4321)
class AlertViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='alice')
        self.company = Organization.objects.create(name='Fixture', slug='fixture')
        self.member = Membership.objects.create(user=self.user, organization=self.company)
        self.client.force_login(self.user)
        self.owner = {'tenant': str(self.company.pk), 'subject': str(self.member.pk)}

    def post(self, name, body):
        return self.client.post(reverse(name), json.dumps(body), content_type='application/json')

    @patch('tenancy.alert_views.rpc', return_value={'registered': True, 'expires': 1})
    def test_registration_uses_the_session_owner_and_its_digest(self, rpc):
        device = str(uuid4())
        response = self.post('alerts-subscribe', {'device': device, 'subscription': SUBSCRIPTION})
        self.assertEqual(response.status_code, 200)
        request = rpc.call_args.args[1]
        self.assertEqual(request['owner'], self.owner)
        self.assertEqual(request['session'], hashlib.sha256(self.client.session.session_key.encode()).hexdigest())
        self.assertEqual(rpc.call_args.kwargs['expected_uid'], 4321)
        foreign = {'device': device, 'subscription': SUBSCRIPTION, 'owner': {'tenant': str(uuid4()), 'subject': str(uuid4())}}
        self.assertEqual(self.post('alerts-subscribe', foreign).status_code, 400)
        self.assertEqual(rpc.call_count, 1)

    @patch('tenancy.alert_views.rpc', side_effect=ProviderDenied('Push endpoint refused.'))
    def test_refusals_and_unknown_alerts_disclose_nothing(self, rpc):
        response = self.post('alerts-subscribe', {'device': str(uuid4()), 'subscription': SUBSCRIPTION})
        self.assertEqual(response.status_code, 409)
        self.assertNotIn('Push endpoint', response.content.decode())
        self.assertEqual(self.client.get(reverse('alerts-resolve', args=[uuid4()])).status_code, 404)

    @patch('tenancy.alert_views.rpc', return_value={'conversation': str(uuid4()), 'kind': 'turn-finished'})
    def test_an_alert_resolves_for_the_session_owner(self, rpc):
        event = uuid4()
        response = self.client.get(reverse('alerts-resolve', args=[event]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(rpc.call_args.args[1], {'action': 'alerts.resolve', 'owner': self.owner, 'event': str(event)})

    def test_signed_out_and_disabled_requests_are_refused(self):
        self.assertEqual(Client().get(reverse('alerts-key')).status_code, 302)
        with override_settings(ALERT_NOTIFIER_SOCKET=''):
            self.assertEqual(self.client.get(reverse('alerts-key')).status_code, 404)


    @patch('tenancy.views.revoke')
    @patch('tenancy.alert_views.rpc', side_effect=OSError('notifier down'))
    def test_sign_out_ends_this_sessions_devices_even_when_the_notifier_is_down(self, rpc, revoke):
        digest = hashlib.sha256(self.client.session.session_key.encode()).hexdigest()
        response = self.client.post(reverse('logout'))
        # CASA 6.6.1: the browser deletes cached pages and stored items, each cookie of this site expires by name
        # with the attributes it was set with, and the sign-in page clears the stored items too.
        self.assertEqual((response['Location'], response['Clear-Site-Data']),
                         (reverse('login') + '?reason=signed-out', '"cache", "storage"'))
        self.assertEqual({name: (response.cookies[name]['max-age'], response.cookies[name]['path'],
                                 response.cookies[name]['secure'], response.cookies[name]['samesite'])
                          for name in ('sessionid', 'csrftoken', 'messages')},
                         {'sessionid': (0, '/', True, 'Lax'), 'csrftoken': (0, '/', True, 'Strict'),
                          'messages': (0, '/', True, 'Lax')})
        self.assertTrue(self.client.get(response['Location']).context['auth_snapshot']['clearStorage'])
        self.assertEqual(rpc.call_args.args[1], {'action': 'alerts.end', 'owner': self.owner, 'session': digest})

    @patch('tenancy.alert_views.rpc', return_value={'ended': 2})
    def test_suspension_ends_every_device_of_the_member(self, rpc):
        admin = Membership.objects.create(user=User.objects.create_user(username='admin'), organization=self.company,
                                          role=Membership.Role.SECURITY_ADMIN)
        client = Client()
        client.force_login(admin.user)
        # The alerts end after the suspension commits.
        with self.captureOnCommitCallbacks(execute=True):
            client.post(reverse('people-status'), {'membership': str(self.member.pk), 'action': 'suspend'})
        self.member.refresh_from_db()
        self.assertEqual(self.member.status, Membership.Status.SUSPENDED)
        self.assertEqual(rpc.call_args.args[1], {'action': 'alerts.end', 'owner': self.owner})

    @patch('tenancy.alert_views.rpc', return_value={'events': [], 'before': None, 'unread': 0})
    def test_history_and_read_use_selected_member_and_refuse_foreign_or_unknown_events(self, rpc):
        response = self.client.get(reverse('alerts-history'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(rpc.call_args.args[1], {'action': 'alerts.history', 'owner': self.owner, 'before': None})
        self.assertEqual(self.client.get(reverse('alerts-history'), {'before': 'bad'}).status_code, 400)
        self.assertEqual(self.post('alerts-read', {'event': str(uuid4()), 'owner': self.owner}).status_code, 400)
        event = str(uuid4())
        self.assertEqual(self.post('alerts-read', {'event': event}).status_code, 200)
        self.assertEqual(rpc.call_args.args[1], {'action': 'alerts.read', 'owner': self.owner, 'event': event})
        self.assertEqual(self.post('alerts-delete', {'event': event}).status_code, 200)
        self.assertEqual(rpc.call_args.args[1], {'action': 'alerts.delete', 'owner': self.owner, 'event': event})
        self.assertEqual(self.post('alerts-delete', {'event': event, 'owner': self.owner}).status_code, 400)
        self.assertEqual(self.post('alerts-delete-all', {'owner': self.owner}).status_code, 400)
        rpc.return_value = {'deleted': 3}
        self.assertEqual(self.post('alerts-delete-all', {}).json(), {'deleted': 3})
        self.assertEqual(rpc.call_args.args[1], {'action': 'alerts.delete_all', 'owner': self.owner})
        rpc.side_effect = ProviderDenied('Notifier unavailable.')
        self.assertEqual(self.post('alerts-delete-all', {}).status_code, 409)
        rpc.side_effect = ProviderDenied('Alert not found.')
        self.assertEqual(self.post('alerts-read', {'event': str(uuid4())}).status_code, 404)
        self.assertEqual(self.post('alerts-delete', {'event': str(uuid4())}).status_code, 404)

    def test_a_reconnect_alert_names_the_member_s_own_connection_and_hides_its_handle(self):
        # ADR 0097 amendment 2026-10-11. The names of the provider connections of an extension are tested in
        # its suite.
        own = ConnectorGrant.objects.create(organization=self.company, subject=self.member, provider='research',
                                            account='alice@example.test', scopes=['mcp'])
        other_user = User.objects.create_user(username='bob')
        foreign = ConnectorGrant.objects.create(
            organization=self.company, subject=Membership.objects.create(user=other_user, organization=self.company),
            provider='research', account='bob@example.test', scopes=['mcp'])
        event = lambda grant: {'event': str(uuid4()), 'kind': 'reconnect-required', 'created': 1, 'text': None,
                               'markdown': None, 'severity': 'warning', 'read': False, 'conversation': None,
                               'grant': str(grant.handle)}
        page = {'events': [event(own), event(foreign)], 'before': None, 'unread': 2}
        with patch('tenancy.alert_views.rpc', return_value=page) as rpc:
            body = self.client.get(reverse('alerts-history')).json()
        self.assertEqual(rpc.call_args.args[1], {'action': 'alerts.history', 'owner': self.owner, 'before': None})
        self.assertEqual([item['text'] for item in body['events']],
                         ['Your research connection alice@example.test expired. Reconnect it in Connections.', None])
        wire = json.dumps(body)
        self.assertNotIn(str(own.handle), wire)
        self.assertNotIn(str(foreign.handle), wire)
        self.assertNotIn('bob@example.test', wire)
