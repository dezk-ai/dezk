"""Actual Linux exec, private descriptor and registry-peer qualification."""
import os
from unittest import skipUnless

from django.test import SimpleTestCase
from control_plane import dezk_env


@skipUnless(dezk_env.get('DEZK_NATIVE_SERVICE_IDENTITIES') == '1' and os.geteuid() == 0,
            'Explicit root service-identity qualification is required.')
class CurrentRootServiceIdentityTests(SimpleTestCase):
    def test_actual_exec_descriptors_and_presence_only_socket(self):
        from testing.runtime_service_identity_fixture import qualify
        self.assertEqual(qualify(), dict(qualified=True, entry_points=8, gateway_cases=7, distinct_uids=4))
