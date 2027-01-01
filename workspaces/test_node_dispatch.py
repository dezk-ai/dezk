"""Single node run state, real local sockets, and explicit effect test doubles."""
from copy import deepcopy
from dataclasses import replace
import os
import threading
from unittest.mock import patch
from uuid import uuid4

from .bot_dispatch import ROLES
from .service_rpc import serve
from .firecracker import ProviderDenied
from .node_bot_runtime import NodeBotRun
from .node_dispatch import NodeDispatchClient, NodeDispatchService
from .test_model_node_policy import NodeModelPolicyFixture


class NodeDispatchFixture(NodeModelPolicyFixture):
    def setUp(self):
        super().setUp()
        self.policy = replace(self.policy, operations=('bot:dispatch', 'conversation:access',
            'conversation:deliver', 'model:respond'))
        self.install()
        self.placements = {role: {'id': role, 'incarnation': str(uuid4())} for role in ROLES}
        self.dispatch_dir = self.root / 'dispatch'
        self.dispatch_dir.mkdir(mode=0o700)
        self.core = self.open_dispatch()
        self.dispatch_path = self.root / 'dispatch.sock'
        self.dispatch_server = serve(self.dispatch_path, self.core, os.getgid())
        self.dispatch_server.__enter__()
        self.dispatch_thread = threading.Thread(target=self.dispatch_server.serve_forever,
            kwargs={'poll_interval': .01})
        self.dispatch_thread.start()
        self.addCleanup(self.stop_dispatch)
        self.client = NodeDispatchClient(self.dispatch_path, binding=self.binding, server_uid=os.getuid())
        self.claim = {'owner': self.owner, 'generation': 1, 'slot': self.grant['run'], 'kind': 'bot',
            'context': {key: self.grant[key] for key in ('conversation', 'message', 'bot_version',
                'statement_version', 'session_digest', 'permission_revision')}}
        self.active = True
        self.run = NodeBotRun(self.claim, client=self.client, current=lambda claim: self.active, wall=lambda: self.now / 1000)

    def open_dispatch(self, **options):
        core = NodeDispatchService(self.dispatch_dir, node_path=self.path, binding=self.binding,
            node_uid=os.getuid(), controller_uid=os.getuid(), reader_uids=frozenset({os.getuid() + 1}),
            placements=self.placements, ceiling=self.policy.operations, wall=lambda: self.now / 1000,
            records=self.node_records.open_backend(), **options)
        self.addCleanup(core.close)
        return core

    def stop_dispatch(self):
        self.dispatch_server.shutdown()
        self.dispatch_thread.join(timeout=2)
        self.dispatch_server.__exit__(None, None, None)


