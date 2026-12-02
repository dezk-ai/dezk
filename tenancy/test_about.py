"""The About box data in the bootstrap and the third-party notices page."""
import json
import tempfile
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from django.db import transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from control_plane import build_info
from scripts.hermes_runtime import METADATA_ROOTS
from .bootstrap_view import COPYRIGHT
from .models import Membership, Organization, User
from .role_authoring import replace_roles
from testing.edition_test_support import open_edition

RECORDED = {'version': '0.1.0', 'build': '10280', 'commit': '2e98a16f8', 'built_at': '2026-10-20T13:03:46Z'}


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class AboutTests(TestCase):
    # docs/editions.md: further facts of the file, which only an extension that reads them shows.
    FURTHER_FACTS = {'later_fact': 'shown-by-no-one'}
    SHOWS_FURTHER_FACTS = False
    def setUp(self):
        self.company = Organization.objects.create(name='About Company', slug='about')
        self.other = Organization.objects.create(name='Other Private Company', slug='about-other')
        self.plain = self.member('about-plain', self.company, ['member'])
        self.viewer = self.member('about-viewer', self.company, ['activity_viewer', 'member'])
        # The plain member also belongs to another company, where they are an administrator.
        other = Membership.objects.create(user=self.plain.user, organization=self.other)
        with transaction.atomic():
            replace_roles(other, ['security_admin'])
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'build-info.json'

    def member(self, name, company, roles):
        user = User.objects.create_user(username=name, password='x', email=f'{name}@example.test',
                                        first_name=name.title(), last_name='Person')
        member = Membership.objects.create(user=user, organization=company)
        with transaction.atomic():
            replace_roles(member, sorted(roles))
        return member

    def about(self, username, client=None):
        client = client or Client()
        client.login(username=username, password='x')
        with patch.dict('os.environ', {build_info.ENVIRONMENT: str(self.path)}), \
                patch('tenancy.views.current_model_selection', return_value=None):
            return client.get(reverse('api-bootstrap')).json()['about']

    def test_a_plain_member_gets_the_recorded_build_and_only_their_session_identity(self):
        self.path.write_text(json.dumps({'schema': 1, **RECORDED, **self.FURTHER_FACTS}))
        about = self.about('about-plain')
        self.assertEqual(about['build'], {**RECORDED, **(self.FURTHER_FACTS if self.SHOWS_FURTHER_FACTS else {})})
        self.assertEqual(about['person'], {'name': 'About-Plain Person', 'email': 'about-plain@example.test'})
        self.assertEqual(about['company'], 'About Company')
        self.assertEqual(about['roles'], ['Member'])
        self.assertEqual(about['copyright'], COPYRIGHT)
        self.assertEqual(about['notices_url'], reverse('about-notices') + '?client=standalone')
        self.assertEqual(set(about), {'product', 'description', 'copyright', 'notices_url', 'build', 'person', 'company', 'roles'})
        self.assertNotIn('Other Private Company', json.dumps(about))


    def test_notices_page_lists_fonts_and_logos_for_a_signed_in_member_only(self):
        anonymous = Client().get(reverse('about-notices'))
        self.assertEqual(anonymous.status_code, 302)
        client = Client()
        client.login(username='about-plain', password='x')
        response = client.get(reverse('about-notices'))
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        for text in ('IBM Plex Sans Condensed', 'JetBrains Mono', 'LobeHub', 'MIT License',
                     'SIL Open Font License 1.1', 'plex-OFL.txt', 'jetbrains-OFL.txt'):
            self.assertIn(text, page)
        root = Path(__file__).resolve().parents[1]
        packages = json.loads((root / 'frontend/package-lock.json').read_text())['packages']
        inputs = json.loads((METADATA_ROOTS['ubuntu-26.04'] / 'offline-inputs.json').read_text())
        versions = {name: packages['node_modules/' + package]['version']
                    for name, package in (('Mermaid', 'mermaid'), ('elkjs', 'elkjs'), ('KaTeX', 'katex'))}
        versions['Hermes Agent'] = inputs['upstream']['version']
        for name, version in versions.items():
            with self.subTest(component=name):
                self.assertContains(response, f'{name} <span class="num muted">{version}</span>')
        self.assertNotIn('About Company', page)
