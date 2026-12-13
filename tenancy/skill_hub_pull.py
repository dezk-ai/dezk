"""ADR 0247: an install reads the one skills hub and keeps its own copy.

The location is fixed by the release, and no member, agent or guest supplies it. An install
has no scanner, so it relies on the signed index and the digest of each bundle. These checks
are application guards, not a boundary. If the hub cannot be reached, no new skill or update
shows, and a selected skill keeps working from the install's copy.

One hub for each edition (owner, 2026-11-28, in place of the location part): both editions read the pins of
workspaces/skill_hub_contract.py. A skill that needs a feature of one edition names it in `metadata.dezk.edition` of
its SKILL.md, in the signed bundle, so the closed index shape does not change. The open edition takes only a hub text
that names the open edition, so a text with no tag fails closed: it reads the edition from the checked bundle before
it offers the text, and again in the locked copy. An extension can give the part `hub_every_edition` and take each text.
A hub can lag a release, so a hub text is an update only when its own version is higher than the version of
the install's newest revision. A skill with no version gets its next text with the release.
"""
import json
import re
import urllib.request

from django.conf import settings
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction

from workspaces import skill_hub_contract as hub
from workspaces.skill_catalog_contract import ASSISTANT_ONLY_SKILLS, catalog_size_problem
from workspaces.skill_frontmatter import SkillFormatError, edition_of, frontmatter

from .models import PlatformSkill
from .audit_sink import composed, records, reserve_then_record

INDEX_KEY = 'skills-hub-index'
INDEX_SECONDS, FAILURE_SECONDS, READ_SECONDS = 60, 30, 3
# The digest fixes the bundle, so the version and the edition of one digest never change.
TEXT_KEY, VERSION_SECONDS = 'skills-hub-text:', 24 * 3600
VERSION = re.compile(r'[0-9]{1,9}(?:\.[0-9]{1,9}){0,5}')
# The tag of a hub text that the open edition takes.
OPEN_TAG = 'open'
UNAVAILABLE = "That skill isn't available right now. Try again later."


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _read(path, limit):
    opener = urllib.request.build_opener(_NoRedirect)
    # A named client: Cloudflare in front of the site can refuse the default Python agent.
    request = urllib.request.Request(hub.HUB_ORIGIN.rstrip('/') + '/' + path, headers={'User-Agent': 'dezk-install/1'})
    with opener.open(request, timeout=READ_SECONDS) as answer:
        data = answer.read(limit + 1)
    if len(data) > limit:
        raise hub.HubRefused('Oversized file.')
    return data


def entries(assistant=False):
    """The index entries that this release can use, or none when the hub is off or out of reach.

    `assistant` includes the skills that only an assistant can select."""
    if not settings.SKILLS_HUB_READ or not hub.HUB_ORIGIN or not hub.HUB_KEYS:
        return []
    found = cache.get(INDEX_KEY)
    if found is None:
        try:
            found = hub.index_entries(hub.opened(_read('skills/index.json', hub.MAX_INDEX_BYTES), hub.HUB_KEYS,
                                                 hub.MAX_INDEX_BYTES))
            cache.set(INDEX_KEY, found, INDEX_SECONDS)
        except (OSError, ValueError):
            found = []
            cache.set(INDEX_KEY, found, FAILURE_SECONDS)
    return [item for item in found if assistant or item['name'] not in ASSISTANT_ONLY_SKILLS]


def _held(entry):
    """The install has held this exact text, so it is not news."""
    return PlatformSkill.objects.filter(name=entry['name'], digest=entry['digest']).exists()


def version(files):
    """The skill's own version in its SKILL.md frontmatter (`version`, or `metadata.version` as in the
    guides), as numbers with no trailing zero; None when it has none that ranks."""
    try:
        values = frontmatter(files.get('SKILL.md', '') if type(files) is dict else '') or {}
    except SkillFormatError:
        return None
    value = values.get('version')
    if value is None and type(values.get('metadata')) is dict:
        value = values['metadata'].get('version')
    text = str(value) if type(value) in (str, int, float) else ''
    if not VERSION.fullmatch(text):
        return None
    parts = [int(part) for part in text.split('.')]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _bundle(entry):
    """The bundle of one index entry, checked against the entry. Raises OSError or ValueError."""
    return hub.hub_bundle(json.loads(_read(hub.bundle_key(entry), hub.MAX_BUNDLE_FILE)), entry)