class NodeDispatchTests(NodeDispatchFixture):

    def test_admit_and_renew_have_one_record_and_exact_retry(self):
        # A new admission checks the generation seal only in its write transaction, with no
        # read-only check before or after it (the open seals have none); a sealed generation still
        # refuses a new admission.
        self.assertFalse(hasattr(self.core.db, 'require_open'))
        sealed = NodeBotRun(dict(self.claim, slot=str(uuid4())), client=self.client, current=lambda claim: True,
                            wall=lambda: self.now / 1000)
        with patch.object(type(self.core.records), 'seal', lambda records, *args: {'sealed': True}), \
                self.assertRaises(ProviderDenied):
            sealed.publish(run_deadline=1120)
        self.assertEqual(len(self.node_records.rows.runs), 0)
        # Decision H (ADR 0281 amendment of 2026-11-12): an admit and a renew each read the node authority once,
        # before their write transaction, and not again after the commit.
        with patch.object(self.core, '_source', wraps=self.core._source) as sources:
            first = self.run.publish(run_deadline=1120)
            self.assertEqual(sources.call_count, 1)
            self.assertEqual(first['schema'], 2)
            self.assertNotIn('issuer_incarnation', first)
            self.assertEqual(self.run.publish()['sequence'], 2)
            self.assertEqual(sources.call_count, 2)
        repeated = self.client.call({'action': 'renew', 'run': first['run'], 'sequence': 1})
        self.assertEqual(repeated, self.run.grant)
        self.assertEqual(len(self.node_records.rows.runs), 1)
        with self.assertRaises(ProviderDenied):
            self.client.call({'action': 'renew', 'run': first['run'], 'sequence': 5})
        # ADR 0281 amendment (2026-11-10): admit and renew order on the lock of their workspace
        # owner. While a renew waits in its node read, an admit of another workspace does not
        # wait, and a second renew of the same run waits and then gets the first renew's grant.
        source, inside, release, results = self.core._source, threading.Event(), threading.Event(), {}
        def held(*args):
            if threading.current_thread().name == 'held':
                inside.set()
                release.wait(5)
            return source(*args)
        def call(name, request):
            try:
                results[name] = self.core.handle(request, os.getuid())
            except Exception as error:  # noqa: BLE001
                results[name] = error
        other = dict(self.claim, slot=str(uuid4()), owner=dict(self.owner, workspace=str(uuid4())))
        renew = {'action': 'renew', 'run': first['run'], 'sequence': 2}
        with patch.object(self.core, '_source', held):
            threads = [threading.Thread(target=call, args=('held', renew), name='held')]
            threads[0].start()
            self.assertTrue(inside.wait(2))
            for name, request in (('other', {'action': 'admit', 'claim': other, 'run_deadline': self.now / 1000 + 300}),
                                  ('same', renew)):
                threads.append(threading.Thread(target=call, args=(name, request), name=name))
                threads[-1].start()
                threads[-1].join(.5)
            self.assertIsInstance(results.get('other'), ProviderDenied)
            self.assertNotIn('same', results)
            release.set()
            for thread in threads:
                thread.join(5)
        self.assertEqual(results['held']['sequence'], 3)
        self.assertEqual(results['same'], results['held'])
        # ADR 0300: a run of another agent is admitted beside a live run of the same generation, and a run
        # of an earlier generation than a live one is stale.
        beside = self.client.call({'action': 'admit', 'claim': dict(self.claim, slot=str(uuid4())),
                                   'run_deadline': self.now / 1000 + 300})
        self.assertEqual((beside['generation'], len(self.node_records.rows.runs)), (self.claim['generation'], 2))
        later = self.client.call({'action': 'admit', 'claim': dict(self.claim, slot=str(uuid4()),
                                                                     generation=self.claim['generation'] + 1),
                                  'run_deadline': self.now / 1000 + 300})
        with self.assertRaisesRegex(ProviderDenied, 'denied'):
            self.client.call({'action': 'admit', 'claim': dict(self.claim, slot=str(uuid4())),
                              'run_deadline': self.now / 1000 + 300})
        self.client.call({'action': 'retire', 'run': later['run']})

    def test_lost_admission_and_renewal_replies_do_not_duplicate(self):
        real = self.client.call
        def lose(request):
            real(request)
            raise ProviderDenied('Lost reply')
        with patch.object(self.client, 'call', side_effect=lose), self.assertRaises(ProviderDenied):
            self.run.publish(run_deadline=1120)
        first = self.run.publish(run_deadline=1120)
        self.assertEqual(first['sequence'], 1)
        with patch.object(self.client, 'call', side_effect=lose), self.assertRaises(ProviderDenied):
            self.run.publish()
        self.assertEqual(self.run.publish()['sequence'], 2)
        # ADR 0281 writer amendment: a broker whose admit reply was lost retires the slot while
        # the admit is still running. The retire waits for that admit, and then ends the run.
        self.client.call({'action': 'retire', 'run': first['run']})
        claim = dict(self.claim, slot=str(uuid4()), generation=2)
        source, inside, release, results = self.core._source, threading.Event(), threading.Event(), {}
        def held(*args):
            if threading.current_thread().name == 'admit':
                inside.set()
                release.wait(5)
            return source(*args)
        def call(name, request):
            try:
                results[name] = self.core.handle(request, os.getuid())
            except Exception as error:  # noqa: BLE001
                results[name] = error
        with patch.object(self.core, '_source', held):
            threads = [threading.Thread(target=call, name='admit', args=(
                'admit', {'action': 'admit', 'claim': claim, 'run_deadline': self.now / 1000 + 300}))]
            threads[0].start()
            self.assertTrue(inside.wait(2))
            threads.append(threading.Thread(target=call, name='retire',
                                            args=('retire', {'action': 'retire', 'run': claim['slot']})))
            threads[1].start()
            threads[1].join(.5)
            self.assertNotIn('retire', results)
            release.set()
            for thread in threads:
                thread.join(5)
        self.assertEqual((results['admit']['run'], results['retire']), (claim['slot'], True))
        with self.assertRaises(ProviderDenied):
            self.client.call({'action': 'check', 'run': claim['slot']})
        # ADR 0281 amendment 7: once its retired row is deleted, a replay of that admit is refused,
        # because a new grant needs a run deadline that has not passed; the row goes only after the deadline.
        runs = self.node_records.rows.runs
        for key in [key for key, row in runs.items() if str(row['run']) == claim['slot']]:
            del runs[key]
        with self.assertRaisesRegex(ProviderDenied, 'Invalid node dispatch deadline'):
            self.core.handle({'action': 'admit', 'claim': claim, 'run_deadline': self.now / 1000 - 1}, os.getuid())

    def test_live_by_message_follows_the_run_and_is_a_reader_question(self):
        """The content service asks whether an earlier turn's run is still live
        before admitting a later turn (bot_effects.turn_live); node mode answers
        from the one dispatch record. Retirement ends it; an unknown message is
        not live; a malformed question is refused."""
        message = self.claim['context']['message']
        self.assertFalse(self.client.live(message))
        first = self.client.call({'action': 'admit', 'claim': self.claim, 'run_deadline': self.now / 1000 + 300})
        self.assertTrue(self.client.live(message))
        self.assertFalse(self.client.live(str(uuid4())))
        # A reader (not the controller) may ask; a stranger may not.
        self.assertTrue(self.core.handle({'action': 'live', 'message': message}, os.getuid() + 1))
        with self.assertRaises(ProviderDenied):
            self.core.handle({'action': 'live', 'message': message}, os.getuid() + 2)
        for bad in ({'action': 'live'}, {'action': 'live', 'message': 'x'}, {'action': 'live', 'message': message, 'run': first['run']}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                self.core.handle(bad, os.getuid())
        self.client.call({'action': 'retire', 'run': first['run']})
        self.assertFalse(self.client.live(message))
        # ADR 0281 amendment (2026-11-10): a writer waits for no check, and a check waits for no writer.
        # A check sees the run before or after the retire, never a mix; close waits for the checks.
        claim = dict(self.claim, slot=str(uuid4()))
        run = self.client.call({'action': 'admit', 'claim': claim, 'run_deadline': self.now / 1000 + 300})['run']
        current, inside, release, results = self.core._current, threading.Barrier(3, timeout=2), threading.Event(), {}
        def held(*args):
            if threading.current_thread().name.startswith('reader'):
                inside.wait()
                release.wait(5)
            return current(*args)
        def call(name, request):
            try:
                results[name] = self.core.handle(request, os.getuid())
            except Exception as error:  # noqa: BLE001
                results[name] = error
        check = {'action': 'check', 'run': run}
        def start(name, request):
            thread = threading.Thread(target=call, args=(name, request), name=name)
            thread.start()
            return thread
        with patch.object(self.core, '_current', held):
            threads = [start('reader-1', check), start('reader-2', check)]
            inside.wait()
            for name, request in (('writer', {'action': 'retire', 'run': run}), ('late', check)):
                threads.append(start(name, request))
                threads[-1].join(1)
            self.assertIs(results.get('writer'), True)
            self.assertIsInstance(results.get('late'), ProviderDenied)
            closer = threading.Thread(target=self.core.close)
            closer.start()
            closer.join(.2)
            self.assertTrue(closer.is_alive())
            release.set()
            for thread in (*threads, closer):
                thread.join(5)
        self.assertEqual([results[name]['run'] for name in ('reader-1', 'reader-2')], [run, run])
        with self.assertRaises(ProviderDenied):
            self.core.handle(check, os.getuid())

    def test_a_run_deadline_up_to_the_platform_maximum_is_admitted(self):
        """ADR 0024 amendment 2026-10-04: a model family may bind a run of up to
        900 seconds; a later deadline is refused before any grant exists."""
        with self.assertRaisesRegex(ProviderDenied, 'Invalid node dispatch deadline'):
            self.core.handle({'action': 'admit', 'claim': self.claim, 'run_deadline': self.now / 1000 + 901},
                             os.getuid())
        self.assertEqual(len(self.node_records.rows.runs), 0)
        grant = self.client.call({'action': 'admit', 'claim': self.claim, 'run_deadline': self.now / 1000 + 900})
        self.assertEqual(grant['run_deadline'] - grant['issued_at'], 900)
        # Renewals keep the bound deadline.
        self.assertEqual(self.client.call({'action': 'renew', 'run': grant['run'], 'sequence': 1})['run_deadline'],
                         grant['run_deadline'])

    def test_conflicting_claim_deadline_and_owner_deny(self):
        self.run.publish(run_deadline=1120)
        for changes in ({'run_deadline': 1121}, {'claim': {**self.claim, 'generation': 2}},
                        {'claim': {**self.claim, 'owner': {**self.owner, 'tenant': str(uuid4())}}}):
            request = {'action': 'admit', 'claim': self.claim, 'run_deadline': 1120, **changes}
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                self.client.call(request)
        # An ended run names the limit that ended it, so the log tells a late node document from a late renewal.
        self.now += 29_800
        with self.assertRaisesRegex(ProviderDenied, 'authority ended: grant'):
            self.core.handle({'action': 'check', 'run': self.claim['slot']}, os.getuid())


    def test_reader_cannot_mutate_and_old_publication_is_refused(self):
        for request in ({'action': 'admit', 'claim': self.claim, 'run_deadline': 1120},
                        {'action': 'retire', 'run': self.claim['slot']}, {'action': 'snapshot'}):
            with self.assertRaises(ProviderDenied):
                self.core.handle(request, os.getuid() + 1)
        with self.assertRaises(ProviderDenied):
            self.core.handle({'action': 'check', 'run': self.claim['slot']}, os.getuid() + 2)
        for request in ({'action': 'grant'}, {'action': 'session'}, {'action': 'renew', 'run': self.claim['slot'], 'sequence': True}):
            with self.assertRaises(ProviderDenied):
                self.client.call(request)
        # ADR 0282 decision 2: a reader polls the change feed. A renew, a retire and a node
        # authority change are reported after they commit; an admit of a new run and a
        # renewal of the node document are not.
        from .dispatch_changes import LIMIT, ChangeFeed, DispatchChangesService
        self.core.feed = feed = ChangeFeed()
        self.node.on_change = feed.changed
        changes = DispatchChangesService(feed, reader_uids={os.getuid() + 1})
        def poll(epoch, after):
            return changes.handle({'action': 'changes', 'epoch': epoch, 'after': after}, os.getuid() + 1)
        start = poll(None, 0)
        self.assertEqual((start['gap'], start['sequence']), (True, 0))
        epoch = start['epoch']
        run = self.run.publish(run_deadline=1120)['run']
        self.assertEqual(poll(epoch, 0), dict(epoch=epoch, sequence=0, gap=False, node=False, runs=[]))
        self.run.publish()
        self.assertEqual(poll(epoch, 0), dict(epoch=epoch, sequence=1, gap=False, node=False, runs=[run]))
        self.install(revision=2)  # a renewal: only the revision and times move, and nothing is reported
        self.assertEqual(poll(epoch, 1)['sequence'], 1)
        # A renewal that moves a login's end earlier is reported (review of an internal merge request).
        self.install(revision=3, sessions=(replace(self.session, expires_at_ms=self.session.expires_at_ms - 1000),))
        self.assertEqual(poll(epoch, 1), dict(epoch=epoch, sequence=2, gap=False, node=True, runs=[]))
        # An admit of a later generation retires the earlier run of the workspace, and names it.
        later = self.client.call({'action': 'admit', 'claim': dict(self.claim, slot=str(uuid4()), generation=2),
                                  'run_deadline': self.now / 1000 + 300})['run']
        self.assertEqual(poll(epoch, 2), dict(epoch=epoch, sequence=3, gap=False, node=False, runs=[run]))
        self.install(revision=4, sessions=())  # the member signs out
        self.node.require_revision(5)
        self.node.invalidate()
        self.assertEqual([poll(epoch, number)['sequence'] for number in (3, 4, 5)], [6, 6, 6])
        self.assertEqual([poll(epoch, number)['node'] for number in (3, 4, 5)], [True, True, True])
        self.client.call({'action': 'retire', 'run': later})
        self.assertEqual(poll(epoch, 6), dict(epoch=epoch, sequence=7, gap=False, node=False, runs=[later]))
        # Another epoch, a sequence ahead of the feed, or one older than the kept changes is a gap.
        for _ in range(LIMIT):
            feed.changed(run)
        for stale in ((str(uuid4()), 7), (epoch, LIMIT + 8), (epoch, 6)):
            self.assertTrue(poll(*stale)['gap'])
        self.assertFalse(poll(epoch, 7)['gap'])
        for uid, request in ((os.getuid() + 2, {'action': 'changes', 'epoch': epoch, 'after': 0}),
                             (os.getuid() + 1, {'action': 'changes', 'epoch': epoch, 'after': -1}),
                             (os.getuid() + 1, {'action': 'changes', 'epoch': epoch, 'after': 0, 'run': run})):
            with self.subTest(uid=uid, request=request), self.assertRaises(ProviderDenied):
                changes.handle(request, uid)


    def test_reply_that_expires_in_transport_is_not_accepted(self):
        real = self.client.call
        def delayed(request):
            result = real(request)
            self.now += 30000
            return result
        with patch.object(self.client, 'call', side_effect=delayed), self.assertRaises(ProviderDenied):
            self.run.publish(run_deadline=1120)
        self.assertIsNone(self.run.grant)

    def test_a_lapsed_lease_is_retryable_and_a_spent_run_is_final(self):
        # Iteration 181 (2026-09-23): a lease behind a slow renewal ended the turn
        # as a bare denial. It is a freshness lapse while the run has time left.
        from .firecracker import FreshnessUnavailable
        from . import node_dispatch
        grant = self.run.publish(run_deadline=1120)
        real = node_dispatch.rpc
        # ADR 0282 decision 2: with the switch on, a client keeps a check result while the feed
        # is fresh and shows no change. A renew ends it at the next poll; a stale feed, a gap and
        # a lease near its end each make the check read again.
        from .dispatch_changes import LIMIT, ChangeFeed, DispatchChangesService, DispatchCopy
        self.core.feed = feed = ChangeFeed()
        changes_path = self.root / 'changes.sock'
        changes = serve(changes_path, DispatchChangesService(feed, reader_uids={os.getuid()}), os.getgid())
        changes.__enter__()
        changes_thread = threading.Thread(target=changes.serve_forever, kwargs={'poll_interval': .01})
        changes_thread.start()
        def stop():
            changes.shutdown()
            changes_thread.join(timeout=2)
            changes.__exit__(None, None, None)
        self.addCleanup(stop)
        run, reads = self.claim['slot'], []
        def counted(path, request, **kwargs):
            if request.get('action') == 'check':
                reads.append(request['run'])
            return real(path, request, **kwargs)
        with patch.object(DispatchCopy, 'start'), patch.object(node_dispatch, 'rpc', side_effect=counted) as mocked:
            client = NodeDispatchClient(self.dispatch_path, binding=self.binding, server_uid=os.getuid(),
                                        changes=str(changes_path))
            copy, moment = client.copy, [0.0]
            copy._clock, copy.wall = (lambda: moment[0]), (lambda: self.now / 1000)
            client.check(run)  # the feed was not heard yet: read, and not kept
            copy.poll()
            for _ in range(3):
                self.assertEqual(client.check(run)['sequence'], 1)
            self.assertEqual(len(reads), 2)
            # ADR 0282 amendment of 2026-11-12 (decision F): a consumer keeps a node authority read until a
            # change names the node. A change of one run leaves it, and a read with no fresh mark is not kept.
            from .node_bot_runtime import NodeEffectConsumer
            consumer, node_reads = NodeEffectConsumer.__new__(NodeEffectConsumer), []
            consumer.dispatch = client
            def node_read():
                node_reads.append(1)
                return {'session': {'expires_at_ms': self.now + 60_000}, 'applied': {'expires_at_ms': self.now + 60_000}}
            first = consumer._node_read('login', node_read)
            self.assertIs(consumer._node_read('login', node_read), first)
            self.assertEqual(len(node_reads), 1)
            copy.node_keep('short', first, copy.mark(), self.now / 1000 + .5)  # inside the margin of its end
            self.assertIsNone(copy.node_lookup('short'))
            self.run.publish()
            self.assertEqual(client.check(run)['sequence'], 1)  # until the next poll
            copy.poll()
            self.assertEqual([client.check(run)['sequence'] for _ in range(2)], [2, 2])
            self.assertEqual(len(reads), 3)
            self.assertIs(consumer._node_read('login', node_read), first)
            # A change that lands while a check reads is not kept over: the next check reads.
            self.run.publish()
            copy.poll()
            once = []
            def renew_during(path, request, **kwargs):
                result = counted(path, request, **kwargs)
                if request.get('action') == 'check' and not once:
                    once.append(True)
                    self.run.publish()
                    copy.poll()
                return result
            mocked.side_effect = renew_during
            self.assertEqual(client.check(run)['sequence'], 3)
            mocked.side_effect = counted
            self.assertEqual(client.check(run)['sequence'], 4)
            self.assertEqual(len(reads), 5)
            moment[0] = .2  # no answer for longer than the fresh bound: read
            client.check(run)
            self.assertEqual(len(reads), 6)
            self.assertIsNot(consumer._node_read('login', node_read), first)  # read, and not kept
            copy.poll()  # fresh again, and no change: the kept result serves
            client.check(run)
            self.assertIs(consumer._node_read('login', node_read), first)
            self.assertEqual(len(node_reads), 2)
            # Review of an internal merge request: the feed is stale, and its late answer, which names the run, lands between
            # the reads of a lookup. The lookup tests freshness before it reads the entry, so it reads.
            moment[0] = .4
            self.run.publish()
            late = []
            class PollAfterRead(dict):
                def get(inner, key, default=None):
                    value = dict.get(inner, key, default)
                    if not late:
                        late.append(True)
                        copy.poll()
                    return value
            copy._kept = PollAfterRead(copy._kept)
            self.assertEqual(client.check(run)['sequence'], 5)
            self.assertEqual(len(reads), 7)
            copy._kept = dict(copy._kept)
            for _ in range(LIMIT + 1):
                feed.changed(str(uuid4()))
            self.assertTrue(feed.since(copy._epoch, copy._sequence)['gap'])
            copy.poll()  # the gap drops what was kept
            client.check(run)
            self.assertEqual(len(reads), 8)
            second = consumer._node_read('login', node_read)
            self.assertEqual((second is first, len(node_reads)), (False, 3))
            feed.changed()  # a change of the whole node drops what was kept
            copy.poll()
            client.check(run)
            self.assertIsNot(consumer._node_read('login', node_read), second)
            self.assertEqual(len(node_reads), 4)
            with patch('workspaces.service_rpc.rpc', side_effect=OSError):
                self.assertFalse(copy.poll())  # a failed poll keeps nothing usable
            client.check(run)
            copy.poll()
            client.check(run)
            client.check(run)
            self.assertEqual(len(reads), 11)
            client.close()  # a closed client reads every check
            client.check(run)
            self.assertEqual(len(reads), 12)
            client = NodeDispatchClient(self.dispatch_path, binding=self.binding, server_uid=os.getuid(),
                                        changes=str(changes_path))
            client.copy._clock, client.copy.wall = (lambda: moment[0]), (lambda: self.now / 1000)
            client.copy.poll()
            self.now = int((client.check(run)['expires_at'] - .9) * 1000)  # inside the margin
            client.check(run)
            self.assertEqual(len(reads), 14)
        for moment, retryable in ((grant['expires_at'], True), (grant['run_deadline'], False)):
            def delayed(*args, _moment=moment, **kwargs):
                result = real(*args, **kwargs)
                self.now = int(_moment * 1000)
                return result
            with self.subTest(retryable=retryable), patch.object(node_dispatch, 'rpc', side_effect=delayed):
                with self.assertRaises(ProviderDenied) as caught:
                    self.client.check(self.claim['slot'])
                self.assertIs(isinstance(caught.exception, FreshnessUnavailable), retryable)

    def test_corrupt_owner_binding_does_not_authorize_a_different_subject(self):
        import json
        first = self.run.publish(run_deadline=1120)
        changed = deepcopy(first)
        changed['owner']['subject'] = str(uuid4())
        runs = self.node_records.rows.runs
        runs[first['run']] = dict(runs[first['run']], grant=json.dumps(changed))
        with self.assertRaises(ProviderDenied):
            self.run.authorize()

    def test_second_writer_cannot_take_the_dispatch_ledger(self):
        with self.assertRaises((ProviderDenied, BlockingIOError)):
            self.open_dispatch()
        self.run.publish(run_deadline=1120)
        # An authorize checks the placement once, after its read; a publish checks before and after.
        checks = []
        self.run.current = lambda claim: checks.append('current') or self.active
        self.run.authorize()
        self.assertEqual(checks, ['current'])
        self.active = False
        with self.assertRaisesRegex(ProviderDenied, 'placement'):
            self.run.authorize()
        self.active = True
        checks.clear()
        self.run.publish()
        self.assertEqual(checks, ['current', 'current'])
