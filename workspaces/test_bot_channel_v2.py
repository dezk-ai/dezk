import asyncio
import base64
import hashlib
import json
from io import StringIO
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from guest.hermes.catalog import acknowledgement
from guest.hermes.tool_frames import build_tool_catalog, build_tool_result
from .bot_channel import serve_turn_v2
from .firecracker import ProviderDenied
from testing.edition_test_support import as_open_edition
from .bot_turn_loop import round_request_id
from .model_protocol import (
    MAX_FRAME_BYTES, build_terminal_event, build_text_event,
    build_tool_call_event, build_tool_result_event, build_turn_event,
)


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':')).encode() + b'\n'


DESCRIPTOR = {'schema': 1, 'revision': 'a' * 64}


def host_turn(text='admitted text', cache='opaque-cache', **values):
    """ADR 0243 slice 11: the host loop is the only turn path."""
    return build_turn_event(text, cache, catalog=DESCRIPTOR, host_driven=True, **values)


def opening(tools=()):
    """What a runner sends first: the acknowledgement, then its tool table."""
    return encoded(acknowledgement(DESCRIPTOR)) + encoded(build_tool_catalog(list(tools)))


class Writer:
    def __init__(self):
        self.data = bytearray()
        self.closed = False

    def write(self, value):
        self.data.extend(value)

    async def drain(self):
        pass

    def close(self):
        self.closed = True

    async def wait_closed(self):
        pass


class Broker:
    round_limit = 8

    def __init__(self, reader, requests, declaration):
        self.reader, self.requests, self.declaration = reader, requests, declaration
        self.calls = []

    def turn(self, channel):
        if channel != 'host-bound':
            raise ProviderDenied('Authority changed.')
        return host_turn()

    async def respond_v2(self, channel, request, *, deliver):
        if channel != 'host-bound':
            raise ProviderDenied('Authority changed.')
        self.calls.append(request)
        if len(self.calls) == 1:
            call_id = str(uuid4())
            await deliver(build_text_event(request['request'], request['round'], 'working'))
            await deliver(build_tool_call_event(
                request['request'], request['round'], call_id, 'terminal.run',
                {'command': 'pwd'}, declared_tools=[self.declaration]))
            self.reader.feed_data(encoded(build_tool_result(call_id, 'guest output')))
            return build_terminal_event(
                request['request'], request['round'], 'tool_results_required',
                {'input_tokens': 4, 'output_tokens': 2})
        await deliver(build_text_event(request['request'], request['round'], 'done'))
        return build_terminal_event(
            request['request'], request['round'], 'completed',
            {'input_tokens': 6, 'output_tokens': 1})


