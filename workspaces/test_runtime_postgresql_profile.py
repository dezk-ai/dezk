"""Closed setup, body, and cleanup semantics for the shared spawn preflight."""
from contextlib import ExitStack
from types import SimpleNamespace

from unittest import TestCase
from unittest.mock import Mock, patch

from .firecracker import ProviderDenied
from .runtime_postgresql_profile import checked_spawn_profile, BoundedServiceConnectionFactory


class CheckedSpawnProfileTests(TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.factory = Mock()
        self.descriptor_close = self.mock('os.close')
        self.mock('os.geteuid', return_value=0)
        self.mock('os.open', return_value=27)
        self.mock('protect_service_profile')
        self.mock('service_profile_binding', return_value={'binding': 'exact'})
        self.capability = object()
        self.mock('SpawnServiceProfile', return_value=self.capability)

    def mock(self, name, **kwargs):
        return self.stack.enter_context(patch('workspaces.runtime_postgresql_profile.' + name, **kwargs))

    def context(self):
        return checked_spawn_profile('/fixture/profile', 'synthetic', {'binding': 'exact'},
                                     lambda descriptor: self.factory, 'Setup refused.')

    def test_body_exceptions_escape_as_the_same_object_after_cleanup(self):
        for error in (OSError('io'), ValueError('value'), TypeError('type'),
                      KeyError('key'), ProviderDenied('body')):
            with self.subTest(error=type(error).__name__):
                error.timeout = 17
                with self.assertRaises(type(error)) as caught:
                    with self.context() as capability:
                        self.assertIs(capability, self.capability)
                        raise error
                self.assertIs(caught.exception, error)
                self.assertEqual(caught.exception.timeout, 17)
                self.descriptor_close.assert_called_with(27)
        self.assertEqual(self.factory.close.call_count, 5)
        self.assertEqual(self.factory.open_backend.return_value.close.call_count, 5)

    def test_setup_refusal_is_translated_and_releases_resources(self):
        self.factory.open_backend.side_effect = ValueError('setup')
        with self.assertRaisesRegex(ProviderDenied, 'Setup refused.'):
            with self.context():
                self.fail('Setup admitted a refused profile.')
        self.factory.close.assert_called_once()
        self.descriptor_close.assert_called_once_with(27)

        # Connection refusal keeps its public error while recording only the
        # fixed phase and class. Secret-bearing driver/budget text stays private.
        import psycopg
        for phase in ('connection-budget','connect'):
            with self.subTest(phase=phase):
                factory=BoundedServiceConnectionFactory.__new__(BoundedServiceConnectionFactory)
                factory.expected_uid=0;factory.application_name='synthetic-content'
                factory.refusal='Public connection refusal.';factory.failure_type=ProviderDenied
                factory.profile=SimpleNamespace(database='db',user='private-role',password='private-password',
                    host='127.0.0.1',port=5432,sslrootcert='/private/ca')
                factory.budget=Mock()
                factory.budget.acquire.return_value=31
                if phase=='connection-budget':
                    factory.budget.acquire.side_effect=ProviderDenied('private-budget-detail')
                with patch.dict('os.environ',{},clear=True), \
                     patch('workspaces.runtime_postgresql_profile._ca'), \
                     patch('workspaces.runtime_postgresql_profile._BudgetedConnection.connect',
                        side_effect=psycopg.OperationalError('private-password private-dsn')), \
                     self.assertLogs('workspaces.runtime_postgresql_profile',level='WARNING') as logs:
                    with self.assertRaisesRegex(ProviderDenied,'Public connection refusal.'):
                        factory()
                message=' '.join(logs.output)
                self.assertIn('phase='+phase,message)
                self.assertIn('service=synthetic-content',message)
                self.assertNotIn('private-',message)
                self.assertEqual(factory.budget.release.call_count,int(phase=='connect'))

        # A caller that waited for a slot uses the connection that the previous holder kept during the wait. It opens
        # no login of its own, so many waiting callers do not pass the login limit of the role.
        kept=Mock()
        def waited():
            factory._idle_kept[factory._key()]=[(kept,Mock())]
            return 31
        factory.budget.acquire.side_effect=waited
        with patch.object(BoundedServiceConnectionFactory,'_reusable',return_value=True), \
             patch('workspaces.runtime_postgresql_profile._BudgetedConnection.connect') as connect:
            self.assertIs(factory(),kept)
        connect.assert_not_called()
        kept.attach_slot.assert_called_once_with(31,factory.budget.release)

    def test_cleanup_failure_takes_precedence_with_body_as_context(self):
        body = ProviderDenied('body')
        cleanup = OSError('cleanup')
        self.descriptor_close.side_effect = cleanup
        with self.assertRaises(OSError) as caught:
            with self.context():
                raise body
        self.assertIs(caught.exception, cleanup)
        self.assertIs(caught.exception.__context__, body)

    def test_factory_cleanup_failure_still_closes_profile_descriptor(self):
        self.factory.open_backend.side_effect = ValueError('setup')
        cleanup = OSError('factory cleanup')
        self.factory.close.side_effect = cleanup
        with self.assertRaises(OSError) as caught:
            with self.context():
                self.fail('Setup admitted a refused profile.')
        self.assertIs(caught.exception, cleanup)
        self.descriptor_close.assert_called_once_with(27)
