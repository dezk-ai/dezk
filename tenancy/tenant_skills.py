"""Tenant skill candidates and verification, isolated from legacy delivery.

These are application guards. No curated tenant entry reaches a run until the
published catalog and explicit bot selection seam is installed and cut over.
"""
import re
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import router, transaction
from django.utils import timezone

from workspaces.errors import ProviderDenied
from workspaces.skill_catalog_contract import catalog_size_problem
from workspaces.skill_store import bundle_digest, checked_bundle
from .catalog_access import require_catalog_administrator
from .models import PlatformSkill, TenantSkillAction, TenantSkillRevision, everyone_audience
from .platform_skills import MAX_VERIFICATIONS, _evidence, checked_models

SHA256 = re.compile(r'[0-9a-f]{64}\Z')
PER_TENANT = 64
# Curated rows keep historical provenance without a retired source table.
# Supported authoring never stages a new old-library revision (ADR 0125).
SOURCES = {'platform', 'hermes', 'legacy', 'tenant'}


def _administrator(member):
    require_catalog_administrator(member, 'The skill library requires a Company administrator.')


def _reason(value):
    if type(value) is not str or not 1 <= len(value.strip()) <= 500:
        raise ValidationError('A reason of 1 to 500 characters is required.')
    return value.strip()


def _action(member, record, action, reason):
    if action in (TenantSkillRevision.State.PUBLISHED, TenantSkillRevision.State.RETIRED):
        # ADR 0295: publishing a company skill to its audience, and retiring it, reserve their records
        # in the change's transaction; a refused reservation refuses the change.
        from . import audit_sink
        audit_sink.reserve_then_record(audit_sink.composed(
            'skills.publish' if action == TenantSkillRevision.State.PUBLISHED else 'skills.retire', {
                'tenant': str(member.organization_id), 'member': str(member.pk), 'skill': str(record.pk),
                'revision': record.revision, 'digest': record.digest}, audit_sink.records()))
    TenantSkillAction.objects.create(organization_id=member.organization_id, actor=member, skill=record,
                                     action=action, reason=reason,
                                     detail={'name': record.name, 'revision': record.revision,
                                             'digest': record.digest, 'state': record.state})


def validate_legacy_source(record, *, database=None, stored=None, force_insert=False):
    """Guard normal validation and save hooks, not bulk or raw database writes."""
    if record.source_scope != 'legacy':
        return
    if stored is None:
        stored = getattr(record, '_legacy_source_stored', None)
    if stored is None:
        database = database or record._state.db or router.db_for_write(type(record), instance=record)
        stored = bool(record.pk) and type(record).objects.using(database).filter(pk=record.pk).exists()
    if not stored or force_insert:
        raise ValidationError('Legacy skill sources are retired.')


def validate_tenant_skill(record):
    try:
        bundle = checked_bundle({'name': record.name, 'description': record.description, 'identifier': record.identifier,
                                 'source': record.source, 'trust_level': record.trust_level,
                                 'scan_verdict': record.scan_verdict, 'files': record.files})
    except Exception as exc:  # ProviderDenied carries the reason; the page shows it
        raise ValidationError(str(exc)) from None
    if record.digest != bundle_digest(bundle['files']):
        raise ValidationError('The skill digest does not match its files.')
    audience = record.audience
    if audience != everyone_audience():
        from .teams import audience_team_ids, carried_audience
        record.audience = audience_team_ids(record.organization_id, audience,
                                            carried=carried_audience(type(record), record, 'name'))

    if (record.source_scope not in SOURCES or type(record.source_id) is not str
            or not record.source_id or len(record.source_id) > 256
            or type(record.source_digest) is not str or not SHA256.fullmatch(record.source_digest)):
        raise ValidationError('Invalid tenant skill provenance.')
    validate_legacy_source(record)
    if type(record.verification) is not list or len(record.verification) > MAX_VERIFICATIONS:
        raise ValidationError('Invalid tenant skill verification.')
    for item in record.verification:
        _evidence(item)
        if item['bundle_digest'] != record.digest:
            raise ValidationError('Skill verification does not match its files.')
    # The administrator's acceptance publishes; synthetic-test evidence is optional.
    if record.state != TenantSkillRevision.State.CANDIDATE and record.scan_verdict != 'safe':
        raise ValidationError('Publication needs a safe scan.')


def _source(member, source):
    _administrator(member)
    if isinstance(source, PlatformSkill):
        if source.state != PlatformSkill.State.PUBLISHED:
            raise ValidationError('Choose a published platform skill.')
        return 'platform', str(source.pk), source
    raise ValidationError('Choose a listed skill.')


