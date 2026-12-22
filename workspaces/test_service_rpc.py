import json
import os
from pathlib import Path
import socket
import stat
from tempfile import TemporaryDirectory
import threading
import time
from unittest import TestCase
from unittest.mock import patch

from .service_rpc import PooledServer, RPC_NODE_AUTHORITY_RESPONSE_LIMIT, Server, rpc, serve
from .firecracker import ProviderDenied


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


    @staticmethod
    def _echo_core():
        class EchoCore:
            def handle(self, request, uid):
                return request
        return EchoCore()

    def _assert_atomic_publish(self, *, threads, group):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'service.sock'
            bound = []
            replace_calls = []
            orig_server_bind = Server.server_bind
            orig_pooled_bind = PooledServer.server_bind
            orig_server_activate = Server.server_activate
            orig_pooled_activate = PooledServer.server_activate
            orig_chmod = Path.chmod
            orig_replace = os.replace

            def spy_bind(orig):
                def wrapped(srv):
                    self.assertFalse(os.path.lexists(path))
                    orig(srv)
                    self.assertFalse(os.path.lexists(path))
                    bound.append(srv)
                return wrapped

            def spy_activate(orig):
                def wrapped(srv):
                    self.assertFalse(os.path.lexists(path))
                    orig(srv)
                    self.assertFalse(os.path.lexists(path))
                return wrapped

            def spy_chmod(self_path, mode, *args, **kwargs):
                if self_path.parent == path.parent:
                    self.assertFalse(os.path.lexists(path))
                return orig_chmod(self_path, mode, *args, **kwargs)

            def spy_replace(src, dst):
                src_path, dst_path = Path(src), Path(dst)
                if dst_path == path:
                    self.assertFalse(os.path.lexists(path))
                    self.assertEqual(src_path.parent, path.parent)
                    self.assertTrue(src_path.name.startswith('.'))
                    st = src_path.stat()
                    expected_mode = 0o660 if group is not None else 0o600
                    self.assertEqual(stat.S_IMODE(st.st_mode), expected_mode)
                    if group is not None:
                        self.assertEqual(st.st_gid, group)
                    self.assertEqual(bound[-1].socket.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN), 1)
                    replace_calls.append((src_path, dst_path))
                return orig_replace(src, dst)

            with (
                patch.object(Server, 'server_bind', spy_bind(orig_server_bind)),
                patch.object(PooledServer, 'server_bind', spy_bind(orig_pooled_bind)),
                patch.object(Server, 'server_activate', spy_activate(orig_server_activate)),
                patch.object(PooledServer, 'server_activate', spy_activate(orig_pooled_activate)),
                patch.object(Path, 'chmod', spy_chmod),
                patch('os.replace', side_effect=spy_replace),
            ):
                server = serve(path, self._echo_core(), group=group, threads=threads)

            worker = None
            try:
                self.assertEqual(len(replace_calls), 1)
                self.assertTrue(path.exists())
                self.assertEqual(server.server_address, str(path))
                self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(str(path))
                    client.sendall(b'{"action":"ping"}\n')
                    worker = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
                    worker.start()
                    self.assertEqual(json.loads(client.makefile('rb').readline()), {'ok': True, 'result': {'action': 'ping'}})
                self.assertEqual(rpc(path, {'action': 'ping'}), {'action': 'ping'})
            finally:
                if worker is not None:
                    server.shutdown()
                    worker.join(timeout=2)
                    self.assertFalse(worker.is_alive())
                server.server_close()

    def _assert_stage_failure_cleans_up(self, stage, *, threads, orig_chmod, orig_server_close, orig_pooled_close):
        with self.subTest(stage=stage, threads=threads), TemporaryDirectory() as directory:
            path = Path(directory) / 'service.sock'
            closed = []

            def spy_close(orig):
                def wrapped(srv):
                    closed.append(srv)
                    return orig(srv)
                return wrapped

            def fail_chmod(self_path, mode, *args, **kwargs):
                if self_path.parent == path.parent:
                    raise RuntimeError('chmod failed')
                return orig_chmod(self_path, mode, *args, **kwargs)

            def fail_activate(_srv):
                raise RuntimeError('activate failed')

            def fail_replace(_src, _dst):
                raise RuntimeError('replace failed')

            target_patch = (
                patch.object(Path, 'chmod', fail_chmod) if stage == 'chmod'
                else patch.object(PooledServer if threads else Server, 'server_activate', fail_activate)
                if stage == 'activate'
                else patch('os.replace', side_effect=fail_replace)
            )
            with (
                patch.object(Server, 'server_close', spy_close(orig_server_close)),
                patch.object(PooledServer, 'server_close', spy_close(orig_pooled_close)),
                target_patch,
            ):
                with self.assertRaisesRegex(RuntimeError, 'failed'):
                    serve(path, self._echo_core(), threads=threads)

            self.assertEqual(len(closed), 1)
            self.assertFalse(os.path.lexists(path))
            self.assertEqual(list(path.parent.iterdir()), [])

    def _assert_publish_failure_cleans_up(self, *, threads):
        orig_chmod = Path.chmod
        orig_server_close = Server.server_close
        orig_pooled_close = PooledServer.server_close
        for stage in ('chmod', 'activate', 'replace'):
            self._assert_stage_failure_cleans_up(
                stage, threads=threads, orig_chmod=orig_chmod,
                orig_server_close=orig_server_close, orig_pooled_close=orig_pooled_close)

        with self.subTest(stage='bind', threads=threads), TemporaryDirectory() as directory:
            path = Path(directory) / 'service.sock'
            preexisting = path.parent / '.existing'
            preexisting.write_text('keep')
            with patch('secrets.token_hex', return_value='existing'):
                with self.assertRaises(OSError):
                    serve(path, self._echo_core(), threads=threads)
            self.assertTrue(preexisting.exists())
            self.assertFalse(os.path.lexists(path))

    def _assert_concurrent_poller(self, *, threads):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'service.sock'
            errors = []
            connected = threading.Event()
            stop = threading.Event()
            orig_bind = (PooledServer if threads else Server).server_bind

            def slow_bind(srv):
                orig_bind(srv)
                time.sleep(0.01)

            def poll():
                try:
                    while not stop.is_set() and not path.exists():
                        time.sleep(0.0005)
                    if stop.is_set():
                        return
                    with socket.socket(socket.AF_UNIX) as client:
                        client.connect(str(path))
                    connected.set()
                except BaseException as exc:
                    errors.append(exc)

            poller = threading.Thread(target=poll, daemon=True)
            poller.start()
            server = None
            try:
                with patch.object(PooledServer if threads else Server, 'server_bind', slow_bind):
                    server = serve(path, self._echo_core(), group=os.getegid(), threads=threads)
                poller.join(timeout=2)
                self.assertFalse(poller.is_alive())
                self.assertEqual(errors, [])
                self.assertTrue(connected.is_set())
            finally:
                stop.set()
                if server is not None:
                    server.server_close()

    def test_authority_response_profile_remains_bounded_and_explicit(self):
        # Note: a tool kind names a further profile and its bound (``rpc_profiles``); two kinds that name
        # one profile refuse it.
        from types import SimpleNamespace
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

        for threads in (None, 2):
            for group in (None, os.getegid()):
                with self.subTest(threads=threads, group=group):
                    self._assert_atomic_publish(threads=threads, group=group)
            self._assert_publish_failure_cleans_up(threads=threads)
            with self.subTest(poller_threads=threads):
                self._assert_concurrent_poller(threads=threads)

        with TemporaryDirectory() as directory:
            root = Path(directory)
            regular = root / 'regular.sock'
            regular.write_text('not a socket')
            with self.assertRaises(ProviderDenied):
                serve(regular, self._echo_core())
            self.assertEqual(list(root.iterdir()), [regular])

            dangling = root / 'dangling.sock'
            dangling.symlink_to(root / 'missing.sock')
            with self.assertRaises(ProviderDenied):
                serve(dangling, self._echo_core())
            self.assertEqual(sorted(root.iterdir()), sorted([regular, dangling]))

            with self.assertRaisesRegex(OSError, 'path too long'):
                serve(root / ('x' * 200), self._echo_core(), threads=2)
            self.assertEqual(sorted(root.iterdir()), sorted([regular, dangling]))

            stale = root / 'stale.sock'
            with socket.socket(socket.AF_UNIX) as old_sock:
                old_sock.bind(str(stale))
                old_ino = stale.lstat().st_ino
            orig_replace = os.replace
            seen_before_replace = []

            def spy_stale_replace(src, dst):
                if Path(dst) == stale:
                    seen_before_replace.append(stale.lstat().st_ino)
                return orig_replace(src, dst)

            with patch('os.replace', side_effect=spy_stale_replace):
                replaced = serve(stale, self._echo_core())
            try:
                self.assertEqual(seen_before_replace, [old_ino])
                self.assertNotEqual(stale.lstat().st_ino, old_ino)
            finally:
                replaced.server_close()

        from .service_rpc import REQUEST_LINE_LIMIT, RefusalLog, _SharedMuxServer, endpoint_ready, socket_file, split_endpoint
        with TemporaryDirectory() as directory:
            root = Path(directory)
            self.assertEqual(split_endpoint(str(root / 'plain.sock')), (str(root / 'plain.sock'), None))
            self.assertEqual(split_endpoint(f'{root / "mux.sock"}#alpha'), (str(root / 'mux.sock'), 'alpha'))
            self.assertEqual(socket_file(f'{root / "mux.sock"}#alpha'), root / 'mux.sock')
            for bad in ('#route', f'{root / "mux.sock"}#', f'{root / "mux.sock"}#BAD!', f'{root / "mux.sock"}#a#b'):
                with self.assertRaises(ProviderDenied):
                    split_endpoint(bad)

            class AlphaCore:
                def handle(self, request, uid):
                    if request.get('action') == 'deny':
                        raise ProviderDenied('Denied on alpha.')
                    return {'route': 'alpha', 'uid': uid, 'echo': request}

            class BetaCore:
                def peer_request_limit(self, uid):
                    return REQUEST_LINE_LIMIT + 4096 if uid == os.geteuid() else None

                def handle(self, request, uid):
                    if request.get('action') == 'deny':
                        raise ProviderDenied('Denied on beta.')
                    return {'route': 'beta', 'uid': uid, 'size': len(request.get('pad', ''))}

            mux_path = root / 'domain.sock'
            alpha_ep, beta_ep = f'{mux_path}#alpha', f'{mux_path}#beta'
            self.assertFalse(endpoint_ready(alpha_ep))
            srv_alpha = serve(alpha_ep, AlphaCore(), group=os.getegid())
            srv_beta = serve(beta_ep, BetaCore(), group=os.getegid(), threads=4)
            try:
                self.assertEqual([p.name for p in root.iterdir()], ['domain.sock'])
                self.assertTrue(endpoint_ready(alpha_ep))
                self.assertTrue(endpoint_ready(beta_ep))
                self.assertFalse(endpoint_ready(f'{mux_path}#gamma'))
                with self.assertRaises(ProviderDenied):
                    serve(f'{mux_path}#alpha', AlphaCore(), group=os.getegid())
                with self.assertRaises(ProviderDenied):
                    serve(f'{mux_path}#gamma', AlphaCore(), group=None)
                with self.assertRaises(ProviderDenied):
                    _SharedMuxServer(str(mux_path), group=os.getegid(), threads=None)
                with self.assertRaises(ProviderDenied):
                    rpc(f'{mux_path}#gamma', {'action': 'ping'})
                self.assertEqual(rpc(alpha_ep, {'action': 'ping'}),
                                 {'route': 'alpha', 'uid': os.geteuid(), 'echo': {'action': 'ping'}})
                large = 'x' * (REQUEST_LINE_LIMIT + 1024)
                self.assertEqual(rpc(beta_ep, {'action': 'ping', 'pad': large})['size'], len(large))
                with self.assertRaises(ProviderDenied):
                    rpc(alpha_ep, {'action': 'ping', 'pad': large})

                log_a, log_b = RefusalLog(root / 'a-refusals.log'), RefusalLog(root / 'b-refusals.log')
                srv_alpha.refusal_log, srv_beta.refusal_log = log_a, log_b
                try:
                    for ep in (alpha_ep, beta_ep):
                        with self.assertRaises(ProviderDenied):
                            rpc(ep, {'action': 'deny'})
                finally:
                    log_a.close()
                    log_b.close()
                self.assertIn('Denied on alpha.', (root / 'a-refusals.log').read_text())
                self.assertIn('Denied on beta.', (root / 'b-refusals.log').read_text())

                with self.subTest('refused_readiness_caller'):
                    with patch('workspaces.service_rpc.rpc',
                               side_effect=ProviderDenied('Host service denied the operation.')):
                        with self.assertRaises(ProviderDenied):
                            endpoint_ready(beta_ep)
                    with self.assertRaises(ProviderDenied):
                        srv_beta._shared.mux.probe_ready({'$route': 'beta', '$ready': True}, os.geteuid() + 1)

                with self.subTest('serial_route_and_maintain'):
                    from concurrent.futures import ThreadPoolExecutor
                    import threading as _threading

                    class SlowSerialCore:
                        def __init__(self):
                            self.threads = set()
                            self.active = 0
                            self.max_active = 0
                            self.maintains = 0
                            self.entered = _threading.Event()
                            self.release = _threading.Event()

                        def handle(self, request, uid):
                            self.threads.add(_threading.get_ident())
                            if request.get('action') == 'hold':
                                self.entered.set()
                                self.release.wait(2)
                                return {'held': True}
                            self.active += 1
                            self.max_active = max(self.max_active, self.active)
                            time.sleep(0.02)
                            self.active -= 1
                            return {'seq': request['seq']}

                        def maintain(self):
                            self.threads.add(_threading.get_ident())
                            self.maintains += 1
                            self.active += 1
                            self.max_active = max(self.max_active, self.active)
                            time.sleep(0.01)
                            self.active -= 1

                    serial_core = SlowSerialCore()
                    srv_serial = serve(f'{mux_path}#serial', serial_core, group=os.getegid(), threads=None)
                    try:
                        with ThreadPoolExecutor(max_workers=12) as pool:
                            hold_fut = pool.submit(rpc, f'{mux_path}#serial', {'action': 'hold'})
                            self.assertTrue(serial_core.entered.wait(1))
                            # While serial route is blocked, sibling route answers immediately.
                            self.assertEqual(rpc(beta_ep, {'action': 'ping'})['route'], 'beta')
                            serial_core.release.set()
                            self.assertEqual(hold_fut.result(), {'held': True})
                            futs = [pool.submit(rpc, f'{mux_path}#serial', {'seq': idx}) for idx in range(10)]
                            srv_serial._shared.mux.maintain()
                            results = [fut.result() for fut in futs]
                        self.assertEqual([r['seq'] for r in results], list(range(10)))
                        for _ in range(10):
                            if serial_core.maintains:
                                break
                            time.sleep(0.02)
                        self.assertEqual(serial_core.max_active, 1)
                        self.assertEqual(len(serial_core.threads), 1)
                        self.assertGreaterEqual(serial_core.maintains, 1)
                    finally:
                        serial_core.release.set()
                        srv_serial.server_close()

                with self.subTest('pooled_route_thread_cap'):
                    from concurrent.futures import ThreadPoolExecutor
                    import threading as _threading

                    class CapPooledCore:
                        def __init__(self):
                            self.lock = _threading.Lock()
                            self.active = 0
                            self.max_active = 0

                        def handle(self, request, uid):
                            with self.lock:
                                self.active += 1
                                self.max_active = max(self.max_active, self.active)
                            try:
                                time.sleep(0.03)
                                return {'ok': request['idx']}
                            finally:
                                with self.lock:
                                    self.active -= 1

                    cap_core = CapPooledCore()
                    srv_cap = serve(f'{mux_path}#capped', cap_core, group=os.getegid(), threads=2)
                    try:
                        with ThreadPoolExecutor(max_workers=6) as pool:
                            res = list(pool.map(lambda i: rpc(f'{mux_path}#capped', {'idx': i}), range(6)))
                        self.assertEqual([r['ok'] for r in res], list(range(6)))
                        self.assertLessEqual(cap_core.max_active, 2)
                    finally:
                        srv_cap.server_close()

                with self.subTest('pooled_route_stop_refuses_queued_and_nonblocking_sibling'):
                    import threading as _threading

                    class DrainCore:
                        def __init__(self):
                            self.started = _threading.Event()
                            self.release = _threading.Event()

                        def handle(self, request, uid):
                            if request.get('idx') == 1:
                                self.started.set()
                                self.release.wait(timeout=5)
                            return {'ok': request.get('idx')}

                    drain_core = DrainCore()
                    srv_drain = serve(f'{mux_path}#drain', drain_core, group=os.getegid(), threads=1)
                    other_mux = Path(directory) / 'other-mux.sock'
                    srv_other = None
                    try:
                        outcomes = {}

                        def call_idx(idx):
                            try:
                                outcomes[idx] = ('ok', rpc(f'{mux_path}#drain', {'idx': idx}, wait=3))
                            except Exception as exc:
                                outcomes[idx] = ('err', type(exc))

                        t1 = _threading.Thread(target=call_idx, args=(1,))
                        t1.start()
                        self.assertTrue(drain_core.started.wait(timeout=2))
                        t2 = _threading.Thread(target=call_idx, args=(2,))
                        t2.start()
                        time.sleep(0.05)

                        closer = _threading.Thread(target=srv_drain.server_close)
                        closer.start()
                        # Stopping #drain does not hold the global mux lock against unrelated serve().
                        srv_other = serve(f'{other_mux}#ping', DrainCore(), group=os.getegid())
                        self.assertEqual(rpc(f'{other_mux}#ping', {'idx': 9})['ok'], 9)
                        drain_core.release.set()
                        closer.join(timeout=5)
                        t1.join(timeout=2)
                        t2.join(timeout=2)
                        self.assertEqual(outcomes[1][0], 'ok')
                        self.assertEqual(outcomes[2], ('err', ProviderDenied))
                    finally:
                        drain_core.release.set()
                        srv_drain.server_close()
                        if srv_other is not None:
                            srv_other.server_close()

                with self.subTest('serial_route_queue_cap_and_decode_envelope'):
                    import socket as _socket
                    import threading as _threading

                    class QueueCapCore:
                        def __init__(self):
                            self.started = _threading.Event()
                            self.release = _threading.Event()

                        def handle(self, request, uid):
                            self.started.set()
                            self.release.wait(timeout=5)
                            return {'ok': True}

                    q_core = QueueCapCore()
                    with patch('workspaces.service_rpc.MAX_SERIAL_QUEUE', 1):
                        def safe_call(payload):
                            try:
                                return rpc(f'{mux_path}#qcap', payload, wait=3)
                            except ProviderDenied:
                                return None

                        srv_q = serve(f'{mux_path}#qcap', q_core, group=os.getegid())
                        try:
                            t_hold = _threading.Thread(target=safe_call, args=({'a': 1},))
                            t_hold.start()
                            self.assertTrue(q_core.started.wait(timeout=2))
                            t_wait = _threading.Thread(target=safe_call, args=({'a': 2},))
                            t_wait.start()
                            time.sleep(0.05)
                            with self.assertRaises(ProviderDenied):
                                rpc(f'{mux_path}#qcap', {'a': 3}, wait=2)
                            with _socket.socket(_socket.AF_UNIX) as bad_conn:
                                bad_conn.connect(str(mux_path))
                                bad_conn.sendall(b'{"a":1,"a":2}\n')
                                raw = bad_conn.makefile('rb').readline()
                            self.assertIn(b'"ok":false', raw)
                            q_core.release.set()
                            t_hold.join(timeout=2)
                            t_wait.join(timeout=2)
                        finally:
                            q_core.release.set()
                            srv_q.server_close()

                with self.subTest('mux_reader_admission_cap'):
                    import socket as _socket

                    cap_mux = Path(directory) / 'cap-mux.sock'
                    with patch('workspaces.service_rpc.MAX_MUX_READER_INFLIGHT', 2), \
                            patch('workspaces.service_rpc.MUX_READ_TIMEOUT', 0.2):
                        srv_cap_mux = serve(f'{cap_mux}#beta', BetaCore(), group=os.getegid())
                        held = []
                        try:
                            for _ in range(2):
                                conn = _socket.socket(_socket.AF_UNIX)
                                conn.connect(str(cap_mux))
                                held.append(conn)
                            time.sleep(0.05)
                            with self.assertRaises(ProviderDenied):
                                rpc(f'{cap_mux}#beta', {'action': 'ping'}, wait=2)
                            for conn in held:
                                conn.close()
                            held.clear()
                            time.sleep(0.25)
                            self.assertEqual(rpc(f'{cap_mux}#beta', {'action': 'ping'}, wait=2)['route'], 'beta')
                        finally:
                            for conn in held:
                                conn.close()
                            srv_cap_mux.server_close()

                # Closing one route keeps remaining routes live and keeps the shared socket bound.
                srv_alpha.server_close()
                self.assertIsNone(srv_alpha.refusal_log)
                self.assertTrue(mux_path.exists())
                with self.assertRaises(ProviderDenied):
                    rpc(alpha_ep, {'action': 'ping'})
                self.assertTrue(endpoint_ready(beta_ep))
                self.assertEqual(rpc(beta_ep, {'action': 'ping'})['route'], 'beta')
            finally:
                srv_alpha.server_close()
                srv_beta.server_close()
            self.assertFalse(mux_path.exists())
