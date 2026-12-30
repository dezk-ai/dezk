"""One dictation clip turned into text by an OpenAI-compatible endpoint (ADR 0305).

The control plane sends the clip and the company's chosen endpoint to the model-selection registry
(`ModelSelectionRegistry`, action `transcribe`). The registry resolves the company key with the reason
`speech.transcribe` and calls :func:`transcribe`, which sends one `POST /v1/audio/transcriptions` with a deadline
of 30 seconds and answers the text or a fixed failure class.
The key exists in this process only for the request header. The clip exists only in memory, and nothing here writes
it or the text to a file or a log.
This module is an application guard; the key store and its peer-credential check are the boundary.
"""
import base64
import binascii
import http.client
import json
import socket
import ssl
import threading
import time
import uuid
from urllib.parse import quote, urlsplit

from .errors import ProviderDenied
from .model_endpoint import EndpointInvalid, key_reference_checked, normalized_base_url, openai_api_path

MAX_CLIP_BYTES = 4 * 1024 * 1024
MAX_CLIP_SECONDS = 120
DEADLINE_SECONDS = 30
# One transcript of 120 s of speech is a few KiB; a larger answer is not a transcript.
MAX_ANSWER_BYTES = 256 * 1024
MAX_TEXT_CHARS = 16384
# Under the endpoint's path prefix, as for its models: /v1/audio/transcriptions, or /openai/v1/... for Groq.
SUFFIX = 'audio/transcriptions'
ELEVENLABS_API_BASE = 'https://api.elevenlabs.io'
ELEVENLABS_STT_PATH = '/v1/speech-to-text'
DEEPGRAM_API_BASE = 'https://api.deepgram.com'
DEEPGRAM_STT_PATH = '/v1/listen'
# The recorder containers that the browser sends, with the file name the provider reads the format from.
CONTAINERS = {'webm': ('audio/webm', 'clip.webm'), 'mp4': ('audio/mp4', 'clip.mp4'), 'wav': ('audio/wav', 'clip.wav')}
PROVIDERS = ('openai-api', 'openai')


def speech_dialect(endpoint):
    """Protocol dialect for a configured speech endpoint dict (`'openai'`, `'elevenlabs'`, `'deepgram'`, or `'openai-compatible'`)."""
    provider = endpoint.get('provider')
    if provider == 'openai-api':
        return 'openai'
    base_url = endpoint.get('base_url', '')
    if base_url == ELEVENLABS_API_BASE:
        return 'elevenlabs'
    if base_url == DEEPGRAM_API_BASE:
        return 'deepgram'
    return 'openai-compatible'
FAILURES = ('timeout', 'unreachable', 'tls-refused', 'key-refused', 'refused', 'provider-error', 'malformed',
            'key-unavailable', 'busy', 'credit-exhausted', 'rate-limited')
# The registry answers turns' model lookups on a small pool; clips use at most this many of its workers at once.
CONCURRENT_CLIPS = 2
ENDPOINT_FIELDS = {'provider', 'base_url', 'model', 'key'}
REQUEST_FIELDS = {'action', 'tenant', 'endpoint', 'clip', 'container', 'language'}


def container_of(data):
    """The container of a clip from its first bytes: 'webm' (EBML), 'mp4' (an ISO BMFF `ftyp` box), 'wav' (RIFF/WAVE), or None."""
    if data[:4] == b'\x1a\x45\xdf\xa3':
        return 'webm'
    if len(data) >= 12 and data[4:8] == b'ftyp':
        return 'mp4'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WAVE':
        return 'wav'
    return None


def model_checked(value):
    """A transcription model name: 1 to 128 printable characters without spaces."""
    if (type(value) is not str or not 1 <= len(value) <= 128
            or any(ord(c) < 33 or ord(c) > 126 for c in value)):
        raise ProviderDenied('Invalid speech endpoint.')
    return value


def endpoint_checked(value):
    """The closed endpoint of one clip: the key kind, the base URL, the model and the key reference."""
    if type(value) is not dict or set(value) != ENDPOINT_FIELDS or value['provider'] not in PROVIDERS:
        raise ProviderDenied('Invalid speech endpoint.')
    try:
        base_url = normalized_base_url(value['base_url'], allow_path=value['provider'] == 'openai')
    except EndpointInvalid:
        raise ProviderDenied('Invalid speech endpoint.') from None
    if base_url != value['base_url']:
        raise ProviderDenied('Invalid speech endpoint.')
    from .model_endpoint import OPENAI_API_BASE
    if (value['provider'] == 'openai-api') != (base_url == OPENAI_API_BASE):
        raise ProviderDenied('Invalid speech endpoint.')
    return {'provider': value['provider'], 'base_url': base_url, 'model': model_checked(value['model']),
            'key': key_reference_checked(value['key'])}


