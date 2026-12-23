import json

from django.test import TestCase
from django.urls import reverse

from .models import Membership, Organization, User


class AppearanceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='reader', password='password')
        self.other = User.objects.create_user(username='other', password='password')
        self.company = Organization.objects.create(name='First', slug='first')
        self.member = Membership.objects.create(user=self.user, organization=self.company)
        self.other_member = Membership.objects.create(
            user=self.other, organization=Organization.objects.create(name='Second', slug='second'))
        self.url = reverse('account-appearance')


    def test_each_scheme_is_accepted_and_an_unknown_scheme_is_refused(self):
        """ADR 0178: eight closed schemes with Dark as default, and the first page paint carries the saved one."""
        self.client.force_login(self.user)
        self.assertEqual(self.member.appearance_theme, 'dark')
        self.assertEqual(self.client.get(reverse('api-bootstrap')).json()['member']['appearance']['font'], 'system')
        for theme, colour in (('dark', '#000000'), ('light', '#ffffff'), ('graphite', '#0e1013'), ('daylight', '#eceff2'),
                              ('paper', '#ece6da'), ('sage', '#e6ebe6'), ('dusk', '#1f2227'), ('contrast', '#000000')):
            with self.subTest(theme=theme):
                response = self.client.post(self.url, data=json.dumps({'theme': theme, 'layout': 'workspace'}),
                                            content_type='application/json')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()['theme'], theme)
                page = self.client.get('/').content.decode()
                self.assertIn(f'data-theme="{theme}"', page)
                self.assertIn(f'<meta name="theme-color" content="{colour}">', page)
        for theme in ('Dusk', 'midnight', 'paper ', '', None, 3, ['sage']):
            with self.subTest(theme=theme):
                response = self.client.post(self.url, data=json.dumps({'theme': theme, 'layout': 'workspace'}),
                                            content_type='application/json')
                self.assertEqual(response.status_code, 400)
                self.member.refresh_from_db()
                self.assertEqual(self.member.appearance_theme, 'contrast')


class TextPreferenceTests(TestCase):
    """An internal change under ADR 0178: text size and font style for the selected membership only."""

    def setUp(self):
        self.user = User.objects.create_user(username='reader', password='password')
        self.company = Organization.objects.create(name='First', slug='first')
        self.member = Membership.objects.create(user=self.user, organization=self.company)
        # The same person in a second company, and another person in the first company.
        self.second = Membership.objects.create(
            user=self.user, organization=Organization.objects.create(name='Second', slug='second'))
        self.colleague_user = User.objects.create_user(username='colleague', password='password')
        self.colleague = Membership.objects.create(user=self.colleague_user, organization=self.company)
        self.url = reverse('account-appearance')

    def post(self, value):
        return self.client.post(self.url, data=json.dumps(value), content_type='application/json')

    def appearance(self):
        return self.client.get(reverse('api-bootstrap')).json()['member']['appearance']


    def test_a_value_outside_the_closed_choices_changes_nothing(self):
        self.client.force_login(self.user)
        good = {'theme': 'daylight', 'layout': 'focus', 'text_size': 110, 'font': 'standard'}
        for value in ({**good, 'text_size': 115}, {**good, 'text_size': '110'}, {**good, 'text_size': True},
                      {**good, 'text_size': 110.0}, {**good, 'text_size': 400}, {**good, 'font': 'Comic Sans'},
                      {**good, 'font': ['standard']}, {**good, 'font': 'https://fonts.example/a.woff2'},
                      {key: item for key, item in good.items() if key != 'font'}, {**good, 'extra': 1}):
            with self.subTest(value=value):
                self.assertEqual(self.post(value).status_code, 400)
        from .models import TextPreferences
        self.assertFalse(TextPreferences.objects.exists())
        self.member.refresh_from_db()
        self.assertEqual((self.member.appearance_theme, self.member.appearance_layout), ('dark', 'workspace'))

    def test_signed_out_and_companyless_requests_are_refused(self):
        value = {'theme': 'graphite', 'layout': 'workspace', 'text_size': 125, 'font': 'condensed'}
        self.assertEqual(self.post(value).status_code, 401)
        loner = User.objects.create_user(username='loner', password='password')
        self.client.force_login(loner)
        self.assertEqual(self.post(value).status_code, 404)
        from .models import TextPreferences
        self.assertFalse(TextPreferences.objects.exists())


