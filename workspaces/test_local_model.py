"""Application tests with fake provider streams; no live model or guest.

ADR 0200 removed the pinned residents: the Ollama protocol code serves a
registered `ollama` endpoint, built here from `test_profiles`."""
import asyncio
from copy import deepcopy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, IsolatedAsyncioTestCase, skipUnless
from uuid import uuid4

from testing.postgresql_test_support import POSTGRESQL
from .firecracker import ProviderDenied
from testing.model_ledger_test_support import CurrentLedgerSchema, LedgerTables, ModelLedgerPostgreSQLFixture
from .alignment import managed_context
from .local_model import HostModelGate, OllamaDecoder as EndpointDecoder
from .model_broker import ModelBroker
from .model_endpoint_transport import EndpointOllamaTransport
from .test_profiles import CAPACITY, MODEL, TextProfileV1, ollama_endpoint, ollama_profile
from types import SimpleNamespace
from scripts.model_delivery_checkpoint import DeliveryCheckpoint

LOOPBACK = 'http://127.0.0.1:11434'


class FakeHostGateRecords:
    """An in-process busy flag for one lock file; the PostgreSQL gate records have their own tests."""

    flags = {}

    def __init__(self, path):
        self.path = str(Path(path).resolve())
        info = Path(path).stat()
        self.lock_identity = (info.st_dev, info.st_ino)

    def check_lock(self, descriptor):
        info = os.fstat(descriptor)
        if (info.st_dev, info.st_ino) != self.lock_identity:
            raise ProviderDenied('Host model gate lock conflicts.')

    def read_busy(self):
        return self.flags[self.path]

    def write_busy(self, value):
        self.flags[self.path] = value

    def close(self):
        pass


def fake_host_gate(path, *, create=False):
    """A host gate over a private lock file and the in-process busy flag."""
    if create:
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        FakeHostGateRecords.flags[str(Path(path).resolve())] = 0
    return HostModelGate(path, records=FakeHostGateRecords(path))


def OllamaDecoder(**kwargs):
    """The decoder for the registered fixture model."""
    return EndpointDecoder(MODEL, **kwargs)


def interactive_profile():
    """The former interactive bounds: a 65536 context and 512 output tokens."""
    return ollama_profile(context_tokens=65536, max_output_tokens=512)


def ollama_transport(gate, **kwargs):
    """The registered loopback endpoint's transport, with the bounds of `kwargs`."""
    endpoint = ollama_endpoint(**{key: kwargs.pop(key) for key in ('context_tokens', 'max_output_tokens')
                                  if key in kwargs})
    return EndpointOllamaTransport(endpoint, gate=gate, **kwargs)


def frame(*, text='', thinking='', tool_calls=None, done=False, **fields):
    message = {'role': 'assistant', 'content': text, 'thinking': thinking}
    if tool_calls is not None:
        message['tool_calls'] = tool_calls
    return (json.dumps({'model': MODEL, 'message': message,
                       'done': done, **fields}) + '\n').encode()


DONE = frame(done=True, done_reason='stop', prompt_eval_count=1, eval_count=1)


def declaration(name='terminal.run'):
    return {'type': 'function', 'function': {
        'name': name, 'description': 'Run one bounded local operation.',
        'parameters': {'type': 'object', 'properties': {
            'command': {'type': 'string'}}, 'required': ['command'],
            'additionalProperties': False}}}


