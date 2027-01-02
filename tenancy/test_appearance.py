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


    def test_invalid_and_unauthorized_requests_change_nothing(self):
        value = {'theme': 'graphite', 'layout': 'workspace', 'text_size': 125, 'font': 'condensed'}
        self.assertEqual(self.post(value).status_code, 401)
        loner = User.objects.create_user(username='loner', password='password')
        self.client.force_login(loner)
        self.assertEqual(self.post(value).status_code, 404)
        from .models import TextPreferences
        self.assertFalse(TextPreferences.objects.exists())

        self.client.force_login(self.user)
        good = {'theme': 'daylight', 'layout': 'focus', 'text_size': 110, 'font': 'standard'}
        for bad in ({**good, 'text_size': 115}, {**good, 'text_size': '110'}, {**good, 'text_size': True},
                    {**good, 'text_size': 110.0}, {**good, 'text_size': 400}, {**good, 'font': 'Comic Sans'},
                    {**good, 'font': ['standard']}, {**good, 'font': 'https://fonts.example/a.woff2'},
                    {key: item for key, item in good.items() if key != 'font'}, {**good, 'extra': 1}):
            with self.subTest(value=bad):
                self.assertEqual(self.post(bad).status_code, 400)
        self.assertFalse(TextPreferences.objects.exists())
        self.member.refresh_from_db()
        self.assertEqual((self.member.appearance_theme, self.member.appearance_layout), ('dark', 'workspace'))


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
        self.assertEqual(self.post({'layouts': []}).status_code, 401)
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


