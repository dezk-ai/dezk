"""ADR 0163: company controls, read for each node document and set one at a time.

Security administrators read the settings rows and set each control through a signed preview.
An extension part (:func:`presets`) may supply additional preset snapshots and applications; without one,
preset preview and application refuse.

All reads and writes use a trusted member selected by the Django session.
A signed preview is a concurrency check, not authorization. These are
application guards; existing publication and broker boundaries remain in use.
"""
import hashlib
import json
from copy import deepcopy
from datetime import timedelta

from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction

from publication.models import AuthorityRecord
from publication.services import reserve_authority_change
from .capability_contract import Capability as C
from .edition_features import enabled as feature_enabled
from .models import Membership, Organization, RegulatedProfileRevision
from .security_control_contract import (DEFAULTS, LABELS, NETWORK_MODES, STANDARD_ONLY_LATER, WRITES, legacy_controls,
                                        valid_controls, meets, with_later_defaults)

MAX_BYTES = 64 * 1024
SALT = 'security-settings-preview-v1'
# docs/editions.md decision 2f: where the edition does not offer the public link controls, public links are always
# allowed and a public app visit never wakes a computer. The Security page leaves both out and a write refuses.
OPEN_SHARING = {'public_links': True, 'public_app_wake': False}
SHARING_REFUSAL = 'The public link controls are not offered in this edition.'


def sharing_offered():
    """Whether this edition offers the public link controls (the ``sharing_controls`` feature group)."""
    return feature_enabled('sharing_controls')


# Where the edition does not offer public link controls, a public link expires after 7 days.
# An application guard, not a security boundary.
OPEN_LINK_LIFE = timedelta(days=7)


def public_link_life():
    """The longest life of a public link in this edition, or None for no limit."""
    return None if sharing_offered() else OPEN_LINK_LIFE


def shown(key):
    """Whether the Security page and the admin read show the control ``key`` in this edition: a control without a
    label in this edition (``security_control_contract.LABELS``) does not show, and a profile that names it refuses."""
    return key in LABELS and (key not in OPEN_SHARING or sharing_offered())


def _latest(organization_id):
    return RegulatedProfileRevision.objects.filter(organization_id=organization_id).order_by('-revision').first()


def needs_profile(row):
    """Whether a stored row lacks a Standard-only later control."""
    return row is not None and type(row.controls) is dict and bool(STANDARD_ONLY_LATER - set(row.controls))


def standard_before(row):
    """ADR 0163 amendment 2026-10-25: whether a stored row that lacks a Standard-only later control reads that
    control on. The presets part of an extension answers from the preset applied at or before the row. An edition
    without the part cannot read an applied preset, so the row reads the control off (it fails closed)."""
    from workspaces.extensions import provided
    found = provided('control_profiles')
    return False if found is None else found.profiles.standard_before(row)


def row_controls(row):
    """A row's stored controls; a control added after the row reads its default.

    ADR 0163 amendment 2026-10-25: only a row that lacks a Standard-only later
    control reads whether its applied profile is the built-in Standard.
    """
    if row is None or row.controls is None:
        values = legacy_controls(row)
    else:
        if not valid_controls(row.controls):
            raise ValueError('Company security settings are invalid.')
        values = dict(with_later_defaults(row.controls, standard=standard_before(row) if needs_profile(row) else True))
    return values if sharing_offered() else {**values, **OPEN_SHARING}


def settings_for(organization_id, *, since=None):
    """Independent settings; historical restrictions remain on in-flight work."""
    current = _latest(organization_id)
    values = row_controls(current)
    if since is not None:
        rows = RegulatedProfileRevision.objects.filter(organization_id=organization_id)
        start = rows.filter(created_at__lte=since).order_by('-revision').first()
        for row in [start, *rows.filter(created_at__gt=since)]:
            old = row_controls(row)
            for key in DEFAULTS:
                if key == 'connector_writes':
                    values[key] = min((values[key], old[key]), key=WRITES.index)
                elif key in ('automated_review', 'safe_plugins_only', 'mcp_read_only_review'):
                    values[key] = values[key] or old[key]
                else:
                    values[key] = values[key] and old[key]
    return values


def _actor(member, *, lock=False):
    query = Membership.objects.select_related('organization', 'user')
    if lock:
        Organization.objects.select_for_update().get(pk=member.organization_id)
        query = query.select_for_update()
    actor = query.filter(pk=member.pk, organization_id=member.organization_id, status=Membership.Status.ACTIVE).first()
    if actor is None or not actor.has_capability(C.SECURITY):
        raise ValidationError('Only a security administrator can change or check company security settings.')
    return actor


def _pairs(items):
    value = {}
    for key, item in items:
        if key in value:
            raise ValueError('Duplicate JSON field.')
        value[key] = item
    return value


