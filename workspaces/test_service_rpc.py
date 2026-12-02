import json
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import threading
import time
from unittest import TestCase

from .service_rpc import RPC_MAX_RESPONSE_LIMIT, RPC_RESPONSE_LIMIT, RPC_NODE_AUTHORITY_RESPONSE_LIMIT, rpc
from .firecracker import ProviderDenied
from .model_protocol import MAX_FRAME_BYTES


class HostRpcResponseLimitTests(TestCase):
    def exchange(self, raw, *, response_limit=None, deadline=None, chunk_size=997):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'service.sock'
            errors = []
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(str(path))
                server.listen(1)

                def respond():
                    try:
                        connection, _ = server.accept()
                        with connection:
                            with connection.makefile('rb') as request:
                                request.readline(65537)
                            for start in range(0, len(raw), chunk_size):
                                connection.sendall(raw[start:start + chunk_size])
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    except BaseException as exc:
                        errors.append(exc)

                worker = threading.Thread(target=respond)
                worker.start()
                try:
                    options = {}
                    if response_limit is not None:
                        options['response_limit'] = response_limit
                    return rpc(path, {'action': 'test'}, deadline=deadline, **options)
                finally:
                    worker.join(timeout=2)
                    self.assertFalse(worker.is_alive())
                    self.assertEqual(errors, [])

    @staticmethod
    def reply(content):
        return json.dumps({'ok': True, 'result': content},
                          sort_keys=True, separators=(',', ':')).encode() + b'\n'


    def test_authority_response_profile_remains_bounded_and_explicit(self):
        # Note: a tool kind names a further profile and its bound (``rpc_profiles``); two kinds that name
        # one profile refuse it.
        from types import SimpleNamespace
        from unittest.mock import patch
        from .service_rpc import response_maximum
        entries = [{'rpc_profiles': {'example-transfer': 10}}]
        with patch('workspaces.extensions.registry', lambda kind: SimpleNamespace(entries=lambda: entries)):
            self.assertEqual(response_maximum('example-transfer'), 10)
            for profile, limit in (('unknown', 1), (True, 1), ([], 1),
                                   ('node-authority', RPC_NODE_AUTHORITY_RESPONSE_LIMIT + 1), ('example-transfer', 11)):
                with self.subTest(profile=profile), self.assertRaises(ProviderDenied):
                    rpc('/unused', {'action': 'test'}, response_profile=profile, response_limit=limit)
            entries.append({'rpc_profiles': {'example-transfer': 10}})
            with self.assertRaises(ProviderDenied):
                response_maximum('example-transfer')
