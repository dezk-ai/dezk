"""Closed local resolution of pinned bot skill selections (ADR 0124)."""
from django.test import SimpleTestCase
from uuid import uuid4

from .firecracker import ProviderDenied
from .skill_catalog_contract import BotSkillSelection, PublishedSkillRevision
from .skill_catalog_snapshot import SkillCatalogSnapshot
from .skill_store import bundle_digest
from .tool_catalog import RunOwner
from dataclasses import asdict
import json
from .skill_catalog_publication import LocalSkillCatalogPublication

TENANT = '10000000-0000-4000-8000-000000000001'
SUBJECT = '20000000-0000-4000-8000-000000000002'
OTHER = '30000000-0000-4000-8000-000000000003'
BOT = '40000000-0000-4000-8000-000000000004'
CONVERSATION = '50000000-0000-4000-8000-000000000005'
CATALOG = '60000000-0000-4000-8000-000000000006'
TEAM = '70000000-0000-4000-8000-000000000007'
OWNER = RunOwner(TENANT, SUBJECT, '80000000-0000-4000-8000-000000000008')


def records(*, state='published', audience=(), profiles=('desktop-v1',), name='grill-me'):
    files = {'SKILL.md': '# Plan interview\nAsk one question at a time.'}
    digest = bundle_digest(files)
    revision = PublishedSkillRevision(scope='company', catalog_id=CATALOG, revision=2,
                                      name=name, description='Interview a plan.', digest=digest,
                                      files=files, audience=audience, state=state,
                                      required_capabilities=(), verified_profiles=profiles)
    selection = BotSkillSelection(bot=BOT, scope='company', catalog_id=CATALOG, revision=2, digest=digest)
    return revision, selection


def snapshot(*, revision=None, selection=None, teams=(), capabilities=(), now=100):
    revision, selection = (revision, selection) if revision and selection else records()
    return SkillCatalogSnapshot(tenant=TENANT, subject=SUBJECT, active_teams=teams,
                                capabilities=capabilities,
                                revisions=[revision], selections=[selection], expires_at=200,
                                clock=lambda: now)


