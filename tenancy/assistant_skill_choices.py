"""ADR 0241 amendment, ADR 0247: each member's skills on their assistants.

An assistant starts with its default skills. A member can add a skill, remove one, or update
one to a newer revision. A default with no choice stays on this release's copy, so one member's
update does not change another member's assistant. A skill grants no tool, read, capability or
approval. These checks are application guards, not a boundary.
"""
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction

from publication.skill_catalog import guide_record, platform_guide
from workspaces.skill_catalog_contract import ASSISTANT_OFFERED_SKILLS, ASSISTANT_PLATFORM_SKILLS, PLATFORM_GUIDE_TEXT_LIMIT
from workspaces.skill_store import bundle_digest, seed_files

from . import skill_hub_pull
from .models import AssistantSkillChoice, PlatformSkill
from .audit_sink import composed, records, reserve_then_record

SEEDS = Path(settings.BASE_DIR) / 'scripts' / 'platform_skill_seeds'
TOO_LARGE = f'An assistant can read one SKILL.md file of up to {PLATFORM_GUIDE_TEXT_LIMIT:,} characters.'
LIMIT = 256


def defaults(assistant):
    return dict(ASSISTANT_PLATFORM_SKILLS[assistant])


def _profile(assistant):
    return ASSISTANT_PLATFORM_SKILLS[assistant][0][1]


def _addable(assistant):
    return {*defaults(assistant), *ASSISTANT_OFFERED_SKILLS}


@lru_cache(maxsize=16)
def _seed_digest(name):
    folder = SEEDS / name
    return bundle_digest(seed_files(folder)) if (folder / 'SKILL.md').is_file() else None


def _default_row(name):
    """This release's copy of a default. A retirement of the newest revision still stands."""
    newest = guide_record(name)
    if newest is None or newest.state != PlatformSkill.State.PUBLISHED:
        return newest
    return (PlatformSkill.objects.filter(name=name, digest=_seed_digest(name), state=PlatformSkill.State.PUBLISHED)
            .order_by('-revision').first() or newest)


def renamed(choices):
    """A choice stored under a skill's old name applies to its new name. A removal stays a
    removal. A pinned revision of the old name follows the new default, because the new name has its
    own revision numbers. A choice under the new name wins."""
    from workspaces.skill_catalog_contract import RENAMED_SKILLS
    found = {name: row for name, row in choices.items() if name not in RENAMED_SKILLS}
    for old, new in RENAMED_SKILLS.items():
        if old in choices and new not in found and choices[old].revision is None:
            found[new] = choices[old]
    return found


def current(member, assistant):
    """(name, profile, row) for each skill on this member's assistant, defaults first."""
    choices = renamed({row.name: row for row in AssistantSkillChoice.objects.filter(membership=member, assistant=assistant)})
    profile, found = _profile(assistant), []
    for name in (*defaults(assistant), *sorted(set(choices) - set(defaults(assistant)))):
        choice = choices.get(name)
        if choice is None:
            found.append((name, defaults(assistant)[name], _default_row(name)))
        elif choice.revision is not None:
            row = PlatformSkill.objects.filter(name=name, revision=choice.revision,
                                               state=PlatformSkill.State.PUBLISHED).first()
            found.append((name, defaults(assistant).get(name, profile), row or guide_record(name)))
    return found


def _newer(row, name, hub_rows):
    if name in hub_rows and hub_rows[name]['id'] == '':
        return True
    newest = guide_record(name)
    return bool(row and newest and newest.state == PlatformSkill.State.PUBLISHED and newest.revision > row.revision)


def listing(member, assistant):
    addable = _addable(assistant)
    hub_rows = {name: row for name, row in skill_hub_pull.offered(assistant=True).items() if name in addable}
    held, skills = set(), []
    for name, profile, row in current(member, assistant):
        held.add(name)
        loaded = platform_guide(member, profile=profile, record=row, name=name)
        if loaded is not None:
            skills.append({'name': name, 'description': loaded.description[:200], 'revision': loaded.revision,
                           'default': name in defaults(assistant), 'update': _newer(row, name, hub_rows)})
    local = PlatformSkill.objects.filter(name__in=addable, state=PlatformSkill.State.PUBLISHED).order_by('name', '-revision')
    newest = {row.name: row for row in reversed(local)}
    # A skill that this assistant cannot load is not offered: its evidence may name another profile.
    available = {name: row.description[:200] for name, row in newest.items()
                 if platform_guide(member, profile=_profile(assistant), record=row, name=name) is not None}
    available.update({name: row['description'] for name, row in hub_rows.items()})
    return {'skills': skills, 'available': [{'name': name, 'description': available[name]}
                                            for name in sorted(set(available) - held)][:LIMIT]}


def _audit(member, assistant, name, composer):
    # The publisher then sends the choice to this assistant's bot.
    from publication.authority_changes import record_changes
    record_changes([str(member.organization_id)], 'assistant_skill')
    reserve_then_record(composed('assistant.skill', {'tenant': str(member.organization_id), 'member': str(member.pk),
                                                     'assistant': assistant, 'skill': name}, composer))


def choose(member, assistant, name):
    """Add a skill, or move it to the newest revision. Refuses one that this assistant cannot load."""
    composer = records()
    if name not in _addable(assistant):
        raise ValidationError(skill_hub_pull.UNAVAILABLE)
    row = (skill_hub_pull.copy(member, name, assistant=True) if name in skill_hub_pull.offered(assistant=True)
           else guide_record(name))
    if row is None or row.state != PlatformSkill.State.PUBLISHED:
        raise ValidationError(skill_hub_pull.UNAVAILABLE)
    if platform_guide(member, profile=defaults(assistant).get(name, _profile(assistant)), record=row, name=name) is None:
        raise ValidationError(TOO_LARGE)
    with transaction.atomic():
        _audit(member, assistant, name, composer)
        AssistantSkillChoice.objects.update_or_create(membership=member, assistant=assistant, name=name,
                                                      defaults={'revision': row.revision})


def remove(member, assistant, name):
    """A removed default stays off until the member adds it again."""
    composer = records()
    with transaction.atomic():
        _audit(member, assistant, name, composer)
        if name in defaults(assistant):
            AssistantSkillChoice.objects.update_or_create(membership=member, assistant=assistant, name=name,
                                                          defaults={'revision': None})
        else:
            AssistantSkillChoice.objects.filter(membership=member, assistant=assistant, name=name).delete()
