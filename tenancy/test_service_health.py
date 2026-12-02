"""The connection probe keeps page notices and does not construct page data."""
from unittest.mock import patch

from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import User
from .sign_in import AUTH_SEEN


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
