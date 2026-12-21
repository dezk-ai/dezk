"""ADR 0155 closed administrative command contract.

The versioned operation schemas, the trusted administrative principal seam,
the administrative model round seam, and the closed failure codes that each
trusted adapter shares. Nothing here reads or
writes company state; the command service builds on it. Every check is an
application guard in the control plane, not a security boundary.
"""
import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from .capability_contract import Capability as C

SCHEMA_VERSION = 1
PROPOSAL_SECONDS = 15 * 60
PROPOSALS_PER_HOUR = 20
TRANSPORTS = ('endpoint',)  # ADR 0200: a company selects only a registered endpoint


class Operation(StrEnum):
    LIST = 'admin.list'
    INSPECT = 'admin.inspect'
    PROPOSE = 'admin.propose'
    RESULT = 'admin.result'


# docs/editions.md: the open members of the closed read and proposal enums. An admin tool kind of the tools registry
# can add members (:func:`_members`), each after the member that it names. The values are stored in AdminProposal
# rows, so a value never changes. A stored value that no registration adds does not parse, so its call fails closed as
# an unknown operation.
_READ_KINDS = (
    ('MEMBERS', 'members'),
    ('INVITATIONS', 'invitations'),
    ('GROUPS', 'groups'),
    ('COMPANY_MODEL', 'company_model'),
    ('CONNECTORS', 'connectors'),
    ('PLUGINS', 'plugins'),
    ('SKILLS', 'skills'),
    ('NETWORK_POLICY', 'network_policy'),
    ('CONNECTOR', 'connector'),
    # The caller's own current roles and capabilities.
    ('MY_ACCESS', 'my_access'),
    # Settings reads, metadata only (ADR 0155 amendment 2026-10-22, settings reads).
    ('MODEL_ENDPOINTS', 'model_endpoints'),
    ('MODEL_KEYS', 'model_keys'),
    ('MODEL_ACCESS', 'model_access'),
    ('COMPUTER_SIZES', 'computer_sizes'),
    ('RETENTION', 'retention'),
    ('SECURITY_PROFILE', 'security_profile'),
    ('ACTIVITY_SETTINGS', 'activity_settings'),
    # Who can use one resource, and what one member can use.
    ('WHO_HAS_ACCESS', 'who_has_access'),
    ('MEMBER_ACCESS', 'member_access'),
    # ADR 0155 amendment 2026-10-23: company announcements (ADR 0208).
    ('ANNOUNCEMENTS', 'announcements'),
    # ADR 0310: interactive diagnostic model tuning probes.
    ('MODEL_TUNING', 'model_tuning'),
)
_ACTIONS = (
    ('INVITE_MEMBERS', 'invite_members'),
    ('SET_GROUP_MODELS', 'set_group_models'),
    ('SET_COMPANY_MODEL', 'set_company_model'),
    # ADR 0155 second scope, 2026-10-12.
    ('SET_MEMBER_STATUS', 'set_member_status'),
    ('SET_MEMBER_ROLES', 'set_member_roles'),
    ('SAVE_GROUP', 'save_group'),
    ('SET_CONNECTOR', 'set_connector'),
    ('SET_PLUGIN', 'set_plugin'),
    ('SET_SKILL_STATE', 'set_skill_state'),
    ('SET_NETWORK_HOSTS', 'set_network_hosts'),
    ('SET_NETWORK_ADDRESSES', 'set_network_addresses'),
    ('SET_CONNECTOR_TOOLS', 'set_connector_tools'),
    # The first steps of a remote MCP server on the platform network.
    ('REGISTER_CONNECTOR', 'register_connector'),
    ('DISCOVER_CONNECTOR_TOOLS', 'discover_connector_tools'),
    # An internal issue, 2026-10-12.
    ('REVOKE_INVITATION', 'revoke_invitation'),
    # ADR 0155 amendment 2026-10-23: company announcements (ADR 0208).
    ('CREATE_ANNOUNCEMENT', 'create_announcement'),
    ('EDIT_ANNOUNCEMENT', 'edit_announcement'),
    ('CANCEL_ANNOUNCEMENT', 'cancel_announcement'),
    ('END_ANNOUNCEMENT', 'end_announcement'),
    # Owner, 2026-11-21: the company's own price for one model, and a new model turned off.
    ('SET_MODEL_RATE', 'set_model_rate'),
    ('ADD_MODEL', 'add_model'),
    # ADR 0310: apply administrator-confirmed ergonomic tuning recommendations.
    ('APPLY_MODEL_TUNING', 'apply_model_tuning'),
    ('SET_MODEL_LIMITS', 'set_model_limits'),
    ('SET_MODEL_STATUS', 'set_model_status'),
)


def admin_kinds():
    """The tool kinds of the admin surface (``workspaces.extensions``, kind ``tools``), in registry order.
    An extension may add read kinds, actions and tools to the Admin assistant; the open edition registers none."""
    from workspaces.extensions import registry
    return tuple(kind for kind in registry('tools').entries() if kind['surface'] == 'admin')


# The command members of each admin tool kind: the read kinds and actions that it adds, their contract facts as
# plain data, and ``kinds()``, their checks, reads, previews and changes. They are read once, when the enums are made,
# so the code of a member always comes with the member.
_REGISTERED = tuple(kind['command_members'] for kind in admin_kinds() if 'command_members' in kind)


def _members(own, added):
    """`own` with each `(after, name, value)` of `added` put after the member whose value is `after`. A missing
    anchor or a name or value that is already there refuses (ValueError), so a changed registration never makes a
    different enum without notice."""
    members = list(own)
    for after, name, value in added:
        values = [item[1] for item in members]
        if value in values or name in {item[0] for item in members}:
            raise ValueError(f'Duplicate admin command member {name}.')
        index = values.index(after)
        members.insert(index + 1, (name, value))
    return members


ReadKind = StrEnum('ReadKind', _members(_READ_KINDS, [item for added in _REGISTERED for item in added['READ_KINDS']]),
                   module=__name__, qualname='ReadKind')
Action = StrEnum('Action', _members(_ACTIONS, [item for added in _REGISTERED for item in added['ACTIONS']]),
                 module=__name__, qualname='Action')


def _added(name, convert):
    """The registered values of the contract set `name`, converted; none in the open edition."""
    return frozenset(convert(value) for added in _REGISTERED for value in added.get(name, ()))


def _added_map(name, convert):
    """The registered entries of the contract table `name`, with each key converted; none in the open edition.
    A key that two registrations give refuses (ValueError)."""
    table = {}
    for added in _REGISTERED:
        for key, value in added.get(name, {}).items():
            if convert(key) in table:
                raise ValueError(f'Duplicate admin command entry {key} of {name}.')
            table[convert(key)] = value
    return table


class Adapter(StrEnum):
    WEBSITE = 'website'
    # A saved routine's scheduled run. It reads only: no proposal
    # and no read that the website panel answers from the node.
    ROUTINE = 'routine'


class Failure(StrEnum):
    UNKNOWN_OPERATION = 'unknown_operation'
    INVALID_ARGUMENTS = 'invalid_arguments'
    NOT_FOUND = 'not_found'
    NOT_PERMITTED = 'not_permitted'
    STALE_REVISION = 'stale_revision'
    EXPIRED = 'expired'
    RATE_LIMITED = 'rate_limited'
    BUDGET = 'budget'
    AUDIT_UNAVAILABLE = 'audit_unavailable'
    UNAVAILABLE = 'unavailable'
    UNKNOWN_OUTCOME = 'unknown_outcome'


