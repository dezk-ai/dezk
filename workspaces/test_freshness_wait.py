"""A freshness lapse is a retryable denial, and the worker waits it out (issues 10 and 11)."""
import socket
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock

from scripts import published_model_worker
from scripts.published_model_worker import measured_host_call
from .service_rpc import Handler, Server, rpc
from .firecracker import FreshnessUnavailable, ProviderDenied
from .browser_network import guardian_denial


class _Core:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)

    def handle(self, request, uid):
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def serve_once(core):
    directory = TemporaryDirectory()
    path = Path(directory.name) / 'service.sock'
    server = Server(str(path), Handler)
    server.core = core
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .05}, daemon=True)
    thread.start()
    return directory, path, server


class RetryableDenialTests(TestCase):
    def run_service(self, outcomes):
        directory, path, server = serve_once(_Core(outcomes))
        self.addCleanup(directory.cleanup)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return path


    def test_guardian_marks_only_freshness_denials_for_retry(self):
        self.assertEqual(
            guardian_denial(FreshnessUnavailable('Current consumer freshness is unavailable.')),
            {'ok': False, 'retry': True},
        )
        self.assertEqual(guardian_denial(ProviderDenied('Foreign authority publication.')),
                         {'ok': False})


class WorkerWaitTests(TestCase):
    def call(self, answers, clock):
        def remote(*args, **kwargs):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        calls = []
        with mock.patch('scripts.published_model_worker.rpc', side_effect=remote), \
             mock.patch('scripts.published_model_worker.time.sleep', side_effect=lambda s: clock.__setitem__(0, clock[0] + s)), \
             mock.patch('scripts.published_model_worker.time.monotonic', side_effect=lambda: clock[0]):
            result = measured_host_call({'socket': '/unused', 'uid': 1}, {'action': 'check'},
                                        role='broker', calls=calls, calls_lock=threading.Lock())
        return result, calls

    def test_the_worker_waits_out_a_lapse_and_gives_up_at_its_bound(self):
        lapse = ProviderDenied('Host service denied the operation.')
        lapse.retryable = True
        clock = [0.0]
        result, calls = self.call([lapse, lapse, {'ok': 1}], clock)
        self.assertEqual(result, {'ok': 1})
        self.assertEqual([row['status'] for row in calls], ['failed', 'failed', 'completed'])
        # Past the bound the lapse is the answer.
        clock = [0.0]
        with self.assertRaises(ProviderDenied):
            self.call([lapse] * 200, clock)
        self.assertLessEqual(clock[0], published_model_worker.FRESHNESS_WAIT_SECONDS + published_model_worker.FRESHNESS_RETRY_SECONDS)
        self.assertGreaterEqual(clock[0], published_model_worker.FRESHNESS_WAIT_SECONDS - published_model_worker.FRESHNESS_RETRY_SECONDS)
        # A final denial is never retried.
        answers = [ProviderDenied('Host service denied the operation.')] * 3
        with self.assertRaises(ProviderDenied):
            self.call(answers, [0.0])
        self.assertEqual(len(answers), 2)
