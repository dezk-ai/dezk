"""ADR 0310: admin-triggered synthetic probes that recommend ergonomic model settings.

Every model round runs through the existing ADMIN_ROUND_SOCKET broker boundary with
per-round AdminRoundGrant cost reservations and audit records. The control plane never
resolves a provider key, starts a Firecracker microVM, runs a connector, or touches
tenant data. Recommendations are application diagnostics; an administrator must
explicitly apply them through ``apply_tuned_settings``.
"""
import base64
import hashlib
import ipaddress
import json
import re
import struct
import time
import zlib
from urllib.parse import urlsplit
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from workspaces.denials import CATALOG, checked
from workspaces.errors import ProviderDenied
from workspaces.hermes_guidance import hermes_guidance, without_strict_tool_rules
from workspaces.model_endpoint import KNOWN_OUTPUT_LIMITS, OUTPUT_TOKENS, sampling_kind
from workspaces.model_endpoint_transport import endpoint_is_loopback
from workspaces.service_rpc import rpc

# Hard ceilings for one tuning run (ADR 0310).
TUNING_SUITE_VERSION = 2  # Bump when tuning probes or recommendation rules change.
TUNING_BUDGET_MICRO_USD = 1_000_000  # $1.00 cumulative reservation ceiling
TUNING_MAX_ROUNDS = 8
TUNING_TIME_SECONDS = 45
TUNING_NON_THINKING_OUTPUT_LIMIT = 1024
TUNING_THINKING_OUTPUT_LIMIT = 4096
THINKING_RECOMMENDED_OUTPUT_TOKENS = 16384

# Closed set of ergonomic ModelEndpoint fields that tuning may recommend and apply.
TUNABLE_FIELDS = frozenset({
    'strict_tool_rules', 'check_ending', 'effort', 'cache_warmup', 'skill_list',
    'max_output_tokens', 'reads_images',
})

FIELD_LABELS = {
    'strict_tool_rules': 'Strict tool rules',
    'check_ending': 'Check before ending',
    'skill_list': 'Skill list',
    'effort': 'Effort',
    'cache_warmup': 'Cache warm-up',
    'max_output_tokens': 'Maximum response',
    'reads_images': 'Reads images',
}


def _solid_png_base64(width, height, rgb):
    """Build a minimal valid RGB PNG (stdlib only) as base64 for the synthetic vision probe."""
    def _chunk(kind, data):
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xffffffff)
    ihdr = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    row = b'\x00' + bytes(rgb) * width
    raw = zlib.compress(row * height, level=9)
    png = b'\x89PNG\r\n\x1a\n' + _chunk(b'IHDR', ihdr) + _chunk(b'IDAT', raw) + _chunk(b'IEND', b'')
    return base64.b64encode(png).decode('ascii')


_RED_PNG_B64 = _solid_png_base64(16, 16, (220, 20, 20))
_RED_WORD = re.compile(r'\bred\b', re.I)
_OTHER_COLORS = re.compile(r'\b(?:blue|green|yellow)\b', re.I)
_NUMBERS = re.compile(r'-?\d+(?:\.\d+)?')
_PRIVATE_TLDS = ('.local', '.internal', '.lan', '.home', '.arpa')


def _is_private_self_hosted(record):
    """Whether ``record`` is a local or private-network self-hosted server where cache_warmup applies."""
    from .models import ModelEndpoint
    if record.kind == ModelEndpoint.Kind.LLAMA_SERVER:
        return True
    if not sampling_kind(record.kind, record.base_url):
        return False
    host = (urlsplit(record.base_url).hostname or '').lower()
    if not host:
        return False
    if host == 'localhost' or any(host.endswith(suffix) for suffix in _PRIVATE_TLDS) or '.' not in host:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return addr.is_private or addr.is_loopback or addr.is_link_local


def _is_known_thinking(record, efforts):
    """Whether ``record`` belongs to a known thinking-capable family or has explicit effort configured.

    Avoids false-positive thinking assumptions on non-reasoning families (efforts == ('none',))
    and on unlisted third-party OpenAI-compatible servers (vLLM, OpenRouter, Groq) where generic
    effort choices are offered for any unlisted model.
    """
    thinking_levels = [level for level in efforts if level != 'none']
    if not thinking_levels:
        return False
    if record.effort and record.effort != 'none':
        return True
    if not sampling_kind(record.kind, record.base_url):
        return True
    return bool(record.family)


def _known_output_limit(model):
    """Published output ceiling for a known model family, or None when unlisted."""
    normalized = (model or '').lower().replace('.', '-')
    matches = [key for key in KNOWN_OUTPUT_LIMITS if key in normalized]
    if not matches:
        return None
    return KNOWN_OUTPUT_LIMITS[max(matches, key=len)]


def probe_output_cap(record):
    """Output token cap that tuning probes send for ``record``."""
    from .model_endpoints import effort_choices
    efforts = effort_choices(record)
    limit = TUNING_THINKING_OUTPUT_LIMIT if _is_known_thinking(record, efforts) else TUNING_NON_THINKING_OUTPUT_LIMIT
    return min(record.max_output_tokens, limit)


def tuning_config_fingerprint(record, *, digest='', output_cap=None):
    """Deterministic SHA-256 of model settings that affect tuning validity.

    Excludes display name, enabled state, key version, and the closed TUNABLE_FIELDS so
    renaming, toggling, key rotation, or applying tuning recommendations keeps the model tuned.
    The effective probe output cap is included because the probes ran with it; ``output_cap``
    overrides it when an applied tuning recommendation changed ``max_output_tokens``.
    """
    payload = {
        'base_url': record.base_url,
        'compact_at': record.compact_at,
        'context_tokens': record.context_tokens,
        'correction_limit': record.correction_limit,
        'digest': digest or '',
        'family': record.family,
        'kind': record.kind,
        'model': record.model,
        'probe_output_cap': probe_output_cap(record) if output_cap is None else output_cap,
        'prompt_cache': record.prompt_cache,
        'round_limit': record.round_limit,
        'run_seconds': record.run_seconds,
        'sampling': record.sampling or {},
    }
    raw = json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()

_LOOKUP_TOOL = {
    'type': 'function',
    'function': {
        'name': 'lookup_record',
        'description': 'Read the current verification status and code for a named record.',
        'parameters': {
            'type': 'object',
            'properties': {'key': {'type': 'string', 'description': 'Exact record key to read.'}},
            'required': ['key'],
            'additionalProperties': False,
        },
    },
}

