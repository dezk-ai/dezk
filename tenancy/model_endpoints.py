"""Registering a tenant's model endpoints from the Company drawer's Models tab.

ADR 0076 makes the model endpoint a tenant record: a security administrator
writes an immutable revision naming one model server (its kind, base URL,
model name and bounds) the tenant's bots may answer from, and the runtime
serves the selected endpoint on the next turn. Nothing here reaches a model
server. Connection tests use the runtime registry. Explicit prompt tests use
the administrative round service. The page itself connects nowhere.
"""
import logging
import os
import re

from .capability_contract import Capability as C
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q

from workspaces.service_rpc import RPC_HISTORY_RESPONSE_LIMIT, rpc
from workspaces.errors import ProviderDenied
from workspaces.model_endpoint import (ANTHROPIC_API_BASE, CONTEXT_TOKENS, EFFORTS, KINDS_WITH_KEY, OPENAI_API_BASE,
                                       OUTPUT_TOKENS, EndpointInvalid, anthropic_alias_refusal,
                                       bedrock_base_url_checked, checked_kind, checked_tokens,
                                       clamp_effort, discover_result_checked, efforts_checked, endpoint_key_provider,
                                       normalized_base_url, normalized_label, normalized_model, result_checked,
                                       sampling_kind, x_search_capable)
from workspaces.model_family import admin_efforts
from .model_provider_keys import current_key, current_version, named_key_checked, ready_probe
from .model_access import UNRESOLVED
from .models import Membership, ModelEndpoint, ModelEndpointTest, ModelProviderKey, Organization

ENDPOINT_ROLES = (Membership.Role.SECURITY_ADMIN,)
TEST_WAIT = 15  # The registry's probe is bounded at 10 s; the socket wait covers it.

KIND_DESCRIPTIONS = {
    ModelEndpoint.Kind.OPENAI: ('The OpenAI API or a vLLM or compatible chat server. For the OpenAI API, use '
                                'https://api.openai.com and the OpenAI API key. For vLLM and compatible servers, '
                                'use the server URL and the OpenAI-compatible key, and configure tool calling on the server.'),
    ModelEndpoint.Kind.OLLAMA: 'An Ollama server; the model name as `ollama list` shows it. '
                               'Choose Test once before you select it.',
    ModelEndpoint.Kind.LLAMA_SERVER: 'A llama.cpp llama-server (OpenAI-compatible); the model is the path /props reports.',
    ModelEndpoint.Kind.ANTHROPIC: 'The Anthropic Messages API with a company Anthropic key, which you choose under '
                                  'Authentication; the model is the model id, and Test verifies it with that key.',
    ModelEndpoint.Kind.BEDROCK: ('Native AWS Bedrock Converse API using IAM access keys (with optional session token '
                                 'or STS AssumeRole). Enter a regional runtime endpoint such as '
                                 'https://bedrock-runtime.us-east-1.amazonaws.com and choose an AWS Bedrock key '
                                 'under Authentication.'),
}
OUTCOME_TEXT = {
    'reachable': 'Reachable, model present.',
    'unreachable': 'Unreachable: the server did not answer at that address.',
    'tls-refused': 'TLS refused: the certificate did not verify against the system trust store.',
    'model-missing': 'Model missing: the server answered but does not serve that model, or not to this account.',
    'digest-changed': 'The model on that server changed since it was tested. Save the model again, then choose Test, to accept the new version.',
    'version-mismatch': "That server's version isn't supported. Ask whoever runs Dezk for your company which version to run.",
    'key-refused': 'Key refused: the API did not accept the registered key, or the key is no longer current.',
    'unsupported': "This model can't be tested from this page.",
}
# A server without a model list answered the route and the key, but not whether it serves the model.
UNVERIFIED_TEXT = ('Reachable, model not verified: this server lists no models, so the model ID is checked only when '
                   'it answers a prompt. Use Test model to check it.')

logger = logging.getLogger(__name__)


def _administrator(member):
    if (not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE
            or not member.has_capability(C.MODELS)):
        raise ValidationError('Model endpoint registration requires a Company administrator.')


def current_model_endpoints(organization):
    """The newest revision per label, in label order: what the tab lists and
    the selection may name (when enabled)."""
    if not isinstance(organization, Organization):
        raise ValidationError('A tenant is required.')
    from .revisions import newest
    return sorted(newest(organization.model_endpoints, 'label').filter(removed=False)
                  .select_related('key', 'key__named_key', 'created_by__user'),
                  key=lambda record: record.name.lower())


def is_current(record):
    """Whether this revision is the newest for its label."""
    return not ModelEndpoint.objects.filter(organization_id=record.organization_id, label=record.label,
                                            revision__gt=record.revision).exists()


def recorded_digest(record):
    """The Ollama manifest digest the first successful test recorded for this
    revision, or '' when the endpoint has not been tested successfully."""
    if record is None or record.kind != ModelEndpoint.Kind.OLLAMA:
        return ''
    first = record.tests.filter(outcome=ModelEndpointTest.Outcome.REACHABLE).exclude(model_digest='').order_by('tested_at').first()
    return first.model_digest if first else ''


def _capability_test(record):
    """The newest successful test that read this Anthropic model's capabilities
    from the provider. A capability belongs to the provider's model, so a
    test of any revision of the label with the same server and model counts:
    an effort change is a new revision that no one has tested yet."""
    if record is None or record.kind != ModelEndpoint.Kind.ANTHROPIC:
        return None
    return ModelEndpointTest.objects.filter(
        organization_id=record.organization_id, endpoint__label=record.label, endpoint__kind=record.kind,
        endpoint__base_url=record.base_url, endpoint__model=record.model,
        outcome=ModelEndpointTest.Outcome.REACHABLE).exclude(thinking='').order_by('-tested_at').first()


def recorded_thinking(record):
    """The thinking capability that test read, or None when no test recorded one."""
    test = _capability_test(record)
    return test.thinking if test else None


def effort_choices(record):
    """The efforts an administrator may set for this model, low to high:
    for an Anthropic model, what its connection test read from the provider;
    for an OpenAI endpoint, its family's declared levels; else none."""
    if record.kind == ModelEndpoint.Kind.ANTHROPIC:
        test = _capability_test(record)
        if test is None:
            return ()
        return admin_efforts('anthropic-messages', record.model, test.thinking, efforts_checked(test.efforts),
                             family=record.family or None)
    if record.kind == ModelEndpoint.Kind.OPENAI:
        return admin_efforts('openai-api' if record.base_url == OPENAI_API_BASE else 'openai-chat', record.model,
                             family=record.family or None)
    return ()


def turn_effort(record):
    """The effort a turn runs with: the saved level clamped by pinned Hermes's
    rule to what the model accepts now, or None for the family's own setting."""
    return clamp_effort(record.effort, effort_choices(record)) if record.effort else None


def _clamped_anthropic_default(record):
    """The default thinking effort for an Anthropic model that cannot turn thinking off,
    clamped to the provider's recorded supported levels when known, else None."""
    if record.kind != ModelEndpoint.Kind.ANTHROPIC:
        return None
    from workspaces.anthropic_model import default_thinking_effort, thinking_required
    if not thinking_required(record.model, recorded_thinking(record)):
        return None
    computed = default_thinking_effort(record.max_output_tokens)
    choices = effort_choices(record)
    return clamp_effort(computed, choices) or computed if choices else computed


