"""Local, bounded resolver for an already trusted skill catalog publication.

This module is an application guard, not a publication transport or security
boundary. A caller must supply a current publisher-authenticated snapshot for
one tenant and subject; an untrusted web request cannot construct authority.
"""
import re
import threading
import time
from uuid import UUID

from .firecracker import ProviderDenied
from .assistant_contract import kinds
from .skill_catalog_contract import BotSkillSelection, EffectiveSkill, PublishedSkillRevision, runtime_tools_checked, PLATFORM_GUIDE_NAME, PLATFORM_GUIDE_TEXT_LIMIT, read_only_skills, read_only_states
from .skill_runtime_profile import PROFILE  # re-exported for existing importers
from .skill_store import PER_BOT, bounded_view, bundle_digest, checked_bundle
from .tool_catalog import RunOwner


def _result_fields(item):
    """Note: the read result fields of a revision in a read-only state of the part read_only_skills, which
    replace the open ones; none for a published revision."""
    if item.state == 'published':
        return {}
    part = read_only_skills()
    return part.result_fields(item.state) if part is not None else {}


def _uuid(value):
    try:
        return str(UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        return False


class SkillCatalogSnapshot:
    """One subject's published choices, with every read checked again.

    The trusted publication adapter must bind tenant and subject to its
    channel, validate its own signature and freshness, and pass only closed
    records here. No running turn calls the control plane through this class.
    """

    def __init__(self, *, tenant, subject, active_teams, capabilities=(), runtime_tools=(), revisions, selections,
                 expires_at, clock=None, checked=None):
        if not _uuid(tenant) or not _uuid(subject):
            raise ProviderDenied('Skill catalog owner unavailable.')
        if type(expires_at) not in (int, float) or expires_at <= 0:
            raise ProviderDenied('Skill catalog unavailable.')
        if (type(active_teams) not in (list, tuple) or len(active_teams) > 64
                or any(not _uuid(team) for team in active_teams)):
            raise ProviderDenied('Skill catalog unavailable.')
        if (type(capabilities) not in (list, tuple) or len(capabilities) > 128
                or any(type(value) is not str or not 1 <= len(value) <= 128 for value in capabilities)):
            raise ProviderDenied('Skill catalog unavailable.')
        if (type(revisions) not in (list, tuple) or len(revisions) > 256
                or type(selections) not in (list, tuple) or len(selections) > PER_BOT * 64):
            raise ProviderDenied('Skill catalog unavailable.')
        self.tenant, self.subject = tenant, subject
        self.teams = frozenset(active_teams)
        self.capabilities = frozenset(capabilities)
        self.runtime_tools = frozenset(runtime_tools_checked(runtime_tools))
        self.expires_at = expires_at
        self.clock = clock or time.time
        self.revisions = {}
        # ``checked`` is the snapshot that this one is a copy of. A revision object that it holds
        # was checked when it was made, and a copy does not check its files and digest again. A real
        # turn's round made four copies of a catalog of 120 revisions, about 10 ms each. A revision
        # that the copy adds or replaces is another object and is checked. This is an application guard:
        # it does not see a change that code of this process makes to a checked revision's files.
        known = {id(item) for item in checked._checked} if isinstance(checked, SkillCatalogSnapshot) else ()
        guides = 0
        for item in revisions:
            if id(item) not in known:
                self._revision(item)
            key = (item.scope, item.catalog_id, item.revision)
            if key in self.revisions:
                raise ProviderDenied('Skill catalog unavailable.')
            self.revisions[key] = item
            guides += item.ambient_guide
            if guides > 1:
                raise ProviderDenied('Skill catalog unavailable.')
        # The objects that this snapshot checked or took as checked. It holds them, so an identity names one object.
        self._checked = tuple(self.revisions.values())
        self.selections = {}
        for item in selections:
            if (not isinstance(item, BotSkillSelection) or not _uuid(item.bot)
                    or item.scope not in ('platform', 'company') or not _uuid(item.catalog_id)
                    or type(item.revision) is not int or item.revision < 1
                    or type(item.digest) is not str or not re.fullmatch(r'[0-9a-f]{64}', item.digest)):
                raise ProviderDenied('Skill catalog unavailable.')
            self.selections.setdefault(item.bot, []).append(item)
            if len(self.selections[item.bot]) > PER_BOT:
                raise ProviderDenied('Skill catalog unavailable.')

    @staticmethod
    def _revision(item):
        # Note: a read-only state of the part read_only_skills has the publication shape that the part admits.
        read_only = read_only_skills() if isinstance(item, PublishedSkillRevision) and item.state not in (
            'published', 'retired') else None
        if (not isinstance(item, PublishedSkillRevision) or type(item.catalog_readable) is not bool
                or type(item.ambient_guide) is not bool
                or item.ambient_guide and (item.scope != 'platform' or item.name != PLATFORM_GUIDE_NAME)
                or type(item.assistants) is not tuple or not set(item.assistants) <= set(kinds())
                or item.assistants and item.scope != 'platform'
                or item.scope not in ('platform', 'company')
                or not _uuid(item.catalog_id) or type(item.revision) is not int or item.revision < 1
                or item.state not in ('published', 'retired') and (
                    read_only is None or item.state not in read_only.STATES or not read_only.admits(item))
                or type(item.digest) is not str
                or not re.fullmatch(r'[0-9a-f]{64}', item.digest)
                or type(item.verified_profiles) is not tuple
                or not item.verified_profiles and not item.catalog_readable
                or any(type(profile) is not str or not PROFILE.fullmatch(profile)
                       for profile in item.verified_profiles)
                or type(item.audience) is not tuple or len(item.audience) > 64
                or any(not _uuid(team) for team in item.audience)
                or type(item.required_capabilities) is not tuple
                or len(item.required_capabilities) > 32
                or any(type(value) is not str or not 1 <= len(value) <= 128
                       for value in item.required_capabilities)):
            raise ProviderDenied('Skill catalog unavailable.')
        checked_bundle({'name': item.name, 'description': item.description, 'identifier': item.catalog_id,
                        'source': item.scope, 'trust_level': 'verified', 'scan_verdict': 'safe',
                        'files': item.files})
        if (item.ambient_guide or item.assistants) and (set(item.files) != {'SKILL.md'}
                or len(item.files['SKILL.md']) > PLATFORM_GUIDE_TEXT_LIMIT):
            raise ProviderDenied('Skill catalog unavailable.')
        if bundle_digest(item.files) != item.digest:
            raise ProviderDenied('Skill catalog unavailable.')

    def _current(self, owner, bot, conversation, profile):
        if (not isinstance(owner, RunOwner) or owner.tenant != self.tenant or owner.subject != self.subject
                or not _uuid(bot) or (conversation is not None and not _uuid(conversation)) or type(profile) is not str
                or not PROFILE.fullmatch(profile) or self.clock() >= self.expires_at):
            raise ProviderDenied('Skill catalog unavailable.')

    def _eligible(self, item, profile):
        return bool(item and item.state == 'published' and profile in item.verified_profiles
                    and {value for value in item.required_capabilities if value.startswith('tool:')} <= self.runtime_tools
                    and {value for value in item.required_capabilities if not value.startswith('tool:')} <= self.capabilities
                    and (not item.audience or self.teams.intersection(item.audience)))

    def available_revision(self, run_owner, bot, conversation, runtime_profile,
                           scope, catalog_id, revision):
        """Resolve a page's requested exact revision under current authority."""
        self._current(run_owner, bot, conversation, runtime_profile)
        if scope not in ('platform', 'company') or not _uuid(catalog_id) or type(revision) is not int:
            raise ProviderDenied('Skill not available.')
        item = self.revisions.get((scope, catalog_id, revision))
        if not self._eligible(item, runtime_profile):
            raise ProviderDenied('Skill not available.')
        return item

    def assistant_selections(self, bot, kind):
        """ADR 0241 amendment 2026-11-05: the member's choices for this host assistant, as the
        selections of its bot. An assistant bot has no other catalog selection."""
        return [BotSkillSelection(bot=bot, scope=item.scope, catalog_id=item.catalog_id, revision=item.revision,
                                  digest=item.digest)
                for item in self.revisions.values() if kind in item.assistants]

    def with_selections(self, selections):
        """Bind the current content-store selections to this local publication."""
        return type(self)(tenant=self.tenant, subject=self.subject, active_teams=tuple(self.teams),
                          capabilities=tuple(self.capabilities), runtime_tools=tuple(self.runtime_tools), revisions=list(self.revisions.values()),
                          selections=selections, expires_at=self.expires_at, clock=self.clock, checked=self)

    def with_capabilities(self, capabilities, *, runtime_tools=None):
        """Bind trusted operations and executors without changing owner or expiry."""
        selections = [item for items in self.selections.values() for item in items]
        return type(self)(tenant=self.tenant, subject=self.subject, active_teams=tuple(self.teams),
                          capabilities=capabilities,
                          runtime_tools=tuple(self.runtime_tools) if runtime_tools is None else runtime_tools,
                          revisions=list(self.revisions.values()),
                          selections=selections, expires_at=self.expires_at, clock=self.clock, checked=self)

    def follow(self, selected, runtime_profile=None):
        """Owner, 2026-11-14: a platform selection uses the newest published revision of its
        skill that the publisher sent as usable (and, with a profile, that is eligible for it).
        A company selection, and a platform one with no newer usable revision, stays as stored."""
        item = self.revisions.get((selected.scope, selected.catalog_id, selected.revision))
        if selected.scope != 'platform' or item is None or item.digest != selected.digest:
            return selected
        newer = [other for other in self.revisions.values()
                 if other.scope == 'platform' and other.name == item.name and other.revision > item.revision
                 and other.state == 'published' and other.verified_profiles
                 and (runtime_profile is None or self._eligible(other, runtime_profile))]
        if not newer:
            return selected
        newest = max(newer, key=lambda other: other.revision)
        return BotSkillSelection(bot=selected.bot, scope='platform', catalog_id=newest.catalog_id,
                                 revision=newest.revision, digest=newest.digest)

    def selected_keys(self, bot):
        """The stored and the followed revision of each selection of this bot."""
        keys = set()
        for selected in self.selections.get(bot, ()):
            for item in (selected, self.follow(selected)):
                keys.add((item.scope, item.catalog_id, item.revision))
        return keys

    def effective_skills(self, run_owner, bot, conversation, runtime_profile):
        self._current(run_owner, bot, conversation, runtime_profile)
        result = []
        names = set()
        for selected in self.selections.get(bot, ()):
            selected = self.follow(selected, runtime_profile)
            item = self.revisions.get((selected.scope, selected.catalog_id, selected.revision))
            eligible = bool(item and item.digest == selected.digest and self._eligible(item, runtime_profile))
            if not eligible:
                result.append(EffectiveSkill(name='', description='', scope=selected.scope,
                                             catalog_id=selected.catalog_id, revision=selected.revision,
                                             digest=selected.digest, available=False,
                                             reason='Selected skill unavailable.'))
                continue
            if item.name in names:
                raise ProviderDenied('Skill catalog unavailable.')
            names.add(item.name)
            result.append(EffectiveSkill(name=item.name, description=item.description, scope=item.scope,
                                         catalog_id=item.catalog_id, revision=item.revision,
                                         digest=item.digest, available=True))
        for item in self.revisions.values():
            if item.ambient_guide and self._eligible(item, runtime_profile):
                effective = EffectiveSkill(name=item.name, description=item.description, scope=item.scope,
                    catalog_id=item.catalog_id, revision=item.revision, digest=item.digest, available=True)
                if effective not in result:
                    result.append(effective)
        return tuple(result)

    def view(self, run_owner, bot, conversation, runtime_profile, selection, file_path, offset):
        effective = self.effective_skills(run_owner, bot, conversation, runtime_profile)
        if not isinstance(selection, EffectiveSkill) or selection not in effective or not selection.available:
            raise ProviderDenied('Skill not available.')
        item = self.revisions[(selection.scope, selection.catalog_id, selection.revision)]
        return {**bounded_view(item.files, name=item.name, description=item.description,
                               file_path=file_path, offset=offset, digest=item.digest, scope=item.scope),
                **self._update_note(item, runtime_profile)}

    def _update_note(self, item, runtime_profile):
        """An agent keeps a company revision until a member presses Update (a
        platform revision follows the newest usable one, so this note is left only when that is not eligible).
        When this skill has a newer published revision that the member can see, as the Skills tab
        offers Update for, say so in plain words, so that the model asks the member instead of
        mixing text and files of two revisions. The publisher sends an unselected revision only
        as a readable record with no verified profile; Update checks eligibility when it selects.
        Each stored revision has its own catalog_id, so one skill is its scope and name."""
        newer = max((other.revision for other in self.revisions.values()
                     if (other.scope, other.name) == (item.scope, item.name)
                     and other.revision > item.revision and other.state == 'published'
                     and self._readable(other)), default=None)
        if newer is None:
            return {}
        return {'update': f'This agent uses revision {item.revision} of {item.name}. Revision {newer} is newer. '
                          'Use only the instructions and files of this revision. To use the newer revision, ask '
                          f'the member to press Update on {item.name} in this agent\'s Skills tab.'}


    def _readable(self, item):
        return bool(item and item.catalog_readable and item.state in ('published', *read_only_states())
                    and (not item.audience or self.teams.intersection(item.audience)))

    def readable_skills(self, run_owner, bot, conversation, runtime_profile):
        """The newest readable revision of each catalog skill, in name order,
        for the turn's skill index. Documentation metadata only, as search returns."""
        self._current(run_owner, bot, conversation, runtime_profile)
        newest = {}
        for item in self.revisions.values():
            key = (item.scope, item.catalog_id)
            if self._readable(item) and (key not in newest or item.revision > newest[key].revision):
                newest[key] = item
        return sorted(newest.values(), key=lambda item: (item.name, item.scope, item.catalog_id))

    def read_named(self, run_owner, bot, conversation, runtime_profile, name, file_path=None, offset=0):
        """Read the newest readable revision with this name, as the skill index lists it.
        A missing or ambiguous name is a refusal the model can correct with catalog_skills.search.
        A skill that this agent selected reads at its selected revision, as
        attached_skills.view does, so that the instructions and the files come from one revision."""
        picked = self.selected_keys(bot)
        chosen = next((item for item in self.effective_skills(run_owner, bot, conversation, runtime_profile)
                       if item.available and item.name == name
                       and (item.scope, item.catalog_id, item.revision) in picked), None)
        if chosen is not None:
            return {**self.view(run_owner, bot, conversation, runtime_profile, chosen, file_path, offset),
                    'catalog_id': chosen.catalog_id, 'revision': chosen.revision, 'selected': True}
        matches = [item for item in self.readable_skills(run_owner, bot, conversation, runtime_profile)
                   if item.name == name]
        if len(matches) != 1:
            return {'refused': 'No single catalog skill has this name. Find the exact reference with '
                               'catalog_skills.search, then read it with catalog_skills.view.'}
        item = matches[0]
        return self.read_catalog(run_owner, bot, conversation, runtime_profile, item.scope, item.catalog_id,
                                 item.revision, item.digest, file_path, offset)

    def search(self, run_owner, bot, conversation, runtime_profile, query='', offset=0):
        """Documentation metadata only; no selection, hint or model qualification."""
        self._current(run_owner, bot, conversation, runtime_profile)
        if (type(query) is not str or len(query) > 200 or type(offset) is not int
                or not 0 <= offset <= 256):
            raise ProviderDenied('Invalid catalog search.')
        words = set(re.findall(r'[^\W_]+', query.casefold()))
        matches = sorted((item for item in self.revisions.values() if self._readable(item)
            and (not words or any(word in (item.name + ' ' + item.description).casefold() for word in words))),
            key=lambda item: (-sum(word in (item.name + ' ' + item.description).casefold() for word in words),
                              item.scope, item.name, -item.revision, item.catalog_id))
        rows = [{'scope': item.scope, 'catalog_id': item.catalog_id, 'revision': item.revision,
                 'digest': item.digest, 'name': item.name, 'description': item.description,
                 'verification': 'recorded', **_result_fields(item),
                 'untrusted': True} for item in matches[offset:offset + 10]]
        return {'results': rows, 'next_offset': offset + 10 if offset + 10 < len(matches) else None}

    def read_catalog(self, run_owner, bot, conversation, runtime_profile, scope, catalog_id,
                     revision, digest, file_path=None, offset=0):
        self._current(run_owner, bot, conversation, runtime_profile)
        if (scope not in ('platform', 'company') or not _uuid(catalog_id)
                or type(revision) is not int or revision < 1 or type(digest) is not str):
            raise ProviderDenied('Skill not available.')
        item = self.revisions.get((scope, catalog_id, revision))
        if not self._readable(item) or item.digest != digest:
            raise ProviderDenied('Skill not available.')
        return {**bounded_view(item.files, name=item.name, description=item.description,
            file_path=file_path, offset=offset, digest=item.digest, scope=item.scope),
            'catalog_id': item.catalog_id, 'revision': item.revision,
            'verification': 'recorded', **_result_fields(item),
            'documentation_only': True}


# Owner, 2026-11-07, option A: how long a revision that the trusted registry resolved at
# selection stays readable before the publisher's snapshot holds it. It equals the publisher's own
# snapshot lifetime, so this adds no longer trust than a publication does.
FRESH_SELECTION_SECONDS = 100


class FreshSelections:
    """The exact revisions that members selected and the publisher has not published yet.

    The selection check already resolved each one through the trusted registry for this owner.
    A merged catalog checks each read again (owner, expiry, eligibility and digest), and an entry
    ends after FRESH_SELECTION_SECONDS. While the publisher's snapshot holds the revision with a
    verified profile, the snapshot's own record is used. A read never ends an entry
    early, because a second merge sees the first merge's record and not the publisher's.
    This is an application guard inside the content service, not a new authority."""

    def __init__(self, clock=None):
        self.clock = clock or time.time
        # Request threads read and replace a member's entry; one at a time, so none is lost.
        self.items, self.lock = {}, threading.Lock()

    def record(self, owner, revision):
        SkillCatalogSnapshot._revision(revision)
        if revision.ambient_guide:
            return
        key, now = (owner['tenant'], owner['subject']), self.clock()
        name = (revision.scope, revision.catalog_id, revision.revision)
        with self.lock:
            kept = [(until, item) for until, item in self.items.get(key, ())
                    if until > now and (item.scope, item.catalog_id, item.revision) != name]
            self.items[key] = (kept + [(now + FRESH_SELECTION_SECONDS, revision)])[-PER_BOT:]

    def merged(self, catalog):
        """The catalog with each fresh revision that it cannot use yet; the catalog itself when none.

        The publication lists the newest revision of each readable skill as documentation only,
        with no verified profile, until the publisher reads the selection. A fresh revision replaces
        that entry and keeps its readable flag and assistants, as the publisher's own merge does.
        An entry with a verified profile is the publisher's, or an earlier merge's, and stays."""
        from dataclasses import replace
        key, now = (catalog.tenant, catalog.subject), self.clock()
        current, revisions, changed = [], dict(catalog.revisions), False
        with self.lock:
            for until, item in self.items.get(key, ()):
                if until <= now:
                    continue
                current.append((until, item))
                name = (item.scope, item.catalog_id, item.revision)
                held = revisions.get(name)
                if held is not None and held.verified_profiles:
                    continue
                changed = True
                revisions[name] = (replace(item, assistants=()) if held is None else
                                   replace(item, catalog_readable=held.catalog_readable, assistants=held.assistants))
            if current:
                self.items[key] = current
            else:
                self.items.pop(key, None)
        if not changed:
            return catalog
        revisions = list(revisions.values())
        if len(revisions) > 256:
            return catalog
        selections = [item for items in catalog.selections.values() for item in items]
        return type(catalog)(tenant=catalog.tenant, subject=catalog.subject, active_teams=tuple(catalog.teams),
                             capabilities=tuple(catalog.capabilities), runtime_tools=tuple(catalog.runtime_tools),
                             revisions=revisions, selections=selections, expires_at=catalog.expires_at,
                             clock=catalog.clock, checked=catalog)