def stage_from_source(member, source, *, audience=None, reason):
    """Copy one exact source revision into this tenant's candidate catalog.

    The copied files stay immutable.
    """
    source_scope, source_id, source = _source(member, source)
    reason = _reason(reason)
    if audience is None:
        audience = everyone_audience()
    if audience != everyone_audience() and (type(audience) is not list or not audience):
        raise ValidationError('Choose everyone or at least one active team.')
    with transaction.atomic():
        current = TenantSkillRevision.objects.select_for_update().filter(
            organization_id=member.organization_id, name=source.name).order_by('-revision').first()
        if current is None and TenantSkillRevision.objects.filter(organization_id=member.organization_id).values(
                'name').distinct().count() >= PER_TENANT:
            raise ValidationError(f'The curated library holds at most {PER_TENANT} names.')
        record = TenantSkillRevision(
            organization=member.organization, name=source.name,
            revision=1 if current is None else current.revision + 1,
            description=source.description, identifier=source.identifier, source=source.source,
            trust_level=source.trust_level, scan_verdict=source.scan_verdict,
            digest=bundle_digest(source.files), files=dict(source.files), audience=audience,
            source_scope=source_scope, source_id=source_id, source_digest=source.digest,
            created_by=member)
        record.save()
        _action(member, record, 'stage', reason)
    return record


def bundle_files(skill_md, files=None, preload=''):
    """ADR 0130: SKILL.md, the administrator's supporting files, and the ADR
    0119 tool-preload sidecar built from the preload field, as one bundle.
    SKILL.md and the sidecar come only from their own fields."""
    from workspaces.tool_preload import SIDECAR
    from .skill_preload import preload_sidecar
    extra = dict(files or {})
    if any(type(path) is not str or type(text) is not str for path, text in extra.items()):
        raise ValidationError('Supporting files must be text.')
    if 'SKILL.md' in extra or SIDECAR in extra:
        raise ValidationError(f'SKILL.md and {SIDECAR} come from their own fields, not supporting files.')
    sidecar = preload_sidecar(preload if isinstance(preload, str) else '')
    return {'SKILL.md': skill_md, **extra, **({SIDECAR: sidecar} if sidecar else {})}


def create_candidate_from_text(member, *, name, description, skill_md, audience, reason, scanner,
                               files=None, preload=''):
    """Stage tenant-authored text, with its supporting files and preload list,
    as a candidate, never as an effective skill. The scanner reads every file
    and the digest covers the whole bundle (ADR 0130)."""
    _administrator(member)
    reason = _reason(reason)
    if not callable(scanner):
        raise ValidationError('The skill scanner is unavailable.')
    bundle = bundle_files(skill_md, files, preload)
    from workspaces.skill_frontmatter import SkillFormatError, checked_skill_md, description_of
    try:
        checked_skill_md(bundle['SKILL.md'], name=name)
    except SkillFormatError as exc:
        raise ValidationError(str(exc)) from None
    # An empty description field takes the SKILL.md description, within the 1024-byte field.
    description = description.strip() if isinstance(description, str) else description
    if description == '':
        description = description_of(bundle['SKILL.md']).encode('utf-8')[:1024].decode('utf-8', 'ignore')
        if not description:
            raise ValidationError('Add a description, in the form or in the SKILL.md frontmatter.')
    try:
        clean = checked_bundle({'name': name, 'description': description,
                                'identifier': 'company:' + name, 'source': 'company',
                                'trust_level': 'community', 'scan_verdict': 'pending',
                                'files': bundle})
        if problem := catalog_size_problem(clean['name'], clean['description'], clean['files']):
            raise ValidationError(problem)
        verdict = scanner(clean['name'], clean['files'])
    except ProviderDenied as exc:
        raise ValidationError(str(exc)) from None
    if (not isinstance(verdict, dict) or set(verdict) != {'scan_verdict', 'trust_level'}
            or any(type(verdict[key]) is not str for key in verdict)):
        raise ValidationError('The skill scanner returned an invalid result.')
    digest = bundle_digest(clean['files'])
    with transaction.atomic():
        current = TenantSkillRevision.objects.select_for_update().filter(
            organization_id=member.organization_id, name=clean['name']).order_by('-revision').first()
        if current is None and TenantSkillRevision.objects.filter(organization_id=member.organization_id).values(
                'name').distinct().count() >= PER_TENANT:
            raise ValidationError(f'The curated library holds at most {PER_TENANT} names.')
        record = TenantSkillRevision(
            organization=member.organization, name=clean['name'],
            revision=1 if current is None else current.revision + 1,
            description=clean['description'], identifier=clean['identifier'], source=clean['source'],
            trust_level=verdict['trust_level'], scan_verdict=verdict['scan_verdict'],
            digest=digest, files=clean['files'], audience=audience,
            source_scope='tenant', source_id=clean['identifier'], source_digest=digest,
            created_by=member)
        record.save()
        _action(member, record, 'stage', reason)
    return record


