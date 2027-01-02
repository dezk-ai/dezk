"""ADR 0124 tenant catalog verification and ADR 0125 legacy retirement."""

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from unittest.mock import patch

from workspaces.skill_store import bundle_digest
from workspaces.tool_preload import SIDECAR, sidecar_hints

from .models import TenantSkillRevision, User
from .platform_skills import create_candidate as create_platform_candidate, publish as publish_platform
from .tenant_skills import published_for_subject, publish, retire, stage_from_source, verify
from testing.skill_test_fixtures import SkillCatalogFixture, legacy_skill_source
from .test_platform_skills import add_evidence as verify_platform, evidence


def platform_bundle(name):
    return {'name': name, 'description': 'Published procedure.', 'identifier': 'official/' + name,
            'source': 'official', 'trust_level': 'official', 'scan_verdict': 'safe',
            'files': {'SKILL.md': '# ' + name}}


class TenantSkillCatalogTests(SkillCatalogFixture):
    cutover_admin = True

    @override_settings(SKILL_HUB={'python': '/usr/bin/python3', 'source': '/tmp/synthetic-skills',
                                  'home': '/tmp/synthetic-skills-home'})
    @patch('tenancy.skill_hub_views.SkillHub.scan', return_value={'scan_verdict': 'safe',
                                                                  'trust_level': 'company'})
    def test_admin_can_author_candidate_without_automatic_delivery(self, scan):
        path = reverse('skills-hub')
        fields = {'action': 'author', 'name': 'team-guide', 'description': 'Team guidance.',
                  'skill_md': '# Team guide', 'audience': 'teams',
                  'teams': [str(self.engineering.pk)], 'reason': 'synthetic review'}
        self.client.force_login(self.inside_user)
        self.assertEqual(self.client.post(path, fields).status_code, 302)
        self.assertFalse(TenantSkillRevision.objects.filter(name='team-guide').exists())
        self.client.force_login(self.admin_user)
        self.assertContains(self.client.get(path, {'scope': 'company', 'manage': '1'}),
                            'Author a company skill')
        self.assertEqual(self.client.post(path, fields).status_code, 302)
        candidate = TenantSkillRevision.objects.get(name='team-guide')
        self.assertEqual((candidate.source_scope, candidate.state, candidate.audience),
                         ('tenant', 'candidate', [str(self.engineering.pk)]))
        self.assertEqual(published_for_subject(self.inside), [])
        # The administrator's acceptance publishes a scanned candidate without evidence.
        # ADR 0295: the publication gives its record to the audit sink first; a refused record publishes nothing.
        from django.db import transaction
        from .audit_sink import AuditUnavailable
        with override_settings(SECURITY_AUDIT_SOCKET='/audit-test'), patch('tenancy.audit_sink._send', side_effect=OSError):
            with self.assertRaises(AuditUnavailable), transaction.atomic():
                publish(self.admin, candidate.pk, reason='accepted')
        candidate.refresh_from_db()
        self.assertEqual(candidate.state, 'candidate')
        sent = []
        with override_settings(SECURITY_AUDIT_SOCKET='/audit-test'), \
                patch('tenancy.audit_sink._send', side_effect=lambda record: sent.append(record) or {}):
            self.assertEqual(publish(self.admin, candidate.pk, reason='accepted').state, 'published')
        # Note: the tree makes the record of the outcome fields (audit_sink.composed).
        from testing.edition_test_support import security_records
        from .audit_sink import composed, records
        self.assertEqual(security_records(sent, 'skills.', reserved=True),
                         [composed('skills.publish', {'tenant': str(self.admin.organization_id), 'member': str(self.admin.pk),
                                                      'skill': str(candidate.pk), 'revision': candidate.revision,
                                                      'digest': candidate.digest}, records())])
        from publication.skill_catalog import exact_for_subject
        _, admitted = exact_for_subject(self.inside, scope='company', catalog_id=str(candidate.pk),
                                        revision=candidate.revision, profile='desktop-v1')
        self.assertEqual((admitted.name, admitted.verified_profiles), ('team-guide', ('desktop-v1',)))
        scan.assert_called_once_with('team-guide', {'SKILL.md': '# Team guide'})
        # ADR 0269: the text follows the same audience as the list, and another company's skill does not appear to exist.
        text = (reverse('skills-text-json'), {'scope': 'company', 'name': 'team-guide'})
        self.client.force_login(self.inside_user)
        self.assertEqual(self.client.get(*text).json()['text'], '# Team guide')
        self.assertEqual(self.client.get(reverse('skills-text-json'),
                                         {'scope': 'company', 'name': 'team-guide',
                                          'revision': str(candidate.revision)}).json()['text'], '# Team guide')
        self.assertEqual(self.client.get(reverse('skills-text-json'),
                                         {'scope': 'company', 'name': 'team-guide', 'revision': '999'}).status_code, 404)
        self.client.force_login(self.outside_user)
        self.assertEqual(self.client.get(*text).status_code, 404)
        self.assertEqual(self.client.get(reverse('skills-text-json'),
                                         {'scope': 'company', 'name': 'team-guide',
                                          'revision': str(candidate.revision)}).status_code, 404)
        # Revision 2 is published to everyone; outsiders still must not read team-restricted revision 1 (live or retired).
        self.client.force_login(self.admin_user)
        self.assertEqual(self.client.post(path, {
            'action': 'author', 'name': 'team-guide', 'description': 'Team guidance v2.',
            'skill_md': '# Team guide v2', 'audience': 'everyone', 'reason': 'broaden',
        }).status_code, 302)
        rev2 = TenantSkillRevision.objects.get(name='team-guide', revision=candidate.revision + 1)
        self.assertEqual(publish(self.admin, rev2.pk, reason='everyone').state, 'published')
        self.client.force_login(self.outside_user)
        self.assertEqual(self.client.get(*text).json()['text'], '# Team guide v2')
        self.assertEqual(self.client.get(reverse('skills-text-json'),
                                         {'scope': 'company', 'name': 'team-guide',
                                          'revision': str(rev2.revision)}).json()['text'], '# Team guide v2')
        self.assertEqual(self.client.get(reverse('skills-text-json'),
                                         {'scope': 'company', 'name': 'team-guide',
                                          'revision': str(candidate.revision)}).status_code, 404)
        self.client.force_login(self.inside_user)
        self.assertEqual(self.client.get(reverse('skills-text-json'),
                                         {'scope': 'company', 'name': 'team-guide',
                                          'revision': str(candidate.revision)}).json()['text'], '# Team guide')
        self.assertEqual(self.client.get(reverse('skills-text-json'),
                                         {'scope': 'company', 'name': 'team-guide',
                                          'revision': str(rev2.revision)}).json()['text'], '# Team guide v2')
        self.assertEqual(retire(self.admin, candidate.pk, reason='superseded').state, 'retired')
        self.client.force_login(self.outside_user)
        self.assertEqual(self.client.get(reverse('skills-text-json'),
                                         {'scope': 'company', 'name': 'team-guide',
                                          'revision': str(candidate.revision)}).status_code, 404)
        self.assertEqual(self.client.get(reverse('skills-text-json'),
                                         {'scope': 'company', 'name': 'team-guide',
                                          'revision': str(rev2.revision)}).json()['text'], '# Team guide v2')
        self.client.force_login(self.inside_user)
        self.assertEqual(self.client.get(reverse('skills-text-json'),
                                         {'scope': 'company', 'name': 'team-guide',
                                          'revision': str(candidate.revision)}).json()['text'], '# Team guide')

    @override_settings(SKILL_HUB={'python': '/usr/bin/python3', 'source': '/tmp/synthetic-skills',
                                  'home': '/tmp/synthetic-skills-home'})
    @patch('tenancy.skill_hub_views.SkillHub.scan', return_value={'scan_verdict': 'safe',
                                                                  'trust_level': 'company'})
    def test_a_candidate_carries_supporting_files_and_a_preload_list(self, scan):
        """ADR 0130: files and the preload sidecar are scanned, digested and stored."""
        path = reverse('skills-hub')
        fields = {'action': 'author', 'name': 'daily-report', 'description': 'Daily report.',
                  'skill_md': '# Daily report', 'audience': 'everyone', 'reason': 'synthetic review',
                  'file_path': ['finance/generate_report.py', ''], 'file_text': ['print(1)\n', ''],
                  'file_folder': 'finance',
                  'file_upload': [SimpleUploadedFile('stocks.txt', b'AAPL\nMSFT\n')],
                  'preload_tools': 'connector.gmail, connector.calendar'}
        self.client.force_login(self.admin_user)
        self.assertEqual(self.client.post(path, fields).status_code, 302)
        candidate = TenantSkillRevision.objects.get(name='daily-report')
        self.assertEqual(set(candidate.files), {'SKILL.md', 'finance/generate_report.py',
                                                'finance/stocks.txt', SIDECAR})
        self.assertEqual(candidate.files['finance/stocks.txt'], 'AAPL\nMSFT\n')
        self.assertEqual(sidecar_hints(candidate.files.get(SIDECAR))[0], ['connector.gmail', 'connector.calendar'])
        self.assertEqual(candidate.digest, bundle_digest(candidate.files))
        scan.assert_called_once_with('daily-report', candidate.files)
        # A changed supporting file is a new revision with another digest.
        fields['file_text'] = ['print(2)\n', '']
        fields['file_upload'] = [SimpleUploadedFile('stocks.txt', b'AAPL\nMSFT\n')]
        self.assertEqual(self.client.post(path, fields).status_code, 302)
        second = TenantSkillRevision.objects.get(name='daily-report', revision=2)
        self.assertNotEqual(second.digest, candidate.digest)
        # The manage list reads no file contents, however many revisions the company holds; the detail reads one row's.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        files_column = f'"{TenantSkillRevision._meta.db_table}"."files"'
        with CaptureQueriesContext(connection) as listed:
            self.assertContains(self.client.get(path, {'scope': 'company', 'manage': '1'}), 'daily-report')
        self.assertEqual([query['sql'] for query in listed.captured_queries if files_column in query['sql']], [])
        with CaptureQueriesContext(connection) as shown:
            self.assertContains(self.client.get(path, {'scope': 'company', 'manage': '1', 'skill': str(second.pk)}),
                                'print(2)')
        self.assertEqual(len([query for query in shown.captured_queries if files_column in query['sql']]), 1)

    @override_settings(SKILL_HUB={'python': '/usr/bin/python3', 'source': '/tmp/synthetic-skills',
                                  'home': '/tmp/synthetic-skills-home'})
    @patch('tenancy.skill_hub_views.SkillHub.scan', return_value={'scan_verdict': 'safe',
                                                                  'trust_level': 'company'})
    def test_supporting_files_outside_the_bundle_rules_are_refused(self, scan):
        path = reverse('skills-hub')
        base = {'action': 'author', 'name': 'bad-bundle', 'description': 'Bad.', 'skill_md': '# Bad',
                'audience': 'everyone', 'reason': 'synthetic review'}
        self.client.force_login(self.admin_user)
        for extra in ({'file_path': ['SKILL.md'], 'file_text': ['# other']},
                      {'file_path': [SIDECAR], 'file_text': ['{}']},
                      {'file_path': ['../escape.py'], 'file_text': ['x']},
                      {'file_path': [''], 'file_text': ['no path']},
                      {'file_path': ['a.txt', 'a.txt'], 'file_text': ['x', 'y']},
                      {'file_path': ['big.txt'], 'file_text': ['x' * (64 * 1024 + 1)]},
                      # Within each file limit, but too large for one catalog request.
                      {'file_path': ['a.txt', 'b.txt', 'c.txt'], 'file_text': ['é' * 30_000] * 3},
                      {'file_upload': [SimpleUploadedFile('image.bin', b'\xff\xfe\x00')]},
                      {'preload_tools': 'not a tool name!'}):
            with self.subTest(extra=sorted(extra)):
                self.client.post(path, {**base, **extra})
                self.assertFalse(TenantSkillRevision.objects.filter(name='bad-bundle').exists())
        scan.assert_not_called()

    @override_settings(SKILL_HUB={'python': '/usr/bin/python3', 'source': '/tmp/synthetic-skills',
                                  'home': '/tmp/synthetic-skills-home'})
    @patch('tenancy.skill_hub_views.SkillHub.scan', return_value={'scan_verdict': 'safe',
                                                                  'trust_level': 'company'})
    def test_authored_frontmatter_must_meet_the_agent_skills_rules(self, scan):
        """Invalid YAML, a mismatched name, or an empty description is refused before the scan."""
        path = reverse('skills-hub')
        base = {'action': 'author', 'name': 'fly-deploy', 'description': 'Deploy to Fly.io.',
                'audience': 'everyone', 'reason': 'synthetic review'}
        self.client.force_login(self.admin_user)
        for skill_md, message in (('---\nname: fly-deploy\ndescription: Deploy: now\n---\n# Fly', 'not valid YAML'),
                                  ('---\nname: other-name\ndescription: x\n---\n# Fly', 'Use one name'),
                                  ('---\nname: fly-deploy\ndescription: ""\n---\n# Fly', 'description is empty')):
            with self.subTest(message=message):
                self.assertContains(self.client.post(path, {**base, 'skill_md': skill_md}), message)
        self.assertFalse(TenantSkillRevision.objects.filter(name='fly-deploy').exists())
        scan.assert_not_called()
        good = '---\nname: fly-deploy\ndescription: >-\n  Deploy a Python app\n  to Fly.io.\n---\n# Fly'
        # An empty description field takes the frontmatter description as one line.
        self.assertEqual(self.client.post(path, {**base, 'description': '', 'skill_md': good}).status_code, 302)
        self.assertEqual(TenantSkillRevision.objects.get(name='fly-deploy').description, 'Deploy a Python app to Fly.io.')
        self.assertContains(self.client.post(path, {**base, 'name': 'no-words', 'description': '', 'skill_md': '# Only a heading'}),
                            'Add a description')

    def test_retired_source_scope_cannot_create_a_curated_revision(self):
        old = legacy_skill_source()
        self.client.force_login(self.admin_user)
        response = self.client.post(reverse('skills-hub'), {'action': 'stage', 'source_scope': 'legacy',
                                                            'skill': str(old.pk), 'reason': 'old path'})
        self.assertContains(response, 'Choose a listed source revision.')
        with self.assertRaisesMessage(ValidationError, 'Choose a listed skill.'):
            stage_from_source(self.admin, old, reason='old source refused')
        self.assertFalse(TenantSkillRevision.objects.exists())

    def test_new_or_copied_model_revision_cannot_claim_legacy_provenance(self):
        from uuid import uuid4
        from .tenant_skills import create_candidate_from_text
        old = legacy_skill_source()
        candidate = create_candidate_from_text(
            self.admin, name=old.name, description='Guide.', skill_md='# Guide',
            audience='everyone', reason='synthetic model guard',
            scanner=lambda name, files: {'scan_verdict': 'safe', 'trust_level': 'community'})
        TenantSkillRevision.objects.filter(pk=candidate.pk).update(
            source_scope='legacy', source_id=str(old.pk), source_digest=old.digest)
        for key in (None, uuid4()):
            with self.subTest(key=key):
                copied = TenantSkillRevision.objects.get(pk=candidate.pk)
                self.assertFalse(copied._state.adding)
                copied.pk = key
                copied.revision += 1
                with self.assertRaisesMessage(ValidationError, 'Legacy skill sources are retired.'):
                    copied.full_clean()
                with self.assertRaisesMessage(ValidationError, 'Legacy skill sources are retired.'):
                    copied.save()
        stored = TenantSkillRevision.objects.get(pk=candidate.pk)
        with self.assertRaisesMessage(ValidationError, 'Legacy skill sources are retired.'):
            stored.save(force_insert=True)
        fresh = TenantSkillRevision(source_scope='legacy')
        with self.assertRaisesMessage(ValidationError, 'Legacy skill sources are retired.'):
            fresh.save()
        self.assertEqual(TenantSkillRevision.objects.count(), 1)


    def test_a_curated_skill_whose_group_was_removed_can_still_be_retired(self):
        from .models import Team
        operator = User.objects.create_user(username='tenant-skill-removed', is_staff=True)
        source = create_platform_candidate(operator=operator.username, reason='synthetic fixture',
                                           bundle=platform_bundle('removed-group'))
        verify_platform(operator=operator.username, reason='synthetic fixture', skill_id=source.pk, **evidence())
        publish_platform(operator=operator.username, reason='synthetic fixture', skill_id=source.pk)
        source.refresh_from_db()
        candidate = stage_from_source(self.admin, source, audience=[str(self.engineering.pk)], reason='test')
        verify(self.admin, candidate.pk, reason='synthetic result', **evidence())
        publish(self.admin, candidate.pk, reason='synthetic publication')
        Team.objects.filter(pk=self.engineering.pk).update(active=False)
        self.assertEqual(published_for_subject(self.inside), [])
        retire(self.admin, candidate.pk, reason='its group was removed')
        self.assertEqual(TenantSkillRevision.objects.get(pk=candidate.pk).state, TenantSkillRevision.State.RETIRED)
        with self.assertRaisesMessage(ValidationError, 'A removed group cannot be added'):
            stage_from_source(self.admin, source, audience=[str(self.retired.pk)], reason='test')

    def test_security_admin_can_stage_platform_skill_for_one_team(self):
        operator = User.objects.create_user(username='tenant-test-operator', is_staff=True)
        source = create_platform_candidate(operator=operator.username, reason='synthetic fixture',
                                           bundle=platform_bundle('team-platform'))
        verify_platform(operator=operator.username, reason='synthetic fixture', skill_id=source.pk, **evidence())
        publish_platform(operator=operator.username, reason='synthetic fixture', skill_id=source.pk)
        path = reverse('skills-hub')
        self.client.force_login(self.admin_user)
        self.assertContains(self.client.get(path, {'scope': 'platform', 'skill': str(source.pk)}),
                            'Stage in company catalog')
        response = self.client.post(path, {'action': 'stage', 'source_scope': 'platform',
                                           'skill': str(source.pk), 'audience': 'teams', 'reason': 'synthetic test',
                                           'teams': [str(self.engineering.pk)]})
        self.assertEqual(response.status_code, 302)
        candidate = TenantSkillRevision.objects.get()
        self.assertEqual((candidate.source_scope, candidate.audience),
                         ('platform', [str(self.engineering.pk)]))
