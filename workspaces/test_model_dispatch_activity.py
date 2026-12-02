"""Dispatcher launch activity checks with explicit test doubles."""
from contextlib import contextmanager
from types import SimpleNamespace
from unittest import TestCase

from .firecracker import ProviderDenied
from testing.controller_admission_test_support import ControllerAdmissionPostgreSQLFixture
from .test_bot_dispatch import BotDispatchTests


class DispatcherActivityTests(ControllerAdmissionPostgreSQLFixture, TestCase):
    setUp = BotDispatchTests.setUp
    queue = BotDispatchTests.queue
    audit = BotDispatchTests.audit
    launch = BotDispatchTests.launch
    dispatcher = BotDispatchTests.dispatcher
    policy_context = BotDispatchTests.policy_context

    def activity(self, trace, *, refused=False, completion_lost=False):
        class Activity:
            @contextmanager
            def effect(inner, claim):
                trace.append(('begin', claim['generation']))
                if refused:
                    raise ProviderDenied('sealed')
                try:
                    yield
                except BaseException:
                    trace.append(('unknown', None))
                    raise
                else:
                    trace.append(('finished', None))
                    if completion_lost:
                        raise ProviderDenied('Lost completion reply')
        return Activity()

    def dispatch(self, **options):
        return self.dispatcher(**options).dispatch(self.owner, self.cookie_digest)

    def test_activity_completion_precedes_success_audit_and_policy(self):
        trace = []
        activity = self.activity(trace)
        def audit(request):
            trace.append((request['action']+'-audit', request.get('outcome')))
            return self.audit(request)
        def launch(claim):
            trace.append(('launch', None))
            return self.launch(claim)
        dispatcher = self.dispatcher(launch_activity=activity, audit=audit, launch=launch)
        original = dispatcher._finish_policy
        def policy(*args):
            trace.append(('policy-outcome', None))
            return original(*args)
        dispatcher._finish_policy = policy
        self.assertIsNotNone(dispatcher.dispatch(self.owner, self.cookie_digest))
        self.assertEqual([value[0] for value in trace],
                         ['reserve-audit', 'begin', 'launch', 'finished', 'finish-audit', 'policy-outcome'])


    def test_failed_audit_acknowledgment_stops_after_settled_activity(self):
        trace = []
        def audit(request):
            if request['action'] == 'finish':
                return False
            return self.audit(request)
        with self.assertRaises(ProviderDenied):
            self.dispatch(launch_activity=self.activity(trace), audit=audit)
        self.assertEqual(trace[-1][0], 'finished')
        self.assertIn(self.claim['slot'], self.retired)
        self.assertEqual(self.policy.inspect(self.claim['slot'])['outcome']['state'], 'unknown')


    def test_generation_change_at_activity_completion_cannot_record_success(self):
        @contextmanager
        def effect(claim):
            yield
            # The actual admission context checks this again on exit.
            self.generation += 1
        with self.assertRaises(ProviderDenied):
            self.dispatch(launch_activity=SimpleNamespace(effect=effect))
        self.assertEqual(len(self.launches), 1)
        self.assertIn(self.claim['slot'], self.retired)
        self.assertEqual([event['outcome'] for event in self.events if event['action'] == 'finish'],
                         ['unknown'])
        self.assertEqual(self.policy.inspect(self.claim['slot'])['outcome']['state'], 'unknown')