def _answer_effort(record):
    """The effort carried in an endpoint answer: the saved level clamped to what the
    model accepts, else the clamped default when a connection test narrowed an
    Anthropic thinking model's supported levels away from the adapter's default."""
    if saved := turn_effort(record):
        return saved
    if record.kind == ModelEndpoint.Kind.ANTHROPIC:
        from workspaces.anthropic_model import default_thinking_effort
        effective = _clamped_anthropic_default(record)
        if effective and effective != default_thinking_effort(record.max_output_tokens):
            return effective
    return None


def platform_default_effort(record):
    """The adapter's own default effort for `record`, ignoring any saved `record.effort`."""
    if record.kind == ModelEndpoint.Kind.ANTHROPIC:
        return _clamped_anthropic_default(record) or 'none'
    if record.kind == ModelEndpoint.Kind.OPENAI:
        from workspaces.model_family import resolve
        dialect = 'openai-api' if record.base_url == OPENAI_API_BASE else 'openai-chat'
        return resolve(dialect, record.model, record.family or None).reasoning_effort or ''
    return ''


def default_effort(record):
    """The level a turn on this model runs at without an agent's own effort: the saved
    level, else the adapter's own choice (the owner, 2026-11-10: the picker names it).
    An Anthropic model that cannot turn thinking off thinks at medium effort when its
    output ceiling is at least 16,384 tokens (low below that), clamped to what its
    connection test read when known, and does not think otherwise; an OpenAI model
    takes its family's level. '' when unknown."""
    if saved := turn_effort(record):
        return saved
    return platform_default_effort(record)


def agent_effort(record, effort):
    """An agent's own effort on this model revision, or None. A level the
    model does not accept now is ignored, so the turn keeps the model's setting."""
    return effort if effort and record is not None and effort in effort_choices(record) else None


def recorded_digests(records):
    """`recorded_digest` for each of these revisions in one query."""
    from django.db.models import OuterRef, Subquery
    ollama = [record.pk for record in records if record.kind == ModelEndpoint.Kind.OLLAMA]
    if not ollama:
        return {}
    first = ModelEndpointTest.objects.filter(endpoint=OuterRef('pk'), outcome=ModelEndpointTest.Outcome.REACHABLE
                                             ).exclude(model_digest='').order_by('tested_at').values('model_digest')[:1]
    return {pk: digest or '' for pk, digest in ModelEndpoint.objects.filter(pk__in=ollama).annotate(
        digest=Subquery(first)).values_list('pk', 'digest')}


def last_test(record=None, *, organization=None, pin=''):
    query = ModelEndpointTest.objects.filter(endpoint=record) if record is not None else \
        ModelEndpointTest.objects.filter(organization=organization, endpoint=None, pin=pin)
    return query.select_related('tested_by__user').order_by('-tested_at').first()


def last_tests(records):
    """`last_test` for each of these revisions in two queries."""
    from django.db.models import OuterRef, Subquery
    if not records:
        return {}
    latest = ModelEndpointTest.objects.filter(endpoint=OuterRef('pk')).order_by('-tested_at').values('pk')[:1]
    chosen = dict(ModelEndpoint.objects.filter(pk__in=[record.pk for record in records]).annotate(
        test=Subquery(latest)).values_list('pk', 'test'))
    tests = ModelEndpointTest.objects.select_related('tested_by__user').in_bulk(
        [test for test in chosen.values() if test is not None])
    return {pk: tests.get(test) for pk, test in chosen.items()}


def _default_endpoint_lifecycles(organization, records):
    """Resolve closed lifecycle metadata for endpoints from cached Managed AI discovery.

    In the open edition this lookup is best-effort from the 60s cache populated
    when Admin > Models runs discovery; an extension registers an
    ``around('model.lifecycle', ...)`` hook backed by the authoritative catalog."""
    from .managed_ai_connect import cached_lifecycles, is_managed_endpoint
    if not records:
        return {}
    by_model = cached_lifecycles(organization)
    if not by_model:
        return {}
    out = {}
    for record in records:
        if is_managed_endpoint(record) and record.model in by_model:
            out[str(record.pk)] = dict(by_model[record.model])
    return out


def endpoint_lifecycles(organization, records):
    """Closed lifecycle metadata per endpoint id: {pk_str: {lifecycle, retires_on, replacement, replacement_label}}.

    An extension registers an ``around('model.lifecycle', ...)`` hook to supply
    live Managed AI catalog lifecycle metadata without the open edition importing it."""
    from workspaces.extensions import around
    records = list(records)
    if not records:
        return {}
    raw = around('model.lifecycle', _default_endpoint_lifecycles)(organization, records)
    if not isinstance(raw, dict):
        return {}
    from workspaces.model_endpoint import LIFECYCLE_STATES, _valid_iso_date
    clean = {}
    for record in records:
        key = str(record.pk)
        item = raw.get(key)
        if not isinstance(item, dict):
            continue
        state = item.get('lifecycle')
        if state not in LIFECYCLE_STATES:
            continue
        raw_retires = item.get('retires_on')
        retires_on = _valid_iso_date(raw_retires) if isinstance(raw_retires, str) else ''
        if state == 'retiring' and not retires_on:
            state = 'legacy'
        raw_rep = item.get('replacement')
        if isinstance(raw_rep, str):
            stripped_rep = raw_rep.strip()
            replacement = (
                stripped_rep
                if 0 < len(stripped_rep) <= 128 and all(33 <= ord(c) <= 126 for c in stripped_rep)
                else ''
            )
        else:
            replacement = ''
        raw_label = item.get('replacement_label')
        if isinstance(raw_label, str):
            stripped_label = raw_label.strip()
            replacement_label = (
                stripped_label
                if 0 < len(stripped_label) <= 80 and all(c.isprintable() and (not c.isspace() or c == ' ') for c in stripped_label)
                else ''
            )
        else:
            replacement_label = ''
        if state == 'active' and not retires_on and not replacement:
            continue
        clean[key] = {
            'lifecycle': state,
            'retires_on': retires_on,
            'replacement': replacement,
            'replacement_label': replacement_label,
        }
    return clean


def selectable(record, *, ignore_security=False, policy=UNRESOLVED, digests=None, lifecycles=None):
    """Whether the selection may name this revision, and why not otherwise.
    `digests` is a `recorded_digests` answer that covers this record."""
    if record.removed:
        return False, 'removed'
    if not record.enabled:
        return False, 'disabled'
    if lifecycles is not None and (lifecycles.get(str(record.pk)) or {}).get('lifecycle') == 'retired':
        return False, 'retired'
    if not ignore_security:
        from .model_access import allowed
        if not allowed(record.organization_id, f'endpoint:{record.pk}', policy=policy, endpoint=record):
            return False,'blocked by company model security restrictions'
    if record.kind == ModelEndpoint.Kind.OLLAMA and not (
            recorded_digest(record) if digests is None else digests.get(record.pk, '')):
        return False, 'Test required'
    if ((record.kind in (ModelEndpoint.Kind.ANTHROPIC, ModelEndpoint.Kind.BEDROCK) and record.key is None)
            or (record.key is not None and record.key.state != ModelProviderKey.State.ACTIVE)):
        return False, 'unavailable: its key is retired'
    if record.key is not None and record.key.provider != endpoint_key_provider(record.kind, record.base_url):
        # Registration never binds another provider's key; a row that does fails closed.
        return False, 'unavailable: its key belongs to another provider'
    if lifecycles is None:
        resolved_lifecycles = endpoint_lifecycles(record.organization, [record])
        if (resolved_lifecycles.get(str(record.pk)) or {}).get('lifecycle') == 'retired':
            return False, 'retired'
    return True, ''


