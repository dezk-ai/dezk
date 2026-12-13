"""Qualified platform help guide lookup shared by tenancy and publication."""
from tenancy.models import Membership, PlatformSkill
from workspaces.skill_catalog_contract import (
    PLATFORM_GUIDE_NAME,
    PLATFORM_GUIDE_TEXT_LIMIT,
    PublishedSkillRevision,
)
from workspaces.skill_catalog_snapshot import PROFILE


def _verified_profile(record, profile):
    found = [
        item for item in record.verification
        if (item.get('profile') == profile
            and item.get('result') == 'passed'
            and item.get('bundle_digest') == record.digest)
    ]
    return found[0] if len(found) == 1 else None


def guide_record(name=PLATFORM_GUIDE_NAME):
    """Latest guide lifecycle, including a retirement tombstone; never a draft."""
    return PlatformSkill.objects.filter(
        name=name,
        state__in=(PlatformSkill.State.PUBLISHED, PlatformSkill.State.RETIRED),
    ).order_by('-revision').first()


def platform_guide(member, *, profile, record=..., name=PLATFORM_GUIDE_NAME):
    """One qualified public guide, under trusted target identity, on every model.
    ADR 0241: `name` comes only from the closed list of a host assistant."""
    from workspaces.skill_store import bundle_digest

    if (not isinstance(member, Membership)
            or member.status != Membership.Status.ACTIVE
            or type(profile) is not str
            or not PROFILE.fullmatch(profile)):
        return None
    row = guide_record(name) if record is ... else record
    if row is None or row.state != PlatformSkill.State.PUBLISHED or row.name != name:
        return None
    # ADR 0241 amendment: recorded evidence keeps its profile restriction; a revision published
    # with no evidence is admitted, as an internal issue does for agents, so a hub revision works here too.
    evidence = _verified_profile(row, profile)
    text = row.files.get('SKILL.md') if type(row.files) is dict else None
    if ((row.verification and evidence is None)
            or row.scan_verdict != 'safe'
            or type(text) is not str
            or set(row.files) != {'SKILL.md'}
            or len(text) > PLATFORM_GUIDE_TEXT_LIMIT
            or bundle_digest(row.files) != row.digest):
        return None
    return PublishedSkillRevision(
        scope='platform',
        catalog_id=str(row.pk),
        revision=row.revision,
        name=row.name,
        description=row.description,
        digest=row.digest,
        files=dict(row.files),
        audience=(),
        state='published',
        required_capabilities=tuple(evidence['permissions'] if evidence else ()),
        verified_profiles=(profile,),
        ambient_guide=True,
    )