def edition(files):
    """The edition that a hub text needs (`metadata.dezk.edition` of its SKILL.md), None for each edition, or ''."""
    return edition_of(files.get('SKILL.md', '')) if type(files) is dict else ''


def _facts(files):
    return version(files), edition(files)


def _hub_facts(entry):
    """(version, edition) of the checked bundle of one entry. A failed read gives (None, ''), which offers nothing."""
    key = TEXT_KEY + entry['digest']
    found = cache.get(key)
    if found is None:
        try:
            text, seconds = _facts(_bundle(entry)['files']), VERSION_SECONDS
            found = {'version': list(text[0] or ()), 'edition': text[1]}
        except (OSError, ValueError):
            found, seconds = {'version': [], 'edition': ''}, FAILURE_SECONDS
        cache.set(key, found, seconds)
    return tuple(found['version']) or None, found['edition']


def _takes_each():
    """One hub (owner, 2026-11-28): whether this edition takes each hub text, also a text that names an edition. The
    edition that has the features of the tagged skills gives the part; the open edition gives none, so it takes only a
    text that names the open edition."""
    from workspaces import extensions
    return extensions.provided('hub_every_edition') is not None


def _news(entry, newest, facts):
    """Whether a hub entry is an update of the install's newest revision of its name. Its numbers cannot rank it
    against ours, and it can be older than a release seed, so only the skill's own versions rank it.
    `facts` gives the version and the edition of the hub text when a check needs them."""
    # A retired newest revision (an extension retires one) stays retired.
    if newest is not None and (newest.state == PlatformSkill.State.RETIRED or newest.digest == entry['digest']
                               or _held(entry)):
        return False
    if not _takes_each() and facts()[1] != OPEN_TAG:
        return False
    if newest is None:
        return True
    held = version(newest.files)
    return held is not None and (found := facts()[0]) is not None and found > held


def offered(assistant=False):
    """Hub skills that are newer than this install's copy, by name, as catalog rows.

    The revision continues the install's own numbering, so an agent shows Update available."""
    rows = {}
    for entry in entries(assistant):
        newest = PlatformSkill.objects.filter(name=entry['name']).order_by('-revision').first()
        if _news(entry, newest, lambda *, _entry=entry: _hub_facts(_entry)):
            rows[entry['name']] = {'scope': 'platform', 'id': '', 'hub': True, 'name': entry['name'],
                                   'revision': 1 if newest is None else newest.revision + 1,
                                   'description': entry['description'][:200]}
    return rows


def _current(newest):
    """The install's own revision when the hub has nothing newer: a published one, or a refusal."""
    if newest is None or newest.state != PlatformSkill.State.PUBLISHED:
        raise ValidationError(UNAVAILABLE)
    return newest


def copy(member, name, assistant=False):
    """The local revision of one hub skill, fetched and checked if the hub text is newer than the install's.
    The record composer is resolved first, before the hub fetch; a commercial tree without it refuses
    (EditionRefused)."""
    composer = records()
    entry = next((item for item in entries(assistant) if item['name'] == name), None)
    if entry is None:
        raise ValidationError(UNAVAILABLE)
    newest = PlatformSkill.objects.filter(name=name).order_by('-revision').first()
    if not _news(entry, newest, lambda: _hub_facts(entry)):
        return _current(newest)
    try:
        bundle = _bundle(entry)
    except (OSError, ValueError):
        raise ValidationError(UNAVAILABLE) from None
    if problem := catalog_size_problem(name, bundle['description'], bundle['files']):
        raise ValidationError(problem)
    with transaction.atomic():
        newest = PlatformSkill.objects.select_for_update().filter(name=name).order_by('-revision').first()
        if not _news(entry, newest, lambda: _facts(bundle['files'])):
            return _current(newest)
        reserve_then_record(composed('skill.hub_copy', {'tenant': str(member.organization_id), 'member': str(member.pk),
                                                        'name': name, 'digest': entry['digest']}, composer))
        row = PlatformSkill(name=name, revision=1 if newest is None else newest.revision + 1,
                            description=bundle['description'], identifier='platform:' + name, source='platform',
                            trust_level='platform', scan_verdict='safe', files=bundle['files'], digest=bundle['digest'],
                            state=PlatformSkill.State.PUBLISHED, created_by=member.user)
        row.save()
    return row