def _record(member, skill_id, states):
    _administrator(member)
    try:
        identifier = UUID(str(skill_id))
    except (TypeError, ValueError, AttributeError):
        raise ValidationError('Choose a listed skill revision.') from None
    record = TenantSkillRevision.objects.select_for_update().filter(
        pk=identifier, organization_id=member.organization_id, state__in=states).first()
    if record is None:
        raise ValidationError('Choose a listed skill revision.')
    return record


def verify(member, skill_id, *, reason, profile, report_sha256, scenario, guest_image,
           tool_contract, required_executables, required_packages, network,
           permissions, model_families, limitations):
    reason = _reason(reason)
    checked_models(model_families)
    with transaction.atomic():
        record = _record(member, skill_id, (TenantSkillRevision.State.CANDIDATE,
                                            TenantSkillRevision.State.VERIFIED))
        if record.scan_verdict != 'safe':
            raise ValidationError('A safe scan is required before verification.')
        evidence = {'profile': profile, 'guest_image': guest_image, 'tool_contract': tool_contract,
                    'bundle_digest': record.digest, 'report_sha256': report_sha256, 'scenario': scenario,
                    'required_executables': required_executables, 'required_packages': required_packages,
                    'network': network, 'permissions': permissions, 'model_families': model_families,
                    'limitations': limitations, 'tester': member.user.get_username(), 'result': 'passed',
                    'checked_at': timezone.now().isoformat()}
        _evidence(evidence)
        if len(record.verification) >= MAX_VERIFICATIONS or any(
                item['profile'] == profile for item in record.verification):
            raise ValidationError('That profile is already verified or the evidence limit was reached.')
        record.verification = [*record.verification, evidence]
        record.state = TenantSkillRevision.State.VERIFIED
        record.save(update_fields=['verification', 'state'])
        _action(member, record, 'verify', reason)
    return record


def publish(member, skill_id, *, reason):
    return _transition(member, skill_id, (TenantSkillRevision.State.CANDIDATE, TenantSkillRevision.State.VERIFIED),
                       TenantSkillRevision.State.PUBLISHED, reason)


def retire(member, skill_id, *, reason):
    return _transition(member, skill_id, TenantSkillRevision.State.PUBLISHED,
                       TenantSkillRevision.State.RETIRED, reason)


def _transition(member, skill_id, before, after, reason):
    reason = _reason(reason)
    with transaction.atomic():
        record = _record(member, skill_id, before if isinstance(before, tuple) else (before,))
        if after == TenantSkillRevision.State.PUBLISHED and record.scan_verdict != 'safe':
            raise ValidationError('Publication needs a safe scan.')
        record.state = after
        record.save(update_fields=['state'])
        _action(member, record, after, reason)
    return record


def published_for_subject(member, files=True):
    """Only the member's current eligible published tenant revisions.

    With files=False the rows leave out their file contents; a row loads them only when it is read.
    """
    from .connector_endpoints import active_team_ids
    if member is None or member.status != member.Status.ACTIVE:
        return []
    teams = set(active_team_ids(member))
    rows = TenantSkillRevision.objects.filter(
        organization_id=member.organization_id, state=TenantSkillRevision.State.PUBLISHED).order_by('name', '-revision')
    if not files:
        rows = rows.defer('files')
    return [row for row in rows if row.audience == everyone_audience() or teams.intersection(row.audience)]


def revision_for_subject(member, name, revision, *, states):
    """One tenant skill revision in ``states`` only when ``member`` is in that revision's own audience."""
    from .connector_endpoints import active_team_ids
    if member is None or member.status != member.Status.ACTIVE:
        return None
    row = TenantSkillRevision.objects.filter(
        organization_id=member.organization_id, name=name, revision=revision, state__in=states,
    ).first()
    if row is None:
        return None
    if row.audience == everyone_audience():
        return row
    return row if set(active_team_ids(member)).intersection(row.audience) else None
