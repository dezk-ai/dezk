"""Compile exact verified skill references for one current member.

The publisher reads Django records before a turn and sends bounded copies to
the content service. This is an application guard, not guest isolation.
It does not infer tool permission from a skill's own claims.
"""
import re
from dataclasses import replace
from uuid import UUID

from django.db.models import F, Window
from django.db.models.functions import RowNumber

from tenancy.models import Membership, PlatformSkill, TenantSkillRevision
from tenancy.teams import active_team_ids, audience_admits
from workspaces.firecracker import ProviderDenied
from workspaces.skill_catalog_contract import (ASSISTANT_ONLY_SKILLS, PRODUCT_HELP_GUIDES, PublishedSkillRevision,
                                              PLATFORM_GUIDE_NAME, PLATFORM_GUIDE_TEXT_LIMIT, read_only_states)
from workspaces.skill_catalog_snapshot import PROFILE

SHA256 = re.compile(r'[0-9a-f]{64}\Z')


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        return False


def _verified_profile(record, profile):
    found = [item for item in record.verification if (
        item.get('profile') == profile and item.get('result') == 'passed'
        and item.get('bundle_digest') == record.digest)]
    return found[0] if len(found) == 1 else None


# Owner decision 2026-10-29: a skill works on every model. Evidence that names
# models records what was tested; it no longer restricts selection, the catalog
# or the ambient guide (ADR 0124 amendment, "Skills on every model").


def exact_for_subject(member, *, scope, catalog_id, revision, profile):
    """One authoring-time exact lookup; it never runs in a model turn."""
    if (not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE
            or scope not in ('platform', 'company') or not _uuid(catalog_id)
            or type(revision) is not int or revision < 1
            or type(profile) is not str or not PROFILE.fullmatch(profile)):
        raise ProviderDenied('Skill not available.')
    teams = tuple(active_team_ids(member))
    if scope == 'platform':
        row = PlatformSkill.objects.filter(pk=catalog_id, revision=revision,
                                           state=PlatformSkill.State.PUBLISHED).exclude(
                                               name__in=ASSISTANT_ONLY_SKILLS).first()
        audience = ()
    else:
        row = TenantSkillRevision.objects.filter(
            pk=catalog_id, revision=revision, organization=member.organization,
            state=TenantSkillRevision.State.PUBLISHED).first()
        audience = (() if row is None or row.audience == 'everyone' else tuple(row.audience))
    if row is None or (audience and not audience_admits(audience, teams)):
        raise ProviderDenied('Skill not available.')
    # A revision published on the administrator's acceptance, with no
    # evidence, is admitted on every profile. Recorded evidence keeps its profile
    # restriction; its models do not restrict (ADR 0124 amendment 2026-10-29).
    evidence = _verified_profile(row, profile) if row.verification else None
    if evidence is not None:
        capabilities = tuple(evidence['permissions'])
    elif scope == 'platform' and row.name in PRODUCT_HELP_GUIDES and row.scan_verdict == 'safe':
        # Owner, 2026-11-12: a platform help guide is read-only documentation, so evidence
        # recorded for another profile (the Admin assistant's) does not keep it from an agent.
        capabilities = ()
    elif row.verification:
        raise ProviderDenied('Skill not available.')
    elif row.scan_verdict == 'safe':
        capabilities = ()
    else:
        raise ProviderDenied('Skill not available.')
    return teams, PublishedSkillRevision(
        scope=scope, catalog_id=str(row.pk), revision=row.revision,
        name=row.name, description=row.description, digest=row.digest,
        files=dict(row.files), audience=audience, state='published',
        required_capabilities=capabilities,
        verified_profiles=(profile,))