class LocalFramingTests(TestCase):

    def test_malformed_tools_missing_usage_and_truncated_streams(self):
        for raw in (b'{"done":false,"done":true}\n', frame(done=True, done_reason='stop'),
                    b'{"model":"other","done":false}\n', b'[]\n', b'x' * 65537,
                    frame(done=True, done_reason='stop', prompt_eval_count=True, eval_count=3)):
            with self.subTest(raw=raw[:30]), self.assertRaises(ProviderDenied):
                OllamaDecoder().feed(raw)
        value = json.loads(frame())
        value['message']['tool_calls'] = [{'function': {'name': 'bad'}}]
        with self.assertRaises(ProviderDenied):
            OllamaDecoder().feed(json.dumps(value).encode() + b'\n')
        malformed_calls = (
            [{'function': {'name': 'terminal.run', 'arguments': 'not-an-object'}}],
            [{'function': {'name': 'terminal.run', 'arguments': {}}, 'id': 7}],
            [{'function': {'name': 'terminal.run', 'arguments': {}}, 'guest': 'x'}],
            [{'function': {'name': 'terminal.run', 'arguments': {}, 'index': -1}}],
            [{'function': {'name': 'terminal.run', 'arguments': {}, 'index': '0'}}],
            [{'function': {'name': 'terminal.run', 'arguments': {}, 'extra': 1}}],
            [{'function': {'name': 'bad name', 'arguments': {}}}],
            [{'function': {'name': 'terminal.run', 'arguments': {}}}] * 9,
        )
        for calls in malformed_calls:
            with self.subTest(calls=calls), self.assertRaises(ProviderDenied):
                OllamaDecoder().feed(frame(tool_calls=calls))
        decoder = OllamaDecoder()
        decoder.feed(frame(text='prefix'))
        with self.assertRaises(ProviderDenied):
            decoder.finish()
        decoder.feed(frame(done=True, done_reason='stop', prompt_eval_count=12, eval_count=3))
        with self.assertRaises(ProviderDenied):
            decoder.feed(frame(text='late'))


    def test_a_deferred_tool_called_by_name_becomes_tool_call(self):
        # Iteration 576: Gemma called deferred tools by name and lost the turn.
        calls = [{'function': {'name': 'attached_skills.view', 'arguments': {'name': 'meeting-prep'}}}]
        item = OllamaDecoder(declared_tools={'terminal.run', 'tool_call'}).feed(frame(tool_calls=calls) + DONE)[0]['item']
        self.assertEqual(item['name'], 'tool_call')
        self.assertEqual(item['arguments'], {'name': 'attached_skills.view', 'arguments': {'name': 'meeting-prep'}})
        # Without tool_call declared, an undeclared name is still refused.
        with self.assertRaises(ProviderDenied):
            OllamaDecoder(declared_tools={'terminal.run'}).feed(frame(tool_calls=calls))
        bad = [{'function': {'name': 'not a name', 'arguments': {}}}]
        with self.assertRaises(ProviderDenied):
            OllamaDecoder(declared_tools={'terminal.run', 'tool_call'}).feed(frame(tool_calls=bad))

    def test_calls_cut_off_at_the_output_limit_are_marked_truncated_and_run_nothing(self):
        # Iteration 578: Gemma reached its 1024-token limit with a call pending.
        calls = [{'function': {'name': 'terminal.run', 'arguments': {'command': 'pwd'}}}]
        events = OllamaDecoder(declared_tools={'terminal.run'}).feed(
            frame(tool_calls=calls) + frame(done=True, done_reason='length', prompt_eval_count=9, eval_count=1024))
        self.assertEqual([e['type'] for e in events], ['response.output_item.done', 'response.incomplete'])
        item = events[0]['item']
        self.assertEqual((item['name'], item['arguments'], item['truncated']), ('terminal.run', {}, True))


    def test_streamed_assistant_deltas_render_as_one_assistant_turn(self):
        call_id = str(uuid4())
        context = {'instructions': 'Answer briefly.', 'messages': [
            {'role': 'user', 'content': 'subjects of my last mail?'},
            {'role': 'assistant', 'content': 'Let'},
            {'role': 'assistant', 'content': ' me'},
            {'role': 'assistant', 'content': ' search.'},
            {'role': 'assistant', 'tool_calls': [{'id': call_id, 'type': 'function', 'function': {
                'name': 'connector.mail.search', 'arguments': {'query': 'all'}}}]},
            {'role': 'tool', 'tool_call_id': call_id, 'name': 'connector.mail.search', 'content': '{}'},
            {'role': 'assistant', 'content': 'Found'},
            {'role': 'assistant', 'content': ' one.'},
            {'role': 'user', 'content': 'and the sender?'},
        ], 'tools': [{'type': 'function', 'function': {'name': 'connector.mail.search', 'parameters': {
            'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query'],
            'additionalProperties': False}}}]}
        payload, _bound, _reserve = ollama_profile().request(context)
        rendered = [(m['role'], m.get('content')) for m in payload['messages']]
        self.assertEqual(rendered, [
            ('system', 'Answer briefly.'), ('user', 'subjects of my last mail?'),
            ('assistant', 'Let me search.'), ('assistant', None), ('tool', '{}'),
            ('assistant', 'Found one.'), ('user', 'and the sender?')])

    def test_interactive_v2_profile_carries_the_connector_tool_table(self):
        # docs/editions.md: the open host tools.
        from .web_search_contract import DECLARATION, EXTRACT_DECLARATION
        tools = [DECLARATION, EXTRACT_DECLARATION]
        payload, bound, reserve = interactive_profile().request({
            'instructions': 'x' * 4096,
            'messages': [{'role': 'user', 'content': 'What are the three most recent Python releases?'}],
            'tools': tools,
        })
        self.assertEqual(len(payload['tools']), 2)
        self.assertLess(reserve, interactive_profile().context_tokens)


    def test_v2_profile_denies_malformed_tool_records_and_open_contexts(self):
        context = {'instructions': 'Be brief.',
                   'messages': [{'role': 'user', 'content': 'hello'}],
                   'tools': []}
        invalid = (
            {**context, 'owner': 'caller'},
            {**context, 'messages': [{
                'role': 'tool', 'tool_call_id': str(uuid4()),
                'name': 'terminal.run', 'content': 'ok'}]},
            {**context, 'messages': [{
                'role': 'assistant', 'content': 'prefill'}]},
            {**context, 'messages': [{
                'role': 'assistant', 'content': 'answer', 'tool_calls': []},
                {'role': 'user', 'content': 'next'}]},
        )
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                ollama_profile().request(value)

    def test_v2_profile_forwards_declarations_and_closed_tool_history(self):
        call_id = str(uuid4())
        context = {
            'instructions': 'Use the declared local tool.',
            'messages': [
                {'role': 'user', 'content': 'inspect'},
                {'role': 'assistant', 'tool_calls': [{
                    'id': call_id, 'type': 'function',
                    'function': {
                        'name': 'terminal.run', 'arguments': {'command': 'pwd'}}}]},
                {'role': 'tool', 'tool_call_id': call_id,
                 'name': 'terminal.run', 'content': '/workspace'},
            ],
            'tools': [declaration()],
        }
        payload, bound, reserve = ollama_profile().request(context)
        self.assertEqual(payload['tools'], context['tools'])
        self.assertEqual(payload['messages'][2], {
            'role': 'assistant', 'tool_calls': [{
                'function': {
                    'name': 'terminal.run', 'arguments': {'command': 'pwd'}}}]})
        self.assertEqual(payload['messages'][3], {
            'role': 'tool', 'tool_name': 'terminal.run', 'content': '/workspace'})
        self.assertEqual(reserve, bound + ollama_profile().max_output_tokens)
        self.assertLess(reserve, CAPACITY)

        hostile = (
            {**context, 'messages': [context['messages'][0], {
                **context['messages'][1], 'tool_calls': [{
                    **context['messages'][1]['tool_calls'][0],
                    'id': 'not-a-uuid'}]}]},
            {**context, 'messages': [
                context['messages'][0], context['messages'][1], {
                    **context['messages'][2], 'tool_call_id': str(uuid4())}]},
            {**context, 'messages': [
                context['messages'][0], {
                    **context['messages'][1], 'tool_calls': [{
                        **context['messages'][1]['tool_calls'][0],
                        'function': {'name': 'undeclared', 'arguments': {}}}]},
                context['messages'][2]]},
        )
        for value in hostile:
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                ollama_profile().request(value)


    def test_host_gate_cross_connection_exclusion_and_crash_quarantine(self):
        with TemporaryDirectory() as root:
            path = Path(root) / 'host.db'
            first = fake_host_gate(path, create=True)
            second = fake_host_gate(path)
            flags, key = FakeHostGateRecords.flags, str(path.resolve())
            flags[key] = 2  # A fresh store records no attempt; it is idle, and the first acquire clears it.
            try:
                self.assertTrue(first.idle())
                first.acquire()
                self.assertEqual(flags[key], 0)
                with self.assertRaises(ProviderDenied):
                    second.acquire()
                first.attempted()
                first.close()  # Simulated process loss, without terminal proof.
                first = None
                with self.assertRaises(ProviderDenied):
                    second.acquire()
                # Only an operator's request clears the quarantine, once, under an audit reservation.
                import contextlib, fcntl
                from scripts import host_model_gate_reconcile as reconcile

                class Launcher:
                    @contextlib.contextmanager
                    def exclusive(self, gate_path):
                        fd = os.open(gate_path, os.O_RDWR)
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            yield FakeHostGateRecords(gate_path)
                        except BlockingIOError:
                            yield None
                        finally:
                            os.close(fd)

                class Audit:
                    events = []
                    def reserve(self, record):
                        self.events.append((record, 'reserved'))
                        return 'event'
                    def outcome(self, record, event, outcome):
                        self.events.append((record, outcome))

                lines, audit = [], Audit()
                self.assertIsNone(reconcile.apply_request(root, Launcher(), path, audit, log=lines.append))
                self.assertIn('quarantined (busy 1)', lines[-1])
                self.assertEqual((flags[key], audit.events), (1, []))
                reconcile.write_request(root, 'alice', 'Interrupted call checked in the model ledger', clock=lambda: 1000)
                with self.assertRaises(FileExistsError):
                    reconcile.write_request(root, 'alice', 'again', clock=lambda: 1000)
                self.assertEqual(reconcile.apply_request(root, Launcher(), path, audit, log=lines.append), 'cleared')
                # The tree composes the record from the outcome fields (an open tree sends the fields).
                record = reconcile.outcome_record({'operator': 'alice', 'busy': 1})
                self.assertEqual(audit.events, [(record, 'reserved'), (record, 'succeeded')])
                self.assertFalse((Path(root) / reconcile.REQUEST).exists())
                applied = json.loads((Path(root) / reconcile.APPLIED).read_text())
                self.assertEqual((applied['operator'], applied['busy'], applied['outcome']), ('alice', 1, 'cleared'))
                second.acquire()
                second.release()
                self.assertIsNone(reconcile.apply_request(root, Launcher(), path, audit, log=lines.append))
            finally:
                if first is not None:
                    first.close()
                second.close()