class BotChannelV2Tests(IsolatedAsyncioTestCase):
    async def test_catalog_version_mismatch_refuses_before_inference(self):
        reader, writer = asyncio.StreamReader(), Writer()
        broker = Broker(reader, [], {})
        broker.turn = lambda _: build_turn_event('synthetic', 'cache', catalog={
            'schema': 1, 'revision': 'a' * 64})
        reader.feed_data(encoded({'operation': 'catalog.ready', 'schema': 1, 'revision': 'b' * 64}))
        with self.assertRaisesRegex(ProviderDenied, 'catalog-version-mismatch') as caught:
            await serve_turn_v2(reader, writer, broker, 'host-bound')
        self.assertEqual(caught.exception.diagnostic['code'], 'catalog-version-mismatch')
        self.assertEqual(broker.calls, [])
        self.assertTrue(writer.closed)

    async def test_a_late_catalog_acknowledgement_waits_for_the_guest_readiness_budget(self):
        from . import bot_channel
        from .observations import ObservationLedger
        import inspect
        budget = inspect.signature(ObservationLedger.admit).parameters['readiness_budget'].default
        self.assertGreaterEqual(bot_channel.CATALOG_READY_SECONDS, budget)
        reader, writer = asyncio.StreamReader(), Writer()
        broker = Broker(reader, [], {})
        broker.turn = lambda _: build_turn_event('synthetic', 'cache', catalog={
            'schema': 1, 'revision': 'a' * 64})
        with patch.object(bot_channel, 'CATALOG_READY_SECONDS', 0.05), \
                self.assertRaisesRegex(ProviderDenied, 'catalog-version-mismatch'):
            await serve_turn_v2(reader, writer, broker, 'host-bound')
        self.assertEqual(broker.calls, [])

    def setUp(self):
        self.declaration = {'type': 'function', 'function': {
            'name': 'terminal.run', 'parameters': {'type': 'object', 'properties': {
                'command': {'type': 'string'}}, 'required': ['command'],
                'additionalProperties': False}}}
        self.first = {'operation': 'model.respond', 'schema': 2,
                      'request': str(uuid4()), 'round': 1,
                      'segment': [], 'tools': [self.declaration]}
        self.second = {'operation': 'model.respond', 'schema': 2,
                       'request': str(uuid4()), 'round': 2,
                       'segment': [], 'tools': []}
        self.opening = opening([self.declaration])

    async def serve(self, initial, broker=None):
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(initial)
        broker = broker or Broker(reader, [self.first, self.second], self.declaration)
        return reader, writer, broker, await serve_turn_v2(
            reader, writer, broker, 'host-bound')


    async def test_file_show_frames_reach_the_shown_file_step(self):
        """File delivery and image inspection accept their coalesced copy frames."""
        for tool in ('file.show', 'vision_analyze'):
            for wrapped in (False, True):
                with self.subTest(tool=tool, wrapped=wrapped):
                    transfer, call_id = str(uuid4()), str(uuid4())
                    data = b'<h1>report</h1>'
                    args = ({'image_url': 'Desktop/chart.png', 'question': 'Check the chart'}
                            if tool == 'vision_analyze' else {'path': 'Desktop/report.html'})
                    wire_name = 'tool_call' if wrapped else tool
                    wire_args = {'calls': [{'name': tool, 'arguments': args}]} if wrapped else args
                    first = {'request': round_request_id('show-cache', 1)}
                    common = {'schema': 1, 'request': first['request'], 'round': 1, 'call_id': call_id}
                    frames = [
                        {'operation': 'tool.call', **common, 'name': wire_name, 'arguments': wire_args},
                        {'operation': 'tool.copy.begin', **common, 'transfer': transfer,
                         'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()},
                        {'operation': 'tool.copy.chunk', **common, 'transfer': transfer, 'offset': 0,
                         'data': base64.b64encode(data).decode(), 'sha256': hashlib.sha256(data).hexdigest()},
                        # A deck's slides follow its bytes in the same copy.
                        *([{'operation': 'tool.copy.slides_begin', **common, 'transfer': transfer,
                            'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()},
                           {'operation': 'tool.copy.slides_chunk', **common, 'transfer': transfer, 'offset': 0,
                            'data': base64.b64encode(data).decode(), 'sha256': hashlib.sha256(data).hexdigest()}]
                          if tool == 'file.show' else []),
                        {'operation': 'tool.copy.finish', **common, 'transfer': transfer},
                        build_tool_result(call_id, 'shown'),
                    ]

                    class ShowBroker:
                        round_limit = 8
                        host_tools = {wire_name: {'declaration': {}, 'execute': None}}
                        runner_host_calls = True
                        steps = []
                        rounds = 0
                        _call_id = call_id
                        _wire_name = wire_name
                        _wire_args = wire_args
                        _data = data
                        _first = first
                        _frames = frames

                        def __init__(self, stream):
                            self._reader = stream

                        def turn(self, channel):
                            return host_turn('show file', 'show-cache')

                        async def respond_v2(self, channel, request, *, deliver):
                            self.rounds += 1
                            if self.rounds == 1:
                                await deliver(build_tool_call_event(
                                    request['request'], 1, self._call_id, self._wire_name, self._wire_args,
                                    declared_tools=[self._wire_name]))
                                self._reader.feed_data(b''.join(encoded(frame) for frame in self._frames))
                                return build_terminal_event(request['request'], 1, 'tool_results_required')
                            return build_terminal_event(request['request'], 2, 'completed')

                        def file_show_step(self, channel, request, stage, payload):
                            assert channel == 'host-bound'
                            assert request['call_id'] == self._call_id
                            assert request['name'] == self._wire_name and request['arguments'] == self._wire_args
                            self.steps.append(stage)
                            return ({'final': False, 'next_offset': 0} if stage in ('begin', 'slides_begin') else
                                    {'final': False, 'next_offset': len(self._data)} if stage in ('chunk', 'slides_chunk')
                                    else {'final': True})

                        def guest_file_step(self, channel, request, stage, payload, method):
                            raise AssertionError('file.show reached the workstation copy step')

                        def call_tool(self, channel, request):
                            return build_tool_result_event(self._first['request'], 1, self._call_id, self._wire_name,
                                                           '{"outcome":"shown"}',
                                                           observed_calls=[(self._call_id, self._wire_name)])

                    reader, writer = asyncio.StreamReader(), Writer()
                    reader.feed_data(opening())
                    broker = ShowBroker(reader)
                    self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound'), 'completed')
                    self.assertEqual(broker.steps, ['begin', 'chunk', *(('slides_begin', 'slides_chunk')
                                                                         if tool == 'file.show' else ()), 'finish'])

    def device_frame_turn(self):
        """``(reader, writer, broker, TurnBroker)``: a turn whose guest sends a device file frame after its tool call
        (the open channel reads no device frame)."""
        call_id = str(uuid4())
        args = {'grant': str(uuid4()), 'path': 'logs/starter.log', 'destination': 'starter.log'}
        first = {'request': round_request_id('copy-cache', 1)}
        common = {'schema': 1, 'request': first['request'], 'round': 1, 'call_id': call_id}
        frames = [
            {'operation': 'tool.call', **common, 'name': 'device.file.copy_from', 'arguments': args},
            {'operation': 'tool.copy_from.begin', **common, 'transfer': str(uuid4())}]

        class TurnBroker:
            round_limit = 8
            host_tools = {'device.file.copy_from': {'declaration': {}, 'execute': None}}
            steps = []
            rounds = 0

            def turn(self, channel):
                return host_turn('copy file', 'copy-cache')

            async def respond_v2(self, channel, request, *, deliver):
                self.rounds += 1
                if self.rounds == 1:
                    await deliver(build_tool_call_event(
                        request['request'], 1, call_id, 'device.file.copy_from', args,
                        declared_tools=['device.file.copy_from']))
                    reader.feed_data(b''.join(encoded(frame) for frame in frames))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                return build_terminal_event(request['request'], 2, 'completed')

        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening())
        return reader, writer, TurnBroker(), TurnBroker

    async def test_a_device_frame_is_refused_and_room_skill_frames_stay_outside_the_model_result(self):
        reader, writer, broker, TurnBroker = self.device_frame_turn()
        transfer = str(uuid4())
        with as_open_edition():
            # docs/editions.md: the open channel reads no device frame.
            with self.assertRaisesRegex(ProviderDenied, 'Guest request framing denied.'):
                await serve_turn_v2(reader, writer, broker, 'host-bound')
        self.assertEqual(broker.steps, [])
        # ADR 0292: room.skill.run pulls its bundle and streams its output in its own closed frames,
        # and only the summary from call_tool reaches the record.
        call_id, bundle, output = str(uuid4()), b'{"code":"x"}', b'{"files":{}}'
        first = {'request': round_request_id('room-cache', 1)}
        common = {'schema': 1, 'request': first['request'], 'round': 1, 'call_id': call_id}
        frames = [
            {'operation': 'tool.call', **common, 'name': 'room.skill.run', 'arguments': {'skill': 's', 'helper': 'h.py'}},
            {'operation': 'tool.room_skill.begin', **common, 'transfer': transfer},
            {'operation': 'tool.room_skill.chunk', **common, 'transfer': transfer, 'offset': 0, 'limit': len(bundle)},
            {'operation': 'tool.room_skill.output', **common, 'transfer': transfer, 'size': len(output),
             'sha256': hashlib.sha256(output).hexdigest()},
            {'operation': 'tool.room_skill.output_chunk', **common, 'transfer': transfer, 'offset': 0,
             'data': base64.b64encode(output).decode(), 'sha256': hashlib.sha256(output).hexdigest()},
            {'operation': 'tool.room_skill.finish', **common, 'transfer': transfer},
            build_tool_result(call_id, 'ran')]

        class RoomBroker(TurnBroker):
            host_tools = {'room.skill.run': {'declaration': {}, 'execute': None}}
            steps = []
            rounds = 0

            def turn(self, channel):
                return host_turn('run crm', 'room-cache')

            async def respond_v2(self, channel, request, *, deliver):
                self.rounds += 1
                if self.rounds == 1:
                    await deliver(build_tool_call_event(request['request'], 1, call_id, 'room.skill.run',
                                                        {'skill': 's', 'helper': 'h.py'}, declared_tools=['room.skill.run']))
                    reader.feed_data(b''.join(encoded(frame) for frame in frames))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                return build_terminal_event(request['request'], 2, 'completed')

            def room_skill_step(self, channel, request, stage, payload):
                self.steps.append(stage)
                return ({'final': False, 'transfer': transfer, 'size': len(bundle),
                         'sha256': hashlib.sha256(bundle).hexdigest()} if stage == 'begin' else
                        {'final': False, 'transfer': transfer, 'offset': 0, 'data': base64.b64encode(bundle).decode(),
                         'sha256': hashlib.sha256(bundle).hexdigest(), 'eof': True} if stage == 'chunk' else
                        {'final': False, 'next_offset': 0 if stage == 'output' else len(output)}
                        if stage in ('output', 'output_chunk') else {'final': True})

            def call_tool(self, channel, request):
                return build_tool_result_event(first['request'], 1, call_id, 'room.skill.run', '{"saved_with_answer":[]}',
                                               observed_calls=[(call_id, 'room.skill.run')])

        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening())
        broker = RoomBroker()
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound'), 'completed')
        self.assertEqual(broker.steps, ['begin', 'chunk', 'output', 'output_chunk', 'finish'])
        delivered = [json.loads(line) for line in writer.data.splitlines()]
        self.assertEqual([item['operation'] for item in delivered if item.get('operation', '').startswith('tool.room_skill.')],
                         ['tool.room_skill.meta', 'tool.room_skill.data', 'tool.room_skill.ack', 'tool.room_skill.ack'])
        # A frame of another call, or with a field it does not take, ends the turn.
        bad = [{**frames[0]}, {**frames[1], 'extra': 1}]
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening())
        frames[:] = bad
        with self.assertRaises(ProviderDenied):
            await serve_turn_v2(reader, writer, RoomBroker(), 'host-bound')


    async def result_file_turn(self, guest_frames, data=b'[{"iid":1}]' * 250000):
        """ADR 0129: a staged MCP read offered whole to the guest."""
        transfer, call_id = str(uuid4()), str(uuid4())
        name = 'connector.docs.search'
        first = {'request': round_request_id('read-cache', 1)}
        common = {'schema': 1, 'request': first['request'], 'round': 1, 'call_id': call_id}
        frames = [{'operation': 'tool.call', **common, 'name': name, 'arguments': {}, 'result_files': 1},
                  *[{**common, **frame} for frame in guest_frames(transfer, len(data))],
                  build_tool_result(call_id, 'read')]

        class FileBroker:
            round_limit = 8
            host_tools = {name: {'declaration': {}, 'execute': None}}
            finished = []
            rounds = 0

            def turn(self, channel):
                return host_turn('read', 'read-cache')

            async def respond_v2(self, channel, request, *, deliver):
                self.rounds += 1
                if self.rounds == 1:
                    await deliver(build_tool_call_event(request['request'], 1, call_id, name, {},
                                                        declared_tools=[name]))
                    reader.feed_data(b''.join(encoded(frame) for frame in frames))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                return build_terminal_event(request['request'], 2, 'completed')

            def stage_tool_call(self, channel, request):
                return {'type': 'staged', 'result_file': {'name': 'docs-search-1.json', 'data': data}}

            def finish_tool_call(self, channel, request, staged, saved=None):
                self.finished.append(saved)
                return build_tool_result_event(first['request'], 1, call_id, name, '{"outcome":"read"}',
                                               observed_calls=[(call_id, name)])

        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening())
        broker = FileBroker()
        with patch('workspaces.bot_channel.uuid4', return_value=transfer):
            outcome = await serve_turn_v2(reader, writer, broker, 'host-bound')
        delivered = [json.loads(line) for line in writer.data.splitlines()]
        return outcome, broker.finished, delivered, data

    async def test_a_truncated_read_is_offered_whole_and_pulled_in_pieces(self):
        chunk = 1024 * 1024

        def frames(transfer, size):
            pieces = [{'operation': 'tool.result_file.chunk', 'transfer': transfer, 'offset': offset,
                       'limit': min(chunk, size - offset)} for offset in range(0, size, chunk)]
            return [*pieces, {'operation': 'tool.result_file.finish', 'transfer': transfer}]
        outcome, finished, delivered, data = await self.result_file_turn(frames)
        self.assertEqual((outcome, finished), ('completed', ['connector-results/docs-search-1.json']))
        offer = next(item for item in delivered if item.get('operation') == 'tool.result_file.offer')
        self.assertEqual((offer['size'], offer['sha256']), (len(data), hashlib.sha256(data).hexdigest()))
        pieces = [item for item in delivered if item.get('operation') == 'tool.result_file.data']
        self.assertGreater(len(pieces), 1)
        self.assertEqual(b''.join(base64.b64decode(item['data']) for item in pieces), data)
        self.assertEqual([item['eof'] for item in pieces], [False] * (len(pieces) - 1) + [True])

    async def test_a_guest_that_cannot_save_gets_the_preview_only(self):
        for reason in ('destination-exists', 'destination-unavailable', 'write-failed'):
            with self.subTest(reason=reason):
                outcome, finished, _, _ = await self.result_file_turn(
                    lambda transfer, size, *, _reason=reason: [{'operation': 'tool.result_file.error', 'reason': _reason}])
                self.assertEqual((outcome, finished[-1]), ('completed', False))


    async def test_out_of_order_or_oversized_pieces_end_the_channel(self):
        for chunk in ({'offset': 5, 'limit': 10}, {'offset': 0, 'limit': 2 * 1024 * 1024}):
            with self.subTest(chunk=chunk), self.assertRaisesRegex(ProviderDenied, 'Invalid guest result file chunk'):
                await self.result_file_turn(lambda transfer, size, *, _chunk=chunk: [
                    {'operation': 'tool.result_file.chunk', 'transfer': transfer, **_chunk}])


    async def test_company_plugin_frames_follow_the_turn_in_order(self):
        # ADR 0096: one frame of files per offered plugin, right after the turn.
        from .model_protocol import build_plugin_frame, plugin_files_digest
        files = {'plugin.yaml': 'name: hooks\n', '__init__.py': 'def register(ctx):\n    pass\n'}
        entry = {'name': 'hooks', 'revision': 2, 'digest': plugin_files_digest(files), 'tools': [],
                 'hooks': ['post_tool_call']}

        class PluginBroker(Broker):
            frames = [build_plugin_frame(entry, files)]

            def turn(self, channel):
                return host_turn(plugins=[entry])

            def plugin_frames(self):
                return list(self.frames)

        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(self.opening)
        broker = PluginBroker(reader, [self.first, self.second], self.declaration)
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound'), 'completed')
        events = [json.loads(line) for line in writer.data.splitlines()]
        self.assertEqual([event['operation'] for event in events[:3]], ['turn', 'plugin', 'tool.run'])
        self.assertEqual(events[1]['files'], files)
        broker.frames = []
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(self.opening)
        with self.assertRaisesRegex(ProviderDenied, 'plugin frames conflict'):
            await serve_turn_v2(reader, writer, broker, 'host-bound')


    async def test_noncontinuation_terminal_does_not_read_another_request(self):
        class Complete(Broker):
            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                return build_terminal_event(request['request'], request['round'], 'completed')
        reader = asyncio.StreamReader()
        broker = Complete(reader, [self.first, self.second], self.declaration)
        _, writer, broker, outcome = await self.serve(self.opening, broker=broker)
        self.assertEqual(outcome, 'completed')
        self.assertEqual(len(broker.calls), 1)
        self.assertTrue(writer.closed)
        # ADR 0243 slice 11: a computer with no runner fails closed, and no model round runs.
        reader = asyncio.StreamReader()
        broker = Complete(reader, [self.first, self.second], self.declaration)
        broker.turn = lambda _channel: build_turn_event('admitted text', 'opaque-cache')
        with self.assertRaisesRegex(ProviderDenied, 'needs the current image'):
            await self.serve(self.opening, broker=broker)
        self.assertEqual(broker.calls, [])

    async def test_missing_newline_extra_bytes_and_oversize_deny_before_response(self):
        catalog = encoded(build_tool_catalog([self.declaration]))
        cases = (
            catalog[:-1],
            catalog[:-1] + b'x\n',
            b' ' * (MAX_FRAME_BYTES + 1) + b'\n',
            catalog + encoded(self.second),
        )
        for initial in cases:
            reader, writer = asyncio.StreamReader(), Writer()
            reader.feed_data(encoded(acknowledgement(DESCRIPTOR)) + initial)
            reader.feed_eof()
            broker = Broker(reader, [self.first, self.second], self.declaration)
            with self.subTest(size=len(initial)), self.assertRaises(ProviderDenied) as caught:
                await serve_turn_v2(reader, writer, broker, 'host-bound')
            self.assertNotIn('current image', str(caught.exception))
            self.assertEqual(broker.calls, [])
            self.assertTrue(writer.closed)

    async def test_identity_free_observations_are_consumed_and_host_bound(self):
        initial = {'operation': 'model.observation', 'schema': 2, 'round': 1,
                   'sequence': 1, 'sensor_started_at': 1000.0,
                   'observations': [{'kind': 'sensor', 'at': 1001.0,
                                     'detail': 'model round requested'}]}
        final = {'operation': 'model.observation', 'schema': 2, 'round': 1,
                 'sequence': 2, 'sensor_started_at': 1000.0,
                 'observations': [{'kind': 'exit', 'at': 1002.0,
                                   'detail': 'worker turn stopped'}]}

        class Observed(Broker):
            records = []
            stopped = []

            def begin_observations(inner, channel):
                self.assertEqual(channel, 'host-bound')
                return {'generation': 7, 'run': str(uuid4()), 'next_sequence': 1}

            def record_observation(inner, binding, report):
                self.assertNotIn('generation', report)
                self.assertNotIn('run', report)
                inner.records.append((binding, report))
                return report['sequence']

            def stop_observations(inner, binding, **values):
                inner.stopped.append((binding, values))

            async def respond_v2(inner, channel, request, *, deliver):
                inner.calls.append(request)
                inner.reader.feed_data(encoded(final))
                return build_terminal_event(request['request'], request['round'], 'completed')

        reader, writer = asyncio.StreamReader(limit=MAX_FRAME_BYTES + 1), Writer()
        reader.feed_data(encoded(acknowledgement(DESCRIPTOR)) + encoded(initial)
                         + encoded(build_tool_catalog([self.declaration])))
        broker = Observed(reader, [self.first], self.declaration)
        outcome = await serve_turn_v2(reader, writer, broker, 'host-bound')
        self.assertEqual(outcome, 'completed')
        self.assertEqual([report['sequence'] for _binding, report in broker.records], [1, 2])
        self.assertEqual(broker.stopped[0][1], {
            'final_sequence': 2, 'channel_lost': False, 'fence_outcome': 'completed'})


    async def test_a_host_table_call_and_its_result_are_delivered_without_a_guest_declaration(self):
        class HostToolBroker(Broker):
            host_tools = {'connector.mail.search': {'declaration': {}, 'execute': None}}

            async def respond_v2(inner, channel, request, *, deliver):
                inner.calls.append(request)
                if len(inner.calls) == 1:
                    call_id = str(uuid4())
                    await deliver(build_tool_call_event(
                        request['request'], request['round'], call_id, 'connector.mail.search',
                        {'query': 'newer_than:3d'}, declared_tools=['connector.mail.search']))
                    await deliver(build_tool_result_event(
                        request['request'], request['round'], call_id, 'connector.mail.search',
                        '{"untrusted": true}', observed_calls=[(call_id, 'connector.mail.search')]))
                    return build_terminal_event(request['request'], request['round'],
                                                'tool_results_required', {'input_tokens': 4, 'output_tokens': 2})
                await deliver(build_text_event(request['request'], request['round'], 'done'))
                return build_terminal_event(request['request'], request['round'], 'completed',
                                            {'input_tokens': 6, 'output_tokens': 1})
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening())
        broker = HostToolBroker(reader, [], self.declaration)
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound'), 'completed')
        # The result is already in the round, so the call does not reach the guest.
        self.assertEqual([request['round'] for request in broker.calls], [1, 2])
        self.assertEqual([json.loads(line)['operation'] for line in writer.data.splitlines()], ['turn', 'turn.close'])
        # ADR 0263: an MCP read is a stub in the turn's table and a host tool too. It counts once.
        both = {**self.declaration, 'function': {**self.declaration['function'], 'name': 'connector.mail.search'}}
        again_reader, again_writer = asyncio.StreamReader(), Writer()
        again_reader.feed_data(opening([both]))
        self.assertEqual(await serve_turn_v2(again_reader, again_writer, HostToolBroker(
            again_reader, [], self.declaration), 'host-bound'), 'completed')
        # A name in neither table is still refused.
        class Undeclared(HostToolBroker):
            async def respond_v2(inner, channel, request, *, deliver):
                await deliver(build_tool_call_event(
                    request['request'], request['round'], str(uuid4()), 'connector.drive.read',
                    {'file_id': 'f'}, declared_tools=['connector.drive.read']))
                return build_terminal_event(request['request'], request['round'], 'completed')
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening())
        with self.assertRaises(ProviderDenied):
            await serve_turn_v2(reader, writer, Undeclared(reader, [], self.declaration), 'host-bound')

    async def test_a_guest_called_host_tool_is_served_between_rounds(self):
        """The runner passes the call to the host during the tool; the host answers, then the next round runs."""
        declaration = {'type': 'function', 'function': {'name': 'connector.mail.search', 'parameters': {
            'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query'],
            'additionalProperties': False}}}
        call_id = str(uuid4())
        tool_call = {'operation': 'tool.call', 'schema': 1, 'request': round_request_id('opaque-cache', 1), 'round': 1,
                     'call_id': call_id, 'name': 'connector.mail.search', 'arguments': {'query': 'newer_than:3d'}}

        class GuestCalledBroker(Broker):
            host_tools = {'connector.mail.search': {'declaration': declaration, 'execute': None,
                                                     'execution': 'guest-called'}}
            served = []

            async def respond_v2(inner, channel, request, *, deliver):
                inner.calls.append(request)
                if len(inner.calls) == 1:
                    await deliver(build_tool_call_event(
                        request['request'], request['round'], call_id, 'connector.mail.search',
                        {'query': 'newer_than:3d'}, declared_tools=['connector.mail.search']))
                    inner.reader.feed_data(encoded(tool_call))
                    return build_terminal_event(request['request'], request['round'],
                                                'tool_results_required', {'input_tokens': 4, 'output_tokens': 2})
                await deliver(build_text_event(request['request'], request['round'], 'done'))
                return build_terminal_event(request['request'], request['round'], 'completed',
                                            {'input_tokens': 6, 'output_tokens': 1})

            def call_tool(inner, channel, request):
                if channel != 'host-bound':
                    raise ProviderDenied('Authority changed.')
                inner.served.append(request)
                inner.reader.feed_data(encoded(build_tool_result(call_id, 'through the runner')))
                return build_tool_result_event(
                    request['request'], request['round'], request['call_id'], request['name'],
                    '{"untrusted": true}', observed_calls=[(call_id, 'connector.mail.search')])

        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening([declaration]))
        broker = GuestCalledBroker(reader, [], self.declaration)
        outcome = await serve_turn_v2(reader, writer, broker, 'host-bound')
        self.assertEqual(outcome, 'completed')
        events = [json.loads(line) for line in writer.data.splitlines()]
        self.assertNotIn('host_tools', events[0])  # A turn takes its tools from the catalog.
        self.assertEqual([event.get('type', event.get('operation')) for event in events[1:]],
                         ['tool.run', 'tool_result', 'turn.close'])
        self.assertEqual(broker.served, [tool_call])
        self.assertEqual([request['round'] for request in broker.calls], [1, 2])
        # A tool call naming another round or request is refused before the broker sees it,
        # and a second result for the same call is refused after it.
        for change in ({'round': 2}, {'request': str(uuid4())}):
            class Stray(GuestCalledBroker):
                served = []
                _change = change
                async def respond_v2(inner, channel, request, *, deliver):
                    await deliver(build_tool_call_event(
                        request['request'], request['round'], call_id, 'connector.mail.search',
                        {'query': 'newer_than:3d'}, declared_tools=['connector.mail.search']))
                    inner.reader.feed_data(encoded({**tool_call, **inner._change}))
                    return build_terminal_event(request['request'], request['round'], 'tool_results_required')
            reader, writer = asyncio.StreamReader(), Writer()
            reader.feed_data(opening([declaration]))
            with self.subTest(change=change), self.assertRaisesRegex(ProviderDenied, 'conflicts with its round'):
                await serve_turn_v2(reader, writer, Stray(reader, [], self.declaration), 'host-bound')
            self.assertEqual(Stray.served, [])

        class Repeated(GuestCalledBroker):
            served = []
            def call_tool(inner, channel, request):
                inner.served.append(request)
                inner.reader.feed_data(encoded(tool_call))
                return build_tool_result_event(
                    request['request'], request['round'], request['call_id'], request['name'],
                    '{"untrusted": true}', observed_calls=[(call_id, 'connector.mail.search')])
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening([declaration]))
        with self.assertRaisesRegex(ProviderDenied, 'Repeated model tool result'):
            await serve_turn_v2(reader, writer, Repeated(reader, [], self.declaration), 'host-bound')
        self.assertEqual(len(Repeated.served), 2)

        # ADR 0243 section 7: a delegated child's round runs under its own request and round, and
        # an event under another request ends the channel. ADR 0230 slice 9b: the child's host
        # tool call goes to the child's own broker.
        from guest.hermes.protocol import DELEGATE_TASK, DELEGATE_TASK_HOST_TOOLS_DECLARATION
        child_call, bridged = str(uuid4()), {'name': 'connector.example', 'arguments': {}}

        class ChildBroker:
            round_limit = 8
            host_tools = {'tool_call': {}, 'mcp__docs__search': {}}
            served = []

            def call_tool(inner, channel, request):
                inner.served.append(request)
                return build_tool_result_event(request['request'], 2, child_call, Delegating.child_tool,
                                               '{"read": true}', observed_calls=[(child_call, Delegating.child_tool)])

        class Delegating(Broker):
            frames = []
            child_tool = 'tool_call'
            _delegations = {(call_id, 0): {'broker': ChildBroker()}}

            def host_mcp_tool(inner, name):
                return name == 'mcp__docs__search'

            def delegated_tool_broker(inner, channel, frame):
                inner.frames.append(frame)
                return inner._delegations[(frame['call_id'], frame['task'])]['broker']

            async def respond_delegated(inner, channel, frame, *, deliver):
                inner.frames.append(frame)
                request = frame['respond']
                if request['round'] == 2:
                    await deliver(build_tool_call_event(
                        request['request'], 2, child_call, inner.child_tool,
                        bridged if inner.child_tool == 'tool_call' else {}, declared_tools=[inner.child_tool]))
                    return build_terminal_event(request['request'], 2, 'tool_results_required')
                await deliver(build_text_event(request['request'] if inner.matching else str(uuid4()),
                                               request['round'], 'child summary'))
                return build_terminal_event(request['request'], request['round'], 'completed')

            async def respond_v2(inner, channel, request, *, deliver):
                inner.calls.append(request)
                if len(inner.calls) == 1:
                    await deliver(build_tool_call_event(request['request'], 1, call_id, DELEGATE_TASK,
                                                        {'tasks': [{'goal': 'look'}]},
                                                        declared_tools=[DELEGATE_TASK_HOST_TOOLS_DECLARATION]))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                return build_terminal_event(request['request'], request['round'], 'completed')
        Delegating.matching = True
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening([DELEGATE_TASK_HOST_TOOLS_DECLARATION]))
        broker = Delegating(reader, [], self.declaration)
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound'), 'completed')
        self.assertEqual([(frame['operation'], frame.get('respond', frame.get('call'))['round'])
                          for frame in broker.frames],
                         [('model.delegate', 2), ('tool.delegate', 2), ('model.delegate', 3)])
        self.assertEqual([(call['name'], call['round']) for call in ChildBroker.served], [('tool_call', 2)])
        self.assertEqual([request['round'] for request in broker.calls], [1, 4])
        # ADR 0263: a remote MCP tool that the child calls by name runs on the host, not on the computer.
        Delegating.child_tool, Delegating.frames = 'mcp__docs__search', []
        ChildBroker.served.clear()
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening([DELEGATE_TASK_HOST_TOOLS_DECLARATION]))
        broker = Delegating(reader, [], self.declaration)
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound'), 'completed')
        self.assertEqual([call['name'] for call in ChildBroker.served], ['mcp__docs__search'])
        Delegating.child_tool = 'tool_call'
        Delegating.matching = False
        Delegating.frames = []
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(opening([DELEGATE_TASK_HOST_TOOLS_DECLARATION]))
        with self.assertRaisesRegex(ProviderDenied, 'delegated round'):
            await serve_turn_v2(reader, writer, Delegating(reader, [], self.declaration), 'host-bound')

    async def test_mismatched_or_terminal_callback_event_denies(self):
        for changed in ('request', 'terminal'):
            class Hostile(Broker):
                _changed = changed
                async def respond_v2(inner, channel, request, *, deliver):
                    event = (build_terminal_event(request['request'], request['round'], 'completed')
                             if inner._changed == 'terminal' else
                             build_text_event(str(uuid4()), request['round'], 'wrong request'))
                    await deliver(event)
                    return build_terminal_event(request['request'], request['round'], 'completed')
            reader, writer = asyncio.StreamReader(), Writer()
            reader.feed_data(self.opening)
            broker = Hostile(reader, [self.first, self.second], self.declaration)
            with self.subTest(changed=changed), self.assertRaisesRegex(ProviderDenied, 'Model event conflicts'):
                await serve_turn_v2(reader, writer, broker, 'host-bound')
            self.assertTrue(writer.closed)

    async def test_a_host_driven_turn_runs_the_loop_on_the_host(self):
        """ADR 0243 section 1: the same requests as a guest's, with the guest running one tool."""
        from guest.hermes.catalog import BRIDGE_DECLARATIONS, acknowledgement
        from guest.hermes.protocol import LOCAL_TOOL_DECLARATIONS
        from guest.hermes.tool_frames import TURN_CLOSE, build_tool_catalog, build_tool_result
        from .bot_turn_loop import round_request_id
        descriptor = {'schema': 1, 'revision': 'a' * 64}
        terminal = next(item for item in LOCAL_TOOL_DECLARATIONS if item['function']['name'] == 'terminal')

        class Driven(Broker):
            host_tools = ()

            def __init__(self, reader, *, wrong_result=False, output='guest output'):
                super().__init__(reader, [], terminal)
                self.wrong_result, self.output = wrong_result, output
                self.host_calls = []

            def turn(self, channel):
                return build_turn_event('admitted text', 'opaque-cache', catalog=descriptor, host_driven=True)

            def call_programmatic_read(self, channel, frame):
                self.reader.feed_data(encoded(build_tool_result(
                    str(uuid4()) if self.wrong_result else self.call_id, self.output)))
                return {'operation': 'tool.read.result', 'name': frame['name']}

            def call_tool(self, channel, frame):
                self.host_calls.append(frame)
                return build_tool_result_event(frame['request'], frame['round'], frame['call_id'], frame['name'],
                                               'host output', observed_calls=[(frame['call_id'], frame['name'])])

            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                if request['round'] == 1:
                    call_id = str(uuid4())
                    self.call_id = call_id
                    await deliver(build_tool_call_event(
                        request['request'], 1, call_id, 'terminal', {'command': 'pwd'},
                        declared_tools=[terminal]))
                    # A call of the tool search bridge stays on the host (live run, 2026-11-04).
                    self.bridged_id = str(uuid4())
                    await deliver(build_tool_call_event(
                        request['request'], 1, self.bridged_id, 'tool_call',
                        {'calls': [{'name': 'catalog_skills.view', 'arguments': {}}]},
                        declared_tools=[terminal, BRIDGE_DECLARATIONS[2]], observed_call_ids=[call_id]))
                    # A programmatic read, then the result, while the tool runs on the guest.
                    self.reader.feed_data(encoded({'operation': 'tool.read', 'schema': 1, 'request': request['request'],
                                                   'round': 1, 'name': 'host.read'}))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                await deliver(build_text_event(request['request'], request['round'], 'done'))
                return build_terminal_event(request['request'], request['round'], 'completed')

        def turn(*, wrong_result=False, output='guest output'):
            reader, writer = asyncio.StreamReader(), Writer()
            reader.feed_data(encoded(acknowledgement(descriptor))
                             + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
            return reader, writer, Driven(reader, wrong_result=wrong_result, output=output)

        reader, writer, broker = turn()
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2), 'completed')
        first, second = broker.calls
        self.assertEqual((first['operation'], first['schema'], first['round'], second['round']),
                         ('model.respond', 2, 1, 2))
        self.assertEqual(first['request'], round_request_id('opaque-cache', 1))
        self.assertEqual(first['tools'], [*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])
        self.assertEqual([item['call_id'] for item in broker.host_calls], [broker.bridged_id])
        self.assertEqual(first['tools'], second['tools'])
        self.assertEqual(second['segment'], [{'role': 'tool', 'tool_call_id': broker.call_id, 'name': 'terminal',
                                              'content': 'guest output'}])
        frames = [json.loads(line) for line in bytes(writer.data).splitlines()]
        self.assertEqual([item['operation'] for item in frames],
                         ['turn', 'tool.run', 'tool.read.result', 'turn.close'])
        # A guest result up to 32 KiB passes uncut; one over MAX_RECORD_BYTES reaches the next round cut,
        # with a note, and the turn goes on.
        from .model_protocol import MAX_RECORD_BYTES, validate_text
        _reader, _writer, medium = turn(output='\u00e9' * 10000)
        self.assertEqual(await serve_turn_v2(_reader, _writer, medium, 'host-bound', turn_seconds=2), 'completed')
        self.assertEqual(medium.calls[1]['segment'][0]['content'], '\u00e9' * 10000)
        oversize = '\u00e9' * (MAX_RECORD_BYTES // 2 + 2000)
        _reader, _writer, large = turn(output=oversize)
        self.assertEqual(await serve_turn_v2(_reader, _writer, large, 'host-bound', turn_seconds=2), 'completed')
        content = large.calls[1]['segment'][0]['content']
        self.assertEqual(validate_text(content), content)
        self.assertTrue(content.startswith('\u00e9' * 100))
        self.assertIn(f'[cut: the terminal result was {len(oversize.encode()) // 1024} KiB', content)
        self.assertEqual(frames[0]['driver'], 'host')
        self.assertEqual((frames[1]['call_id'], frames[1]['arguments']), (broker.call_id, {'command': 'pwd'}))
        self.assertEqual(frames[-1], TURN_CLOSE)
        # A result for a call that the host does not wait for ends the turn, and stops the call.
        reader, writer, broker = turn(wrong_result=True)
        with self.assertRaises(ProviderDenied):
            await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2)
        self.assertEqual(len(broker.calls), 1)
        self.assertEqual(
            [json.loads(line) for line in bytes(writer.data).splitlines()[-2:]],
            [{'operation': 'tool.cancel', 'schema': 1, 'call_id': broker.call_id}, TURN_CLOSE])

        # A lost channel names itself, for the log and the turn, with no frame content.
        class Lost(Writer):
            async def drain(self):
                raise ConnectionResetError('reset')

        reader, _writer, broker = turn()
        with patch('sys.stderr', new=StringIO()) as log, self.assertRaisesRegex(ProviderDenied, 'connection was lost'):
            await serve_turn_v2(reader, Lost(), broker, 'host-bound', turn_seconds=2)
        self.assertRegex(log.getvalue(), r'guest-channel-lost: ConnectionResetError quiet_seconds=\d+ peer_closed=False')

        # ADR 0243 section 4: a deferred turn starts its computer at the first guest tool,
        # and that computer must send the table that the host declared to the model.
        table = build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])

        async def deferred(*, catalog=table, plain=False, web=False, host_mcp=False, room=False):
            reader, writer, broker = turn()
            broker.deferred_catalog = catalog
            if room:
                # A room turn takes the broker's text-only table, not the image's.
                from .image_tool_catalog import room_tool_catalog
                broker.deferred_catalog, broker.turn_table = None, room_tool_catalog
            if host_mcp:
                # ADR 0263: the host runs a remote MCP tool, so it starts no computer.
                broker.host_mcp_tool = lambda _name: True
            if web:
                # ADR 0259: a web tool of a host-loop turn starts no computer.
                broker.turn_web_tools = lambda: {'terminal': {}}
                broker.host_web_tool = lambda _channel, _call: '{"success": true}'
            attached, held = [], []

            def flush():
                broker.reader = reader
                for data in held:
                    reader.feed_data(data)

            # The guest frames of this double wait until the guest has its catalog read.
            broker.reader = SimpleNamespace(feed_data=held.append)

            async def attach():
                attached.append(True)
                asyncio.get_running_loop().call_later(.02, flush)
                return reader, writer

            async def text_only(channel, request, *, deliver):
                await deliver(build_text_event(request['request'], 1, 'done'))
                return build_terminal_event(request['request'], 1, 'completed')
            if plain:
                broker.respond_v2 = text_only
            outcome = await serve_turn_v2(None, None, broker, 'host-bound', turn_seconds=2, attach=attach)
            return outcome, attached, writer

        outcome, attached, writer = await deferred()
        self.assertEqual((outcome, attached), ('completed', [True]))
        self.assertEqual([json.loads(line)['operation'] for line in bytes(writer.data).splitlines()],
                         ['turn', 'tool.run', 'tool.read.result', 'turn.close'])
        # Concurrent callers entering ensure_guest before attach/handshake completes share one attach
        # task and neither proceeds until open_guest and guest_catalog finish.
        race_events = []
        race_attached = []
        race_reader, race_writer = asyncio.StreamReader(), Writer()
        race_broker = Driven(race_reader)
        race_broker.deferred_catalog = table
        attach_returned = asyncio.Event()

        async def race_attach():
            race_attached.append(True)
            race_events.append('attach-start')
            await asyncio.sleep(0.02)
            def feed_handshake():
                race_events.append('handshake-fed')
                race_reader.feed_data(encoded(acknowledgement(descriptor)) + encoded(table))
            asyncio.get_running_loop().call_later(.02, feed_handshake)
            race_events.append('attach-done')
            attach_returned.set()
            return race_reader, race_writer

        async def concurrent_ensure(channel, request, *, deliver):
            async def caller(label, *, wait_attach=False):
                if wait_attach:
                    await attach_returned.wait()
                race_events.append(f'{label}-enter')
                await race_broker.ensure_guest()
                race_events.append(f'{label}-ready')
            await asyncio.gather(caller('a'), caller('b'), caller('c', wait_attach=True))
            await deliver(build_text_event(request['request'], 1, 'ok'))
            return build_terminal_event(request['request'], 1, 'completed')

        race_broker.respond_v2 = concurrent_ensure
        race_outcome = await serve_turn_v2(None, None, race_broker, 'host-bound', turn_seconds=2, attach=race_attach)
        self.assertEqual((race_outcome, race_attached), ('completed', [True]))
        self.assertIn('handshake-fed', race_events)
        for label in ('a', 'b', 'c'):
            self.assertLess(race_events.index('handshake-fed'), race_events.index(f'{label}-ready'))
        self.assertEqual([json.loads(line)['operation'] for line in bytes(race_writer.data).splitlines()],
                         ['turn', 'turn.close'])
        outcome, attached, writer = await deferred(plain=True)
        self.assertEqual((outcome, attached, bytes(writer.data)), ('completed', [], b''))
        outcome, attached, writer = await deferred(plain=True, room=True)
        self.assertEqual((outcome, attached, bytes(writer.data)), ('completed', [], b''))
        outcome, attached, writer = await deferred(web=True)
        self.assertEqual((outcome, attached, bytes(writer.data)), ('completed', [], b''))
        # ADR 0259 slice 3: a round can observe a host web tool that no guest declares.
        from .bot_channel import round_declared
        web_broker = SimpleNamespace(host_tools=None, turn_web_tools=lambda: {'web_search': {}})
        self.assertEqual(round_declared([], web_broker), ['web_search'])
        self.assertEqual(round_declared([], SimpleNamespace(host_tools=None)), [])
        outcome, attached, writer = await deferred(host_mcp=True)
        self.assertEqual((outcome, attached, bytes(writer.data)), ('completed', [], b''))
        from .bot_channel import needs_guest
        self.assertEqual([needs_guest(name) for name in ('browser.click', 'browser_click', 'catalog_skills.view',
                                                         'attachment.fetch')],
                         [True, True, False, True])
        # An MCP tool that changed fails only its own call, so the turn goes on.
        from guest.hermes.protocol import proxy_mcp_stub
        outcome, attached, _writer = await deferred(catalog=build_tool_catalog(
            [*table['tools'], proxy_mcp_stub('mcp_removed_tool')]))
        self.assertEqual((outcome, attached), ('completed', [True]))
        # The member's own local MCP tools are not in the host's table, and they join later rounds.
        from .image_tool_catalog import table_difference
        self.assertEqual(table_difference([proxy_mcp_stub('a'), proxy_mcp_stub('b')], [proxy_mcp_stub('b')]),
                         {'only_host': ['a'], 'only_guest': [], 'changed': []})
        with self.assertRaisesRegex(ProviderDenied, 'different tool catalog'):
            await deferred(catalog=build_tool_catalog(table['tools'][::-1]))

        # ADR 0243 section 7: the host runs a delegated task on the turn's round sequence.
        from guest.hermes.protocol import DELEGATE_TASK, DELEGATE_TASK_HOST_TOOLS_DECLARATION

        class Delegating(Driven):
            host_delegation = True

            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                if request['round'] == 1:
                    self.call_id = str(uuid4())
                    await deliver(build_tool_call_event(
                        request['request'], 1, self.call_id, DELEGATE_TASK, {'tasks': [{'goal': 'look'}]},
                        declared_tools=[DELEGATE_TASK_HOST_TOOLS_DECLARATION]))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                await deliver(build_text_event(request['request'], request['round'], 'done'))
                return build_terminal_event(request['request'], request['round'], 'completed')

            async def respond_delegated(self, channel, frame, *, deliver):
                self.child = frame
                inner = frame['respond']
                await deliver(build_text_event(inner['request'], inner['round'], 'child answer'))
                return build_terminal_event(inner['request'], inner['round'], 'completed')

        # ADR 0243 section 5: with the member's notes on the host, a note call never reaches the guest.
        notes_tool = next(item for item in LOCAL_TOOL_DECLARATIONS if item['function']['name'] == 'memory')

        class Noting(Driven):
            host_notes = True

            def note_call(self, channel, name, arguments):
                return 'note result for ' + name

            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                if request['round'] == 1:
                    self.call_id = str(uuid4())
                    await deliver(build_tool_call_event(request['request'], 1, self.call_id, 'memory',
                                                        {'action': 'add', 'target': 'memory', 'content': 'x'},
                                                        declared_tools=[notes_tool]))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                await deliver(build_text_event(request['request'], request['round'], 'done'))
                return build_terminal_event(request['request'], request['round'], 'completed')

        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(encoded(acknowledgement(descriptor))
                         + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        broker = Noting(reader)
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2), 'completed')
        self.assertEqual(broker.calls[1]['segment'][0]['content'], 'note result for memory')
        self.assertEqual([json.loads(line)['operation'] for line in bytes(writer.data).splitlines()],
                         ['turn', 'turn.close'])
        # The first host-driven turn copies the member's note files, once, before its first round.
        from guest.hermes.tool_frames import build_notes_exported

        class Importing(Noting):
            host_notes = False
            copied = None

            def notes_import_due(self):
                self.reader.feed_data(encoded(build_notes_exported([note])))
                return True

            def notes_imported(self, channel, notes):
                self.copied, self.host_notes = notes, True

        reader, writer = asyncio.StreamReader(), Writer()
        note = {'scope': 'shared', 'bot': '', 'text': 'from the computer'}
        reader.feed_data(encoded(acknowledgement(descriptor))
                         + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        broker = Importing(reader)
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2), 'completed')
        self.assertEqual(broker.copied, [note])
        self.assertEqual(broker.calls[1]['segment'][0]['content'], 'note result for memory')
        self.assertEqual([json.loads(line)['operation'] for line in bytes(writer.data).splitlines()],
                         ['turn', 'notes.export', 'turn.close'])

        # ADR 0243 section 6: the host's copy of a read, and the tools of the host's own state.
        from guest.hermes.tool_frames import build_context_exported
        tools_by_name = {item['function']['name']: item for item in LOCAL_TOOL_DECLARATIONS}

        class Hosted(Driven):
            tool, saved, copied, runner_context = 'project_context', 'saved read', None, True

            def context_call(self, channel, call):
                return self.saved

            def context_saved(self, channel, value):
                self.copied = value

            def todo_call(self, call):
                return 'plan'

            def notes_import_due(self):
                self.reader.feed_data(encoded(build_context_exported('project', 'skills')))
                return False

            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                if request['round'] == 1:
                    self.copied_first = self.copied is not None
                    self.call_id = str(uuid4())
                    await deliver(build_tool_call_event(request['request'], 1, self.call_id, self.tool, {},
                                                        declared_tools=[tools_by_name[self.tool]]))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                await deliver(build_text_event(request['request'], request['round'], 'done'))
                return build_terminal_event(request['request'], request['round'], 'completed')

        async def computer_off(tool, saved):
            broker = Hosted(asyncio.StreamReader())
            broker.tool, broker.saved, broker.deferred_catalog = tool, saved, table
            attached = []

            async def attach():
                attached.append(True)
                raise ProviderDenied('The computer did not start.')
            try:
                await serve_turn_v2(None, None, broker, 'host-bound', turn_seconds=2, attach=attach)
            except ProviderDenied:
                return attached, None
            return attached, broker.calls[1]['segment'][0]['content']

        self.assertEqual(await computer_off('project_context', 'saved read'), ([], 'saved read'))
        self.assertEqual(await computer_off('skills_list', 'saved list'), ([], 'saved list'))
        self.assertEqual(await computer_off('todo_list', None), ([], 'plan'))
        self.assertEqual(await computer_off('project_context', None), ([True], None))
        # A turn on a running computer leaves a copy for the next one, before a round can finish it.
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(encoded(acknowledgement(descriptor))
                         + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        broker = Hosted(reader)
        broker.tool = 'todo_list'
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2), 'completed')
        self.assertEqual((broker.copied['project_context'], broker.copied['skills_list']), ('project', 'skills'))
        self.assertTrue(broker.copied_first)
        self.assertEqual([json.loads(line)['operation'] for line in bytes(writer.data).splitlines()],
                         ['turn', 'context.export', 'turn.close'])
        # With the computer on, the host still answers skill_view of a skill that it holds.
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(encoded(acknowledgement(descriptor))
                         + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        broker = Hosted(reader)
        broker.tool, broker.saved = 'skill_view', 'host skill'
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2), 'completed')
        self.assertEqual(broker.calls[1]['segment'][0]['content'], 'host skill')
        # A computer in today's image drops the turn after 300 s with no frame. Before a round, a quiet
        # channel gets one context-export round trip; a broker that keeps no copy saves nothing.
        class Quiet(Hosted):
            runner_context = False

            def notes_import_due(self):
                for _ in range(2):
                    self.reader.feed_data(encoded(build_context_exported('project', 'skills')))
                return False
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(encoded(acknowledgement(descriptor))
                         + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        broker = Quiet(reader)
        broker.tool = 'todo_list'
        with patch('workspaces.bot_channel.GUEST_KEEPALIVE_SECONDS', -1):
            self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2), 'completed')
        self.assertIsNone(broker.copied)
        self.assertEqual([json.loads(line)['operation'] for line in bytes(writer.data).splitlines()],
                         ['turn', 'context.export', 'context.export', 'turn.close'])

        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(encoded(acknowledgement(descriptor))
                         + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        broker = Delegating(reader)
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2), 'completed')
        self.assertEqual(([item['round'] for item in broker.calls], broker.child['respond']['round'],
                          broker.child['task']), ([1, 3], 2, 0))
        self.assertIn(DELEGATE_TASK, [item['function']['name'] for item in broker.calls[0]['tools']])
        child_names = {item['function']['name'] for item in broker.child['respond']['tools']}
        self.assertFalse(child_names & {DELEGATE_TASK, 'clarify', 'memory'})
        result = json.loads(broker.calls[1]['segment'][0]['content'])
        self.assertEqual((result['results'][0]['status'], result['results'][0]['summary']), ('completed', 'child answer'))
        # A child's code cell reads through its own broker, whose transcript holds the cell's execute_code call;
        # in a live run (2026-11-20) the parent's broker served it, found no parent call and ended the turn.
        class ChildReader:
            def __init__(self, reader):
                self.reader, self.reads = reader, []

            def call_programmatic_read(self, channel, frame):
                self.reads.append(frame)
                self.reader.feed_data(encoded(build_tool_result(self.call_id, 'child cell output')))
                return {'operation': 'tool.read.result', 'name': frame['name']}

        class DelegatingReads(Delegating):
            def call_programmatic_read(self, channel, frame):
                raise ProviderDenied('Programmatic read has no active execute_code parent.')

            async def respond_delegated(self, channel, frame, *, deliver):
                inner = frame['respond']
                if not hasattr(self, 'child_reader'):
                    self.child_reader = ChildReader(self.reader)
                    self._delegations = {(frame['call_id'], frame['task']): {'broker': self.child_reader}}
                    self.child_reader.call_id = str(uuid4())
                    await deliver(build_tool_call_event(inner['request'], inner['round'], self.child_reader.call_id,
                                                        'terminal', {'command': 'pwd'}, declared_tools=[terminal]))
                    self.reader.feed_data(encoded({'operation': 'tool.read', 'schema': 1, 'request': inner['request'],
                                                   'round': inner['round'], 'name': 'host.read'}))
                    return build_terminal_event(inner['request'], inner['round'], 'tool_results_required')
                await deliver(build_text_event(inner['request'], inner['round'], 'child answer'))
                return build_terminal_event(inner['request'], inner['round'], 'completed')

        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(encoded(acknowledgement(descriptor))
                         + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        broker = DelegatingReads(reader)
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2), 'completed')
        self.assertEqual([frame['name'] for frame in broker.child_reader.reads], ['host.read'])
        result = json.loads(broker.calls[1]['segment'][0]['content'])
        self.assertEqual((result['results'][0]['status'], result['results'][0]['summary']), ('completed', 'child answer'))
        # Independent delegated subtasks run concurrently and return results ordered by task_index.
        both_started, finish_zero = asyncio.Event(), asyncio.Event()
        in_flight = set()

        class ParallelDelegating(Delegating):
            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                if request['round'] == 1:
                    self.call_id = str(uuid4())
                    await deliver(build_tool_call_event(
                        request['request'], 1, self.call_id, DELEGATE_TASK,
                        {'tasks': [{'goal': 'first'}, {'goal': 'second'}]},
                        declared_tools=[DELEGATE_TASK_HOST_TOOLS_DECLARATION]))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                await deliver(build_text_event(request['request'], request['round'], 'parent done'))
                return build_terminal_event(request['request'], request['round'], 'completed')

            async def respond_delegated(self, channel, frame, *, deliver):
                inner, task = frame['respond'], frame['task']
                in_flight.add(task)
                if len(in_flight) == 2:
                    both_started.set()
                await asyncio.wait_for(both_started.wait(), 1.0)
                if task == 0:
                    await asyncio.wait_for(finish_zero.wait(), 1.0)
                await deliver(build_text_event(inner['request'], inner['round'], f'child {task}'))
                if task == 1:
                    finish_zero.set()
                return build_terminal_event(inner['request'], inner['round'], 'completed')

        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(encoded(acknowledgement(descriptor))
                         + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        broker = ParallelDelegating(reader)
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2), 'completed')
        self.assertTrue(both_started.is_set())
        parallel = json.loads(broker.calls[1]['segment'][0]['content'])['results']
        self.assertEqual([(item['task_index'], item['status'], item['summary']) for item in parallel],
                         [(0, 'completed', 'child 0'), (1, 'completed', 'child 1')])
        # ADR 0316 section 3: a background call runs no child in the turn. The host queues its jobs and the parent
        # reads the handle; a turn that starts no job declares no background and refuses one.
        from guest.hermes.protocol import delegate_task_declaration
        from .bot_turn_loop import BACKGROUND_REFUSED
        from .model_broker import ModelBroker
        from .model_delegation import background_delegation
        background = {'tasks': [{'goal': 'first'}, {'goal': 'second'}], 'background': True}
        silent = {'tasks': background['tasks']}

        class BackgroundDelegating(Delegating):
            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                if request['round'] == 1:
                    self.call_id = str(uuid4())
                    await deliver(build_tool_call_event(request['request'], 1, self.call_id, DELEGATE_TASK, self.arguments,
                                                        declared_tools=[delegate_task_declaration(True, True)]))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                await deliver(build_text_event(request['request'], request['round'], 'parent done'))
                return build_terminal_event(request['request'], request['round'], 'completed')

            async def respond_delegated(self, channel, frame, *, deliver):
                if self.arguments.get('background') or (
                        self.background_jobs and self.background_default and self.arguments == silent):
                    raise AssertionError('A background task runs no child in the turn.')
                return await super().respond_delegated(channel, frame, deliver=deliver)

        handle = json.dumps({'status': 'queued', 'jobs': []})
        # Amendment of 2026-12-22: on a member's own turn (``default``) a call that does not say starts jobs, and
        # ``background: false`` waits. On another turn such a call runs in the turn.
        for offered, default, arguments, jobbed in (
                (True, False, background, True), (False, False, background, False), (True, True, silent, True),
                (True, False, silent, False), (True, True, {**background, 'background': False}, False),
                (False, True, silent, False)):
            reader, writer = asyncio.StreamReader(), Writer()
            reader.feed_data(encoded(acknowledgement(descriptor))
                             + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
            broker = BackgroundDelegating(reader)
            broker.background_jobs, broker.background_default, broker.arguments = offered, default, arguments
            with self.subTest(offered=offered, default=default, arguments=arguments), patch('workspaces.model_delegation.background_delegation',
                                                      return_value=handle) as started:
                self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=2), 'completed')
                declared = next(item for item in broker.calls[0]['tools'] if item['function']['name'] == DELEGATE_TASK)
                self.assertEqual(declared, delegate_task_declaration(offered, default))
                self.assertEqual('background' in declared['function']['parameters']['properties'], offered)
                answer = json.loads(broker.calls[1]['segment'][0]['content'])
                if jobbed or arguments is background:
                    self.assertEqual(answer, json.loads(handle) if jobbed else BACKGROUND_REFUSED)
                else:
                    self.assertEqual([item['status'] for item in answer['results']], ['completed', 'completed'])
                self.assertEqual([call.args[2:] for call in started.call_args_list],
                                 [({'id': broker.call_id, 'name': DELEGATE_TASK, 'arguments': arguments}, 1)][:jobbed])
        # The broker starts jobs only for the outstanding call of the current round, and checks the closed result.
        grant, round_call = {'run': str(uuid4())}, {'id': 'call-1', 'name': DELEGATE_TASK, 'arguments': background}
        records = [{'round': 1, 'record': {'type': 'tool_call', **round_call}}]
        jobs = [{'task_index': index, 'job': str(uuid4()), 'state': 'queued'} for index in range(2)]
        stub = SimpleNamespace(background_jobs=True, background_default=False, check=lambda channel, original=None: grant,
                               _turn_context=lambda grant: {'records': records}, _outstanding=ModelBroker._outstanding,
                               _effect_grant=ModelBroker._effect_grant, job_content=Mock(
                                   return_value={'status': 'queued', 'jobs': jobs}))
        self.assertEqual(json.loads(background_delegation(stub, None, round_call, 1))['jobs'], jobs)
        stub.job_content.assert_called_once_with(ModelBroker._effect_grant(grant), 'agent.job', schema=1, round=1,
                                                 call='call-1', tasks=[{'goal': 'first'}, {'goal': 'second'}])
        # The content service reads the sent tasks as the closed shape again (``agent_job``).
        from guest.hermes.protocol import delegated_tasks
        self.assertEqual(len(delegated_tasks({'tasks': stub.job_content.call_args.kwargs['tasks']})), 2)
        for call, number in (({**round_call, 'id': 'other'}, 1), (round_call, 2),
                             ({**round_call, 'arguments': {**background, 'background': False}}, 1)):
            with self.subTest(call=call, number=number), self.assertRaises(ProviderDenied):
                background_delegation(stub, None, call, number)
        # A call that does not say starts jobs only on a member's own turn.
        unsaid = {**round_call, 'arguments': silent}
        records[0]['record']['arguments'] = silent
        with self.assertRaises(ProviderDenied):
            background_delegation(stub, None, unsaid, 1)
        stub.background_default = True
        self.assertEqual(json.loads(background_delegation(stub, None, unsaid, 1))['jobs'], jobs)
        records[0]['record']['arguments'] = background
        for answer in ({'status': 'refused', 'reason': 'busy'}, {'status': 'queued', 'jobs': jobs[:1]},
                       {'status': 'refused', 'reason': 'other'}):
            stub.job_content.return_value = answer
            with self.subTest(answer=answer):
                if answer['status'] == 'refused' and answer['reason'] == 'busy':
                    self.assertEqual(json.loads(background_delegation(stub, None, round_call, 1))['reason'], 'busy')
                    continue
                with self.assertRaises(ProviderDenied):
                    background_delegation(stub, None, round_call, 1)

        # Slice 4: a control call reaches the content service as its closed operation, and starts no job. A call
        # outside the closed shape is neither, and its result is an error in the turn.
        from guest.hermes.protocol import MAX_STEER_MESSAGE_BYTES, delegated_tasks, delegation_control
        from .bot_turn_loop import background_call
        job, tasks = jobs[0]['job'], background['tasks']
        entry = {'job': job, 'state': 'running', 'stopping': False, 'outcome': None, 'age_seconds': 5,
                 'run_seconds': 1800, 'task': 'first'}
        for arguments, sent, answer, shown in (
                ({'action': 'list'}, ('list', None, None), {'status': 'listed', 'jobs': [entry]},
                 {'status': 'listed', 'jobs': [{name: value for name, value in entry.items()
                                                if name not in ('stopping', 'outcome')}]}),
                ({'action': 'steer', 'subagent_id': job, 'message': 'Shorter.'}, ('steer', job, 'Shorter.'),
                 {'status': 'steered'}, {'status': 'steered'}),
                ({'action': 'stop', 'subagent_id': job}, ('stop', job, None), {'status': 'stopping'},
                 {'status': 'stopping'}),
                ({'action': 'stop', 'subagent_id': job}, ('stop', job, None),
                 {'status': 'refused', 'reason': 'not-found'}, {'status': 'refused', 'reason': 'not-found'})):
            with self.subTest(arguments=arguments, answer=answer):
                controlled = {**round_call, 'arguments': arguments}
                records[0]['record']['arguments'] = arguments
                stub.job_content = Mock(return_value=answer)
                self.assertTrue(background_call(controlled))
                result = json.loads(background_delegation(stub, None, controlled, 1))
                self.assertEqual({name: value for name, value in result.items() if name != 'note'}, shown)
                stub.job_content.assert_called_once_with(
                    ModelBroker._effect_grant(grant), 'agent.jobs', schema=1, round=1, call='call-1',
                    operation=sent[0], job=sent[1], text=sent[2])
                stub.job_content.return_value = {'status': 'other'}
                with self.assertRaises(ProviderDenied):
                    background_delegation(stub, None, controlled, 1)
        for arguments in ({'action': 'stop'}, {'action': 'steer', 'subagent_id': job, 'message': ' '},
                          {'action': 'steer', 'subagent_id': job, 'message': 'x' * (MAX_STEER_MESSAGE_BYTES + 1)},
                          {'action': 'list', 'tasks': tasks}, {'action': 'other'}, {'action': ['list']}):
            with self.subTest(arguments=str(arguments)[:80]):
                self.assertIsNone(delegation_control(arguments))
                self.assertIsNone(delegated_tasks(arguments))
                self.assertFalse(background_call({'arguments': arguments}))
        self.assertTrue(background_call({'arguments': {'action': 'spawn', **background}}))
        self.assertEqual(len(delegated_tasks({'action': 'spawn', 'tasks': tasks})), 2)

        # Contiguous read-only calls in a single round overlap concurrently and return results in
        # original call order, while mutating tools (terminal, todo_list) act as strict serial barriers.
        import threading
        batch1_ready, batch1_release = threading.Event(), threading.Event()
        batch2_ready, batch2_release = threading.Event(), threading.Event()
        batch1_started, batch2_started, timeline = [], [], []
        timeline_lock = threading.Lock()
        web_decl = {'type': 'function', 'function': {'name': 'web_search', 'parameters': {'type': 'object'}}}

        class ParallelReadOnly(Driven):
            def __init__(self, reader):
                super().__init__(reader)
                self.call_ids = [str(uuid4()) for _ in range(5)]

            def turn_web_tools(self):
                return {'web_search': web_decl}

            def host_web_tool(self, channel, call):
                q = call['arguments']['query']
                with timeline_lock:
                    timeline.append(f'start:{q}')
                if q in ('b1-0', 'b1-1'):
                    with timeline_lock:
                        batch1_started.append(q)
                        if len(batch1_started) == 2:
                            batch1_ready.set()
                    if not batch1_ready.wait(2.0):
                        raise AssertionError('batch 1 read-only web calls did not overlap')
                    if q == 'b1-0' and not batch1_release.wait(2.0):
                        raise AssertionError('batch 1 release timed out')
                else:
                    with timeline_lock:
                        batch2_started.append(q)
                        if len(batch2_started) == 2:
                            batch2_ready.set()
                    if not batch2_ready.wait(2.0):
                        raise AssertionError('batch 2 read-only web calls did not overlap')
                    if q == 'b2-0' and not batch2_release.wait(2.0):
                        raise AssertionError('batch 2 release timed out')
                with timeline_lock:
                    timeline.append(f'end:{q}')
                if q == 'b1-1':
                    batch1_release.set()
                elif q == 'b2-1':
                    batch2_release.set()
                return f'result:{q}'

            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                if request['round'] == 1:
                    seen_ids = []
                    for cid, name, args in (
                        (self.call_ids[0], 'web_search', {'query': 'b1-0'}),
                        (self.call_ids[1], 'web_search', {'query': 'b1-1'}),
                        (self.call_ids[2], 'terminal', {'command': 'pwd'}),
                        (self.call_ids[3], 'web_search', {'query': 'b2-0'}),
                        (self.call_ids[4], 'web_search', {'query': 'b2-1'}),
                    ):
                        await deliver(build_tool_call_event(
                            request['request'], 1, cid, name, args,
                            declared_tools=[terminal, web_decl], observed_call_ids=list(seen_ids)))
                        seen_ids.append(cid)
                    self.reader.feed_data(encoded(build_tool_result(self.call_ids[2], 'barrier:pwd')))
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                await deliver(build_text_event(request['request'], 2, 'done'))
                return build_terminal_event(request['request'], 2, 'completed')

        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(encoded(acknowledgement(descriptor))
                         + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        broker = ParallelReadOnly(reader)
        self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=3), 'completed')
        self.assertTrue(batch1_ready.is_set())
        self.assertTrue(batch2_ready.is_set())
        # Results stay in exact call order even though b1-1 finished before b1-0 and b2-1 before b2-0.
        self.assertEqual([(item['tool_call_id'], item['content']) for item in broker.calls[1]['segment']], [
            (broker.call_ids[0], 'result:b1-0'),
            (broker.call_ids[1], 'result:b1-1'),
            (broker.call_ids[2], 'barrier:pwd'),
            (broker.call_ids[3], 'result:b2-0'),
            (broker.call_ids[4], 'result:b2-1'),
        ])
        # Batch 1 completely finished before Batch 2 started across the terminal barrier.
        self.assertLess(max(timeline.index('end:b1-0'), timeline.index('end:b1-1')),
                        min(timeline.index('start:b2-0'), timeline.index('start:b2-1')))

        # todo_list mutates turn plan state and stays a serial barrier; a failing read-only sibling cancels others.
        from .bot_turn_loop import TurnLoop
        todo_events, sibling_cancelled = [], asyncio.Event()

        async def respond_todo_barrier(request, deliver):
            if request['round'] == 1:
                for cid, name in (('r1', 'read_file'), ('t1', 'todo_list'), ('r2', 'read_file')):
                    await deliver({'type': 'tool_call', 'call': {'id': cid, 'name': name, 'arguments': {}}})
                return {'outcome': 'tool_results_required'}
            return {'outcome': 'completed'}

        async def guest_todo_barrier(call, _round, **_opts):
            todo_events.append(f"start:{call['id']}")
            await asyncio.sleep(0)
            todo_events.append(f"end:{call['id']}")
            return call['id']

        def run_todo_barrier(call):
            todo_events.append(f"todo:{call['id']}")
            return 'ok'

        loop = TurnLoop({'cache_label': 'barrier'}, [], round_limit=4, respond=respond_todo_barrier,
                        run_guest_tool=guest_todo_barrier, run_host_tool=lambda *_a: None,
                        run_todo_tool=run_todo_barrier)
        self.assertEqual(await loop.run(), 'completed')
        self.assertEqual(todo_events, ['start:r1', 'end:r1', 'todo:t1', 'start:r2', 'end:r2'])

        # ADR 0316: a later attempt starts at the broker's next round, with its segment and the loop state that the
        # earlier rounds built; a call ID from those rounds is still a completed one.
        resumed_requests, note = [], {'role': 'tool', 'tool_call_id': 'r1', 'name': 'read_file', 'content': 'unknown'}

        async def respond_resumed(request, deliver):
            resumed_requests.append(request)
            await deliver({'type': 'tool_call', 'call': {'id': 'r1', 'name': 'read_file', 'arguments': {}}})
            return {'outcome': 'tool_results_required'}
        resumed = TurnLoop({'cache_label': 'resumed'}, [], round_limit=4, respond=respond_resumed,
                           run_guest_tool=guest_todo_barrier, run_host_tool=lambda *_a: None,
                           resume={'round': 3, 'segment': [note], 'corrections': 1, 'final_taken': 1,
                                   'progress_since_correction': True, 'seen_calls': ['r1']})
        with self.assertRaisesRegex(ProviderDenied, 'reused a completed tool call ID'):
            await resumed.run()
        self.assertEqual([(item['round'], item['segment']) for item in resumed_requests], [(3, [note])])
        self.assertEqual((resumed.corrections, resumed.final_taken, resumed.progress_since_correction), (1, 1, True))

        async def respond_cancel(request, deliver):
            await deliver({'type': 'tool_call', 'call': {'id': 'fail', 'name': 'web_search', 'arguments': {}}})
            await deliver({'type': 'tool_call', 'call': {'id': 'hang', 'name': 'read_file', 'arguments': {}}})
            return {'outcome': 'tool_results_required'}

        async def guest_cancel(call, _round, **_opts):
            if call['id'] == 'fail':
                await asyncio.sleep(0)
                raise ProviderDenied('Authority expired.')
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                sibling_cancelled.set()
                raise

        cancel_loop = TurnLoop({'cache_label': 'cancel'}, [], round_limit=4, respond=respond_cancel,
                               run_guest_tool=guest_cancel, run_host_tool=lambda *_a: None)
        with self.assertRaises(ProviderDenied):
            await cancel_loop.run()
        self.assertTrue(sibling_cancelled.is_set())

        # Threaded web batch failure: serve_turn_v2 retains ownership of any already-started worker
        # thread until it exits, signals cancellation before source publication, and records no sources.
        from .web_search_tools import HostWebTools
        slow_in_rpc, slow_exited = threading.Event(), threading.Event()
        recorded_sources = []
        web_grant = {'owner': {'tenant': 't', 'subject': 's', 'workspace': 'w'}, 'run': 'r'}

        class ThreadedCancelBroker(Driven):
            def turn_web_tools(self):
                return {'web_search': web_decl}

            def host_web_tool(self, channel, call, *, cancelled=None):
                q = call['arguments']['query']
                if q == 'fail':
                    if not slow_in_rpc.wait(2.0):
                        raise AssertionError('slow sibling did not enter threaded RPC')
                    raise ProviderDenied('Authority expired.')
                def call_service(_req):
                    slow_in_rpc.set()
                    if cancelled is None or not cancelled.wait(2.0):
                        raise AssertionError('cancellation was not signaled to threaded web worker')
                    return {'outcome': 'read', 'result': {'data': {'web': [
                        {'title': 'Late', 'url': 'https://late.example.com/', 'description': 'd', 'position': 1},
                    ]}}}
                tools = HostWebTools(call_service, lambda _grant, src: recorded_sources.append(src))
                try:
                    return tools.run(web_grant, 'web_search', call['arguments'], cancelled=cancelled)
                finally:
                    slow_exited.set()

            async def respond_v2(self, channel, request, *, deliver):
                cid_fail, cid_slow = str(uuid4()), str(uuid4())
                await deliver(build_tool_call_event(
                    request['request'], 1, cid_fail, 'web_search', {'query': 'fail'},
                    declared_tools=[web_decl]))
                await deliver(build_tool_call_event(
                    request['request'], 1, cid_slow, 'web_search', {'query': 'slow'},
                    declared_tools=[web_decl], observed_call_ids=[cid_fail]))
                return build_terminal_event(request['request'], 1, 'tool_results_required')

        cancel_reader, cancel_writer = asyncio.StreamReader(), Writer()
        cancel_reader.feed_data(encoded(acknowledgement(descriptor))
                                + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        with self.assertRaisesRegex(ProviderDenied, 'Authority expired'):
            await serve_turn_v2(cancel_reader, cancel_writer, ThreadedCancelBroker(cancel_reader),
                                'host-bound', turn_seconds=3)
        self.assertTrue(slow_exited.is_set())
        self.assertEqual(recorded_sources, [])

        # Deferred attach + guest-dependent context reads: read_file followed by project_context and
        # skills_list must finish attaching the guest first so later context reads route to the live
        # guest rather than resolving against the host's saved copy while attach is in flight.
        ctx_reader = asyncio.StreamReader()
        ctx_attached, host_context_calls = [], []

        class FeedingWriter(Writer):
            def write(self, data):
                super().write(data)
                frame = json.loads(data.decode('utf-8'))
                if frame.get('operation') == 'tool.run':
                    ctx_reader.feed_data(encoded(build_tool_result(
                        frame['call_id'], f"guest:{frame['name']}")))

        ctx_writer = FeedingWriter()
        read_decl = next(item for item in LOCAL_TOOL_DECLARATIONS if item['function']['name'] == 'read_file')
        proj_decl = next(item for item in LOCAL_TOOL_DECLARATIONS if item['function']['name'] == 'project_context')
        skills_decl = next(item for item in LOCAL_TOOL_DECLARATIONS if item['function']['name'] == 'skills_list')

        class DeferredContextBroker(Driven):
            def __init__(self, reader):
                super().__init__(reader)
                self.deferred_catalog = table
                self.ctx_ids = [str(uuid4()) for _ in range(3)]

            def context_call(self, channel, call):
                host_context_calls.append(call['name'])
                return f"host-saved:{call['name']}"

            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                if request['round'] == 1:
                    seen_ids = []
                    for cid, name, args in (
                        (self.ctx_ids[0], 'read_file', {'path': 'a.txt'}),
                        (self.ctx_ids[1], 'project_context', {}),
                        (self.ctx_ids[2], 'skills_list', {}),
                    ):
                        await deliver(build_tool_call_event(
                            request['request'], 1, cid, name, args,
                            declared_tools=[read_decl, proj_decl, skills_decl],
                            observed_call_ids=list(seen_ids)))
                        seen_ids.append(cid)
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                await deliver(build_text_event(request['request'], 2, 'done'))
                return build_terminal_event(request['request'], 2, 'completed')

        async def slow_ctx_attach():
            ctx_attached.append(True)
            await asyncio.sleep(0.02)
            ctx_reader.feed_data(encoded(acknowledgement(descriptor)) + encoded(table))
            return ctx_reader, ctx_writer

        ctx_broker = DeferredContextBroker(ctx_reader)
        self.assertEqual(
            await serve_turn_v2(None, None, ctx_broker, 'host-bound', turn_seconds=3, attach=slow_ctx_attach),
            'completed')
        self.assertEqual(ctx_attached, [True])
        self.assertEqual(host_context_calls, [])
        self.assertEqual([(item['tool_call_id'], item['content']) for item in ctx_broker.calls[1]['segment']], [
            (ctx_broker.ctx_ids[0], 'guest:read_file'),
            (ctx_broker.ctx_ids[1], 'guest:project_context'),
            (ctx_broker.ctx_ids[2], 'guest:skills_list'),
        ])

        # Turn cancellation while both a threaded web worker and a guest read are in flight:
        # even after the guest read exits promptly and TurnLoop re-cancels siblings during cleanup,
        # the turn stays alive until the submitted web worker actually exits, and records no sources.
        turn_web_in_rpc, turn_web_release, turn_web_exited = (
            threading.Event(), threading.Event(), threading.Event())
        turn_web_cancelled_seen, guest_read_sent = asyncio.Event(), asyncio.Event()
        turn_cancel_sources = []
        loop_ref = asyncio.get_running_loop()

        class ObservingWriter(Writer):
            def write(self, data):
                super().write(data)
                frame = json.loads(data.decode('utf-8'))
                if frame.get('operation') == 'tool.run' and frame.get('name') == 'read_file':
                    guest_read_sent.set()

        class TurnCancelBroker(Driven):
            def turn_web_tools(self):
                return {'web_search': web_decl}

            def host_web_tool(self, channel, call, *, cancelled=None):
                def call_service(_req):
                    turn_web_in_rpc.set()
                    if cancelled is None or not cancelled.wait(2.0):
                        raise AssertionError('turn cancellation did not signal web worker')
                    loop_ref.call_soon_threadsafe(turn_web_cancelled_seen.set)
                    if not turn_web_release.wait(2.0):
                        raise AssertionError('web worker release timed out')
                    return {'outcome': 'read', 'result': {'data': {'web': [
                        {'title': 'Late', 'url': 'https://turn-cancel.example.com/', 'description': 'd', 'position': 1},
                    ]}}}
                tools = HostWebTools(call_service, lambda _grant, src: turn_cancel_sources.append(src))
                try:
                    return tools.run(web_grant, 'web_search', call['arguments'], cancelled=cancelled)
                finally:
                    turn_web_exited.set()

            async def respond_v2(self, channel, request, *, deliver):
                cid_web, cid_read = str(uuid4()), str(uuid4())
                await deliver(build_tool_call_event(
                    request['request'], 1, cid_web, 'web_search', {'query': 'slow'},
                    declared_tools=[web_decl, read_decl]))
                await deliver(build_tool_call_event(
                    request['request'], 1, cid_read, 'read_file', {'path': 'a.txt'},
                    declared_tools=[web_decl, read_decl], observed_call_ids=[cid_web]))
                return build_terminal_event(request['request'], 1, 'tool_results_required')

        tc_reader, tc_writer = asyncio.StreamReader(), ObservingWriter()
        tc_reader.feed_data(encoded(acknowledgement(descriptor))
                            + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        turn_task = asyncio.create_task(serve_turn_v2(
            tc_reader, tc_writer, TurnCancelBroker(tc_reader), 'host-bound', turn_seconds=3))
        await asyncio.wait_for(guest_read_sent.wait(), 2.0)
        self.assertTrue(await asyncio.to_thread(turn_web_in_rpc.wait, 2.0))
        turn_task.cancel()
        await asyncio.wait_for(turn_web_cancelled_seen.wait(), 2.0)
        # Repeated event-loop ticks must not abandon the still-running web worker thread.
        for _ in range(5):
            await asyncio.sleep(0)
        self.assertFalse(turn_task.done())
        self.assertFalse(turn_web_exited.is_set())
        turn_web_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await turn_task
        self.assertTrue(turn_web_exited.is_set())
        self.assertEqual(turn_cancel_sources, [])

        # Contiguous read-only host tools (connector/remote MCP reads) overlap their threaded RPCs
        # and commit durable results in exact call order, with mutating host tools as serial barriers.
        hr_b1_ready, hr_b1_release = threading.Event(), threading.Event()
        hr_b2_ready, hr_b2_release = threading.Event(), threading.Event()
        hr_b1_started, hr_b2_started, hr_commits = [], [], []
        hr_lock = threading.Lock()
        mcp_read_decl = {'type': 'function', 'function': {'name': 'mcp_read', 'parameters': {'type': 'object'}}}
        mcp_write_decl = {'type': 'function', 'function': {'name': 'mcp_write', 'parameters': {'type': 'object'}}}

        class ParallelHostReadBroker(Driven):
            host_tools = {'mcp_read': {}, 'mcp_write': {}}

            def __init__(self, reader):
                super().__init__(reader)
                self.ids = [str(uuid4()) for _ in range(5)]

            def host_mcp_tool(self, name):
                return name in ('mcp_read', 'mcp_write')

            def is_concurrent_read_host_tool(self, name):
                return name == 'mcp_read'

            def prepare_tool_call(self, channel, frame):
                return {'type': 'prepared', 'frame': frame}

            def execute_prepared_tool_call(self, prepared, *, cancelled=None):
                tag = prepared['frame']['arguments']['tag']
                if tag in ('r0', 'r1'):
                    with hr_lock:
                        hr_b1_started.append(tag)
                        if len(hr_b1_started) == 2:
                            hr_b1_ready.set()
                    if not hr_b1_ready.wait(2.0):
                        raise AssertionError('host read batch 1 did not overlap')
                    if tag == 'r0' and not hr_b1_release.wait(2.0):
                        raise AssertionError('host read batch 1 release timed out')
                    if tag == 'r1':
                        hr_b1_release.set()
                else:
                    with hr_lock:
                        hr_b2_started.append(tag)
                        if len(hr_b2_started) == 2:
                            hr_b2_ready.set()
                    if not hr_b2_ready.wait(2.0):
                        raise AssertionError('host read batch 2 did not overlap')
                    if tag == 'r2' and not hr_b2_release.wait(2.0):
                        raise AssertionError('host read batch 2 release timed out')
                    if tag == 'r3':
                        hr_b2_release.set()
                return {'content': f'host:{tag}', 'invalid_arguments': False}

            def commit_prepared_tool_call(self, channel, frame, prepared, executed):
                hr_commits.append(frame['arguments']['tag'])
                return build_tool_result_event(frame['request'], frame['round'], frame['call_id'], frame['name'],
                                               executed['content'], observed_calls=[(frame['call_id'], frame['name'])])

            def call_tool(self, channel, frame):
                hr_commits.append(frame['arguments']['tag'])
                return build_tool_result_event(frame['request'], frame['round'], frame['call_id'], frame['name'],
                                               f"host:{frame['arguments']['tag']}",
                                               observed_calls=[(frame['call_id'], frame['name'])])

            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                if request['round'] == 1:
                    seen_ids = []
                    for cid, name, tag in (
                        (self.ids[0], 'mcp_read', 'r0'),
                        (self.ids[1], 'mcp_read', 'r1'),
                        (self.ids[2], 'mcp_write', 'w'),
                        (self.ids[3], 'mcp_read', 'r2'),
                        (self.ids[4], 'mcp_read', 'r3'),
                    ):
                        await deliver(build_tool_call_event(
                            request['request'], 1, cid, name, {'tag': tag},
                            declared_tools=[mcp_read_decl, mcp_write_decl], observed_call_ids=list(seen_ids)))
                        seen_ids.append(cid)
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                await deliver(build_text_event(request['request'], 2, 'done'))
                return build_terminal_event(request['request'], 2, 'completed')

        hr_reader, hr_writer = asyncio.StreamReader(), Writer()
        hr_reader.feed_data(encoded(acknowledgement(descriptor))
                            + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        self.assertEqual(
            await serve_turn_v2(hr_reader, hr_writer, ParallelHostReadBroker(hr_reader), 'host-bound', turn_seconds=3),
            'completed')
        self.assertTrue(hr_b1_ready.is_set())
        self.assertTrue(hr_b2_ready.is_set())
        self.assertEqual(hr_commits, ['r0', 'r1', 'w', 'r2', 'r3'])

        # Turn cancellation during a concurrent read-only host batch keeps worker ownership until exit
        # and commits zero partial results.
        hc_entered, hc_release, hc_exited = threading.Event(), threading.Event(), threading.Event()
        hc_in_flight, hc_commits = [], []
        hc_cancelled_seen = asyncio.Event()

        class HostCancelBroker(ParallelHostReadBroker):
            def execute_prepared_tool_call(self, prepared, *, cancelled=None):
                tag = prepared['frame']['arguments']['tag']
                try:
                    with hr_lock:
                        hc_in_flight.append(tag)
                        if len(hc_in_flight) == 2:
                            hc_entered.set()
                    if cancelled is None or not cancelled.wait(2.0):
                        raise AssertionError('host read batch cancellation not signaled')
                    loop_ref.call_soon_threadsafe(hc_cancelled_seen.set)
                    if not hc_release.wait(2.0):
                        raise AssertionError('host read cancel release timed out')
                    return {'cancelled': True}
                finally:
                    with hr_lock:
                        if tag in hc_in_flight:
                            hc_in_flight.remove(tag)
                        if not hc_in_flight:
                            hc_exited.set()

            def commit_prepared_tool_call(self, channel, frame, prepared, executed):
                hc_commits.append(frame['call_id'])
                return super().commit_prepared_tool_call(channel, frame, prepared, executed)

            async def respond_v2(self, channel, request, *, deliver):
                c0, c1 = str(uuid4()), str(uuid4())
                await deliver(build_tool_call_event(
                    request['request'], 1, c0, 'mcp_read', {'tag': 'c0'}, declared_tools=[mcp_read_decl]))
                await deliver(build_tool_call_event(
                    request['request'], 1, c1, 'mcp_read', {'tag': 'c1'},
                    declared_tools=[mcp_read_decl], observed_call_ids=[c0]))
                return build_terminal_event(request['request'], 1, 'tool_results_required')

        hc_reader, hc_writer = asyncio.StreamReader(), Writer()
        hc_reader.feed_data(encoded(acknowledgement(descriptor))
                            + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS])))
        hc_task = asyncio.create_task(serve_turn_v2(
            hc_reader, hc_writer, HostCancelBroker(hc_reader), 'host-bound', turn_seconds=3))
        self.assertTrue(await asyncio.to_thread(hc_entered.wait, 2.0))
        hc_task.cancel()
        await asyncio.wait_for(hc_cancelled_seen.wait(), 2.0)
        for _ in range(5):
            await asyncio.sleep(0)
        self.assertFalse(hc_task.done())
        self.assertFalse(hc_exited.is_set())
        hc_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await hc_task
        self.assertTrue(hc_exited.is_set())
        self.assertEqual(hc_commits, [])

        # Unified read-only batch: mixed [web_search, non-MCP concurrent_read host tool, web_search] overlap
        # even when the guest is already attached with runner_host_calls=True, and concurrency is capped at
        # MAX_CONCURRENT_READ_CALLS across both kinds of read call.
        mix_web_entered, mix_host_entered = threading.Event(), threading.Event()
        mix_active, mix_peak = 0, 0
        mix_commits = []
        mix_lock = threading.Lock()
        web_decl = {'type': 'function', 'function': {'name': 'web_search', 'parameters': {'type': 'object'}}}

        class MixedUnifiedReadBroker(Driven):
            host_tools = {'conversation.search': {}}
            runner_host_calls = True

            def turn_web_tools(self):
                return ('web_search',)

            def __init__(self, reader):
                super().__init__(reader)
                self.ids = [str(uuid4()) for _ in range(8)]

            def host_mcp_tool(self, name):
                return False

            def is_concurrent_read_host_tool(self, name):
                return name == 'conversation.search'

            def host_web_tool(self, channel, call):
                nonlocal mix_active, mix_peak
                tag = call['arguments']['query']
                with mix_lock:
                    mix_active += 1
                    mix_peak = max(mix_peak, mix_active)
                try:
                    mix_web_entered.set()
                    if not mix_host_entered.wait(2.0):
                        raise AssertionError('web_search did not overlap with concurrent_read host tool')
                    # Still running while the host reads start, so one cap must hold both kinds of call.
                    threading.Event().wait(0.05)
                    return f'web:{tag}'
                finally:
                    with mix_lock:
                        mix_active -= 1

            def prepare_tool_call(self, channel, frame):
                return {'type': 'prepared', 'frame': frame}

            def execute_prepared_tool_call(self, prepared, *, cancelled=None):
                nonlocal mix_active, mix_peak
                tag = prepared['frame']['arguments']['arguments']['tag']
                with mix_lock:
                    mix_active += 1
                    if mix_active > mix_peak:
                        mix_peak = mix_active
                try:
                    if tag == 'h0':
                        mix_host_entered.set()
                        if not mix_web_entered.wait(2.0):
                            raise AssertionError('host read did not overlap with sibling web_search')
                    else:
                        threading.Event().wait(0.03)
                    return {'content': f'conv:{tag}', 'invalid_arguments': False}
                finally:
                    with mix_lock:
                        mix_active -= 1

            def commit_prepared_tool_call(self, channel, frame, prepared, executed):
                tag = frame['arguments']['arguments']['tag']
                mix_commits.append(tag)
                return build_tool_result_event(frame['request'], frame['round'], frame['call_id'], frame['name'],
                                               executed['content'], observed_calls=[(frame['call_id'], frame['name'])])

            async def respond_v2(self, channel, request, *, deliver):
                self.calls.append(request)
                if request['round'] == 1:
                    seen = []
                    all_decls = [*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS, web_decl]
                    for idx, (tool_name, args) in enumerate((
                        ('web_search', {'query': 'w0'}),
                        ('tool_call', {'name': 'conversation.search', 'arguments': {'tag': 'h0'}}),
                        ('web_search', {'query': 'w1'}),
                        *(('tool_call', {'name': 'conversation.search', 'arguments': {'tag': f'h{k}'}})
                          for k in range(1, 6)),
                    )):
                        cid = self.ids[idx]
                        kw = {'observed_call_ids': list(seen)} if seen else {}
                        await deliver(build_tool_call_event(
                            request['request'], 1, cid, tool_name, args, declared_tools=all_decls, **kw))
                        seen.append(cid)
                    return build_terminal_event(request['request'], 1, 'tool_results_required')
                await deliver(build_text_event(request['request'], 2, 'unified-ok'))
                return build_terminal_event(request['request'], 2, 'completed')

        mix_reader, mix_writer = asyncio.StreamReader(), Writer()
        mix_reader.feed_data(encoded(acknowledgement(descriptor))
                             + encoded(build_tool_catalog([*LOCAL_TOOL_DECLARATIONS, *BRIDGE_DECLARATIONS, web_decl])))
        mix_broker = MixedUnifiedReadBroker(mix_reader)
        with patch('workspaces.bot_turn_loop.MAX_CONCURRENT_READ_CALLS', 3):
            mix_result = await serve_turn_v2(mix_reader, mix_writer, mix_broker, 'host-bound', turn_seconds=5)
        self.assertEqual(mix_result, 'completed')
        mix_sent = [line.decode() for line in bytes(mix_writer.data).splitlines()]
        self.assertFalse([cid for cid in mix_broker.ids for line in mix_sent if cid in line],
                         'No read call of the mixed batch goes to the guest.')
        self.assertEqual(mix_commits, [f'h{k}' for k in range(6)])
        self.assertLessEqual(mix_peak, 3)
        self.assertGreaterEqual(mix_peak, 2)
        self.assertEqual(
            [(item['tool_call_id'], item['content']) for item in mix_broker.calls[1]['segment']],
            [(mix_broker.ids[0], 'web:w0'), (mix_broker.ids[2], 'web:w1')],
        )

        # Shielded double-cancel drain in TurnLoop.run_delegation waits for child teardown before raising.
        from workspaces.bot_turn_loop import TurnLoop
        child_started, child_caught = asyncio.Event(), asyncio.Event()
        child_release, child_cleaned = asyncio.Event(), asyncio.Event()

        class ShieldedDelegationLoop(TurnLoop):
            async def run_task(self, call, index):
                child_started.set()
                try:
                    await asyncio.sleep(10)
                except asyncio.CancelledError:
                    child_caught.set()
                    await child_release.wait()
                    child_cleaned.set()
                    raise

        d_loop = ShieldedDelegationLoop(
            {'text': 'hi', 'cache_label': 'c'}, [], round_limit=4,
            respond=None, run_guest_tool=None, run_host_tool=None,
        )
        d_call = {'id': str(uuid4()), 'name': 'delegate_task',
                  'arguments': {'tasks': [{'goal': 'a'}, {'goal': 'b'}]}}
        d_task = asyncio.create_task(d_loop.run_delegation(d_call))
        await asyncio.wait_for(child_started.wait(), 2.0)
        d_task.cancel()
        await asyncio.wait_for(child_caught.wait(), 2.0)
        await asyncio.sleep(0)
        d_task.cancel()  # second cancel during teardown must not abandon child cleanup
        await asyncio.sleep(0)
        self.assertFalse(d_task.done())
        child_release.set()
        with self.assertRaises(asyncio.CancelledError):
            await d_task
        self.assertTrue(child_cleaned.is_set())

    async def test_round_limit_terminal_is_checked_against_the_turns_bound_limit(self):
        # The relay checks each terminal against the broker's bound limit; the turn event names none.
        for limit, final, allowed in ((2, 'round_limit', True), (8, 'round_limit', False),
                                      (2, 'tool_results_required', False),
                                      (2, 'continuation_required', False)):
            class Limited(Broker):
                round_limit = limit
                _final = final

                async def respond_v2(inner, channel, request, *, deliver):
                    if request['round'] == 1:
                        return await Broker.respond_v2(inner, channel, request, deliver=deliver)
                    inner.calls.append(request)
                    if inner._final != 'continuation_required':
                        await deliver(build_tool_call_event(
                            request['request'], request['round'], str(uuid4()), 'terminal.run',
                            {'command': 'pwd'}, declared_tools=[inner.declaration]))
                    return build_terminal_event(request['request'], request['round'], inner._final,
                                                {'input_tokens': 4, 'output_tokens': 2})
            reader, writer = asyncio.StreamReader(), Writer()
            reader.feed_data(self.opening)
            broker = Limited(reader, [self.first, self.second], self.declaration)
            with self.subTest(limit=limit, final=final):
                if allowed:
                    self.assertEqual(await serve_turn_v2(reader, writer, broker, 'host-bound'),
                                     'round_limit')
                    events = [json.loads(line) for line in writer.data.splitlines()]
                    self.assertNotIn('round_limit', events[0])
                else:
                    with self.assertRaises(ProviderDenied):
                        await serve_turn_v2(reader, writer, broker, 'host-bound')
                self.assertEqual([request['round'] for request in broker.calls], [1, 2])


