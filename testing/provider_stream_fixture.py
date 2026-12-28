"""Raw provider streams for the real model transports, framed as each provider sends them.

Not collected by the test runner. Each ``ProviderStream`` holds a real transport with its own request, and the bytes
of its provider: thinking text, a tool call in pieces, quiet chunks that show no work, and a full answer.
"""
from dataclasses import dataclass
import json
import struct
from unittest.mock import AsyncMock
from uuid import uuid4
import zlib

from workspaces.model_endpoint_transport import select_endpoint_profile, select_endpoint_transport

PRIVATE = 'private plan'
TOOL = {'type': 'function', 'function': {'name': 'test_number', 'description': 'Synthetic number.', 'parameters': {
    'type': 'object', 'properties': {'text': {'type': 'string'}}, 'additionalProperties': False}}}
KEY = {'handle': str(uuid4()), 'provider_workspace': 'test', 'key_id': 'test', 'key_version': 1}
PIECES = ('{"text": "', 'one ', 'two"}')


@dataclass
class ProviderStream:
    name: str
    transport: object
    payload: dict
    credential: dict
    content_type: str
    thinking: list  # Chunks from the start of the stream.
    call: list      # Chunks after the thinking.
    call_end: bytes
    quiet: list     # Keepalives and empty deltas, which can follow the first thinking chunk.
    answer: bytes   # A whole stream that answers ``done``.
    hidden: tuple = ()  # In place of ``thinking``: Claude keeps its thinking text back and sends empty deltas.


def sse(*values, named=False):
    return ''.join((f"event: {value['type']}\n" if named else '') + f'data: {json.dumps(value)}\n\n'
                   for value in values).encode()


