"""Closed diagnostic metadata, never authority or permission to repeat an effect."""
from collections.abc import Mapping
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import re
import time
from types import MappingProxyType

from .errors import FreshnessUnavailable, ProviderDenied

# Stages and messages are host constants. No remote message or field name is rendered.
_OPEN_CATALOG = {
    'catalog-registry-capacity': ('model-worker', 'Your agent has more tools connected than it can use at once, so nothing ran. Turn off a connection under Connections, or ask your company administrator.'),
    'catalog-schema-capacity': ('model-worker', 'One of your agent\u2019s connected tools is too large to use, so nothing ran. Turn off that connection, or ask your company administrator.'),
    'catalog-schema-invalid': ('model-worker', 'One of your agent\u2019s connected tools could not be read, so nothing ran. Turn off that connection, or ask your company administrator.'),
    'catalog-version-mismatch': ('model-worker', 'Your agent\u2019s computer needs an update before it can use its tools, so nothing ran. Try again in a few minutes. If it repeats, ask whoever runs Dezk for your company.'),
    # ADR 0209 phase 2: an assistant call that the open page did not answer, or that the control plane could not.
    'assistant-unanswered': ('host', 'Open the assistant to continue.'),
    'assistant-unavailable': ('host', 'The assistant tools are unavailable right now. Try again later.'),
    'assistant-not-available': ('authority', 'This assistant is not available to you now. Ask your company administrator if it should be.'),
    'tool-round-limit': ('model', 'The agent reached its step limit before finishing its answer. Steps it already took may have completed; check them below.'),
    # ADR 0110 (2026-11-14): the member's open computer and an agent step share one browser.
    'computer-input-busy': ('host', 'Your open computer did not hand the browser to the agent, so that step did not run. '
                                    'Try again; if it repeats, choose Release computer, then Retry.'),
    'computer-not-started': ('host', 'The agent\u2019s computer did not start, so that step did not run. Try again in a minute.'),
    # A computer start that timed out or left the computer needing recovery before preparation.
    'computer-start-timeout': ('host', 'Your computer took too long to start. Try again.'),
    'computer-recovery-required': ('host', 'Your computer did not finish starting and needs recovery before your agent can run. '
                                           'Open Manage computer under the computer screen, choose Restart computer, then try again.'),
    'operation-denied': ('host', 'A platform service refused this step, so it did not run. Try again; if it repeats, tell your company administrator.'),
    'workspace-held': ('host', 'A hold covers this computer; the action was refused. Ask whoever runs Dezk for your company.'),
    # A host MCP call that the connector route or the MCP server refused, named apart from other refusals.
    'connector-call-refused': ('host', 'Your company\u2019s connector settings did not allow this call, so it did not run. '
                                       'Ask your company administrator to check the connector.'),
    'connector-server-error': ('host', 'The connected service did not accept this call, so it did not run. '
                                       'Try again; if it repeats, ask your company administrator to check the connector.'),
    'freshness-unavailable': ('authority', 'Your current access could not be confirmed, so the next step did not run. '
                                          'This is usually brief: check the steps already taken, then try again.'),
    'service-unavailable': ('host', 'A service the agent needs is not responding right now. Try again in a minute.'),
    'outcome-unconfirmed': ('host', 'We could not confirm whether that step finished. Check its result before asking again.'),
    'delivery-policy-changed': ('host', 'The answer could not be saved because your company’s access rules changed while the agent was working. Ask again.'),
    'invalid-service-response': ('host', 'A service the agent needs gave an unusable answer. Try again in a minute.'),
    'provider-response-invalid': ('provider-response', 'The AI model gave an incomplete answer. Try again.'),
    'provider-usage-limit': ('provider-response', 'The AI provider refused this model request because its account reached a spending limit. Ask your company administrator to check the account of the model key.'),
    'provider-billing': ('provider-response', 'The AI provider refused this model request because of an account payment problem. Ask your company administrator to check the account of the model key.'),
    'provider-authentication': ('provider-response', 'The AI provider refused the model key for this request. Ask your company administrator to check or replace the key under Admin, Models, Keys.'),
    'provider-rate-limit': ('provider-response', 'The AI provider is limiting requests right now, so this model request did not run. Wait a few minutes, check the steps already taken, then try again.'),
    'provider-request-refused': ('provider-response', 'The AI provider refused this model request, so it did not run. Ask your company administrator to check the model settings.'),
    # ADR 0045: a reply from another model, such as the dated version of a registered short name.
    'provider-model-mismatch': ('provider-response', 'The AI provider answered with a different model than the one '
                                                     'your company chose, so the answer was refused. A company administrator should '
                                                     'enter the exact, dated model name under Models.'),
    # An HTTP 5xx from the model provider in a round with no tool
    # effect. The host retried the round once when nothing of it was observed.
    'model-service-error': ('provider-response', 'The AI provider had an error or is overloaded, so it did not answer this model request. Wait a few minutes, check the steps already taken, then try again.'),
    'provider-unreachable': ('provider-transport', 'The AI model took too long to answer. Check the steps already taken, then try again.'),
    'worker-unavailable': ('model-worker', 'Your agent could not start this reply. Send it again; if it keeps happening, tell your company administrator.'),
    'turn-not-assembled': ('model-worker', 'Your agent\u2019s tools or model could not be prepared, so nothing ran. '
                                           'Ask your company administrator to check the Models and Connectors '
                                           'settings.'),
    'worker-failed': ('model-worker', 'Your agent stopped before finishing. Check the steps already taken, then send it again.'),
    # ADR 0287 rule 6: a routine or an agent message waited 15 minutes for memory on a busy host.
    'computer-busy': ('admission', 'Your computer was busy with other work for 15 minutes, so this routine or agent '
                                   'message did not run. A routine runs again at its next time; you can also ask again now.'),
    'session-unavailable': ('admission', 'Your sign-in ended before this message ran. Sign in again and send it again.'),
    'turn-interrupted': ('admission', 'The service restarted before your message ran. Send it again.'),
    # A mid-turn steering note for a turn that ended or closed steering. The chat edge reads this code,
    # because the service RPC carries only the code across, never the refusal text, and submits the note as a new turn.
    'turn-ended': ('host', 'The agent had already finished that reply, so the note was not added to it.'),
    'model-output-repeated': ('model', 'The agent kept repeating itself, so the answer was stopped. Steps it already took may have completed; check them before trying again.'),
    'turn-time-limit': ('host', 'The agent reached its time limit before finishing. Steps it already took may have '
                                'completed; check them below, or ask for less in one message.'),
    # The stored code of a model use limit that an extension sets; its text comes from the extension.
    'budget-exhausted': ('authority', 'This reply paused at a limit of the company. Ask your company administrator.'),
    'model-answer-empty': ('model', 'The agent stopped without a final answer. Steps it already took may have completed; check them below.'),
    'model-context-limit': ('model', 'The next model request could not fit within the configured context limit. Start a new conversation or choose a model with more context. A company administrator can open Admin → Models → Edit and check Context window (tokens) and Maximum response (tokens) against the model or server’s capacity. Earlier steps may have completed; check them before retrying.'),
    'model-context-size-limit': ('model', 'The conversation and tool definitions exceed the platform request-size limit. Start a new conversation or turn off unused connections under Connections. A larger model context setting does not change this platform limit. Earlier steps may have completed; check them before retrying.'),
    'model-output-limit': ('model', 'The model reached its reply length limit, so this answer was cut short. Ask for smaller parts or a file with the full output. Steps already taken may have completed.'),
    # The reply had no visible text; the whole limit went to the model's reasoning.
    'model-reasoning-limit': ('model', 'The model used its whole reply length limit on reasoning and wrote no answer. Steps already taken may have completed. A company administrator can lower its reasoning effort or raise Maximum response under Admin → Models → Edit.'),
    # The corrective continuation that turns the next round into a final answer round.
    'correction-limit-final': ('model', 'The agent reached its correction limit, so it gave its final answer from '
                                        'the steps it had already taken. Check the answer.'),
    'final-tool-call-retry': ('model', 'The agent tried to use a tool after its tools were closed, so it was asked '
                                       'once more for its final answer.'),
    'empty-answer-retry': ('model', 'The agent sent an empty reply, so it was asked once more for its answer.'),
    'member-steering': ('model', 'The member sent a steering note while the agent was answering, '
                                 'so it took another round to incorporate it.'),
    'action-not-completed': ('model', 'The agent did not do what you asked. Ask again, more specifically.'),
    'answer-not-grounded': ('model', 'The agent answered without reading the connected account this request needed, '
                                     'so nothing in the answer above was checked against your data. '
                                     'Treat it as unverified and ask again.'),
    'tool-arguments-invalid': ('model', 'The agent used a tool the wrong way. Ask again.'),
    'tool-routing-invalid': ('model', 'The agent used a tool the wrong way, so nothing ran. Ask again.'),
    'tool-not-admitted': ('authority', 'The agent asked for a tool it is not allowed to use here, so nothing ran. Ask your company administrator if it should be.'),
    'tool-call-unavailable': ('model', 'The agent asked to repeat a step that had already ended, so nothing ran. Ask again.'),
    'network-refused-repeated': ('model', 'Every website the agent tried was unreachable or not on '
                                          'your company\u2019s allowed list. Ask a network '
                                          'administrator to allow it on the Network page, or ask for a source '
                                          'that is allowed.'),
    'tool-failures-repeated': ('model', 'The agent\u2019s commands kept failing the same way (permission denied, '
                                        'a missing file or command), so it stopped. Narrow the request or '
                                        'say what it should use.'),
    # ADR 0200: no built-in model remains; a company answers only from a model it registered.
    'no-company-model': ('model', 'Your company has no model yet. An administrator can add one in Admin \u203a Models.'),
    'model-not-served': ('model-preflight', 'The configured model is not listed by its endpoint. Ask your company administrator to check the model under Admin, Models, or choose another model.'),
    'model-credential-unavailable': ('model-preflight', 'The configured model key could not be loaded. Ask your company administrator to check the key binding under Admin, Models, Keys.'),
    'model-connection-security': ('model-preflight', 'A secure connection to the model endpoint could not be verified. Ask your company administrator to check the endpoint and its TLS certificate.'),
    'model-connection-failed': ('model-preflight', 'The model endpoint could not be reached. Try again later; if it repeats, ask your company administrator to check the endpoint and network.'),
    'model-unavailable': ('model', 'The AI model your company chose is not working right now. A company administrator can test it or choose another under Admin, Models.'),
    'review-blocked': ('review', 'Automated review blocked the agent\u2019s next action, so it stopped. '
                                 'That action did not run; earlier steps may have completed. '
                                 'Rephrase the request, or ask a security administrator about the company\u2019s '
                                 'review settings.'),
    'review-unavailable': ('review', 'Automated review could not check the agent\u2019s next action, so it '
                                     'stopped. That action did not run; earlier steps may have '
                                     'completed. Try again shortly, or ask a security administrator to check the '
                                     'review model.'),
    # The stored codes of a model rule that an extension sets (ADR 0194); their texts come from the extension.
    'sovereign-model-required': ('sovereign', 'A company rule does not allow this conversation with this model, so '
                                              'the message was not sent. Choose another model, or start a new '
                                              'conversation.'),
    'file-access-blocked': ('sovereign', 'A company rule does not allow files with this model. Choose another '
                                         'model to use files.'),
    # 2026-10-11: the member's own Cancel; it outranks the host's report of the
    # stopped run, and keeps the warning that started actions may have completed.
    # Take control on the shared computer stops a turn the same way, also another agent's,
    # so the text names both.
    'canceled-by-member': ('admission', 'This reply stopped because you canceled it or took control of the computer. '
                                        'Anything the agent had already started may have completed; check its steps '
                                        'before sending it again.'),
    # ADR 0195: an authorized administrator stopped the run from Activity; it ranks as
    # the member's own Cancel does, and never names the administrator.
    'stopped-by-administrator': ('admission', 'A company administrator stopped this reply. Anything the agent had '
                                              'already started may have completed; check its steps before sending it again.'),
    'turn-failed': ('turn', 'Something went wrong and the reply stopped. Try again; if it repeats, tell your company administrator.'),
    # ADR 0316 section 3: a background job that did not end within its run time.
    'job-time-limit': ('host', 'The background job reached its run time limit before it finished. Steps it already '
                               'took may have completed.'),
    'agent-unavailable': ('host', 'The agent was suspended or deleted before its background job started.'),
    'stopped-by-agent': ('host', 'The agent stopped this background job before it finished. Steps it already took '
                                 'may have completed.'),
    # A turn that already holds the most steering notes that one turn takes.
    'note-limit': ('turn', 'This work already has the most notes that it can take.'),
    # ADR 0316 amendment of 2026-12-20: a job attempt that reached its run deadline; the next attempt continues it.
    'run-deadline': ('turn', 'The background job paused at the end of one run. It continues in its next run.'),
    # ADR 0316 amendment of 2026-12-28 (Proposed): background work asked its member a question and waits for the answer.
    'member-answer': ('turn', 'The agent asked a question and waits for your answer.'),
    'question-expired': ('turn', 'The agent asked a question and got no answer in time, so this work ended. Steps it '
                                 'already took may have completed.'),
    'question-limit': ('host', 'The agent had a question, but this work could not wait for your answer. Other work in '
                               'this workspace may already wait for you. Steps it already took may have completed.'),
}