class SavedLibraryTests(TestCase):
    """Member-scoped Saved Library: lightweight references, collections, saved searches, availability, and pruning."""

    def setUp(self):
        self.user = User.objects.create_user(username='saver', password='password')
        self.company = Organization.objects.create(name='Alpha', slug='alpha')
        self.second_company = Organization.objects.create(name='Beta', slug='beta')
        self.member = Membership.objects.create(user=self.user, organization=self.company)
        self.second_member = Membership.objects.create(user=self.user, organization=self.second_company)
        self.colleague_user = User.objects.create_user(username='peer', password='password')
        self.colleague = Membership.objects.create(user=self.colleague_user, organization=self.company)
        self.loner = User.objects.create_user(username='loner-lib', password='password')
        self.conv = '10000000-0000-4000-8000-000000000001'
        self.msg = '20000000-0000-4000-8000-000000000002'
        self.bot = '30000000-0000-4000-8000-000000000003'

    def _post(self, url, payload):
        return self.client.post(url, data=json.dumps(payload), content_type='application/json')

    def _switch_org(self, org):
        member = self.member if org == self.company else self.second_member
        session = self.client.session
        session['company_membership'] = str(member.pk)
        session.save()

    def test_saved_library_crud_isolation_availability_and_pruning(self):
        from .models import InboundApp, PublishedPage, SavedCollection, SavedItem, SavedSearch

        list_url = reverse('account-library')
        items_url = reverse('account-library-items')
        colls_url = reverse('account-library-collections')
        searches_url = reverse('account-library-searches')
        prune_url = reverse('account-library-prune')

        # Signed out and companyless requests fail closed.
        self.assertEqual(self.client.get(list_url).status_code, 401)
        self.assertEqual(self._post(items_url, {}).status_code, 401)
        self.client.force_login(self.loner)
        self.assertEqual(self.client.get(list_url).status_code, 404)
        self.assertEqual(self._post(colls_url, {'name': 'Work'}).status_code, 404)

        self.client.force_login(self.user)
        self._switch_org(self.company)

        # Create, rename, and duplicate-check a collection (including duplicate rename savepoint).
        res = self._post(colls_url, {'name': 'Research'})
        self.assertEqual(res.status_code, 201)
        col_id = res.json()['collection']['id']
        self.assertEqual(self._post(colls_url, {'name': 'Research'}).status_code, 409)
        temp_res = self._post(colls_url, {'name': 'Temp'})
        self.assertEqual(temp_res.status_code, 201)
        temp_id = temp_res.json()['collection']['id']
        col_detail = reverse('account-library-collection', args=[col_id])
        self.assertEqual(self._post(col_detail, {'action': 'rename', 'name': 'Temp'}).status_code, 409)
        self.assertEqual(self._post(col_detail, {'action': 'rename', 'name': 'Q1 Notes'}).status_code, 200)
        self.assertEqual(self._post(reverse('account-library-collection', args=[temp_id]), {'action': 'delete'}).status_code, 200)

        # Create backing PublishedPage and InboundApp (one active, one stopped).
        active_page = PublishedPage.objects.create(
            membership=self.member, page_id='pageactive000000000001', title='Active Board',
            source='', module='', data={}, runtime=1, digest='a' * 64,
            state=PublishedPage.State.ACTIVE, visibility=InboundApp.Visibility.COMPANY,
        )
        stopped_app = InboundApp.objects.create(
            membership=self.member, app_id='appstopped000000000001', id_digest='b' * 64,
            name='Old App', port=8080, command=['python3'], cwd='',
            state=InboundApp.State.STOPPED, visibility=InboundApp.Visibility.COMPANY,
        )

        # Save all four kinds cleanly.
        chat_res = self._post(items_url, {
            'kind': 'chat', 'title': 'Launch plan', 'collection_id': col_id,
            'metadata': {'conversation': self.conv, 'bot': self.bot, 'bot_name': 'Planner'},
        })
        self.assertEqual(chat_res.status_code, 201)
        chat_id = chat_res.json()['item']['id']

        # Duplicate save updates idempotently instead of creating a second row.
        dup_res = self._post(items_url, {
            'kind': 'chat', 'title': 'Launch plan v2',
            'metadata': {'conversation': self.conv, 'bot': self.bot, 'bot_name': 'Planner'},
        })
        self.assertEqual(dup_res.status_code, 200)
        self.assertEqual(dup_res.json()['item']['id'], chat_id)
        self.assertEqual(dup_res.json()['item']['collection_id'], col_id)

        msg_res = self._post(items_url, {
            'kind': 'message', 'title': 'Key finding',
            'metadata': {'conversation': self.conv, 'message': self.msg, 'bot': self.bot, 'snippet': 'Summary text', 'turn': 2},
        })
        self.assertEqual(msg_res.status_code, 201)

        file_res = self._post(items_url, {
            'kind': 'file', 'title': 'report.md',
            'metadata': {'path': 'reports/report.md', 'file_type': 'text/markdown'},
        })
        self.assertEqual(file_res.status_code, 201)
        nested_file_res = self._post(items_url, {
            'kind': 'file', 'title': 'page.json',
            'metadata': {'path': 'reports/sub/deck.page.json'},
        })
        self.assertEqual(nested_file_res.status_code, 201)

        dash_ok_res = self._post(items_url, {
            'kind': 'dashboard', 'title': 'Active Board',
            'metadata': {'page_id': str(active_page.id), 'dashboard_kind': 'page'},
        })
        self.assertEqual(dash_ok_res.status_code, 201)
        self.assertTrue(dash_ok_res.json()['item']['available'])

        dash_stopped_res = self._post(items_url, {
            'kind': 'dashboard', 'title': 'Old App',
            'metadata': {'app_id': str(stopped_app.id), 'dashboard_kind': 'app'},
        })
        self.assertEqual(dash_stopped_res.status_code, 201)
        self.assertFalse(dash_stopped_res.json()['item']['available'])
        self.assertTrue(dash_stopped_res.json()['item']['unavailable_reason'])

        # Validation rejects invalid kinds, traversal paths, unknown metadata keys, and tenant spoofing.
        for bad in (
            {'kind': 'folder', 'title': 'Nope', 'metadata': {'path': 'a.txt'}},
            {'kind': 'file', 'title': 'Escape', 'metadata': {'path': '../secret.txt'}},
            {'kind': 'file', 'title': 'Abs', 'metadata': {'path': '/etc/passwd'}},
            {'kind': 'chat', 'title': 'Bad', 'metadata': {'conversation': 'not-a-uuid'}},
            {'kind': 'file', 'title': 'Copy', 'metadata': {'path': 'a.txt', 'content': 'raw bytes'}},
            {'kind': 'chat', 'title': 'Spoof', 'membership': str(self.colleague.id), 'metadata': {'conversation': self.conv}},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self._post(items_url, bad).status_code, 400)

        # Saved searches CRUD.
        srch_res = self._post(searches_url, {'query': 'budget review'})
        self.assertEqual(srch_res.status_code, 201)
        srch_id = srch_res.json()['search']['id']
        self.assertEqual(
            self._post(reverse('account-library-search', args=[srch_id]), {'action': 'rename', 'name': 'Budget'}).status_code,
            200,
        )
        dup_srch_res = self._post(searches_url, {'query': 'budget review', 'name': 'Budget v2'})
        self.assertEqual(dup_srch_res.status_code, 200)
        self.assertEqual(dup_srch_res.json()['search']['id'], srch_id)
        self.assertEqual(dup_srch_res.json()['search']['name'], 'Budget v2')

        # Availability is reflected in GET /account/library.
        listed = self.client.get(list_url).json()
        by_title = {item['title']: item for item in listed['items']}
        self.assertTrue(by_title['Active Board']['available'])
        self.assertFalse(by_title['Old App']['available'])

        # Colleague in same organization and same user in second organization cannot access or mutate records.
        self.client.force_login(self.colleague_user)
        self.assertEqual(self.client.get(list_url).json(), {'collections': [], 'items': [], 'searches': []})
        self.assertEqual(self._post(reverse('account-library-item', args=[chat_id]), {'action': 'delete'}).status_code, 404)
        self.assertEqual(self._post(col_detail, {'action': 'delete'}).status_code, 404)
        self.assertEqual(self._post(reverse('account-library-search', args=[srch_id]), {'action': 'delete'}).status_code, 404)
        self.assertEqual(self._post(items_url, {
            'kind': 'file', 'title': 'other.txt', 'collection_id': col_id, 'metadata': {'path': 'other.txt'},
        }).status_code, 404)
        self.assertEqual(self._post(prune_url, {'kind': 'chat', 'conversation': self.conv}).json(), {'removed': 0})

        self.client.force_login(self.user)
        self._switch_org(self.second_company)
        self.assertEqual(self.client.get(list_url).json(), {'collections': [], 'items': [], 'searches': []})
        self.assertEqual(self._post(reverse('account-library-item', args=[chat_id]), {'action': 'delete'}).status_code, 404)

        # Deleting a collection preserves saved items (collection_id -> None) and underlying objects.
        self._switch_org(self.company)
        self.assertEqual(self._post(col_detail, {'action': 'delete'}).status_code, 200)
        self.assertFalse(SavedCollection.objects.filter(id=col_id).exists())
        self.assertIsNone(SavedItem.objects.get(id=chat_id).collection_id)
        self.assertTrue(PublishedPage.objects.filter(id=active_page.id).exists())
        self.assertTrue(InboundApp.objects.filter(id=stopped_app.id).exists())

        # Removing a saved item does not delete the backing page.
        dash_ok_id = dash_ok_res.json()['item']['id']
        self.assertEqual(self._post(reverse('account-library-item', args=[dash_ok_id]), {'action': 'delete'}).status_code, 200)
        self.assertTrue(PublishedPage.objects.filter(id=active_page.id).exists())

        # Pruning removes stale chat/message and folder-prefix file references.
        self.assertEqual(self._post(prune_url, {'kind': 'chat', 'conversation': self.conv}).json(), {'removed': 2})
        self.assertEqual(self._post(prune_url, {'kind': 'file', 'path': 'reports'}).json(), {'removed': 2})
        self.assertEqual(SavedItem.objects.filter(id__in=[chat_id, msg_res.json()['item']['id'], file_res.json()['item']['id'], nested_file_res.json()['item']['id']]).count(), 0)

        # Deleting a saved search removes only that row.
        self.assertEqual(self._post(reverse('account-library-search', args=[srch_id]), {'action': 'delete'}).status_code, 200)
        self.assertFalse(SavedSearch.objects.filter(id=srch_id).exists())


