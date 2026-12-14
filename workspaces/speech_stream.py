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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import json
import time
from urllib.parse import quote

from .errors import ProviderDenied
from .model_endpoint import OPENAI_API_BASE
from .speech_transcription import DEEPGRAM_API_BASE, FAILURES, MAX_TEXT_CHARS, endpoint_checked, exchange, failure, model_checked

STREAM_SESSION_SUFFIX = 'realtime/client_secrets'
STREAM_WS_URL = 'wss://api.openai.com/v1/realtime?intent=transcription'
DEEPGRAM_GRANT_PATH = '/v1/auth/grant'
DEEPGRAM_STREAM_WS_BASE = 'wss://api.deepgram.com/v1/listen'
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


def stream_dialect(endpoint):
    """Streaming transcription dialect (`'openai'` or `'deepgram'`), or None when batch-only."""
    if not isinstance(endpoint, dict):
        return None
    provider = endpoint.get('provider')
    base_url = endpoint.get('base_url')
    model = endpoint.get('model')
    if type(model) is not str or not model:
        return None
    if provider == 'openai-api' and base_url == OPENAI_API_BASE:
        if model == 'whisper-1' or (model.startswith('gpt-') and 'transcribe' in model):
            return 'openai'
        return None
    if provider == 'openai' and base_url == DEEPGRAM_API_BASE:
        if model.startswith(('nova-', 'flux-')):
            return 'deepgram'
    return None


def supports_streaming(endpoint):
    """Whether a dictation endpoint supports server-side streaming transcription (OpenAI Realtime or Deepgram)."""
    return stream_dialect(endpoint) is not None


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


def _mint_exchange_json(endpoint, suffix, body, credential, *, deadline, connection, **exchange_kwargs):
    """Post one streaming-session request to the provider and parse its JSON dict body."""
    answer = exchange(endpoint, suffix, body, 'application/json', 'application/json',
                      credential, MAX_SESSION_ANSWER_BYTES, deadline=deadline, connection=connection,
                      **exchange_kwargs)
    del credential
    if 'failure' in answer:
        return None, answer
    try:
        parsed = json.loads(answer['data'])
    except (ValueError, AttributeError):
        return None, failure('malformed')
    if not isinstance(parsed, dict):
        return None, failure('malformed')
    return parsed, None


def _mint_deepgram_session(endpoint, language, credential, *, deadline=SESSION_DEADLINE_SECONDS, connection=None):
    """Mint one short-lived Deepgram `/v1/auth/grant` ephemeral streaming token."""
    parsed, err = _mint_exchange_json(
        endpoint, '', b'{}', credential, deadline=deadline, connection=connection,
        auth_header=('Authorization', 'Token ' + credential), path=DEEPGRAM_GRANT_PATH)
    del credential
    if err is not None:
        return err
    secret = parsed.get('access_token')
    expires_in = parsed.get('expires_in')
    if not _secret_checked(secret) or type(expires_in) not in (int, float) or expires_in <= 0:
        return failure('malformed')
    return {'outcome': 'succeeded', 'client_secret': secret, 'expires_at': int(time.time()) + int(expires_in)}


def _mint_openai_session(endpoint, language, credential, *, deadline=SESSION_DEADLINE_SECONDS, connection=None):
    """Mint one short-lived OpenAI Realtime transcription client secret."""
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
    parsed, err = _mint_exchange_json(
        endpoint, STREAM_SESSION_SUFFIX, body, credential, deadline=deadline, connection=connection)
    del credential
    if err is not None:
        return err
    secret = parsed.get('value')
    expires_at = parsed.get('expires_at')
    if secret is None:
        secret_obj = parsed.get('client_secret')
        if isinstance(secret_obj, dict):
            secret = secret_obj.get('value')
            expires_at = secret_obj.get('expires_at')
    if not _secret_checked(secret) or type(expires_at) is not int or expires_at < 0:
        return failure('malformed')
    return {'outcome': 'succeeded', 'client_secret': secret, 'expires_at': expires_at}