# docs/editions.md: the codes whose member text an extension may give. An extension gives its own text for
# these codes through the ``denials`` part of the providers registry (``workspaces.extensions.provided``). The code, the stage and every other text stay the same.
REGISTERED_TEXT_CODES = frozenset({'provider-usage-limit', 'provider-billing', 'budget-exhausted',
                                   'sovereign-model-required', 'file-access-blocked'})


class _Catalog(Mapping):
    """The closed catalog {code: (stage, text)}. The codes and the stages are fixed here. The text of a code of
    :data:`REGISTERED_TEXT_CODES` comes from the ``denials`` part on the first read of such a code, so a membership
    check or a read of another code never loads an extension. A registered text for another code, or one that is
    not a non-empty string, refuses (``ProviderDenied``). This is an application guard on the text, not a boundary."""

    def __init__(self, entries):
        self._entries = MappingProxyType(dict(entries))
        self._texts = None

    def _registered(self):
        if self._texts is None:
            from .extensions import provided
            # Note: only an open tree, whose part is None, has no registered text.
            texts = provided('denials')
            texts = {} if texts is None else texts
            if (not isinstance(texts, Mapping) or not set(texts) <= REGISTERED_TEXT_CODES
                    or any(type(text) is not str or not text for text in texts.values())):
                raise ProviderDenied('The registered denial texts are malformed.')
            self._texts = MappingProxyType(dict(texts))
        return self._texts

    def __getitem__(self, code):
        stage, text = self._entries[code]
        if code in REGISTERED_TEXT_CODES:
            text = self._registered().get(code, text)
        return stage, text

    def __contains__(self, code):
        return code in self._entries

    def __iter__(self):
        return iter(self._entries)

    def __len__(self):
        return len(self._entries)