class RoutineInboxStateTests(TestCase):
    """Member-scoped Routine Inbox read and archive state, strictly isolated per organization and membership."""

    def setUp(self):
        self.user = User.objects.create_user(username='inbox-user', password='password')
        self.company = Organization.objects.create(name='Inbox One', slug='inbox-one')
        self.second_company = Organization.objects.create(name='Inbox Two', slug='inbox-two')
        self.member = Membership.objects.create(user=self.user, organization=self.company)
        self.second_member = Membership.objects.create(user=self.user, organization=self.second_company)
        self.colleague_user = User.objects.create_user(username='inbox-peer', password='password')
        self.colleague = Membership.objects.create(user=self.colleague_user, organization=self.company)
        self.loner = User.objects.create_user(username='inbox-loner', password='password')
        self.schedule = '40000000-0000-4000-8000-000000000001'
        self.msg1 = '50000000-0000-4000-8000-000000000001'
        self.msg2 = '50000000-0000-4000-8000-000000000002'

    def _post(self, url, payload):
        return self.client.post(url, data=json.dumps(payload), content_type='application/json')

    def _switch_org(self, org):
        member = self.member if org == self.company else self.second_member
        session = self.client.session
        session['company_membership'] = str(member.pk)
        session.save()

    def test_routine_inbox_state_crud_isolation_and_non_destructive_archive(self):
        url = reverse('account-routine-inbox')

        # Signed out and companyless requests fail closed.
        self.assertEqual(self.client.get(url).status_code, 401)
        self.assertEqual(self._post(url, {}).status_code, 401)
        self.client.force_login(self.loner)
        self.assertEqual(self.client.get(url).status_code, 404)

        self.client.force_login(self.user)
        self._switch_org(self.company)
        self.assertEqual(self.client.get(url).json(), {'states': {}})

        # Mark read and unread.
        res = self._post(url, {
            'action': 'mark_read',
            'entries': [{'schedule_id': self.schedule, 'message_id': self.msg1}],
        })
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()['states'][self.msg1]['read'])
        self.assertFalse(res.json()['states'][self.msg1]['archived'])

        res = self._post(url, {
            'action': 'mark_unread',
            'entries': [{'schedule_id': self.schedule, 'message_id': self.msg1}],
        })
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()['states'][self.msg1]['read'])

        # Batch archive marks both read and archived.
        res = self._post(url, {
            'action': 'archive',
            'entries': [
                {'schedule_id': self.schedule, 'message_id': self.msg1},
                {'schedule_id': self.schedule, 'message_id': self.msg2},
            ],
        })
        self.assertEqual(res.status_code, 200)
        for msg in (self.msg1, self.msg2):
            self.assertTrue(res.json()['states'][msg]['archived'])
            self.assertTrue(res.json()['states'][msg]['read'])

        # Restore unarchives while keeping read state.
        res = self._post(url, {
            'action': 'unarchive',
            'entries': [{'schedule_id': self.schedule, 'message_id': self.msg2}],
        })
        self.assertEqual(res.status_code, 200)
        self.assertFalse(res.json()['states'][self.msg2]['archived'])
        self.assertTrue(res.json()['states'][self.msg2]['read'])

        # Validation rejects unknown actions, bad UUIDs, unexpected fields, and empty/oversized batches.
        for bad in (
            {'action': 'delete', 'entries': [{'schedule_id': self.schedule, 'message_id': self.msg1}]},
            {'action': 'archive', 'entries': []},
            {'action': 'archive', 'entries': [{'schedule_id': 'bad', 'message_id': self.msg1}]},
            {'action': 'archive', 'entries': [{'schedule_id': self.schedule, 'message_id': self.msg1}], 'membership': str(self.colleague.id)},
            {'action': 'archive', 'entries': [{'schedule_id': self.schedule, 'message_id': self.msg1, 'extra': 1}]},
            {'action': 'archive', 'entries': [{'schedule_id': self.schedule, 'message_id': self.msg1}] * 101},
        ):
            with self.subTest(bad=bad):
                self.assertEqual(self._post(url, bad).status_code, 400)

        # Colleague in same organization and same user in second organization are isolated.
        self.client.force_login(self.colleague_user)
        self.assertEqual(self.client.get(url).json(), {'states': {}})
        self._post(url, {'action': 'unarchive', 'entries': [{'schedule_id': self.schedule, 'message_id': self.msg1}]})

        self.client.force_login(self.user)
        self._switch_org(self.second_company)
        self.assertEqual(self.client.get(url).json(), {'states': {}})

        self._switch_org(self.company)
        listed = self.client.get(url).json()['states']
        self.assertTrue(listed[self.msg1]['archived'])
        self.assertFalse(listed[self.msg2]['archived'])