def mint_session(endpoint, language, credential, *, deadline=SESSION_DEADLINE_SECONDS, connection=None):
    """Mint one short-lived ephemeral streaming transcription token (OpenAI Realtime or Deepgram `/v1/auth/grant`)."""
    adapter = _ADAPTERS[stream_dialect(endpoint) or 'openai']
    return adapter.mint_session(endpoint, language, credential, deadline=deadline, connection=connection)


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


def parse_deepgram_event(raw_text, segment_id):
    """Translate one Deepgram live streaming JSON event into sanitized browser events (possibly empty)."""
    if type(raw_text) is not str or len(raw_text) > MAX_UPSTREAM_MESSAGE_BYTES:
        return []
    try:
        event = json.loads(raw_text)
    except ValueError:
        return []
    if not isinstance(event, dict):
        return []
    kind = event.get('type')
    if kind == 'SpeechStarted':
        return [{'type': 'speech_started'}]
    if kind == 'Error':
        return [{'type': 'error', 'error': 'Streaming dictation failed. Falling back to standard dictation.'}]
    if kind != 'Results':
        return []
    channel = event.get('channel')
    if not isinstance(channel, dict):
        return []
    alternatives = channel.get('alternatives')
    if not isinstance(alternatives, list) or not alternatives or not isinstance(alternatives[0], dict):
        return []
    transcript = alternatives[0].get('transcript')
    if type(transcript) is not str or len(transcript) > MAX_TEXT_CHARS:
        return []
    events = []
    if event.get('is_final') is True:
        events.append({'type': 'completed', 'item_id': segment_id, 'text': transcript.strip()})
        if event.get('from_finalize') is True:
            events.append({'type': 'commit_synced'})
        if event.get('speech_final') is True:
            events.append({'type': 'speech_stopped'})
    elif transcript:
        events.append({'type': 'delta', 'item_id': segment_id, 'text': transcript, 'replace': True})
    return events


@dataclass(frozen=True)
class StreamAdapter:
    """Closed provider adapter descriptor for streaming dictation."""

    mint_session: Callable[..., dict]
    upstream_connect_kwargs: Callable[[dict], tuple[str, dict[str, str]]]
    send_audio: Callable[[object, bytes], Awaitable[None]]
    send_commit: Callable[[object, deque], Awaitable[None]]
    send_clear: Callable[[object, deque], Awaitable[None]]
    parse_events: Callable[[str, str], tuple[list[dict], bool]]


def _openai_connect_kwargs(info):
    return STREAM_WS_URL, {'Authorization': f"Bearer {info['client_secret']}"}


def _deepgram_connect_kwargs(info):
    dg_model = model_checked(info.get('model'))
    url = (
        f'{DEEPGRAM_STREAM_WS_BASE}?model={quote(dg_model, safe="")}'
        f'&encoding=linear16&sample_rate={STREAM_SAMPLE_RATE}&channels=1'
        f'&interim_results=true&smart_format=true&vad_events=true'
        f'&endpointing={SERVER_VAD_SILENCE_MS}'
    )
    return url, {'Authorization': f"Bearer {info['client_secret']}"}


async def _send_openai_audio(upstream_ws, pcm_bytes):
    await upstream_ws.send_json({
        'type': 'input_audio_buffer.append',
        'audio': base64.b64encode(pcm_bytes).decode('ascii'),
    })


async def _send_deepgram_audio(upstream_ws, pcm_bytes):
    await upstream_ws.send_bytes(pcm_bytes)


async def _send_openai_commit(upstream_ws, clear_kinds):
    if len(clear_kinds) >= 64:
        return
    clear_kinds.append('commit_synced')
    # Follow commit with clear so OpenAI emits input_audio_buffer.cleared strictly after any
    # input_audio_buffer.committed (or commit_empty) for audio sent before commit.
    await upstream_ws.send_json({'type': 'input_audio_buffer.commit'})
    await upstream_ws.send_json({'type': 'input_audio_buffer.clear'})