@skipUnless(POSTGRESQL, 'Requires verified-TLS PostgreSQL.')
class BrokerTests(CurrentLedgerSchema, ModelLedgerPostgreSQLFixture, IsolatedAsyncioTestCase):
    def setUp(self):
        self.clear_ledger()
        self.ledger_db = LedgerTables(self.operator)
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.owner = {k: str(uuid4()) for k in ('tenant', 'subject', 'workspace')}
        self.grant = {k: str(uuid4()) for k in ('run', 'bot_version', 'conversation', 'message')}
        self.grant.update(owner=self.owner, generation=1, statement_version=4,
                          session_digest='a' * 64, session_epoch=1,
                          permission_revision=0, consumers={}, expires_at=1030, run_deadline=1120)
        self.now = 1000
        self.ledger = self.open_ledger(True)
        self.addCleanup(lambda: self.ledger.close())
        self.request = {'operation': 'model.respond', 'schema': 1, 'request': str(uuid4())}
        self.content = {'instructions': 'Be brief.', 'messages': [{'role': 'user', 'content': 'hello'}]}
        self.chunks, self.terminals, self.audit_events, self.calls = [], [], [], []
        self.raw = frame(text='answer', thinking='hidden') + frame(done=True, done_reason='stop', prompt_eval_count=12, eval_count=3)

    def open_ledger(self, initialize=False, *, attempts=None):
        """With `initialize`, a new namespace; without it, the same namespace as a restarted process."""
        return self.model_ledger(budget=CAPACITY * 10, attempts=attempts) if initialize else self.reopen_ledger()

    def audit(self, request):
        self.audit_events.append(deepcopy(request))
        return str(uuid4()) if request['action'] == 'reserve' else True

    async def events(self, payload, credential):
        self.calls.append(payload)
        decoder = OllamaDecoder()
        for event in decoder.feed(self.raw):
            yield event
        decoder.finish()

    def broker(self, **overrides):
        from types import SimpleNamespace
        args = dict(authorize=lambda channel: deepcopy(self.grant), context=lambda grant: self.content,
                    credential=lambda grant, request: None, append=lambda grant, sequence, text: self.chunks.append((sequence, text)),
                    finish_content=lambda grant, outcome: self.terminals.append(outcome), audit=self.audit,
                    ledger=self.ledger, profile=TextProfileV1(), transport=SimpleNamespace(events=self.events), wall=lambda: self.now)
        args.update(overrides)
        return ModelBroker(**args)

    async def test_complete_usage_and_restart_retry_cannot_invoke_again(self):
        self.assertEqual(await self.broker().respond('trusted', self.request), 'completed')
        self.assertEqual(self.chunks, [(0, 'answer')])
        self.assertEqual(self.terminals, ['completed'])
        self.assertEqual(self.ledger_db.execute('SELECT charged FROM calls').fetchone()[0], 15)
        self.ledger.close()
        self.ledger = self.open_ledger()
        self.request['request'] = str(uuid4())
        self.assertEqual(await self.broker().respond('trusted', self.request), 'duplicate')
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn('hidden', json.dumps(self.audit_events))

    async def test_stale_generation_cannot_consume_or_finish_reserved_effect(self):
        payload, _, reserve = TextProfileV1().request(self.content)
        event = str(uuid4())
        self.assertTrue(self.ledger.reserve(
            self.grant, self.request['request'], TextProfileV1.version, payload, reserve, event))
        stale = {**deepcopy(self.grant), 'generation': self.grant['generation'] + 1}

        with self.assertRaises(ProviderDenied):
            self.ledger.reserve(
                stale, self.request['request'], TextProfileV1.version, payload, reserve, event)
        with self.assertRaises(ProviderDenied):
            self.ledger.attempt(stale)
        self.assertEqual(self.ledger_db.execute('SELECT state FROM calls').fetchone()[0], 'reserved')

        self.ledger.attempt(self.grant)
        with self.assertRaises(ProviderDenied):
            self.ledger.finish(stale, 'completed', {'input_tokens': 1, 'output_tokens': 1}, 2)
        self.assertEqual(self.ledger_db.execute('SELECT state FROM calls').fetchone()[0], 'attempted')
        self.ledger.finish(self.grant, 'completed', {'input_tokens': 1, 'output_tokens': 1}, 2)

    async def test_alignment_exposure_precedes_provider_call_and_fails_closed(self):
        statement = {'published': True, 'version': 4, 'guidance': 'Prefer reversible decisions.'}
        context, result = managed_context(statement, self.content,
                                          subject=self.owner['subject'])
        managed = {**context, 'alignment': result}
        with self.assertRaises(ProviderDenied):
            self.broker(record_alignment='not-callable')

        def failing(grant, round_number, alignment):
            raise OSError('content service unavailable')
        with self.assertRaisesRegex(ProviderDenied, 'alignment record unavailable'):
            await self.broker(context=lambda grant: managed,
                              record_alignment=failing).respond('trusted', self.request)
        self.assertEqual((self.calls, self.audit_events, self.chunks), ([], [], []))

        recorded = []

        def record(grant, round_number, alignment):
            recorded.append((grant['run'], round_number, deepcopy(alignment), len(self.calls)))
        self.assertEqual(await self.broker(context=lambda grant: managed,
                                           record_alignment=record).respond('trusted', self.request),
                         'completed')
        self.assertEqual(recorded, [(self.grant['run'], 1, result, 0)])
        self.assertEqual(self.audit_events[0]['metadata']['alignment'], result)

    async def test_managed_alignment_is_sent_to_model_and_recorded_as_guard_metadata(self):
        statement = {'published': True, 'version': 4, 'guidance': 'Prefer reversible decisions.'}
        context, result = managed_context(statement, self.content,
                                          subject=self.owner['subject'])
        managed = {**context, 'alignment': result}
        self.assertEqual(await self.broker(context=lambda grant: managed).respond(
            'trusted', self.request), 'completed')
        self.assertIn('Prefer reversible decisions.', self.calls[0]['messages'][0]['content'])
        metadata = self.audit_events[0]['metadata']['alignment']
        self.assertEqual(metadata['statement_version'], 4)
        self.assertEqual(metadata['decision'], 'unavailable')
        self.assertNotIn('hello', json.dumps(metadata))

    async def test_unknown_stream_holds_reservation_and_no_replay(self):
        self.raw = frame(text='partial')
        self.assertEqual(await self.broker().respond('trusted', self.request), 'unknown')
        row = self.ledger_db.execute('SELECT state,usage,charged FROM calls').fetchone()
        self.assertEqual(tuple(row), ('unknown', None, None))
        self.assertEqual(self.terminals, ['failed'])
        self.assertEqual(await self.broker().respond('trusted', self.request), 'duplicate')
        self.assertEqual(len(self.calls), 1)

    async def test_closed_request_and_missing_audit_deny_before_provider(self):
        with self.assertRaises(ProviderDenied):
            await self.broker().respond('trusted', {**self.request, 'owner': self.owner})
        with self.assertRaises(ProviderDenied):
            await self.broker(audit=lambda request: None).respond('trusted', self.request)
        self.assertEqual(self.calls, [])

    async def test_source_revocation_stops_delivery(self):
        def append(grant, sequence, text):
            self.chunks.append((sequence, text))
            self.now += 31
        self.assertEqual(await self.broker(append=append).respond('trusted', self.request), 'unknown')
        self.assertEqual(self.chunks, [(0, 'answer')])
        self.assertEqual(self.terminals, [])

    async def test_terminal_content_failure_is_not_reported_as_complete(self):
        def failed(grant, outcome):
            raise OSError('Content unavailable')
        self.assertEqual(await self.broker(finish_content=failed).respond('trusted', self.request), 'failed')
        self.assertEqual(self.ledger_db.execute('SELECT state FROM calls').fetchone()[0], 'failed')
        self.assertEqual(self.audit_events[-1]['outcome'], 'failed')

    async def test_attempt_quota_is_durable_and_denies_eleventh_effect(self):
        from .model_family import Presentation
        self.ledger.close()
        self.ledger = self.open_ledger(True, attempts=10)
        profile = TextProfileV1()
        profile.presentation = Presentation('neutral', max_rounds=8)
        for _ in range(10):
            self.grant['message'] = str(uuid4())
            self.assertEqual(await self.broker(profile=profile).respond('trusted', self.request), 'completed')
        self.ledger.close()
        self.ledger = self.open_ledger()
        self.grant['message'] = str(uuid4())
        self.assertEqual(await self.broker(profile=profile).respond('trusted', self.request), 'denied')
        self.assertEqual(len(self.calls), 10)

    async def test_cancellation_closes_pending_provider_and_records_uncertainty(self):
        from types import SimpleNamespace
        canceled = asyncio.Event()
        closed = []
        async def waiting(payload, credential):
            try:
                canceled.set()
                await asyncio.Event().wait()
                yield {}
            finally:
                closed.append(True)
        result = await self.broker(transport=SimpleNamespace(events=waiting)).respond('trusted', self.request, canceled=canceled)
        self.assertEqual(result, 'canceled')
        self.assertEqual(closed, [True])
        self.assertIsNone(self.ledger_db.execute('SELECT charged FROM calls').fetchone()[0])

    async def test_accounting_failure_still_attempts_audit_finalization(self):
        def unavailable(*args):
            raise OSError('Ledger unavailable')
        self.ledger.finish = unavailable
        with self.assertRaises(OSError):
            await self.broker().respond('trusted', self.request)
        self.assertEqual(self.audit_events[-1]['action'], 'finish')


    async def test_known_preflight_denial_records_no_token_use(self):
        from types import SimpleNamespace
        from .model_broker import ModelNotAttempted
        async def denied(payload, credential):
            raise ModelNotAttempted('Changed model digest.')
            yield {}
        outcome = await self.broker(transport=SimpleNamespace(events=denied)).respond('trusted', self.request)
        self.assertEqual(outcome, 'denied')
        self.assertEqual(self.ledger_db.execute('SELECT charged FROM calls').fetchone()[0], 0)
        self.assertEqual(self.calls, [])


