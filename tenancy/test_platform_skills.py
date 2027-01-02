"""ADR 0124 platform curation checks at the operator/tenant boundary."""
from django.core.exceptions import ValidationError
from django.test import TestCase
from testing.edition_test_support import as_open_edition

from testing.edition_test_support import operator_history

from .models import Membership, Organization, PlatformSkill, User
from .operator_actions import ConsoleDenied
from .platform_skills import create_candidate, publish


def bundle(name='grill-me', scan='safe'):
    return {'name': name, 'description': 'Interview a plan.', 'identifier': 'official/software-development/' + name,
            'source': 'official', 'trust_level': 'official', 'scan_verdict': scan,
            'files': {'SKILL.md': f'---\nname: {name}\n---\nAsk plan questions.'}}


def evidence(**changes):
    return {'profile': 'desktop-v1', 'report_sha256': 'a' * 64, 'scenario': 'synthetic interview',
            'guest_image': 'sha256:' + 'b' * 64, 'tool_contract': 'host-tools-v1',
            'required_executables': [], 'required_packages': [], 'network': 'none',
            'permissions': [], 'model_families': ['gpt-5.6-luna'], 'limitations': 'One synthetic prompt',
            **changes}


def add_evidence(*, operator, reason, skill_id, **values):
    """The evidence of a synthetic qualification on a revision, as an extension records it (docs/editions.md). The open
    edition writes no evidence; the open checks of the stored record apply."""
    from django.utils import timezone
    row = PlatformSkill.objects.get(pk=skill_id)
    row.verification = [*row.verification, {**values, 'bundle_digest': row.digest, 'tester': operator,
                                            'result': 'passed', 'checked_at': timezone.now().isoformat()}]
    row.state = PlatformSkill.State.VERIFIED
    row.save(update_fields=['verification', 'state'])
    return row


def stored_state(row, state):
    """A revision in a stored state that only an extension writes."""
    row.state = state
    row.save(update_fields=['state'])
    return row