MESSAGES = {
    Failure.UNKNOWN_OPERATION: 'That administrative operation does not exist.',
    Failure.INVALID_ARGUMENTS: 'The request was not in the supported form.',
    # A foreign target and a missing one answer alike (ADR 0155).
    Failure.NOT_FOUND: 'That was not found.',
    Failure.NOT_PERMITTED: 'Your current roles do not allow that.',
    Failure.STALE_REVISION: 'The setting changed since this proposal. Prepare it again.',
    Failure.EXPIRED: 'This proposal expired. Prepare it again.',
    Failure.RATE_LIMITED: 'Too many proposals. Try again later.',
    Failure.AUDIT_UNAVAILABLE: 'The change was not made because it could not be recorded.',
    Failure.UNAVAILABLE: 'The administrative assistant is unavailable.',
    Failure.UNKNOWN_OUTCOME: 'The outcome could not be confirmed. Refresh before trying again.',
}


def message(code):
    """The text of the failure ``code``. A stopped model budget has the edition's words (tenancy.edition_text)."""
    if code is Failure.BUDGET:
        from .edition_text import text
        return text('admin.budget')
    return MESSAGES[code]


# The closed reason of an `invalid_arguments` or `not_permitted` result, so the model can correct its call
# or explain the refusal. A reason never carries a caller value. docs/editions.md: the command members of an admin
# tool kind may add `not_permitted` reasons (`REASONS`), each after the reason that it names.
_REASONS = (
    ('MISSING', 'missing'),
    ('UNKNOWN_FIELD', 'unknown_field'),
    ('WRONG_TYPE', 'wrong_type'),
    ('BAD_FORMAT', 'bad_format'),
    ('TOO_LONG', 'too_long'),
    ('TOO_SHORT', 'too_short'),
    ('OUT_OF_RANGE', 'out_of_range'),
    ('NOT_ALLOWED_VALUE', 'not_allowed_value'),
    ('DUPLICATE', 'duplicate'),
    ('CONFLICT', 'conflict'),
    # An existing rule of the operation refused it; the message says which.
    ('OPERATION_RULE', 'operation_rule'),
    ('MISSING_CAPABILITY', 'missing_capability'),
    ('AUTHORITY_CHANGED', 'authority_changed'),
)
_ADDED_REASONS = [item for added in _REGISTERED for item in added.get('REASONS', ())]
Reason = StrEnum('Reason', _members(_REASONS, _ADDED_REASONS), module=__name__, qualname='Reason')


INVALID_REASONS = frozenset({Reason.MISSING, Reason.UNKNOWN_FIELD, Reason.WRONG_TYPE, Reason.BAD_FORMAT,
                             Reason.TOO_LONG, Reason.TOO_SHORT, Reason.OUT_OF_RANGE, Reason.NOT_ALLOWED_VALUE,
                             Reason.DUPLICATE, Reason.CONFLICT, Reason.OPERATION_RULE})
NOT_PERMITTED_REASONS = frozenset({Reason.MISSING_CAPABILITY, Reason.AUTHORITY_CHANGED, Reason.OPERATION_RULE,
                                   *(Reason(value) for _, _, value in _ADDED_REASONS)})
# Every schema field name a detail may name. Any other name, including a
# caller's unknown key, becomes null, so a detail never echoes caller input.
# docs/editions.md: the command members of an admin tool kind add the field names of their own calls (`FIELDS`).
FIELDS = frozenset({
    'schema', 'operation', 'arguments', 'kind', 'target', 'filters', 'cursor', 'include_schemas', 'action',
    'changes', 'expected_revision', 'proposal', 'status', 'emails', 'allowed_models',
    'default_model', 'roles', 'name', 'add', 'remove', 'enabled', 'audience', 'group',
    'operations', 'effects', 'list', 'note', 'state', 'reason', 'transport', 'local_model',
    'endpoint', 'rows', 'message', 'results',
    # Tool parameter names of the assistant tools.
    'member', 'invitation', 'label', 'skill', 'tools', 'company_catalog',
    # Announcement fields and tool parameters (ADR 0155 amendment 2026-10-23).
    'title', 'importance', 'starts_at', 'ends_at', 'time_zone', 'popup', 'repeat', 'schedule', 'announcement',
    # Model price, new model, and tuning fields (ADR 0310).
    'model', 'models', 'rates', 'input', 'output', 'cache_read', 'cache_write', 'provider', 'base_url', 'model_key',
    'context_tokens', 'max_output_tokens', 'strict_tool_rules', 'check_ending', 'x_search', 'skill_list', 'effort',
    'cache_warmup', 'reads_images',
    *_added('FIELDS', str)})


class AdminCommandError(Exception):
    """A closed failure; its text never includes caller input or provider
    output. `detail` is only ever a server-owned validation message from the
    supported operation, such as which setting is no longer available.

    `invalid_arguments` and `not_permitted` also carry a closed
    structured detail, `wire_detail`: the schema field (or None), a `Reason`,
    and for a missing capability the plain labels of the capabilities that
    would admit the call. No other failure has one, so a foreign target and
    a missing one still answer alike."""

    def __init__(self, code, detail=None, *, field=None, reason=None, capabilities=()):
        self.code = Failure(code)
        self.detail = detail if type(detail) is str and detail else None
        allowed = {Failure.INVALID_ARGUMENTS: INVALID_REASONS,
                   Failure.NOT_PERMITTED: NOT_PERMITTED_REASONS}.get(self.code)
        self.wire_detail = None
        if allowed is not None:
            reason = Reason(reason) if reason is not None else Reason.OPERATION_RULE
            if reason not in allowed:
                reason = Reason.OPERATION_RULE
            wire = {'field': field if type(field) is str and field in FIELDS else None, 'reason': reason.value}
            if reason is Reason.MISSING_CAPABILITY:
                from .capabilities import labels
                names = labels()
                wire['capabilities'] = sorted(names.get(C(value), 'Current company permission') for value in capabilities)
            self.wire_detail = wire
        super().__init__(self.detail or message(self.code))

    def wire(self):
        """The closed `{error, message[, detail]}` shape that each adapter returns."""
        value = {'error': self.code.value, 'message': str(self)}
        if self.wire_detail is not None:
            value['detail'] = dict(self.wire_detail)
        return value


LIST_KINDS = frozenset({ReadKind.MEMBERS, ReadKind.INVITATIONS, ReadKind.GROUPS, ReadKind.CONNECTORS, ReadKind.PLUGINS,
                        ReadKind.SKILLS, ReadKind.MODEL_ENDPOINTS, ReadKind.MODEL_KEYS, ReadKind.ANNOUNCEMENTS}
                       | _added('LIST_KINDS', ReadKind))
INSPECT_KINDS = frozenset({ReadKind.MEMBERS, ReadKind.GROUPS, ReadKind.COMPANY_MODEL, ReadKind.NETWORK_POLICY,
                           ReadKind.CONNECTOR, ReadKind.MY_ACCESS,
                           ReadKind.MODEL_ACCESS, ReadKind.COMPUTER_SIZES, ReadKind.RETENTION,
                           ReadKind.SECURITY_PROFILE, ReadKind.ACTIVITY_SETTINGS, ReadKind.WHO_HAS_ACCESS,
                           ReadKind.MEMBER_ACCESS, ReadKind.ANNOUNCEMENTS, ReadKind.MODEL_TUNING}
                          | _added('INSPECT_KINDS', ReadKind))