class GuestTurnDeadlineTests(IsolatedAsyncioTestCase):
    """2026-09-19: the channel's 120 s bound stayed behind the 300 s run
    deadline (ADR 0073) and ended six-round tool turns that had already
    produced their result (curl_headers, stocks). One guest turn may use the
    whole run; the host fences the run at its own deadline."""


    async def test_a_guest_that_never_asks_meets_the_deadline(self):
        reader, writer = asyncio.StreamReader(), Writer()
        reader.feed_data(encoded(acknowledgement(DESCRIPTOR)))  # and then no tool table
        broker = Broker(reader, [], None)
        broker.check = lambda channel: None  # authority holds; only the clock runs out
        with self.assertRaisesRegex(ProviderDenied, 'Guest turn deadline expired'):
            await serve_turn_v2(reader, writer, broker, 'host-bound', turn_seconds=0.05)
        self.assertTrue(writer.closed)

        from workspaces.bot_turn_loop import _json_size, recorded
        from workspaces.model_protocol import MAX_RECORD_BYTES

        with self.subTest('recorded_truncates_by_json_size_and_keeps_head_and_tail'):
            for label, body, tool in (
                ('escaped', '"\\\n' * 6000, 'terminal'),
                ('raw_256kib', 'A' * (256 * 1024), 'web_fetch'),
                ('multibyte_utf8', 'é🚀中' * 10000, 'web_fetch'),
            ):
                content = 'HEAD_MARKER\n' + body + '\nTAIL_END'
                result = recorded(content, tool)
                self.assertLessEqual(_json_size(result), MAX_RECORD_BYTES, label)
                self.assertTrue(result.startswith('HEAD_MARKER\n') and result.endswith('\nTAIL_END'), label)
                self.assertIn(f'[cut: the {tool} result was {_json_size(content) // 1024} KiB ', result, label)
            self.assertEqual(recorded({'ok': True}, 'tool'), {'ok': True})
            self.assertEqual(recorded('hello', 'tool'), 'hello')

        from unittest import mock
        from guest.hermes.tool_frames import TURN_CLOSE
        from workspaces import bot_channel

        class _RecordingWriter:
            def __init__(self, *, closing=False):
                self.data = bytearray()
                self._closing = closing

            def write(self, chunk):
                self.data.extend(chunk)

            async def drain(self):
                return None

            def is_closing(self):
                return self._closing

            def frames(self):
                return [json.loads(line) for line in self.data.splitlines()]

        with self.subTest('run_guest_tool_cancels_on_cancelled_error_only'):
            rec_writer = _RecordingWriter()
            fake_broker = SimpleNamespace(check=lambda *_a: None, runner_context=False)
            session = bot_channel._TurnV2Session(None, rec_writer, fake_broker, 'ch', turn_seconds=5, attach=None)
            session.guest_ready = True
            call_id = str(uuid4())

            async def cancelled_outcome(*_a, **_kw):
                raise asyncio.CancelledError()

            session._tool_outcome = cancelled_outcome
            with self.assertRaises(asyncio.CancelledError):
                await session.run_guest_tool({'id': call_id, 'name': 'terminal', 'arguments': {'command': 'sleep 10'}}, 1)
            ops = [frame['operation'] for frame in rec_writer.frames()]
            self.assertEqual(ops, ['tool.run', 'tool.cancel'])
            self.assertEqual(rec_writer.frames()[1]['call_id'], call_id)

            bug_writer = _RecordingWriter()
            bug_session = bot_channel._TurnV2Session(None, bug_writer, fake_broker, 'ch', turn_seconds=5, attach=None)
            bug_session.guest_ready = True

            async def bug_outcome(*_a, **_kw):
                raise RuntimeError('post-result bug')

            bug_session._tool_outcome = bug_outcome
            with self.assertRaisesRegex(RuntimeError, 'post-result bug'):
                await bug_session.run_guest_tool({'id': call_id, 'name': 'terminal', 'arguments': {'command': 'ls'}}, 1)
            self.assertEqual([frame['operation'] for frame in bug_writer.frames()], ['tool.run'])

        with self.subTest('drive_turn_closes_on_exception_and_skips_when_closed'):
            rec_writer = _RecordingWriter()
            fake_broker = SimpleNamespace(
                check=lambda *_a: None, runner_context=False, round_limit=4, host_delegation=False)
            session = bot_channel._TurnV2Session(None, rec_writer, fake_broker, 'ch', turn_seconds=5, attach=None)
            session.guest_ready = True
            session.catalog = {'tools': [], 'sha256': '0' * 64}
            session.tools = []

            async def boom(self):
                raise RuntimeError('loop exploded')

            with (
                mock.patch.object(session, '_prepare_catalog', new=mock.AsyncMock(return_value=None)),
                mock.patch.object(session, '_import_notes_if_due', new=mock.AsyncMock(return_value=None)),
                mock.patch('workspaces.bot_turn_loop.TurnLoop.run', new=boom),
            ):
                with self.assertRaisesRegex(RuntimeError, 'loop exploded'):
                    await session.drive_turn({'cache_label': 'lbl', 'correction_limit': 1})
            self.assertEqual(rec_writer.frames(), [TURN_CLOSE])

            closed_writer = _RecordingWriter(closing=True)
            closed_session = bot_channel._TurnV2Session(
                None, closed_writer, fake_broker, 'ch', turn_seconds=5, attach=None)
            closed_session.guest_ready = True
            with (
                mock.patch.object(closed_session, '_prepare_catalog', new=mock.AsyncMock(return_value=None)),
                mock.patch.object(closed_session, '_import_notes_if_due', new=mock.AsyncMock(return_value=None)),
                mock.patch('workspaces.bot_turn_loop.TurnLoop.run', new=boom),
            ):
                with self.assertRaisesRegex(RuntimeError, 'loop exploded'):
                    await closed_session.drive_turn({'cache_label': 'lbl', 'correction_limit': 1})
            self.assertEqual(closed_writer.frames(), [])

        with self.subTest('drive_turn_preserves_close_guest_turn_return_value'):
            rec_writer = _RecordingWriter()
            fake_broker = SimpleNamespace(
                check=lambda *_a: None, runner_context=False, round_limit=4, host_delegation=False)
            session = bot_channel._TurnV2Session(None, rec_writer, fake_broker, 'ch', turn_seconds=5, attach=None)
            session.guest_ready = True
            session.catalog = {'tools': [], 'sha256': '0' * 64}
            session.tools = []

            async def ok_run(self):
                return {'outcome': 'original'}

            async def annotating_close(outcome, *, wait_for_observation=True):
                self.assertTrue(wait_for_observation)
                return {**outcome, 'closed': True}

            with (
                mock.patch.object(session, '_prepare_catalog', new=mock.AsyncMock(return_value=None)),
                mock.patch.object(session, '_import_notes_if_due', new=mock.AsyncMock(return_value=None)),
                mock.patch.object(session, '_close_guest_turn', side_effect=annotating_close),
                mock.patch('workspaces.bot_turn_loop.TurnLoop.run', new=ok_run),
            ):
                result = await session.drive_turn({'cache_label': 'lbl', 'correction_limit': 1})
            self.assertEqual(result, {'outcome': 'original', 'closed': True})
