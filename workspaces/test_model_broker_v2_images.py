"""ADR 0141 amendment 2026-10-09: a vision model sees the message's images."""
from testing.model_broker_v2_fixture import BatchTransport, ModelBrokerV2Fixture, ToolProfile, completed, text_event

IMAGE = {'name': 'photo.png', 'media_type': 'image/png', 'data': 'iVBORw0KGgo='}


class VisionProfile(ToolProfile):
    accepts_images = True

    def request(self, context, *, allow_tools=True):
        return {'context': context, 'allow_tools': allow_tools}, 1024, 1088


class TurnImageTests(ModelBrokerV2Fixture):
    def setUp(self):
        super().setUp()
        self.reads = []
        context = self.agent_context
        self.agent_context = lambda grant: {**context(grant), 'base_cursor': 2, 'attachments': ['photo.png']}

    def reader(self, grant):
        self.reads.append(grant['message'])
        return [dict(IMAGE)]

    async def run_turn(self, profile, rounds=1):
        transport = BatchTransport([completed(text_event('A cat.')) for _ in range(rounds)])
        broker = self.broker(transport, profile=profile, attachment_images=self.reader)
        broker.turn('trusted')
        await broker.respond_v2('trusted', self.request(), deliver=self.deliver)
        return transport

    def sent_messages(self, transport):
        return transport.calls[0][0]['context']['messages']

    def restricted_route(self):
        """Note: the route of a run whose route refuses a prepared image; the open edition has no class routing
        (docs/editions.md), and a test that reruns these tests gives its own."""
        return None

    async def test_the_current_message_carries_its_images_for_a_vision_model(self):
        transport = await self.run_turn(VisionProfile())
        message = next(item for item in self.sent_messages(transport) if item.get('content') == 'hello')
        self.assertEqual(message['images'], [{'media_type': 'image/png', 'data': 'iVBORw0KGgo='}])
        self.assertEqual(self.reads, [self.grant['message']])
        # The transcript never holds the image.
        self.assertNotIn('iVBORw0KGgo=', repr(self.records))
        for wrapper in (None, 'single', 'array'):
            with self.subTest(wrapper=wrapper):
                await self.check_workspace_turn(wrapper=wrapper)

    def check_workspace_guards(self):
        from copy import deepcopy
        from uuid import uuid4
        from guest.hermes.workspace_images import IMAGE_LIMIT, png_dimensions, valid_arguments
        from .firecracker import ProviderDenied
        from .model_workspace_images import WorkspaceImageExecutor
        arguments = {'image_url': 'page.png', 'question': 'Check the table.'}
        self.assertTrue(valid_arguments(arguments))
        for change in ({'image_url': '../page.png'}, {'image_url': '/run/workspace/home-other/page.png'},
                       {'image_url': 'https://example.invalid/page.png'}, {'image_url': 'data:image/png;base64,x'},
                       {'image_url': '/etc/passwd'}, {'question': 'x' * 4097}, {'region': [0, 0, 0, 1]},
                       {'region': [False, 0, 1, 1]}, {'region': None}, {'extra': True}):
            with self.subTest(arguments=change):
                self.assertFalse(valid_arguments({**arguments, **change}))
        good = synthetic_png()
        self.assertEqual(png_dimensions(good), (2, 2))
        for bad in (good[:-1], good + b'extra', good[:29] + b'bad!' + good[33:],
                    synthetic_png(width=1025), b'JPEG', b'x' * (IMAGE_LIMIT + 1)):
            with self.subTest(image_length=len(bad)), self.assertRaises(ValueError):
                png_dimensions(bad)
        executor = WorkspaceImageExecutor()
        call = {'id': str(uuid4()), 'name': 'vision_analyze', 'arguments': arguments}
        image_transfer(executor.step, self.grant, call, good)
        self.assertEqual(executor.images_for(self.grant, []), {})
        result = executor.execute(self.grant, {}, call)
        record = {'origin': 'host-observed', 'record': {'type': 'tool_result',
                  'tool_call_id': call['id'], 'name': call['name'], 'content': result}}
        expected = {call['id']: [{'media_type': 'image/png', 'data': encoded_image(good)}]}
        self.assertEqual(executor.images_for(self.grant, [record]), expected)
        for key in ('run', 'generation', 'owner'):
            grant = deepcopy(self.grant)
            grant[key] = ({**grant[key], 'subject': str(uuid4())} if key == 'owner'
                          else grant[key] + 1 if key == 'generation' else str(uuid4()))
            with self.subTest(binding=key), self.assertRaises(ProviderDenied):
                executor.images_for(grant, [record])
        for bad in ({**record, 'origin': 'guest-declared'},
                    {**record, 'record': {**record['record'], 'content': '{}'}}):
            with self.assertRaises(ProviderDenied):
                executor.images_for(self.grant, [bad])
        for _ in range(3):
            other = {**call, 'id': str(uuid4())}
            image_transfer(executor.step, self.grant, other, good)
            executor.execute(self.grant, {}, other)
        fifth = {**call, 'id': str(uuid4())}
        self.assertTrue(executor.step(self.grant, fifth, 'begin', {
            'transfer': str(uuid4()), 'size': len(good), 'sha256': digest(good)})['final'])
        self.assertIn('image-limit', executor.execute(self.grant, {}, fifth))
        for field, value in (('offset', 1), ('sha256', '0' * 64)):
            broken = WorkspaceImageExecutor()
            fresh = {**call, 'id': str(uuid4())}
            transfer = str(uuid4())
            broken.step(self.grant, fresh, 'begin', {'transfer': transfer, 'size': len(good), 'sha256': digest(good)})
            payload = {'transfer': transfer, 'offset': 0, 'data': encoded_image(good), 'sha256': digest(good)}
            payload[field] = value
            with self.subTest(chunk=field), self.assertRaises(ProviderDenied):
                broken.step(self.grant, fresh, 'chunk', payload)
            self.assertEqual(broken.images_for(self.grant, []), {})

    async def check_workspace_turn(self, *, wrapper=None):
        from copy import deepcopy
        from types import SimpleNamespace
        from unittest.mock import Mock
        from uuid import uuid4
        from .anthropic_model import AnthropicProfileV2
        from testing.model_broker_v2_fixture import tool_event
        from .model_protocol import encode_context
        from .model_workspace_images import WorkspaceImageExecutor, workspace_image_host_tools
        from .worker_assembly import file_results_image, file_show_tools, workspace_images_image
        fixture = ModelBrokerV2Fixture.sharing(self)
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        first, second = str(uuid4()), str(uuid4())
        arguments = {'image_url': 'page.png', 'question': 'Check the table.'}
        outside = {**arguments, 'image_url': 'outside.png'}
        from guest.hermes.catalog import BRIDGE_DECLARATIONS
        declarations = list(deepcopy(BRIDGE_DECLARATIONS)) if wrapper else []
        name = 'tool_call' if wrapper else 'vision_analyze'
        def wire_arguments(actual):
            return {'calls': [{'name': 'vision_analyze', 'arguments': actual}]} if wrapper else actual
        transport = BatchTransport([completed(tool_event(first, name, wire_arguments(arguments))),
                                    completed(tool_event(second, name, wire_arguments(outside))),
                                    completed(text_event('The page has the expected table.'))])
        executor = WorkspaceImageExecutor()
        audit = Mock(side_effect=fixture.audit)
        broker = fixture.broker(transport, profile=ToolImageProfile(), audit=audit,
                                host_tools=workspace_image_host_tools(executor))
        broker.turn('trusted')
        request = fixture.request(tools=declarations)
        result = await broker.respond_v2('trusted', request, deliver=fixture.deliver)
        self.assertEqual(result['outcome'], 'tool_results_required')
        page = synthetic_png()
        bridge_copy(self, fixture, broker, request, first, arguments, page, wrapper=wrapper)
        # Exact host-observed completion is required before a provider sees pixels.
        self.assertEqual(len(executor.images_for(fixture.grant, fixture.records)), 1)
        request = fixture.request(2, tools=declarations)
        result = await broker.respond_v2('trusted', request, deliver=fixture.deliver)
        self.assertEqual(result['outcome'], 'tool_results_required')
        refused = bridge_copy(self, fixture, broker, request, second, outside, page, unavailable=True, wrapper=wrapper)
        self.assertIn('source-unavailable', refused)
        result = await broker.respond_v2('trusted', fixture.request(3, tools=declarations), deliver=fixture.deliver)
        self.assertEqual(result['outcome'], 'completed')
        images = []
        for payload, _credential in transport.calls[1:]:
            image_result = next(message for message in payload['context']['messages']
                                if message.get('tool_call_id') == first)
            self.assertEqual(image_result['images'], [{'media_type': 'image/png', 'data': encoded_image(page)}])
            blocks = [block for message in payload['provider']['messages'] for block in message['content']
                      if block['type'] == 'tool_result' and block['tool_use_id'] == first]
            self.assertEqual(len(blocks), 1)
            self.assertEqual(blocks[0]['content'][0], {'type': 'image', 'source': {
                'type': 'base64', 'media_type': 'image/png', 'data': encoded_image(page)}})
            images.append(blocks[0])
        self.assertEqual(images[0], images[1])  # Stable position/content across later tool rounds.
        self.assertNotIn(encoded_image(page), repr(fixture.records))
        self.assertNotIn(encoded_image(page), repr(audit.call_args_list))
        context = deepcopy(transport.calls[1][0]['context'])
        changed = deepcopy(context)
        next(message for message in changed['messages'] if message.get('tool_call_id') == first)['images'][0]['data'] = encoded_image(synthetic_png(colour=77))
        self.assertNotEqual(encode_context(context), encode_context(changed))
        text_only = deepcopy(context)
        for message in text_only['messages']:
            message.pop('images', None)
        profile = AnthropicProfileV2()
        self.assertGreaterEqual(profile.request(context)[1] - profile.request(text_only)[1], 2000)
        mode, session = SimpleNamespace(protocol_version=2), SimpleNamespace(content=Mock())
        for profile, offered in ((ToolProfile(), False), (VisionProfile(), False),
                                 (SimpleNamespace(accepts_tool_images='yes'), False),
                                 (AnthropicProfileV2(), True)):
            table = file_show_tools({'host_file_show_tools': True, 'host_workspace_image_tools': True},
                                    session=session, mode=mode, profile=profile)
            self.assertEqual('vision_analyze' in table, offered)
            self.assertIn('file.show', table)
        self.assertIsNone(file_show_tools({}, session=session, mode=mode, profile=AnthropicProfileV2()))
        self.assertNotIn('vision_analyze', file_show_tools(
            {'host_file_show_tools': True, 'host_workspace_image_tools': True, 'room_turn': str(uuid4())},
            session=session, mode=mode, profile=AnthropicProfileV2()))
        self.assertNotIn('vision_analyze', file_show_tools(
            {'host_file_show_tools': True}, session=session, mode=mode, profile=AnthropicProfileV2()))
        for revision, expected in ((None, False), ('', False), ('base:workspace-images-v10', False),
                                   ('base:workspace-images-v1', True)):
            self.assertEqual(workspace_images_image(revision), expected)
        self.assertEqual([file_results_image(item) for item in (None, 'base:workspace-images-v1', 'base:file-show-results-v1')],
                         [False, False, True])
        from .firecracker import ProviderDenied
        with self.assertRaises(ProviderDenied):
            file_show_tools({'host_file_show_tools': True, 'host_workspace_image_tools': 'true'},
                            session=session, mode=mode, profile=AnthropicProfileV2())
        self.assertNotIn('images', broker._with_workspace_images(fixture.grant, fixture.records, {
            'messages': [{'role': 'tool', 'tool_call_id': first, 'name': name, 'content': 'redacted'}]})['messages'][0])
        # Replayed signed thinking keeps the image inside the same tool result.
        from .anthropic_model import OPUS_THINKING_MODEL
        thinking = AnthropicProfileV2(model=OPUS_THINKING_MODEL)
        signed = [{'type': 'thinking', 'thinking': '', 'signature': 'synthetic-signature'},
                  {'type': 'tool_use', 'id': 'toolu_image_native', 'name': name, 'input': wire_arguments(arguments)}]
        thinking.remember_tool_response(signed, {first: {
            'provider_id': 'toolu_image_native', 'name': name, 'alias': name,
            'arguments': wire_arguments(arguments)}})
        previous = None
        for value in transport.calls[1:]:
            body, _, _ = thinking.request(value[0]['context'])
            uses = [block for message in body['messages'] for block in message['content']
                    if block['type'] == 'thinking']
            self.assertEqual(uses, [signed[0]])
            result = next(block for message in body['messages'] for block in message['content']
                          if block['type'] == 'tool_result' and block['tool_use_id'] == 'toolu_image_native')
            if previous is not None:
                self.assertEqual(result, previous)
            previous = result
        if wrapper:
            return
        # A routing or policy refusal with an already prepared image makes no call.
        denied = ModelBrokerV2Fixture.sharing(self)
        denied.setUp()
        self.addCleanup(denied.doCleanups)
        identifier = str(uuid4())
        blocked_transport = BatchTransport([completed(tool_event(identifier, 'vision_analyze', arguments))])
        blocked_images = WorkspaceImageExecutor()
        credential = Mock(return_value='synthetic-host-credential')
        guarded = denied.broker(blocked_transport, profile=ToolImageProfile(), credential=credential,
                                host_tools=workspace_image_host_tools(blocked_images))
        guarded.turn('trusted')
        first_request = denied.request()
        await guarded.respond_v2('trusted', first_request, deliver=denied.deliver)
        bridge_copy(self, denied, guarded, first_request, identifier, arguments, page)
        route = self.restricted_route()
        if route is not None:
            guarded.turn_route = route
            with self.assertRaises(ProviderDenied):
                await guarded.respond_v2('trusted', denied.request(2), deliver=denied.deliver)
            self.assertEqual(len(blocked_transport.calls), 1)
            self.assertEqual(credential.call_count, 1)
            guarded.turn_route = None
        denied.policy_effect = 'deny'
        with self.assertRaisesRegex(ProviderDenied, 'policy decision denied'):
            await guarded.respond_v2('trusted', denied.request(2), deliver=denied.deliver)
        self.assertEqual(len(blocked_transport.calls), 1)
        self.assertEqual(credential.call_count, 1)
        self.check_workspace_guards()


