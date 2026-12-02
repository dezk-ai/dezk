"""Authenticated wake signals schedule checked fetches and carry no authority."""
import os
from pathlib import Path
import tempfile
import threading
from unittest import TestCase, mock

from .service_rpc import rpc, serve
from .firecracker import ProviderDenied
from .node_wake import NodeWakeEvent, NodeWakeSender, NodeWakeService, NodeWakeTarget


class WakeServiceTests(TestCase):
    def test_only_the_fixed_publisher_and_closed_request_can_schedule_work(self):
        target = mock.Mock(spec=NodeWakeTarget)
        service = NodeWakeService(target, publisher_uid=123)
        for uid, request in ((124, {'action': 'node.wake'}), (True, {'action': 'node.wake'}),
                             (123, {'action': 'node.wake', 'tenant': 'foreign'}),
                             (123, {'action': 'node.wake', 'document': 'untrusted'}),
                             (123, {'action': 'node.current'}), (123, None)):
            with self.subTest(uid=uid, request=request), self.assertRaises(ProviderDenied):
                service.handle(request, uid)
        target.request.assert_not_called()
        self.assertIs(service.handle({'action': 'node.wake'}, 123), True)
        target.request.assert_called_once_with()


class WakeSenderTests(TestCase):

    def test_a_failed_signal_does_not_prevent_a_later_request(self):
        failed, recovered = threading.Event(), threading.Event()
        def send(*args, **kwargs):
            if not failed.is_set():
                failed.set()
                raise ProviderDenied('Unavailable fixture channel.')
            recovered.set()
            return True
        with mock.patch('workspaces.node_wake.rpc', side_effect=send):
            sender = NodeWakeSender({'socket': '/test/wake.sock', 'server_uid': 123})
            try:
                sender.request()
                self.assertTrue(failed.wait(1))
                sender.request()
                self.assertTrue(recovered.wait(1))
            finally:
                sender.close()

    def test_missing_or_conflicting_trusted_configuration_is_refused(self):
        for config in ({}, {'socket': '/test'}, {'socket': '/test', 'server_uid': True},
                       {'socket': '/test', 'server_uid': 123, 'tenant': 'foreign'}):
            with self.subTest(config=config), self.assertRaises(ProviderDenied):
                NodeWakeSender(config)