def document(value):
    """Bounded, closed JSON; unknown fields never become model attributes."""
    if type(value) is str:
        if len(value.encode('utf-8')) > MAX_BYTES:
            raise ValidationError('Keep the profile JSON to 64 KiB or less.')
        try:
            value = json.loads(value, object_pairs_hook=_pairs)
        except (ValueError, RecursionError):
            raise ValidationError('Use valid JSON with no duplicate fields.') from None
    try:
        if len(json.dumps(value, allow_nan=False).encode()) > MAX_BYTES:
            raise ValueError
    except (TypeError, ValueError, RecursionError):
        raise ValidationError('Use a JSON profile of 64 KiB or less.') from None
    if (type(value) is not dict or set(value) != {'schema', 'name', 'description', 'version', 'settings'}
            or type(value['schema']) is not int or value['schema'] != 1
            or type(value['version']) is not int or not 1 <= value['version'] <= 2147483647
            or type(value['name']) is not str or not value['name'].strip() or len(value['name']) > 100
            or type(value['description']) is not str or len(value['description']) > 1000
            or type(value['settings']) is not dict or not value['settings']
            # A public link control has no label where the edition does not offer it; a change of it then refuses
            # with its own reason (_validate_ready).
            or not set(value['settings']) <= set(LABELS) | set(OPEN_SHARING)):
        raise ValidationError('Use schema 1 with a name, description, positive version, and supported settings.')
    for key, item in value['settings'].items():
        allowed = NETWORK_MODES if key == 'network_mode' else WRITES if key == 'connector_writes' else None
        if (allowed is not None and (type(item) is not str or item not in allowed)) or (allowed is None and type(item) is not bool):
            raise ValidationError(f'Invalid value for {LABELS.get(key, key)}.')
    return deepcopy(value)


def _current(member):
    from .hostname_policy import current_hostname_policy
    row = _latest(member.organization_id)
    policy = current_hostname_policy(member.organization)
    controls = row_controls(row)
    return row, policy, {**controls, 'network_mode': policy.mode if policy else None}