def key_reference(record):
    """The ADR 0070 key reference an Anthropic endpoint was registered with:
    the custody handle and binding fields, never a secret; None for a kind
    without a key."""
    if record.key is None:
        return None
    return {'handle': str(record.key.handle), 'provider_workspace': record.key.provider_workspace,
            'key_id': record.key.key_id, 'key_version': record.key.key_version}


def endpoint_summaries(organization):
    from .model_access import current
    policy = current(organization)
    rows = []
    records = current_model_endpoints(organization)
    digests, tests = recorded_digests(records), last_tests(records)
    lifecycles = endpoint_lifecycles(organization, records)
    for record in records:
        lc = lifecycles.get(str(record.pk)) or {}
        ok, reason = selectable(record, policy=policy, digests=digests, lifecycles=lifecycles)
        rows.append({'record': record, 'selectable': ok, 'reason': reason, 'digest': digests.get(record.pk, ''),
                     'last_test': tests.get(record.pk), 'kind_description': KIND_DESCRIPTIONS.get(record.kind, ''),
                     'lifecycle': lc.get('lifecycle', 'active'),
                     'retires_on': lc.get('retires_on', ''),
                     'replacement': lc.get('replacement', ''),
                     'replacement_label': lc.get('replacement_label', '')})
    return rows


def endpoint_answer(record):
    """The registry answer for a selected endpoint revision: every field the
    worker needs to build the transport, and nothing the page typed beyond them."""
    return {'revision': record.revision, 'label': record.label, 'kind': record.kind, 'base_url': record.base_url,
            'model': record.model, 'context_tokens': record.context_tokens,
            'max_output_tokens': record.max_output_tokens,
            'digest': (recorded_digest(record) or None) if record.kind == ModelEndpoint.Kind.OLLAMA else None,
            'key': key_reference(record),
            **({'thinking': thinking} if (thinking := recorded_thinking(record)) else {}),
            **({'effort': effort} if (effort := _answer_effort(record)) else {}),
            # ADR 0289: Anthropic and Bedrock prompt caching; other kinds cache by themselves.
            **({'prompt_cache': True} if record.kind in (
                ModelEndpoint.Kind.ANTHROPIC, ModelEndpoint.Kind.BEDROCK) and record.prompt_cache else {}),
            **({'family': record.family} if record.family else {}),
            **({'images': True} if record.reads_images and record.kind in (
                ModelEndpoint.Kind.OPENAI, ModelEndpoint.Kind.LLAMA_SERVER, ModelEndpoint.Kind.BEDROCK) else {}),
            **_turn_limits(record),
            **({'sampling': record.sampling} if record.sampling and sampling_kind(record.kind, record.base_url) else {}),
            **({'strict_tools': False} if not record.strict_tool_rules else {}),
            **({'skill_list': record.skill_list} if record.skill_list != ModelEndpoint.SkillList.DESCRIBED else {}),
            **({'compact_at': record.compact_at} if record.compact_at else {}),
            **({'cache_warmup': True} if record.cache_warmup and sampling_kind(record.kind, record.base_url) else {}),
            # The owner's per-model check before a tool turn ends early.
            **({'check_ending': True} if record.check_ending else {}),
            **({'x_search': True} if record.x_search and x_search_capable(record.kind, record.base_url, record.model) else {}),
            # The owner's per-model limit on follow-through corrections in one turn.
            **({'correction_limit': record.correction_limit} if record.correction_limit else {})}


def _correction_limit(value):
    """0 for no limit, or the most follow-through corrections one turn may take."""
    from workspaces.model_endpoint import CORRECTION_LIMIT
    if type(value) is not int or not (value == 0 or CORRECTION_LIMIT[0] <= value <= CORRECTION_LIMIT[1]):
        raise ValidationError(f'Maximum corrections is a number from {CORRECTION_LIMIT[0]} to {CORRECTION_LIMIT[1]}, '
                              'or empty for no limit.')
    return value


def _compact_at(value):
    """ADR 0290: 0 for the platform default, or a share of the context window from COMPACT_AT."""
    from workspaces.model_endpoint import COMPACT_AT
    if type(value) is not int or not (value == 0 or COMPACT_AT[0] <= value <= COMPACT_AT[1]):
        raise ValidationError(f'Compact at is a percentage from {COMPACT_AT[0]} to {COMPACT_AT[1]}, or empty for the default.')
    return value


def _skill_list(value):
    """ADR 0289: one of the skill list choices; anything else is refused."""
    if value not in ModelEndpoint.SkillList.values:
        raise ValidationError('Choose Full list or Names plus matches for the skill list.')
    return value


def _turn_limits(record):
    """ADR 0289: the administrator's round limit and run time, for a kind whose profile can hold them."""
    from workspaces.model_endpoint import TURN_LIMIT_KINDS
    if record.kind not in TURN_LIMIT_KINDS:
        return {}
    return {**({'rounds': record.round_limit} if record.round_limit else {}),
            **({'run_seconds': record.run_seconds} if record.run_seconds else {})}


def checked_sampling(sampling):
    """ADR 0289: the sampling a save stores, in the bounds of a family presentation; {} keeps the family's."""
    from workspaces.model_family import SAMPLING_FIELDS, Presentation
    if type(sampling) is not dict or set(sampling) - set(SAMPLING_FIELDS):
        raise ValidationError('Enter sampling settings as numbers.')
    try:
        Presentation('sampling', 1, **sampling)
    except ProviderDenied:
        raise ValidationError('Sampling must be: temperature 0 to 2, top-p 0 to 1, top-k 1 to 1000, min-p 0 to 1, '
                              'presence penalty -2 to 2.') from None
    return {key: sampling[key] for key in SAMPLING_FIELDS if key in sampling}


def checked_turn_limits(round_limit, run_seconds):
    """The round limit and run time a save stores: 0 for the family's, else within the platform bounds."""
    from workspaces.model_protocol import DEFAULT_RUN_SECONDS, MAX_ROUNDS, MAX_RUN_SECONDS, MIN_ROUND_LIMIT
    for value, low, high, name in ((round_limit, MIN_ROUND_LIMIT, MAX_ROUNDS, 'Round limit'),
                                   (run_seconds, DEFAULT_RUN_SECONDS, MAX_RUN_SECONDS, 'Run time')):
        if type(value) is not int or (value and not low <= value <= high):
            raise ValidationError(f'{name} must be from {low} to {high}, or empty for the default.')
    return round_limit, run_seconds


def _check_display_name(organization, name, original_label):
    if any(record.name == name and record.label != original_label
           for record in current_model_endpoints(organization)):
        raise ValidationError('That display name is already used by another model. Choose a different name.')


def _registered_base_url(kind, base_url):
    """The base URL registration would store, or the input when it is invalid
    (registration then refuses it)."""
    try:
        return normalized_base_url(base_url, allow_path=kind == 'openai')
    except EndpointInvalid:
        return base_url


# The article before each key type label, by sound; a test checks that every type has one.
KEY_ARTICLES = {ModelProviderKey.Provider.ANTHROPIC: 'an', ModelProviderKey.Provider.OPENAI: 'an',
                ModelProviderKey.Provider.OPENAI_API: 'an', ModelProviderKey.Provider.AWS_BEDROCK: 'an'}