class PaneLayoutTests(TestCase):
    """ADR 0178: a member's named pane layouts, closed specs only, for the selected membership."""

    def setUp(self):
        self.user = User.objects.create_user(username='reader', password='password')
        self.company = Organization.objects.create(name='First', slug='first')
        self.member = Membership.objects.create(user=self.user, organization=self.company)
        self.other = Membership.objects.create(user=User.objects.create_user(username='other', password='password'),
                                               organization=self.company)
        self.url = reverse('account-pane-layouts')
        self.room = '50000000-0000-4000-8000-000000000001'

    def post(self, value):
        return self.client.post(self.url, data=json.dumps(value), content_type='application/json')

    def test_a_member_saves_named_layouts_and_the_bootstrap_returns_them(self):
        self.client.force_login(self.user)
        layouts = [{'name': 'Review', 'panes': ['file:out/plan.md', 'steps', 'desktop']},
                   {'name': 'Watch', 'panes': ['activity', 'room:' + self.room, 'app:' + self.room]}]
        response = self.post({'layouts': layouts})
        self.assertEqual((response.status_code, response.json()), (200, {'layouts': layouts}))
        from .models import PaneLayouts
        self.assertEqual(PaneLayouts.objects.get(membership=self.member).layouts, layouts)
        self.assertFalse(PaneLayouts.objects.filter(membership=self.other).exists())
        appearance = self.client.get(reverse('api-bootstrap')).json()['member']['appearance']
        self.assertEqual((appearance['pane_layouts'], appearance['pane_layouts_url']), (layouts, self.url))
        self.assertEqual(self.post({'layouts': []}).status_code, 200)
        self.assertEqual(PaneLayouts.objects.get(membership=self.member).layouts, [])

    def test_a_layout_outside_the_closed_shape_changes_nothing(self):
        self.client.force_login(self.user)
        good = {'name': 'Review', 'panes': ['steps']}
        for value in ({'layouts': [{'name': 'A', 'panes': ['file:/etc/passwd']}]},
                      {'layouts': [{'name': 'A', 'panes': ['file:a.md@10000000-0000-4000-8000-000000000001:x']}]},
                      {'layouts': [{'name': 'A', 'panes': ['steps:10000000-0000-4000-8000-000000000001']}]},
                      {'layouts': [{'name': 'A', 'panes': ['desktop:10000000-0000-4000-8000-000000000001']}]},
                      {'layouts': [{'name': 'A', 'panes': ['app:https://example.com/AbCdEfGhIjKlMnOpQrStUv']}]},
                      {'layouts': [{'name': 'A', 'panes': []}]},
                      {'layouts': [{'name': 'A', 'panes': ['empty'] * 5}]},
                      {'layouts': [good, {**good, 'name': 'review'}]},
                      {'layouts': [{**good, 'name': ' padded'}]},
                      {'layouts': [{**good, 'name': 'x' * 41}]},
                      {'layouts': [{**good, 'extra': 1}]},
                      {'layouts': [{**good, 'name': f'L{i}'} for i in range(9)]},
                      {'layouts': good}, {'other': []}):
            with self.subTest(value=value):
                self.assertEqual(self.post(value).status_code, 400)
        from .models import PaneLayouts
        self.assertFalse(PaneLayouts.objects.exists())

    def test_a_signed_out_request_is_refused(self):
        self.assertEqual(self.post({'layouts': []}).status_code, 401)


class InterfaceModeTests(TestCase):
    """One member preference; legacy appearance clients cannot reset it."""

    setUp = TextPreferenceTests.setUp
    post = TextPreferenceTests.post
    appearance = TextPreferenceTests.appearance


    def test_legacy_requests_keep_the_mode_and_full_can_be_restored(self):
        self.client.force_login(self.user)
        self.post({'theme': 'graphite', 'layout': 'workspace', 'interface_mode': 'simple'})
        self.post({'theme': 'daylight', 'layout': 'focus', 'text_size': 125, 'font': 'standard'})
        self.assertEqual(self.appearance()['interface_mode'], 'simple')
        response = self.post({'theme': 'contrast', 'layout': 'focus', 'interface_mode': 'full'})
        self.assertEqual(response.status_code, 200)
        appearance = self.appearance()
        self.assertEqual((appearance['interface_mode'], appearance['text_size'], appearance['font']), ('full', 125, 'standard'))
        # Owner, 2026-11-03: the Focus layout is retired; an old page's 'focus' is saved and returned as the
        # workspace layout, and a row stored as 'focus' before is read as the workspace layout too.
        self.member.refresh_from_db()
        self.assertEqual((response.json()['layout'], appearance['layout'], self.member.appearance_layout), ('workspace',) * 3)
        type(self.member).objects.filter(pk=self.member.pk).update(appearance_layout='focus')
        self.assertEqual(self.appearance()['layout'], 'workspace')
        self.assertNotIn('data-layout', self.client.get('/').content.decode())

    def test_invalid_mode_changes_nothing(self):
        self.client.force_login(self.user)
        # The owner (2026-11-03): a member who never chose a mode starts in Simple.
        self.assertEqual(self.appearance()['interface_mode'], 'simple')
        for mode in ['beginner', '', None, True, [], {}]:
            response = self.post({'theme': 'daylight', 'layout': 'focus', 'interface_mode': mode})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(self.appearance()['theme'], 'dark')
            self.assertEqual(self.appearance()['interface_mode'], 'simple')