# Reads that are interactive only (ADR 0310: tuning probes never run from scheduled routines).
INTERACTIVE_ONLY_KINDS = frozenset({ReadKind.MODEL_TUNING})
# Client-answered reads registered by extensions; empty in the open edition.
CLIENT_KINDS = _added('CLIENT_KINDS', ReadKind)
# ADR 0209: a client read whose rows are workspace content, and the outside content kind that it marks.
OUTSIDE_READS = _added_map('OUTSIDE_READS', ReadKind)
# The review page's name of each outside content kind that such a read marks.
OUTSIDE_LABELS = _added_map('OUTSIDE_LABELS', str)
# Any one capability admits the read; each proposal names exactly one.
READ_CAPABILITIES = {
    ReadKind.MEMBERS: frozenset({C.PEOPLE}),
    ReadKind.INVITATIONS: frozenset({C.PEOPLE}),
    ReadKind.GROUPS: frozenset({C.GROUPS, C.MODELS}),
    ReadKind.COMPANY_MODEL: frozenset({C.MODELS}),
    ReadKind.CONNECTORS: frozenset({C.CATALOG}),
    ReadKind.PLUGINS: frozenset({C.CATALOG}),
    ReadKind.SKILLS: frozenset({C.CATALOG}),
    ReadKind.NETWORK_POLICY: frozenset({C.NETWORK}),
    ReadKind.CONNECTOR: frozenset({C.CATALOG}),
    # Each settings read needs what its Admin page needs.
    # The Models tab and its key list need `models`.
    ReadKind.MODEL_ENDPOINTS: frozenset({C.MODELS}),
    ReadKind.MODEL_KEYS: frozenset({C.MODELS}),
    # The model security ceiling is on the Security page, which needs `security`.
    ReadKind.MODEL_ACCESS: frozenset({C.SECURITY}),
    # The People tab shows the default and each member's own size.
    ReadKind.COMPUTER_SIZES: frozenset({C.PEOPLE}),
    # Retention, the Security page, and the Activity tab need a Security administrator.
    ReadKind.RETENTION: frozenset({C.SECURITY}),
    ReadKind.SECURITY_PROFILE: frozenset({C.SECURITY}),
    ReadKind.ACTIVITY_SETTINGS: frozenset({C.SECURITY}),
    # The catalog or model read; ALSO_REQUIRED adds the member read.
    # A who-has-access target narrows this to `catalog` or to `models`.
    ReadKind.WHO_HAS_ACCESS: frozenset({C.CATALOG, C.MODELS}),
    ReadKind.MEMBER_ACCESS: frozenset({C.PEOPLE}),
    # ADR 0208: the company Announcements page needs `people`.
    ReadKind.ANNOUNCEMENTS: frozenset({C.PEOPLE}),
    # ADR 0310: tuning a registered model needs `models`.
    ReadKind.MODEL_TUNING: frozenset({C.MODELS}),
    **{kind: frozenset(C(value) for value in values) for kind, values in _added_map('READ_CAPABILITIES', ReadKind).items()},
}
# Reads that also need each of these capability sets: every set must admit the call.
ALSO_REQUIRED = {
    ReadKind.WHO_HAS_ACCESS: (frozenset({C.PEOPLE}),),
    ReadKind.MEMBER_ACCESS: (frozenset({C.CATALOG}), frozenset({C.MODELS})),
}
ACTION_CAPABILITY = {
    Action.INVITE_MEMBERS: C.PEOPLE,
    Action.SET_GROUP_MODELS: C.MODELS,
    Action.SET_COMPANY_MODEL: C.MODELS,
    Action.SET_MEMBER_STATUS: C.PEOPLE,
    Action.SET_MEMBER_ROLES: C.ROLES,
    Action.SAVE_GROUP: C.GROUPS,
    Action.SET_CONNECTOR: C.CATALOG,
    Action.SET_PLUGIN: C.CATALOG,
    Action.SET_SKILL_STATE: C.CATALOG,
    Action.SET_NETWORK_HOSTS: C.NETWORK,
    Action.SET_NETWORK_ADDRESSES: C.NETWORK,
    Action.SET_CONNECTOR_TOOLS: C.CATALOG,
    Action.REGISTER_CONNECTOR: C.CATALOG,
    Action.DISCOVER_CONNECTOR_TOOLS: C.CATALOG,
    Action.REVOKE_INVITATION: C.PEOPLE,
    Action.CREATE_ANNOUNCEMENT: C.PEOPLE,
    Action.EDIT_ANNOUNCEMENT: C.PEOPLE,
    Action.CANCEL_ANNOUNCEMENT: C.PEOPLE,
    Action.END_ANNOUNCEMENT: C.PEOPLE,
    # A model is on the Models page, and so is a company's model price in the open edition. An extension can
    # give the price its own capability (its command members' ACTION_CAPABILITY).
    Action.SET_MODEL_RATE: C.MODELS,
    Action.ADD_MODEL: C.MODELS,
    Action.APPLY_MODEL_TUNING: C.MODELS,
    Action.SET_MODEL_LIMITS: C.MODELS,
    Action.SET_MODEL_STATUS: C.MODELS,
    **{action: C(value) for action, value in _added_map('ACTION_CAPABILITY', Action).items()},
}


def action_capability(action):
    """The capability that a proposal action needs. docs/editions.md owner decision of 2026-11-25: the open edition
    has no price policy extension, so a company's model price is a Models setting there (``tenancy.company_prices``)."""
    if action is Action.SET_MODEL_RATE:
        from .company_prices import extension_prices
        if not extension_prices():
            return C.MODELS
    return ACTION_CAPABILITY[action]


# Every capability that makes a member an administrator of some kind.
ADMIN_CAPABILITIES = frozenset().union(*READ_CAPABILITIES.values(), ACTION_CAPABILITY.values())
# Any administrative capability admits reading one's own access.
READ_CAPABILITIES[ReadKind.MY_ACCESS] = ADMIN_CAPABILITIES
# Proposals that name an existing target, that may name one, and that bind no revision.
TARGETED = frozenset({Action.DISCOVER_CONNECTOR_TOOLS, Action.SET_GROUP_MODELS, Action.SET_MEMBER_STATUS, Action.SET_MEMBER_ROLES,
                      Action.SET_CONNECTOR, Action.SET_PLUGIN, Action.SET_SKILL_STATE, Action.REVOKE_INVITATION,
                      Action.SET_NETWORK_ADDRESSES, Action.SET_CONNECTOR_TOOLS,
                      Action.EDIT_ANNOUNCEMENT, Action.CANCEL_ANNOUNCEMENT, Action.END_ANNOUNCEMENT,
                      Action.APPLY_MODEL_TUNING, Action.SET_MODEL_STATUS}
                     | _added('TARGETED', Action))
# Targets that are a label or name rather than an identifier.
NAMED_TARGET = frozenset({Action.DISCOVER_CONNECTOR_TOOLS, Action.SET_CONNECTOR, Action.SET_PLUGIN,
                          Action.SET_CONNECTOR_TOOLS} | _added('NAMED_TARGET', Action))
OPTIONAL_TARGET = frozenset({Action.SAVE_GROUP, Action.SET_NETWORK_HOSTS})
NETWORK_LISTS = ('company_defaults', 'company_restrictions', 'company_locks', 'group_grants')
_HOST = re.compile(r'(\*\.)?[A-Za-z0-9]([A-Za-z0-9-]{0,62}\.)*[A-Za-z0-9-]{1,63}')
UNREVISED = frozenset({Action.REGISTER_CONNECTOR, Action.INVITE_MEMBERS, Action.SET_MEMBER_STATUS, Action.SET_SKILL_STATE,
                       Action.REVOKE_INVITATION, Action.CREATE_ANNOUNCEMENT, Action.ADD_MODEL, Action.SET_MODEL_LIMITS})