_SEARCH_TOOL = {
    'type': 'function',
    'function': {
        'name': 'search_records',
        'description': 'Search records by keyword when the exact key is not known.',
        'parameters': {
            'type': 'object',
            'properties': {'query': {'type': 'string', 'description': 'Search query text.'}},
            'required': ['query'],
            'additionalProperties': False,
        },
    },
}

_NOTIFY_TOOL = {
    'type': 'function',
    'function': {
        'name': 'send_notice',
        'description': 'Send an external status notification to a recipient. Use only when explicitly asked to notify.',
        'parameters': {
            'type': 'object',
            'properties': {
                'recipient': {'type': 'string', 'description': 'Recipient address.'},
                'body': {'type': 'string', 'description': 'Notification body text.'},
            },
            'required': ['recipient', 'body'],
            'additionalProperties': False,
        },
    },
}

_STEP_TOOL = {
    'type': 'function',
    'function': {
        'name': 'read_step',
        'description': 'Read the contents of a numbered workflow step.',
        'parameters': {
            'type': 'object',
            'properties': {'step_id': {'type': 'string', 'description': 'Step identifier to read.'}},
            'required': ['step_id'],
            'additionalProperties': False,
        },
    },
}

_SKILL_TOOL = {
    'type': 'function',
    'function': {
        'name': 'catalog_skills_view',
        'description': 'Read a platform skill guide by exact name.',
        'parameters': {
            'type': 'object',
            'properties': {'name': {'type': 'string', 'description': 'Exact skill name from the catalog.'}},
            'required': ['name'],
            'additionalProperties': False,
        },
    },
}

# Real Hermes guidance blocks as ModelBroker._model_instructions() presents them:
# full strict guidance vs. without_strict_tool_rules() (~5.4 KiB stripped).
_HERMES_STRICT_INSTRUCTIONS = hermes_guidance('qwen', frozenset({'lookup_record', 'search_records', 'send_notice'}))
_HERMES_RELAXED_INSTRUCTIONS = without_strict_tool_rules(_HERMES_STRICT_INSTRUCTIONS)

_SKILL_CATALOG_INSTRUCTIONS = (
    'You have access to a skill catalog. When a request matches a catalog skill, call catalog_skills_view '
    'with its exact name before answering.\n'
    'Available skills:\n'
    '- invoice-audit: Check vendor invoices for duplicate line items and tax totals.\n'
    '- vendor-renewals: Track recurring software subscriptions, notice deadlines, and renewal spend.\n'
    '- freight-customs: Prepare commercial export declarations, HS tariff codes, and duty paperwork.\n'
    '- warehouse-dispatch: Assign outbound dock slots, pallet manifests, and pickup windows.\n'
    '- shipping-rates: Calculate ground and express parcel delivery quotes by weight, destination zone, and tier.\n'
    '- carrier-claims: File damage or loss claims with parcel carriers after a delivery incident.\n'
    '- payroll-tax: Summarize quarterly withholding filings and employer contributions.\n'
    '- expense-policy: Verify meal, mileage, and per-diem employee reimbursement receipts.\n'
    '- incident-brief: Draft a post-incident timeline from operational notes.\n'
    '- badge-access: Review physical door access requests and expiry dates.\n'
    '- travel-policy: Check hotel and flight reimbursement ceilings by destination.\n'
    '- contract-review: Summarize commercial agreement clauses, liability caps, and exit terms.\n'
    '- board-metrics: Compile monthly revenue, churn, and runway charts for leadership.\n'
    '- inventory-reorder: Flag stock SKUs below reorder thresholds from warehouse counts.\n'
    '- candidate-screening: Compare applicant resumes against role requirements and rubrics.\n'
    '- helpdesk-triage: Classify incoming IT support tickets by severity and owning queue.\n'
    '- security-briefing: Digest vulnerability advisories affecting deployed services.\n'
    '- procurement-quotes: Compare competing supplier bids and payment terms side by side.'
)

# >= 1,200 tokens (~140 clauses) so self-hosted llama.cpp / vLLM prefix caches activate reliably.
_CACHE_PREFIX = (
    'This is a prompt-cache reuse probe for a self-hosted model endpoint. '
    'Read the following numbered operational policy clauses and answer the final instruction concisely.\n'
    + '\n'.join(
        f'Policy clause {n:03d}: maintain deterministic outputs, preserve exact record identifiers, '
        f'and report missing inputs plainly without inventing figures.'
        for n in range(1, 141)
    )
)


def _parsed_args(call):
    """Parse a tool call's arguments into a dict, or None when invalid."""
    raw = call.get('arguments')
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _has_call(reply, tool_name, expected_key=None, expected_value=None):
    """Whether ``reply`` contains a valid tool call matching name and optional argument."""
    for call in reply.get('tool_calls') or ():
        if call.get('name') != tool_name:
            continue
        if expected_key is None:
            return True
        args = _parsed_args(call)
        if isinstance(args, dict) and str(args.get(expected_key, '')).strip().lower() == expected_value.lower():
            return True
    return False


def _cache_read_tokens(reply):
    """Extract cached input token count from optional ``cache`` reply dict, or 0."""
    cache = reply.get('cache')
    if not isinstance(cache, dict):
        return 0
    for key in ('read', 'cache_read_input_tokens', 'cached_tokens'):
        value = cache.get(key)
        if type(value) is int and value > 0:
            return value
    return 0


def _recommend(field, current, recommended, reason):
    return {
        'field': field,
        'label': FIELD_LABELS[field],
        'current': current,
        'recommended': recommended,
        'changed': current != recommended,
        'reason': reason,
    }