def selected_publication(member, refs, *, profile, readable=...):
    """Resolve only selected exact revisions under the publisher's current DB.

    A missing, retired, foreign, unpublished, or digest-conflicting entry is
    omitted. The content service retains its pin and shows it as unavailable.
    """
    if (not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE
            or type(refs) is not list or len(refs) > 256
            or type(profile) is not str or not PROFILE.fullmatch(profile)):
        raise ProviderDenied('Skill catalog publication unavailable.')
    teams = tuple(active_team_ids(member))
    result = []
    seen = set()
    for ref in refs:
        if (type(ref) is not dict or set(ref) != {'scope', 'catalog_id', 'revision', 'digest'}
                or ref['scope'] not in ('platform', 'company') or not _uuid(ref['catalog_id'])
                or type(ref['revision']) is not int or ref['revision'] < 1
                or type(ref['digest']) is not str or not SHA256.fullmatch(ref['digest'])):
            raise ProviderDenied('Skill catalog publication unavailable.')
        key = ref['scope'], ref['catalog_id'], ref['revision']
        if key in seen:
            raise ProviderDenied('Skill catalog publication unavailable.')
        seen.add(key)
        try:
            _, item = exact_for_subject(member, scope=ref['scope'], catalog_id=ref['catalog_id'],
                                        revision=ref['revision'], profile=profile)
        except ProviderDenied:
            continue
        if item.digest == ref['digest']:
            result.append(item)
    # Owner, 2026-11-14: a selected platform skill follows its newest published revision.
    # The newest revision passes the same exact check as a selected one, so the snapshot can use it;
    # the selection itself keeps its stored revision.
    for item in newest_platform(member, refs, seen, profile):
        if len(result) < 256:
            result.append(item)
    # Documentation visibility does not claim execution/model qualification.
    for item in readable_publication(member, records=readable, teams=teams):
        match = next((i for i, selected in enumerate(result) if
            (selected.scope, selected.catalog_id, selected.revision) ==
            (item.scope, item.catalog_id, item.revision)), None)
        if match is not None:
            result[match] = replace(result[match], catalog_readable=True)
        elif len(result) < 256:
            result.append(item)
    for item in assistant_revisions(member, profile):
        match = next((i for i, held in enumerate(result) if
            (held.scope, held.catalog_id, held.revision) == (item.scope, item.catalog_id, item.revision)), None)
        if match is not None:
            result[match] = replace(item, catalog_readable=result[match].catalog_readable)
        elif len(result) < 256:
            result.append(item)
    return teams, tuple(result)


def newest_platform(member, refs, seen, profile):
    """The newest published revision of each selected platform skill that is newer than its selection.

    It is checked as exact_for_subject checks a selection, under the same member and profile; a revision
    that fails the check is left out, so the agent keeps its selected revision."""
    selected = {ref['catalog_id']: ref['revision'] for ref in refs if ref['scope'] == 'platform'}
    if not selected:
        return []
    names = dict(PlatformSkill.objects.filter(pk__in=list(selected)).values_list('pk', 'name'))
    oldest = {}
    for catalog_id, name in names.items():
        oldest[name] = min(oldest.get(name, selected[str(catalog_id)]), selected[str(catalog_id)])
    found = []
    newest = (PlatformSkill.objects.filter(name__in=list(oldest), state=PlatformSkill.State.PUBLISHED)
              .exclude(name__in=ASSISTANT_ONLY_SKILLS).order_by('name', '-revision')
              .values_list('pk', 'name', 'revision'))
    done = set()
    for catalog_id, name, revision in newest:
        if name in done:
            continue
        done.add(name)
        if revision <= oldest[name] or ('platform', str(catalog_id), revision) in seen:
            continue
        try:
            _, item = exact_for_subject(member, scope='platform', catalog_id=str(catalog_id),
                                        revision=revision, profile=profile)
        except ProviderDenied:
            continue
        found.append(item)
    return found


def assistant_revisions(member, profile):
    """ADR 0241 amendment 2026-11-05: each skill on this member's assistants, for their bots.

    The bot uses the choices of the Skills view, so one member has one list. A skill grants
    nothing, and one that asks for a capability is left out, as for the built-in assistant."""
    from tenancy import assistant_bots, assistant_skill_choices as choices
    from workspaces import assistant_contract
    # The stored short value of each kind (AssistantSkillChoice.assistant).
    kinds = {assistant_contract.ADMIN: 'admin',
             **{kind: entry['stored_name'] for kind, entry in assistant_contract.registered().items()}}
    found = {}
    for kind in assistant_bots.qualifies(member):
        for name, guide_profile, row in choices.current(member, kinds[kind]):
            item = platform_guide(member, profile=guide_profile, record=row, name=name)
            if item is None or item.required_capabilities:
                continue
            key = item.catalog_id, item.revision
            held = found.get(key)
            found[key] = replace(item, ambient_guide=False, verified_profiles=(profile,),
                                 assistants=(*(held.assistants if held else ()), kind))
    return list(found.values())