def _no_default_key(organization, provider):
    """The refusal when the provider has no active default key: choose an active key
    of that type, or, when the company has none, add one or ask for help. For an
    OpenAI-compatible server, the No key choice comes first."""
    label = ModelProviderKey.Provider(provider).label
    no_key = provider == ModelProviderKey.Provider.OPENAI
    if ModelProviderKey.objects.filter(organization=organization, provider=provider,
                                       state=ModelProviderKey.State.ACTIVE).exists():
        if no_key:
            return ValidationError(f'Your company has no active default {label} key. '
                                   'For a server without authentication, choose No key. '
                                   f'Otherwise choose an active {label} key under Authentication.')
        return ValidationError(f'Your company has no active default {label} key. '
                               f'Choose an active {label} key under Authentication.')
    if no_key:
        return ValidationError(f'Your company has no active {label} key. '
                               'For a server without authentication, choose No key. '
                               f'Otherwise add {KEY_ARTICLES[provider]} {label} key under Authentication, '
                               'or ask whoever runs Dezk for your company.')
    return ValidationError(f'Your company has no active {label} key. '
                           f'Add {KEY_ARTICLES[provider]} {label} key under Authentication, '
                           'or ask whoever runs Dezk for your company.')


def _binding_key(member, kind, base_url, use_key, model_key):
    """The key version a save binds (ADR 0199), or None; it refuses as the save does."""
    key = None
    if kind == 'anthropic' and base_url != ANTHROPIC_API_BASE:
        # The company's Anthropic key goes only to Anthropic.
        raise ValidationError(f'An Anthropic model uses {ANTHROPIC_API_BASE} only. '
                              'For another server, choose the OpenAI-compatible type.')
    if kind == 'bedrock':
        try:
            bedrock_base_url_checked(base_url)
        except EndpointInvalid as exc:
            raise ValidationError(str(exc)) from None
    provider = endpoint_key_provider(kind, base_url)
    if model_key is not None and (use_key is not True or provider is None):
        raise ValidationError('Only a model that uses a key can name one.')
    if model_key is not None:
        # The exact base URL still chooses the key type; a key of another type refuses.
        key = current_version(named_key_checked(member, getattr(model_key, 'pk', model_key), provider))
        if key is None:
            raise ValidationError('That key has no active version. Rotate it or choose another key.')
    elif kind == 'openai' and use_key is True:
        # The exact base URL chooses the key: the OpenAI API origin binds the
        # OpenAI API key, any other server the OpenAI-compatible key.
        key = current_key(member.organization, provider)
        if key is None:
            raise _no_default_key(member.organization, provider)
    elif kind in ('anthropic', 'bedrock'):
        if use_key is not True:
            if kind == 'anthropic':
                raise ValidationError('An Anthropic model needs a key. Choose an Anthropic key under Authentication.')
            raise ValidationError('An AWS Bedrock model needs a key. Choose an AWS Bedrock key under Authentication.')
        key = current_key(member.organization, provider)
        if key is None:
            raise _no_default_key(member.organization, provider)
    elif use_key is True:
        labels = [f'{ModelEndpoint.Kind(value).label} type' for value in KINDS_WITH_KEY]
        types = f"{', '.join(labels[:-1])} and the {labels[-1]}" if len(labels) > 1 else labels[0]
        raise ValidationError(f'Only the {types} use a key.')
    if (key is not None and provider == ModelProviderKey.Provider.OPENAI
            and key.registered_by_id != member.pk):
        # An OpenAI-compatible key may serve several servers, but only the person
        # who entered its current version, and so knows it, sends it to a new one. Another
        # administrator must not send a colleague's key to a server of their choice.
        # Revisions are kept, so the servers it served stay known.
        served = set(ModelEndpoint.objects.filter(organization_id=member.organization_id,
                                                  key__named_key_id=key.named_key_id)
                     .values_list('base_url', flat=True))
        if base_url not in served:
            raise ValidationError('Only the person who entered this key can use it for a new server. '
                                  'Add a new key, or ask them.')
    return key


_BEDROCK_FRONTIER_CLAUDE = re.compile(r'(?:^|[./:])claude-(?:opus|sonnet|fable)-(?:[4-9]|[1-9]\d)\b')


def default_strict_tool_rules(kind, base_url, model, *, family=None, thinking=None):
    """Default strict_tool_rules for a newly registered model endpoint (ADR 0289 section 6 amendment).

    Frontier thinking Anthropic models and OpenAI Responses API models that reason start with strict tool rules
    off so they do not carry ~6 KB of Qwen-targeted enforcement and verification rituals. Other
    models keep them on unless an administrator turns them off; existing endpoints are unchanged."""
    if kind == ModelEndpoint.Kind.ANTHROPIC:
        from workspaces.anthropic_model import thinking_required
        return not (thinking_required(model, thinking) or family == 'claude-thinking')
    if kind == ModelEndpoint.Kind.OPENAI and _registered_base_url(kind, base_url) == OPENAI_API_BASE:
        from workspaces.model_family import resolve
        presentation = resolve('openai-api', model, family or None)
        # A family that runs with no reasoning, such as GPT-6 Luna, keeps the rules on the Responses API too.
        return presentation.chat_completions or presentation.reasoning_effort == 'none'
    if kind == ModelEndpoint.Kind.BEDROCK:
        return not (family == 'claude-thinking' or _BEDROCK_FRONTIER_CLAUDE.search((model or '').lower()) is not None)
    return True


@transaction.atomic
def register_model_endpoint(member, *, label, kind, base_url, model, context_tokens, max_output_tokens,
                            use_key=False, enabled=True, display_name="", model_key=None, effort="", probed=False,
                            prompt_cache=True, family="", reads_images=False, round_limit=0, run_seconds=0,
                            sampling=None, strict_tool_rules=None, skill_list="described", compact_at=0,
                            cache_warmup=False, check_ending=False, correction_limit=0, probed_thinking=None,
                            x_search=False):
    """Record a new immutable revision of one of the tenant's model endpoints.

    ADR 0199: `model_key` names the company key to bind, by id; its current
    version is bound. Without it, a keyed endpoint binds the provider's default key.
    `probed` is the key version id a Test passed with (None for no key); a
    different current version refuses, so a save never binds an untested key."""
    _administrator(member)
    try:
        label = normalized_label(label)
        display_name = normalized_label(display_name) if display_name else ""
        kind = checked_kind(kind)
        # Accept OpenAI-compatible base URLs with optional path prefixes (OpenRouter, Qwen, Gemini, Groq);
        # bare /v1 collapses to the canonical origin.
        base_url = normalized_base_url(base_url, allow_path=kind == 'openai')
        if kind == ModelEndpoint.Kind.BEDROCK:
            bedrock_base_url_checked(base_url)
        model = normalized_model(kind, model)
        refusal = anthropic_alias_refusal(model) if kind == 'anthropic' else None
        if refusal is not None:
            raise EndpointInvalid(refusal)
        context_tokens = checked_tokens(context_tokens, CONTEXT_TOKENS, 'Context')
        max_output_tokens = checked_tokens(max_output_tokens, OUTPUT_TOKENS, 'Maximum reply length')
    except EndpointInvalid as exc:
        raise ValidationError(str(exc)) from None
    if max_output_tokens >= context_tokens:
        raise ValidationError('The maximum reply length must be smaller than the context size.')
    key = _binding_key(member, kind, base_url, use_key, model_key)
    if probed is not False and (None if key is None else key.pk) != probed:
        raise ValidationError('The key changed while the model was tested. Save again.')
    organization = Organization.objects.select_for_update().get(pk=member.organization_id)
    _administrator(member)
    from .model_access import origin_allowed
    if not origin_allowed(organization,base_url):
        raise ValidationError('Company security restrictions do not permit this provider origin.')
    _check_display_name(organization, display_name or label, label)
    round_limit, run_seconds = checked_turn_limits(round_limit or 0, run_seconds or 0)
    sampling = checked_sampling(sampling or {}) if sampling_kind(kind, _registered_base_url(kind, base_url)) else {}
    current = organization.model_endpoints.order_by('-revision').first()
    record = ModelEndpoint(
        organization=organization, revision=1 if current is None else current.revision + 1,
        label=label, display_name=display_name, kind=kind, base_url=base_url, model=model, context_tokens=context_tokens,
        max_output_tokens=max_output_tokens, key=key, enabled=enabled is True, effort=effort or "",
        prompt_cache=prompt_cache is not False, family=family or "", reads_images=reads_images is True,
        round_limit=round_limit, run_seconds=run_seconds, sampling=sampling,
        strict_tool_rules=strict_tool_rules is not False, skill_list=_skill_list(skill_list or "described"),
        compact_at=_compact_at(compact_at or 0), cache_warmup=cache_warmup is True,
        check_ending=check_ending is True, correction_limit=_correction_limit(correction_limit or 0),
        x_search=x_search is True and x_search_capable(kind, _registered_base_url(kind, base_url), model),
        created_by=member)
    # ADR 0289: a choice only for a model name the family table does not list; a listed name keeps its own.
    from workspaces.model_endpoint import endpoint_dialect
    from workspaces.model_family import BEHAVES_LIKE, MEMBERS
    dialect = endpoint_dialect(record.kind, record.base_url)
    if record.family and (dialect is None or record.model in MEMBERS.get(dialect, {})):
        record.family = ""
    elif record.family and record.family not in {key for key, _ in BEHAVES_LIKE.get(dialect, ())}:
        raise ValidationError('Choose one of the listed models for Behaves like, or Default.')
    if strict_tool_rules is None:
        record.strict_tool_rules = default_strict_tool_rules(
            record.kind, record.base_url, record.model, family=record.family, thinking=probed_thinking)
    if record.family:
        # A choice the model cannot run with, such as a family that forbids thinking for a model that
        # must think, is refused now rather than at its first turn.
        from workspaces.errors import ProviderDenied
        from workspaces.model_endpoint_transport import select_endpoint_profile
        try:
            select_endpoint_profile(endpoint_answer(record))
        except ProviderDenied:
            raise ValidationError('This model cannot use the settings of the model chosen under Behaves like. '
                                  'Choose another one, or Default.') from None
    if record.effort and (record.effort not in EFFORTS or record.effort not in effort_choices(record)):
        raise ValidationError('This model does not accept that effort. Choose one of the listed levels, '
                              'or Default. Test the model to list the levels its provider accepts.')
    record.save()
    return record


