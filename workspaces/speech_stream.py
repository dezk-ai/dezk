"""Streaming dictation session minting, provider adapters, and WebSocket relay (ADR 0305).

The control plane asks the model-selection registry (action `transcribe_session`) to mint one short-lived
ephemeral transcription token using the company's configured API key. The company key stays inside the
registry process; the ephemeral secret travels only to the loopback chat edge, which opens the upstream
WebSocket and drops the secret once the handshake finishes. The browser connects only to same-origin
`/chat/speech/stream`.

Provider specifics live in closed adapter descriptors here so future streaming providers (such as
AssemblyAI Universal-Streaming v3) plug in without changing the chat edge or browser protocol.
This module is an application guard; the key store and peer-credential checks remain the boundaries.
"""
import asyncio
import base64
from collections import deque
import json
import time

from .firecracker import ProviderDenied
from .model_endpoint import OPENAI_API_BASE
from .speech_transcription import FAILURES, MAX_TEXT_CHARS, endpoint_checked, exchange, failure

STREAM_SESSION_SUFFIX = 'realtime/client_secrets'
STREAM_WS_URL = 'wss://api.openai.com/v1/realtime?intent=transcription'
STREAM_SAMPLE_RATE = 24000
MAX_STREAM_SECONDS = 120
MAX_STREAM_AUDIO_BYTES = STREAM_SAMPLE_RATE * 2 * MAX_STREAM_SECONDS
MAX_CLIENT_MESSAGE_BYTES = 65536
MAX_UPSTREAM_MESSAGE_BYTES = 256 * 1024
SESSION_DEADLINE_SECONDS = 10
MAX_SESSION_ANSWER_BYTES = 16 * 1024
MAX_SECRET_CHARS = 4096
SESSION_REQUEST_FIELDS = {'action', 'tenant', 'endpoint', 'language'}
SERVER_VAD_SILENCE_MS = 500
SERVER_VAD_PREFIX_MS = 300


def supports_streaming(endpoint):
    """Whether a dictation endpoint supports server-side streaming transcription (currently OpenAI Realtime)."""
    if not isinstance(endpoint, dict):
        return False
    if endpoint.get('provider') != 'openai-api' or endpoint.get('base_url') != OPENAI_API_BASE:
        return False
    model = endpoint.get('model')
    if type(model) is not str or not model:
        return False
    return model == 'whisper-1' or (model.startswith('gpt-') and 'transcribe' in model)


def session_request_checked(request):
    """Validate the closed `transcribe_session` registry request."""
    if type(request) is not dict or set(request) != SESSION_REQUEST_FIELDS or request['action'] != 'transcribe_session':
        raise ProviderDenied('Invalid streaming speech request.')
    language = request['language']
    if language is not None and (type(language) is not str or len(language) != 2 or not language.isalpha()
                                 or not language.islower()):
        raise ProviderDenied('Invalid streaming speech request.')
    endpoint = endpoint_checked(request['endpoint'])
    if not supports_streaming(endpoint):
        raise ProviderDenied('Streaming transcription is not supported for this endpoint.')
    return endpoint, language


def _secret_checked(value):
    return (type(value) is str and 1 <= len(value) <= MAX_SECRET_CHARS
            and all(33 <= ord(c) <= 126 for c in value))


def mint_session(endpoint, language, credential, *, deadline=SESSION_DEADLINE_SECONDS, connection=None):
    """Mint one short-lived OpenAI Realtime transcription client secret (GA `/v1/realtime/client_secrets`)."""
    transcription = {'model': endpoint['model']}
    if language:
        transcription['language'] = language
    payload = {
        'expires_after': {'anchor': 'created_at', 'seconds': MAX_STREAM_SECONDS + 60},
        'session': {
            'type': 'transcription',
            'audio': {
                'input': {
                    'format': {'type': 'audio/pcm', 'rate': STREAM_SAMPLE_RATE},
                    'transcription': transcription,
                    'turn_detection': {
                        'type': 'server_vad',
                        'threshold': 0.5,
                        'prefix_padding_ms': SERVER_VAD_PREFIX_MS,
                        'silence_duration_ms': SERVER_VAD_SILENCE_MS,
                    },
                },
            },
        },
    }
    body = json.dumps(payload).encode('utf-8')
    answer = exchange(endpoint, STREAM_SESSION_SUFFIX, body, 'application/json', 'application/json',
                      credential, MAX_SESSION_ANSWER_BYTES, deadline=deadline, connection=connection)
    del credential
    if 'failure' in answer:
        return answer
    try:
        parsed = json.loads(answer['data'])
        if not isinstance(parsed, dict):
            return failure('malformed')
        secret = parsed.get('value')
        expires_at = parsed.get('expires_at')
        if secret is None:
            secret_obj = parsed.get('client_secret')
            if isinstance(secret_obj, dict):
                secret = secret_obj.get('value')
                expires_at = secret_obj.get('expires_at')
    except (ValueError, AttributeError):
        return failure('malformed')
    if not _secret_checked(secret) or type(expires_at) is not int or expires_at < 0:
        return failure('malformed')
    return {'outcome': 'succeeded', 'client_secret': secret, 'expires_at': expires_at}