async def _send_deepgram_commit(upstream_ws, clear_kinds):
    if len(clear_kinds) >= 64:
        return
    clear_kinds.append('commit_synced')
    # Browser speech-stream.ts resets commitSynced=false on commit() and rejects timeout/close
    # transcripts until commit_synced arrives from a finalized Deepgram response (is_final+from_finalize),
    # so un-finalized audio after an earlier segment falls back to batch transcription.
    await upstream_ws.send_json({'type': 'Finalize'})


async def _send_openai_clear(upstream_ws, clear_kinds):
    if len(clear_kinds) >= 64:
        return
    clear_kinds.append('clear')
    await upstream_ws.send_json({'type': 'input_audio_buffer.clear'})


async def _send_deepgram_clear(upstream_ws, clear_kinds):
    return None


def _parse_openai_events(raw_text, _segment_id):
    parsed = parse_upstream_event(raw_text)
    if parsed is None or parsed['type'] == 'commit_empty':
        return [], False
    if parsed['type'] == 'cleared':
        return [{'type': 'commit_synced'}], False
    return [parsed], False


def _parse_deepgram_events(raw_text, segment_id):
    events = parse_deepgram_event(raw_text, segment_id)
    return events, any(event['type'] == 'completed' for event in events)


_ADAPTERS: dict[str, StreamAdapter] = {
    'openai': StreamAdapter(
        mint_session=_mint_openai_session,
        upstream_connect_kwargs=_openai_connect_kwargs,
        send_audio=_send_openai_audio,
        send_commit=_send_openai_commit,
        send_clear=_send_openai_clear,
        parse_events=_parse_openai_events,
    ),
    'deepgram': StreamAdapter(
        mint_session=_mint_deepgram_session,
        upstream_connect_kwargs=_deepgram_connect_kwargs,
        send_audio=_send_deepgram_audio,
        send_commit=_send_deepgram_commit,
        send_clear=_send_deepgram_clear,
        parse_events=_parse_deepgram_events,
    ),
}


@dataclass
class _RelayState:
    audio_bytes: int = 0
    text_chars: int = 0
    outcome: str = 'unknown'
    failure: str | None = None


async def _open_upstream_ws(adapter, info, speech_stream, headers, state):
    """Open the upstream provider WebSocket and drop ephemeral secret references after handshake."""
    from aiohttp import ClientSession, ClientTimeout, DummyCookieJar, web
    client_secret = info.get('client_secret')
    upstream_headers = None
    try:
        upstream_url, upstream_headers = adapter.upstream_connect_kwargs(info)
    except ProviderDenied:
        raise web.HTTPBadGateway(headers=headers) from None
    connect = speech_stream.get('connect')
    upstream_session = None
    try:
        if connect is not None:
            return None, await connect(client_secret)
        upstream_session = ClientSession(
            timeout=ClientTimeout(total=None, sock_connect=10, sock_read=30),
            cookie_jar=DummyCookieJar())
        upstream_ws = await upstream_session.ws_connect(
            upstream_url, headers=upstream_headers,
            max_msg_size=MAX_UPSTREAM_MESSAGE_BYTES, heartbeat=15)
        return upstream_session, upstream_ws
    except Exception:
        if upstream_session is not None:
            try:
                await upstream_session.close()
            except Exception:
                pass
        state.outcome, state.failure = 'failed', 'unreachable'
        raise web.HTTPBadGateway(headers=headers) from None
    finally:
        del client_secret, upstream_headers


async def _relay_client_to_upstream(ws, upstream_ws, adapter, clear_kinds, state):
    """Forward bounded PCM16 audio frames and commit/clear commands from the browser to upstream."""
    from aiohttp import WSMsgType
    async for msg in ws:
        if msg.type == WSMsgType.BINARY:
            data = msg.data
            if not data or len(data) > MAX_CLIENT_MESSAGE_BYTES or len(data) % 2 != 0:
                continue
            if state.audio_bytes + len(data) > MAX_STREAM_AUDIO_BYTES:
                break
            state.audio_bytes += len(data)
            await adapter.send_audio(upstream_ws, data)
        elif msg.type == WSMsgType.TEXT:
            try:
                cmd = json.loads(msg.data)
            except ValueError:
                continue
            if not isinstance(cmd, dict):
                continue
            kind = cmd.get('type')
            if kind == 'commit':
                await adapter.send_commit(upstream_ws, clear_kinds)
            elif kind == 'clear':
                await adapter.send_clear(upstream_ws, clear_kinds)
        elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
            break