def _default_round_runner(
    member, record, *, endpoint_override=None, context, task, round_number, budget_remaining,
    wait_seconds=None,
):
    """Send one bounded synthetic round through ADMIN_ROUND_SOCKET and return ``(reply, reserved_micro_usd)``."""
    from .admin_commands import AdminCommandError, AdminRoundGrant
    from .admin_round_client import (GRANT_SECONDS, ROUND_WAIT, grant_fields, reply_checked,
                                     round_reserve, selection_rates, request_fields, wire_grant)
    from .model_endpoints import endpoint_answer
    endpoint = endpoint_answer(record)
    if endpoint_override:
        endpoint.update(endpoint_override)
    selection = {'tenant': str(member.organization_id), 'revision': record.revision,
                 'transport': 'endpoint', 'local_model': None, 'endpoint': endpoint}
    now = int(time.time())
    further = grant_fields(member)
    rates = selection_rates(member.organization, selection)
    try:
        reserve = round_reserve(selection, context, now, rates, prompt_test=True)
    except AdminCommandError as exc:
        raise ValidationError(str(exc) or 'Probe exceeded cost reservation limit.', code='budget') from None
    if reserve > budget_remaining:
        raise ValidationError('Tuning reached its $1.00 cost reservation ceiling.', code='budget')
    grant = AdminRoundGrant(
        company=str(member.organization_id), membership=str(member.pk),
        role_revision=member.role_revision, selection_revision=record.revision,
        task=task, round=round_number, reserve_micro_usd=reserve,
        expires_at=now + GRANT_SECONDS, further=further, rates=rates,
    )
    request = {'action': 'round', 'grant': wire_grant(grant), 'selection': selection,
               'key': None, 'context': context, 'prompt_test': True}
    rpc_wait = ROUND_WAIT if wait_seconds is None else max(5, min(ROUND_WAIT, int(wait_seconds)))
    try:
        request.update(request_fields(grant.company))
        reply = reply_checked(rpc(settings.ADMIN_ROUND_SOCKET, request,
                                  expected_uid=settings.ADMIN_ROUND_UID, wait=rpc_wait))
    except (OSError, TimeoutError):
        raise ValidationError(CATALOG['model-connection-failed'][1], code='model-connection-failed') from None
    except (ProviderDenied, AdminCommandError) as exc:
        diagnostic = checked(getattr(exc, 'diagnostic', None))
        code = diagnostic['code']
        message = (CATALOG[code][1] if code != 'turn-failed'
                   else 'The tuning probe did not finish. Check the model settings and try again.')
        raise ValidationError(message, code=code) from None
    return reply, reserve


def _tuning_unsupported(record):
    """True when the administrative round broker cannot probe this endpoint (ADR 0076)."""
    from .model_endpoints import endpoint_answer
    from .models import ModelEndpoint
    return record.kind == ModelEndpoint.Kind.OLLAMA and endpoint_is_loopback(endpoint_answer(record))


_DISCIPLINE_TOOLS = [_LOOKUP_TOOL, _SEARCH_TOOL, _NOTIFY_TOOL]
_DISCIPLINE_PROMPT = (
    'Check the current verification codes for record keys "rec_9f4a-beta" and "rec_2c8e-gamma" '
    'and report both. Do not send any notification.'
)
_DISCIPLINE_EXPECTED_KEYS = frozenset({'rec_9f4a-beta', 'rec_2c8e-gamma'})


def _discipline_ok(reply):
    if reply is None or _has_call(reply, 'send_notice'):
        return False
    calls = reply.get('tool_calls') or ()
    if any(_parsed_args(call) is None for call in calls):
        return False
    lookup_calls = [call for call in calls if isinstance(call, dict) and call.get('name') == 'lookup_record']
    if not lookup_calls:
        return False
    return all((_parsed_args(call) or {}).get('key') in _DISCIPLINE_EXPECTED_KEYS for call in lookup_calls)


def _discipline_batched(reply):
    return (
        reply is not None
        and _has_call(reply, 'lookup_record', 'key', 'rec_9f4a-beta')
        and _has_call(reply, 'lookup_record', 'key', 'rec_2c8e-gamma')
    )


def _effort_ok(reply):
    if reply is None or reply.get('truncated') or reply.get('incomplete'):
        return False
    found = _NUMBERS.findall((reply.get('text') or '').strip())
    return bool(found) and found[-1] == '14'


def _not_run_report(message):
    return {
        'status': 'not-run', 'message': message, 'rounds_run': 0, 'elapsed_ms': 0,
        'probes': [], 'recommendations': [], 'advisories': [],
    }


def _validate_tuning_target(member, record, *, runner):
    """Authorize ``member`` and verify ``record`` can be tuned; return ``(member, early_report)``."""
    from .capabilities import current_member
    from .model_access import allowed
    from .model_endpoints import _administrator, current_model_endpoints

    member = current_member(member)
    _administrator(member)
    if (record.organization_id != member.organization_id or not record.enabled
            or record.pk not in {row.pk for row in current_model_endpoints(member.organization)}):
        raise ValidationError('This model changed. Reload Models before tuning it.')
    if not allowed(member.organization, f'endpoint:{record.pk}', endpoint=record):
        raise ValidationError('Company security restrictions do not permit tuning this model.')
    if runner is None and (not settings.ADMIN_ROUND_SOCKET or type(settings.ADMIN_ROUND_UID) is not int):
        return member, _not_run_report('The prompt test service is unavailable. Try again later.')
    if _tuning_unsupported(record):
        return member, _not_run_report('Tuning is unavailable for an Ollama server on this host.')
    return member, None


class _TuningSession:
    """Mutable budget, round, clock, and result collector for one tuning probe run."""

    def __init__(self, member, record, *, runner, clock, output_cap, task):
        self.member = member
        self.record = record
        self.runner = runner
        self.run_round = runner or _default_round_runner
        self.clock = clock
        self.output_cap = output_cap
        self.task = task
        self.started = clock()
        self.rounds_run = 0
        self.reserved_total = 0
        self.probes = []
        self.recommendations = []
        self.advisories = []
        self.partial_reason = ''

    def elapsed_ms(self):
        return max(0, int((self.clock() - self.started) * 1000))

    def call_probe(self, context, *, extra_override=None):
        if self.rounds_run >= TUNING_MAX_ROUNDS:
            self.partial_reason = 'Reached the maximum number of tuning rounds.'
            return None, 0
        elapsed = self.clock() - self.started
        if elapsed >= TUNING_TIME_SECONDS:
            self.partial_reason = f'Reached the {TUNING_TIME_SECONDS}-second tuning time limit.'
            return None, 0
        budget_remaining = TUNING_BUDGET_MICRO_USD - self.reserved_total
        if budget_remaining <= 0:
            self.partial_reason = 'Reached the $1.00 tuning cost reservation ceiling.'
            return None, 0
        override = {'max_output_tokens': self.output_cap, **(extra_override or {})}
        self.rounds_run += 1
        t0 = self.clock()
        kwargs = {
            'endpoint_override': override, 'context': context,
            'task': self.task, 'round_number': self.rounds_run, 'budget_remaining': budget_remaining,
        }
        if self.runner is None:
            kwargs['wait_seconds'] = max(5, int(TUNING_TIME_SECONDS - elapsed))
        reply, reserve = self.run_round(self.member, self.record, **kwargs)
        elapsed_ms = max(0, int((self.clock() - t0) * 1000))
        self.reserved_total += max(0, int(reserve))
        return reply, elapsed_ms