class LocalTransportTests(IsolatedAsyncioTestCase):
    async def test_a_turn_waits_for_the_resident_slot_and_gives_up_only_at_the_bound(self):
        # 2026-09-18: a user's turn during the runner's round was refused by
        # the single-slot gate on the local transport; it waits now.
        from .model_broker import ModelNotAttempted

        class Gate:
            def __init__(self, busy_for, message='Platform model invocation active.'):
                self.calls, self.busy_for, self.message = 0, busy_for, message

            def acquire(self):
                self.calls += 1
                if self.calls <= self.busy_for:
                    raise ProviderDenied(self.message)
        gate = Gate(2)
        transport = ollama_transport(gate)
        await transport._acquire_gate()
        self.assertEqual(gate.calls, 3)
        rows = transport.gate_timings.rows
        self.assertEqual([row['stage'] for row in rows], ['gate_wait_started', 'gate_acquired'])
        self.assertGreaterEqual(rows[1]['monotonic'] - rows[0]['monotonic'], .5)
        with self.assertRaises(ModelNotAttempted):
            await ollama_transport(Gate(5))._acquire_gate(wait_seconds=0)
        stuck = Gate(5, 'Previous model computation requires reconciliation.')
        denied = ollama_transport(stuck)
        with self.assertRaises(ModelNotAttempted):
            await denied._acquire_gate()
        self.assertEqual(stuck.calls, 1)
        self.assertEqual([row['stage'] for row in denied.gate_timings.rows],
                         ['gate_wait_started', 'gate_wait_failed'])

    async def test_transport_closed_request_denies_arbitrary_options(self):
        from unittest.mock import AsyncMock, Mock
        from .model_broker import ModelNotAttempted

        def transport(**bounds):
            # A preflight that fails ends the turn before any request is sent.
            built = ollama_transport(Mock(), **bounds)
            built.preflight = AsyncMock(side_effect=ProviderDenied('unreachable'))
            return built
        payload, _, _ = ollama_profile().request({'instructions': 'brief', 'messages': [{'role': 'user', 'content': 'hello'}],
                                                  'tools': []})
        for request in ({**payload, 'keep_alive': 0}, {**payload, 'model': 'other'}, {**payload, 'think': True}):
            with self.assertRaises(ProviderDenied):
                await anext(transport().events(request, None))
        v2_payload, _, _ = ollama_profile().request({
            'instructions': 'Use the local tool.',
            'messages': [{'role': 'user', 'content': 'inspect'}],
            'tools': [declaration()],
        })
        with self.assertRaises(ModelNotAttempted):
            await anext(transport().events(v2_payload, None))
        interactive_payload, _, _ = interactive_profile().request({
            'instructions': 'Use the local tool.',
            'messages': [{'role': 'user', 'content': 'inspect'}],
            'tools': [declaration()],
        })
        with self.assertRaises(ModelNotAttempted):
            await anext(transport(context_tokens=65536, max_output_tokens=512).events(interactive_payload, None))
        # A transport registered with other bounds refuses the request.
        with self.assertRaises(ProviderDenied):
            await anext(transport().events(interactive_payload, None))
        hostile = (
            {**v2_payload, 'keep_alive': 0},
            {**v2_payload, 'options': {
                **v2_payload['options'], 'num_predict': 2048}},
            {**v2_payload, 'messages': v2_payload['messages'] + [{
                'role': 'assistant', 'tool_calls': [{
                    'function': {'name': 'undeclared', 'arguments': {}}}]}]},
        )
        for request in hostile:
            with self.subTest(request=request), self.assertRaises(ProviderDenied):
                await anext(transport().events(request, None))


    async def test_abandoned_or_refused_streams_drain_to_the_providers_end_and_clear_the_gate(self):
        from unittest.mock import patch, AsyncMock
        import asyncio

        def session_for(frames):
            class Response:
                status, content_type = 200, 'application/x-ndjson'
                async def __aenter__(self):
                    return self
                async def __aexit__(self, *args):
                    pass
                async def iter_chunked(self, count):
                    for raw in frames:
                        await asyncio.sleep(0)
                        yield raw
                @property
                def content(self):
                    return self
            class Session:
                async def __aenter__(self):
                    return self
                async def __aexit__(self, *args):
                    pass
                def post(self, url, **kwargs):
                    return Response()
            return Session()

        payload, _, _ = ollama_profile().request({'instructions': 'brief', 'tools': [],
                                                  'messages': [{'role': 'user', 'content': 'hello'}]})
        terminal = frame(done=True, done_reason='stop', prompt_eval_count=12, eval_count=3)
        cases = {
            'abandoned': ([frame(text='one'), frame(text='two'), terminal], None),
            'refused': ([frame(text='one'), b'{"model":"other","done":false}\n', frame(text='late'), terminal], ProviderDenied),
            'short': ([frame(text='one')], ProviderDenied),
        }
        for name, (frames, expected) in cases.items():
            with self.subTest(name=name), TemporaryDirectory() as root:
                gate = fake_host_gate(Path(root) / 'host.db', create=True)
                try:
                    transport = ollama_transport(gate, text_batch_seconds=0)
                    transport.preflight = AsyncMock()
                    with patch('workspaces.local_model.aiohttp.ClientSession', return_value=session_for(frames)):
                        stream = transport.events(payload, None)
                        first = await anext(stream)
                        self.assertEqual(first['type'], 'response.output_text.delta')
                        if name == 'abandoned':
                            await stream.aclose()  # The host stops consuming; the provider finishes.
                        else:
                            with self.assertRaises(expected):
                                async for _event in stream:
                                    pass
                        self.assertTrue(await transport.settle(timeout=5))
                    if name == 'short':
                        with self.assertRaises(ProviderDenied):
                            gate.acquire()  # Ended short of the provider's terminal: uncertain.
                    else:
                        gate.acquire()  # The provider ended its stream: computation over.
                        gate.release()
                finally:
                    gate.close()


