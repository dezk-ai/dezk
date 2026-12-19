"""ADR 0015 administrative round section: the administrative round service.

The service sends one administrative model request for the built-in
assistant (ADR 0155) or an explicit Models prompt test (ADR 0076). It admits only the control plane's uid, which is the
grant's integrity mechanism. The control plane supplies the grant, the
trusted endpoint selection, and the key reference; the key service and the
key authority still admit only the tenant's current key binding. The service
reserves the round with its audit sink before the provider request, resolves the key with reason
`admin.respond`, and gives the sink the outcome. It returns text, tool calls,
and usage only: never the key, its handle, provider error text, or a partial
answer.

Every check here is an application guard in trusted host code.
"""
import asyncio
import base64
import binascii
import re
import time
from uuid import UUID

from .key_protocol import ADMIN_KEY_REASON
from .denials import DiagnosticDenied
from .errors import ProviderDenied
from .model_protocol import MAX_ROUNDS

REQUEST_FIELDS = {'action', 'grant', 'selection', 'key', 'context'}
GRANT_FIELDS = {'company', 'membership', 'role_revision', 'selection_revision', 'task', 'round',
                'reserve_micro_usd', 'expires_at'}
GRANT_SECONDS = 60
MAX_RESERVE = 50_000_000  # $50 for one administrative round.
TASK = re.compile(r'[A-Za-z0-9_-]{20,64}')


def _uuid(value):
    try:
        if type(value) is not str or str(UUID(value)) != value:
            raise ValueError
    except (TypeError, ValueError, AttributeError):
        raise ProviderDenied('Invalid administrative round grant.') from None
    return value


def grant_checked(value, now):
    """The closed grant, current and unexpired, with its bounds."""
    # An extension part may register further grant fields and their check; without one, extra fields refuse.
    from .model_prices import limit_checks
    checks = limit_checks()
    further = frozenset() if checks is None else checks.ROUND_GRANT_FIELDS
    if type(value) is not dict or set(value) - {'rates'} != GRANT_FIELDS | further:
        raise ProviderDenied('Invalid administrative round grant.')
    _uuid(value['company'])
    _uuid(value['membership'])
    if (type(value['role_revision']) is not int or value['role_revision'] < 0
            or type(value['selection_revision']) is not int or value['selection_revision'] < 1
            or type(value['task']) is not str or not TASK.fullmatch(value['task'])
            or type(value['round']) is not int or not 1 <= value['round'] <= MAX_ROUNDS
            or type(value['reserve_micro_usd']) is not int or not 0 <= value['reserve_micro_usd'] <= MAX_RESERVE
            or type(value['expires_at']) is not int):
        raise ProviderDenied('Invalid administrative round grant.')
    if not now < value['expires_at'] <= now + GRANT_SECONDS:
        raise ProviderDenied('Administrative round grant expired.')
    if checks is not None:
        checks.round_grant_checked(value)
    value = dict(value)
    if 'rates' in value:
        # The company's own price of the selected model replaces its default rates.
        from .model_prices import rates_checked
        value['rates'] = rates_checked(value['rates'])
    return value


def _secret(answer):
    try:
        raw = base64.b64decode(answer, validate=True)
        text = raw.decode('ascii')
    except (binascii.Error, UnicodeError, TypeError, ValueError):
        raise ProviderDenied('Administrative round credential unavailable.') from None
    if not text or len(raw) > 4096:
        raise ProviderDenied('Administrative round credential unavailable.')
    return text


def model_for(selection, *, prompt_test=False):
    """The profile, transport, and key provider for the company's selection.
    It serves registered `anthropic` or `openai` endpoints (ADR 0200: no
    built-in model remains); any other selection is unavailable. A Models
    prompt test also reaches `llama-server` and `ollama` endpoints, which
    the administrative assistant does not use. A loopback `ollama` runs under the
    host model gate (ADR 0076), which this service does not hold, so it is refused."""
    endpoint = selection['endpoint']
    kinds = ('anthropic', 'openai', 'bedrock') + (('llama-server', 'ollama') if prompt_test else ())
    if selection['transport'] == 'endpoint' and endpoint['kind'] in kinds:
        from .model_endpoint import endpoint_key_provider
        from .model_endpoint_transport import (NoGate, endpoint_is_loopback, select_endpoint_profile,
                                               select_endpoint_transport)
        if endpoint['kind'] == 'ollama' and endpoint_is_loopback(endpoint):
            raise ProviderDenied('The company model is unavailable to the administrative assistant.')
        profile = select_endpoint_profile(endpoint)
        # An optional call observer marks the profile when registered; without one, no call is observed.
        from .model_protocol import call_observer
        observer = call_observer()
        if observer is not None:
            observer.observe_admin_profile(selection, profile)
        transport = select_endpoint_transport(endpoint, profile, gate=NoGate(), sock_read_timeout=60)
        return profile, transport, endpoint_key_provider(endpoint['kind'], endpoint['base_url'])
    raise ProviderDenied('The company model is unavailable to the administrative assistant.')


