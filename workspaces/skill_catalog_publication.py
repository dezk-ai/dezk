"""Bounded local skill-catalog publication, assembled before model turns.

Only the authenticated publisher service may call begin, add, and commit.
The catalog itself is an application guard, not a broker or OS boundary.
The current snapshot stays private to the content service and expires closed.
"""
import threading
import time
from dataclasses import fields
from uuid import UUID, uuid4

from .firecracker import ProviderDenied
from .skill_catalog_contract import PublishedSkillRevision
from .skill_catalog_snapshot import SkillCatalogSnapshot


MAX_REVISIONS = 256
MAX_STAGES = 16
STAGE_SECONDS = 30
MAX_PUBLICATION_SECONDS = 120
REVISION_FIELDS = {field.name for field in fields(PublishedSkillRevision)}


def _uuid(value):
    try:
        return type(value) is str and str(UUID(value)) == value
    except (TypeError, ValueError, AttributeError):
        return False


class LocalSkillCatalogPublication:
    """Atomic subject snapshots behind a publisher-identity checked service."""

    def __init__(self, *, clock=None):
        self.clock = clock or time.time
        self.lock = threading.RLock()
        self.stages = {}
        self.prepared = {}
        self.current_by_owner = {}
        self.suspended = set()

    def begin(self, *, tenant, subject, generation, active_teams, capabilities,
              expires_at, count):
        now = self.clock()
        if (not _uuid(tenant) or not _uuid(subject) or type(generation) is not int
                or generation < 1 or type(count) is not int or not 0 <= count <= MAX_REVISIONS
                or type(expires_at) not in (int, float) or not now < expires_at <= now + MAX_PUBLICATION_SECONDS):
            raise ProviderDenied('Skill catalog publication unavailable.')
        # Validate the owner, eligibility dimensions and expiry before holding
        # an incomplete stage. One revision is checked again when added.
        SkillCatalogSnapshot(tenant=tenant, subject=subject, active_teams=active_teams,
                             capabilities=capabilities, revisions=[], selections=[],
                             expires_at=expires_at, clock=self.clock)
        with self.lock:
            self._sweep(now)
            current = self.current_by_owner.get((tenant, subject))
            if ((current is not None and generation <= current[0])
                    or len(self.stages) >= MAX_STAGES
                    or any(stage['owner'] == (tenant, subject) for stage in self.stages.values())
                    or any((item[1].tenant, item[1].subject) == (tenant, subject)
                           for item in self.prepared.values())):
                raise ProviderDenied('Skill catalog publication unavailable.')
            # A refresh supersedes the old authority immediately. Any failed
            # or unconfirmed candidate keeps this subject unavailable.
            self.suspended.add((tenant, subject))
            token = str(uuid4())
            self.stages[token] = {'owner': (tenant, subject), 'generation': generation,
                                  'teams': tuple(active_teams), 'capabilities': tuple(capabilities),
                                  'expires_at': expires_at, 'count': count,
                                  'revisions': {}, 'stage_expires_at': now + STAGE_SECONDS}
            return token

    def add(self, token, value):
        if (not _uuid(token) or type(value) is not dict
                or not REVISION_FIELDS - {'ambient_guide', 'catalog_readable', 'assistants'} <= set(value) <= REVISION_FIELDS):
            raise ProviderDenied('Skill catalog publication unavailable.')
        try:
            lists = ('audience', 'required_capabilities', 'verified_profiles')
            if any(type(value[key]) not in (list, tuple) for key in lists):
                raise ProviderDenied('Skill catalog publication unavailable.')
            if type(value.get('assistants', ())) not in (list, tuple):
                raise ProviderDenied('Skill catalog publication unavailable.')
            item = PublishedSkillRevision(**{**value, **{key: tuple(value[key]) for key in lists},
                                             'assistants': tuple(value.get('assistants', ()))})
            SkillCatalogSnapshot._revision(item)
        except (TypeError, ValueError, ProviderDenied):
            raise ProviderDenied('Skill catalog publication unavailable.') from None
        key = item.scope, item.catalog_id, item.revision
        with self.lock:
            stage = self._stage(token)
            if key in stage['revisions'] or len(stage['revisions']) >= stage['count']:
                raise ProviderDenied('Skill catalog publication unavailable.')
            stage['revisions'][key] = item

    def commit(self, token):
        if not _uuid(token):
            raise ProviderDenied('Skill catalog publication unavailable.')
        with self.lock:
            stage = self._stage(token)
            owner = stage['owner']
            prior = self.current_by_owner.get(owner)
            if (len(stage['revisions']) != stage['count']
                    or (prior is not None and stage['generation'] <= prior[0])):
                raise ProviderDenied('Skill catalog publication unavailable.')
            snapshot = SkillCatalogSnapshot(
                tenant=owner[0], subject=owner[1], active_teams=stage['teams'],
                capabilities=stage['capabilities'], revisions=list(stage['revisions'].values()),
                selections=[], expires_at=stage['expires_at'], clock=self.clock)
            self.prepared[token] = (stage['generation'], snapshot, self.clock() + STAGE_SECONDS)
            del self.stages[token]
            return True

    def confirm(self, token):
        """Make a prepared candidate visible when the publisher confirms it."""
        if not _uuid(token):
            raise ProviderDenied('Skill catalog publication unavailable.')
        with self.lock:
            self._sweep(self.clock())
            prepared = self.prepared.get(token)
            if prepared is None:
                raise ProviderDenied('Skill catalog publication unavailable.')
            generation, snapshot, _ = prepared
            owner = snapshot.tenant, snapshot.subject
            current = self.current_by_owner.get(owner)
            if current is not None and generation <= current[0]:
                raise ProviderDenied('Skill catalog publication unavailable.')
            self.current_by_owner[owner] = generation, snapshot
            self.suspended.discard(owner)
            del self.prepared[token]
            return True

    def current(self, owner):
        if (type(owner) is not dict or not {'tenant', 'subject'} <= set(owner)
                or set(owner) - {'tenant', 'subject', 'workspace'}
                or not _uuid(owner['tenant']) or not _uuid(owner['subject'])):
            raise ProviderDenied('Skill catalog unavailable.')
        with self.lock:
            row = self.current_by_owner.get((owner['tenant'], owner['subject']))
            if row is None or (owner['tenant'], owner['subject']) in self.suspended or self.clock() >= row[1].expires_at:
                raise ProviderDenied('Skill catalog unavailable.')
            return row[1]

    def _stage(self, token):
        now = self.clock()
        self._sweep(now)
        stage = self.stages.get(token)
        if stage is None or now >= stage['stage_expires_at'] or now >= stage['expires_at']:
            raise ProviderDenied('Skill catalog publication unavailable.')
        return stage

    def _sweep(self, now):
        for token, stage in list(self.stages.items()):
            if now >= stage['stage_expires_at'] or now >= stage['expires_at']:
                del self.stages[token]
        for token, (_, _, deadline) in list(self.prepared.items()):
            if now >= deadline:
                del self.prepared[token]