def guide_record(name=PLATFORM_GUIDE_NAME):
    """Latest guide lifecycle, including a retirement tombstone; never a draft."""
    return PlatformSkill.objects.filter(name=name,
        state__in=(PlatformSkill.State.PUBLISHED, PlatformSkill.State.RETIRED)).order_by('-revision').first()


def platform_guide(member, *, profile, record=..., name=PLATFORM_GUIDE_NAME):
    """One qualified public guide, under trusted target identity, on every model.
    ADR 0241: `name` comes only from the closed list of a host assistant."""
    from workspaces.skill_store import bundle_digest
    if (not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE
            or type(profile) is not str or not PROFILE.fullmatch(profile)):
        return None
    row = guide_record(name) if record is ... else record
    if row is None or row.state != PlatformSkill.State.PUBLISHED or row.name != name:
        return None
    # ADR 0241 amendment: recorded evidence keeps its profile restriction; a revision published
    # with no evidence is admitted, as an internal issue does for agents, so a hub revision works here too.
    evidence = _verified_profile(row, profile)
    text = row.files.get('SKILL.md') if type(row.files) is dict else None
    if ((row.verification and evidence is None) or row.scan_verdict != 'safe' or type(text) is not str
            or set(row.files) != {'SKILL.md'} or len(text) > PLATFORM_GUIDE_TEXT_LIMIT
            or bundle_digest(row.files) != row.digest):
        return None
    return PublishedSkillRevision(scope='platform', catalog_id=str(row.pk), revision=row.revision,
        name=row.name, description=row.description, digest=row.digest, files=dict(row.files),
        audience=(), state='published', required_capabilities=tuple(evidence['permissions'] if evidence else ()),
        verified_profiles=(profile,), ambient_guide=True)


def _latest_lifecycle(queryset):
    """Spend the bounded catalog budget on names, not historical revisions."""
    return queryset.annotate(_catalog_position=Window(
        expression=RowNumber(), partition_by=[F('name')], order_by=F('revision').desc()
    )).filter(_catalog_position=1).order_by('name')[:256]


def readable_records():
    """Bounded latest lifecycle rows; retirement blocks older documentation. Note: the read-only states of the
    part read_only_skills are readable too; the open edition has none."""
    return tuple(_latest_lifecycle(PlatformSkill.objects.filter(
        state__in=('published', *read_only_states(), 'retired')).exclude(name__in=ASSISTANT_ONLY_SKILLS)))


def readable_identity(records):
    return tuple((str(row.pk), row.revision, row.digest, row.state, repr(row.verification))
                 for row in records)


def readable_publication(member, *, records=..., teams=None):
    """Same member audience as the Hub; never promote a documentation read to a selection."""
    if not isinstance(member, Membership) or member.status != Membership.Status.ACTIVE:
        raise ProviderDenied('Skill catalog unavailable.')
    platform = readable_records() if records is ... else records
    company = _latest_lifecycle(TenantSkillRevision.objects.filter(organization=member.organization,
        state__in=('published', 'retired')))
    teams = tuple(active_team_ids(member)) if teams is None else teams
    seen, result, readable = set(), [], ('published', *read_only_states())
    for scope, rows in (('platform', platform), ('company', company)):
        for row in rows:
            key = scope, row.name
            if key in seen:
                continue
            seen.add(key)
            audience = () if scope == 'platform' or row.audience == 'everyone' else tuple(row.audience)
            if (row.state not in readable or row.scan_verdict != 'safe'
                    or audience and not audience_admits(audience, teams)):
                continue
            result.append(PublishedSkillRevision(scope=scope, catalog_id=str(row.pk), revision=row.revision,
                name=row.name, description=row.description, digest=row.digest, files=dict(row.files),
                audience=audience, state=row.state, required_capabilities=(), verified_profiles=(),
                catalog_readable=True))
    return tuple(result)