@transaction.atomic
def set_enabled(member, record, enabled, probed=False, test_result=None):
    """A revision with the flag changed and every other field kept; a saved
    effort the model no longer accepts is clamped as a turn would clamp it."""
    _administrator(member)
    Organization.objects.select_for_update().get(pk=member.organization_id)
    if record.organization_id != member.organization_id or record.removed or not is_current(record):
        raise ValidationError('That model was changed since this page loaded. Reload and try again.')
    revised = register_model_endpoint(
        member, label=record.label, kind=record.kind, base_url=record.base_url, model=record.model,
        context_tokens=record.context_tokens, max_output_tokens=record.max_output_tokens,
        use_key=record.key is not None, enabled=enabled, display_name=record.display_name,
        model_key=record.key.named_key_id if record.key is not None else None, effort=turn_effort(record) or '',
        probed=probed, prompt_cache=record.prompt_cache, family=record.family, reads_images=record.reads_images,
        round_limit=record.round_limit, run_seconds=record.run_seconds, sampling=record.sampling,
        strict_tool_rules=record.strict_tool_rules, skill_list=record.skill_list, compact_at=record.compact_at,
        cache_warmup=record.cache_warmup, check_ending=record.check_ending,
        correction_limit=record.correction_limit, x_search=record.x_search)
    if test_result is not None:
        record_test(member, revised, test_result)
    # Notify an extension when a model endpoint is revised; none in the open edition.
    from workspaces.model_class import model_calls
    extension = model_calls()
    if extension is not None:
        extension.endpoint_revised(member, record, revised)
    carry_selections(member, record, revised)
    return revised


def stale_key_endpoints(organization, named_key):
    """ADR 0199: current models bound to an earlier version of this named key."""
    current = current_version(named_key)
    return [record for record in current_model_endpoints(organization)
            if record.key is not None and record.key.named_key_id == named_key.pk
            and (current is None or record.key_id != current.pk)]


def rebind_to_current_version(member, named_key):
    """ADR 0199 bulk save after a rotation: one new revision for each current
    model bound to an earlier version of `named_key`, with its current version
    and no other change. Each model is saved on its own; returns the saved
    records and the (record, reason) pairs that were not saved."""
    _administrator(member)
    named = named_key_checked(member, getattr(named_key, 'pk', named_key))
    if current_version(named) is None:
        raise ValidationError('That key has no active version. Rotate it first.')
    saved, refused, moved = [], [], {}
    for record in stale_key_endpoints(member.organization, named):
        try:
            with transaction.atomic():
                revised = set_enabled(member, record, record.enabled)
        except ValidationError as exc:
            refused.append((record, ' '.join(exc.messages)))
        else:
            saved.append(revised)
            if selectable(revised)[0]:
                moved[f'endpoint:{record.pk}'] = f'endpoint:{revised.pk}'
    # A group with two models on this key cannot move one at a time, because each
    # save checks the whole list and the other entry is still stale.
    carry_group_policies(member, moved)
    return saved, refused


def name_only(record, *, kind, base_url, model, context_tokens, max_output_tokens, use_key, enabled, effort,
              model_key, prompt_cache=None, family=None, reads_images=None, round_limit=None, run_seconds=None,
              sampling=None, strict_tool_rules=None, skill_list=None, compact_at=None, cache_warmup=None,
              check_ending=None, correction_limit=None, x_search=None):
    """Whether a revision of `record` with these fields changes nothing but its display name.
    `model_key` and `effort` are as revise_model_endpoint resolves them."""
    return (kind == record.kind and base_url.rstrip('/') == record.base_url
            and model == record.model and str(context_tokens) == str(record.context_tokens)
            and str(max_output_tokens) == str(record.max_output_tokens)
            and use_key == (record.key_id is not None) and enabled == record.enabled and effort == record.effort
            and (prompt_cache is None or prompt_cache == record.prompt_cache)
            and (family is None or family == record.family)
            and (reads_images is None or reads_images == record.reads_images)
            and (round_limit is None or round_limit == record.round_limit)
            and (run_seconds is None or run_seconds == record.run_seconds)
            and (sampling is None or sampling == record.sampling)
            and (strict_tool_rules is None or strict_tool_rules == record.strict_tool_rules)
            and (skill_list is None or skill_list == record.skill_list)
            and (compact_at is None or compact_at == record.compact_at)
            and (cache_warmup is None or cache_warmup == record.cache_warmup)
            and (check_ending is None or check_ending == record.check_ending)
            and (x_search is None or x_search == record.x_search)
            and (correction_limit is None or correction_limit == record.correction_limit)
            and str(model_key or '') == str(record.key.named_key_id if record.key is not None else ''))