ANNOUNCEMENT_ACTIONS = frozenset({Action.CREATE_ANNOUNCEMENT, Action.EDIT_ANNOUNCEMENT, Action.CANCEL_ANNOUNCEMENT,
                                  Action.END_ANNOUNCEMENT})
# Revision-bound proposals whose revision must be a stated integer, never None.
EXACT_REVISION = frozenset({Action.DISCOVER_CONNECTOR_TOOLS, Action.SET_NETWORK_ADDRESSES, Action.SET_CONNECTOR_TOOLS,
                            Action.EDIT_ANNOUNCEMENT, Action.CANCEL_ANNOUNCEMENT, Action.END_ANNOUNCEMENT,
                            Action.APPLY_MODEL_TUNING, Action.SET_MODEL_STATUS}
                           | _added('EXACT_REVISION', Action))
# ADR 0208 limits, as tenancy.announcements.AnnouncementForm states them.
ANNOUNCEMENT_TITLE = 120
ANNOUNCEMENT_TEXT = 4000
ANNOUNCEMENT_REASON = 500
# A start that the server sets to the confirmation time.
START_NOW = 'now'
ANNOUNCEMENT_STATES = ('draft', 'upcoming', 'active', 'ended', 'cancelled')
IMPORTANCE = {'information': 10, 'important': 20, 'critical': 30}
REPEAT = {'never': 0, 'every_24_hours': 24, 'every_7_days': 168}
_LOCAL_TIME = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?')
_ANNOUNCEMENT_FIELDS = ('title', 'message', 'importance', 'starts_at', 'ends_at', 'time_zone', 'popup', 'repeat')
# The model price fields in micro-USD per million tokens (workspaces.model_prices.RATE_FIELDS),
# and the providers a new model can name.
RATE_FIELDS = ('input', 'output', 'cache_read', 'cache_write')
MAX_RATE = 10**12 - 1
MODEL_PROVIDERS = ('anthropic', 'openai', 'openai_compatible', 'ollama', 'llama-server')
# docs/editions.md: the open roles; an extension's command members add each of its roles after the role it names.
ROLES = tuple(value for _, value in _members(
    [(role, role) for role in ('member', 'security_admin', 'network_admin', 'company_admin', 'activity_viewer')],
    [(after, role, role) for added in _REGISTERED for after, role in added.get('ROLES', ())]))

# Public extension seams for argument validation patterns.
ID_PATTERN = re.compile(r'[A-Za-z0-9_-]{1,64}')
_ID = ID_PATTERN
_TOKEN = re.compile(r'[A-Za-z0-9_-]{20,256}')
_MODEL_KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9:._/-]{0,127}')
_EMAIL = re.compile(r'[^@\s]{1,64}@[A-Za-z0-9.-]{1,189}\.[A-Za-z]{2,63}')
UUID_PATTERN = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
_UUID = UUID_PATTERN
# One connector or plugin by name, or one skill or model by identifier.
_ACCESS_TARGET = re.compile(r'connector:[A-Za-z0-9_-]{1,32}|plugin:[A-Za-z0-9_-]{1,64}|(skill|model):[0-9a-f]{8}-[0-9a-f]{4}-'
                            r'[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
# The inspect kinds that name a target, and the pattern of the target.
INSPECT_TARGETS = {ReadKind.MEMBERS: _ID, ReadKind.GROUPS: _UUID, ReadKind.CONNECTOR: _ID,
                   ReadKind.WHO_HAS_ACCESS: _ACCESS_TARGET, ReadKind.MEMBER_ACCESS: _UUID, ReadKind.ANNOUNCEMENTS: _UUID,
                   ReadKind.MODEL_TUNING: _UUID,
                   **{kind: re.compile(pattern) for kind, pattern in _added_map('INSPECT_TARGETS', ReadKind).items()}}
# A list kind that needs its filters, and the field that a call without them is missing.
REQUIRED_FILTERS = _added_map('REQUIRED_FILTERS', ReadKind)
_OPEN_KINDS = frozenset(ReadKind(value) for _, value in _READ_KINDS)
_OPEN_ACTIONS = frozenset(Action(value) for _, value in _ACTIONS)


# The code of each registered member: its checks, reads, previews and changes.
_READ_CODE = {ReadKind(value): added['kinds'] for added in _REGISTERED for _, _, value in added['READ_KINDS']}
_ACTION_CODE = {Action(value): added['kinds'] for added in _REGISTERED for _, _, value in added['ACTIONS']}


def _kinds(member):
    """The checks, reads, previews and changes of a registered read kind or action. Only such a member calls this,
    so the open edition never does."""
    return (_ACTION_CODE if isinstance(member, Action) else _READ_CODE)[member]()


R = Reason


def invalid_argument(field=None, reason=Reason.NOT_ALLOWED_VALUE):
    return AdminCommandError(Failure.INVALID_ARGUMENTS, field=field, reason=reason)


_invalid = invalid_argument


def checked_object(value, required, optional=(), field=None):
    """A dict with every required key and no other than the optional ones.
    A missing key is named; an unknown key never is, because it is caller input."""
    if type(value) is not dict:
        raise _invalid(field, R.WRONG_TYPE)
    if not set(value) <= set(required) | set(optional):
        raise _invalid(None, R.UNKNOWN_FIELD)
    missing = sorted(set(required) - set(value))
    if missing:
        raise _invalid(missing[0], R.MISSING)
    return value


_object = checked_object


def _list(value, field, most, least=0):
    if type(value) is not list:
        raise _invalid(field, R.WRONG_TYPE)
    if len(value) > most:
        raise _invalid(field, R.TOO_LONG)
    if len(value) < least:
        raise _invalid(field, R.TOO_SHORT)
    return value


def _distinct(values, field):
    """Checked strings that must not repeat."""
    if len(set(values)) != len(values):
        raise _invalid(field, R.DUPLICATE)
    return values


def checked_choice(value, choices, field):
    """One of a closed set of strings."""
    if type(value) is not str:
        raise _invalid(field, R.WRONG_TYPE)
    if value not in choices:
        raise _invalid(field, R.NOT_ALLOWED_VALUE)
    return value


_choice = checked_choice


def checked_prose(value, field, most):
    """Free text that must not be blank."""
    if type(value) is not str:
        raise _invalid(field, R.WRONG_TYPE)
    if not value.strip():
        raise _invalid(field, R.MISSING)
    if len(value) > most:
        raise _invalid(field, R.TOO_LONG)
    return value.strip()


_prose = checked_prose


def _email(value, field='emails'):
    """An address enrollment will also accept, within the 254-character column."""
    from django.core.exceptions import ValidationError
    from django.core.validators import validate_email
    value = _text(value, _EMAIL, field).lower()
    try:
        validate_email(value)
    except ValidationError:
        raise _invalid(field, R.BAD_FORMAT) from None
    if len(value) > 254:
        raise _invalid(field, R.TOO_LONG)
    return value


def checked_text(value, pattern, field=None):
    if value is None:
        raise _invalid(field, R.MISSING)
    if type(value) is not str:
        raise _invalid(field, R.WRONG_TYPE)
    if not pattern.fullmatch(value):
        raise _invalid(field, R.BAD_FORMAT)
    return value


_text = checked_text


def checked_audience(value, field='audience'):
    """'everyone', or 1 to 64 distinct group identifiers, sorted."""
    if value == 'everyone':
        return value
    return sorted(_distinct([_text(item, _UUID, field) for item in _list(value, field, 64, 1)], field))


_audience = checked_audience


def checked_int(value, field, least=0, most=2**63 - 1):
    if type(value) is not int:
        raise _invalid(field, R.WRONG_TYPE)
    if not least <= value <= most:
        raise _invalid(field, R.OUT_OF_RANGE)
    return value


_int = checked_int


def _at_most(value, most):
    return min(value, most) if type(value) is int else value


def _revision(value):
    return None if value is None else _int(value, 'expected_revision')


def _filters(kind, value):
    if kind is ReadKind.MEMBERS:
        value = _object(value, (), ('status',), 'filters')
        if 'status' in value:
            _choice(value['status'], ('active', 'suspended'), 'status')
        return dict(value)
    if kind is ReadKind.ANNOUNCEMENTS:
        value = _object(value, (), ('state',), 'filters')
        return {'state': _choice(value['state'], ANNOUNCEMENT_STATES, 'state')} if 'state' in value else {}
    if kind not in _OPEN_KINDS:
        return _kinds(kind).filters(kind, value)
    _object(value, (), field='filters')
    return {}


def _zones():
    from .assistant_routines import _zones as zones
    return zones()


def _local_time(value, field):
    """A wall-clock time without an offset, as `YYYY-MM-DDTHH:MM`. The zone is
    a separate field, so a time never carries two zones."""
    from datetime import datetime
    if type(value) is not str:
        raise _invalid(field, R.WRONG_TYPE)
    if not _LOCAL_TIME.fullmatch(value):
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Give the local time as YYYY-MM-DDTHH:MM without an offset, '
                                'and its zone in time_zone.', field=field, reason=R.BAD_FORMAT)
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise _invalid(field, R.BAD_FORMAT) from None
    if moment.second:
        raise _invalid(field, R.BAD_FORMAT)
    return moment.strftime('%Y-%m-%dT%H:%M')


