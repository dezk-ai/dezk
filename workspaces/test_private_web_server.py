"""The service web server command; no capacity claim."""
from importlib.metadata import PackageNotFoundError
import sys
from unittest import TestCase
from unittest.mock import patch

from django.contrib.sessions.backends.db import SessionStore as DatabaseSessionStore
from django.utils.module_loading import import_string
from gunicorn.config import Config
from gunicorn.workers.gthread import ThreadWorker

from control_plane import settings as control_plane_settings
from scripts.private_web_server import SERVICE_THREADS, SERVICE_WORKERS, command, profile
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
        self.assertEqual(service[service.index('--workers')+1],str(SERVICE_WORKERS))
        self.assertEqual(service[service.index('--threads')+1],str(SERVICE_THREADS))
        service_profile=profile('service')
        self.assertEqual(service_profile['workers_per_replica'],4)
        self.assertEqual(service_profile['threads_per_worker'],6)
        self.assertEqual(service_profile['workers_per_replica']*service_profile['threads_per_worker'],24)
        # Validate every CLI flag against Gunicorn's own option parser and config setter.
        config=Config()
        parsed=config.parser().parse_args(service[3:])
        self.assertEqual(parsed.args,['control_plane.wsgi:static_application'])
        for key,value in vars(parsed).items():
            if key!='args' and value is not None:
                config.set(key,value)
        self.assertEqual(config.workers,SERVICE_WORKERS)
        self.assertEqual(config.threads,SERVICE_THREADS)
        self.assertIs(config.worker_class,ThreadWorker)
        self.assertEqual(config.worker_connections,2*SERVICE_THREADS)
        # Web tier relies on database-backed sessions rather than in-memory or cache sessions.
        session_engine=control_plane_settings.SESSION_ENGINE
        self.assertEqual(session_engine,'tenancy.session_store')
        self.assertTrue(issubclass(import_string(f'{session_engine}.SessionStore'),DatabaseSessionStore))
        self.assertNotIn('--access-logfile',service)
        with patch('scripts.private_web_server.version',side_effect=PackageNotFoundError),self.assertRaises(ProviderDenied):
            command(sys.executable,18341,server='service')