def needs_test(previous, *, kind, base_url, model, context_tokens, max_output_tokens, use_key, enabled,
               model_key, effort, prompt_cache=None, family=None, reads_images=None, round_limit=None,
               run_seconds=None, sampling=None, strict_tool_rules=None, skill_list=None, compact_at=None,
               cache_warmup=None, check_ending=None, correction_limit=None, x_search=None):
    """Whether a save of these fields must pass a Test first: every enabled save but a
    display-name change, resolving the kept key and effort as revise_model_endpoint does."""
    if not enabled:
        return False
    if previous is None:
        return True
    if (model_key is None and previous.key is not None and use_key is True
            and endpoint_key_provider(kind, _registered_base_url(kind, base_url)) == previous.key.provider):
        model_key = previous.key.named_key_id
    return not name_only(previous, kind=kind, base_url=base_url, model=model, context_tokens=context_tokens,
                         max_output_tokens=max_output_tokens, use_key=use_key, enabled=enabled,
                         effort=previous.effort if effort is None else effort, model_key=model_key,
                         # ADR 0289: caching, Behaves like, image input and turn limits change no connection.
                         prompt_cache=None, family=None, reads_images=None, round_limit=None, run_seconds=None,
                         sampling=None, strict_tool_rules=None, skill_list=None, compact_at=None, cache_warmup=None,
                         check_ending=None, correction_limit=None,
                         x_search=previous.x_search if x_search is None else x_search)


def carried_reachable_test(record):
    """The reachable test payload to carry onto a new revision that keeps the same
    connection without re-probing, or None when no qualifying test exists."""
    if record is None or not record.enabled:
        return None
    tests = record.tests.filter(outcome=ModelEndpointTest.Outcome.REACHABLE)
    if record.kind == ModelEndpoint.Kind.OLLAMA:
        test = tests.exclude(model_digest='').order_by('tested_at', 'pk').first()
    else:
        test = tests.order_by('-tested_at', '-pk').first()
    if test is None:
        return None
    return {
        'outcome': test.outcome, 'server_version': test.server_version,
        'model_digest': test.model_digest, 'model_path': test.model_path,
        'thinking': test.thinking, 'efforts': test.efforts,
    }


@transaction.atomic
def revise_model_endpoint(member, record, *, kind, base_url, model, context_tokens,
                          max_output_tokens, use_key=False, enabled=True, display_name=None, model_key=None,
                          effort=None, probed=False, prompt_cache=None, family=None, reads_images=None,
                          round_limit=None, run_seconds=None, sampling=None, strict_tool_rules=None,
                          skill_list=None, compact_at=None, cache_warmup=None,
                          check_ending=None, correction_limit=None, x_search=None, test_result=None):
    """Replace a current tenant endpoint with a new immutable revision."""
    _administrator(member)
    Organization.objects.select_for_update().get(pk=member.organization_id)
    if record.organization_id != member.organization_id or record.removed or not is_current(record):
        raise ValidationError('That model was changed since this page loaded. Reload and try again.')
    if display_name is not None:
        try:
            display_name = normalized_label(display_name)
        except EndpointInvalid as exc:
            raise ValidationError(str(exc)) from None
    # ADR 0199: a connection change keeps the bound named key unless the form
    # chooses another one of the same type.
    same_key = record.key is not None and use_key is True and endpoint_key_provider(
        kind, _registered_base_url(kind, base_url)) == record.key.provider
    if model_key is None and same_key:
        model_key = record.key.named_key_id
    # A form without the field keeps the saved effort.
    effort = record.effort if effort is None else effort
    # ADR 0289: likewise a form without the caching field keeps the saved setting.
    prompt_cache = record.prompt_cache if prompt_cache is None else prompt_cache
    family = record.family if family is None else family
    reads_images = record.reads_images if reads_images is None else reads_images
    round_limit = record.round_limit if round_limit is None else round_limit
    run_seconds = record.run_seconds if run_seconds is None else run_seconds
    sampling = record.sampling if sampling is None else sampling
    strict_tool_rules = record.strict_tool_rules if strict_tool_rules is None else strict_tool_rules
    skill_list = record.skill_list if skill_list is None else skill_list
    compact_at = record.compact_at if compact_at is None else compact_at
    cache_warmup = record.cache_warmup if cache_warmup is None else cache_warmup
    check_ending = record.check_ending if check_ending is None else check_ending
    x_search = record.x_search if x_search is None else x_search
    correction_limit = record.correction_limit if correction_limit is None else correction_limit
    # A display name is presentation metadata. A name-only save must not
    # invalidate model tests, review settings or a bot's selected revision.
    if display_name is not None and display_name != record.name and name_only(
            record, kind=kind, base_url=base_url, model=model, context_tokens=context_tokens,
            max_output_tokens=max_output_tokens, use_key=use_key, enabled=enabled, effort=effort, model_key=model_key,
            prompt_cache=prompt_cache, family=family, reads_images=reads_images, round_limit=round_limit,
            run_seconds=run_seconds, sampling=sampling, strict_tool_rules=strict_tool_rules, skill_list=skill_list,
            compact_at=compact_at, cache_warmup=cache_warmup, check_ending=check_ending,
            x_search=x_search, correction_limit=correction_limit):
        name = display_name
        _check_display_name(member.organization, name, record.label)
        record.display_name = name
        record._display_name_actor_id = member.pk
        try:
            record.save(update_fields=["display_name"])
        finally:
            del record._display_name_actor_id
        return record
    revised = register_model_endpoint(
        member, label=record.label, kind=kind, base_url=base_url, model=model,
        context_tokens=context_tokens, max_output_tokens=max_output_tokens,
        use_key=use_key, enabled=enabled, model_key=model_key, effort=effort, prompt_cache=prompt_cache, family=family,
        reads_images=reads_images, round_limit=round_limit, run_seconds=run_seconds, sampling=sampling,
        strict_tool_rules=strict_tool_rules, skill_list=skill_list, compact_at=compact_at, cache_warmup=cache_warmup,
        check_ending=check_ending, correction_limit=correction_limit, x_search=x_search,
        display_name=record.display_name if display_name is None else display_name, probed=probed)
    if test_result is not None:
        record_test(member, revised, test_result)
    # Notify an extension when a model endpoint is revised; none in the open edition.
    from workspaces.model_class import model_calls
    extension = model_calls()
    if extension is not None:
        extension.endpoint_revised(member, record, revised)
    carry_selections(member, record, revised)
    return revised


@transaction.atomic
def remove_model_endpoint(member, record):
    """Keep history and references; hide a disabled newest revision."""
    _administrator(member)
    organization = Organization.objects.select_for_update().get(pk=member.organization_id)
    if record.organization_id != member.organization_id or record.removed or not is_current(record):
        raise ValidationError('That model was changed since this page loaded. Reload and try again.')
    latest = organization.model_endpoints.order_by('-revision').first()
    return ModelEndpoint.objects.create(
        organization=organization, revision=latest.revision + 1, label=record.label,
        display_name=record.display_name, kind=record.kind, base_url=record.base_url,
        model=record.model, context_tokens=record.context_tokens,
        max_output_tokens=record.max_output_tokens, key=record.key, effort=record.effort,
        prompt_cache=record.prompt_cache, family=record.family, reads_images=record.reads_images,
        round_limit=record.round_limit, run_seconds=record.run_seconds, sampling=record.sampling,
        strict_tool_rules=record.strict_tool_rules, skill_list=record.skill_list, compact_at=record.compact_at,
        cache_warmup=record.cache_warmup, check_ending=record.check_ending, x_search=record.x_search,
        correction_limit=record.correction_limit, enabled=False, removed=True,
        created_by=member)