async def _relay_upstream_to_client(ws, upstream_ws, adapter, clear_kinds, state):
    """Parse sanitized upstream transcript events, gate commit syncs, and forward to the browser."""
    from aiohttp import WSMsgType
    segment_seq = 0
    async for msg in upstream_ws:
        if msg.type != WSMsgType.TEXT:
            if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                break
            continue
        events, increment_segment = adapter.parse_events(msg.data, f'dg-{segment_seq}')
        if increment_segment:
            segment_seq += 1
        for parsed in events:
            if parsed['type'] == 'commit_synced':
                if clear_kinds and clear_kinds.popleft() == 'commit_synced' and not ws.closed:
                    await ws.send_json({'type': 'commit_synced'})
                continue
            if parsed['type'] == 'completed':
                state.text_chars = min(MAX_TEXT_CHARS, state.text_chars + len(parsed['text']))
            elif parsed['type'] == 'error':
                state.outcome, state.failure = 'failed', 'provider-error'
            if not ws.closed:
                await ws.send_json(parsed)


async def _finish_stream_relay(ws, upstream_ws, upstream_session, speech_stream, request, csrf, token, started_at, state):
    """Close browser and upstream sockets/session and report final relay accounting."""
    for resource in (ws, upstream_ws):
        if resource is not None and not resource.closed:
            try:
                await resource.close()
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
                'audio_bytes': state.audio_bytes,
                'text_chars': state.text_chars,
                'outcome': state.outcome,
                'failure': state.failure,
            })
        except Exception:
            pass


async def relay_speech_stream(request, csrf, speech_stream, headers):
    """Run one bounded bidirectional WebSocket relay between the browser and OpenAI Realtime or Deepgram streaming.

    Mints an ephemeral session via ``speech_stream['start']``, opens the upstream WebSocket, drops the ephemeral
    secret immediately after handshake, relays bounded PCM16 audio and sanitized transcript events, and always
    reports final duration and outcome via ``speech_stream['finish']``.
    """
    from aiohttp import web
    token = None
    started_at = time.monotonic()
    state = _RelayState()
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
        token = info.get('token')
        client_secret = info.get('client_secret')
        adapter = _ADAPTERS.get(info.get('dialect', 'openai'))
        if adapter is None or type(client_secret) is not str or not client_secret or type(token) is not str or not token:
            raise web.HTTPBadGateway(headers=headers)
        del client_secret
        upstream_session, upstream_ws = await _open_upstream_ws(adapter, info, speech_stream, headers, state)
        ws = web.WebSocketResponse(max_msg_size=MAX_CLIENT_MESSAGE_BYTES, heartbeat=15)
        await ws.prepare(request)
        await ws.send_json({'type': 'ready'})
        state.outcome = 'succeeded'
        clear_kinds = deque()
        t1 = asyncio.create_task(_relay_client_to_upstream(ws, upstream_ws, adapter, clear_kinds, state))
        t2 = asyncio.create_task(_relay_upstream_to_client(ws, upstream_ws, adapter, clear_kinds, state))
        done, pending = await asyncio.wait({t1, t2}, timeout=MAX_STREAM_SECONDS,
                                           return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        for task in done:
            exc = task.exception()
            if exc is not None and not isinstance(exc, (asyncio.CancelledError, ConnectionResetError)):
                state.outcome, state.failure = 'failed', 'provider-error'
        return ws
    finally:
        await _finish_stream_relay(
            ws, upstream_ws, upstream_session, speech_stream, request, csrf, token, started_at, state)