class SkillCatalogSnapshotTests(SimpleTestCase):
    def test_ambient_marker_is_required_and_keeps_profile_permissions_and_expiry(self):
        from dataclasses import replace
        revision, _ = records(name='dezk-help-admin')
        guide = replace(revision, scope='platform', ambient_guide=True)
        def make(item, **kwargs):
            return SkillCatalogSnapshot(tenant=TENANT, subject=SUBJECT, active_teams=(),
                revisions=[item], selections=[], expires_at=200, clock=lambda: 100, **kwargs)
        self.assertEqual(make(replace(guide, ambient_guide=False)).effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1'), ())
        catalog = make(guide)
        item, = catalog.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')
        self.assertIn('Ask one question', catalog.view(OWNER, BOT, CONVERSATION, 'desktop-v1', item, None, 0)['content'])
        self.assertEqual(catalog.effective_skills(OWNER, BOT, CONVERSATION, 'other-v1'), ())
        self.assertEqual(make(replace(guide, state='retired')).effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1'), ())
        self.assertEqual(make(replace(guide, required_capabilities=('connector:read',))).effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1'), ())
        catalog.clock = lambda: 200
        with self.assertRaises(ProviderDenied):
            catalog.view(OWNER, BOT, CONVERSATION, 'desktop-v1', item, None, 0)
        for change in ({'scope': 'company'}, {'name': 'another-guide'}, {'ambient_guide': 1}, {'digest': 'a' * 64}):
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                make(replace(guide, **change))
        # ADR 0241 amendment 2026-11-05: an assistant bot reads only what its member chose for it.
        from .assistant_contract import ADMIN  # The kind a bot row holds, which BotStore.kind_of returns.
        chosen = replace(guide, ambient_guide=False, assistants=(ADMIN,))
        catalog = make(chosen)
        self.assertEqual(catalog.assistant_selections(BOT, None), [])
        bound = catalog.with_selections(catalog.assistant_selections(BOT, ADMIN))
        self.assertEqual([item.name for item in bound.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')], ['dezk-help-admin'])
        # A short stored name, a list, and a kind that this edition does not have refuse.
        for change in ({'scope': 'company'}, {'assistants': ('admin',)}, {'assistants': [ADMIN]},
                      {'assistants': ('operator_assistant',)}):
            with self.subTest(change=change), self.assertRaises(ProviderDenied):
                make(replace(chosen, **change))

    def test_exact_eligible_selection_lists_and_reads_bounded_untrusted_text(self):
        catalog = snapshot()
        self.assertEqual(catalog.available_revision(OWNER, BOT, CONVERSATION, 'desktop-v1',
                                                    'company', CATALOG, 2).name, 'grill-me')
        self.assertEqual(catalog.with_selections([]).effective_skills(
            OWNER, BOT, CONVERSATION, 'desktop-v1'), ())
        # A copy does not check again a revision that its source checked. It checks one that its source did not.
        from dataclasses import replace
        from unittest.mock import patch
        with patch('workspaces.skill_catalog_snapshot.bundle_digest', side_effect=AssertionError('checked again')):
            self.assertEqual(set(catalog.with_capabilities(()).with_selections([]).revisions), set(catalog.revisions))
        catalog.revisions[('company', CATALOG, 3)] = replace(records()[0], revision=3, digest='a' * 64)
        with self.assertRaises(ProviderDenied):
            catalog.with_selections([])
        del catalog.revisions[('company', CATALOG, 3)]
        effective = catalog.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')
        self.assertEqual([(item.name, item.available) for item in effective], [('grill-me', True)])
        viewed = catalog.view(OWNER, BOT, CONVERSATION, 'desktop-v1', effective[0], None, 0)
        self.assertEqual((viewed['content'], viewed['scope'], viewed['untrusted']),
                         ('# Plan interview\nAsk one question at a time.', 'company', True))
        self.assertNotIn('update', viewed)
        from dataclasses import replace
        # A newer revision does not reach a pinned agent. A read by name stays on the
        # selected revision, and both reads tell the model to ask the member for Update.
        files = {'SKILL.md': '# Plan interview\nAsk two questions.'}
        newer = str(uuid4())  # Each stored revision has its own catalog_id.
        catalog.revisions[('company', newer, 3)] = replace(catalog.revisions[('company', CATALOG, 2)], revision=3,
                                                           catalog_id=newer, files=files, digest=bundle_digest(files),
                                                           catalog_readable=True, verified_profiles=())
        named = catalog.read_named(OWNER, BOT, CONVERSATION, 'desktop-v1', 'grill-me')
        self.assertEqual((named['revision'], named['content']), (2, viewed['content']))
        self.assertIn('Revision 3 is newer', named['update'])
        self.assertIn('press Update on grill-me', catalog.view(OWNER, BOT, CONVERSATION, 'desktop-v1', effective[0], None, 0)['update'])
        # Owner, 2026-11-14: a company selection stays pinned even when the newer revision is usable.
        catalog.revisions[('company', newer, 3)] = replace(catalog.revisions[('company', newer, 3)], verified_profiles=('desktop-v1',))
        self.assertEqual(catalog.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')[0].revision, 2)
        del catalog.revisions[('company', newer, 3)]
        # A platform selection follows the newest published revision that the publisher sent as usable and that
        # is eligible for the profile, for the turn, a read by name and the Skills list; no Update note is left.
        old_platform = replace(revision := catalog.revisions[('company', CATALOG, 2)], scope='platform')
        newest = replace(old_platform, catalog_id=newer, revision=3, files=files, digest=bundle_digest(files))
        platform = SkillCatalogSnapshot(tenant=TENANT, subject=SUBJECT, active_teams=(), revisions=[old_platform, newest],
            selections=[BotSkillSelection(bot=BOT, scope='platform', catalog_id=CATALOG, revision=2, digest=revision.digest)],
            expires_at=200, clock=lambda: 100)
        used, = platform.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')
        self.assertEqual((used.revision, used.available), (3, True))
        named = platform.read_named(OWNER, BOT, CONVERSATION, 'desktop-v1', 'grill-me')
        self.assertEqual((named['revision'], named['content'], 'update' in named), (3, files['SKILL.md'], False))
        self.assertEqual(platform.selected_keys(BOT), {('platform', CATALOG, 2), ('platform', newer, 3)})
        self.assertEqual(platform.effective_skills(OWNER, BOT, CONVERSATION, 'other-v1')[0].available, False)
        platform.revisions[('platform', newer, 3)] = replace(newest, verified_profiles=('other-v1',))
        self.assertEqual(platform.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')[0].revision, 2)
        self.assertEqual(catalog.effective_skills(OWNER, OTHER, CONVERSATION, 'desktop-v1'), ())
        revision, selection = records(name='dezk-help')
        # A published revision with no verified profile is documentation: it reads and is not used.
        readable = replace(revision, catalog_readable=True, verified_profiles=())
        docs = SkillCatalogSnapshot(tenant=TENANT, subject=SUBJECT, active_teams=(),
            revisions=[readable], selections=[selection], expires_at=200, clock=lambda: 100)
        row, = docs.search(OWNER, BOT, CONVERSATION, 'other-v1', 'dezk admin help guide')['results']
        self.assertEqual(row['verification'], 'recorded')
        self.assertFalse(docs.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')[0].available)
        def read(**changes):
            return docs.read_catalog(OWNER, BOT, CONVERSATION, 'other-v1', **{
                'scope': row['scope'], 'catalog_id': row['catalog_id'], 'revision': row['revision'],
                'digest': row['digest'], **changes})
        self.assertTrue(read()['documentation_only'])
        self.assertTrue(read()['untrusted'])
        self.assertEqual(read()['content'], readable.files['SKILL.md'])
        for changes in ({'scope': 'platform'}, {'catalog_id': OTHER}, {'revision': 1}, {'digest': 'f' * 64}):
            with self.subTest(changes=changes), self.assertRaises(ProviderDenied):
                read(**changes)
        with self.assertRaises(ProviderDenied):
            docs.search(RunOwner(TENANT, OTHER, OWNER.run), BOT, CONVERSATION, 'desktop-v1')
        # The skill index lists the newest readable revision of each catalog skill.
        docs.revisions[('company', CATALOG, 1)] = replace(readable, revision=1)
        self.assertEqual([(item.name, item.revision) for item in docs.readable_skills(
            OWNER, BOT, CONVERSATION, 'desktop-v1')], [('dezk-help', 2)])
        # A read by that name reaches the same newest revision; an unknown name is a correctable refusal.
        self.assertEqual(docs.read_named(OWNER, BOT, CONVERSATION, 'desktop-v1', 'dezk-help')['revision'], 2)
        self.assertIn('catalog_skills.search', docs.read_named(OWNER, BOT, CONVERSATION, 'desktop-v1', 'missing')['refused'])
        del docs.revisions[('company', CATALOG, 1)]
        for change in ({'state': 'retired'}, {'audience': (TEAM,)}):
            docs.revisions[('company', CATALOG, 2)] = replace(readable, **change)
            self.assertEqual(docs.search(OWNER, BOT, CONVERSATION, 'desktop-v1')['results'], [])
            self.assertEqual(docs.readable_skills(OWNER, BOT, CONVERSATION, 'desktop-v1'), [])
            with self.assertRaises(ProviderDenied):
                read()
        docs.revisions[('company', CATALOG, 2)] = readable
        docs.clock = lambda: 201
        with self.assertRaises(ProviderDenied):
            read()
        docs.clock = lambda: 100
        many = [replace(readable, catalog_id=str(uuid4()), revision=i, name=f'procedure-{i}')
                for i in range(1, 13)]
        docs.revisions = {(item.scope, item.catalog_id, item.revision): item for item in many}
        page = docs.search(OWNER, BOT, CONVERSATION, 'desktop-v1')
        self.assertEqual((len(page['results']), page['next_offset']), (10, 10))
        self.assertEqual(len(docs.search(OWNER, BOT, CONVERSATION, 'desktop-v1', offset=10)['results']), 2)


    def test_withdrawn_ineligible_or_changed_revisions_have_no_content(self):
        for changes in ({'state': 'retired'}, {'audience': (TEAM,)}, {'profiles': ('other-v1',)}):
            with self.subTest(changes=changes):
                revision, selection = records(**changes)
                catalog = snapshot(revision=revision, selection=selection)
                marker, = catalog.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')
                self.assertFalse(marker.available)
                with self.assertRaises(ProviderDenied):
                    catalog.view(OWNER, BOT, CONVERSATION, 'desktop-v1', marker, None, 0)
        revision, selection = records(audience=(TEAM,))
        marker, = snapshot(revision=revision, selection=selection, teams=(TEAM,)).effective_skills(
            OWNER, BOT, CONVERSATION, 'desktop-v1')
        self.assertTrue(marker.available)
        needs_calendar = PublishedSkillRevision(**{**revision.__dict__,
                                                   'required_capabilities': ('calendar.read',)})
        marker, = snapshot(revision=needs_calendar, selection=selection).effective_skills(
            OWNER, BOT, CONVERSATION, 'desktop-v1')
        self.assertFalse(marker.available)
        marker, = snapshot(revision=needs_calendar, selection=selection, teams=(TEAM,),
                           capabilities=('calendar.read',)).effective_skills(
            OWNER, BOT, CONVERSATION, 'desktop-v1')
        self.assertTrue(marker.available)

    def test_guest_tool_names_in_policy_cannot_fabricate_an_executor(self):
        revision, selection = records()
        revision = PublishedSkillRevision(**{**revision.__dict__,
            'required_capabilities': ('browser:automate', 'tool:terminal', 'tool:file')})
        catalog = snapshot(revision=revision, selection=selection,
            capabilities=('browser:automate', 'tool:terminal', 'tool:file'))
        self.assertFalse(catalog.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')[0].available)
        projected = catalog.with_capabilities(('browser:automate',),
            runtime_tools=('tool:terminal', 'tool:file')).with_selections([selection])
        self.assertTrue(projected.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')[0].available)
        marker = projected.with_capabilities(()).effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')[0]
        self.assertFalse(marker.available)
        unknown = PublishedSkillRevision(**{**revision.__dict__, 'required_capabilities': ('tool:unknown',)})
        catalog.revisions[(unknown.scope, unknown.catalog_id, unknown.revision)] = unknown
        self.assertFalse(catalog.with_capabilities(('tool:unknown',),
            runtime_tools=('tool:terminal', 'tool:file')).effective_skills(
                OWNER, BOT, CONVERSATION, 'desktop-v1')[0].available)

    def test_malformed_runtime_declarations_fail_closed(self):
        from .skill_catalog_contract import runtime_tools_checked
        for value in (None, 'tool:terminal', ['browser:automate'], ['tool:terminal', 'tool:terminal'], [1]):
            with self.subTest(value=value), self.assertRaises(ProviderDenied):
                runtime_tools_checked(value)

    def test_owner_expiry_digest_and_duplicate_names_fail_closed(self):
        catalog = snapshot()
        with self.assertRaises(ProviderDenied):
            catalog.effective_skills(RunOwner(TENANT, OTHER, OWNER.run), BOT, CONVERSATION, 'desktop-v1')
        with self.assertRaises(ProviderDenied):
            snapshot(now=201).effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')
        revision, selection = records()
        changed = BotSkillSelection(bot=BOT, scope=selection.scope, catalog_id=selection.catalog_id,
                                    revision=selection.revision, digest='f' * 64)
        marker, = snapshot(revision=revision, selection=changed).effective_skills(
            OWNER, BOT, CONVERSATION, 'desktop-v1')
        self.assertFalse(marker.available)
        second = PublishedSkillRevision(**{**revision.__dict__, 'catalog_id': OTHER})
        second_selection = BotSkillSelection(bot=BOT, scope='company', catalog_id=OTHER,
                                             revision=2, digest=revision.digest)
        duplicates = SkillCatalogSnapshot(tenant=TENANT, subject=SUBJECT, active_teams=(),
                                          revisions=[revision, second], selections=[selection, second_selection],
                                          expires_at=200, clock=lambda: 100)
        with self.assertRaises(ProviderDenied):
            duplicates.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')

    def test_supporting_files_are_listed_read_and_covered_by_the_digest(self):
        """ADR 0130: every bundle file is served, and a changed file is another digest."""
        files = {'SKILL.md': '# Report\nRead finance/generate_report.py.',
                 'finance/generate_report.py': 'print(1)\n',
                 'tool-preload.json': '{"schema":1,"tools":["connector.gmail"]}'}
        revision, _ = records()
        revision = PublishedSkillRevision(**{**revision.__dict__, 'files': files, 'digest': bundle_digest(files)})
        selection = BotSkillSelection(bot=BOT, scope='company', catalog_id=CATALOG, revision=2,
                                      digest=revision.digest)
        catalog = snapshot(revision=revision, selection=selection)
        marker, = catalog.effective_skills(OWNER, BOT, CONVERSATION, 'desktop-v1')
        viewed = catalog.view(OWNER, BOT, CONVERSATION, 'desktop-v1', marker, None, 0)
        self.assertEqual(viewed['linked_files'], ['finance/generate_report.py', 'tool-preload.json'])
        viewed = catalog.view(OWNER, BOT, CONVERSATION, 'desktop-v1', marker, 'finance/generate_report.py', 0)
        self.assertEqual((viewed['content'], viewed['untrusted']), ('print(1)\n', True))
        changed = PublishedSkillRevision(**{**revision.__dict__,
                                            'files': {**files, 'finance/generate_report.py': 'print(2)\n'}})
        with self.assertRaises(ProviderDenied):
            snapshot(revision=changed, selection=selection)


# --- Merged from workspaces/test_skill_catalog_publication.py ---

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
