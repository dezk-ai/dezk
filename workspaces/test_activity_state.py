"""ADR 0178: the company activity view's bot states, from runs and routines."""
from unittest import TestCase

from testing.edition_test_support import as_open_edition

from .activity_state import LOST_SECONDS, WINDOW_SECONDS, LiveRuns, bot_states, tool_name

NOW = 1_800_000_000.0


def states(rows=(), live=(), scheduled=None):
    return {(item['owner'], item['bot']): item for item in bot_states(NOW, list(rows), list(live), scheduled or {})}


class BotStateTests(TestCase):


    def test_runs_before_the_window_are_left_out_and_unknown_outcomes_are_dropped(self):
        bots = states([('alice', 'b1', 'turn.started', 'recorded', NOW - WINDOW_SECONDS - 10),
                       ('alice', 'b1', 'turn.finished', 'secret text', NOW - 100)])
        self.assertEqual(bots[('alice', 'b1')]['runs'], [{'start': NOW - WINDOW_SECONDS, 'end': NOW - 100, 'outcome': None}])

    def test_an_old_unfinished_history_row_does_not_define_current_state(self):
        rows = [('alice', 'b1', 'turn.started', 'recorded', NOW - 2 * 86400)]
        for window in (7 * 86400, 30 * 86400):
            with self.subTest(window=window):
                lane, = bot_states(NOW, rows, [], {}, window)
                self.assertEqual(lane['state'], 'idle')
                self.assertEqual(lane['runs'], [{'start': NOW - 2 * 86400, 'end': None, 'outcome': None}])
                lane, = bot_states(NOW, rows, [], {('alice', 'b1'): NOW + 60}, window)
                self.assertEqual(lane['state'], 'scheduled')


class LiveRunTests(TestCase):

    def test_runs_are_kept_per_company_and_finished_runs_leave(self):
        clock = [NOW]
        runs = LiveRuns(clock=lambda: clock[0])
        runs.signal('t1', 'alice', 'c1', 'r1', tool='gmail_search')
        runs.signal('t2', 'bob', 'c2', 'r2')
        self.assertEqual([run['run'] for run in runs.snapshot('t1')], ['r1'])
        # A signal naming another owner for the same run is ignored.
        runs.signal('t1', 'mallory', 'c1', 'r1', tool='other')
        self.assertEqual(runs.snapshot('t1')[0]['tool'], 'gmail_search')
        # Each effect of a turn signals, and all companies share the lock. A signal for a run that
        # the table holds, inside a second of the last scan, sets its values with no lock; a finish takes it.
        class Counted:
            def __init__(self, lock):
                self.lock, self.taken = lock, 0
            def __enter__(self):
                self.taken += 1
                return self.lock.__enter__()
            def __exit__(self, *args):
                return self.lock.__exit__(*args)
        runs.lock = counted = Counted(runs.lock)
        clock[0] += .25
        runs.signal('t1', 'alice', 'c1', 'r1', tool='drive_read')
        runs.signal('t1', 'mallory', 'c1', 'r1', tool='other')
        self.assertEqual((runs.runs['t1']['r1']['last_signal'], runs.runs['t1']['r1']['tool'], counted.taken),
                         (clock[0], 'drive_read', 0))
        runs.signal('t1', 'alice', 'c1', 'r1', finished=True)
        self.assertEqual(counted.taken, 1)
        counted.taken = 0
        self.assertEqual(runs.snapshot('t1'), [])
        clock[0] += WINDOW_SECONDS + 1
        runs.signal('t1', 'alice', 'c3', 'r3')
        self.assertEqual(runs.runs['t1'].keys(), {'r3'})
        # A signal inside a second of the last scan does not scan again, but the view leaves out a
        # run older than the hour; the next scan removes it, also after the clock went back.
        runs.runs['t1']['r3']['last_signal'] -= 3 * WINDOW_SECONDS
        clock[0] += .5
        runs.signal('t1', 'alice', 'c4', 'r4')
        self.assertEqual(runs.runs['t1'].keys(), {'r3', 'r4'})
        self.assertEqual([run['run'] for run in runs.snapshot('t1')], ['r4'])
        clock[0] -= 3600
        runs.signal('t1', 'alice', 'c4', 'r4')
        self.assertEqual(runs.runs['t1'].keys(), {'r4'})