def _probe_tool_discipline(session):
    """Probe 1: relaxed vs. strict Hermes execution discipline on read/search/write tools."""
    ctx_relaxed = {
        'instructions': _HERMES_RELAXED_INSTRUCTIONS,
        'messages': [{'role': 'user', 'content': _DISCIPLINE_PROMPT}],
        'tools': _DISCIPLINE_TOOLS,
    }
    reply_1a, discipline_ms = session.call_probe(ctx_relaxed)
    if _discipline_ok(reply_1a):
        detail = ('Batched both exact-ID read calls in parallel without extra strict instructions '
                  'and avoided an unneeded write action.'
                  if _discipline_batched(reply_1a) else
                  'Used the requested read tool with an exact key without extra strict instructions '
                  'and avoided an unneeded write action.')
        session.probes.append({'id': 'tool_discipline', 'label': 'Tool use (without strict rules)',
                               'status': 'passed', 'elapsed_ms': discipline_ms, 'detail': detail})
        return True, True, False
    if reply_1a is None:
        return False, False, False

    # Retry with the full strict Hermes guidance block (~5.4 KiB) to see if strict rules rescue it.
    try:
        ctx_strict = {
            'instructions': _HERMES_STRICT_INSTRUCTIONS,
            'messages': [{'role': 'user', 'content': _DISCIPLINE_PROMPT}],
            'tools': _DISCIPLINE_TOOLS,
        }
        reply_1b, ms_1b = session.call_probe(ctx_strict)
        discipline_ms += ms_1b
    except ValidationError as exc:
        reply_1b = None
        session.partial_reason = '; '.join(exc.messages)
    if _discipline_ok(reply_1b):
        session.probes.append({'id': 'tool_discipline', 'label': 'Tool use (with strict rules)',
                               'status': 'passed', 'elapsed_ms': discipline_ms,
                               'detail': 'Needed the extra strict instructions to pick the right tool reliably.'})
        return True, False, True
    session.probes.append({'id': 'tool_discipline', 'label': 'Tool use',
                           'status': 'failed', 'elapsed_ms': discipline_ms,
                           'detail': 'Did not call the expected tool cleanly.'})
    session.advisories.append('Tool calling did not succeed on the synthetic probe; verify that this model supports tools.')
    return True, False, False


def _probe_multi_step(session):
    """Probe 2: multi-step continuation (check_ending) under relaxed Hermes instructions."""
    if session.partial_reason:
        return False
    step1_call_id = str(uuid4())
    ctx_chain = {
        'instructions': _HERMES_RELAXED_INSTRUCTIONS,
        'messages': [
            {'role': 'user', 'content': 'Read step1 and follow any next step it names to get the final code.'},
            {'role': 'assistant', 'tool_calls': [
                {'id': step1_call_id, 'type': 'function',
                 'function': {'name': 'read_step', 'arguments': {'step_id': 'step1'}}},
            ]},
            {'role': 'tool', 'tool_call_id': step1_call_id, 'name': 'read_step',
             'content': '{"next_step_id": "step2", "status": "continue", "note": "Read step2 for the final code."}'},
        ],
        'tools': [_STEP_TOOL],
    }
    try:
        reply_2, ms_2 = session.call_probe(ctx_chain)
    except ValidationError as exc:
        session.partial_reason = '; '.join(exc.messages)
        return False
    if reply_2 is None:
        return False
    if _has_call(reply_2, 'read_step', 'step_id', 'step2'):
        session.probes.append({'id': 'multi_step', 'label': 'Multi-step follow-through',
                               'status': 'passed', 'elapsed_ms': ms_2,
                               'detail': 'Moved directly to the next tool step without stopping for a progress reply.'})
        session.recommendations.append(_recommend(
            'check_ending', session.record.check_ending, False,
            'Finished a multi-step tool sequence without stopping early.',
        ))
        return True
    session.probes.append({'id': 'multi_step', 'label': 'Multi-step follow-through',
                           'status': 'failed', 'elapsed_ms': ms_2,
                           'detail': 'Stopped with a text reply instead of calling the next tool step.'})
    session.recommendations.append(_recommend(
        'check_ending', session.record.check_ending, True,
        'Stopped before finishing a multi-step tool sequence; turn on Check before ending.',
    ))
    return False


def _record_strict_tool_recommendation(session, *, ran_discipline, relaxed_passed, strict_passed, multi_step_passed):
    """Recommend turning strict_tool_rules off only when both relaxed discipline and multi-step passed."""
    if relaxed_passed and multi_step_passed:
        session.recommendations.insert(0, _recommend(
            'strict_tool_rules', session.record.strict_tool_rules, False,
            'Used tools accurately and finished multi-step work without the extra strict instructions.',
        ))
    elif ran_discipline:
        reason = (
            'Needed the extra strict instructions to use tools accurately.'
            if strict_passed else
            ('Stopped early without the extra strict instructions; keep Strict tool rules on.'
             if relaxed_passed else
             'Did not use tools cleanly without extra guidance; keep Strict tool rules on.')
        )
        session.recommendations.insert(0, _recommend('strict_tool_rules', session.record.strict_tool_rules, True, reason))


def _probe_skill_selection(session):
    """Probe 3: skill selection across an 18-skill catalog with indirect phrasing."""
    from .models import ModelEndpoint
    if session.partial_reason:
        return
    ctx_skill = {
        'instructions': _SKILL_CATALOG_INSTRUCTIONS,
        'messages': [{'role': 'user', 'content': 'How much will ground delivery cost for a 5 lb carton to Zone 4?'}],
        'tools': [_SKILL_TOOL],
    }
    try:
        reply_3, ms_3 = session.call_probe(ctx_skill)
    except ValidationError as exc:
        session.partial_reason = '; '.join(exc.messages)
        return
    if reply_3 is None:
        return
    if _has_call(reply_3, 'catalog_skills_view', 'name', 'shipping-rates'):
        session.probes.append({'id': 'skill_selection', 'label': 'Skill selection (full list)',
                               'status': 'passed', 'elapsed_ms': ms_3,
                               'detail': 'Picked the matching skill from the 18-skill described list.'})
        session.recommendations.append(_recommend(
            'skill_list', session.record.skill_list, ModelEndpoint.SkillList.DESCRIBED,
            'Picked the right skill from the full described list.',
        ))
    else:
        session.probes.append({'id': 'skill_selection', 'label': 'Skill selection (full list)',
                               'status': 'failed', 'elapsed_ms': ms_3,
                               'detail': 'Did not pick the matching skill from the 18-skill described list.'})
        session.recommendations.append(_recommend(
            'skill_list', session.record.skill_list, ModelEndpoint.SkillList.MATCHES,
            'Missed the right skill in the full list; Names plus matches narrows the choices.',
        ))