class RegisteredModelTests(IsolatedAsyncioTestCase):
    """ADR 0076: profile, decoder and transport serve the registered model only."""

    async def test_profile_transport_and_decoder_serve_only_the_registered_model(self):
        from unittest.mock import Mock
        from .local_model import OllamaProfileV2, _validate_v2_transport_payload
        context = {'instructions': 'brief', 'messages': [{'role': 'user', 'content': 'hello'}],
                   'tools': [declaration()]}
        profile = ollama_profile(model='gemma4:26b', context_tokens=65536, max_output_tokens=1024)
        payload, _, _ = profile.request(context)
        self.assertEqual((payload['model'], payload['options']), ('gemma4:26b', {'num_ctx': 65536, 'num_predict': 1024}))
        self.assertIs(_validate_v2_transport_payload(payload, (profile, profile)), payload)
        for bad in ({**payload, 'model': 'gemma4:latest'},
                    {**payload, 'options': {'num_ctx': CAPACITY, 'num_predict': 1024}}):
            with self.subTest(bad=bad), self.assertRaises(ProviderDenied):
                _validate_v2_transport_payload(bad, (profile, profile))
        # ADR 0290 raised MAX_CONTEXT_MESSAGES to 256 (257 wire messages with the system prompt).
        from .model_protocol import MAX_CONTEXT_MESSAGES
        long_messages = [{'role': 'user' if idx % 2 == 0 else 'assistant', 'content': f'm{idx}'}
                         for idx in range(MAX_CONTEXT_MESSAGES - 1)] + [{'role': 'user', 'content': 'final'}]
        long_payload, _, _ = profile.request({'instructions': 'brief', 'messages': long_messages,
                                              'tools': [declaration()]})
        self.assertEqual(len(long_payload['messages']), MAX_CONTEXT_MESSAGES + 1)
        self.assertIs(_validate_v2_transport_payload(long_payload, (profile, profile)), long_payload)
        with self.assertRaises(ProviderDenied):
            _validate_v2_transport_payload({**long_payload, 'messages': [
                *long_payload['messages'], {'role': 'user', 'content': 'over'},
            ]}, (profile, profile))
        for model, bounds in (('', (4096, 128)), ('m', (4096, 4096)), ('m', (4096, 0)), (None, (4096, 128))):
            with self.subTest(model=model, bounds=bounds), self.assertRaises(ProviderDenied):
                OllamaProfileV2(model, version='v', context_tokens=bounds[0], max_output_tokens=bounds[1])
        # A transport registered for another model refuses the request.
        transport = ollama_transport(Mock())
        with self.assertRaises(ProviderDenied):
            await anext(transport.events(payload, None))
        with self.assertRaises(ProviderDenied):
            EndpointDecoder('')
        decoder = EndpointDecoder('gemma4:26b')
        with self.assertRaises(ProviderDenied):
            decoder.feed(json.dumps({'model': MODEL, 'done': False,
                                     'message': {'role': 'assistant', 'content': 'x'}}).encode() + b'\n')
        # OllamaDecoder maps valid prompt_eval_cached_count; OllamaTransport enables connect retry
        # and raises retryable ModelStreamSelectionDenied only for 429/5xx/Retry-After.
        with self.subTest('ollama-cache-and-non-200-retry-classification'):
            from .local_model import OllamaDecoder, OllamaTransport
            from .remote_llama import ModelStreamSelectionDenied
            self.assertTrue(OllamaTransport.retry_pre_send_connect_timeout)
            ok_raw = (json.dumps({
                'model': 'gemma4:26b', 'message': {'role': 'assistant', 'content': 'hi'},
                'done': True, 'done_reason': 'stop', 'prompt_eval_count': 100,
                'prompt_eval_cached_count': 64, 'eval_count': 5,
            }) + '\n').encode()
            self.assertEqual(OllamaDecoder('gemma4:26b', text_batch_seconds=0).feed(ok_raw)[-1]['response']['cache'],
                             {'read': 64, 'write': 0})
            bad_raw = (json.dumps({
                'model': 'gemma4:26b', 'message': {'role': 'assistant', 'content': 'hi'},
                'done': True, 'done_reason': 'stop', 'prompt_eval_count': 10,
                'prompt_eval_cached_count': 99, 'eval_count': 1,
            }) + '\n').encode()
            self.assertNotIn('cache',
                             OllamaDecoder('gemma4:26b', text_batch_seconds=0).feed(bad_raw)[-1]['response'])

            async def _status_case(status, headers=None):
                class FakeResp:
                    def __init__(self):
                        self.status = status
                        self.content_type = 'application/json'
                        self.headers = headers or {}
                    async def __aenter__(self): return self
                    async def __aexit__(self, *a): return False
                class FakeSess:
                    def __init__(self, *a, **kw): pass
                    async def __aenter__(self): return self
                    async def __aexit__(self, *a): return False
                    def post(self, *a, **kw): return FakeResp()
                async def noop_preflight(_session): return None
                with TemporaryDirectory() as directory:
                    gate = fake_host_gate(Path(directory) / 'gate.db', create=True)
                    try:
                        ep_transport = EndpointOllamaTransport(
                            ollama_endpoint(model='gemma4:26b', context_tokens=65536, max_output_tokens=1024),
                            gate=gate,
                        )
                        ep_transport.preflight = noop_preflight
                        from unittest.mock import patch
                        with patch('workspaces.local_model.aiohttp.ClientSession', FakeSess):
                            try:
                                await anext(ep_transport.events(payload, None))
                            finally:
                                await ep_transport.settle(timeout=5)
                    finally:
                        gate.close()

            for status, headers, expected_cls in (
                (429, {}, ModelStreamSelectionDenied),
                (503, {}, ModelStreamSelectionDenied),
                (400, {'Retry-After': '2'}, ModelStreamSelectionDenied),
                (400, {}, ProviderDenied),
                (401, {}, ProviderDenied),
                (403, {}, ProviderDenied),
                (404, {}, ProviderDenied),
            ):
                with self.subTest(status=status, headers=headers):
                    with self.assertRaises(expected_cls) as caught:
                        await _status_case(status, headers)
                    if expected_cls is ProviderDenied:
                        self.assertNotIsInstance(caught.exception, ModelStreamSelectionDenied)


