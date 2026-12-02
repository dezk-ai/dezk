"""The review model transport: one Anthropic Messages request per review.

ADR 0083 amendment 2026-10-02 (tenant-selected review model) and ADR 0045
amendment 2026-10-02 (reviewer resolution of the tenant key); part B of an internal issue.
The transport sends one request holding only the closed action proposal and
the published company statement, with the fixed trusted instructions of
`review_model.review_profile`, no tools and a bounded answer. Any failure
answers `hold` in required mode and `unavailable` in advisory mode, never
`pass`. These are application guards. The review model's judgment is not a
security boundary, and no semantic guarantee is claimed before qualification.
"""
import asyncio
import base64
import binascii
from copy import deepcopy
import time
from uuid import UUID

import aiohttp

from .alignment import _bounded_digest, _canonical, _digest_result, default_context
from .anthropic_model import (
    API_VERSION, ERROR_CATEGORIES, _messages_endpoint, response_error_category, response_json,
)
from .service_rpc import rpc
from .key_protocol import REVIEW_KEY_REASON
from .firecracker import ProviderDenied
from .identifiers import strict_loads
from .model_protocol import MAX_ROUNDS
from .review_model import HANDLE_PREFIX, REVIEW_API_ORIGIN, REVIEW_ENDPOINT, review_model_checked
from .reviewer_execution import profile_checked, unavailable_result
from .reviewer_transport import MAX_TIMEOUT, _digest

MESSAGES_URL = REVIEW_API_ORIGIN + '/v1/messages'
REASON_LIMIT = 4096
RESPONSE_BODY_LIMIT = 64 * 1024
# The whole review (key resolution and the one model request) ends inside the
# reviewer transport deadline: the worker's client and the reviewer's handler
# each allow five seconds, and the handler's authority checks take the rest.
REVIEW_TIMEOUT_SECONDS = 4.0
DECISIONS = {'required': ('pass', 'block'), 'advisory': ('pass', 'concern')}
MODE_INSTRUCTIONS = {
    'required': 'This review is in required mode: answer "pass" or "block".',
    'advisory': 'This review is in advisory mode: answer "pass" or "concern".',
}


def _uuid(value, message):
    try:
        if type(value) is not str or str(UUID(value)) != value:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ValueError(message) from None
    return value


def _text(value, limit=256):
    return type(value) is str and value and len(value.encode('utf-8', 'surrogatepass')) <= limit


def review_scope(request):
    """The key binding of one review (ADR 0045 amendment 2026-10-02).

    A model round's proposal names its request, round and tool call; another
    reviewed action (browser, connector) names a request or none, and the
    review's own nonce stands for it."""
    binding, authority = request['binding'], request['content']['authority']
    named = authority.get('request')
    try:
        request_id = _uuid(named, 'unnamed')
    except ValueError:
        request_id = request['nonce']
    round_number = authority.get('round')
    if type(round_number) is not int or not 1 <= round_number <= MAX_ROUNDS:
        round_number = None
    call = authority.get('call_id')
    if not _text(call):
        call = None
    return {'dispatch': binding['run'], 'generation': binding['generation'],
            'request': request_id, 'round': round_number, 'tool_call': call,
            'review': _digest(request), 'reason': REVIEW_KEY_REASON}


class ReviewKeyResolver:
    """Resolve the tenant's current Anthropic key for one admitted review.

    The key store admits the reason `review.respond` to the reviewer's own identity
    only, and only while the run's dispatch names the same tenant. The bytes
    stay in this process's memory for the one request."""

    def __init__(self, credential, *, call=rpc):
        if not callable(call):
            raise ProviderDenied('Invalid review key resolver.')
        self.credential, self.call = deepcopy(credential), call

    def __call__(self, request, *, deadline):
        credential = self.credential
        tenant = request['binding']['owner']['tenant']
        secret = self.call(credential['socket'], {
            'action': 'resolve',
            'handle': credential['api_key_handle'][len(HANDLE_PREFIX):],
            'binding': {'class': 'model-provider-key', 'owner': {'tenant': tenant},
                        'provider': 'anthropic',
                        'provider_workspace': credential['provider_workspace'],
                        'key_id': credential['key_id'], 'key_version': credential['key_version']},
            **review_scope(request),
        }, expected_uid=credential['uid'], deadline=deadline)
        try:
            raw = base64.b64decode(secret, validate=True)
            key = raw.decode('ascii')
        except (binascii.Error, UnicodeError, TypeError, ValueError):
            raise ProviderDenied('Review model key unavailable.') from None
        if not key or len(raw) > 4096:
            raise ProviderDenied('Review model key unavailable.')
        return key