def session_answer_checked(value):
    """Validate the registry's `transcribe_session` answer."""
    if type(value) is not dict:
        raise ProviderDenied('Invalid streaming speech answer.')
    if (value.get('outcome') == 'succeeded' and set(value) == {'outcome', 'client_secret', 'expires_at'}
            and _secret_checked(value['client_secret']) and type(value['expires_at']) is int
            and value['expires_at'] >= 0):
        return value
    if value.get('outcome') == 'failed' and set(value) == {'outcome', 'failure'} and value['failure'] in FAILURES:
        return value
    raise ProviderDenied('Invalid streaming speech answer.')


def parse_upstream_event(raw_text):
    """Translate one OpenAI Realtime JSON event into a sanitized browser event, or None if ignored.

    Never forwards raw provider errors or arbitrary fields to the browser.
    """
    if type(raw_text) is not str or len(raw_text) > MAX_UPSTREAM_MESSAGE_BYTES:
        return None
    try:
        event = json.loads(raw_text)
    except ValueError:
        return None
    if not isinstance(event, dict):
        return None
    kind = event.get('type')
    if kind == 'conversation.item.input_audio_transcription.delta':
        delta = event.get('delta')
        item_id = event.get('item_id')
        if type(delta) is str and delta and len(delta) <= MAX_TEXT_CHARS:
            return {'type': 'delta', 'item_id': item_id if type(item_id) is str else '', 'text': delta}
        return None
    if kind == 'conversation.item.input_audio_transcription.completed':
        transcript = event.get('transcript')
        item_id = event.get('item_id')
        if type(transcript) is str and len(transcript) <= MAX_TEXT_CHARS:
            return {'type': 'completed', 'item_id': item_id if type(item_id) is str else '', 'text': transcript.strip()}
        return None
    if kind == 'input_audio_buffer.committed':
        item_id = event.get('item_id')
        return {'type': 'committed', 'item_id': item_id if type(item_id) is str else ''}
    if kind == 'input_audio_buffer.cleared':
        return {'type': 'cleared'}
    if kind == 'input_audio_buffer.speech_started':
        return {'type': 'speech_started'}
    if kind == 'input_audio_buffer.speech_stopped':
        return {'type': 'speech_stopped'}
    if kind == 'error':
        err = event.get('error')
        if isinstance(err, dict) and err.get('code') == 'input_audio_buffer_commit_empty':
            return {'type': 'commit_empty'}
        return {'type': 'error', 'error': 'Streaming dictation failed. Falling back to standard dictation.'}
    if kind == 'conversation.item.input_audio_transcription.failed':
        return {'type': 'error', 'error': 'Streaming dictation failed. Falling back to standard dictation.'}
    return None