def request_checked(request):
    """The closed `transcribe` request of the control plane: the endpoint, the clip as base64, its container and
    an optional two-letter language. The clip must be the container it names."""
    if type(request) is not dict or set(request) - {'headers'} != REQUEST_FIELDS or request['action'] != 'transcribe':
        raise ProviderDenied('Invalid speech request.')
    language = request['language']
    if language is not None and (type(language) is not str or len(language) != 2 or not language.isalpha()
                                 or not language.islower()):
        raise ProviderDenied('Invalid speech request.')
    if request['container'] not in CONTAINERS or type(request['clip']) is not str:
        raise ProviderDenied('Invalid speech request.')
    try:
        clip = base64.b64decode(request['clip'], validate=True)
    except (binascii.Error, ValueError):
        raise ProviderDenied('Invalid speech request.') from None
    if not 1 <= len(clip) <= MAX_CLIP_BYTES or container_of(clip) != request['container']:
        raise ProviderDenied('Invalid speech request.')
    return endpoint_checked(request['endpoint']), clip, request['container'], language


def form(model, clip, container, language, *, model_field='model', language_field='language',
         response_format='json'):
    """The multipart body and its content type: the model, the optional language, and the clip."""
    boundary = uuid.uuid4().hex
    kind, name = CONTAINERS[container]
    fields = [(model_field, model)]
    if response_format is not None:
        fields.append(('response_format', response_format))
    if language:
        fields.append((language_field, language))
    body = b''.join(f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n{value}\r\n'.encode()
                    for field, value in fields)
    body += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
             f'Content-Type: {kind}\r\n\r\n').encode() + clip + f'\r\n--{boundary}--\r\n'.encode()
    return body, f'multipart/form-data; boundary={boundary}'


def failure(kind):
    return {'outcome': 'failed', 'failure': kind}


def _out_of_credit(status, data):
    """Whether a refusal says that the account has no credit: a 402, or OpenAI's 429 with `insufficient_quota`."""
    if status != 429:
        return status == 402
    try:
        error = json.loads(data)['error']
        return 'insufficient_quota' in (error.get('code'), error.get('type'))
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return False


def _extract_deepgram_transcript(parsed):
    if not isinstance(parsed, dict):
        return None
    results = parsed.get('results')
    if not isinstance(results, dict):
        return None
    channels = results.get('channels')
    if not isinstance(channels, list) or not channels or not isinstance(channels[0], dict):
        return None
    alternatives = channels[0].get('alternatives')
    if not isinstance(alternatives, list) or not alternatives or not isinstance(alternatives[0], dict):
        return None
    text = alternatives[0].get('transcript')
    return text if type(text) is str else None


def transcribe(endpoint, clip, container, language, credential, *, deadline=DEADLINE_SECONDS, connection=None,
               headers=None):
    """Send one clip and answer ``{'outcome': 'succeeded', 'text': ...}`` or ``{'outcome': 'failed', 'failure':
    <one of FAILURES>}``. Nothing the provider sent is carried out except the text."""
    dialect = speech_dialect(endpoint)
    if dialect == 'elevenlabs':
        body, kind = form(endpoint['model'], clip, container, language,
                          model_field='model_id', language_field='language_code', response_format=None)
        answer = exchange(endpoint, SUFFIX, body, kind, 'application/json', credential, MAX_ANSWER_BYTES,
                          deadline=deadline, connection=connection,
                          auth_header=('xi-api-key', credential), path=ELEVENLABS_STT_PATH)
    elif dialect == 'deepgram':
        kind, _ = CONTAINERS[container]
        dg_path = f'{DEEPGRAM_STT_PATH}?model={quote(endpoint["model"], safe="")}&smart_format=true'
        if language:
            dg_path += f'&language={quote(language, safe="")}'
        answer = exchange(endpoint, SUFFIX, clip, kind, 'application/json', credential, MAX_ANSWER_BYTES,
                          deadline=deadline, connection=connection,
                          auth_header=('Authorization', 'Token ' + credential), path=dg_path)
    else:
        body, kind = form(endpoint['model'], clip, container, language)
        answer = exchange(endpoint, SUFFIX, body, kind, 'application/json', credential, MAX_ANSWER_BYTES,
                          deadline=deadline, connection=connection, headers=headers)
    del credential
    if 'failure' in answer:
        return answer
    try:
        parsed = json.loads(answer['data'])
        text = _extract_deepgram_transcript(parsed) if dialect == 'deepgram' else (
            parsed.get('text') if isinstance(parsed, dict) else None)
    except (ValueError, AttributeError):
        return failure('malformed')
    if type(text) is not str or len(text) > MAX_TEXT_CHARS:
        return failure('malformed')
    return {'outcome': 'succeeded', 'text': text.strip()}