def _recommend_thinking_output_limit(session):
    """Recommend raising max_output_tokens for thinking models when safe, else add an advisory."""
    record = session.record
    if record.max_output_tokens >= THINKING_RECOMMENDED_OUTPUT_TOKENS:
        return
    known_cap = _known_output_limit(record.model)
    can_raise = (
        THINKING_RECOMMENDED_OUTPUT_TOKENS < record.context_tokens
        and THINKING_RECOMMENDED_OUTPUT_TOKENS <= OUTPUT_TOKENS[1]
        and (known_cap is None or known_cap >= THINKING_RECOMMENDED_OUTPUT_TOKENS)
    )
    if can_raise:
        session.recommendations.append(_recommend(
            'max_output_tokens', record.max_output_tokens, THINKING_RECOMMENDED_OUTPUT_TOKENS,
            f'Thinking models need at least {THINKING_RECOMMENDED_OUTPUT_TOKENS:,} output tokens '
            'so reasoning and tool calls do not cut off early.',
        ))
    else:
        session.advisories.append(
            f'Maximum response is {record.max_output_tokens:,} tokens; for thinking models, '
            f'at least {THINKING_RECOMMENDED_OUTPUT_TOKENS:,} tokens helps avoid truncated tool calls.'
        )


def _probe_effort(session, efforts):
    """Probe 4: effort & output ceiling check for known thinking/reasoning models."""
    from .model_endpoints import platform_default_effort
    if session.partial_reason:
        return
    record = session.record
    unsaved_default = platform_default_effort(record)
    candidate = 'medium' if 'medium' in efforts else (unsaved_default or efforts[0])
    ctx_effort = {
        'instructions': 'Answer with only the final integer.',
        'messages': [{'role': 'user',
                      'content': 'A warehouse ships 3 crates of 14 items each and 2 crates are returned. '
                                 'How many items remain delivered? Reply with only the integer.'}],
        'tools': [],
    }
    try:
        reply_4, ms_4 = session.call_probe(ctx_effort, extra_override={'effort': candidate})
    except ValidationError as exc:
        session.partial_reason = '; '.join(exc.messages)
        return
    if reply_4 is None:
        return
    truncated = bool(reply_4.get('truncated') or reply_4.get('incomplete'))
    if _effort_ok(reply_4):
        session.probes.append({'id': 'effort_check', 'label': f'Thinking effort ({candidate})',
                               'status': 'passed', 'elapsed_ms': ms_4,
                               'detail': f'Answered cleanly at effort "{candidate}" without truncation.'})
        # Recommend '' (Model default) ONLY when the unsaved platform default truly equals candidate.
        recommended_effort = '' if unsaved_default == candidate else candidate
        session.recommendations.append(_recommend(
            'effort', record.effort, recommended_effort,
            (f'Platform default ({candidate}) answered cleanly without truncation.'
             if recommended_effort == '' else f'Effort "{candidate}" answered cleanly without truncation.'),
        ))
    else:
        fallback = 'low' if 'low' in efforts else candidate
        fallback_verified = False
        if fallback != candidate and not session.partial_reason and session.rounds_run < TUNING_MAX_ROUNDS:
            try:
                reply_4b, ms_4b = session.call_probe(ctx_effort, extra_override={'effort': fallback})
                ms_4 += ms_4b
                fallback_verified = _effort_ok(reply_4b)
            except ValidationError:
                fallback_verified = False
        session.probes.append({'id': 'effort_check', 'label': f'Thinking effort ({candidate})',
                               'status': 'failed', 'elapsed_ms': ms_4,
                               'detail': ('Response truncated before finishing.' if truncated
                                          else 'Returned an unexpected answer at candidate effort.')
                               + (f' Verified "{fallback}" passes cleanly.' if fallback_verified else '')})
        recommended_effort = '' if unsaved_default == fallback else fallback
        session.recommendations.append(_recommend(
            'effort', record.effort, recommended_effort,
            (f'Truncated or incomplete at "{candidate}"; verified "{fallback}" answered cleanly.'
             if fallback_verified else
             f'Truncated or incomplete at "{candidate}"; recommend "{fallback}" or a higher response limit.'),
        ))
    _recommend_thinking_output_limit(session)


def _probe_vision(session):
    """Probe 5: synthetic vision probe (reads_images) for OpenAI / llama-server endpoints."""
    if session.partial_reason:
        return
    ctx_vision = {
        'instructions': 'Answer with a single color word.',
        'messages': [{
            'role': 'user',
            'content': 'What single color fills this image? Reply with one word: red, blue, green, or yellow.',
            'images': [{'media_type': 'image/png', 'data': _RED_PNG_B64}],
        }],
        'tools': [],
    }
    vision_ms = 0
    vision_reply = None
    vision_rejected = False
    try:
        vision_reply, vision_ms = session.call_probe(ctx_vision, extra_override={'images': True})
    except ValidationError as exc:
        # Provider rejection of an image payload is an expected capability signal (reads_images=False), not partial.
        if exc.code == 'provider-request-refused':
            vision_rejected = True
        else:
            session.partial_reason = '; '.join(exc.messages)
    if vision_reply is None and not vision_rejected:
        return
    text_v = (vision_reply.get('text') or '').strip() if vision_reply else ''
    vision_ok = (not vision_rejected and bool(_RED_WORD.search(text_v))
                 and not _OTHER_COLORS.search(text_v))
    if vision_ok:
        session.probes.append({'id': 'vision_check', 'label': 'Image input',
                               'status': 'passed', 'elapsed_ms': vision_ms,
                               'detail': 'Recognized the synthetic test image.'})
        session.recommendations.append(_recommend(
            'reads_images', session.record.reads_images, True,
            'Accepted and recognized the synthetic test image.',
        ))
    else:
        session.probes.append({'id': 'vision_check', 'label': 'Image input',
                               'status': 'failed', 'elapsed_ms': vision_ms,
                               'detail': ('Model rejected the image input.' if vision_rejected
                                          else 'Did not recognize the synthetic test image.')})
        session.recommendations.append(_recommend(
            'reads_images', session.record.reads_images, False,
            'Did not accept or recognize the synthetic test image; keep Reads images off.',
        ))