class ToolImageProfile(VisionProfile):
    accepts_tool_images = True

    def request(self, context, *, allow_tools=True):
        from .anthropic_model import AnthropicProfileV2
        provider, _bound, _reserve = AnthropicProfileV2().request(context, allow_tools=allow_tools)
        # This fixture keeps synthetic quota units; the real serializer is exercised.
        return {'context': context, 'provider': provider}, 1024, 1088


def digest(data):
    import hashlib
    return hashlib.sha256(data).hexdigest()


def encoded_image(data):
    import base64
    return base64.b64encode(data).decode('ascii')


def synthetic_png(width=2, height=2, colour=19):
    import struct
    import zlib
    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))
    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    pixels = (b'\0' + bytes((colour, 33, 45)) * width) * height
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header) + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b'')


def image_transfer(step, grant, call, data):
    from uuid import uuid4
    transfer = str(uuid4())
    step(grant, call, 'begin', {'transfer': transfer, 'size': len(data), 'sha256': digest(data)})
    step(grant, call, 'chunk', {'transfer': transfer, 'offset': 0, 'data': encoded_image(data), 'sha256': digest(data)})
    return step(grant, call, 'finish', {'transfer': transfer})


def bridge_copy(test, fixture, broker, request, call_id, arguments, data, unavailable=False, wrapper=None):
    import json
    import threading
    from types import SimpleNamespace
    from unittest.mock import patch
    from guest.hermes import bridge as guest
    replies, frames, selected = [], [], {}
    def send(raw):
        frame = json.loads(raw)
        frames.append(frame)
        operation = frame['operation']
        if operation == 'tool.call':
            selected.update(frame)
            return
        stage = 'source-error' if operation == 'tool.copy.error' else operation.rsplit('.', 1)[-1]
        payload = {key: value for key, value in frame.items()
                   if key not in ('operation', 'schema', 'request', 'round', 'call_id')}
        result = broker.file_show_step('trusted', selected, stage, payload)
        if result['final']:
            replies.append(broker.call_tool('trusted', selected))
        else:
            replies.append({'operation': 'tool.copy.ack', 'schema': 1, 'request': request['request'],
                            'round': request['round'], 'call_id': call_id, 'transfer': frame['transfer'],
                            'next_offset': result['next_offset']})
    bridge = object.__new__(guest.TurnBridge)
    bridge.connection, bridge.reader = SimpleNamespace(sendall=send), SimpleNamespace(read=lambda: replies.pop(0))
    bridge.turn, bridge._lock, bridge._fatal_error = {'schema': 2}, threading.Lock(), None
    bridge._own_round, bridge._host_results = request['round'], {}
    observed = next(call for call in broker._outstanding(fixture.records) if call['id'] == call_id)
    wire = broker._bridge_call(observed)
    bridge._pending_calls = (wire,)
    bridge.request_id_for_round = lambda _round: request['request']
    root = fixture.root / 'image-home'
    root.mkdir(exist_ok=True)
    (root / 'page.png').write_bytes(data)
    secret = fixture.root / 'outside-file.png'
    secret.write_bytes(b'out-of-workspace-sentinel')
    if unavailable:
        (root / 'outside.png').symlink_to(secret)
    def prepared(source, actual):
        test.assertEqual(source.read(), data)
        test.assertEqual(actual, arguments)
        return data
    with patch.object(guest, 'COPY_WORKSPACE_ROOT', root), \
            patch('guest.hermes.workspace_images.prepare_image', side_effect=prepared) as prepare:
        invoked = ({'name': 'vision_analyze', 'arguments': arguments} if wrapper == 'single'
                   else wire['arguments'])
        result = bridge.call_tool(wire['name'], invoked)
    test.assertEqual(prepare.call_count, 0 if unavailable else 1)
    test.assertNotIn('out-of-workspace-sentinel', repr(frames))
    test.assertEqual(frames[0]['arguments'], wire['arguments'])
    return result
