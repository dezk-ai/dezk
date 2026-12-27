"""Unit tests for machine-local advisory file locking in guest/hermes/file_lock.py."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

from guest.hermes import tool_runner
from guest.hermes.file_lock import (
    FileLockError,
    FileLockTimeout,
    extract_mutation_paths,
    file_mutation_lock,
    path_lock_key,
)


def _fake_hermes_modules(events, *, on_handle=None):
    """Build minimal stub modules imported lazily by `HermesTools.call()`."""
    agent_pkg = types.ModuleType('agent')
    tool_executor = types.ModuleType('agent.tool_executor')
    tool_executor._ensure_file_checkpoint = lambda view, name, args, task_id: events.append(('checkpoint', name))
    turn_explainers = types.ModuleType('agent.turn_explainers')
    turn_explainers.file_mutation_result_landed = lambda name, result: '"success":true' in result
    turn_explainers._extract_landed_file_mutation_paths = lambda name, args, result: [args.get('path', '')]

    tools_pkg = types.ModuleType('tools')
    lifecycle = types.ModuleType('tools.terminal_tool_lifecycle')
    lifecycle.get_active_env = lambda task_id: None
    storage = types.ModuleType('tools.tool_result_storage')
    storage.maybe_persist_tool_result = lambda *, content, **kwargs: content

    modules = {
        'agent': agent_pkg,
        'agent.tool_executor': tool_executor,
        'agent.turn_explainers': turn_explainers,
        'tools': tools_pkg,
        'tools.terminal_tool_lifecycle': lifecycle,
        'tools.tool_result_storage': storage,
    }
    return modules


class FileLockTest(unittest.TestCase):
    def test_single_path_mutual_exclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_dir = Path(tmp) / 'locks'
            target = str(Path(tmp) / 'shared.txt')
            order = []
            first_entered = threading.Event()
            release_first = threading.Event()
            second_entered = threading.Event()

            def worker_one():
                with file_mutation_lock([target], lock_dir=lock_dir, timeout=2.0):
                    order.append('one_start')
                    first_entered.set()
                    release_first.wait(timeout=2.0)
                    order.append('one_end')

            def worker_two():
                first_entered.wait(timeout=2.0)
                with file_mutation_lock([target], lock_dir=lock_dir, timeout=2.0):
                    second_entered.set()
                    order.append('two_start')

            t1 = threading.Thread(target=worker_one)
            t2 = threading.Thread(target=worker_two)
            t1.start()
            t2.start()
            first_entered.wait(timeout=2.0)
            time.sleep(0.08)
            self.assertFalse(second_entered.is_set())
            release_first.set()
            t1.join(timeout=2.0)
            t2.join(timeout=2.0)
            self.assertEqual(order, ['one_start', 'one_end', 'two_start'])

    def test_multi_path_deadlock_freedom(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_dir = Path(tmp) / 'locks'
            p1 = str(Path(tmp) / 'a.py')
            p2 = str(Path(tmp) / 'b.py')
            errors = []

            def run(paths):
                try:
                    for _ in range(15):
                        with file_mutation_lock(paths, lock_dir=lock_dir, timeout=2.0):
                            time.sleep(0.002)
                except BaseException as exc:
                    errors.append(exc)

            t1 = threading.Thread(target=run, args=([p1, p2],))
            t2 = threading.Thread(target=run, args=([p2, p1],))
            t1.start()
            t2.start()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)
            self.assertFalse(t1.is_alive())
            self.assertFalse(t2.is_alive())
            self.assertEqual(errors, [])

    def test_timeout_releases_partial_locks(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock_dir = Path(tmp) / 'locks'
            p1 = str(Path(tmp) / 'a.py')
            p2 = str(Path(tmp) / 'b.py')
            # Ensure p1 sorts before p2 by key so partial acquisition holds p1 when p2 blocks.
            if path_lock_key(p1) > path_lock_key(p2):
                p1, p2 = p2, p1

            held = threading.Event()
            release = threading.Event()

            def holder():
                with file_mutation_lock([p2], lock_dir=lock_dir, timeout=1.0):
                    held.set()
                    release.wait(timeout=2.0)

            t = threading.Thread(target=holder)
            t.start()
            self.assertTrue(held.wait(timeout=2.0))
            try:
                with self.assertRaises(FileLockTimeout):
                    with file_mutation_lock([p1, p2], lock_dir=lock_dir, timeout=0.06, poll_interval=0.01):
                        self.fail('Should have timed out waiting for p2')
                # p1 must have been released after the failed multi-path acquire.
                with file_mutation_lock([p1], lock_dir=lock_dir, timeout=0.2):
                    pass
            finally:
                release.set()
                t.join(timeout=2.0)

    def test_symlinked_lock_dir_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            real_dir = Path(tmp) / 'real'
            real_dir.mkdir()
            link_dir = Path(tmp) / 'link'
            os.symlink(real_dir, link_dir)
            with self.assertRaises(FileLockError):
                with file_mutation_lock([str(Path(tmp) / 'file.txt')], lock_dir=link_dir):
                    pass

    def test_extract_mutation_paths(self):
        self.assertEqual(
            extract_mutation_paths('write_file', {'path': 'src/app.py', 'content': 'print(1)'}),
            ('src/app.py',),
        )
        self.assertEqual(
            extract_mutation_paths('write_file', {'file_path': '/run/workspace/home/a.txt'}),
            ('/run/workspace/home/a.txt',),
        )
        patch_text = (
            '*** Begin Patch\n'
            '*** Update File: app.py\n'
            '@@\n'
            '*** Move to: app_new.py\n'
            '*** Add File: helper.py\n'
            '*** Delete File: old.py\n'
            '*** End Patch\n'
        )
        self.assertEqual(
            extract_mutation_paths('patch', {'patch': patch_text}),
            ('app.py', 'app_new.py', 'helper.py', 'old.py'),
        )
        unified = (
            '--- a/foo.py\n'
            '+++ b/foo.py\n'
            '--- /dev/null\n'
            '+++ b/bar.py\n'
        )
        self.assertEqual(
            extract_mutation_paths('patch', {'diff': unified}),
            ('foo.py', 'bar.py'),
        )
        self.assertEqual(extract_mutation_paths('patch', {'path': 'x.py', 'diff': '--- a/x.py\n+++ b/x.py'}), ('x.py',))

    def test_hermes_tools_call_holds_lock_across_checkpoint_and_mutation(self):
        events = []
        recorded_writes = []

        @contextmanager
        def tracking_lock(paths):
            events.append(('lock_enter', tuple(paths)))
            try:
                yield
            finally:
                events.append(('lock_exit', tuple(paths)))

        fake_instance = object.__new__(tool_runner.HermesTools)
        fake_instance.own_note = True
        fake_instance.enabled = ['write_file']
        fake_instance.agent_view = object()
        fake_instance.checkpoints = types.SimpleNamespace(record_agent_write=recorded_writes.append)
        fake_instance.scope = types.SimpleNamespace(key='scope-1', task=lambda cid: f'scoped-{cid}')
        fake_instance.budget = types.SimpleNamespace(resolve_threshold=lambda name: float('inf'))
        fake_instance.model_tools = types.SimpleNamespace(
            handle_function_call=lambda *args, **kwargs: (
                events.append(('mutate', args[0])) or '{"success":true}'
            )
        )
        fake_instance.registry = types.SimpleNamespace(dispatch=lambda *args, **kwargs: '{"success":true}')
        fake_instance.stores = {}

        with mock.patch.dict(sys.modules, _fake_hermes_modules(events)), \
                mock.patch.object(tool_runner, 'file_mutation_lock', side_effect=tracking_lock):
            out = fake_instance.call('write_file', {'path': '/tmp/demo.py', 'content': 'ok'},
                                     task_id='t1', call_id='c1')

        self.assertEqual(json.loads(out), {'success': True})
        self.assertEqual(recorded_writes, ['/tmp/demo.py'])
        self.assertEqual(
            events,
            [
                ('lock_enter', ('/tmp/demo.py',)),
                ('checkpoint', 'write_file'),
                ('mutate', 'write_file'),
                ('lock_exit', ('/tmp/demo.py',)),
            ],
        )

    def test_hermes_tools_call_returns_json_error_on_lock_timeout(self):
        events = []

        @contextmanager
        def failing_lock(paths):
            raise FileLockTimeout('busy')
            yield  # pragma: no cover

        fake_instance = object.__new__(tool_runner.HermesTools)
        fake_instance.own_note = True
        fake_instance.enabled = ['patch']
        fake_instance.agent_view = object()
        fake_instance.checkpoints = types.SimpleNamespace(record_agent_write=lambda p: None)
        fake_instance.scope = types.SimpleNamespace(key='scope-1', task=lambda cid: f'scoped-{cid}')
        fake_instance.budget = types.SimpleNamespace(resolve_threshold=lambda name: float('inf'))
        fake_instance.model_tools = types.SimpleNamespace(
            handle_function_call=lambda *args, **kwargs: self.fail('mutate should not run on timeout')
        )
        fake_instance.registry = types.SimpleNamespace(dispatch=lambda *args, **kwargs: '')
        fake_instance.stores = {}

        with mock.patch.dict(sys.modules, _fake_hermes_modules(events)), \
                mock.patch.object(tool_runner, 'file_mutation_lock', side_effect=failing_lock):
            out = fake_instance.call('patch', {'path': '/tmp/demo.py', 'patch': ''},
                                     task_id='t1', call_id='c2')

        parsed = json.loads(out)
        self.assertFalse(parsed['success'])
        self.assertIn('locked', parsed['error'])


if __name__ == '__main__':
    unittest.main()