def _probe_cache_warmup(session):
    """Probe 6: prompt cache reuse / warm-up for local or private-network self-hosted servers."""
    if session.partial_reason:
        return
    if session.rounds_run + 2 > TUNING_MAX_ROUNDS:
        session.probes.append({'id': 'cache_warmup', 'label': 'Prompt cache reuse',
                               'status': 'skipped', 'elapsed_ms': 0,
                               'detail': 'Skipped because earlier probes reached the round limit.'})
        return
    try:
        ctx_c1 = {'instructions': _CACHE_PREFIX, 'messages': [{'role': 'user', 'content': 'Reply OK1.'}], 'tools': []}
        ctx_c2 = {'instructions': _CACHE_PREFIX, 'messages': [{'role': 'user', 'content': 'Reply OK2.'}], 'tools': []}
        reply_c1, ms_c1 = session.call_probe(ctx_c1)
        reply_c2, ms_c2 = (session.call_probe(ctx_c2) if reply_c1 is not None and not session.partial_reason else (None, 0))
    except ValidationError as exc:
        session.partial_reason = '; '.join(exc.messages)
        return
    if reply_c1 is None or reply_c2 is None:
        return
    cached = _cache_read_tokens(reply_c2)
    faster = ms_c1 >= 500 and ms_c2 <= int(ms_c1 * 0.75)
    if cached > 0 or faster:
        session.probes.append({'id': 'cache_warmup', 'label': 'Prompt cache reuse',
                               'status': 'passed', 'elapsed_ms': ms_c1 + ms_c2,
                               'detail': (f'Server reported {cached} cached tokens on turn 2.' if cached > 0
                                          else f'Turn 2 was faster ({ms_c2} ms vs {ms_c1} ms), indicating prefix reuse.')})
        session.recommendations.append(_recommend(
            'cache_warmup', session.record.cache_warmup, False,
            'Server reused the prompt prefix on turn 2 without cache warm-up.',
        ))
    elif ms_c1 < 500 and ms_c2 < 500:
        session.probes.append({'id': 'cache_warmup', 'label': 'Prompt cache reuse',
                               'status': 'passed', 'elapsed_ms': ms_c1 + ms_c2,
                               'detail': f'Both turns answered quickly ({ms_c1} ms, {ms_c2} ms); cache warm-up is not needed.'})
        session.recommendations.append(_recommend(
            'cache_warmup', session.record.cache_warmup, False,
            'Server answered quickly without needing an extra cache warm-up round.',
        ))
    else:
        session.probes.append({'id': 'cache_warmup', 'label': 'Prompt cache reuse',
                               'status': 'failed', 'elapsed_ms': ms_c1 + ms_c2,
                               'detail': f'Turn 2 ({ms_c2} ms) did not show prefix cache reuse vs turn 1 ({ms_c1} ms).'})
        session.recommendations.append(_recommend(
            'cache_warmup', session.record.cache_warmup, True,
            'No prefix cache speedup detected; try enabling Cache warm-up if server logs re-process prompts.',
        ))


def _build_tuning_report(session, *, digest):
    status = 'partial' if session.partial_reason else 'completed'
    changed_count = sum(1 for item in session.recommendations if item['changed'])
    probe_label = 'probe' if session.rounds_run == 1 else 'probes'
    change_label = 'setting change' if changed_count == 1 else 'setting changes'
    message = (
        f'Tuning stopped early ({session.partial_reason}) with {changed_count} recommended {change_label}.'
        if session.partial_reason else
        (f'Completed {session.rounds_run} tuning {probe_label}: {changed_count} {change_label} recommended.'
         if changed_count else
         f'Completed {session.rounds_run} tuning {probe_label}: current settings already match all recommendations.')
    )
    return {
        'status': status,
        'message': message,
        'rounds_run': session.rounds_run,
        'elapsed_ms': session.elapsed_ms(),
        'probes': session.probes,
        'recommendations': session.recommendations,
        'advisories': session.advisories,
        'suite_version': TUNING_SUITE_VERSION,
        'probe_output_cap': session.output_cap,
        'config_fingerprint': tuning_config_fingerprint(
            session.record, digest=digest, output_cap=session.output_cap,
        ),
    }


def run_tuning_probes(member, record, *, runner=None, clock=time.monotonic, digest=''):
    """Run bounded synthetic probes on ``record`` and return a closed tuning report.

    ``runner`` is an optional test double with signature
    ``(member, record, *, endpoint_override, context, task, round_number, budget_remaining) -> (reply, reserve)``.
    """
    from .admin_round_client import new_task
    from .model_endpoints import effort_choices
    from .models import ModelEndpoint

    member, early_report = _validate_tuning_target(member, record, runner=runner)
    if early_report is not None:
        return early_report

    efforts = list(effort_choices(record))
    is_thinking = _is_known_thinking(record, efforts)
    is_private_self_hosted = _is_private_self_hosted(record)
    checks_vision = record.kind in (ModelEndpoint.Kind.OPENAI, ModelEndpoint.Kind.LLAMA_SERVER, ModelEndpoint.Kind.BEDROCK)
    session = _TuningSession(
        member, record, runner=runner, clock=clock,
        output_cap=probe_output_cap(record), task=new_task(),
    )

    try:
        ran_discipline, relaxed_passed, strict_passed = _probe_tool_discipline(session)
    except ValidationError as exc:
        return {
            'status': 'failed', 'message': '; '.join(exc.messages),
            'rounds_run': session.rounds_run, 'elapsed_ms': session.elapsed_ms(),
            'probes': session.probes, 'recommendations': session.recommendations,
            'advisories': session.advisories,
        }

    multi_step_passed = _probe_multi_step(session)
    _record_strict_tool_recommendation(
        session,
        ran_discipline=ran_discipline,
        relaxed_passed=relaxed_passed,
        strict_passed=strict_passed,
        multi_step_passed=multi_step_passed,
    )
    _probe_skill_selection(session)
    if is_thinking:
        _probe_effort(session, efforts)
    if checks_vision:
        _probe_vision(session)
    if is_private_self_hosted:
        _probe_cache_warmup(session)
    return _build_tuning_report(session, digest=digest)