# --- Merged from workspaces/test_delivery_checkpoint.py ---

class DeliveryCheckpointTests(IsolatedAsyncioTestCase):
    async def test_completion_precedes_prefix_and_checkpoint_contains_no_answer(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            gate = fake_host_gate(root / 'gate.db', create=True)
            self.addCleanup(gate.close)
            finished = []
            async def events(payload, credential):
                gate.acquire()
                gate.attempted()
                try:
                    yield {'type': 'response.output_text.delta', 'delta': 'synthetic private answer'}
                    yield {'type': 'response.completed', 'response': {'usage': {'input_tokens': 12, 'output_tokens': 3}}}
                    gate.terminal()
                finally:
                    gate.release()
                    finished.append(True)
            checkpoint = DeliveryCheckpoint(SimpleNamespace(events=events), gate, root, 'fixture-run')
            stream = checkpoint.events({}, None)
            prefix = await anext(stream)
            self.assertEqual(prefix['delta'], 's')
            self.assertEqual(finished, [True])
            self.assertEqual(gate.records.read_busy(), 0)
            self.assertFalse((root / 'delivery-ready.json').exists())
            pending = asyncio.create_task(anext(stream))
            await asyncio.sleep(0)
            proof = json.loads((root / 'delivery-ready.json').read_text())
            self.assertTrue(proof['provider_stream_drained'])
            self.assertNotIn('synthetic private answer', json.dumps(proof))
            self.assertFalse(pending.done())
            pending.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending
            await stream.aclose()

    async def test_truncated_response_never_exposes_prefix_or_clears_gate(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            gate = fake_host_gate(root / 'gate.db', create=True)
            self.addCleanup(gate.close)
            async def events(payload, credential):
                gate.acquire()
                gate.attempted()
                try:
                    yield {'type': 'response.output_text.delta', 'delta': 'incomplete private answer'}
                finally:
                    gate.release()
            checkpoint = DeliveryCheckpoint(SimpleNamespace(events=events), gate, root, 'fixture-run')
            with self.assertRaises(ProviderDenied):
                await anext(checkpoint.events({}, None))
            self.assertFalse((root / 'delivery-ready.json').exists())
            with self.assertRaises(ProviderDenied):
                gate.acquire()