def announcement_utc(local, zone):
    """One checked local time in its IANA zone as an aware UTC time. A time
    that the zone skips, such as in a daylight-saving change, is None."""
    from datetime import datetime, timezone as dt_timezone
    from zoneinfo import ZoneInfo
    tz = ZoneInfo(zone)
    moment = datetime.fromisoformat(local).replace(tzinfo=tz)
    utc = moment.astimezone(dt_timezone.utc)
    if utc.astimezone(tz).replace(tzinfo=None) != moment.replace(tzinfo=None):
        return None
    return utc


def _announcement(value, *, required):
    """The closed fields of a new notice, or of an edit that names only the
    fields it changes. Times are local wall-clock times with one IANA zone."""
    value = _object(value, ('reason', *(('title', 'message', 'importance', 'starts_at', 'ends_at', 'time_zone')
                                        if required else ())),
                    (*_ANNOUNCEMENT_FIELDS, 'schedule'), 'changes')
    changes = {'reason': _prose(value['reason'], 'reason', ANNOUNCEMENT_REASON)}
    if 'title' in value:
        title = _prose(value['title'], 'title', ANNOUNCEMENT_TITLE)
        if not title.isprintable():
            raise _invalid('title', R.BAD_FORMAT)
        changes['title'] = title
    if 'message' in value:
        changes['message'] = _prose(value['message'], 'message', ANNOUNCEMENT_TEXT)
    if 'importance' in value:
        changes['importance'] = _choice(value['importance'], IMPORTANCE, 'importance')
    for field in ('popup', 'schedule'):
        if field in value:
            if type(value[field]) is not bool:
                raise _invalid(field, R.WRONG_TYPE)
            changes[field] = value[field]
    if 'repeat' in value:
        changes['repeat'] = _choice(value['repeat'], REPEAT, 'repeat')
    if required:
        changes.setdefault('popup', False)
        changes.setdefault('repeat', 'never')
        changes.setdefault('schedule', False)
    if changes.get('popup') is False and changes.get('repeat', 'never') != 'never':
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'A repeat needs a popup.', field='repeat', reason=R.CONFLICT)
    timed = [field for field in ('starts_at', 'ends_at') if field in value]
    # The owner (2026-10-23): start "now" is resolved by the server when the administrator confirms.
    starts_now = value.get('starts_at') == START_NOW
    if starts_now and timed == ['starts_at'] and 'time_zone' not in value:
        changes['starts_at'] = START_NOW
    elif timed or 'time_zone' in value:
        if 'time_zone' not in value:
            raise _invalid('time_zone', R.MISSING)
        if not timed:
            raise _invalid('starts_at', R.MISSING)
        zone = value['time_zone']
        if type(zone) is not str:
            raise _invalid('time_zone', R.WRONG_TYPE)
        if zone not in _zones():
            raise _invalid('time_zone', R.NOT_ALLOWED_VALUE)
        changes['time_zone'] = zone
        for field in timed:
            if field == 'starts_at' and starts_now:
                changes[field] = START_NOW
                continue
            changes[field] = _local_time(value[field], field)
            if announcement_utc(changes[field], zone) is None:
                raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'That local time does not exist in this zone.',
                                        field=field, reason=R.OUT_OF_RANGE)
        if len(timed) == 2 and not starts_now and announcement_utc(changes['ends_at'], zone) <= announcement_utc(changes['starts_at'], zone):
            raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'End must be later than start.', field='ends_at',
                                    reason=R.CONFLICT)
    if not required and not set(changes) - {'reason'}:
        raise _invalid('title', R.MISSING)
    return changes


def _changes_announcement_reason(value):
    value = _object(value, ('reason',), field='changes')
    return {'reason': _prose(value['reason'], 'reason', ANNOUNCEMENT_REASON)}


def _changes_revoke_invitation(value):
    _object(value, (), field='changes')
    return {}


def _changes_invite_members(value):
    value = _object(value, ('emails',), field='changes')
    emails = _list(value['emails'], 'emails', 20, 1)
    emails = _distinct([_email(email) for email in emails], 'emails')
    return {'emails': sorted(emails)}


def _changes_group_models(value):
    value = _object(value, ('allowed_models', 'default_model'), field='changes')
    allowed = value['allowed_models']
    default = value['default_model']
    if allowed is None:
        # Null returns the group to the company catalog (ADR 0083).
        if default != '':
            _text(default, _MODEL_KEY, 'default_model')
        return {'allowed_models': None, 'default_model': default}
    allowed = _distinct([_text(key, _MODEL_KEY, 'allowed_models')
                         for key in _list(allowed, 'allowed_models', 32)], 'allowed_models')
    if default != '' and _text(default, _MODEL_KEY, 'default_model') not in allowed:
        raise _invalid('default_model', R.CONFLICT)
    return {'allowed_models': sorted(allowed), 'default_model': default}


def _changes_member_status(value):
    value = _object(value, ('status',), field='changes')
    return {'status': _choice(value['status'], ('suspended', 'active'), 'status')}


def _changes_member_roles(value):
    value = _object(value, ('roles',), field='changes')
    # Ownership stays in its own workflow; it is not a role this command names.
    roles = _list(value['roles'], 'roles', len(ROLES), 1)
    roles = _distinct([_choice(role, ROLES, 'roles') for role in roles], 'roles')
    return {'roles': sorted(roles)}