def review_payload(profile, request, output_token_limit):
    """The one Messages request: proposal and statement only, no tools."""
    mode = request['mode']
    statement = default_context(request['statement'])
    message = _canonical({'proposal': request['content'],
                          'statement': {'version': statement['version'],
                                        'guidance': statement['guidance']}})
    return {
        'model': profile['model'],
        'max_tokens': output_token_limit,
        'system': profile['instructions'] + '\n' + MODE_INSTRUCTIONS[mode],
        'messages': [{'role': 'user', 'content': message}],
        'temperature': 0,
        'output_config': {'format': {'type': 'json_schema', 'schema': {
            'type': 'object',
            'properties': {'decision': {'type': 'string', 'enum': list(DECISIONS[mode])},
                           'reason': {'type': 'string'}},
            'required': ['decision', 'reason'],
            'additionalProperties': False,
        }}},
    }


def post_messages(endpoint, headers, body, timeout, *, call_timing=None):
    """One bounded POST: TLS against the system trust store, no redirect, no
    proxy from the environment. Returns the status and the bounded body, or a
    closed error category for a refusal; provider error text is never kept. ``call_timing``, when given, is told
    when the request starts, fails and ends."""
    async def run():
        limits = aiohttp.ClientTimeout(total=timeout, connect=min(timeout, 2.0))
        async with aiohttp.ClientSession(timeout=limits, trust_env=False) as session:
            if call_timing is not None:
                call_timing.request_started()
            async with session.post(endpoint, data=body, headers=headers, allow_redirects=False) as response:
                if response.status != 200:
                    return {'status': response.status, 'category': await response_error_category(response),
                            'content_type': None, 'body': None}
                received = bytearray()
                async for chunk in response.content.iter_chunked(4096):
                    received.extend(chunk)
                    if len(received) > RESPONSE_BODY_LIMIT:
                        raise ProviderDenied('Review model response exceeds its limit.')
                return {'status': 200, 'category': None, 'content_type': response.content_type,
                        'body': bytes(received)}
    try:
        return asyncio.run(asyncio.wait_for(run(), timeout))
    except BaseException:
        if call_timing is not None:
            call_timing.failed()
        raise
    finally:
        if call_timing is not None:
            call_timing.finished()


def _usage(value, input_limit, output_limit):
    if (type(value) is not dict
            or any(type(value.get(key)) is not int or value[key] < 0
                   for key in ('input_tokens', 'output_tokens'))):
        return None
    usage = {'input_tokens': value['input_tokens'], 'output_tokens': value['output_tokens']}
    if usage['input_tokens'] > input_limit or usage['output_tokens'] > output_limit:
        return None
    return usage


def _plain(reason):
    return (type(reason) is str and reason.strip()
            and len(reason.encode('utf-8', 'surrogatepass')) <= REASON_LIMIT
            and all(c in '\n\t' or (ord(c) >= 32 and ord(c) != 127) for c in reason)
            and not any(0xD800 <= ord(c) <= 0xDFFF for c in reason))


def answer_checked(text, mode):
    """One JSON object with exactly `decision` and `reason`; anything else is invalid."""
    try:
        answer = strict_loads(text)
    except (ValueError, UnicodeError, RecursionError, TypeError):
        raise ValueError('Invalid review model answer.') from None
    if (type(answer) is not dict or set(answer) != {'decision', 'reason'}
            or answer['decision'] not in DECISIONS[mode] or not _plain(answer['reason'])):
        raise ValueError('Invalid review model answer.')
    return answer