async def relay_speech_stream(request, csrf, speech_stream, headers):
    """Run one bounded bidirectional WebSocket relay between the browser and OpenAI Realtime transcription.

    Mints an ephemeral session via ``speech_stream['start']``, opens the upstream WebSocket, drops the ephemeral
    secret immediately after handshake, relays bounded PCM16 audio and sanitized transcript events, and always
    reports final duration and outcome via ``speech_stream['finish']``.
    """
    from aiohttp import ClientSession, ClientTimeout, DummyCookieJar, WSMsgType, web
    token = None
    started_at = time.monotonic()
    audio_bytes = 0
    text_chars = 0
    outcome = 'unknown'
    failure_kind = None
    upstream_session = None
    upstream_ws = None
    ws = None
    try:
        try:
            status, info = await speech_stream['start'](request, csrf, {'language': None})
        except (OSError, TimeoutError):
            raise web.HTTPServiceUnavailable(headers={**headers, 'Retry-After': '1'}) from None
        if status != 200:
            return web.json_response(
                {'error': info.get('error', 'Streaming dictation is unavailable.')},
                status=status, headers=headers)
        client_secret = info.get('client_secret')
        token = info.get('token')
        if type(client_secret) is not str or not client_secret or type(token) is not str or not token:
            raise web.HTTPBadGateway(headers=headers)
        connect = speech_stream.get('connect')
        try:
            if connect is not None:
                upstream_ws = await connect(client_secret)
            else:
                upstream_session = ClientSession(
                    timeout=ClientTimeout(total=None, sock_connect=10, sock_read=30),
                    cookie_jar=DummyCookieJar())
                upstream_ws = await upstream_session.ws_connect(
                    STREAM_WS_URL,
                    headers={'Authorization': f'Bearer {client_secret}'},
                    max_msg_size=MAX_UPSTREAM_MESSAGE_BYTES,
                    heartbeat=15)
        except Exception:
            outcome, failure_kind = 'failed', 'unreachable'
            raise web.HTTPBadGateway(headers=headers) from None
        finally:
            del client_secret
        ws = web.WebSocketResponse(max_msg_size=MAX_CLIENT_MESSAGE_BYTES, heartbeat=15)
        await ws.prepare(request)
        await ws.send_json({'type': 'ready'})
        outcome = 'succeeded'
        clear_kinds = deque()

        async def client_to_upstream():
            nonlocal audio_bytes
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    data = msg.data
                    if not data or len(data) > MAX_CLIENT_MESSAGE_BYTES or len(data) % 2 != 0:
                        continue
                    if audio_bytes + len(data) > MAX_STREAM_AUDIO_BYTES:
                        break
                    audio_bytes += len(data)
                    await upstream_ws.send_json({
                        'type': 'input_audio_buffer.append',
                        'audio': base64.b64encode(data).decode('ascii'),
                    })
                elif msg.type == WSMsgType.TEXT:
                    try:
                        cmd = json.loads(msg.data)
                    except ValueError:
                        continue
                    if not isinstance(cmd, dict):
                        continue
                    kind = cmd.get('type')
                    if kind == 'commit' and len(clear_kinds) < 64:
                        # Follow commit with clear so OpenAI emits input_audio_buffer.cleared strictly after any
                        # input_audio_buffer.committed (or commit_empty) for audio sent before commit.
                        clear_kinds.append('commit_synced')
                        await upstream_ws.send_json({'type': 'input_audio_buffer.commit'})
                        await upstream_ws.send_json({'type': 'input_audio_buffer.clear'})
                    elif kind == 'clear' and len(clear_kinds) < 64:
                        clear_kinds.append('clear')
                        await upstream_ws.send_json({'type': 'input_audio_buffer.clear'})
                elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                    break

        async def upstream_to_client():
            nonlocal text_chars, outcome, failure_kind
            async for msg in upstream_ws:
                if msg.type == WSMsgType.TEXT:
                    parsed = parse_upstream_event(msg.data)
                    if parsed is None:
                        continue
                    if parsed['type'] == 'commit_empty':
                        continue
                    if parsed['type'] == 'cleared':
                        if clear_kinds and clear_kinds.popleft() == 'commit_synced' and not ws.closed:
                            await ws.send_json({'type': 'commit_synced'})
                        continue
                    if parsed['type'] == 'completed':
                        text_chars = min(MAX_TEXT_CHARS, text_chars + len(parsed['text']))
                    elif parsed['type'] == 'error':
                        outcome, failure_kind = 'failed', 'provider-error'
                    if not ws.closed:
                        await ws.send_json(parsed)
                elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                    break

        t1 = asyncio.create_task(client_to_upstream())
        t2 = asyncio.create_task(upstream_to_client())
        done, pending = await asyncio.wait({t1, t2}, timeout=MAX_STREAM_SECONDS,
                                           return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, (asyncio.CancelledError, ConnectionResetError)):
                outcome, failure_kind = 'failed', 'provider-error'
        return ws
    finally:
        if ws is not None and not ws.closed:
            try:
                await ws.close()
            except Exception:
                pass
        if upstream_ws is not None and not upstream_ws.closed:
            try:
                await upstream_ws.close()
            except Exception:
                pass
        if upstream_session is not None:
            try:
                await upstream_session.close()
            except Exception:
                pass
        if token is not None:
            try:
                await speech_stream['finish'](request, csrf, {
                    'token': token,
                    'seconds': round(max(0.0, time.monotonic() - started_at), 2),
                    'audio_bytes': audio_bytes,
                    'text_chars': text_chars,
                    'outcome': outcome,
                    'failure': failure_kind,
                })
            except Exception:
                pass
