"""Publisher scheduling and supported source withdrawal, not real-tunnel qualification."""
from types import SimpleNamespace
from unittest import TestCase, mock

from django.test import SimpleTestCase
from scripts.content_publisher import publication_loop, run
from workspaces.firecracker import ProviderDenied


class StopLoop(BaseException):
    pass


class PublicationCadenceTests(TestCase):
    def full_driver(self, config):
        from publication.content_publisher import ContentPublisher
        publisher = object.__new__(ContentPublisher)
        publisher.config, publisher.node_network = config, None
        publisher._stage = 'ready'
        publisher.cycle = mock.Mock()
        return publisher

    def run_for(self, publisher, config, seconds):
        now = [0.0]
        def sleep(delay):
            now[0] += delay
            if now[0] >= seconds:
                raise StopLoop()
        if not hasattr(publisher, 'wait'):
            publisher.wait = lambda: sleep(1)
        if not hasattr(publisher, 'close'):
            publisher.close = mock.Mock()
        with mock.patch('publication.content_publisher.time.monotonic', lambda: now[0]), \
                mock.patch('publication.content_publisher.time.sleep', sleep):
            with self.assertRaises(StopLoop):
                publication_loop(publisher, config, clock=lambda: now[0])


    def test_failed_initial_validation_never_starts_fast_publication(self):
        config = {'node_authority': True, 'node_network': {}}
        publisher = self.full_driver(config)
        publisher.cycle.side_effect = ProviderDenied('invalid configuration')
        self.run_for(publisher, config, 10)
        self.assertEqual(publisher.cycle.call_count, 2)


class HostMemoryPollTests(SimpleTestCase):
    def test_host_routes_node_calls_through_the_publisher_shared_reader(self):
        import os
        import time
        from unittest.mock import patch
        from uuid import uuid4
        from django.utils import timezone
        from publication.node_poll import NodePollCache
        from workspaces.node_authority import NodeAuthorityBinding, NodeAuthorityDocument
        binding = NodeAuthorityBinding(str(uuid4()), str(uuid4()), str(uuid4()))
        at = int(timezone.now().timestamp() * 1000)
        document = NodeAuthorityDocument(binding, 1, 0, at, at + 30_000, (), ())
        cache = NodePollCache(binding.node)
        cache.store(document, None)
        cache.verified(time.monotonic() + 1)
        publisher = SimpleNamespace(node_poll_cache=cache)
        config = {'private_key': '/unused/key',
                  'node_network': {'binding': {'node': binding.node, 'tenant': binding.tenant,
                       'tenant_epoch': binding.tenant_epoch}, 'socket': '/unused/node.sock'}}
        with patch.dict(os.environ), patch('resource.setrlimit'), patch('django.setup'), \
                patch('pathlib.Path.read_bytes', return_value=b'test-key'), \
                patch('publication.content_publisher.ContentPublisher', return_value=publisher), \
                patch('workspaces.service_rpc.serve') as serve, patch('threading.Thread'), \
                patch('scripts.content_publisher.publication_loop'):
            run(config)
        core = serve.call_args.args[1]
        # SimpleTestCase forbids database access. The live core must use the
        # same checked bytes that the publisher put in the shared reader.
        self.assertEqual(core.handle({'action': 'node.current'}, 0), document.encode().decode())