async def collect(transport, payload, credential):
    """The round's text, completed tool calls, and usage, or a denial."""
    text, calls, usage, cache, incomplete = [], [], None, None, False
    try:
        async for event in transport.events(payload, credential):
            kind = event.get('type') if isinstance(event, dict) else None
            if kind == 'response.output_text.delta':
                text.append(event['delta'])
            elif kind == 'response.output_item.done':
                item = event['item']
                if item.get('type') == 'function_call' and not (item.get('truncated') or item.get('oversized')):
                    calls.append({'id': item['call_id'], 'name': item['name'], 'arguments': item['arguments']})
            elif kind in ('response.completed', 'response.incomplete'):
                usage = event['response']['usage']
                cache = event['response'].get('cache')
                incomplete = kind == 'response.incomplete'
    finally:
        # Each administrative round owns its transport and its connection pool.
        # Reader cleanup does not turn an unknown provider outcome into success.
        if not await transport.settle():
            raise ProviderDenied('Administrative round transport did not settle.')
    if usage is None:
        raise ProviderDenied('Administrative round ended without a result.')
    return {'text': ''.join(text), 'tool_calls': calls, 'incomplete': incomplete}, usage, cache


def _failure_cause(exc, *, sent, has_key):
    """Preserve closed provider stream diagnostics for administrative rounds."""
    if not sent and has_key:
        return DiagnosticDenied('model-credential-unavailable')
    from .anthropic_model import AnthropicStreamSelectionDenied
    from .denials import provider_refusal
    from .remote_llama import ModelStreamSelectionDenied
    if isinstance(exc, (ModelStreamSelectionDenied, AnthropicStreamSelectionDenied)):
        status = getattr(exc, 'status', None)
        if getattr(exc, 'no_effect', False):
            refusal = provider_refusal(exc.category)['code']
            if refusal == 'provider-request-refused':
                if status in (401, 403):
                    return DiagnosticDenied('provider-authentication')
                if status == 429:
                    return DiagnosticDenied('provider-rate-limit')
            return DiagnosticDenied(refusal)
        if type(status) is int and 500 <= status <= 599:
            return DiagnosticDenied('model-service-error')
        if status == 200:
            return DiagnosticDenied('provider-response-invalid')
    return exc