def _changes_save_group(value):
    value = _object(value, ('name',), ('add', 'remove'), 'changes')
    name = _prose(value['name'], 'name', 10_000)
    if len(name) > 200:
        raise _invalid('name', R.TOO_LONG)
    if not name.isprintable():
        raise _invalid('name', R.BAD_FORMAT)
    lists = {field: sorted({_text(item, _UUID, field) for item in _list(value.get(field, []), field, 500)})
             for field in ('add', 'remove')}
    if set(lists['add']) & set(lists['remove']):
        raise _invalid('remove', R.CONFLICT)
    return {'name': name, **lists}


def _changes_access_toggle(value):
    value = _object(value, (), ('enabled', 'audience'), 'changes')
    if not value:
        raise _invalid('enabled', R.MISSING)
    changes = {}
    if 'enabled' in value:
        if type(value['enabled']) is not bool:
            raise _invalid('enabled', R.WRONG_TYPE)
        changes['enabled'] = value['enabled']
    if 'audience' in value:
        changes['audience'] = _audience(value['audience'])
    return changes


def _changes_network_addresses(value):
    from .address_policy import parse_ipv4_tcp_rules, _key
    from django.core.exceptions import ValidationError
    value = _object(value, (), ('add', 'remove'), 'changes')
    lists = {}
    for field in ('add', 'remove'):
        items = _list(value.get(field, []), field, 100)
        if any(type(item) is not dict or type(item.get('cidr')) is not str
               or type(item.get('protocol')) is not str for item in items):
            raise _invalid(field, R.WRONG_TYPE)
        try:
            lists[field] = parse_ipv4_tcp_rules(json.dumps(items), 'Address grants')
        except (ValidationError, TypeError, ValueError):
            raise _invalid(field, R.BAD_FORMAT) from None
    if not any(lists.values()):
        raise _invalid('add', R.MISSING)
    if {_key(r) for r in lists['add']} & {_key(r) for r in lists['remove']}:
        raise _invalid('remove', R.CONFLICT)
    return lists


def _changes_connector_tools(value):
    from workspaces.mcp_tools import EFFECT_CLASSES, TOOL_NAME
    value = _object(value, ('operations', 'effects'), field='changes')
    operations = _distinct([_text(op, TOOL_NAME, 'operations')
                            for op in _list(value['operations'], 'operations', 256)], 'operations')
    effects = value['effects']
    if type(effects) is not dict:
        raise _invalid('effects', R.WRONG_TYPE)
    if set(effects) != set(operations):
        raise _invalid('effects', R.CONFLICT)
    for effect in effects.values():
        _choice(effect, EFFECT_CLASSES, 'effects')
    return {'operations': sorted(operations), 'effects': dict(sorted(effects.items()))}


def _changes_register_connector(value):
    from workspaces.connector_endpoint_registry import EndpointInvalid, normalized_label, normalized_origin
    value = _object(value, ('label', 'origin'), ('path', 'credential_mode', 'audience'), 'changes')
    try:
        # A private server stays on the Admin page, so this path takes HTTPS only.
        changes = {'label': normalized_label(value['label'])}
    except EndpointInvalid:
        raise _invalid('label', R.BAD_FORMAT) from None
    try:
        changes['origin'] = normalized_origin(value['origin'])
    except EndpointInvalid:
        raise _invalid('origin', R.BAD_FORMAT) from None
    path = value.get('path', '')
    if type(path) is not str or len(path) > 253:
        raise _invalid('path', R.BAD_FORMAT)
    return {**changes, 'path': path.strip(),
            'credential_mode': _choice(value.get('credential_mode', 'per-user'), ('per-user', 'none'), 'credential_mode'),
            'audience': _audience(value.get('audience', 'everyone'))}


def _changes_discover_connector_tools(value):
    return _object(value, (), (), 'changes')


def _changes_network_hosts(value):
    value = _object(value, ('list',), ('add', 'remove'), 'changes')
    _choice(value['list'], NETWORK_LISTS, 'list')
    lists = {field: sorted({_text(item.lower() if type(item) is str else item, _HOST, field)
                            for item in _list(value.get(field, []), field, 100)})
             for field in ('add', 'remove')}
    if not (lists['add'] or lists['remove']):
        raise _invalid('add', R.MISSING)
    if set(lists['add']) & set(lists['remove']):
        raise _invalid('remove', R.CONFLICT)
    return {'list': value['list'], **lists}


def _changes_skill_state(value):
    value = _object(value, ('state', 'reason'), field='changes')
    state = _choice(value['state'], ('published', 'retired'), 'state')
    return {'state': state, 'reason': _prose(value['reason'], 'reason', 500)}


def _changes_model_rate(value):
    value = _object(value, ('model', 'rates', 'reason'), field='changes')
    rates = value['rates']
    if rates is not None:
        rates = _object(rates, RATE_FIELDS, field='rates')
        rates = {field: _int(rates[field], field, 0, MAX_RATE) for field in RATE_FIELDS}
    return {'model': _text(value['model'], _MODEL_KEY, 'model'), 'rates': rates,
            'reason': _prose(value['reason'], 'reason', 500)}


def _changes_add_model(value):
    value = _object(value, ('provider', 'model', 'name', 'context_tokens', 'max_output_tokens'),
                    ('base_url', 'model_key'), 'changes')
    provider = _choice(value['provider'], MODEL_PROVIDERS, 'provider')
    name = _prose(value['name'], 'name', 64)
    if not name.isprintable():
        raise _invalid('name', R.BAD_FORMAT)
    from workspaces.model_endpoint import (ANTHROPIC_API_BASE, CONTEXT_TOKENS, OPENAI_API_BASE, OUTPUT_TOKENS,
                                         EndpointInvalid, anthropic_alias_refusal, normalized_base_url,
                                         normalized_model)
    base_url = None
    if provider in ('anthropic', 'openai'):
        canonical = ANTHROPIC_API_BASE if provider == 'anthropic' else OPENAI_API_BASE
        if 'base_url' in value and value['base_url'] != '':
            if type(value['base_url']) is not str:
                raise _invalid('base_url', R.WRONG_TYPE)
            try:
                normalized = normalized_base_url(value['base_url'], allow_path=provider == 'openai')
            except EndpointInvalid:
                raise _invalid('base_url', R.BAD_FORMAT) from None
            if normalized != canonical:
                raise _invalid('base_url', R.CONFLICT)
    else:
        raw_url = value.get('base_url', '')
        if type(raw_url) is not str:
            raise _invalid('base_url', R.WRONG_TYPE)
        if not raw_url.strip():
            raise _invalid('base_url', R.MISSING)
        try:
            base_url = normalized_base_url(raw_url, allow_path=provider == 'openai_compatible')
        except EndpointInvalid:
            raise _invalid('base_url', R.BAD_FORMAT) from None
        if provider == 'openai_compatible' and base_url == OPENAI_API_BASE:
            raise _invalid('base_url', R.CONFLICT)
    kind = 'openai' if provider == 'openai_compatible' else provider
    raw_model = value['model']
    if type(raw_model) is not str:
        raise _invalid('model', R.WRONG_TYPE)
    if raw_model != raw_model.strip():
        raise _invalid('model', R.BAD_FORMAT)
    try:
        model = normalized_model(kind, raw_model)
    except EndpointInvalid:
        raise _invalid('model', R.BAD_FORMAT) from None
    if kind == 'anthropic' and anthropic_alias_refusal(model) is not None:
        raise _invalid('model', R.NOT_ALLOWED_VALUE)
    model_key = None
    if 'model_key' in value and value['model_key'] != '':
        if type(value['model_key']) is not str:
            raise _invalid('model_key', R.WRONG_TYPE)
        if provider in ('ollama', 'llama-server'):
            raise _invalid('model_key', R.CONFLICT)
        model_key = _text(value['model_key'], _UUID, 'model_key')
    # A model's published limits can be larger than the platform uses. As the Models page does,
    # a larger value is lowered to the platform limit, never refused.
    context = _int(_at_most(value['context_tokens'], CONTEXT_TOKENS[1]), 'context_tokens', *CONTEXT_TOKENS)
    output = _int(_at_most(value['max_output_tokens'], OUTPUT_TOKENS[1]), 'max_output_tokens', *OUTPUT_TOKENS)
    if output >= context:
        raise _invalid('max_output_tokens', R.CONFLICT)
    changes = {'provider': provider, 'model': model, 'name': name.strip(),
               'context_tokens': context, 'max_output_tokens': output}
    if base_url is not None:
        changes['base_url'] = base_url
    if model_key is not None:
        changes['model_key'] = model_key
    return changes