CATALOG = _Catalog(_OPEN_CATALOG)


# A denial raised before a turn's first round leaves the reader a bare cancel
# unless it says which lane refused: an oversized host tool table and a worker
# that never received its access rules both read as "a host service refused the
# operation" otherwise (iteration 182, 2026-09-23). The raise site's own code is
# kept whenever it has one; only the catch-all is named by its stage.
PRE_ROUND_STAGES = {
    'startup': 'worker-unavailable',
    'audit-startup': 'worker-unavailable',
    'managed-policy-startup': 'worker-unavailable',
    'node-policy-startup': 'worker-unavailable',
    'published-session': 'turn-not-assembled',
    'guest-channel': 'worker-unavailable',
}


def staged(value, stage):
    """Name the lane of a pre-round refusal that named none of its own."""
    value = checked(value)
    if value['code'] != 'operation-denied' or stage not in PRE_ROUND_STAGES:
        return value
    return diagnostic(PRE_ROUND_STAGES[stage])


def registered_fields():
    """docs/editions.md (R9-S): the further fields of a diagnostic, {code: {field: allowed values}}, from the
    named part of the providers registry (``workspaces.extensions.provided``); the open edition has
    none, so each of its diagnostics holds only its code and stage. A part for an unknown code, a field ``code`` or
    ``stage``, or values that are not a set of strings refuses (``ProviderDenied``). Read for each diagnostic that
    has a further field, and only then. This is an application guard on the shape, not a boundary."""
    from .extensions import provided
    fields = provided('diagnostic_fields')
    fields = {} if fields is None else fields
    if (not isinstance(fields, Mapping) or not set(fields) <= set(_OPEN_CATALOG)
            or any(not isinstance(named, Mapping) or not named or set(named) & {'code', 'stage'}
                   or any(type(name) is not str or not isinstance(values, frozenset)
                          or any(type(item) is not str for item in values) for name, values in named.items())
                   for named in fields.values())):
        raise ProviderDenied('The registered fields of a diagnostic are malformed.')
    return fields


