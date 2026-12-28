"""Unit tests for clear_provider_environment() hygiene and process-level serialization."""
import os
from unittest import mock

from django.test import SimpleTestCase

from guest.hermes import bootstrap


class GuestEnvHygieneTests(SimpleTestCase):
    def test_strips_expanded_secret_patterns(self):
        env = {
            'AWS_ACCESS_KEY_ID': 'AKIA...',
            'DATABASE_URL': 'postgres://u:p@db/x',
            'REDIS_URL': 'redis://:p@cache/0',
            'GITHUB_PAT': 'ghp_xxx',
            'DB_PASSWORD': 'pw',
            'USER_PASSWD': 'pw',
            'SERVICE_CREDENTIAL': 'cred',
            'CLOUD_CREDENTIALS': 'creds',
            'API_AUTH': 'tok',
            'APP_DSN': 'dsn',
            'PRIVATE_KEY_ED25519': 'key',
            'KEEP_ME': 'safe',
        }
        with mock.patch.dict(os.environ, env, clear=True):
            bootstrap.clear_provider_environment()
            for key in env:
                if key == 'KEEP_ME':
                    self.assertEqual(os.environ[key], 'safe')
                else:
                    self.assertNotIn(key, os.environ, f'{key} should have been stripped')

    def test_install_upstream_seams_clears_env_only_once_per_process(self):
        with (
            mock.patch.dict(bootstrap._PROCESS, {'config': {'already': True}}, clear=True),
            mock.patch.object(bootstrap, 'turn_config', return_value={'fresh': True}),
            mock.patch.object(bootstrap, 'activate_durable_packages'),
            mock.patch.object(bootstrap, 'clear_provider_environment') as clear_env,
        ):
            frozen = bootstrap.install_upstream_seams('http://127.0.0.1:1/v1')
        self.assertEqual(frozen, {'fresh': True})
        clear_env.assert_not_called()
