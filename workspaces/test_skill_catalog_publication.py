"""Atomicity and freshness of the local, publisher-authenticated catalog store."""
from dataclasses import asdict
import json
from uuid import uuid4

from django.test import SimpleTestCase

from .firecracker import ProviderDenied
from .skill_catalog_contract import PublishedSkillRevision
from .skill_catalog_publication import LocalSkillCatalogPublication
from .skill_store import bundle_digest


class LocalSkillCatalogPublicationTests(SimpleTestCase):
    def setUp(self):
        self.time = 1000.0
        self.store = LocalSkillCatalogPublication(clock=lambda: self.time)
        self.owner = {'tenant': str(uuid4()), 'subject': str(uuid4())}
        self.files = {'SKILL.md': '# Verified'}
        self.revision = PublishedSkillRevision(
            scope='platform', catalog_id=str(uuid4()), revision=1, name='verified',
            description='A verified procedure.', digest=bundle_digest(self.files),
            files=self.files, audience=(), state='published', required_capabilities=(),
            verified_profiles=('desktop-v1',))

    def begin(self, generation, count=1):
        return self.store.begin(**self.owner, generation=generation, active_teams=(),
                                capabilities=(), expires_at=self.time + 100, count=count)

    def test_incomplete_stage_does_not_replace_current_and_expiry_fails_closed(self):
        token = self.begin(1)
        with self.assertRaises(ProviderDenied):
            self.store.current(self.owner)
        self.store.add(token, json.loads(json.dumps(asdict(self.revision))))
        self.store.commit(token)
        with self.assertRaises(ProviderDenied):
            self.store.current(self.owner)
        self.store.confirm(token)
        self.assertEqual(self.store.current(self.owner).revisions[
            ('platform', self.revision.catalog_id, 1)], self.revision)
        staged = self.begin(2)
        with self.assertRaises(ProviderDenied):
            self.store.current(self.owner)
        with self.assertRaises(ProviderDenied):
            self.store.commit(staged)
        self.time += 100
        with self.assertRaises(ProviderDenied):
            self.store.current(self.owner)


    def test_foreign_owner_and_duplicate_or_malformed_record_are_refused(self):
        first = self.begin(1)
        self.store.add(first, asdict(self.revision))
        with self.assertRaises(ProviderDenied):
            self.store.add(first, asdict(self.revision))
        self.store.commit(first)
        self.store.confirm(first)
        with self.assertRaises(ProviderDenied):
            self.store.current({'tenant': self.owner['tenant'], 'subject': str(uuid4())})
        second = self.begin(2)
        malformed = {**asdict(self.revision), 'digest': '0' * 64}
        with self.assertRaises(ProviderDenied):
            self.store.add(second, malformed)
        self.time += 31
        with self.assertRaises(ProviderDenied):
            self.store.add(second, asdict(self.revision))