def diagnostic(code, **fields):
    """The closed diagnostic of ``code``. A further field is kept only where :func:`registered_fields` names it for
    the code and its value is one of the field's values; any other is dropped, as is any field in the open edition."""
    code = code if isinstance(code, str) and code in CATALOG else 'turn-failed'
    value = {'code': code, 'stage': _OPEN_CATALOG[code][0]}
    if any(item is not None for item in fields.values()):
        named = registered_fields().get(code, {})
        for name, item in fields.items():
            if name in named and isinstance(item, str) and item in named[name]:
                value[name] = item
    return value


PROVIDER_REFUSAL_CODES = frozenset({'provider-usage-limit', 'provider-billing',
    'provider-authentication', 'provider-rate-limit', 'provider-request-refused', 'model-context-limit'})

# ADR 0316 amendment of 2026-12-28 (Proposed): the ends of a model request that a later request can pass. Work that
# nobody waits for waits and continues after one of them. Every other refusal needs a change by a person.
PROVIDER_WAIT_CODES = ('provider-rate-limit', 'model-service-error', 'provider-unreachable', 'model-connection-failed')
# The same amendment: every reason for which such work goes back to the queue and waits until a time. ``member-answer``
# waits for the member's answer to the work's question (``workspaces.background_questions``).
WAIT_CODES = (*PROVIDER_WAIT_CODES, 'member-answer')