def _changes_model_status(value):
    value = _object(value, ('enabled',), field='changes')
    if type(value['enabled']) is not bool:
        raise _invalid('enabled', R.WRONG_TYPE)
    return {'enabled': value['enabled']}


def _changes_model_tuning(value):
    from workspaces.model_endpoint import EFFORTS, OUTPUT_TOKENS
    value = _object(value, (), ('strict_tool_rules', 'check_ending', 'x_search', 'cache_warmup', 'reads_images',
                                'skill_list', 'effort', 'max_output_tokens'), 'changes')
    if not value:
        raise _invalid('strict_tool_rules', R.MISSING)
    changes = {}
    for field in ('strict_tool_rules', 'check_ending', 'x_search', 'cache_warmup', 'reads_images'):
        if field in value:
            if type(value[field]) is not bool:
                raise _invalid(field, R.WRONG_TYPE)
            changes[field] = value[field]
    if 'skill_list' in value:
        changes['skill_list'] = _choice(value['skill_list'], ('described', 'matches'), 'skill_list')
    if 'effort' in value:
        changes['effort'] = _choice(value['effort'], ('', *EFFORTS), 'effort')
    if 'max_output_tokens' in value:
        changes['max_output_tokens'] = _int(value['max_output_tokens'], 'max_output_tokens', *OUTPUT_TOKENS)
    return changes


def _changes_model_limits(value):
    from workspaces.model_endpoint import CONTEXT_TOKENS, OUTPUT_TOKENS
    value = _object(value, ('models',), (), 'changes')
    items = _list(value['models'], 'models', 50, 1)
    entries = []
    seen = set()
    for raw in items:
        item = _object(raw, ('endpoint', 'expected_revision'), ('context_tokens', 'max_output_tokens'), 'models')
        endpoint = _text(item['endpoint'], _UUID, 'endpoint')
        if endpoint in seen:
            raise _invalid('endpoint', R.DUPLICATE)
        seen.add(endpoint)
        expected_revision = _int(item['expected_revision'], 'expected_revision', 1, 2**31 - 1)
        if 'context_tokens' not in item and 'max_output_tokens' not in item:
            raise _invalid('context_tokens', R.MISSING)
        entry = {'endpoint': endpoint, 'expected_revision': expected_revision}
        if 'context_tokens' in item:
            entry['context_tokens'] = _int(item['context_tokens'], 'context_tokens', *CONTEXT_TOKENS)
        if 'max_output_tokens' in item:
            entry['max_output_tokens'] = _int(item['max_output_tokens'], 'max_output_tokens', *OUTPUT_TOKENS)
        if ('context_tokens' in entry and 'max_output_tokens' in entry
                and entry['max_output_tokens'] >= entry['context_tokens']):
            raise _invalid('max_output_tokens', R.CONFLICT)
        entries.append(entry)
    return {'models': entries}


def _changes_company_model(value):
    value = _object(value, ('transport',), ('local_model', 'endpoint'), 'changes')
    transport = _choice(value['transport'], TRANSPORTS, 'transport')
    local = value.get('local_model', '')
    endpoint = value.get('endpoint')
    if (transport == 'local') != (local != ''):
        raise _invalid('local_model', R.CONFLICT)
    if (transport == 'endpoint') != (endpoint is not None):
        raise _invalid('endpoint', R.MISSING if endpoint is None else R.CONFLICT)
    if local != '':
        _text(local, _MODEL_KEY, 'local_model')
    if endpoint is not None:
        _text(endpoint, _UUID, 'endpoint')
    return {'transport': transport, 'local_model': local, 'endpoint': endpoint}


_CHANGES_HANDLERS = {
    Action.CREATE_ANNOUNCEMENT: lambda value: _announcement(value, required=True),
    Action.EDIT_ANNOUNCEMENT: lambda value: _announcement(value, required=False),
    Action.CANCEL_ANNOUNCEMENT: _changes_announcement_reason,
    Action.END_ANNOUNCEMENT: _changes_announcement_reason,
    Action.REVOKE_INVITATION: _changes_revoke_invitation,
    Action.INVITE_MEMBERS: _changes_invite_members,
    Action.SET_GROUP_MODELS: _changes_group_models,
    Action.SET_MEMBER_STATUS: _changes_member_status,
    Action.SET_MEMBER_ROLES: _changes_member_roles,
    Action.SAVE_GROUP: _changes_save_group,
    Action.SET_CONNECTOR: _changes_access_toggle,
    Action.SET_PLUGIN: _changes_access_toggle,
    Action.SET_NETWORK_ADDRESSES: _changes_network_addresses,
    Action.SET_CONNECTOR_TOOLS: _changes_connector_tools,
    Action.REGISTER_CONNECTOR: _changes_register_connector,
    Action.DISCOVER_CONNECTOR_TOOLS: _changes_discover_connector_tools,
    Action.SET_NETWORK_HOSTS: _changes_network_hosts,
    Action.SET_SKILL_STATE: _changes_skill_state,
    Action.SET_MODEL_RATE: _changes_model_rate,
    Action.ADD_MODEL: _changes_add_model,
    Action.APPLY_MODEL_TUNING: _changes_model_tuning,
    Action.SET_MODEL_LIMITS: _changes_model_limits,
    Action.SET_MODEL_STATUS: _changes_model_status,
    Action.SET_COMPANY_MODEL: _changes_company_model,
}


def _changes(action, value):
    if action not in _OPEN_ACTIONS:
        return _kinds(action).changes(action, value)
    handler = _CHANGES_HANDLERS.get(action)
    if handler is None:
        raise AdminCommandError(Failure.UNKNOWN_OPERATION)
    return handler(value)


@dataclass(frozen=True)
class Call:
    """One validated call in canonical form."""
    operation: Operation
    arguments: dict

    @property
    def digest(self):
        return digest({'schema': SCHEMA_VERSION, 'operation': self.operation.value, 'arguments': self.arguments})