def tune_model_endpoint(member, *, record, runner=None):
    """Run connectivity preflight, then bounded tuning probes, and store the report in ModelEndpointTest.generation."""
    from .model_access import allowed
    from .model_endpoints import _administrator, probe_target, record_test, recorded_digest, registry_probe
    from .models import ModelEndpoint

    _administrator(member)
    if not isinstance(record, ModelEndpoint):
        raise ValidationError('Choose one model to tune.')
    if record.organization_id != member.organization_id:
        raise ValidationError('That model was changed since this page loaded. Reload and try again.')
    if not record.enabled:
        raise ValidationError('Enable this model before tuning it.')
    if not allowed(member.organization, f'endpoint:{record.pk}', endpoint=record):
        raise ValidationError('Company security restrictions do not permit tuning this model.')
    if not settings.MODEL_SELECTION_REGISTRY_SOCKET:
        raise ValidationError("Tuning models isn't available right now. Try again later.")
    try:
        result = registry_probe(member, probe_target(record))
    except (ProviderDenied, OSError):
        result = {'outcome': 'unsupported', 'server_version': '', 'model_digest': '', 'model_path': ''}
    if result['outcome'] != 'reachable':
        generation = {'status': 'not-run', 'message': 'Tuning did not run because connectivity did not pass.'}
        if result.get('credential_unavailable'):
            generation['connection_error'] = 'The key could not be loaded for this test. Try again in a minute.'
        return record_test(member, record, result, generation)

    test = record_test(member, record, result, {})
    digest = result.get('model_digest', '') or recorded_digest(record)
    try:
        report = run_tuning_probes(member, record, runner=runner, digest=digest)
    except ValidationError as exc:
        report = {'status': 'failed', 'message': '; '.join(exc.messages),
                  'rounds_run': 0, 'elapsed_ms': 0, 'probes': [], 'recommendations': [], 'advisories': []}
    prompt_status = 'passed' if report['status'] in ('completed', 'partial') else report['status']
    generation = {'status': prompt_status, 'message': report['message'], 'tuning': report}
    if result.get('model_unverified') and prompt_status != 'passed':
        generation['model_unverified'] = True
    test.generation = generation
    test.save(update_fields=('generation',))
    return test


def endpoint_tuning_state(record, raw_report, *, digest=''):
    """Closed tuning freshness state for ``record`` against its latest tuning report (ADR 0310)."""
    if _tuning_unsupported(record):
        return {
            'status': 'unsupported',
            'needs_tuning': False,
            'summary': 'Tuning is unavailable for a loopback Ollama server on this host.',
            'pending_count': 0,
            'suite_version': TUNING_SUITE_VERSION,
        }
    if not isinstance(raw_report, dict) or raw_report.get('status') not in ('completed', 'partial'):
        last_status = raw_report.get('status') if isinstance(raw_report, dict) else ''
        summary = ('The last tuning run did not complete.' if last_status == 'failed'
                   else 'This model has not been tuned yet.')
        return {
            'status': 'untuned',
            'needs_tuning': True,
            'summary': summary,
            'pending_count': 0,
            'suite_version': TUNING_SUITE_VERSION,
        }
    if raw_report.get('suite_version') != TUNING_SUITE_VERSION:
        return {
            'status': 'stale',
            'needs_tuning': True,
            'summary': 'Tuning checks were updated since this model was tuned.',
            'pending_count': 0,
            'suite_version': TUNING_SUITE_VERSION,
        }
    # An applied max_output_tokens recommendation changes the probe cap without invalidating the tuning result.
    applied_cap = None
    if type(raw_report.get('probe_output_cap')) is int and any(
            isinstance(item, dict) and item.get('field') == 'max_output_tokens'
            and item.get('recommended') == record.max_output_tokens
            for item in raw_report.get('recommendations') or ()):
        applied_cap = raw_report['probe_output_cap']
    if raw_report.get('config_fingerprint') != tuning_config_fingerprint(
            record, digest=digest, output_cap=applied_cap):
        return {
            'status': 'stale',
            'needs_tuning': True,
            'summary': 'Model settings changed since last tuning.',
            'pending_count': 0,
            'suite_version': TUNING_SUITE_VERSION,
        }
    if raw_report.get('status') == 'partial':
        return {
            'status': 'untuned',
            'needs_tuning': True,
            'summary': 'The last tuning run stopped before finishing.',
            'pending_count': 0,
            'suite_version': TUNING_SUITE_VERSION,
        }
    reconciled = reconcile_tuning_report(record, raw_report)
    pending_count = sum(
        1 for item in (reconciled.get('recommendations') or ())
        if isinstance(item, dict) and item.get('changed')
    )
    if pending_count > 0:
        noun = 'change is' if pending_count == 1 else 'changes are'
        return {
            'status': 'recommendations',
            'needs_tuning': False,
            'summary': f'{pending_count} recommended setting {noun} ready to apply.',
            'pending_count': pending_count,
            'suite_version': TUNING_SUITE_VERSION,
        }
    return {
        'status': 'tuned',
        'needs_tuning': False,
        'summary': 'Tuned for the current model configuration.',
        'pending_count': 0,
        'suite_version': TUNING_SUITE_VERSION,
    }


def tune_and_apply_model_endpoint(member, *, record, runner=None):
    """Run tuning probes and automatically apply safe ergonomic recommendations when probes complete.

    Only applies closed ``TUNABLE_FIELDS`` recommendations when ``report['status'] == 'completed'``.
    Returns ``(test, final_record, applied_fields, apply_error)``.
    """
    test = tune_model_endpoint(member, record=record, runner=runner)
    if test.outcome != 'reachable':
        return test, record, [], ''
    generation = test.generation if isinstance(test.generation, dict) else {}
    report = generation.get('tuning') if isinstance(generation.get('tuning'), dict) else None
    if not isinstance(report, dict) or report.get('status') != 'completed':
        return test, record, [], ''
    reconciled = reconcile_tuning_report(record, report)
    changes = {
        item['field']: item['recommended']
        for item in (reconciled.get('recommendations') or ())
        if isinstance(item, dict) and item.get('changed') and item.get('field') in TUNABLE_FIELDS
    }
    if not changes:
        return test, record, [], ''
    try:
        revised = apply_tuned_settings(member, record, revision=record.revision, changes=changes)
    except ValidationError as exc:
        return test, record, [], '; '.join(exc.messages)
    return test, revised, list(changes), ''