def provider_refusal(category):
    """A closed category for a confirmed HTTP refusal, never provider text."""
    codes = {'usage-limit': 'provider-usage-limit', 'billing': 'provider-billing',
             'authentication': 'provider-authentication', 'rate-limit': 'provider-rate-limit',
             'context-limit': 'model-context-limit'}
    code = codes.get(category) if isinstance(category, str) else None
    return diagnostic(code or 'provider-request-refused')


def checked(value):
    if (isinstance(value, dict) and {'code', 'stage'} <= set(value)
            and isinstance(value['code'], str) and value['code'] in CATALOG
            and value['stage'] == _OPEN_CATALOG[value['code']][0]):
        further = further_fields(value)
        if not further or set(further) <= set(registered_fields().get(value['code'], ())):
            return diagnostic(value['code'], **further)
    return diagnostic('turn-failed')


def further_fields(value):
    """The fields of a checked diagnostic other than its code and stage, as keywords of :func:`diagnostic`."""
    return {name: item for name, item in value.items() if name not in ('code', 'stage')}


class DiagnosticDenied(ProviderDenied):
    def __init__(self, code, **fields):
        self.diagnostic = diagnostic(code, **fields)
        super().__init__(CATALOG[self.diagnostic['code']][1])


class NoEffectDiagnosticDenied(DiagnosticDenied):
    """A closed denial reached before any requested tool could execute."""
    no_effect = True