class PlatformSkillTests(TestCase):
    def setUp(self):
        # Note: the fields that each operator action gives its history writer.
        self.history = self.enterContext(operator_history())
        self.operator = User.objects.create_user(username='platform-operator', is_staff=True)
        self.member = User.objects.create_user(username='tenant-member')
        self.tenant = Organization.objects.create(name='Private Tenant', slug='private-tenant')
        Membership.objects.create(user=self.member, organization=self.tenant)

    def test_a_verification_names_exact_models_not_family_revisions(self):
        from django.core.exceptions import ValidationError
        from .platform_skills import checked_models
        self.assertEqual(checked_models(['claude-sonnet-5', 'gpt-5.6-luna']), ['claude-sonnet-5', 'gpt-5.6-luna'])
        self.assertEqual(checked_models([]), [])
        for value in (['claude-sonnet-r8'], ['claude-sonnet'], 'claude-sonnet-5'):
            with self.subTest(value=value), self.assertRaisesRegex(ValidationError, 'exact model ids'):
                checked_models(value)

    def test_only_an_operator_can_publish_a_scanned_revision_with_synthetic_evidence(self):
        published_rows = lambda: list(PlatformSkill.objects.filter(state=PlatformSkill.State.PUBLISHED))
        with self.assertRaises(ConsoleDenied):
            create_candidate(operator=self.member.username, reason='test', bundle=bundle())
        candidate = create_candidate(operator=self.operator.username, reason='test import', bundle=bundle())
        self.assertEqual((candidate.state, published_rows()), (PlatformSkill.State.CANDIDATE, []))
        # A bundle that cannot reach agents in one catalog request is refused, with its size.
        large = bundle('too-large')
        large['files'] = {**large['files'], **{name: 'é' * 30_000 for name in ('a.md', 'b.md', 'c.md')}}
        with self.assertRaisesMessage(ValidationError, 'too large for agents to read'):
            create_candidate(operator=self.operator.username, reason='test import', bundle=large)
        self.assertFalse(PlatformSkill.objects.filter(name='too-large').exists())
        # Acceptance publishes a safely scanned candidate; a scan that is not safe does not.
        caution = create_candidate(operator=self.operator.username, reason='flagged', bundle=bundle('flagged', scan='caution'))
        with self.assertRaises(ValidationError):
            publish(operator=self.operator.username, reason='not safe', skill_id=caution.pk)
        # Stored evidence that is not a digest is refused when the revision is saved.
        with self.assertRaises(ValidationError):
            add_evidence(operator=self.operator.username, reason='bad evidence', skill_id=candidate.pk,
                         **evidence(report_sha256='not-a-digest'))
        verified = add_evidence(operator=self.operator.username, reason='observed synthetic run',
                                skill_id=candidate.pk, **evidence())
        self.assertEqual(verified.verification[0]['bundle_digest'], candidate.digest)
        published = publish(operator=self.operator.username, reason='ready for customer catalog', skill_id=candidate.pk)
        self.assertEqual([row.pk for row in published_rows()], [published.pk])
        self.assertEqual([row['action'] for row in self.history],
                         ['platform_skill.candidate', 'platform_skill.candidate', 'platform_skill.published'])
        published.files = {'SKILL.md': 'replaced'}
        with self.assertRaises(ValidationError):
            published.save()

    def test_unscanned_or_tenant_sourced_content_cannot_be_published_globally(self):
        scanned = create_candidate(operator=self.operator.username, reason='restored content', bundle=bundle('restored'))
        from publication.skill_catalog import exact_for_subject
        from workspaces.firecracker import ProviderDenied
        member = Membership.objects.get(user=self.member, organization=self.tenant)
        with self.assertRaises(ProviderDenied):
            exact_for_subject(member, scope='platform', catalog_id=str(scanned.pk),
                              revision=scanned.revision, profile='desktop-v1')
        candidate = create_candidate(operator=self.operator.username, reason='draft', bundle=bundle(scan='unscanned'))
        with self.assertRaises(ValidationError):
            add_evidence(operator=self.operator.username, reason='no scan', skill_id=candidate.pk, **evidence())
        # Note: the open edition stores no state of the part read_only_skills.
        with self.assertRaises(ValidationError), as_open_edition():
            stored_state(scanned, PlatformSkill.State.UNVERIFIED)
        private = {**bundle('private'), 'identifier': 'company:private', 'source': 'company'}
        with self.assertRaises(ValidationError):
            create_candidate(operator=self.operator.username, reason='wrong scope', bundle=private)
        # An install's refresh publishes only what the build scan passed, with a new revision and a history
        # step, and it deletes and retires nothing. An operator's retirement (a stored state) stands.
        import io
        import json
        import sys
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from django.conf import settings
        from tenancy.management.commands import refresh_platform_seeds
        from workspaces.skill_hub import SkillHub
        from workspaces.skill_store import bundle_digest
        sys.path.insert(0, str(settings.BASE_DIR / 'scripts'))
        from seed_scan import scan
        bundles = refresh_platform_seeds.seed_bundles()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'seed-scan.json'
            path.write_text(json.dumps({'schema': 1, 'seeds': {
                item['name']: {'digest': bundle_digest(item['files']), 'verdict': 'safe'} for item in bundles}}))
            with patch.object(refresh_platform_seeds, 'SCAN', path):
                first = refresh_platform_seeds.refresh(self.operator.username, 'Release seeds')
        self.assertEqual(len(first['published']), len(bundles))
        stored_state(PlatformSkill.objects.get(name='helpdesk-triage'), PlatformSkill.State.RETIRED)
        retired_recap = PlatformSkill.objects.get(name='meeting-recap')
        stored_state(retired_recap, PlatformSkill.State.RETIRED)
        republish_map = {'meeting-recap': frozenset({retired_recap.digest})}
        edited = {name: next(item for item in bundles if item['name'] == name)
                  for name in ('meeting-prep', 'meeting-recap', 'decision-brief', 'contract-review', 'helpdesk-triage')}
        for item in edited.values():
            item['files'] = {**item['files'], 'SKILL.md': item['files']['SKILL.md'] + '\nA later line.\n'}
        scans = {item['name']: {'digest': bundle_digest(item['files']), 'verdict': 'safe'} for item in bundles
                 if item['name'] != 'decision-brief'}
        scans['contract-review']['verdict'] = 'refused'
        rows = PlatformSkill.objects.count()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'seed-scan.json'
            path.write_text(json.dumps({'schema': 1, 'seeds': scans}))
            with patch.object(refresh_platform_seeds, 'SCAN', path), \
                    patch.object(refresh_platform_seeds, 'seed_bundles', return_value=bundles):
                result = refresh_platform_seeds.refresh(self.operator.username, 'Refresh from the release',
                                                        republish=republish_map)
                self.assertEqual(refresh_platform_seeds.refresh(self.operator.username, 'Again',
                                                                republish=republish_map)['published'], [])
                # Retiring the restored revision keeps it retired even when a later release changes its digest.
                restored_recap = PlatformSkill.objects.filter(name='meeting-recap').order_by('-revision').first()
                self.assertEqual((restored_recap.revision, restored_recap.state), (2, PlatformSkill.State.PUBLISHED))
                stored_state(restored_recap, PlatformSkill.State.RETIRED)
                self.assertEqual(refresh_platform_seeds.refresh(self.operator.username, 'Named', {'meeting-recap'},
                                                                republish=republish_map),
                                 {'published': [], 'kept': 0, 'left_out': [{'name': 'meeting-recap', 'why': 'retired'}]})
                later_recap = {**edited['meeting-recap'], 'files': {
                    **edited['meeting-recap']['files'],
                    'SKILL.md': edited['meeting-recap']['files']['SKILL.md'] + '\nYet another line.\n',
                }}
                later_scans = {**scans, 'meeting-recap': {'digest': bundle_digest(later_recap['files']), 'verdict': 'safe'}}
                path.write_text(json.dumps({'schema': 1, 'seeds': later_scans}))
                with patch.object(refresh_platform_seeds, 'seed_bundles', return_value=[later_recap]):
                    self.assertEqual(refresh_platform_seeds.refresh(self.operator.username, 'Later release',
                                                                    republish=republish_map),
                                     {'published': [], 'kept': 0, 'left_out': [{'name': 'meeting-recap', 'why': 'retired'}]})
                path.write_text(json.dumps({'schema': 1, 'seeds': scans}))
                # ADR 0247 amendment of 2026-11-10: an install's --release-skills run publishes every seed,
                # so a new or rebuilt company holds the whole platform catalog with no click.
                from django.core.management import call_command
                with patch.object(refresh_platform_seeds, 'refresh', return_value={}) as release_run:
                    call_command('refresh_platform_seeds', '--release-skills', operator=self.operator.username,
                                 reason='Release skills', stdout=io.StringIO())
                self.assertEqual(release_run.call_args.args[2:], (None,))
                self.assertEqual(refresh_platform_seeds.refresh(self.operator.username, 'Named', {'helpdesk-triage'},
                                                                republish=republish_map),
                                 {'published': [], 'kept': 0, 'left_out': [{'name': 'helpdesk-triage', 'why': 'retired'}]})
            with patch.object(refresh_platform_seeds, 'SCAN', path.with_name('absent')), \
                    patch.object(refresh_platform_seeds, 'seed_bundles', return_value=bundles):
                self.assertEqual({item['why'] for item in refresh_platform_seeds.refresh(
                    self.operator.username, 'No scan file', republish=republish_map)['left_out']}, {'no-scan', 'retired'})
        self.assertEqual(result, {'published': ['meeting-prep', 'meeting-recap'], 'kept': len(bundles) - 5, 'left_out': [
            {'name': 'contract-review', 'why': 'scan-refused'}, {'name': 'decision-brief', 'why': 'no-scan'},
            {'name': 'helpdesk-triage', 'why': 'retired'}]})
        self.assertEqual(PlatformSkill.objects.count(), rows + 2)
        self.assertEqual([(row['action'], row['reason']) for row in self.history].count(
            ('platform_skill.published', 'Refresh from the release')), 2)
        # The build's scan records the digest of the seed files and the verdict.
        seeds = settings.BASE_DIR / 'scripts' / 'platform_skill_seeds'
        worker = lambda request: {'ok': True, 'result': {'scan_verdict': 'safe', 'trust_level': 'community'}} \
            if request['name'] != 'contract-review' else {'ok': False, 'error': 'caution'}
        report = scan(seeds, SkillHub(None, worker=worker))
        self.assertEqual({name: item['verdict'] for name, item in report.items() if item['verdict'] != 'safe'},
                         {'contract-review': 'refused'})
        self.assertEqual(report['meeting-prep']['digest'], bundle_digest(
            next(item for item in refresh_platform_seeds.seed_bundles() if item['name'] == 'meeting-prep')['files']))
        # Each seed fits one catalog request line; a larger one reaches no member (dev, 2026-11-07).
        from publication.content_publisher import catalog_frame_fits
        from workspaces.skill_catalog_contract import PublishedSkillRevision
        from uuid import UUID
        self.assertEqual([item['name'] for item in refresh_platform_seeds.seed_bundles() if not catalog_frame_fits(
            PublishedSkillRevision(scope='platform', catalog_id=str(UUID(int=1)), revision=1, name=item['name'],
                                   description=item['description'], digest='0' * 64, files=item['files'],
                                   audience=(), state='published', required_capabilities=('tool:terminal',),
                                   verified_profiles=('desktop-v1',), catalog_readable=True))], [])
