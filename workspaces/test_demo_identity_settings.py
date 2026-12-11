"""Demo launcher settings: the private directories and the web environment."""
import os
import stat
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from chat_runtime import (prepare_private_directory, prepare_web_mail_secret,  # noqa: E402
                          public_origin_environment, world_environment)

from workspaces.firecracker import ProviderDenied  # noqa: E402


class SecretDirectoryTests(TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / 'private'

    def test_creates_private_directory_and_tightens_existing_files(self):
        prepare_private_directory(self.directory, os.getuid())
        secret = self.directory / 'provider.secret'
        secret.write_text('value')
        os.chmod(secret, 0o644)
        os.chmod(self.directory, 0o755)
        prepare_private_directory(self.directory, os.getuid())
        self.assertEqual(stat.S_IMODE(os.stat(self.directory).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(secret).st_mode), 0o600)
        self.assertEqual(secret.read_text(), 'value')
        # The SMTP password directory gets the same treatment, only when mail is configured.
        mail = Path(self.temporary.name) / 'mail'
        mail.mkdir(mode=0o755)
        password = mail / 'smtp-password'
        password.write_text('smtp')
        os.chmod(password, 0o644)
        prepare_web_mail_secret({'DEZK_EMAIL_PASSWORD_FILE': str(password)}, os.getuid())
        self.assertEqual(stat.S_IMODE(os.stat(password).st_mode), 0o644)
        prepare_web_mail_secret({'DEZK_EMAIL_HOST': 'smtp.example',
                                 'DEZK_EMAIL_PASSWORD_FILE': str(password)}, os.getuid())
        self.assertEqual(stat.S_IMODE(os.stat(mail).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(password).st_mode), 0o600)

    def test_refuses_links_and_non_directories(self):
        self.directory.mkdir()
        (self.directory / 'link').symlink_to('/etc/passwd')
        with self.assertRaises(ProviderDenied):
            prepare_private_directory(self.directory, os.getuid())
        other = Path(self.temporary.name) / 'file'
        other.write_text('x')
        with self.assertRaises(ProviderDenied):
            prepare_private_directory(other, os.getuid())


class LauncherEnvironmentTests(TestCase):
    def test_world_and_public_settings_without_the_operator_site(self):
        from unittest.mock import patch
        with patch.dict('os.environ', {'DEZK_WORLD_ID': 'example-world-002'}):
            self.assertEqual(world_environment(), {'DEZK_WORLD_ID': 'example-world-002'})
        self.assertEqual(world_environment({}), {'DEZK_WORLD_ID': 'default'})
        # docs/editions.md: the web process gets its public origin, app origin (a frame source) and mail settings,
        # and no organization identity-provider settings.
        launcher = {'DEZK_EMAIL_HOST': 'smtp.example', 'DEZK_SSO_REDIRECT_URI': 'https://x/cb',
                    'MICROSOFT_OIDC_CLIENT_ID': 'entra-client', 'UNRELATED': 'x', 'DEZK_APP_ORIGIN': 'https://apps.example'}
        self.assertEqual(public_origin_environment('https://demo.example', launcher),
                         {'DEZK_PUBLIC_ORIGIN': 'https://demo.example', 'DEZK_EMAIL_HOST': 'smtp.example',
                          'DEZK_APP_ORIGIN': 'https://apps.example'})
        import chat_runtime
        from workspaces import extensions
        self.assertFalse(hasattr(chat_runtime, 'operator_process'))
        # docs/editions.md (amendment of 2026-11-26): they come from the environment and start phases of launch services.
        # The tree decides, not DEZK_EDITION. A tree reads the same launch services, providers and veto hooks
        # with a hand-set DEZK_EDITION=open, and an open tree has none.
        from workspaces.edition import open_tree
        read = lambda: (extensions.launch_phase('environment'), extensions.launch_phase('start'),
                        extensions.registry('providers').keys(),
                        tuple(hook for event in extensions.EVENTS for hook in extensions._hooks(event, 'veto')))
        with patch.dict('os.environ', {'DEZK_EDITION': 'open'}):
            hand_set = read()
        self.assertEqual(hand_set, read())
        if open_tree():
            self.assertFalse(any(hand_set))
        # The suite of an extension checks the phases of its launch services.
        # An exited process fails its readiness wait at once; other refusals retry until the bound.
        import time
        from host_support import ReadinessFailed, wait_for
        started = time.monotonic()
        with self.assertRaises(ReadinessFailed):
            wait_for(lambda: (_ for _ in ()).throw(ReadinessFailed('exited')), timeout=60)
        attempts = []
        self.assertTrue(wait_for(lambda: attempts.append(1) or len(attempts) > 2 or (_ for _ in ()).throw(
            ProviderDenied('not yet')), timeout=60))
        self.assertLess(time.monotonic() - started, 5)