def checked_call(value):
    """Validate a closed `{schema, operation, arguments}` call before any
    disclosure or mutation. Identity fields are not part of any schema, so a
    forged actor, tenant, or role is an extra field and is refused."""
    value = _object(value, ('schema', 'operation', 'arguments'))
    if type(value['schema']) is not int:
        raise _invalid('schema', R.WRONG_TYPE)
    if value['schema'] != SCHEMA_VERSION:
        raise _invalid('schema', R.NOT_ALLOWED_VALUE)
    try:
        operation = Operation(value['operation'])
    except (ValueError, TypeError):
        raise AdminCommandError(Failure.UNKNOWN_OPERATION) from None
    arguments = value['arguments']
    if operation is Operation.RESULT:
        arguments = _object(arguments, ('proposal',), field='arguments')
        return Call(operation, {'proposal': _text(arguments['proposal'], _TOKEN, 'proposal')})
    if operation is Operation.PROPOSE:
        arguments = _object(arguments, ('action', 'changes'), ('target', 'expected_revision'), 'arguments')
        try:
            action = Action(arguments['action'])
        except (ValueError, TypeError):
            raise AdminCommandError(Failure.UNKNOWN_OPERATION) from None
        targeted = action in TARGETED
        revised = action not in UNREVISED
        if action not in OPTIONAL_TARGET and ('target' in arguments) != targeted:
            raise _invalid('target', R.MISSING if targeted else R.CONFLICT)
        if ('expected_revision' in arguments) != revised:
            raise _invalid('expected_revision', R.MISSING if revised else R.CONFLICT)
        canonical = {'action': action.value, 'changes': _changes(action, arguments['changes'])}
        if 'target' in arguments:
            canonical['target'] = _text(arguments['target'], _ID if action in NAMED_TARGET else _UUID, 'target')
        if action in EXACT_REVISION and type(arguments['expected_revision']) is not int:
            raise _invalid('expected_revision', R.MISSING if arguments['expected_revision'] is None else R.WRONG_TYPE)
        if revised:
            canonical['expected_revision'] = _revision(arguments['expected_revision'])
        return Call(operation, canonical)
    arguments = _object(arguments, ('kind',), ('target', 'filters', 'cursor', 'include_schemas'), 'arguments')
    try:
        kind = ReadKind(arguments['kind'])
    except (ValueError, TypeError):
        raise AdminCommandError(Failure.UNKNOWN_OPERATION) from None
    if operation is Operation.LIST:
        if kind not in LIST_KINDS:
            raise _invalid('kind', R.NOT_ALLOWED_VALUE)
        for field in ('target', 'include_schemas'):
            if field in arguments:
                raise _invalid(field, R.CONFLICT)
        if kind in REQUIRED_FILTERS and 'filters' not in arguments:
            raise _invalid(REQUIRED_FILTERS[kind], R.MISSING)
        if kind is ReadKind.ANNOUNCEMENTS and 'cursor' in arguments:
            # The list is bounded and says when it is truncated; it has no pages.
            raise _invalid('cursor', R.CONFLICT)
        canonical = {'kind': kind.value, 'filters': _filters(kind, arguments.get('filters', {}))}
        if 'cursor' in arguments:
            canonical['cursor'] = _text(arguments['cursor'], _TOKEN, 'cursor')
        return Call(operation, canonical)
    targeted = kind in INSPECT_TARGETS
    extras = {'cursor'} if kind in (ReadKind.CONNECTOR, ReadKind.NETWORK_POLICY) else set()
    if kind is ReadKind.CONNECTOR:
        extras.add('include_schemas')
    if kind not in INSPECT_KINDS:
        raise _invalid('kind', R.NOT_ALLOWED_VALUE)
    unexpected = sorted(set(arguments) - {'kind', 'target'} - extras)
    if unexpected:
        raise _invalid(unexpected[0], R.CONFLICT)
    if ('target' in arguments) != targeted:
        raise _invalid('target', R.MISSING if targeted else R.CONFLICT)
    canonical = {'kind': kind.value}
    if 'cursor' in arguments:
        canonical['cursor'] = _text(arguments['cursor'], _TOKEN, 'cursor')
    if 'include_schemas' in arguments:
        if type(arguments['include_schemas']) is not bool:
            raise _invalid('include_schemas', R.WRONG_TYPE)
        canonical['include_schemas'] = arguments['include_schemas']
    if targeted:
        canonical['target'] = _text(arguments['target'], INSPECT_TARGETS[kind], 'target')
    return Call(operation, canonical)


def read_clauses(kind):
    """The capability sets a read needs: the principal must hold at least one
    capability of each set."""
    return (READ_CAPABILITIES[kind], *ALSO_REQUIRED.get(kind, ()))


def admits(kind, held):
    """Whether these current capabilities admit a read kind."""
    return all(clause & held for clause in read_clauses(kind))


def required_clauses(call):
    """Each capability set of which the principal must currently hold at least one."""
    if call.operation is Operation.PROPOSE:
        return (frozenset({action_capability(Action(call.arguments['action']))}),)
    if call.operation is Operation.RESULT:
        return ()  # The proposal's own owner and capability are rechecked.
    kind = ReadKind(call.arguments['kind'])
    clauses = read_clauses(kind)
    if kind is ReadKind.WHO_HAS_ACCESS:
        # A model needs the model read; a connector, plugin, or skill needs the catalog read.
        resource = frozenset({C.MODELS if call.arguments['target'].startswith('model:') else C.CATALOG})
        clauses = (resource, *clauses[1:])
    return clauses


def required_capabilities(call):
    """The capabilities of which the principal must currently hold at least one,
    for the first capability set of the call."""
    clauses = required_clauses(call)
    return clauses[0] if clauses else frozenset()


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


class AdminPrincipal(Protocol):
    """The trusted administrative actor. Only a trusted adapter constructs it,
    from the signed-in session; the model and the client never supply any of
    these fields."""
    membership_id: str
    organization_id: str
    role_revision: int
    adapter: Adapter

    def current_capabilities(self) -> frozenset: ...


def authorize(principal, call):
    """Refuse a call the principal's current capabilities do not admit."""
    clauses = required_clauses(call)
    held = principal.current_capabilities() if clauses else frozenset()
    for required in clauses:
        if required & held:
            continue
        if required == ADMIN_CAPABILITIES:
            # No administrative capability at all: the authority changed or was never there.
            raise AdminCommandError(Failure.NOT_PERMITTED, reason=Reason.AUTHORITY_CHANGED)
        # The labels of the capabilities that would admit the call, never the caller's input.
        raise AdminCommandError(Failure.NOT_PERMITTED, reason=Reason.MISSING_CAPABILITY, capabilities=required)
    return call


@dataclass(frozen=True)
class AdminRoundGrant:
    """ADR 0015 amendment 2026-10-12: the closed authority for one
    administrative model round. The administrative round service resolves the
    company's model key only for a current grant from the control plane's uid;
    the grant names no workspace or dispatch."""
    company: str
    membership: str
    role_revision: int
    selection_revision: int
    task: str
    round: int
    reserve_micro_usd: int
    expires_at: int
    # docs/editions.md: the further fields that the hooks of an extension give (tenancy.admin_round_client.grant_fields),
    # {wire name: wire value}, which the grant carries unread. The open edition has none, so its grant
    # has no further field on the wire.
    further: dict | None = None
    # The company's own price of the selected model ({rate field: micro-USD per million tokens}), or None when the
    # company has no price for it. An extension price part may supply default rates; otherwise the round is
    # unpriced. A grant without a price leaves it off the wire.
    rates: dict | None = None


class AdminModelRound(Protocol):
    """One administrative model round. It raises AdminCommandError with
    BUDGET, UNAVAILABLE, or NOT_PERMITTED and never returns partial output.
    `context` is the closed `{instructions, messages, tools}` model context."""

    def round(self, grant: AdminRoundGrant, context: dict) -> dict: ...
