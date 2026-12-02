"""The service web server command; no capacity claim."""
from importlib.metadata import PackageNotFoundError
import sys
from unittest import TestCase
from unittest.mock import patch

from scripts.private_web_server import command
from .firecracker import ProviderDenied


class PrivateWebServerTests(TestCase):

    def test_unknown_or_missing_candidate_and_invalid_locator_refuse(self):
        # N18-SL-1: this module gives only the service web server.
        for interpreter,port,server in ((sys.executable,True,'service'),
                (sys.executable,80,'service'),('relative-python',18341,'service'),
                (sys.executable,18341,'unknown'),(sys.executable,18341,'runserver'),(sys.executable,18341,'gunicorn')):
            with self.subTest(port=port,server=server),self.assertRaises(ProviderDenied):
                command(interpreter,port,server=server)
        for installed in ('26.1.0','26.3.0'):
            with patch('scripts.private_web_server.version',return_value=installed),self.assertRaises(ProviderDenied):
                command(sys.executable,18341,server='service')
        service=command(sys.executable,18341)
        self.assertIn('control_plane.wsgi:static_application',service)
        self.assertEqual(service[service.index('--workers')+1],'1')
        self.assertNotIn('--access-logfile',service)
        with patch('scripts.private_web_server.version',side_effect=PackageNotFoundError),self.assertRaises(ProviderDenied):
            command(sys.executable,18341,server='service')