class EdgeMergeTests(TestCase):
    """The edge adds closed failure text and per-bot usage, then drops the identifiers it used."""

    @staticmethod
    def coordinator(feed, rows, failures, owner):
        from contextlib import nullcontext
        from unittest.mock import Mock
        from .chat_service import ChatCoordinator
        coordinator = object.__new__(ChatCoordinator)
        coordinator.identity = Mock(return_value={'owner': owner, 'operations': ['activity:read']})
        coordinator.gateway = Mock()
        coordinator.gateway.content = Mock(return_value=feed)
        queue = Mock()
        queue.tenant_failures = Mock(return_value=failures)
        coordinator.read_queue = Mock(return_value=nullcontext(queue))
        coordinator.usage_reader = Mock(return_value={'schema': 2, 'rows': rows})
        return coordinator, queue

    def test_failure_text_and_usage_are_added_and_identifiers_dropped(self):
        with as_open_edition():
            coordinator, queue, result = usage_case()
        queue.tenant_failures.assert_called_once_with('t1', [('alice', 'm1')])
        self.assertNotIn('versions', result)
        self.assertEqual((result['history_limit'], result['history_truncated']), (5000, True))
        bot, default = result['bots']
        self.assertNotIn('message', bot['runs'][0])
        self.assertTrue(bot['runs'][0]['failure'])
        # docs/editions.md: an extension adds the usage of each bot (``activity.reading``); the open edition has
        # none, so the view has no usage fields and no usage is read. The suite of an extension checks the usage.
        self.assertEqual(bot['model'], None)
        usage = {'input_tokens', 'output_tokens', 'estimated_micro_usd', 'unpriced'}
        self.assertFalse(usage & (set(bot) | set(default)))
        coordinator.usage_reader.assert_not_called()


    def test_the_tick_identity_leaves_one_login_check_after_the_read(self):
        """A stream tick passes the identity it resolved; the read then
        checks the login once, after the read, and refuses a changed login."""
        from unittest.mock import Mock
        from .firecracker import ProviderDenied
        owner = {'tenant': 't1', 'subject': 'alice', 'workspace': 'w'}
        feed = {'schema': 1, 'at': NOW, 'window_seconds': WINDOW_SECONDS, 'bots': []}
        coordinator, _ = self.coordinator(feed, [], {}, owner)
        coordinator.activity_state('cookie', source={'owner': owner})
        self.assertEqual(coordinator.identity.call_count, 1)
        for current in ({'owner': {**owner, 'subject': 'mallory'}}, ProviderDenied('Unknown login.')):
            with self.subTest(current=current):
                coordinator.identity = Mock(side_effect=[current])
                with self.assertRaises(ProviderDenied):
                    coordinator.activity_state('cookie', source={'owner': owner})


def usage_case(added=None):
    """``(coordinator, queue, view)``: the activity view of a failed run of one bot, with usage rows of the owner, of
    a deleted version and of another member. The suite of an extension reads its usage fields, with the fields that
    its content snapshot adds (``added``)."""
    from .denials import diagnostic
    owner = {'tenant': 't1', 'subject': 'alice', 'workspace': 'w'}
    feed = {'schema': 1, 'at': NOW, 'window_seconds': WINDOW_SECONDS, 'bots': [
        {'owner': 'alice', 'bot': 'b1', 'model': None, 'runs': [{'start': NOW - 60, 'end': NOW - 30, 'outcome': 'failed', 'message': 'm1'}]},
        {'owner': 'alice', 'bot': None, 'model': None, 'runs': []}],
        'history_limit': 5000, 'history_truncated': True, **(added or {})}
    rows = [{'subject': 'alice', 'bot_version': 'v1', 'input_tokens': 100, 'output_tokens': 10, 'estimated_micro_usd': 500,
             'model': 'gpt-5.5', 'kind': 'agent', 'unpriced': True},
            {'subject': 'alice', 'bot_version': 'v1', 'input_tokens': 5, 'output_tokens': 1, 'estimated_micro_usd': 0,
             'model': 'claude-haiku-4-5', 'kind': 'reviewer'},
            {'subject': 'alice', 'bot_version': 'v2', 'input_tokens': 1, 'output_tokens': 1, 'estimated_micro_usd': 1},
            {'subject': 'alice', 'bot_version': None, 'input_tokens': 7, 'output_tokens': 3, 'estimated_micro_usd': 2},
            {'subject': 'alice', 'bot_version': 'deleted', 'input_tokens': 999, 'output_tokens': 999, 'estimated_micro_usd': 999},
            {'subject': 'bob', 'bot_version': 'v1', 'input_tokens': 999, 'output_tokens': 999, 'estimated_micro_usd': 999}]
    coordinator, queue = EdgeMergeTests.coordinator(feed, rows, {'m1': diagnostic('turn-failed')}, owner)
    return coordinator, queue, coordinator.activity_state('cookie')