def carry_selections(member, previous, revised):
    """Move the company model selection, group model policies and bot model
    picks that named `previous` to `revised`, when `revised` may be selected.

    Product owner, 2026-10-02: saving a new revision must not need a second
    selection. A replaced revision is unavailable to every turn, so leaving
    the selection behind made turns fail until someone chose again. Both
    records are written by a security administrator, the role that revises.
    The review model is not carried: its endpoint must pass a Test first.
    A bot's own pick moves too, or the bot fell back to the
    company default without notice. A pick stays a preference, never a grant:
    resolution still checks it against the owner's groups.
    Returns the kinds of record moved."""
    if not selectable(revised)[0]:
        return []
    from .model_selection import current_model_selection, select_model
    from .models import BotModelChoice, ModelSelection
    moved = []
    current = current_model_selection(member.organization)
    if (current is not None and current.transport == ModelSelection.Transport.ENDPOINT
            and current.endpoint_id == previous.pk):
        select_model(member, transport=ModelSelection.Transport.ENDPOINT, endpoint=revised.pk)
        moved.append('company')
    old, new = f'endpoint:{previous.pk}', f'endpoint:{revised.pk}'
    moved.extend(carry_group_policies(member, {old: new}))
    for pick in BotModelChoice.objects.filter(Q(model_key=old) | Q(job_model_key=old),
                                              organization_id=member.organization_id).order_by('pk'):
        for field in ('model_key', 'job_model_key'):
            if getattr(pick, field) == old:
                setattr(pick, field, new)
        pick.revision, pick._carried_by = pick.revision + 1, member.pk
        pick.save()
        moved.append('bot')
    return moved


def _group_key_successors(organization):
    """For a group model list, the key each listed key becomes, or None for a key no turn can
    use again. A label's newest revision that is not removed stays as it is, also when it is only
    unavailable for now (its key version awaits a rebind). An older revision becomes its label's
    newest when that one can be chosen, as an edit carries it; otherwise it, a removed model and an
    unknown key become None."""
    rows, newest = {}, {}
    for endpoint in ModelEndpoint.objects.filter(organization=organization).order_by('label', '-revision'):
        rows[f'endpoint:{endpoint.pk}'] = endpoint
        newest.setdefault(endpoint.label, endpoint)

    def successor(key):
        endpoint = rows.get(key)
        if endpoint is None:
            return None
        head = newest[endpoint.label]
        if head.removed:
            return None
        if head.pk == endpoint.pk or selectable(head)[0]:
            return f'endpoint:{head.pk}'
        return None
    return successor


def carry_group_policies(member, moved):
    """Replace each key of `moved` in every active group's model policy, in one save per group.

    The save checks the whole list, so one key of a replaced or removed model refused the save
    and the edited model left the group's choices. Each listed key becomes its successor
    (`_group_key_successors`) in the same save: a key no turn can use again is dropped, because it
    grants nothing, and no model is added that the group did not list. A group default that is
    dropped is cleared, so the group inherits the company default."""
    from .group_model_policy import current_group_model_policy, save_group_model_policy
    from .models import Team
    carried = []
    successor = None
    for team in Team.objects.filter(organization_id=member.organization_id, active=True).order_by('pk'):
        policy = current_group_model_policy(team)
        if policy is None or not (set(moved) & {*(policy.allowed_models or []), policy.default_model}):
            continue
        if successor is None:
            successor = _group_key_successors(member.organization)
        allowed = (None if policy.allowed_models is None
                   else [key for key in dict.fromkeys(successor(moved.get(key, key)) for key in policy.allowed_models)
                         if key is not None])
        default = successor(moved.get(policy.default_model, policy.default_model)) if policy.default_model else ''
        if default is None or (allowed is not None and default not in allowed):
            default = ''
        try:
            save_group_model_policy(member, team, allowed_models=allowed, default_model=default,
                                    expected_revision=policy.revision)
        except ValidationError as exc:
            # Another listed model is unavailable for now (a later carry moves it) or the
            # group changed at the same time; the group keeps its current revision.
            logger.warning('Group %s kept its model policy revision %s after a model edit: %s',
                           team.pk, policy.revision, ' '.join(exc.messages))
            continue
        carried.append('group')
    return carried


def probe_target(record):
    """What the registry probes: the endpoint's fields and, for an Anthropic
    endpoint, the key reference the registry resolves inside its own process
    (the page never sees the key; only the handle travels)."""
    target = {'kind': record.kind, 'base_url': record.base_url, 'model': record.model,
              'digest': recorded_digest(record) or None, 'build': None}
    key = key_reference(record) if record.kind in KINDS_WITH_KEY else None
    if key is not None:
        target['key'] = key
    return target


def registry_probe(member, target):
    """One registry Test of `target` for the member's company: the checked
    result, or ProviderDenied/OSError when the registry did not answer."""
    if not settings.MODEL_SELECTION_REGISTRY_SOCKET:
        raise ProviderDenied('The model registry is not configured.')
    peer_uid = settings.MODEL_SELECTION_REGISTRY_UID
    if peer_uid is None:
        peer_uid = os.getuid()
    elif type(peer_uid) is not int or not 0 < peer_uid < 2**32-1:
        raise ProviderDenied('The model registry peer identity is unavailable.')
    request = {'action': 'test', 'tenant': str(member.organization_id), 'endpoint': target}
    return result_checked(rpc(settings.MODEL_SELECTION_REGISTRY_SOCKET, request,
                              expected_uid=peer_uid, wait=TEST_WAIT))


DISCOVER_MESSAGES = {
    'unsupported': 'This server does not list models. Choose a preset or enter a Model ID.',
    'key-refused': 'The server refused the selected company key. Choose a valid key or enter a Model ID.',
    'tls-refused': 'TLS certificate verification failed for that address.',
    'unreachable': 'The server did not answer at that address.',
}


def discover_provider_models(member, *, kind, base_url, model_key_id=''):
    """List models from a candidate provider through the model-selection registry.

    Checks company model-origin policy and tenant key ownership before any RPC;
    the web process never reads a key secret."""
    if not member.has_capability(C.MODELS):
        raise ValidationError('You do not have permission to manage models.')
    try:
        checked = checked_kind(kind)
        url = ANTHROPIC_API_BASE if checked == ModelEndpoint.Kind.ANTHROPIC else normalized_base_url(
            base_url, allow_path=checked == ModelEndpoint.Kind.OPENAI)
        if checked == ModelEndpoint.Kind.BEDROCK:
            bedrock_base_url_checked(url)
    except EndpointInvalid as exc:
        raise ValidationError(str(exc)) from None
    from .model_access import origin_allowed
    if not origin_allowed(member.organization, url):
        raise ValidationError('This company does not allow models at that address.')
    target = {'kind': checked, 'base_url': url}
    key_id = (model_key_id or '').strip()
    if key_id == 'new':
        key_id = ''
    provider = endpoint_key_provider(checked, url)
    use_key = bool(key_id) or checked in (ModelEndpoint.Kind.ANTHROPIC, ModelEndpoint.Kind.BEDROCK) or provider == 'openai-api'
    version = _binding_key(member, checked, url, use_key, key_id or None)
    if version is not None:
        target['key'] = {'handle': str(version.handle), 'provider_workspace': version.provider_workspace,
                         'key_id': version.key_id, 'key_version': version.key_version}
    if not settings.MODEL_SELECTION_REGISTRY_SOCKET:
        raise ValidationError('Model discovery is not available in this deployment.')
    peer_uid = settings.MODEL_SELECTION_REGISTRY_UID
    if peer_uid is None:
        peer_uid = os.getuid()
    elif type(peer_uid) is not int or not 0 < peer_uid < 2**32 - 1:
        raise ValidationError('Model discovery is not available in this deployment.')
    request = {'action': 'list_models', 'tenant': str(member.organization_id), 'endpoint': target}
    try:
        result = discover_result_checked(rpc(settings.MODEL_SELECTION_REGISTRY_SOCKET, request,
                                             expected_uid=peer_uid, response_limit=RPC_HISTORY_RESPONSE_LIMIT,
                                             wait=TEST_WAIT))
    except (ProviderDenied, OSError):
        raise ValidationError('The model server could not be queried right now.') from None
    return {**result, 'message': DISCOVER_MESSAGES.get(result['outcome'], '')}


