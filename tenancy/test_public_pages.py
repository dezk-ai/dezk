"""ADR 0167: the public product pages that an OAuth provider verification needs are the same
fixed pages for everyone, carry no session or tenant data, and exist only
where an install turns them on."""
import io

from django.test import TestCase, override_settings
from django.urls import reverse
from PIL import Image

from unittest import skipUnless
from testing.edition_test_support import open_edition

from .models import Membership, Organization, User

PAGES = ('public-about', 'public-privacy', 'public-terms')


@override_settings(PUBLIC_PRODUCT_PAGES=True)
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class PublicPageTests(TestCase):
    # docs/editions.md: the open pages name no sign-in provider, and their footer names the edition (owner,
    # 2026-11-28). An extension's suite gives the text of its hosted pages.
    NAMES_PROVIDER = False
    FOOTER = b'Runs Dezk Community Edition, open-source software by Equ Digital Inc.'

    def setUp(self):
        self.user = User.objects.create_user(username='public-page-member', email='member@example-company.example')
        company = Organization.objects.create(name='Example Company', slug='example-company')
        Membership.objects.create(user=self.user, organization=company)

    def test_pages_are_public_fixed_html_without_cookie_or_script(self):
        for name in PAGES:
            with self.subTest(name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response['Content-Type'].startswith('text/html'))
                self.assertEqual(response.cookies, {})
                policy = response['Content-Security-Policy']
                self.assertIn("default-src 'none'", policy)
                self.assertNotIn('script-src', policy)
                self.assertNotIn(b'<script', response.content)
                # The product is Dezk, and the pages say agent, not bot.
                self.assertIn(b'Dezk', response.content)
                self.assertEqual(b'Google' in response.content, self.NAMES_PROVIDER)
                self.assertIn(b'<footer class="public-footer"><p>' + self.FOOTER + b'</p>', response.content)

    def test_logo_is_a_public_120_pixel_png(self):
        response = self.client.get(reverse('public-logo'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'image/png')
        self.assertEqual(Image.open(io.BytesIO(response.content)).size, (120, 120))

    def test_signed_in_member_sees_the_same_page_and_no_tenant_data(self):
        anonymous = {name: self.client.get(reverse(name)).content for name in PAGES}
        self.client.force_login(self.user)
        for name in PAGES:
            with self.subTest(name):
                response = self.client.get(reverse(name))
                self.assertEqual(response.content, anonymous[name])
                for private in (b'Example Company', b'member@example-company.example', b'public-page-member',
                                b'csrfmiddlewaretoken'):
                    self.assertNotIn(private, response.content)


    def test_post_is_refused(self):
        for name in PAGES + ('public-logo',):
            with self.subTest(name):
                self.assertEqual(self.client.post(reverse(name)).status_code, 405)


@override_settings(PUBLIC_PRODUCT_PAGES=False)
class PublicPagesOffTests(TestCase):
    def test_pages_do_not_exist_outside_the_pilot(self):
        for name in PAGES + ('public-logo',):
            with self.subTest(name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 404)