class FilesPreferenceTests(TestCase):
    """ADR 0188 amendment (owner, 2026-10-21): the member's own "Ask before moving files to Trash" choice.
    And the member's own order of their bot list."""

    setUp = TextPreferenceTests.setUp
    appearance = TextPreferenceTests.appearance

    def save(self, value):
        return self.client.post(reverse('account-files-preferences'), data=json.dumps(value), content_type='application/json')

    def test_the_defaults_and_each_choice_are_saved_for_the_selected_member_only(self):
        self.client.force_login(self.user)
        self.assertIs(self.appearance()['confirm_trash'], True)
        response = self.save({'confirm_trash': False})
        self.assertEqual((response.status_code, response.json()), (200, {'confirm_trash': False}))
        self.assertIs(self.appearance()['confirm_trash'], False)
        # A later appearance save keeps the choice.
        self.client.post(reverse('account-appearance'), data=json.dumps({'theme': 'paper', 'layout': 'focus', 'text_size': 110, 'font': 'system'}),
                         content_type='application/json')
        self.assertIs(self.appearance()['confirm_trash'], False)
        # The same person in another company and a colleague in this one still get the question.
        session = self.client.session
        session['company_membership'] = str(self.second.pk)
        session.save()
        self.assertIs(self.appearance()['confirm_trash'], True)
        self.client.force_login(self.colleague_user)
        self.assertIs(self.appearance()['confirm_trash'], True)
        # Turning it back on asks again.
        self.client.force_login(self.user)
        self.assertEqual(self.save({'confirm_trash': True}).json(), {'confirm_trash': True})
        self.assertIs(self.appearance()['confirm_trash'], True)
        # The bot order is saved the same way, for the selected member only, and keeps the trash choice.
        order = ['20000000-0000-4000-8000-000000000002', '20000000-0000-4000-8000-000000000001']
        self.assertEqual(self.appearance()['bot_order'], [])
        response = self.client.post(reverse('account-bot-order'), data=json.dumps({'bot_order': order}), content_type='application/json')
        self.assertEqual((response.status_code, response.json()), (200, {'bot_order': order}))
        self.assertEqual((self.appearance()['bot_order'], self.appearance()['confirm_trash']), (order, True))
        # Bots whose template skills were selected are only added, once each, for this member only.
        done = lambda value: self.client.post(reverse('account-template-skills'), data=json.dumps(value),
                                             content_type='application/json')
        self.assertEqual(self.appearance()['template_skills_done'], [])
        self.assertEqual(done({'done': order[:1]}).json(), {'done': order[:1]})
        self.assertEqual(done({'done': [order[1], order[0], order[1]]}).json(), {'done': [order[0], order[1]]})
        for value in ({'done': []}, {'done': ['not-a-bot']}, {'done': order, 'remove': order}, [order]):
            self.assertEqual(done(value).status_code, 400)
        self.assertEqual((self.appearance()['template_skills_done'], self.appearance()['bot_order']), (order, order))
        # A new member's "Getting Started" agent is claimed once; a saved preference keeps it due.
        claim = lambda: self.client.post(reverse('account-getting-started'), data='{}', content_type='application/json')
        self.assertIs(self.appearance()['getting_started_due'], True)
        self.assertEqual(claim().json(), {'claimed': True})
        self.assertEqual(claim().json(), {'claimed': False})
        self.assertIs(self.appearance()['getting_started_due'], False)
        self.client.force_login(self.colleague_user)
        self.assertEqual((self.appearance()['bot_order'], self.appearance()['template_skills_done']), ([], []))
        self.assertIs(self.appearance()['getting_started_due'], True)
        self.client.logout()
        self.assertEqual(claim().status_code, 401)

    def test_a_bad_body_changes_nothing_and_a_signed_out_request_is_refused(self):
        self.assertEqual(self.save({'confirm_trash': False}).status_code, 401)
        self.client.force_login(self.user)
        for value in ({}, {'confirm_trash': 0}, {'confirm_trash': 'false'}, {'confirm_trash': None},
                      {'confirm_trash': False, 'membership': str(self.colleague.pk)}, [False], False):
            with self.subTest(value=value):
                self.assertEqual(self.save(value).status_code, 400)
                self.assertIs(self.appearance()['confirm_trash'], True)
        response = self.client.post(reverse('account-files-preferences'), data=b'{', content_type='application/json')
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get(reverse('account-files-preferences')).status_code, 405)
        bot = 'a0000000-0000-4000-8000-00000000000b'
        for value in ({}, {'bot_order': bot}, {'bot_order': [bot, bot]}, {'bot_order': ['bot-1']}, {'bot_order': [bot.upper()]},
                      {'bot_order': [1]}, {'bot_order': [bot] * 257}, {'bot_order': [], 'membership': str(self.colleague.pk)}, [bot]):
            with self.subTest(value=value):
                response = self.client.post(reverse('account-bot-order'), data=json.dumps(value), content_type='application/json')
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.appearance()['bot_order'], [])
        self.client.logout()
        response = self.client.post(reverse('account-bot-order'), data=json.dumps({'bot_order': []}), content_type='application/json')
        self.assertEqual(response.status_code, 401)
