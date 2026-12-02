"""JailerBackend forgets a jailer once fencing reaps it."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from .firecracker import JailerBackend


class JailerProcessMapTests(TestCase):
    def backend(self, root):
        backend = JailerBackend.__new__(JailerBackend)
        backend.processes = {}
        backend.jail_id = lambda state: state['id']
        backend.cgroup = lambda state: Path(root) / 'absent-cgroup'
        backend.jail = lambda state: Path(root) / 'jail'
        return backend

    def test_fence_forgets_a_reaped_jailer(self):
        with TemporaryDirectory() as root:
            backend = self.backend(root)
            process = mock.Mock()
            process.poll.return_value = 0
            backend.processes['one'] = process
            backend.fence({'id': 'one'})
            self.assertEqual(backend.processes, {})
            process.wait.assert_called_once_with(timeout=5)

    def test_a_failed_reap_keeps_the_jailer_for_the_next_fence(self):
        with TemporaryDirectory() as root:
            backend = self.backend(root)
            process = mock.Mock()
            process.poll.return_value = None
            process.wait.side_effect = TimeoutError()
            backend.processes['one'] = process
            with self.assertRaises(TimeoutError):
                backend.fence({'id': 'one'})
            self.assertIn('one', backend.processes)
