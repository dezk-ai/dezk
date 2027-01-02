"""Member-facing scope and eligibility checks for the Skills Hub page."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from testing.membership_test_fixtures import cutover_roles
from .models import Membership, Organization, User
from .platform_skills import create_candidate, publish
from .test_platform_skills import add_evidence as add_verification, evidence


def bundle(name):
    return {'name': name, 'description': 'Test procedure.', 'identifier': 'official/' + name,
            'source': 'official', 'trust_level': 'official', 'scan_verdict': 'safe',
            'files': {'SKILL.md': '# ' + name}}


class SkillHubPageTests(TestCase):
    def setUp(self):
        self.operator = User.objects.create_user(username='skill-operator', is_staff=True)
        self.admin_user = User.objects.create_user(username='skill-admin')
        self.member_user = User.objects.create_user(username='skill-member')
        self.foreign_user = User.objects.create_user(username='foreign-admin')
        self.company = Organization.objects.create(name='Skill Company', slug='skill-company')
        self.foreign = Organization.objects.create(name='Foreign Company', slug='foreign-company')
        self.admin = Membership.objects.create(user=self.admin_user, organization=self.company,
                                               role=Membership.Role.SECURITY_ADMIN)
        Membership.objects.create(user=self.member_user, organization=self.company)
        self.foreign_admin = Membership.objects.create(user=self.foreign_user, organization=self.foreign,
                                                       role=Membership.Role.SECURITY_ADMIN)
        cutover_roles(self.admin)
        self.client.force_login(self.member_user)

    def test_only_published_platform_entries_are_visible_to_a_member(self):
        candidate = create_candidate(operator=self.operator.username, reason='synthetic fixture', bundle=bundle('draft'))
        public = create_candidate(operator=self.operator.username, reason='synthetic fixture', bundle=bundle('published'))
        add_verification(operator=self.operator.username, reason='synthetic fixture', skill_id=public.pk,
                         **evidence(scenario='synthetic case'))
        publish(operator=self.operator.username, reason='synthetic fixture', skill_id=public.pk)
        # ADR 0269: a member browses in the agent's Skills list, and the page belongs to a company administrator.
        self.assertRedirects(self.client.get(reverse('skills-hub')), reverse('home'), fetch_redirect_response=False)
        self.assertRedirects(self.client.post(reverse('skills-hub'), {'action': 'publish'}), reverse('home'),
                             fetch_redirect_response=False)
        self.client.force_login(self.admin_user)
        # A change is a POST only: a GET that names an action is refused.
        self.assertEqual(self.client.get(reverse('skills-hub'), {'action': 'publish'}).status_code, 405)
        page = self.client.get(reverse('skills-hub'))
        self.assertContains(page, 'published')
        self.assertEqual(page.context['platform_count'], 1)
        # The list names each skill once, at its newest revision. The older one stays one link away.
        newer = create_candidate(operator=self.operator.username, reason='synthetic fixture',
                                 bundle={**bundle('published'), 'files': {'SKILL.md': '# published again'}})
        add_verification(operator=self.operator.username, reason='synthetic fixture', skill_id=newer.pk,
                         **evidence(scenario='synthetic case'))
        publish(operator=self.operator.username, reason='synthetic fixture', skill_id=newer.pk)
        latest = self.client.get(reverse('skills-hub'))
        self.assertEqual([(row.name, row.revision) for row in latest.context['rows']],
                         [('published', newer.revision)])
        self.assertEqual(latest.context['platform_count'], 1)
        self.assertContains(latest, 'Show all revisions')
        shown = self.client.get(reverse('skills-hub'), {'revisions': 'all'})
        self.assertEqual([row.revision for row in shown.context['rows'] if row.name == 'published'],
                         [newer.revision, public.revision])
        self.assertContains(shown, 'Show only the latest revisions')
        self.assertContains(self.client.get(reverse('skills-hub'), {'skill': str(public.pk)}), public.digest)
        newer.delete()
        self.assertNotContains(page, 'draft')
        with CaptureQueriesContext(connection) as queries:
            platform_list = self.client.get(reverse('skills-hub'), {'scope': 'platform'})
        self.assertEqual(platform_list.status_code, 200)
        self.assertContains(platform_list, 'published')
        platform_selects = [q['sql'] for q in queries
                            if 'tenancy_platformskill' in q['sql'] and q['sql'].lstrip().upper().startswith('SELECT')]
        self.assertTrue(platform_selects)
        for sql in platform_selects:
            self.assertNotIn('"tenancy_platformskill"."files"', sql)
        detail = self.client.get(reverse('skills-hub'), {'scope': 'platform', 'skill': str(public.pk)})
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, '# published')
        self.assertContains(detail, 'desktop-v1')
        self.assertContains(detail, public.digest)
        self.assertEqual(self.client.get(reverse('skills-hub'), {'scope': 'platform', 'skill': str(candidate.pk)}).status_code, 404)
        self.client.force_login(self.member_user)
        # The composer's /skills search and add read only the selectable published entries.
        listed = self.client.get(reverse('skills-catalog-json')).json()['skills']
        self.assertEqual([(row['scope'], row['name'], row['id'], row['revision']) for row in listed],
                         [('platform', 'published', str(public.pk), public.revision)])
        self.assertEqual(self.client.get(reverse('skills-catalog-json'), {'q': 'nothing'}).json(), {'skills': []})
        self.assertEqual(self.client.post(reverse('skills-catalog-json')).status_code, 405)
        # ADR 0269: the page's list reads the same entries, and it opens the text.
        browsed = self.client.get(reverse('skills-catalog-json'), {'browse': '1'}).json()['skills']
        self.assertEqual(browsed, listed)
        text = reverse('skills-text-json')
        self.assertEqual(self.client.get(text, {'scope': 'platform', 'name': 'published'}).json()['name'], 'published')
        self.assertEqual(self.client.get(text, {'scope': 'platform', 'name': 'published'}).json()['revision'], public.revision)
        self.assertIn('published', self.client.get(text, {'scope': 'platform', 'name': 'published'}).json()['text'])
        self.assertEqual(self.client.get(text, {'scope': 'platform', 'name': 'published', 'revision': str(public.revision)}).json()['revision'], public.revision)
        self.assertEqual(self.client.get(text, {'scope': 'platform', 'name': 'published', 'revision': '999'}).status_code, 404)
        self.assertEqual(self.client.get(text, {'scope': 'platform', 'name': 'published', 'revision': 'abc'}).status_code, 404)
        self.assertEqual(self.client.get(text, {'scope': 'platform', 'name': 'published', 'revision': '0'}).status_code, 404)
        self.assertEqual(self.client.get(text, {'scope': 'platform', 'name': 'draft', 'revision': '1'}).status_code, 404)
        self.assertEqual(self.client.get(text, {'scope': 'platform', 'name': 'draft'}).status_code, 404)
        self.assertEqual(self.client.get(text, {'scope': 'hermes', 'name': 'published'}).status_code, 404)
        # ADR 0247: a hub revision shows with no local row, and a click saves one signed, checked copy.
        import base64
        import json
        from unittest.mock import patch
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        from django.core.cache import cache
        from tenancy import skill_hub_pull
        from tenancy.models import PlatformSkill
        from workspaces import skill_hub_contract as files
        from workspaces.test_skill_hub import hub_index
        from workspaces.skill_store import bundle_digest
        signer = Ed25519PrivateKey.generate()
        keys = {'k1': base64.b64encode(signer.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode()}

        def text(description, version):
            return {'SKILL.md': f'---\nname: published\ndescription: {description}\nversion: {version}\n'
                                'metadata:\n  dezk:\n    edition: open\n---\n'}

        def stored(revision, files):
            return PlatformSkill.objects.create(
                name='published', revision=revision, description='Seed.', identifier='platform:published',
                source='platform', trust_level='platform', scan_verdict='safe', files=files, digest=bundle_digest(files),
                state=PlatformSkill.State.PUBLISHED, created_by=self.operator)

        def hosting(*listed):
            hosted.update({files.bundle_key(item): json.dumps({**item, 'scan_verdict': 'safe', 'files': body}).encode()
                           for item, body in listed if body})
            hosted['skills/index.json'] = hub_index(signer, 'k1', {'schema': files.SCHEMA,
                                                                  'skills': [item for item, _body in listed]})
            cache.clear()

        def entry(name, revision, body):
            return {'name': name, 'description': 'New.', 'revision': revision, 'digest': bundle_digest(body),
                    'compatibility': 1}

        def catalog(**query):
            return {row['name']: row for row in self.client.get(reverse('skills-catalog-json'), query).json()['skills']}

        def hub_copy(name):
            return self.client.post(reverse('skills-hub-copy'), json.dumps({'name': name}),
                                    content_type='application/json').json()
        seed = stored(public.revision + 1, text('Seed.', '1.0.1'))
        changed, hosted = text('New.', '1.0.2'), {}
        new = entry('brand-new', 1, changed)
        hosting((entry('published', 9, changed), changed), (new, changed))
        with self.settings(SKILLS_HUB_READ=True), patch.multiple(files, HUB_ORIGIN='https://hub.test', HUB_KEYS=keys), \
                patch.object(skill_hub_pull, '_read', lambda path, limit: hosted[path]):
            # A search keeps the install's own row; the Update check gets the newer hub revision.
            self.assertEqual((catalog()['published']['id'], catalog()['brand-new']['hub']), (str(seed.pk), True))
            hub_rows = catalog(names='published')
            self.assertEqual({key: hub_rows['published'][key] for key in ('id', 'hub', 'revision')},
                             {'id': '', 'hub': True, 'revision': seed.revision + 1})
            copied = hub_copy('published')['skill']
            self.assertEqual(copied['revision'], seed.revision + 1)
            self.assertEqual(PlatformSkill.objects.get(pk=copied['id']).digest, bundle_digest(changed))
            self.assertEqual(hub_copy('published')['skill'], copied)
            self.assertEqual(catalog(names='published')['published']['id'], copied['id'])
            # A development install publishes a newer seed first. The older
            # text that this install held is not an update.
            local = stored(copied['revision'] + 1, text('Ahead.', '1.0.3'))
            self.assertEqual((catalog(names='published')['published']['id'], catalog()['published'].get('hub')),
                             (str(local.pk), None))
            self.assertEqual(hub_copy('published')['skill']['id'], str(local.pk))
            # A hub that lags the release has a text that this install never held, with a lower version.
            behind = text('Behind.', '1.0.2.1')
            hosting((entry('published', 10, behind), behind), (new, None))
            self.assertEqual(catalog(names='published')['published']['id'], str(local.pk))
            self.assertEqual(hub_copy('published')['skill']['id'], str(local.pk))
            self.assertEqual(PlatformSkill.objects.filter(name='published').count(), 4)
            # A version is dotted numbers, quoted or not, in `version` or `metadata.version`; nothing else ranks.
            self.assertEqual([skill_hub_pull.version(text('X.', value)) for value in ('1.0.30', '2.0', '"1.8.3"', 'x')],
                             [(1, 0, 30), (2,), (1, 8, 3), None])
            self.assertEqual([skill_hub_pull.version({'SKILL.md': body}) for body in (
                '# published', '---\nname: published\nmetadata:\n  version: "1.8.3"\n---\n')], [None, (1, 8, 3)])
            local.delete()
            hosted[files.bundle_key(new)] = hosted['skills/index.json']  # Not a bundle.
            self.assertIn('refused', hub_copy('brand-new'))
            self.assertFalse(PlatformSkill.objects.filter(name='brand-new').exists())
            hosted[files.bundle_key(new)] = json.dumps({**new, 'scan_verdict': 'safe', 'files': changed}).encode()
            self.assertEqual(hub_copy('brand-new')['skill']['name'], 'brand-new')
            PlatformSkill.objects.filter(name='brand-new').delete()
            # One hub (owner, 2026-11-28, in place of an internal issue): the open edition reads the same hub and offers, lists and
            # copies only a text tagged open in its SKILL.md; no tag fails closed. The commercial edition takes each.
            paid = {'SKILL.md': '---\nname: paid\ndescription: Paid.\nversion: 1.0.0\nmetadata:\n  dezk:\n'
                                '    edition: commercial\n---\n'}
            plain = {'SKILL.md': '---\nname: plain\ndescription: Plain.\nversion: 1.0.0\n---\n'}
            hosting((entry('paid', 1, paid), paid), (entry('plain', 1, plain), plain), (new, changed))
            def hub_names():
                return sorted(name for name, row in catalog().items() if row.get('hub'))
            with patch.object(skill_hub_pull, '_takes_each', lambda: False):
                self.assertEqual((hub_names(), catalog(q='paid'), hub_copy('paid'), hub_copy('plain')),
                                 (['brand-new'], {}, *[{'refused': skill_hub_pull.UNAVAILABLE}] * 2))
                # The locked copy checks the bundle that it would save: a stale cache that calls the text untagged
                # does not copy it.
                cache.set(skill_hub_pull.TEXT_KEY + bundle_digest(paid), {'version': [1], 'edition': None}, 60)
                self.assertIn('refused', hub_copy('paid'))
                self.assertFalse(PlatformSkill.objects.filter(name='paid').exists())
            with patch.object(skill_hub_pull, '_takes_each', lambda: True):
                self.assertEqual((hub_names(), hub_copy('paid')['skill']['name']), (['brand-new', 'paid', 'plain'], 'paid'))
            PlatformSkill.objects.filter(name='paid').delete()
        seed.delete()
        PlatformSkill.objects.filter(pk=copied['id']).delete()
        cache.clear()
        # Exact names find the current revision; part of a name finds nothing.
        self.assertEqual(self.client.get(reverse('skills-catalog-json'), {'names': 'other,published'}).json()['skills'], listed)
        self.assertEqual(self.client.get(reverse('skills-catalog-json'), {'names': 'publish'}).json(), {'skills': []})
        # In a live check, an agent's seven skill names were 115 bytes, over the search box's bound, so no Update
        # showed.
        many = ','.join([f'{index}' + 'x' * 63 for index in range(14)] + ['other', 'published'])
        self.assertEqual(self.client.get(reverse('skills-catalog-json'), {'names': many}).json()['skills'], listed)
        self.assertEqual(self.client.get(reverse('skills-catalog-json'), {'names': many + ',' + 'y' * 120}).status_code, 404)

    @override_settings(SKILL_HUB=None)
    def test_public_scope_without_worker_does_not_offer_results(self):
        public = self.client.get(reverse('skills-public-json')).json()
        self.assertEqual(public['skills'], [])
        self.assertIn('unavailable', public['error'])
        self.assertEqual(self.client.get(reverse('skills-public-json'), {'q': 'x' * 101}).status_code, 404)
        self.client.force_login(self.admin_user)
        self.assertEqual(self.client.get(reverse('skills-hub'), {'scope': 'hermes'}).status_code, 404)
        self.assertEqual(self.client.get(reverse('skills-hub'), {'scope': 'other'}).status_code, 404)

    @override_settings(SKILL_HUB='/tmp/synthetic-skill-hub.sock')
    @patch('tenancy.skill_hub_views.SkillHub')
    def test_only_explicit_public_query_reaches_native_worker(self, hub):
        row = {key: bundle('docx')[key] for key in ('name', 'description', 'identifier', 'source', 'trust_level')}
        row.update(publisher='', installable=True, install_reason='')
        gmail = {**row, 'source': 'skills.sh', 'identifier': 'skills-sh/googleworkspace/cli/gws-gmail-read',
                 'publisher': 'googleworkspace'}
        bundled = {**row, 'source': 'skills.sh', 'identifier': 'skills-sh/nousresearch/hermes-agent/google-workspace',
                   'publisher': 'nousresearch'}
        hub.return_value.search.return_value = [row, {**row, 'identifier': 'https://example.com/skill'}, gmail,
            {**gmail, 'identifier': 'skills-sh/other/cli/gws-gmail-read', 'publisher': 'other'}, bundled,
            {**row, 'identifier': 'official/unknown', 'publisher': 'nousresearch'}]
        # ADR 0269: nothing leaves the install with no search, and the company's switch still holds the install.
        public = reverse('skills-public-json')
        self.assertEqual(self.client.get(public).json(), {'error': None, 'skills': []})
        hub.assert_not_called()
        with TemporaryDirectory() as source, self.settings(SKILL_HUB={'source': source}):
            for path in ('optional-skills/docx', 'skills/productivity/google-workspace'):
                directory = Path(source, path)
                directory.mkdir(parents=True)
                (directory / 'SKILL.md').write_text('# Test skill\n')
            found = self.client.get(public, {'q': 'docx'}).json()['skills']
        hub.return_value.search.assert_called_once_with('docx')
        self.assertEqual([(row['identifier'], row['installable'], bool(row['reason'])) for row in found[:2]],
                         [('official/docx', False, True), ('https://example.com/skill', False, True)])
        self.assertEqual([row['source_label'] for row in found], [
            'Official Hermes', 'Public', 'googleworkspace/cli', 'other/cli', 'Hermes bundled copy available', 'Public'])
        self.assertIn('/blob/705fb0ecac6f4249679958f6325b809b63fdde17/', found[2]['install_test']['url'])
        self.assertEqual([row['name'] for row in found if row['install_test']], [gmail['name']])
        self.assertEqual(self.client.post(public).status_code, 405)


    @override_settings(SKILL_HUB='/tmp/synthetic-skill-hub.sock')
    @patch('tenancy.skill_hub_views.SkillHub')
    def test_missing_native_publisher_stays_noninstallable_with_its_reason(self, hub):
        hub.return_value.search.return_value = [{'name': 'internal-comms-anthropic', 'description': 'Community skill.',
            'source': 'clawhub', 'identifier': 'internal-comms-anthropic', 'trust_level': 'community',
            'publisher': '', 'installable': False, 'install_reason': 'The source did not provide a publisher identity.'}]
        row = self.client.get(reverse('skills-public-json'), {'q': 'internal-comms'}).json()['skills'][0]
        self.assertEqual((row['identifier'], row['installable'], row['reason']),
                         ('internal-comms-anthropic', False, 'The source did not provide a publisher identity.'))

    @override_settings(SKILL_HUB='/tmp/synthetic-skill-hub.sock')
    @patch('tenancy.skill_hub_views.SkillHub')
    @patch('tenancy.company_controls.settings_for', return_value={'skill_hub': False, 'hub_skill_install': True})
    def test_company_off_refuses_public_search_before_worker_call(self, policy, hub):
        answer = self.client.get(reverse('skills-public-json'), {'q': 'docx'}).json()
        self.assertEqual(answer['skills'], [])
        self.assertIn('off', answer['error'])
        policy.assert_called_once_with(self.company.pk)
        hub.assert_not_called()

    @override_settings(SKILL_HUB='/tmp/synthetic-skill-hub.sock')
    @patch('tenancy.skill_hub_views.SkillHub')
    def test_public_worker_refusal_is_bounded_and_has_no_results(self, hub):
        from workspaces.skill_hub import SkillHubUnavailable
        hub.return_value.search.side_effect = SkillHubUnavailable('private upstream trace')
        answer = self.client.get(reverse('skills-public-json'), {'q': 'http://127.0.0.1/private'}).json()
        self.assertEqual(answer['skills'], [])
        self.assertNotIn('private upstream trace', answer['error'])