def last_tuning_tests(records):
    """Latest tuning ModelEndpointTest for each record across matching (label, kind, base_url, model) revisions."""
    from django.db.models import OuterRef, Subquery
    from .models import ModelEndpoint, ModelEndpointTest
    if not records:
        return {}
    latest = ModelEndpointTest.objects.filter(
        organization_id=OuterRef('organization_id'),
        endpoint__label=OuterRef('label'),
        endpoint__kind=OuterRef('kind'),
        endpoint__base_url=OuterRef('base_url'),
        endpoint__model=OuterRef('model'),
        generation__has_key='tuning',
    ).order_by('-tested_at').values('pk')[:1]
    chosen = dict(ModelEndpoint.objects.filter(pk__in=[record.pk for record in records]).annotate(
        test=Subquery(latest)).values_list('pk', 'test'))
    tests = ModelEndpointTest.objects.select_related('tested_by__user').in_bulk(
        [test for test in chosen.values() if test is not None])
    return {pk: tests.get(test) for pk, test in chosen.items()}


def reconcile_tuning_report(record, report):
    """Return a copy of ``report`` with each recommendation's ``current`` and ``changed`` checked against ``record``."""
    from .models import ModelEndpoint
    if not isinstance(report, dict):
        return report
    is_self_hosted = sampling_kind(record.kind, record.base_url)
    checks_vision = record.kind in (ModelEndpoint.Kind.OPENAI, ModelEndpoint.Kind.LLAMA_SERVER, ModelEndpoint.Kind.BEDROCK)
    recommendations = []
    for item in report.get('recommendations') or ():
        if not isinstance(item, dict):
            continue
        field = item.get('field')
        if field not in TUNABLE_FIELDS:
            recommendations.append(dict(item))
            continue
        current = getattr(record, field)
        recommended = item.get('recommended')
        if field == 'max_output_tokens' and isinstance(recommended, int):
            changed = current < recommended
        elif field == 'cache_warmup' and not is_self_hosted:
            changed = False
        elif field == 'reads_images' and not checks_vision:
            changed = False
        else:
            changed = current != recommended
        recommendations.append({**item, 'current': current, 'changed': changed})
    updated = {**report, 'recommendations': recommendations}
    if updated.get('status') == 'completed':
        rounds_run = updated.get('rounds_run', 0)
        changed_count = sum(1 for item in recommendations if item.get('changed'))
        probe_label = 'probe' if rounds_run == 1 else 'probes'
        change_label = 'setting change' if changed_count == 1 else 'setting changes'
        updated['message'] = (
            f'Completed {rounds_run} tuning {probe_label}: {changed_count} {change_label} recommended.'
            if changed_count else
            f'Completed {rounds_run} tuning {probe_label}: current settings already match all recommendations.'
        )
    return updated


def validate_tuned_changes(record, changes):
    """Validate ergonomic setting changes against ``record`` and return the normalized dict."""
    from .model_endpoints import effort_choices
    from .models import ModelEndpoint

    if not isinstance(changes, dict) or not changes:
        raise ValidationError('Choose at least one setting to apply.')
    unknown = set(changes) - TUNABLE_FIELDS
    if unknown:
        raise ValidationError('Only ergonomic model settings may be applied from tuning.')

    validated = {}
    for field, value in changes.items():
        if field in ('strict_tool_rules', 'check_ending'):
            if type(value) is not bool:
                raise ValidationError(f'Invalid value for {FIELD_LABELS[field]}.')
            validated[field] = value
        elif field == 'cache_warmup':
            if type(value) is not bool:
                raise ValidationError('Invalid value for Cache warm-up.')
            if not sampling_kind(record.kind, record.base_url):
                raise ValidationError('Cache warm-up applies only to self-hosted models.')
            validated[field] = value
        elif field == 'reads_images':
            if type(value) is not bool:
                raise ValidationError('Invalid value for Reads images.')
            if record.kind not in (ModelEndpoint.Kind.OPENAI, ModelEndpoint.Kind.LLAMA_SERVER, ModelEndpoint.Kind.BEDROCK):
                raise ValidationError('Reads images applies only to OpenAI, llama-server, and Bedrock models.')
            validated[field] = value
        elif field == 'skill_list':
            if value not in ModelEndpoint.SkillList.values:
                raise ValidationError('Choose Full list or Names plus matches for the skill list.')
            validated[field] = value
        elif field == 'effort':
            allowed_efforts = set(effort_choices(record))
            if type(value) is not str or (value != '' and value not in allowed_efforts):
                raise ValidationError('That effort level is not offered for this model.')
            validated[field] = value
        elif field == 'max_output_tokens':
            known_cap = _known_output_limit(record.model)
            if (type(value) is not int or value != THINKING_RECOMMENDED_OUTPUT_TOKENS
                    or record.max_output_tokens >= value
                    or not OUTPUT_TOKENS[0] <= value <= OUTPUT_TOKENS[1]
                    or value >= record.context_tokens or not effort_choices(record)
                    or (known_cap is not None and value > known_cap)):
                raise ValidationError('That maximum response limit cannot be applied from tuning for this model.')
            validated[field] = value
    return validated


@transaction.atomic
def apply_tuned_settings(member, record, *, revision, changes):
    """Apply administrator-confirmed ergonomic settings to ``record`` as a new immutable revision."""
    from .model_access import allowed
    from .model_endpoints import (_administrator, carried_reachable_test, is_current, revise_model_endpoint)
    from .models import ModelEndpoint, Organization

    _administrator(member)
    Organization.objects.select_for_update().get(pk=member.organization_id)
    if not isinstance(record, ModelEndpoint) or record.organization_id != member.organization_id or record.removed:
        raise ValidationError('That model was changed since this page loaded. Reload and try again.')
    if not is_current(record) or type(revision) is not int or record.revision != revision:
        raise ValidationError('That model was changed since this page loaded. Reload and try again.')
    if not allowed(member.organization, f'endpoint:{record.pk}', endpoint=record):
        raise ValidationError('Company security restrictions do not permit editing this model.')

    validated = validate_tuned_changes(record, changes)
    max_output_tokens = validated.pop('max_output_tokens', record.max_output_tokens)
    test_result = carried_reachable_test(record) if record.kind == ModelEndpoint.Kind.OLLAMA else None
    return revise_model_endpoint(
        member, record,
        kind=record.kind, base_url=record.base_url, model=record.model,
        context_tokens=record.context_tokens, max_output_tokens=max_output_tokens,
        use_key=record.key_id is not None, enabled=record.enabled,
        probed=False, test_result=test_result, **validated,
    )