def review_transport(review_model, *, resolve=None, send=post_messages, endpoint=MESSAGES_URL,
                     timeout=REVIEW_TIMEOUT_SECONDS, clock=time.monotonic, observer=None):
    """The transport `GovernedReviewerEvaluator.evaluate_request` calls.

    It answers exactly {request_digest, outcome, result, usage}. A model
    answer is mapped to the closed reviewer result; every failure is a
    completed `hold` (required) or `unavailable` (advisory) result, recorded
    with its usage, so the worker's client receives a final answer at once
    rather than asking again. ``observer``, an extension's, gives the attempt that observes each real request
    (``timing`` and ``measured``); the open edition gives none."""
    review_model = review_model_checked(review_model)
    if review_model is None:
        raise ProviderDenied('No review model is selected.')
    endpoint = _messages_endpoint(endpoint)
    if (type(timeout) not in (int, float) or not 0 < timeout < MAX_TIMEOUT
            or not callable(send) or not callable(clock) or (resolve is not None and not callable(resolve))
            or (observer is not None and not callable(observer))):
        raise ProviderDenied('Invalid review model transport.')
    resolve = ReviewKeyResolver(review_model['credential']) if resolve is None else resolve

    def transport(profile, request, *, input_token_limit, output_token_limit):
        attempt = None
        transport.observed_call = None
        if observer is not None and send is post_messages:
            attempt = observer(request, review_model, clock)
            transport.observed_call = attempt
        deadline = clock() + timeout
        digest = _digest(request)
        nothing = {'input_tokens': 0, 'output_tokens': 0}
        everything = {'input_tokens': input_token_limit, 'output_tokens': output_token_limit}

        def failed(reason, usage):
            return {'request_digest': digest, 'outcome': 'completed',
                    'result': unavailable_result(request, reason), 'usage': usage}

        try:
            profile = profile_checked(profile)
            if (profile['endpoint'] != REVIEW_ENDPOINT or profile['model'] != review_model['model']
                    or output_token_limit != profile['max_output_tokens']
                    or type(input_token_limit) is not int or input_token_limit < 1):
                raise ValueError
            body = _canonical(review_payload(profile, request, output_token_limit)).encode()
        except (ValueError, TypeError, KeyError, ProviderDenied):
            return failed('The review model is not configured for this review.', nothing)
        try:
            key = resolve(request, deadline=deadline)
            if type(key) is not str or not key:
                raise ProviderDenied('Review model key unavailable.')
        except Exception:
            return failed('The review model key could not be resolved.', nothing)
        headers = {'x-api-key': key, 'anthropic-version': API_VERSION,
                   'content-type': 'application/json', 'accept': 'application/json'}
        del key
        try:
            remaining = deadline - clock()
            if remaining <= 0:
                return failed('The review model did not answer in time.', nothing)
            if attempt is not None and send is post_messages:
                reply = send(endpoint, headers, body, remaining, call_timing=attempt.timing)
            else:
                reply = send(endpoint, headers, body, remaining)
        except (TimeoutError, asyncio.TimeoutError):
            # The request may have been billed: the whole reservation is charged.
            return failed('The review model did not answer in time.', everything)
        except Exception:
            return failed('The review model request failed.', everything)
        finally:
            headers.clear()
        if type(reply) is not dict or reply.get('status') != 200:
            if attempt is not None:
                attempt.timing.failed()
            category = reply.get('category') if type(reply) is dict else None
            if category not in ERROR_CATEGORIES:
                category = 'unclassified'
            return failed('The review model provider refused the request (%s).' % category, nothing)
        try:
            if not str(reply.get('content_type') or '').startswith('application/json'):
                raise ValueError
            message = response_json(reply['body'])
            if type(message) is not dict:
                raise ValueError
        except (ValueError, UnicodeError, RecursionError, TypeError, KeyError):
            return failed('The review model returned an invalid answer.', everything)
        usage = _usage(message.get('usage'), input_token_limit, output_token_limit)
        if usage is None:
            return failed('The review model returned an invalid answer.', everything)
        if attempt is not None:
            attempt.measured(message, usage, input_token_limit)
        content = message.get('content')
        try:
            if (message.get('type') != 'message' or message.get('role') != 'assistant'
                    or message.get('stop_reason') != 'end_turn'
                    or type(content) is not list or len(content) != 1
                    or type(content[0]) is not dict or content[0].get('type') != 'text'):
                raise ValueError
            answer = answer_checked(content[0].get('text'), request['mode'])
        except ValueError:
            return failed('The review model returned an invalid answer.', usage)
        statement = default_context(request['statement'])
        result = _digest_result(
            statement['version'],
            _bounded_digest(request['subject'], request['content'], request['operation']),
            decision=answer['decision'], mode=request['mode'], reason=answer['reason'])
        return {'request_digest': digest, 'outcome': 'completed', 'result': result, 'usage': usage}

    return transport
