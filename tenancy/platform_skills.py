"""Operator-curated, profile-qualified platform skill revisions (ADR 0124).

The scan is a candidate gate. A named operator publishes a revision; only an extension retires one. The
evidence of a synthetic test that a revision may carry is checked here; only an
extension records it (docs/editions.md). This is an application guard, not a security
boundary or a guarantee about model output.
"""
from workspaces.skill_catalog_contract import OPEN_PLATFORM_STATES, catalog_size_problem, read_only_skills
import re
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction

from workspaces.errors import ProviderDenied
from workspaces.skill_store import bundle_digest, checked_bundle
from .models import PlatformSkill
from .operator_actions import checked_reason, operator_account, operator_history

# The platform skill states of the open edition; the part read_only_skills may add read-only states.
OPEN_STATES = OPEN_PLATFORM_STATES

PROFILE = re.compile(r'[a-z0-9][a-z0-9_.:-]{0,99}\Z')
SHA256 = re.compile(r'[0-9a-f]{64}\Z')
PER_PLATFORM = 256
MAX_VERIFICATIONS = 8
EVIDENCE_FIELDS = {'profile', 'guest_image', 'tool_contract', 'bundle_digest', 'report_sha256', 'scenario',
                   'required_executables', 'required_packages', 'network', 'permissions',
                   'model_families', 'limitations', 'tester', 'result', 'checked_at'}


def _terms(value):
    return (type(value) is list and len(value) <= 16
            and all(type(item) is str and 1 <= len(item) <= 80 and item == item.strip() for item in value))


def known_models():
    """Exact model ids a verification may name: the families' members. ADR 0200
    removed the platform's pinned local models."""
    from workspaces.model_family import MEMBERS
    return {model for members in MEMBERS.values() for model in members}


def checked_models(models):
    """A new verification names exact models, never a family or presentation revision
    such as claude-sonnet-r8, which changes when the platform's presentation does."""
    unknown = sorted(set(models) - known_models()) if type(models) is list else ['?']
    if unknown:
        raise ValidationError(
            'Tested models must be exact model ids, such as ' + ', '.join(sorted(known_models())[:4])
            + f'; unknown: {", ".join(unknown)[:200]}.')
    return models


def checked_evidence(value):
    if (type(value) is not dict or set(value) != EVIDENCE_FIELDS
            or type(value['profile']) is not str or not PROFILE.fullmatch(value['profile'])
            or type(value['report_sha256']) is not str or not SHA256.fullmatch(value['report_sha256'])
            or type(value['bundle_digest']) is not str or not SHA256.fullmatch(value['bundle_digest'])
            or type(value['scenario']) is not str or not 1 <= len(value['scenario']) <= 200
            or any(type(value[key]) is not str or not 1 <= len(value[key]) <= 128
                   for key in ('guest_image', 'tool_contract', 'network', 'limitations', 'tester'))
            or any(not _terms(value[key]) for key in
                   ('required_executables', 'required_packages', 'permissions', 'model_families'))
            or value['result'] != 'passed' or type(value['checked_at']) is not str
            or not 1 <= len(value['checked_at']) <= 40):
        raise ValidationError('Invalid skill verification evidence.')


_evidence = checked_evidence


def validate_platform_skill(record):
    try:
        bundle = checked_bundle({key: getattr(record, key) for key in
                                 ('name', 'description', 'identifier', 'source', 'trust_level', 'scan_verdict', 'files')})
    except ProviderDenied as exc:
        raise ValidationError(str(exc)) from None
    if record.source == 'company' or record.identifier.startswith('company:'):
        raise ValidationError('Tenant-authored skills cannot enter the platform catalog.')
    if record.digest != bundle_digest(bundle['files']):
        raise ValidationError('The platform skill digest does not match its files.')
    if type(record.verification) is not list or len(record.verification) > MAX_VERIFICATIONS:
        raise ValidationError('Invalid skill verification evidence.')
    for item in record.verification:
        _evidence(item)
        if item['bundle_digest'] != record.digest:
            raise ValidationError('Skill verification does not match its files.')
    # Note: a read-only state of the part read_only_skills has its own check; the open edition has none.
    if record.state not in OPEN_STATES:
        part = read_only_skills()
        if part is None or record.state not in part.STATES:
            raise ValidationError('This platform skill state is not offered in this edition.')
        part.check_record(record)
        return
    # The operator's acceptance publishes; synthetic-test evidence is optional.
    if record.state != PlatformSkill.State.CANDIDATE and record.scan_verdict != 'safe':
        raise ValidationError('This revision needs a safe scan.')


def record_action(operator, reason, action, record, *, history):
    history(action=action, organization=None, operator=operator, reason=reason,
            detail={'skill': record.name, 'revision': record.revision, 'digest': record.digest, 'state': record.state})


_record_action = record_action


def create_candidate(*, operator, reason, bundle):
    user = operator_account(operator)
    reason = checked_reason(reason)
    try:
        clean = checked_bundle({key: value for key, value in bundle.items() if key != 'omitted'})
    except (AttributeError, ProviderDenied) as exc:
        raise ValidationError(str(exc)) from None
    if problem := catalog_size_problem(clean['name'], clean['description'], clean['files']):
        raise ValidationError(problem)
    history = operator_history()
    with transaction.atomic():
        current = PlatformSkill.objects.select_for_update().filter(name=clean['name']).order_by('-revision').first()
        if current is None and PlatformSkill.objects.values('name').distinct().count() >= PER_PLATFORM:
            raise ValidationError(f'The platform catalog holds at most {PER_PLATFORM} names.')
        record = PlatformSkill(name=clean['name'], revision=1 if current is None else current.revision + 1,
                               description=clean['description'], identifier=clean['identifier'], source=clean['source'],
                               trust_level=clean['trust_level'], scan_verdict=clean['scan_verdict'],
                               files=clean['files'], digest=bundle_digest(clean['files']), created_by=user)
        record.save()
        _record_action(operator, reason, 'platform_skill.candidate', record, history=history)
    return record


def publish(*, operator, reason, skill_id):
    return _transition(operator=operator, reason=reason, skill_id=skill_id,
                       before=(PlatformSkill.State.CANDIDATE, PlatformSkill.State.VERIFIED),
                       after=PlatformSkill.State.PUBLISHED)


def transition_skill(*, operator, reason, skill_id, before, after):
    operator_account(operator)
    reason = checked_reason(reason)
    try:
        skill_id = UUID(str(skill_id))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError('Choose a listed skill revision.') from None
    history = operator_history()
    with transaction.atomic():
        states = before if isinstance(before, tuple) else (before,)
        record = PlatformSkill.objects.select_for_update().filter(pk=skill_id, state__in=states).first()
        if record is None:
            raise ValidationError('That skill revision cannot make this transition.')
        record.state = after
        record.save(update_fields=['state'])
        _record_action(operator, reason, f'platform_skill.{after}', record, history=history)
    return record


_transition = transition_skill