def rotation_targets(organization, named_key):
    """The enabled current models of `named_key` that a rotation must keep
    working, one for each distinct server and model. A model that company
    security restrictions block serves nothing and is not probed."""
    from .model_access import allowed, current
    policy = current(organization)
    seen, records = set(), []
    for record in current_model_endpoints(organization):
        if (not record.enabled or record.key is None or record.key.named_key_id != named_key.pk
                or not allowed(organization.pk, f'endpoint:{record.pk}', policy=policy, endpoint=record)):
            continue
        target = (record.kind, record.base_url, record.model)
        if target not in seen:
            seen.add(target)
            records.append(record)
    return records


def rotation_target(record, key):
    """`record`'s probe target with the new version `key` in place of its own."""
    return {**probe_target(record), 'key': {'handle': str(key.handle), 'provider_workspace': key.provider_workspace,
                                            'key_id': key.key_id, 'key_version': key.key_version}}


def proposed_target(member, *, previous=None, kind, base_url, model, use_key=False, model_key=None):
    """What a save of these fields would connect to, as ``(target, key version id)``.
    It resolves the key as the save does and writes nothing. A provider origin that company
    security does not permit refuses here, before any request carries a key to it."""
    _administrator(member)
    try:
        kind = checked_kind(kind)
        base_url = normalized_base_url(_registered_base_url(kind, base_url), allow_path=kind == 'openai')
        if kind == ModelEndpoint.Kind.BEDROCK:
            bedrock_base_url_checked(base_url)
        model = normalized_model(kind, model)
    except EndpointInvalid as exc:
        raise ValidationError(str(exc)) from None
    from .model_access import origin_allowed
    if not origin_allowed(member.organization, base_url):
        raise ValidationError('Company security restrictions do not permit this provider origin.')
    # ADR 0199: an edit keeps the bound named key unless the form chooses another of the same type.
    if (previous is not None and model_key is None and previous.key is not None and use_key is True
            and endpoint_key_provider(kind, base_url) == previous.key.provider):
        model_key = previous.key.named_key_id
    key = _binding_key(member, kind, base_url, use_key, model_key)
    # An unchanged connection keeps its accepted Ollama digest; a changed one accepts the server's model.
    same = previous is not None and (previous.kind, previous.base_url, previous.model) == (kind, base_url, model)
    target = {'kind': kind, 'base_url': base_url, 'model': model,
              'digest': (recorded_digest(previous) or None) if same else None, 'build': None}
    if key is not None:
        target['key'] = {'handle': str(key.handle), 'provider_workspace': key.provider_workspace,
                         'key_id': key.key_id, 'key_version': key.key_version}
    return target, None if key is None else key.pk


def validated_probe(member, target, *, replacing):
    """One registry Test of a proposed save, outside any SQL lock. Anything but
    reachable refuses the save; there is no fallback, and only a key that the runtime
    cannot load yet is retried. The Test authenticates and discovers the model; it sends
    no prompt and does not qualify a generation turn."""
    kept = ' The previous settings are still in use.' if replacing else ''
    if not settings.MODEL_SELECTION_REGISTRY_SOCKET:
        raise ValidationError(f"The model can't be tested right now, so it was not saved.{kept} Try again later.")
    try:
        result = ready_probe(member, target)
    except (ProviderDenied, OSError):
        raise ValidationError(f"The test didn't finish, so the model was not saved.{kept} "
                              'Try again in a minute.') from None
    if result['outcome'] != 'reachable':
        text = ('The key could not be loaded for this test. Try again in a minute.'
                if result.get('credential_unavailable') else OUTCOME_TEXT.get(result['outcome'], result['outcome']))
        raise ValidationError(f'The model was not saved. {text}{kept}')
    return result


def record_test(member, record, result, generation=None):
    """Record one registry Test result against `record`."""
    return ModelEndpointTest.objects.create(
        organization_id=member.organization_id, endpoint=record, pin='',
        outcome=result['outcome'], server_version=result['server_version'],
        model_digest=result['model_digest'], model_path=result['model_path'], thinking=result.get('thinking', ''),
        efforts=result.get('efforts', ''),
        generation=generation or ({'model_unverified': True} if result.get('model_unverified') else {}), tested_by=member)


def test_model_endpoint(member, *, record, generate=False):
    """Ask the runtime's registry to run the preflight against the endpoint
    as registered, and record the fixed outcome. ADR 0200: there are no
    platform pins to test."""
    _administrator(member)
    if not isinstance(record, ModelEndpoint):
        raise ValidationError('Choose one model to test.')
    if record.organization_id != member.organization_id:
        raise ValidationError('That model was changed since this page loaded. Reload and try again.')
    from .model_access import allowed
    if not allowed(member.organization, f'endpoint:{record.pk}'):
        raise ValidationError('Company security restrictions do not permit testing this model.')
    if not settings.MODEL_SELECTION_REGISTRY_SOCKET:
        raise ValidationError("Testing models isn't available right now. Try again later, or ask whoever runs Dezk for your company.")
    try:
        result = registry_probe(member, probe_target(record))
    except (ProviderDenied, OSError) as exc:
        if not generate:
            raise ValidationError("The test didn't finish, so nothing was recorded. Try again in a minute.") from exc
        result = {'outcome': 'unsupported', 'server_version': '', 'model_digest': '', 'model_path': ''}
    generation = ({'status': 'not-run', 'connection_error': 'The key could not be loaded for this test. Try again in a minute.'}
                  if result.get('credential_unavailable') else {})
    if generate:
        if result['outcome'] != 'reachable':
            generation = {'status': 'not-run', 'message': 'The prompt was not sent because connectivity did not pass.'}
            if result.get('credential_unavailable'):
                generation['connection_error'] = 'The key could not be loaded for this test. Try again in a minute.'
    # Keep discovery capabilities before building the generation profile. A
    # model can require thinking or expose effort levels in this very check.
    test = record_test(member, record, result, generation)
    if generate and result['outcome'] == 'reachable':
        from .model_endpoint_prompt import run_prompt_test
        try:
            generation = run_prompt_test(member, record)
        except ValidationError as exc:
            generation = {'status': 'failed', 'message': '; '.join(exc.messages)}
        # Only a passing prompt verifies a model that the connection test could not.
        if result.get('model_unverified') and generation.get('status') != 'passed':
            generation = {**generation, 'model_unverified': True}
        test.generation = generation
        test.save(update_fields=('generation',))
    return test


def describe_test(test):
    """One line for the page: the fixed outcome text and the fixed fields."""
    if test is None:
        return 'Never tested.'
    text = (test.generation.get('connection_error')
            or (UNVERIFIED_TEXT if test.outcome == 'reachable' and test.generation.get('model_unverified') else None)
            or OUTCOME_TEXT.get(test.outcome, test.get_outcome_display()))
    detail = []
    if test.server_version:
        detail.append('server ' + test.server_version)
    if test.model_digest:
        detail.append('digest ' + test.model_digest[:12])
    if test.model_path:
        detail.append('model ' + test.model_path)
    return text + (' (' + ', '.join(detail) + ')' if detail else '')