class ProviderTransportTimeout(DiagnosticDenied):
    """A provider-side timeout, with no-effect proof only for pre-send connect."""

    def __init__(self, *, connect):
        self.no_effect = connect
        super().__init__('provider-unreachable')


class RecoverableProviderTimeout(DiagnosticDenied):
    """A worker proved terminal timeout, settled stream, and idle model gate."""

    def __init__(self):
        super().__init__('provider-unreachable')


def relabeled(message, cause):
    """A new denial with the host's own text that keeps ``cause``'s closed reason.

    A wrapper that raised a fresh ProviderDenied dropped the diagnostic and the
    retry bit, so a freshness lapse reached the page as a bare operation-denied
    (iteration 181, 2026-09-23). The class, diagnostic and retry bit carry over;
    the cause's text never does.
    """
    denied = (FreshnessUnavailable if isinstance(cause, FreshnessUnavailable) else ProviderDenied)(message)
    if isinstance(cause, ProviderDenied):
        value = getattr(cause, 'diagnostic', None)
        if value is not None:
            denied.diagnostic = checked(value)
        if getattr(cause, 'retryable', False) is True:
            denied.retryable = True
    return denied


def from_exception(exc):
    if isinstance(exc, FreshnessUnavailable):
        return diagnostic('freshness-unavailable')
    value = getattr(exc, 'diagnostic', None)
    if value is not None:
        return checked(value)
    phase = getattr(exc, 'rpc_phase', None)
    if phase in ('send', 'receive'):
        return diagnostic('outcome-unconfirmed')
    if phase == 'connect':
        return diagnostic('service-unavailable')
    if phase == 'decode':
        return diagnostic('invalid-service-response')
    if isinstance(exc, ProviderDenied):
        return diagnostic('operation-denied')
    return diagnostic('turn-failed')


def public(value):
    value = checked(value)
    return {'code': value['code'], 'stage': value['stage'], 'message': CATALOG[value['code']][1]}


def metadata_refusal(status):
    """Classify metadata HTTP status without reading a provider error body."""
    code = ('provider-authentication' if status in (401, 403) else
            'provider-rate-limit' if status == 429 else
            'model-service-error' if 500 <= status <= 599 else
            'model-unavailable')
    return DiagnosticDenied(code)


def connection_failure(exc):
    """The closed code of a model connection that failed, or None for another exception."""
    import aiohttp
    if isinstance(exc, aiohttp.ClientSSLError):
        return 'model-connection-security'
    if isinstance(exc, TimeoutError):
        return 'provider-unreachable'
    return 'model-connection-failed' if isinstance(exc, aiohttp.ClientConnectionError) else None


def model_preflight_denied(exc):
    """Preserve only closed evidence while keeping the no-inference proof."""
    import aiohttp
    from .model_broker import ModelNotAttempted
    code = connection_failure(exc)
    if code is None and isinstance(exc, (ValueError, aiohttp.ContentTypeError)):
        code = 'provider-response-invalid'
    elif code is None:
        value = from_exception(exc)
        code = 'model-unavailable' if value['code'] == 'operation-denied' else value['code']
    error = ModelNotAttempted('Model preflight did not complete.')
    error.diagnostic = diagnostic(code)
    return error


# Retry-After header parsing: bounded finite seconds only, never retain raw provider header text.
MAX_RETRY_AFTER_SECONDS = 30.0
_RETRY_AFTER_HEADER_LIMIT = 64
_RETRY_AFTER_MAX_PARSED = 86400.0
_RETRY_AFTER_NUMBER = re.compile(r'^\d+(?:\.\d+)?$')