def _stamp(member):
    from .company_control_guards import _review_model_ready
    row, policy, values = _current(member)
    # The full settings and policy contents also detect unsupported direct edits.
    network = None if policy is None else {key: getattr(policy, key) for key in (
        'revision', 'mode', 'company_defaults', 'company_restrictions', 'company_locks', 'team_grants',
        'company_address_grants', 'company_address_restrictions', 'company_address_locks', 'team_address_grants')}
    return hashlib.sha256(json.dumps({'values': values, 'revision': row.revision if row else None,
                                     'network': network, 'review_ready': _review_model_ready(member.organization)},
                                    sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _validate_ready(member, desired):
    from .hostname_policy import served_modes
    from .company_control_guards import _review_model_ready
    if not sharing_offered() and any(key in desired and desired[key] != value for key, value in OPEN_SHARING.items()):
        raise ValidationError(SHARING_REFUSAL)
    if desired.get('automated_review') and not _review_model_ready(member.organization):
        raise ValidationError('Select a company review model on the Groups tab before requiring automated review.')
    if 'network_mode' in desired:
        served = served_modes()
        if served is not None and desired['network_mode'] not in served:
            raise ValidationError('This network default rule is not supported by this deployment.')
    _, policy, _ = _current(member)
    from .company_control_guards import package_index_hosts
    if desired.get('package_installation') is False and policy is not None:
        found = package_index_hosts(policy.company_defaults, policy.team_grants)
        if found:
            raise ValidationError('Remove package index grants in Network before disabling package installation: '
                                  + ', '.join(found[:5]) + '.')


@transaction.atomic
def preview(member, value, *, settings_only=False):
    if not settings_only:
        presets(required=True)
    actor = _actor(member, lock=True)
    profile = document(value)
    _validate_ready(actor, profile['settings'])
    _, _, values = _current(actor)
    changes = [{'key': key, 'label': LABELS[key], 'before': values[key], 'after': item}
               for key, item in profile['settings'].items() if values[key] != item]
    token = signing.dumps({'company': str(actor.organization_id), 'actor': str(actor.pk),
                           'stamp': _stamp(actor), 'document': profile, 'settings_only': settings_only}, salt=SALT, compress=True)
    return {'token': token, 'name': profile['name'], 'version': profile['version'], 'changes': changes,
            'settings_only': settings_only}


@transaction.atomic
def apply(member, token, reason):
    from .audit_sink import composed, records, reserve_then_record
    composer = records()
    actor = _actor(member, lock=True)
    if type(token) is not str or len(token) > MAX_BYTES * 2:
        raise ValidationError('Preview the change again.')
    try:
        proposed = signing.loads(token, salt=SALT, max_age=900)
    except signing.BadSignature:
        raise ValidationError('The preview expired or is invalid. Preview the change again.') from None
    if (proposed.get('company') != str(actor.organization_id) or proposed.get('actor') != str(actor.pk)
            or proposed.get('stamp') != _stamp(actor)):
        raise ValidationError('Security settings changed. Preview the change again.')
    profile = document(proposed['document'])
    # Recording a preset application requires an extension part; refuse before any effect.
    profiles = None if proposed['settings_only'] else presets(required=True).profiles
    # Audit 17 (P2H-12): the controls.changed guard refuses here, before the audit reservation.
    from workspaces.extensions import check_guard
    check_guard('controls.changed', 'notify')
    _validate_ready(actor, profile['settings'])
    from .company_control_guards import _reason, _record_running_computers
    reason = _reason(reason)
    previous, policy, before = _current(actor)
    controls = {**{key: before[key] for key in DEFAULTS},
                **{key: item for key, item in profile['settings'].items() if key in DEFAULTS}}
    fields = {'tenant': str(actor.organization_id), 'member': str(actor.pk),
              'settings_only': bool(proposed['settings_only']), 'profile': profile['name'], 'revision': None}
    audit = composed('controls.apply', fields, composer)
    reserve_then_record(audit)
    restriction = any(not meets(key, before[key], item) for key, item in controls.items())
    record = reserve_authority_change(organization_id=actor.organization_id,
        kind=AuthorityRecord.Kind.RESTRICTION if restriction else AuthorityRecord.Kind.MARKER,
        payload={'schema': 1, 'operation': 'security-settings', 'actor': str(actor.pk),
                 'previous_revision': previous.revision if previous else None, 'controls': controls})
    # `state` stays a compatibility column for ADR 0157 readers: any value other
    # than DEFAULTS, such as web search turned off (ADR 0080, 2026-10-25), writes 'on'.
    row = RegulatedProfileRevision.objects.create(organization=actor.organization, revision=record.revision,
        state='off' if controls == DEFAULTS else 'on', controls=controls, created_by=actor, reason=reason,
        **{key: controls[key] for key in ('browser', 'desktop', 'tunnels', 'connector_writes', 'automated_review')})
    if 'network_mode' in profile['settings'] and before['network_mode'] != profile['settings']['network_mode']:
        from .hostname_policy import create_hostname_policy
        policy_fields = ('company_defaults', 'company_restrictions', 'company_locks', 'team_grants',
                         'company_address_grants', 'company_address_restrictions', 'company_address_locks',
                         'team_address_grants')
        candidate = {key: getattr(policy, key) if policy is not None else ({} if key in ('team_grants', 'team_address_grants') else [])
                     for key in policy_fields}
        create_hostname_policy(actor, mode=profile['settings']['network_mode'], **candidate)
    if restriction:
        _record_running_computers(row)
    # docs/editions.md decision 2f: an extension that offers the public link controls acts when they change.
    from workspaces.extensions import provided
    if (links := provided('link_effects')) is not None:
        links.changed(actor.organization_id, before, controls, str(actor.pk))
    # docs/editions.md: an extension acts on the changed controls; the open edition has no such step. A tree with
    # extensions that lacks its hook refuses the change (audit 17 P2H-12). ``restricting`` is the saved revision
    # when the change restricts, else None.
    from workspaces.extensions import required_run
    required_run('controls.changed', organization_id=actor.organization_id, before=before, controls=controls,
                 restricting=row if restriction else None)
    # The outcome that follows the commit names the saved revision.
    audit.update(composed('controls.apply', {**fields, 'revision': row.revision}, composer))
    if profiles is not None:
        profiles.record_application(actor, row, profile)
    return row


def controls_snapshot(member):
    """The Security page's controls card where the edition offers no presets: each control and the
    runtime status, without the presets, the applied preset and its check. Nothing here is a credential."""
    from .company_control_guards import runtime_view
    actor = _actor(member)
    row, _, values = _current(actor)
    return {'available': True, 'revision': row.revision if row else None,
            'values': {key: value for key, value in values.items() if shown(key)},
            'fields': [{'key': key, 'label': LABELS[key], 'value': values[key]} for key in DEFAULTS if shown(key)],
            'runtime': {'status': 'not verified', 'note': 'Settings checks do not confirm that every computer has applied the change.',
                        **runtime_view(actor.organization_id)}}


def presets(*, required=False):
    """The presets part of an extension, or None when none is offered. With ``required``, raises ValidationError."""
    from workspaces.extensions import provided
    found = provided('control_profiles')
    if found is not None and not found.offered():
        found = None
    if found is None and required:
        from .edition_text import text
        raise ValidationError(text('controls.presets_refused'))
    return found


def security_snapshot(member):
    """The controls card data of the Security page: with the presets and their check where they are offered."""
    found = presets()
    return controls_snapshot(member) if found is None else found.profiles.snapshot(member)