class AdministrativeRoundService:
    """Resolves keys through its injected custody callback and gives the round events to its injected audit callback,
    under this service's own uid."""

    def __init__(self, *, allowed_uid, custody, audit, clock=time.time, run=asyncio.run, models=model_for):
        if type(allowed_uid) is not int or allowed_uid < 0 or not callable(custody) or not callable(audit):
            raise ProviderDenied('Invalid administrative round service configuration.')
        self.allowed_uid, self.custody, self.audit = allowed_uid, custody, audit
        self.clock, self.run, self.models = clock, run, models

    def handle(self, request, uid):
        if uid != self.allowed_uid:
            raise ProviderDenied('Administrative round caller denied.')
        if (type(request) is not dict or set(request) - {'sovereign', 'prompt_test'} != REQUEST_FIELDS
                or request['action'] != 'round' or request.get('prompt_test', True) is not True):
            raise ProviderDenied('Invalid administrative round request.')
        now = self.clock()
        grant = grant_checked(request['grant'], now)
        tenant = grant['company']
        from .model_selection_registry import selection_checked
        selection = selection_checked(request['selection'], tenant)
        if selection is None or selection['revision'] != grant['selection_revision']:
            raise ProviderDenied('The company model selection changed.')
        profile, transport, provider = (self.models(selection, prompt_test=True) if 'prompt_test' in request
                                        else self.models(selection))
        key = self._key(request['key'], selection, tenant, provider)
        self._route(request, selection)
        payload, bound, total = profile.request(request['context'])
        reserve = self._reserve(profile.model, bound, total, now, grant.get('rates'))
        if reserve > grant['reserve_micro_usd']:
            raise DiagnosticDenied('budget-exhausted')
        owner = {'tenant': tenant, 'subject': grant['membership']}
        observed = self._observed(owner, profile)
        event = self.audit({'action': 'admin-reserve',
                            **(observed.reservation_fields() if observed is not None else {}),
                            # The company's own rates of the round, when it set them.
                            'metadata': {'owner': {'tenant': tenant, 'subject': grant['membership']},
                                         'task': grant['task'], 'round': grant['round'], 'model': profile.model,
                                         **({'rates': grant['rates']} if 'rates' in grant else {})},
                            **self._spend_fields(grant, reserve)})
        if observed is not None:
            observed.begin(transport)
        sent = False
        try:
            credential = None
            if key is not None:
                secret = _secret(self.custody({'action': 'resolve', 'handle': key['handle'], 'binding': key['binding'],
                                               'task': grant['task'], 'round': grant['round'],
                                               'reason': ADMIN_KEY_REASON}))
                credential = {'api_key': secret, 'provider_workspace': key['binding']['provider_workspace'],
                              'key_id': key['binding']['key_id'], 'key_version': key['binding']['key_version']}
                del secret
            sent = True
            result, usage, cache = self.run(collect(transport, payload, credential))
            del credential
        except Exception as exc:
            # Before the request was sent nothing reached the provider; after, the charge is unknown.
            self.audit({'action': 'admin-finish', 'event': event, 'outcome': 'unknown' if sent else 'failed',
                **(observed.finish_fields('unknown') if observed is not None else {})})
            from .denials import relabeled
            cause = _failure_cause(exc, sent=sent, has_key=key is not None)
            raise relabeled('Administrative round failed.', cause) from None
        finish = {'action': 'admin-finish', 'event': event, 'outcome': 'completed',
                  'usage': {'input_tokens': usage['input_tokens'], 'output_tokens': usage['output_tokens']}}
        if observed is not None:
            finish.update(observed.finish_fields('completed'))
        if cache is not None:
            finish['cache'] = cache
        self.audit(finish)
        reply = {**result, 'usage': finish['usage'], 'model': profile.model}
        if cache is not None:
            reply['cache'] = cache
        return reply

    @staticmethod
    def _spend_fields(grant, reserve):
        """The spend fields of the round's reservation: none in an open tree, whose audit sink (NullAudit) keeps no
        usage and admits no spend limit; in a tree with extensions, the fields that its round-limit part composes from
        the grant and the reserve. That tree refuses (EditionRefused) before the reservation when the part is missing
        or composes nothing. The tree decides, not the environment."""
        from .edition import EditionRefused, open_tree
        if open_tree():
            return {}
        from .model_prices import limit_checks
        compose = getattr(limit_checks(), 'round_spend_fields', None)
        fields = compose(grant, reserve) if callable(compose) else None
        if type(fields) is not dict or not fields:
            raise EditionRefused('The round limit part is malformed.')
        return fields

    @staticmethod
    def _observed(owner, profile):
        """The capture of this round by the call observer part, or None: an open tree registers none, and a tree with
        extensions that lacks it refuses (``workspaces.extensions.provided``)."""
        from .model_protocol import call_observer
        observer = call_observer()
        return None if observer is None else observer.admin_round(owner, profile)

    def _route(self, request, selection):
        """The admission of the model part of an extension before transmission; without the part a request
        that names its field refuses."""
        from .model_class import model_calls
        extension = model_calls()
        if extension is None:
            if request.get('sovereign') is not None:
                from .extensions import NotOffered
                raise NotOffered()
            return
        extension.admin_round_admit(request, selection)

    @staticmethod
    def _key(value, selection, tenant, provider):
        """The endpoint's own key reference; the control plane names none."""
        endpoint = selection['endpoint']
        expected = endpoint['key'] if endpoint is not None else None
        if value is not None:
            raise ProviderDenied('Unexpected administrative round key.')
        if expected is None:
            return None
        return {'handle': expected['handle'],
                'binding': {'class': 'model-provider-key', 'owner': {'tenant': tenant}, 'provider': provider,
                            'provider_workspace': expected['provider_workspace'], 'key_id': expected['key_id'],
                            'key_version': expected['key_version']}}

    @staticmethod
    def _reserve(model, bound, total, now, rates=None):
        """Input at the cache-write rate and the output bound at the output
        rate, as an ordinary round reserves, at the company's own `rates` or
        else the default rates (``model_prices.default_rates``); an unpriced model reserves 0."""
        from .model_prices import MICRO, default_rates
        rates = rates if rates is not None else default_rates(model, now)
        if rates is None:
            return 0
        return -(-(bound * rates['cache_write'] + max(0, total - bound) * rates['output']) // MICRO)