def exchange(endpoint, suffix, body, kind, accept, credential, limit, *, deadline=DEADLINE_SECONDS, connection=None,
             auth_header=None, path=None, headers=None):
    """One ``POST`` of ``body`` to ``suffix`` under the endpoint's path prefix (or explicit ``path``), with one
    deadline for the whole exchange. Answers ``{'data': <the 200 answer, at most limit bytes>}`` or a failure
    (:func:`failure`). The speech output of ADR 0305 slice 2 (``speech_output``) sends its text through the same
    exchange."""
    if not isinstance(credential, str) or not credential or len(credential) > 4096 or any(
            ord(c) < 33 or ord(c) > 126 for c in credential):
        return failure('key-unavailable')
    header_name, header_value = ('Authorization', 'Bearer ' + credential) if auth_header is None else auth_header
    request_path = openai_api_path(endpoint['base_url'], suffix) if path is None else path
    parts = urlsplit(endpoint['base_url'])
    https = parts.scheme == 'https'
    port = parts.port or (443 if https else 80)
    ends = time.monotonic() + deadline
    remaining = lambda: max(0.1, ends - time.monotonic())
    if connection is None:
        connection = (http.client.HTTPSConnection(parts.hostname, port, context=ssl.create_default_context(),
                                                  timeout=remaining()) if https
                      else http.client.HTTPConnection(parts.hostname, port, timeout=remaining()))
    # One deadline for the whole exchange: at its end the socket is shut, so a slow provider that keeps sending
    # never holds the registry's worker past it.
    expired = threading.Event()
    # The socket of the exchange: a response that reads to the close takes it over from the connection, so the
    # watchdog keeps its own reference.
    owned = {}

    def expire():
        expired.set()
        sock = owned.get('sock') or getattr(connection, 'sock', None)
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
    watchdog = threading.Timer(deadline, expire)
    watchdog.daemon = True
    watchdog.start()
    try:
        connection.request('POST', request_path, body,
                           {**(headers or {}), header_name: header_value, 'Content-Type': kind, 'Accept': accept})
        owned['sock'] = connection.sock
        if connection.sock is not None:
            connection.sock.settimeout(remaining())
        response = connection.getresponse()
        data = response.read(limit + 1)
        if expired.is_set() or time.monotonic() > ends:
            return failure('timeout')
    except ssl.SSLError:
        return failure('timeout' if expired.is_set() else 'tls-refused')
    except (TimeoutError, socket.timeout):
        return failure('timeout')
    except (OSError, http.client.HTTPException):
        return failure('timeout' if expired.is_set() else 'unreachable')
    finally:
        watchdog.cancel()
        connection.close()
        del credential, header_value
    if response.status in (401, 403):
        return failure('key-refused')
    if response.status in (402, 429):
        return failure('credit-exhausted' if _out_of_credit(response.status, data) else 'rate-limited')
    if 400 <= response.status < 500:
        return failure('refused')
    if response.status != 200:
        return failure('provider-error')
    if len(data) > limit:
        return failure('malformed')
    return {'data': data}


def answer_checked(value):
    """The registry's answer, as the control plane reads it."""
    if type(value) is not dict:
        raise ProviderDenied('Invalid speech answer.')
    if value.get('outcome') == 'succeeded' and set(value) == {'outcome', 'text'} and type(value['text']) is str \
            and len(value['text']) <= MAX_TEXT_CHARS:
        return value
    if value.get('outcome') == 'failed' and set(value) == {'outcome', 'failure'} and value['failure'] in FAILURES:
        return value
    raise ProviderDenied('Invalid speech answer.')