def _chat():
    def chunk(finish=None, **delta):
        return sse({'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]})

    def end(finish):
        return (chunk(finish) + sse({'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 3}})
                + b'data: [DONE]\n\n')

    def call(arguments, **function):
        return chunk(tool_calls=[{'index': 0, 'function': {**function, 'arguments': arguments}}])
    return {
        'thinking': [chunk(reasoning_content=PRIVATE), chunk(reasoning=PRIVATE),
                     chunk(reasoning_details=[{'type': 'reasoning.text', 'text': PRIVATE}])],
        'call': [call(PIECES[0], name='test_number'), *map(call, PIECES[1:])], 'call_end': end('tool_calls'),
        'quiet': [b': keepalive\n\n', chunk(role='assistant', content=''), chunk(reasoning_content='', reasoning=None),
                  chunk(reasoning_details=[{'type': 'reasoning.text', 'text': ''}]), call('')],
        'answer': chunk(content='done') + end('stop')}


def _responses():
    def end(**fields):
        return sse(*([fields] if fields else []), {'type': 'response.completed', 'response': {
            'usage': {'input_tokens': 5, 'output_tokens': 3}}})
    delta = 'response.function_call_arguments.delta'
    return {
        'thinking': [sse({'type': f'response.{kind}.delta', 'delta': PRIVATE})
                     for kind in ('reasoning_text', 'reasoning_summary_text')],
        'call': [sse({'type': delta, 'delta': piece}) for piece in PIECES],
        'call_end': end(type='response.output_item.done', item={
            'type': 'function_call', 'name': 'test_number', 'arguments': ''.join(PIECES)}),
        'quiet': [b': keepalive\n\n', sse({'type': 'response.in_progress'}), sse({'type': delta, 'delta': ''}),
                  sse({'type': 'response.reasoning_summary_text.delta', 'delta': ''})],
        'answer': end(type='response.output_text.delta', delta='done')}


def _anthropic(model):
    def event(kind, **fields):
        return sse({'type': kind, **fields}, named=True)

    def block(index, start, *deltas):
        return [event('content_block_start', index=index, content_block=start),
                *(event('content_block_delta', index=index, delta=delta) for delta in deltas)]

    def end(index, reason):
        return (event('content_block_stop', index=index)
                + event('message_delta', delta={'stop_reason': reason, 'stop_sequence': None},
                        usage={'output_tokens': 3}) + event('message_stop'))

    def pieces(*texts):
        return [{'type': 'input_json_delta', 'partial_json': text} for text in texts]
    start = event('message_start', message={'id': 'm', 'model': model, 'usage': {'input_tokens': 5}})
    opened, thought, signed, empty = block(0, {'type': 'thinking', 'thinking': '', 'signature': ''},
                                           {'type': 'thinking_delta', 'thinking': PRIVATE},
                                           {'type': 'signature_delta', 'signature': 'signed'},
                                           {'type': 'thinking_delta', 'thinking': ''})
    used, *arguments = block(1, {'type': 'tool_use', 'id': 'toolu_1', 'name': 'test_number', 'input': {}},
                             *pieces(*PIECES))
    return {
        'thinking': [start + opened + thought, signed], 'hidden': [start + opened, empty, empty, empty, signed],
        'call': [event('content_block_stop', index=0) + used, *arguments], 'call_end': end(1, 'tool_use'),
        'quiet': [event('ping'), b': keepalive\n\n',
                  *block(1, {'type': 'text', 'text': ''}, {'type': 'text_delta', 'text': ''})],
        'answer': start + b''.join(block(0, {'type': 'text', 'text': ''}, {'type': 'text_delta', 'text': 'done'}))
        + end(0, 'end_turn')}


def _bedrock():
    def event(kind, **value):
        headers = b''.join(bytes([len(name)]) + name.encode() + b'\x07' + struct.pack('!H', len(text)) + text.encode()
                           for name, text in ((':message-type', 'event'), (':event-type', kind),
                                              (':content-type', 'application/json')))
        payload = json.dumps(value).encode()
        prelude = struct.pack('!II', 16 + len(headers) + len(payload), len(headers))
        body = prelude + struct.pack('!I', zlib.crc32(prelude)) + headers + payload
        return body + struct.pack('!I', zlib.crc32(body))

    def delta(index, **value):
        return event('contentBlockDelta', contentBlockIndex=index, delta=value)

    def end(index, reason):
        return (event('contentBlockStop', contentBlockIndex=index) + event('messageStop', stopReason=reason)
                + event('metadata', usage={'inputTokens': 5, 'outputTokens': 3}))
    start, empty = event('messageStart', role='assistant'), delta(0, reasoningContent={'text': ''})
    signed = delta(0, reasoningContent={'signature': 'signed'})
    return {
        'thinking': [start + delta(0, reasoningContent={'text': PRIVATE}), signed],
        'hidden': [start, empty, empty, empty, signed],
        'call': [event('contentBlockStop', contentBlockIndex=0) + event(
            'contentBlockStart', contentBlockIndex=1, start={'toolUse': {'toolUseId': 't', 'name': 'test_number'}}),
            *(delta(1, toolUse={'input': piece}) for piece in PIECES)], 'call_end': end(1, 'tool_use'),
        'quiet': [delta(1, text=''), delta(1, text='')],
        'answer': start + delta(0, text='done') + end(0, 'end_turn')}


def _ollama(model):
    def line(done=False, **message):
        ended = {'done_reason': 'stop', 'prompt_eval_count': 5, 'eval_count': 3} if done else {}
        return json.dumps({'model': model, 'message': {'role': 'assistant', 'content': '', **message},
                           'done': done, **ended}).encode() + b'\n'
    return {
        'thinking': [line(thinking=PRIVATE), line(thinking=PRIVATE)],
        # Ollama sends each call whole.
        'call': [line(tool_calls=[{'function': {'name': 'test_number', 'arguments': {'text': text}}}])
                 for text in ('one', 'two')],
        'call_end': line(done=True), 'quiet': [line(), line(thinking=''), line(tool_calls=[])],
        'answer': line(content='done') + line(done=True)}


def provider_streams():
    """One stream for each wire format that a registered endpoint uses."""
    aws = {**{name: KEY[name] for name in ('provider_workspace', 'key_id', 'key_version')},
           'access_key_id': 'TESTBEDROCKKEY000001', 'secret_access_key': 'test-secret', 'session_token': None}
    keyed = {**{name: KEY[name] for name in ('provider_workspace', 'key_id', 'key_version')}, 'api_key': 'test-secret'}
    context = {'instructions': 'Host.', 'messages': [{'role': 'user', 'content': 'hello'}], 'tools': [TOOL]}
    sse_type, claude = 'text/event-stream', 'claude-sonnet-5-5'
    for kind, model, base_url, credential, content_type, chunks in (
            ('llama-server', 'served', 'http://192.0.2.1:8080', None, sse_type, _chat()),
            ('openai', 'served', 'https://vllm.example', keyed, sse_type, _chat()),
            ('openai', 'gpt-synthetic-1', 'https://api.openai.com', keyed, sse_type, _responses()),
            ('anthropic', claude, 'https://api.anthropic.com', keyed, sse_type, _anthropic(claude)),
            ('bedrock', 'anthropic.claude-sonnet-4-5-20250929-v1:0',
             'https://bedrock-runtime.us-east-1.amazonaws.com', aws, 'application/vnd.amazon.eventstream', _bedrock()),
            ('ollama', 'served', 'https://ollama.example', None, 'application/x-ndjson', _ollama('served'))):
        endpoint = {'revision': 1, 'label': 'test', 'kind': kind, 'base_url': base_url, 'model': model,
                    'context_tokens': 65536, 'max_output_tokens': 1024,
                    'digest': 'a' * 64 if kind == 'ollama' else None, 'key': KEY if credential else None}
        profile = select_endpoint_profile(endpoint)
        transport = select_endpoint_transport(endpoint, profile, gate=None, sock_read_timeout=270)
        transport.preflight = AsyncMock()
        yield ProviderStream(f'{kind} {model}', transport, profile.request(context)[0], credential, content_type, **chunks)


def provider_session(content_type, chunks):
    """A stand-in for ``aiohttp.ClientSession``: each POST streams the next iterator that ``chunks()`` gives."""
    class Reply:
        status, headers = 200, {}

        def __init__(self, *_args, **_kwargs):
            self.content_type, self.content = content_type, self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def post(self, *_args, **_kwargs):
            return Reply()

        def iter_chunked(self, _size):
            return chunks()
    return Reply
