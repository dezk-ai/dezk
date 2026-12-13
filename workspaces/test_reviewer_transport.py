from copy import deepcopy
import os
from pathlib import Path
import socket
import struct
import tempfile
import threading
import time
from unittest import TestCase
from uuid import uuid4

from .alignment import ActionReviewer, RequiredCheckDenied, _result, _reviewed
from .reviewer_transport import (
    REQUEST_LIMIT, RESPONSE_LIMIT, ReviewerConnectionHandler, UnixActionChecker,
    _digest, _receive, _send,
)


class ReviewerTransportTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = str(Path(self.directory.name) / 'review.sock')
        self.binding = {
            'owner': {key: str(uuid4()) for key in ('tenant', 'subject', 'workspace')},
            'generation': 3, 'run': str(uuid4()), 'policy_input_digest': 'a' * 64,
        }
        self.statement = {'published': True, 'version': 2, 'guidance': 'Avoid risky actions.'}
        self.calls, self.errors = [], []

    def evaluate(self, statement, *, subject, content, operation, mode):
        self.calls.append(deepcopy(content))
        return _result(statement['version'], _reviewed(subject, content, operation),
                       decision='pass', mode=mode, reason='Synthetic transport fixture only.')

    def serve(self, callback=None, **options):
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(self.path)
        listener.listen(1)
        listener.settimeout(1)
        handler = ReviewerConnectionHandler(
            client_uid=options.pop('client_uid', os.geteuid()),
            binding=options.pop('binding', self.binding), statement=self.statement,
            evaluator=options.pop('evaluator', self.evaluate), **options)

        def run():
            try:
                connection, _ = listener.accept()
                with connection:
                    (callback or handler.handle)(connection)
            except Exception as exc:
                self.errors.append(exc)
            finally:
                listener.close()
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.addCleanup(lambda: thread.join(2))
        return thread

    def reviewer(self, **options):
        return ActionReviewer(self.statement, mode='required', checker=UnixActionChecker(
            self.path, service_uid=options.pop('service_uid', os.geteuid()),
            binding=options.pop('binding', self.binding), timeout=options.pop('timeout', .5)))

    def review(self, reviewer=None, **changes):
        values = dict(subject=self.binding['owner']['subject'], action_class='computer-use',
                      operation='browser.navigate', arguments={'url': 'https://portal.example/'},
                      destination='https://portal.example/', authority=deepcopy(self.binding))
        values.update(changes)
        return (reviewer or self.reviewer()).review(**values)

    def test_authenticated_round_trip_keeps_exact_proposal(self):
        thread = self.serve()
        proposal, result = self.review()
        thread.join(1)
        self.assertEqual(self.calls, [proposal])
        self.assertEqual(result['decision'], 'pass')
        self.assertEqual(self.errors, [])

    def test_missing_service_blocks_effect(self):
        with self.assertRaises(RequiredCheckDenied):
            self.review()
        self.assertEqual(self.calls, [])

    def test_wrong_service_peer_blocks_before_input_sent(self):
        thread = self.serve()
        with self.assertRaises(RequiredCheckDenied):
            self.review(self.reviewer(service_uid=os.geteuid() + 1))
        thread.join(1)
        self.assertEqual(self.calls, [])

    def test_wrong_client_peer_blocks_evaluation(self):
        thread = self.serve(client_uid=os.geteuid() + 1)
        with self.assertRaises(RequiredCheckDenied):
            self.review()
        thread.join(1)
        self.assertEqual(self.calls, [])

    def test_a_closed_set_of_client_peers_admits_each_member_only(self):
        thread = self.serve(client_uid=frozenset({os.geteuid() + 1, os.geteuid()}))
        self.review()
        thread.join(1)
        self.assertEqual(len(self.calls), 1)
        os.unlink(self.path)
        thread = self.serve(client_uid=frozenset({os.geteuid() + 1, os.geteuid() + 2}))
        with self.assertRaises(RequiredCheckDenied):
            self.review()
        thread.join(1)
        self.assertEqual(len(self.calls), 1)
        for uids in (frozenset(), frozenset({-1}), frozenset({'0'})):
            with self.subTest(uids=uids), self.assertRaises(ValueError):
                ReviewerConnectionHandler(client_uid=uids, binding=self.binding,
                                          statement=self.statement, evaluator=self.evaluate)

    def test_cross_owner_generation_run_and_policy_bindings_block(self):
        for key in ('owner', 'generation', 'run', 'policy_input_digest'):
            with self.subTest(key=key):
                binding = deepcopy(self.binding)
                if key == 'owner':
                    binding[key]['tenant'] = str(uuid4())
                elif key == 'generation':
                    binding[key] += 1
                elif key == 'run':
                    binding[key] = str(uuid4())
                else:
                    binding[key] = 'b' * 64
                thread = self.serve(binding=binding)
                with self.assertRaises(RequiredCheckDenied):
                    self.review()
                thread.join(1)
                os.unlink(self.path)
        self.assertEqual(self.calls, [])

    def test_changed_statement_and_proposal_authority_block(self):
        thread = self.serve()
        reviewer = self.reviewer()
        reviewer.statement['guidance'] = 'Changed at same version.'
        with self.assertRaises(RequiredCheckDenied):
            self.review(reviewer)
        thread.join(1)
        wrong = deepcopy(self.binding)
        wrong['run'] = str(uuid4())
        with self.assertRaises(RequiredCheckDenied):
            self.review(authority=wrong)
        self.assertEqual(self.calls, [])

    def response(self, mutate):
        def reply(connection):
            deadline = time.monotonic() + 1
            request = _receive(connection, REQUEST_LIMIT, deadline)
            result = self.evaluate(request['statement'], subject=request['subject'],
                                   content=request['content'], operation=request['operation'],
                                   mode=request['mode'])
            response = {'schema': 1, 'request_digest': _digest(request), 'result': result}
            mutate(request, response)
            _send(connection, response, RESPONSE_LIMIT, deadline)
        return reply

    def test_substituted_response_bindings_cannot_pass(self):
        for field in ('nonce', 'content', 'statement', 'binding'):
            def mutate(request, response, *, _field=field):
                changed = deepcopy(request)
                if _field == 'nonce':
                    changed[_field] = str(uuid4())
                elif _field == 'content':
                    changed[_field]['destination'] = 'https://other.example/'
                elif _field == 'statement':
                    changed[_field]['version'] += 1
                else:
                    changed[_field]['policy_input_digest'] = 'b' * 64
                response['request_digest'] = _digest(changed)
            with self.subTest(field=field):
                thread = self.serve(self.response(mutate))
                with self.assertRaises(RequiredCheckDenied):
                    self.review()
                thread.join(1)
                os.unlink(self.path)

    def test_old_response_cannot_replay_for_identical_action(self):
        saved = []
        def save(request, response):
            saved.append(deepcopy(response))
        thread = self.serve(self.response(save))
        self.review()
        thread.join(1)
        os.unlink(self.path)
        def replay(connection):
            deadline = time.monotonic() + 1
            _receive(connection, REQUEST_LIMIT, deadline)
            _send(connection, saved[0], RESPONSE_LIMIT, deadline)
        self.serve(replay)
        with self.assertRaises(RequiredCheckDenied):
            self.review()

    def test_duplicate_unknown_and_oversized_response_fail_closed(self):
        for raw in (b'{"schema":1,"schema":1}', b'{"unknown":true}', None):
            def reply(connection, *, _raw=raw):
                deadline = time.monotonic() + 1
                _receive(connection, REQUEST_LIMIT, deadline)
                connection.sendall(struct.pack('!I', RESPONSE_LIMIT + 1) if _raw is None
                                   else struct.pack('!I', len(_raw)) + _raw)
            with self.subTest(raw=raw):
                thread = self.serve(reply)
                with self.assertRaises(RequiredCheckDenied):
                    self.review()
                thread.join(1)
                os.unlink(self.path)

    def test_malformed_and_oversized_requests_never_reach_evaluator(self):
        for raw in (b'{"schema":1,"schema":1}', b'{"unknown":true}', None):
            with self.subTest(raw=raw):
                thread = self.serve()
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                    connection.connect(self.path)
                    connection.sendall(struct.pack('!I', REQUEST_LIMIT + 1) if raw is None
                                       else struct.pack('!I', len(raw)) + raw)
                    connection.settimeout(.5)
                    self.assertEqual(connection.recv(1), b'')
                thread.join(1)
                os.unlink(self.path)
        self.assertEqual(self.calls, [])

    def test_invalid_result_cannot_pass_even_with_correct_envelope(self):
        for field, value in (('mode', 'advisory'), ('decision', 'allow'),
                             ('statement_version', 3), ('request_digest', 'b' * 64)):
            def mutate(request, response, *, _field=field, _value=value):
                response['result'][_field] = _value
            with self.subTest(field=field):
                thread = self.serve(self.response(mutate))
                with self.assertRaises(RequiredCheckDenied):
                    self.review()
                thread.join(1)
                os.unlink(self.path)

    def test_drip_feed_uses_one_absolute_deadline(self):
        def drip(connection):
            _receive(connection, REQUEST_LIMIT, time.monotonic() + 1)
            for byte in struct.pack('!I', 100) + b' ' * 100:
                connection.sendall(bytes([byte]))
                time.sleep(.025)
        self.serve(drip)
        start = time.monotonic()
        with self.assertRaises(RequiredCheckDenied):
            self.review(self.reviewer(timeout=.09))
        self.assertLess(time.monotonic() - start, .3)

    def test_late_evaluator_cannot_return_timely_pass(self):
        def late(*args, **kwargs):
            time.sleep(.08)
            return self.evaluate(*args, **kwargs)
        thread = self.serve(evaluator=late, timeout=.04)
        with self.assertRaises(RequiredCheckDenied):
            self.review()
        thread.join(1)
        self.assertTrue(any(isinstance(error, TimeoutError) for error in self.errors))

    def test_host_configuration_is_required_and_bounded(self):
        for timeout in (True, 0, -1, 11, float('inf'), float('nan')):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                UnixActionChecker(self.path, service_uid=os.geteuid(), binding=self.binding,
                                  timeout=timeout)
        with self.assertRaises(ValueError):
            UnixActionChecker('@abstract', service_uid=os.geteuid(), binding=self.binding)