def retry_after_seconds(value, *, now=None, scale=1):
    """Parse an untrusted Retry-After value (seconds or HTTP-date) into bounded finite seconds, or None."""
    if value is None or type(value) is bool:
        return None
    if isinstance(value, (int, float)):
        seconds = float(value) / scale
        if not math.isfinite(seconds) or seconds < 0:
            return None
        return min(seconds, _RETRY_AFTER_MAX_PARSED)
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw or len(raw) > _RETRY_AFTER_HEADER_LIMIT:
        return None
    if _RETRY_AFTER_NUMBER.fullmatch(raw):
        seconds = float(raw) / scale
        return min(seconds, _RETRY_AFTER_MAX_PARSED) if math.isfinite(seconds) else None
    if scale != 1:
        return None
    try:
        parsed = parsedate_to_datetime(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        delta = parsed.timestamp() - (time.time() if now is None else now)
    except (TypeError, ValueError, IndexError, OverflowError, OSError):
        return None
    if not math.isfinite(delta):
        return None
    return min(max(0.0, delta), _RETRY_AFTER_MAX_PARSED)


def _response_header(response, name):
    headers = getattr(response, 'headers', None)
    if headers is None:
        return None
    raw = headers.get(name) if hasattr(headers, 'get') else None
    if raw is None and hasattr(headers, 'items'):
        raw = next((v for k, v in headers.items() if isinstance(k, str) and k.lower() == name.lower()), None)
    return raw


def response_retry_after(response, *, now=None):
    """Read and parse Retry-After from an HTTP response without retaining header text."""
    return retry_after_seconds(_response_header(response, 'Retry-After'), now=now)


# The reset header of each limit that a provider reports, with the header of what is left of it.
_LIMIT_HEADERS = (
    *((f'x-ratelimit-reset{part}', f'x-ratelimit-remaining{part}') for part in ('', '-requests', '-tokens')),
    *((f'anthropic-ratelimit-{part}-reset', f'anthropic-ratelimit-{part}-remaining')
      for part in ('requests', 'tokens', 'input-tokens', 'output-tokens')))
_LIMIT_DURATION = re.compile(r'(?=\d)(?:(\d{1,6})h)?(?:(\d{1,6})m(?!s))?(?:(\d{1,6}(?:\.\d{1,9})?)s)?(?:(\d{1,9})ms)?')


def limit_reset_seconds(value, *, now=None):
    """Parse an untrusted limit reset (a duration such as ``6m0s``, an RFC 3339 time, or Unix seconds or milliseconds)
    into bounded finite seconds from now, or None."""
    if not isinstance(value, str) or not value.strip() or len(value) > _RETRY_AFTER_HEADER_LIMIT:
        return None
    raw, now = value.strip(), time.time() if now is None else now
    duration = _LIMIT_DURATION.fullmatch(raw)
    try:
        if duration is not None:
            hours, minutes, seconds, thousandths = (float(part or 0) for part in duration.groups())
            return retry_after_seconds(hours * 3600 + minutes * 60 + seconds + thousandths / 1000)
        if _RETRY_AFTER_NUMBER.fullmatch(raw):
            number = float(raw)
            # A small number is the seconds from now; a time in this century has at least 10 digits.
            moment = now + number if number < 1e9 else number / 1000 if number >= 1e12 else number
        else:
            moment = datetime.fromisoformat(raw)
            moment = (moment if moment.tzinfo is not None else moment.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError, OSError):
        return None
    return retry_after_seconds(max(0.0, moment - now))


def response_reset_after(response, *, now=None):
    """The seconds until a provider says that it takes requests again, or None: its Retry-After, or else the last
    reset of the limits of which its response says that nothing is left. Header text is never retained."""
    found = response_retry_after(response, now=now)
    if found is not None:
        return found
    found = retry_after_seconds(_response_header(response, 'retry-after-ms'), scale=1000)
    if found is not None:
        return found
    resets = [limit_reset_seconds(_response_header(response, reset), now=now) for reset, left in _LIMIT_HEADERS
              if retry_after_seconds(_response_header(response, left)) == 0]
    return max((reset for reset in resets if reset is not None), default=None)
