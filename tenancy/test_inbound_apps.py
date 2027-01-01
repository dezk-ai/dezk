"""Inbound app requests, member approval, and stops (ADR 0138) against a fake edge registry."""

import asyncio
import re
from unittest import skipUnless
from unittest.mock import patch

from workspaces.edition import EditionRefused

from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.test import Client, TestCase, override_settings
from testing.edition_test_support import open_edition, security_records
from django.urls import reverse

from publication.models import TenantAuthority
from workspaces.app_contract import bot_list_checked
from testing.app_fake import FakeAppGuest
from workspaces.app_registry import AppRegistry
from workspaces.firecracker import ProviderDenied
from workspaces.models import Workspace

from .computer_features import (APPS_CAPABILITY, current_group_access_policy, disable_inbound_apps,
                                enable_inbound_apps, save_group_access_policy, synthetic_grants)
from .groups import save_group
from django.conf import settings

from .inbound_apps import (AppRefused, administrator_stop, bot_list, bot_propose, bot_run, company_apps, link, listed,
                           may_share, permits, propose, stop_member_apps)
from .models import InboundApp, InboundAppRequest, Membership, Organization, PolicyProfile, User


@override_settings(PUBLIC_ORIGIN='https://platform.example')
@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class InboundAppTests(TestCase):
    def public_link_control_checks(self, visibility, member_app):
        """docs/editions.md 2f: the open edition refuses a change of either public link control, and it has no
        public app wake. An extension's suite gives its own checks."""
        from .company_controls import preview
        for key, value in (('public_app_wake', True), ('public_links', False)):
            with self.subTest(key=key), self.assertRaisesMessage(ValidationError, 'not offered in this edition'):
                preview(self.admin, {'schema': 1, 'name': key, 'description': '', 'version': 1,
                                     'settings': {key: value}}, settings_only=True)
        self.assertEqual(visibility('company').status_code, 200)
        # docs/editions.md: the open edition has no label for the two controls that only an extension's feature
        # uses, so the Security page leaves them out, a change of either refuses, and the stored value stays.
        # Nor has it a label for the public link controls, which it does not offer (decision 2f).
        from .company_controls import OPEN_SHARING, controls_snapshot, settings_for
        from .security_control_contract import DEFAULTS, LABELS
        card = controls_snapshot(self.admin)
        # The open runtime status gives no rows of listed computers; an extension's page builds them.
        self.assertEqual(set(card['runtime']), {'status', 'note', 'in_force'})
        self.assertFalse(set(OPEN_SHARING) & set(LABELS))
        hidden = sorted(set(DEFAULTS) - set(LABELS) - set(OPEN_SHARING))
        self.assertEqual(len(hidden), 2)
        for key in hidden:
            with self.subTest(key=key):
                self.assertNotIn(key, card['values'])
                self.assertNotIn(key, [field['key'] for field in card['fields']])
                with self.assertRaisesMessage(ValidationError, 'supported settings'):
                    preview(self.admin, {'schema': 1, 'name': key, 'description': '', 'version': 1,
                                         'settings': {key: False}}, settings_only=True)
                self.assertIs(settings_for(self.company.pk)[key], True)

    def refused_record_checks(self, request):
        """A write whose required record is refused changes nothing. This edition has no middleware that answers
        the refusal, so the caller gets AuditUnavailable; an extension's suite checks its own answer."""
        from .audit_sink import AuditUnavailable
        with self.assertRaises(AuditUnavailable):
            request()

    def group_action_checks(self):
        """The group actions of an extension, which its suite checks without the extension's hooks; the open edition
        has none."""

    def unstored_share_checks(self):
        """The stop of a file share that has no stored copy (part ``unstored_shares``), which an extension's suite
        checks; the open edition has no such share and no part."""

    def public_view_records(self, record):
        """The records of a signed-in member's view of a public link: none in this edition, which reads no viewer
        without a record composer; an extension's suite gives its own."""
        return []

    def setUp(self):
        self.registry = AppRegistry()
        # The guest whose relay ends a stopped app's program.
        self.guest = FakeAppGuest()
        self.registry.on_halt(self.guest.halt)
        self.published = []

        def publish(request, operation):
            # Visits reach the same edge registry as records.
            if operation['action'] == 'app.visit':
                return {'confirmed': True, **self.registry.publish_visit(operation['visit'])}
            if operation['action'] == 'app.visit.end':
                return {'confirmed': True, **self.registry.end_visits(operation['end'])}
            if operation['action'] == 'app.halt':
                return {'confirmed': True, 'halted': asyncio.run(self.registry.halt(operation['halt']))}
            self.assertEqual(operation['action'], 'app.publish')
            self.published.append(operation['record'])
            self.registry.publish(operation['record'])
            return {'confirmed': True}
        publisher = patch('tenancy.inbound_apps.publish', side_effect=publish)
        publisher.start()
        self.addCleanup(publisher.stop)
        self.company = Organization.objects.create(name='Apps Co', slug='apps-co')
        self.admin = Membership.objects.create(organization=self.company, role=Membership.Role.SECURITY_ADMIN,
                                               user=User.objects.create_user(username='apps-admin'))
        self.user = User.objects.create_user(username='apps-alice', password='synthetic-pass-1')
        self.member = Membership.objects.create(user=self.user, organization=self.company)
        self.workspace = Workspace.objects.create(subject=self.member)
        dims = [{'name': 'operations', 'type': 'allowed-set', 'value': ['bot:dispatch']}]
        PolicyProfile.objects.create(organization=self.company, revision=1, platform_envelope=dims,
                                     company_defaults=dims, team_delegation_ceiling=dims)
        TenantAuthority.objects.create(organization=self.company, current_revision=1)
        self.team = save_group(self.admin, name='Builders', subjects=[str(self.member.pk)])
        self.browser = Client(enforce_csrf_checks=True)
        self.browser.force_login(self.user)
        session = self.browser.session
        session['company_membership'] = str(self.member.pk)
        session.save()
        # Shared file copies are in the host share store.
        import tempfile
        store = tempfile.TemporaryDirectory()
        self.addCleanup(store.cleanup)
        self.store = store.name
        self.enterContext(self.settings(SHARE_STORE_ROOT=store.name))

    def allow(self, apps=True):
        enable_inbound_apps(self.admin)
        current = current_group_access_policy(self.team)
        save_group_access_policy(self.admin, self.team, apps=apps,
                                 expected_revision=None if current is None else current.revision)

    def request(self, **changes):
        values = {'bot': 'Builder bot', 'name': 'Notes', 'port': 8080, 'command': ['python3', 'app.py'],
                  'cwd': 'apps/notes'}
        values.update(changes)
        return propose(self.member, **values)

    def post(self, url, data=None, browser=None):
        browser = browser or self.browser
        # The standalone page carries the CSRF token; the approve GET now opens its Published apps panel.
        page = browser.get(reverse('home'))
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode()).group(1)
        return browser.post(url, {**(data or {}), 'csrfmiddlewaretoken': token})

    def approve(self, pending):
        response = self.post(reverse('inbound-app-approve', args=[pending.pk]), {'decision': 'approve'})
        self.assertEqual(response.status_code, 302)
        return InboundApp.objects.get(request=pending, state=InboundApp.State.ACTIVE)

    def test_the_company_lets_each_member_run_private_apps_and_a_group_lets_them_share(self):
        """Owner, 2026-11-09: the company switch lets every member run private apps;
        a group that shares apps decides whether others may open them."""
        with self.assertRaises(ValidationError):
            self.request()
        enable_inbound_apps(self.admin)
        self.assertEqual((permits(self.member), may_share(self.member)), (True, False))
        values = {'bot': 'Builder bot', 'name': 'Notes', 'port': 8080, 'command': ['python3', 'app.py'],
                  'cwd': 'apps/notes'}
        with self.assertRaises(AppRefused) as refused:
            bot_propose(self.member, **values)
        self.assertEqual(refused.exception.code, 'not-allowed')
        self.assertEqual(bot_run(self.member, **values)['state'], 'ready')
        private = self.approve(self.request(port=8081))
        self.assertEqual(private.visibility, InboundApp.Visibility.PRIVATE)
        with self.captureOnCommitCallbacks(execute=True):
            self.allow()
        self.assertTrue(may_share(self.member))
        shared = self.approve(self.request(port=8082))
        self.assertEqual(shared.visibility, InboundApp.Visibility.COMPANY)
        # An owner-only app is never shared, and it ends the shares of its port.
        import json
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"',
                          self.browser.get(reverse('home')).content.decode()).group(1)

        def act(action, body):
            return self.browser.post(reverse('inbound-apps-api-action', args=[action]), json.dumps(body),
                                     content_type='application/json', HTTP_X_CSRFTOKEN=token)
        # ADR 0295: an approval and a change of reach each give their record to the audit sink in the change's
        # transaction, and a refused record leaves the app as it was.
        import hashlib
        sent = []
        with override_settings(SECURITY_AUDIT_SOCKET='/audit-test'), \
                patch('tenancy.audit_sink._send', side_effect=lambda record: sent.append(record) or {}):
            public = self.approve(self.request(port=8083))
            act('visibility', {'id': str(public.pk), 'visibility': 'public'})
        nobody = hashlib.sha256(repr([]).encode()).hexdigest()[:16]
        # Note: the tree makes each record of the outcome fields (audit_sink.composed).
        from .audit_sink import composed, records
        fields = {'tenant': str(self.company.pk), 'member': str(self.member.pk), 'app': str(public.pk)}
        self.assertEqual(security_records(sent, 'apps.', reserved=True),
                         [composed('apps.publish', {**fields, 'reach': 'company', 'access': 'edit', 'shares': 0},
                                   records()),
                          composed('apps.visibility', {**fields, 'reach': 'public', 'access': 'edit', 'shares': 0,
                                                       'key': nobody}, records())])
        with override_settings(SECURITY_AUDIT_SOCKET='/audit-test'), patch('tenancy.audit_sink._send', side_effect=OSError):
            self.refused_record_checks(lambda: act('visibility', {'id': str(public.pk), 'visibility': 'company'}))
        public.refresh_from_db()
        self.assertEqual(public.visibility, InboundApp.Visibility.PUBLIC)
        # docs/editions.md decision 2f: in the open edition the publication cycle makes a public app 7 days old open
        # only for its owner, so the edge answers its link as missing; a resume does not make it public again. The
        # commercial edition sets no life here. The owner can make the app public again for a new life.
        # The cycle has no desktop service socket. It sends the change on its own edge socket, which takes
        # only that narrowing; without that socket each refused app writes one line and is tried again.
        import os
        import tempfile
        import threading
        from datetime import timedelta
        from types import SimpleNamespace
        from workspaces.desktop_gateway import app_expiry_server
        from .inbound_apps import _expiry_publish, expire_public_apps, resume_reach
        from .views import publish as desktop_service
        since = public.public_since
        late = since + timedelta(days=7)
        with override_settings(FEATURES=frozenset({'sharing_controls'})):
            self.assertEqual(expire_public_apps([self.company.pk], now=late + timedelta(days=365)), [])
        loop = asyncio.new_event_loop()
        edge = threading.Thread(target=loop.run_forever, daemon=True)
        edge.start()
        root = tempfile.TemporaryDirectory()
        socket_path = os.path.join(root.name, 'expiry.sock')
        server = asyncio.run_coroutine_threadsafe(
            app_expiry_server(socket_path, SimpleNamespace(apps=self.registry), os.geteuid()), loop).result(5)

        async def close():
            server.close()
            await server.wait_closed()

        def stop():
            asyncio.run_coroutine_threadsafe(close(), loop).result(5)
            loop.call_soon_threadsafe(loop.stop)
            edge.join(5)
            loop.close()
            root.cleanup()
        self.addCleanup(stop)
        sent.clear()
        with override_settings(FEATURES=frozenset(), SECURITY_AUDIT_SOCKET='/audit-test', DESKTOP_AUTHORITY_SOCKET=''), \
                patch('tenancy.audit_sink._send', side_effect=lambda record: sent.append(record) or {}), \
                patch('tenancy.inbound_apps.publish', side_effect=desktop_service):
            expire_public_apps([self.company.pk], now=late - timedelta(seconds=1))
            self.assertEqual(InboundApp.objects.get(pk=public.pk).visibility, InboundApp.Visibility.PUBLIC)
            with patch('django.utils.timezone.now', return_value=late):
                self.assertEqual(resume_reach(public, self.member), InboundApp.Visibility.PRIVATE)
            with self.assertLogs('tenancy.inbound_apps', 'WARNING') as logged:
                self.assertEqual(expire_public_apps([self.company.pk], now=late), [public.pk])
            self.assertEqual(logged.output, [f'WARNING:tenancy.inbound_apps:Public link expiry refused: '
                                             f'app={public.pk} reason=ProviderDenied'])
            self.assertEqual(InboundApp.objects.get(pk=public.pk).visibility, InboundApp.Visibility.PUBLIC)
            with override_settings(APP_EXPIRY_SOCKET=socket_path), self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(expire_public_apps([self.company.pk], now=late), [])
                # The socket takes nothing that widens or keeps a reach.
                record = self.registry.lookup(str(self.company.pk), public.id_digest)
                with self.assertRaises(ProviderDenied):
                    _expiry_publish(None, {'action': 'app.publish',
                                           'record': {**record, 'revision': record['revision'] + 1, 'visibility': 'public'}})
        # Note: the expiry runs only where the edition sets a life, and it writes no audit record.
        self.assertEqual(security_records(sent), [])
        public.refresh_from_db()
        self.assertEqual(public.visibility, InboundApp.Visibility.PRIVATE)
        self.assertEqual(self.registry.lookup(str(self.company.pk), public.id_digest)['visibility'], 'private')
        # Narrowing an active company app to private also clears colleague visits on the edge.
        from workspaces.app_registry import AppRegistry
        from workspaces.app_contract import VISIT_SECONDS, new_visit_code, visit_digest
        edge_reg = AppRegistry()
        company_rec = self.registry.lookup(str(self.company.pk), shared.id_digest)
        edge_reg.publish({**company_rec, 'revision': 1})
        visit_code = new_visit_code()
        owner_code = new_visit_code()
        edge_reg.publish_visit({'schema': 1, 'visit_digest': visit_digest(visit_code), 'app': company_rec['app'],
                                'member': str(self.member.pk), 'name': 'Colleague', 'email': 'c@example.com',
                                'owner': False, 'wake': '', 'access': 'view', 'session_digest': 'a' * 64,
                                'expires_at': int(edge_reg.clock()) + VISIT_SECONDS})
        edge_reg.publish_visit({'schema': 1, 'visit_digest': visit_digest(owner_code), 'app': company_rec['app'],
                                'member': str(self.member.pk), 'name': 'Owner', 'email': 'o@example.com',
                                'owner': True, 'wake': '', 'access': 'edit', 'session_digest': 'b' * 64,
                                'expires_at': int(edge_reg.clock()) + VISIT_SECONDS})
        edge_reg.narrow({**company_rec, 'revision': 2, 'visibility': 'private', 'wake': ''})
        self.assertEqual(edge_reg.lookup(str(self.company.pk), shared.id_digest)['visibility'], 'private')
        self.assertIsNone(edge_reg.visit(visit_digest(visit_code), company_rec['app']))
        self.assertIsNotNone(edge_reg.visit(visit_digest(owner_code), company_rec['app']))
        with self.assertRaises(ProviderDenied):
            edge_reg.narrow({**company_rec, 'revision': 3, 'visibility': 'private', 'wake': ''})
        act('visibility', {'id': str(public.pk), 'visibility': 'public'})
        public.refresh_from_db()
        self.assertEqual(public.visibility, InboundApp.Visibility.PUBLIC)
        self.assertGreater(public.public_since, since)
        ready = bot_run(self.member, **{**values, 'port': 8083}, owner_only=True)
        refused = act('approve', {'id': ready['id'], 'visibility': 'public'})
        self.assertEqual((refused.status_code, refused.json()['error']),
                         (400, 'This app opens only for you. It cannot be shared.'))
        self.assertEqual(act('approve', {'id': ready['id']}).status_code, 200)
        owner_only, public = InboundApp.objects.get(request_id=ready['id']), InboundApp.objects.get(pk=public.pk)
        self.assertEqual((owner_only.visibility, owner_only.owner_only), (InboundApp.Visibility.PRIVATE, True))
        self.assertEqual(public.state, InboundApp.State.STOPPED)
        self.assertEqual(act('visibility', {'id': str(owner_only.pk), 'visibility': 'company'}).status_code, 400)
        listed_app = next(item for item in self.browser.get(reverse('inbound-apps-api')).json()['active']
                          if item['id'] == str(owner_only.pk))
        self.assertEqual((listed_app['visibility'], listed_app['owner_only']), ('private', True))
        self.assertEqual(bot_run(self.member, **{**values, 'port': 8083}, owner_only=True)['state'], 'running')
        owner_only.state = InboundApp.State.STOPPED
        owner_only.save(update_fields=['state'])
        rules = synthetic_grants(self.member, [self.team], 10 ** 6)
        self.assertIn(APPS_CAPABILITY, rules[0].dimension.value)
        # A group that stops sharing stops the shared app; the private app keeps running.
        with self.captureOnCommitCallbacks(execute=True):
            self.allow(apps=False)
        shared.refresh_from_db()
        private.refresh_from_db()
        self.assertEqual((shared.state, shared.stopped_reason), (InboundApp.State.STOPPED, 'policy'))
        self.assertEqual(private.state, InboundApp.State.ACTIVE)

    def test_another_members_request_does_not_exist(self):
        self.allow()
        pending = self.request()
        other_user = User.objects.create_user(username='apps-bob')
        other = Membership.objects.create(user=other_user, organization=self.company)
        browser = Client()
        browser.force_login(other_user)
        session = browser.session
        session['company_membership'] = str(other.pk)
        session.save()
        self.assertEqual(browser.get(reverse('inbound-app-approve', args=[pending.pk])).status_code, 404)

    def test_decline_and_bounds(self):
        self.allow()
        pending = self.request()
        self.post(reverse('inbound-app-approve', args=[pending.pk]), {'decision': 'decline'})
        pending.refresh_from_db()
        self.assertEqual(pending.state, InboundAppRequest.State.DECLINED)
        self.assertFalse(InboundApp.objects.exists())
        for changes in ({'port': 80}, {'command': []}, {'command': 'python3 app.py'}, {'cwd': '../x'},
                        {'name': ''}):
            with self.subTest(changes=changes), self.assertRaises(ValidationError):
                self.request(**changes)

    def test_active_apps_follow_the_members_computer_size(self):
        # Owner, 2026-11-13 (ADR 0138 amendment): a small computer holds 10 active apps, medium 25, large 50.
        self.allow()
        for index in range(10):
            self.approve(self.request(port=8000 + index))
        pending = self.request(port=9000)
        response = self.post(reverse('inbound-app-approve', args=[pending.pk]), {'decision': 'approve'})
        self.assertEqual(response.status_code, 400)
        self.assertContains(response, 'You already have 10 apps, the most for a small computer.', status_code=400)
        self.assertEqual(InboundApp.objects.filter(state=InboundApp.State.ACTIVE).count(), 10)
        self.member.computer_size = 'medium'
        self.member.save(update_fields=['computer_size'])
        self.approve(self.request(port=9001))
        self.assertEqual(InboundApp.objects.filter(state=InboundApp.State.ACTIVE).count(), 11)

    def test_rotation_ends_the_old_link_and_stop_ends_the_new_one_for_apps_and_pages(self):
        self.allow()
        app = self.approve(self.request())
        self.guest.serve(8080, lambda reader, writer: None)
        # Note: the handler resolves its record composer before its first effect, so a refused composer
        # leaves the app and the edge as they were.
        from workspaces.edition import EditionRefused
        published = len(self.published)
        with patch('tenancy.audit_sink.records', side_effect=EditionRefused('no part')), \
                self.assertRaises(EditionRefused):
            self.post(reverse('inbound-app-rotate', args=[app.pk]))
        app.refresh_from_db()
        self.assertEqual((app.state, len(self.published)), (InboundApp.State.ACTIVE, published))
        self.post(reverse('inbound-app-rotate', args=[app.pk]))
        app.refresh_from_db()
        self.assertEqual((app.state, app.stopped_reason), (InboundApp.State.STOPPED, 'rotated'))
        # A new link keeps the program; only the owner's stop ends it.
        self.assertEqual(self.guest.halted, [])
        with self.assertRaises(ProviderDenied):
            asyncio.run(self.registry.halt({'schema': 1, 'app': str(InboundApp.objects.get(
                state=InboundApp.State.ACTIVE).pk)}))
        self.assertEqual(asyncio.run(self.registry.halt({'schema': 1, 'app': str(app.pk)})), 'idle')
        self.assertIsNone(self.registry.lookup(str(self.company.pk), app.id_digest))
        successor = InboundApp.objects.get(state=InboundApp.State.ACTIVE)
        self.assertNotEqual(successor.app_id, app.app_id)
        self.assertIsNotNone(self.registry.lookup(str(self.company.pk), successor.id_digest))
        self.post(reverse('inbound-app-stop', args=[successor.pk]))
        self.assertIsNone(self.registry.lookup(str(self.company.pk), successor.id_digest))
        self.assertEqual(self.guest.halted, [(str(self.workspace.pk), 8080)])
        # A published interactive page has the same link life: replace ends the old
        # link, stop ends the new one, and the company control or the pages control ends every link.
        import json
        page = {'page': 1, 'title': 'Vendors', 'source': 'export default () => null;', 'data': {'rows': [1]}}
        kept = json.dumps({**page, 'module': 'export default function P(){return null}', 'runtime': 1}).encode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"',
                          self.browser.get(reverse('home')).content.decode()).group(1)
        send = lambda url, body=b'': self.browser.post(url, body, content_type='application/json', HTTP_X_CSRFTOKEN=token)
        with patch('tenancy.company_control_guards.interactive_pages', return_value=True), \
                patch('tenancy.published_pages.prepare', return_value=(kept, None)):
            first = send(reverse('published-page-publish'), json.dumps({**page, 'module': 'ignored', 'visibility': 'public'}))
            self.assertEqual(first.status_code, 200)
            public = Client().get(first.json()['link'].removeprefix('https://platform.example'))
            self.assertEqual(public.status_code, 200)
            self.assertIn(b'export default function P(){return null}', public.content)
            self.assertIn("connect-src 'none'", public['Content-Security-Policy'])
            self.assertIn("frame-ancestors 'none'", public['Content-Security-Policy'])
            # The platform document links to dezk.ai, sends no referrer, and its CSP is unchanged.
            badge = b'<a class="dezk-badge" href="https://dezk.ai" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">'
            self.assertIn(badge, public.content)
            # The document offers the browser's print dialog, which also saves a PDF cleanly.
            self.assertIn(b'<button type="button" id="published-print" class="published-print">Export PDF</button>', public.content)
            self.assertIn(b'media="print"', public.content)
            from tenancy.published_pages import _page_kit_stylesheet_href
            self.assertEqual(_page_kit_stylesheet_href("<link href='/static/x.css' rel='alternate stylesheet'>"), '/static/x.css')
            self.assertEqual(_page_kit_stylesheet_href('<link crossorigin href="/a.css" rel="stylesheet">'), '/a.css')
            self.assertEqual(_page_kit_stylesheet_href('<link rel="icon" href="/favicon.ico">'), '')
            from datetime import timezone as dt_timezone
            from .models import PublishedPage
            shared_at = PublishedPage.objects.get(pk=first.json()['id']).created_at.astimezone(dt_timezone.utc)
            self.assertIn(f'Updated <time datetime="{shared_at.isoformat()}">{shared_at:%-d %b %Y, %H:%M} UTC</time>'.encode(),
                          public.content)
            self.assertIn("img-src data:;", public['Content-Security-Policy'])
            # docs/editions.md decision 2f: in the open edition a public link stops 7 days after it became public and
            # answers as a link that never existed. The commercial edition sets no life here.
            from datetime import timedelta
            since = PublishedPage.objects.get(pk=first.json()['id']).public_since
            address = first.json()['link'].removeprefix('https://platform.example')
            missing = Client().get('/p/' + 'm' * 22 + '/')
            for features, after in ((frozenset(), 404), (frozenset({'sharing_controls'}), 200)):
                with override_settings(FEATURES=features):
                    with patch('django.utils.timezone.now', return_value=since + timedelta(days=7, seconds=-1)):
                        self.assertEqual(Client().get(address).status_code, 200)
                    with patch('django.utils.timezone.now', return_value=since + timedelta(days=7)):
                        late = Client().get(address)
                    self.assertEqual(late.status_code, after)
                    if after == 404:
                        self.assertEqual(late.content, missing.content)
            # The owner sees an expired public link as open only for them, and "public" starts a new life.
            from types import SimpleNamespace
            renewed = since + timedelta(days=8)
            with override_settings(FEATURES=frozenset()), \
                    patch('tenancy.published_pages.timezone', SimpleNamespace(now=lambda: renewed)):
                mine = lambda: next(row for row in self.browser.get(reverse('published-pages-api')).json()['pages']
                                    if row['id'] == first.json()['id'])
                self.assertEqual(mine()['visibility'], 'private')
                self.assertEqual(send(reverse('published-page-action', args=[first.json()['id'], 'public'])).status_code, 200)
                self.assertEqual((mine()['visibility'], Client().get(address).status_code), ('public', 200))
            send(reverse('published-page-action', args=[first.json()['id'], 'replace']))
            gone = Client().get(first.json()['link'].removeprefix('https://platform.example'))
            self.assertEqual(gone.status_code, 404)
            self.assertIn(badge, gone.content)
            pages = self.browser.get(reverse('published-pages-api')).json()['pages']
            current = next(row for row in pages if row['state'] == 'active')
            path = current['link'].removeprefix('https://platform.example')
            self.assertEqual(Client().get(path).status_code, 200)
            with patch('tenancy.company_controls.settings_for', return_value={'page_publishing': False}):
                self.assertEqual(Client().get(path).status_code, 404)
                self.assertEqual(send(reverse('published-page-publish'), json.dumps(page)).status_code, 400)
            send(reverse('published-page-action', args=[current['id'], 'stop']))
            self.assertEqual(Client().get(path).status_code, 404)
            # A page is for company members by default. Its link opens a Dezk pane, `/p/<id>/`
            # refuses it, and a colleague's signed-in page reads it; another company's member cannot.
            from .models import PublishedPage
            shared = send(reverse('published-page-publish'), json.dumps(page)).json()
            self.assertEqual(shared['link'], f'https://platform.example/#pane=page:{shared["id"]}')
            row = PublishedPage.objects.get(pk=shared['id'])
            self.assertEqual(Client().get(f'/p/{row.page_id}/').status_code, 404)
            self.assertEqual([(item['id'], item['mine']) for item in
                              self.browser.get(reverse('published-pages-api')).json()['company']], [(shared['id'], True)])

            def reader(name, company):
                browser, user = Client(), User.objects.create_user(username=name)
                browser.force_login(user)
                session = browser.session
                session['company_membership'] = str(Membership.objects.create(user=user, organization=company).pk)
                session.save()
                return browser.get(reverse('published-page-company', args=[row.pk]))
            # ADR 0295 slice 4 (owner, 2026-11-18): a company member's view gives a required record to the audit sink
            # before the page; an anonymous view of a public link gives none, and a refused record sends nothing.
            views = []
            audit = (patch('tenancy.audit_sink.enabled', return_value=True),
                     patch('tenancy.audit_sink._send', side_effect=lambda record: views.append(record) or {}))
            with audit[0], audit[1]:
                self.assertEqual(reader('pages-bob', self.company).json()['page']['module'], json.loads(kept)['module'])
            bob = Membership.objects.get(user__username='pages-bob')
            from .audit_sink import composed, records

            def viewed(member):
                return composed('page.view', {'tenant': str(self.company.pk), 'member': str(member.pk),
                                              'share': str(row.pk), 'part': 'page', 'digest': row.digest,
                                              'outcome': 'read'}, records())
            self.assertEqual(views, [viewed(bob)])
            with audit[0], patch('tenancy.audit_sink._send', side_effect=OSError):
                self.refused_record_checks(lambda: reader('pages-cy', self.company))
            elsewhere = Organization.objects.create(name='Elsewhere', slug='pages-elsewhere')
            self.assertEqual(reader('pages-dave', elsewhere).status_code, 404)
            send(reverse('published-page-action', args=[shared['id'], 'public']))
            views.clear()
            with audit[0], audit[1]:
                self.assertEqual(Client().get(f'/p/{row.page_id}/').status_code, 200)
                self.assertEqual(views, [])
                self.assertEqual(self.browser.get(f'/p/{row.page_id}/').status_code, 200)
            self.assertEqual(security_records(views, 'page.view'),
                             self.public_view_records(viewed(self.member)))
            self.assertEqual(reader('pages-erin', self.company).status_code, 404)
            # The Shared page previews the member's own public share inside Dezk.
            self.assertEqual(self.browser.get(reverse('published-page-company', args=[row.pk])).json()['page']['module'],
                             json.loads(kept)['module'])
        # ADR 0280: a shown file that is not a page shares as a frozen copy of its bytes, with
        # interactive pages off. The type comes from the bytes; the bytes are an opaque download.
        conversation = '40000000-0000-4000-8000-0000000000c1'
        def share_file(body, name='plan.md', visibility='public', content_type='application/octet-stream', **follow):
            return self.browser.post(reverse('published-file-publish'), body, content_type=content_type,
                                     HTTP_X_CSRFTOKEN=token, HTTP_X_FILE_NAME=name, HTTP_X_TITLE='Q4%20plan',
                                     HTTP_X_VISIBILITY=visibility, **follow)
        from tenancy import published_pages
        with patch('tenancy.company_control_guards.interactive_pages', return_value=False):
            shared_file = share_file(b'# Plan\n\n<script>alert(1)</script>\n')
            self.assertEqual(shared_file.status_code, 200, shared_file.content)
            path = shared_file.json()['link'].removeprefix('https://platform.example')
            document = Client().get(path)
            self.assertEqual(document.status_code, 200)
            self.assertIn(b'"type": "text/markdown"', document.content)
            self.assertNotIn(b'<script>alert', document.content)
            self.assertIn("frame-ancestors 'none'", document['Content-Security-Policy'])
            # With interactive pages off, an HTML file does not run; with them on, it runs in the
            # run frame, which the page may frame and which needs no sign-in.
            self.assertIn(b'"runs": false', document.content)
            self.assertIn("frame-src 'self' blob:", document['Content-Security-Policy'])
            self.assertEqual(Client().get('/files/run-frame/')['Content-Security-Policy'].split(';')[0], 'sandbox allow-scripts')
            with patch('tenancy.company_control_guards.interactive_pages', return_value=True):
                self.assertIn(b'"runs": true', Client().get(path).content)
            self.assertIn(b'<a class="dezk-badge" href="https://dezk.ai"', document.content)
            self.assertIn(b'Updated <time datetime="', document.content)
            self.assertIn(b'id="published-print"', document.content)
            # The page links to the file, so a visitor can download what the preview cannot show.
            self.assertIn(f'<a id="published-download" class="published-print" href="{path}file" download>Download the file</a>'.encode(),
                          document.content)
            def got(response):
                return b''.join(response.streaming_content) if response.streaming else response.content
            data = Client().get(path + 'file')
            self.assertEqual(data['Content-Length'], '34')
            self.assertEqual((got(data), data['Content-Type'], data['X-File-Type'], data['Content-Security-Policy']),
                             (b'# Plan\n\n<script>alert(1)</script>\n', 'application/octet-stream', 'text/markdown',
                              "sandbox; default-src 'none'"))
            item = next(row for row in self.browser.get(reverse('published-pages-api')).json()['pages']
                        if row['id'] == shared_file.json()['id'])
            self.assertEqual((item['kind'], item['title']), ('file', 'Q4 plan'))
            send(reverse('published-page-action', args=[item['id'], 'replace']))
            self.assertEqual(Client().get(path + 'file').status_code, 404)
            successor = PublishedPage.objects.get(kind='file', state='active')
            self.assertEqual(published_pages.stored_file(successor), b'# Plan\n\n<script>alert(1)</script>\n')
            send(reverse('published-page-action', args=[successor.pk, 'company']))
            browser, user = Client(), User.objects.create_user(username='files-fay')
            browser.force_login(user)
            session = browser.session
            session['company_membership'] = str(Membership.objects.create(user=user, organization=self.company).pk)
            session.save()
            company = browser.get(reverse('published-page-company', args=[successor.pk]))
            self.assertEqual(company.json()['file']['type'], 'text/markdown')
            views = []
            with patch('tenancy.audit_sink.enabled', return_value=True), \
                    patch('tenancy.audit_sink._send', side_effect=lambda record: views.append(record) or {}):
                self.assertEqual(got(browser.get(company.json()['file']['url'])), published_pages.stored_file(successor))
            # The file's bytes go to the audit sink at its file address, not when the pane opens.
            from .audit_sink import composed, records
            self.assertEqual(views, [composed('page.view', {
                'tenant': str(self.company.pk), 'member': session['company_membership'], 'share': str(successor.pk),
                'part': 'file', 'digest': successor.digest, 'outcome': 'read'}, records())])
            self.assertEqual(Client().get(f'/p/{successor.page_id}/file').status_code, 404)
            # CASA 5.2.1: only the fixed list shares; the extension, the declared type and the bytes must agree.
            refused = 'This type of file cannot be shared. Share a document, text, code, image or archive file.'
            for body, name, declared in ((b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 32, 'clip.mp4', 'video/mp4'),
                                         (b'MZ\x90\x00\x03\x00', 'tool.exe', 'application/octet-stream'),
                                         (b'%PDF-1.4 not an image', 'photo.png', 'image/png'),
                                         (b'MZ\x90\x00\x03\x00', 'notes.txt', 'text/plain'),
                                         (b'# Plan', 'plan.md', 'application/x-msdownload')):
                with self.subTest(name=name, declared=declared):
                    self.assertEqual(share_file(body, name, content_type=declared).json()['error'], refused)
            self.assertEqual(share_file(b'x' * (20 * 1024 * 1024 + 1), 'big.txt').status_code, 413)
            # The former Office formats share when their bytes start with the compound file header.
            self.assertNotIn('error', share_file(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 synthetic', 'budget.xls',
                                                 content_type='application/vnd.ms-excel').json())
            # A shared deck keeps the PDF that the member's computer made from it. Only a PDF for an
            # active deck share is kept; a new version of the deck has none until slides are set again.
            deck = share_file(b'PK\x03\x04deck', 'q4.pptx').json()
            def put_slides(page, body):
                return self.browser.post(reverse('published-page-action', args=[page, 'slides']), body,
                                         content_type='application/octet-stream', HTTP_X_CSRFTOKEN=token)
            self.assertEqual(put_slides(deck['id'], b'not a pdf').status_code, 400)
            self.assertEqual(put_slides(successor.pk, b'%PDF-1.4 q4').json()['error'], 'This share is not a presentation.')
            self.assertEqual(put_slides(deck['id'], b'%PDF-1.4 q4').status_code, 200)
            deck_path = deck['link'].removeprefix('https://platform.example')
            self.assertIn(b'"slides_size": 11', Client().get(deck_path).content)
            pdf = Client().get(deck_path + 'slides')
            self.assertEqual((got(pdf), pdf['X-File-Type'], pdf['X-File-Name'], pdf['Content-Security-Policy']),
                             (b'%PDF-1.4 q4', 'application/pdf', 'q4.pdf', "sandbox; default-src 'none'"))
            row = PublishedPage.objects.get(pk=deck['id'])
            published_pages._take(self.member, row, published_pages._version_fields(row, 'q4.pptx', b'PK\x03\x04v2'),
                                   published_pages.audit_sink.records())
            self.assertEqual(Client().get(deck_path + 'slides').status_code, 404)
            self.assertNotIn(b'"slides"', Client().get(deck_path).content)
            send(reverse('published-page-action', args=[deck['id'], 'stop']))
            with patch('tenancy.company_controls.settings_for', return_value={'page_publishing': False}):
                self.assertEqual(share_file(b'# Plan').status_code, 400)
                self.assertEqual(browser.get(company.json()['file']['url']).status_code, 404)
            # ADR 0280 (owner, 2026-11-09): a share made from a shown file follows it. A version that
            # would not share as new is kept out; a paused share stays as it is. The binding is the
            # member's own label. Owner, 2026-11-11: a link for anyone takes a new version only
            # when the member publishes it; a members-only link takes it at once (the page below).
            from workspaces.connector_endpoint_registry import django_shared_files
            follows, update = django_shared_files()
            tenant, subject = str(self.company.pk), str(self.member.pk)
            self.assertEqual(share_file(b'# Plan', HTTP_X_CONVERSATION='x', HTTP_X_PATH='out/plan.md').status_code, 400)
            agent = '50000000-0000-4000-8000-0000000000b1'
            followed = share_file(b'# Plan v1', HTTP_X_CONVERSATION=conversation, HTTP_X_PATH='out%2Fplan.md',
                                  HTTP_X_BOT=agent).json()
            link = followed['link'].removeprefix('https://platform.example') + 'file'
            self.assertFalse(follows(tenant, subject, conversation, 'out/other.md'))
            self.assertTrue(follows(tenant, subject, conversation, 'out/plan.md'))
            # An open viewer asks the check address for the version; it reads no bytes.
            check = link.removesuffix('file') + 'version'
            self.assertIn(check.encode(), Client().get(link.removesuffix('file')).content)
            first = Client().get(check).json()
            self.assertEqual(first['size'], 9)
            with patch('tenancy.published_pages.audit_sink.reserve_then_record') as audit:
                self.assertEqual(update(tenant, subject, conversation, 'out/plan.md', 'plan.md', b'# Plan v2'),
                                 {'updated': 0, 'kept': 1})
                self.assertEqual(got(Client().get(link)), b'# Plan v1')
                audit.assert_not_called()
                item = next(row for row in self.browser.get(reverse('published-pages-api')).json()['pages'] if row['id'] == followed['id'])
                self.assertTrue(item['waiting_at'])
                # The registry wrote the waiting version, so the web may not set its time.
                with patch('tenancy.share_store.os.utime', side_effect=PermissionError):
                    published = send(reverse('published-page-action', args=[followed['id'], 'publish-version']))
                self.assertEqual(published.status_code, 200, published.content)
                record = audit.call_args.args[0]
                self.assertEqual(len(security_records([record], 'page.update')), 1)
            self.assertEqual(got(Client().get(link)), b'# Plan v2')
            self.assertNotEqual(Client().get(check).json()['version'], first['version'])
            self.assertIn(b'It shows the newest version', Client().get(link.removesuffix('file')).content)
            clip = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 32
            self.assertEqual(update(tenant, subject, conversation, 'out/plan.md', 'clip.mp4', clip), {'updated': 0, 'kept': 1})
            self.assertEqual(update('40000000-0000-4000-8000-0000000000c9', subject, conversation, 'out/plan.md', 'plan.md', b'x'), {'updated': 0, 'kept': 0})
            send(reverse('published-page-action', args=[followed['id'], 'pause']))
            self.assertFalse(follows(tenant, subject, conversation, 'out/plan.md'))
            self.assertEqual(update(tenant, subject, conversation, 'out/plan.md', 'plan.md', b'# Plan v3'), {'updated': 0, 'kept': 0})
            self.assertEqual(got(Client().get(link)), b'# Plan v2')
            item = next(row for row in self.browser.get(reverse('published-pages-api')).json()['pages'] if row['id'] == followed['id'])
            self.assertEqual((item['path'], item['follows'], item['conversation']), ('out/plan.md', False, conversation))
            # The share names the agent it came from, a label for the Shared page; anything else is no agent.
            self.assertEqual(item['bot'], agent)
            other = share_file(b'# Other', HTTP_X_BOT='not-an-agent').json()['id']
            self.assertEqual(PublishedPage.objects.get(pk=other).bot, '')
            self.assertTrue(item['updated_at'])
            # A paused share has no check address; a members-only share's version is for members only.
            self.assertNotIn(check.encode(), Client().get(link.removesuffix('file')).content)
            send(reverse('published-page-action', args=[followed['id'], 'company']))
            self.assertEqual(Client().get(check).status_code, 404)
            self.assertEqual(self.browser.get(reverse('published-version-company', args=[followed['id']])).json()['size'], 9)
            # The reconcile deletes the files of shares that ended and keeps the live and the
            # earlier version.
            import os
            import time
            with patch('tenancy.published_pages.audit_sink.reserve_then_record'):
                result = published_pages.reconcile_store(now=time.time() + 7200)
            self.assertEqual((result['stopped'], result['missing']), (0, []))
            self.unstored_share_checks()
            live = PublishedPage.objects.get(pk=followed['id'])
            folder = os.path.join(self.store, str(self.company.pk))
            self.assertEqual(sorted(os.listdir(folder)), sorted(str(row.pk) for row in PublishedPage.objects.filter(
                kind='file', state='active')))
            self.assertEqual(sorted(os.listdir(os.path.join(folder, str(live.pk)))), sorted([live.digest, live.previous_digest]))
            # A delayed tidy from an earlier update reads the row under its lock, so it keeps the
            # version that a later update already wrote.
            from django.db import connection
            from tenancy import share_store
            send(reverse('published-page-action', args=[followed['id'], 'follow']))
            with self.captureOnCommitCallbacks(execute=False) as first_tidy:
                self.assertEqual(update(tenant, subject, conversation, 'out/plan.md', 'plan.md', b'# Plan v3'),
                                 {'updated': 1, 'kept': 0})
            with self.captureOnCommitCallbacks(execute=False) as second_tidy:
                self.assertEqual(update(tenant, subject, conversation, 'out/plan.md', 'plan.md', b'# Plan v4'),
                                 {'updated': 1, 'kept': 0})
            events = []
            real_select_for_update = PublishedPage.objects.select_for_update
            real_keep = share_store.keep
            def record_lock(*args, **kwargs):
                events.append(('lock', len(connection.atomic_blocks)))
                return real_select_for_update(*args, **kwargs)
            def record_keep(*args, **kwargs):
                events.append(('keep', len(connection.atomic_blocks)))
                return real_keep(*args, **kwargs)
            base_blocks = len(connection.atomic_blocks)
            with patch.object(PublishedPage.objects, 'select_for_update', side_effect=record_lock), \
                    patch.object(share_store, 'keep', side_effect=record_keep):
                for callback in first_tidy:
                    callback()
            live.refresh_from_db()
            self.assertEqual(published_pages.stored_file(live), b'# Plan v4')
            self.assertEqual(got(self.browser.get(reverse('published-file-company', args=[live.pk]))), b'# Plan v4')
            self.assertEqual(sorted(os.listdir(os.path.join(folder, str(live.pk)))),
                             sorted([live.digest, live.previous_digest]))
            self.assertEqual(events, [('lock', base_blocks + 1), ('keep', base_blocks + 1)])
            for callback in second_tidy:
                callback()
            self.assertEqual(published_pages.stored_file(live), b'# Plan v4')
            # The tidy runs after the commit, so a database error in it is logged and fails no request.
            with patch.object(PublishedPage.objects, 'select_for_update', side_effect=OperationalError('db')), \
                    self.assertLogs('tenancy.published_pages', level='WARNING') as logs:
                for callback in second_tidy:
                    callback()
            self.assertEqual(logs.output, ['WARNING:tenancy.published_pages:Share store tidy failed: OperationalError'])
        # A shared page follows its package the same way: the host's new package is checked and compiled again.
        with patch('tenancy.company_control_guards.interactive_pages', return_value=True), \
                patch('tenancy.published_pages.prepare', return_value=(kept, None)):
            followed = send(reverse('published-page-publish'), json.dumps(
                {**page, 'conversation': conversation, 'path': 'pages/vendors/vendors.page.json'})).json()
            later = json.dumps({**page, 'module': 'export default function P(){return 2}', 'runtime': 1}).encode()
            with patch('tenancy.published_pages.prepare', return_value=(later, None)):
                self.assertEqual(update(tenant, subject, conversation, 'pages/vendors/vendors.page.json', 'vendors.page.json',
                                        b'{"page": 1}'), {'updated': 1, 'kept': 0})
            self.assertEqual(PublishedPage.objects.get(pk=followed['id']).module, 'export default function P(){return 2}')
            # Only the document of a following page may ask this site for its version (ADR 0280, an exception to ADR 0224).
            send(reverse('published-page-action', args=[followed['id'], 'public']))
            from .models import Connector, HostnamePolicyDocument, Team
            priv_team = Team.objects.create(organization=self.company, name='PrivateLinkTeam', revision=1)
            HostnamePolicyDocument.objects.create(
                organization=self.company, created_by=self.admin, revision=100, mode='defaults-plus-team',
                company_defaults=['public-docs.example.test'],
                team_grants={str(priv_team.pk): ['secret-team.example.test']},
                company_locks=['locked.example.test'],
            )
            Connector.objects.create(organization=self.company, revision=1, label='pubconn', kind=Connector.Kind.MCP,
                                     origin='https://public-conn.example.test', audience='everyone', enabled=True, created_by=self.admin)
            Connector.objects.create(organization=self.company, revision=1, label='privconn', kind=Connector.Kind.MCP,
                                     origin='https://private-conn.example.test', audience=[str(priv_team.pk)], enabled=True, created_by=self.admin)
            shown = Client().get(f"/p/{PublishedPage.objects.get(pk=followed['id']).page_id}/")
            self.assertIn("connect-src 'self'", shown['Content-Security-Policy'])
            # Anonymous public pages never leak internal company allow/deny/team hostnames.
            import re as _re
            match = _re.search(rb'<script id="published-page-data" type="application/json">(.*?)</script>', shown.content)
            self.assertIsNotNone(match)
            pub_payload = json.loads(match.group(1).decode('utf-8'))
            self.assertEqual(pub_payload['links'], {'mode': 'confirm', 'allow': [], 'deny': [], 'copy_allowed': True, 'reason': ''})
            for leaked in (b'public-docs.example.test', b'public-conn.example.test', b'locked.example.test',
                           b'secret-team.example.test', b'private-conn.example.test'):
                self.assertNotIn(leaked, shown.content)
            # The document says when the share last took a new version.
            changed = PublishedPage.objects.get(pk=followed['id']).updated_at.astimezone(dt_timezone.utc)
            self.assertIn(f'datetime="{changed.isoformat()}">{changed:%-d %b %Y, %H:%M} UTC'.encode(), shown.content)
            self.assertIn(b'/version', shown.content)

    def test_switch_off_administrator_stop_and_suspension_stop_apps(self):
        # docs/editions.md: inbound apps are core. Without the device tool kind and its policy hooks the
        # apps switch, the group setting, policy resolution and the stops below work the same; each device feature
        # reads as off, nothing waits to resume, and a device action refuses. The providers registry keeps the parts
        # that the former dezk.provider plugin gave. The group setting row has only its apps choice: a
        # save that names another choice refuses, and its payload and its group editor row have no other entry.
        # N17-TB-6: a tree with extensions refuses without the policy hooks, so the body reads the tree as open.
        from testing.edition_test_support import as_open_edition
        from workspaces.extensions import KINDS
        self.enterContext(as_open_edition(*(kind for kind in KINDS if kind != 'providers')))
        from workspaces import extensions
        from publication.models import AuthorityRecord
        from .group_views import _no_page_action, group_snapshot
        from .sign_in_resume import pending_resume_url
        files = [{'name': 'operations', 'type': 'allowed-set', 'value': ['device:file:read', 'device:file:create']}]
        none = [{'name': 'operations', 'type': 'allowed-set', 'value': []}]
        profile = PolicyProfile(platform_envelope=files, company_defaults=none, team_delegation_ceiling=files)
        self.assertEqual((extensions.contribute('policy.features', profile=profile),
                          extensions.contribute('policy.revoking', organization=self.company)), ({}, {}))
        self.assertIsNone(pending_resume_url({'device_enrollment': {
            'public_key': 'A' * 43, 'label': 'Laptop', 'redirect_uri': 'http://127.0.0.1:4567/callback', 'state': 'S' * 16}}))
        self.group_action_checks()
        self.assertIsNone(extensions.around('group.action', _no_page_action)(self.admin, 'page', {'name': 'Builders'}))
        self.allow()
        self.assertTrue(permits(self.member))
        with self.assertRaisesMessage(ValidationError, extensions.NOT_OFFERED):
            save_group_access_policy(self.admin, self.team, apps=False, other=False,
                                     expected_revision=current_group_access_policy(self.team).revision)
        self.assertEqual(set(AuthorityRecord.objects.filter(payload__operation='group-device-ssh-policy').get().payload),
                         {'schema', 'operation', 'actor', 'group', 'previous_revision', 'apps'})
        # Note: a tree with extensions whose group hooks are missing refuses the group page; the page of an
        # open tree has the row without device entries. N17-TB-6: it also refuses the member's policy, the group
        # setting choices and the revocation after a narrowing change; it never takes the wider stored rule.
        from .computer_features import _revoke_after_commit, group_access
        from .managed_policy import resolve_subject_policy
        with patch('workspaces.edition.open_tree', return_value=False):
            for refused in (lambda: group_snapshot(self.admin), lambda: resolve_subject_policy(self.member),
                            lambda: group_access(profile)):
                with self.assertRaises(EditionRefused):
                    refused()
            with self.assertRaises(EditionRefused), self.captureOnCommitCallbacks(execute=True):
                _revoke_after_commit(self.admin)
        with patch('workspaces.edition.open_tree', return_value=True):
            self.assertEqual(list(group_snapshot(self.admin)['groups'][0])[:3], ['ssh_revision', 'apps_enabled', 'id'])
        first = self.approve(self.request())
        with self.captureOnCommitCallbacks(execute=True):
            disable_inbound_apps(self.admin)
        first.refresh_from_db()
        self.assertEqual((first.state, first.stopped_reason), (InboundApp.State.STOPPED, 'policy'))
        self.allow()
        second = self.approve(self.request(port=8081))
        administrator_stop(self.admin, str(second.pk))
        second.refresh_from_db()
        self.assertEqual(second.stopped_reason, 'administrator')
        third = self.approve(self.request(port=8082))
        self.assertEqual(stop_member_apps(self.member), [])
        third.refresh_from_db()
        self.assertEqual(third.stopped_reason, 'membership')
        # A lost RPC reply after the edge persisted revision 2 must not pin the app at a stale revision.
        import json
        from . import inbound_apps
        normal_publish = inbound_apps.publish.side_effect
        lost = set()

        def lose_once(request, operation):
            result = normal_publish(request, operation)
            if operation['action'] == 'app.publish' and operation['record']['app'] in lost:
                lost.remove(operation['record']['app'])
                raise TimeoutError('lost reply')
            return result

        def act(action, body):
            token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"',
                              self.browser.get(reverse('home')).content.decode()).group(1)
            return self.browser.post(reverse('inbound-apps-api-action', args=[action]), json.dumps(body),
                                     content_type='application/json', HTTP_X_CSRFTOKEN=token)

        def switch_off(_row):
            with self.captureOnCommitCallbacks(execute=True):
                disable_inbound_apps(self.admin)

        with patch.object(inbound_apps.publish, 'side_effect', side_effect=lose_once):
            for idx, (reason, stop) in enumerate((
                ('owner', lambda row: self.assertEqual(
                    self.post(reverse('inbound-app-stop', args=[row.pk])).status_code, 302)),
                ('administrator', lambda row: administrator_stop(self.admin, str(row.pk))),
                ('membership', lambda row: self.assertEqual(stop_member_apps(self.member), [])),
                ('policy', switch_off),
            ), start=1):
                self.allow()
                row = self.approve(self.request(port=8090 + idx))
                lost.add(str(row.pk))
                self.assertEqual(act('visibility', {'id': str(row.pk), 'visibility': 'public'}).status_code, 400)
                self.assertEqual(self.registry.apps[str(row.pk)]['revision'], 2)
                self.assertEqual(self.registry.apps[str(row.pk)]['visibility'], 'public')
                row.refresh_from_db()
                self.assertEqual((row.state, row.visibility), (InboundApp.State.ACTIVE, InboundApp.Visibility.COMPANY))
                if idx > 1:
                    self.assertEqual(row.revision, 2)
                stop(row)
                row.refresh_from_db()
                self.assertEqual((row.state, row.visibility, row.stopped_reason, row.revision),
                                 (InboundApp.State.STOPPED, InboundApp.Visibility.COMPANY, reason, 3))
                self.assertEqual((self.registry.apps[str(row.pk)]['state'], self.registry.apps[str(row.pk)]['revision']),
                                 ('stopped', 3))
            self.allow()
            paused = self.approve(self.request(port=8095))
            lost.add(str(paused.pk))
            self.assertEqual(act('pause', {'id': str(paused.pk)}).status_code, 400)
            self.assertEqual((self.registry.apps[str(paused.pk)]['state'],
                              self.registry.apps[str(paused.pk)]['revision']), ('paused', 2))
            paused.refresh_from_db()
            self.assertEqual((paused.state, paused.revision), (InboundApp.State.ACTIVE, 2))
            self.assertEqual(act('stop', {'id': str(paused.pk)}).status_code, 200)
            paused.refresh_from_db()
            self.assertEqual((paused.state, paused.stopped_reason, paused.revision),
                             (InboundApp.State.STOPPED, 'owner', 3))
            self.assertEqual((self.registry.apps[str(paused.pk)]['state'],
                              self.registry.apps[str(paused.pk)]['revision']), ('stopped', 3))
        self.assertEqual(self.registry.by_digest, {})

    def test_security_list_names_the_member_of_each_active_app(self):
        self.allow()
        app = self.approve(self.request())
        self.assertEqual(listed(self.company), [{'id': str(app.pk), 'name': 'Notes', 'port': 8080, 'member': 'apps-alice',
                                                 'created_at': app.created_at.isoformat()}])


    def test_bot_requests_never_return_the_app_id(self):
        with self.assertRaises(AppRefused) as refused:
            bot_propose(self.member, bot='b', name='Notes', port=8080, command=['x'], cwd='')
        self.assertEqual(refused.exception.code, 'not-allowed')
        self.allow()
        with self.assertRaises(AppRefused) as refused:
            bot_propose(self.member, bot='b', name='Notes', port=22, command=['x'], cwd='')
        self.assertEqual(refused.exception.code, 'invalid-arguments')
        answer = bot_propose(self.member, bot='b', name='Notes', port=8080, command=['python3', 'app.py'], cwd='')
        self.assertEqual(answer['approve_url'], f"https://platform.example/apps/approve/{answer['id']}")
        app = self.approve(InboundAppRequest.objects.get(pk=answer['id']))
        listing = bot_list(self.member)
        self.assertEqual({item['state'] for item in listing}, {'active'})
        self.assertNotIn(app.app_id, repr(listing))
        # An app shared with anyone with the link lists that public link, and only while it is active.
        app.visibility = InboundApp.Visibility.PUBLIC
        app.save(update_fields=['visibility'])
        self.assertEqual(bot_list(self.member)[0]['link'],
                         f'https://platform.example/{self.member.organization_id}/{app.app_id}/')
        self.assertEqual(bot_list_checked(bot_list(self.member))[0]['link'], link(app))
        app.state = InboundApp.State.PAUSED
        app.save(update_fields=['state'])
        self.assertNotIn(app.app_id, repr(bot_list(self.member)))
        for _ in range(9):
            bot_propose(self.member, bot='b', name='Notes', port=8080, command=['x'], cwd='')
        bot_propose(self.member, bot='b', name='Notes', port=8080, command=['x'], cwd='')
        with self.assertRaises(AppRefused) as refused:
            bot_propose(self.member, bot='b', name='Notes', port=8080, command=['x'], cwd='')
        self.assertEqual(refused.exception.code, 'too-many')

    def test_no_public_origin_records_nothing(self):
        self.allow()
        with override_settings(PUBLIC_ORIGIN=''), self.assertRaises(AppRefused) as refused:
            bot_propose(self.member, bot='b', name='Notes', port=8080, command=['x'], cwd='')
        self.assertEqual(refused.exception.code, 'unavailable')
        self.assertFalse(InboundAppRequest.objects.exists())


    def test_panel_api_lists_and_acts_on_own_requests_only(self):
        import json
        self.allow()
        pending = self.request()
        page = self.browser.get(reverse('home'))
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page.content.decode()).group(1)
        data = self.browser.get(reverse('inbound-apps-api')).json()
        self.assertEqual([item['id'] for item in data['pending']], [str(pending.pk)])

        def act(action, target):
            return self.browser.post(reverse('inbound-apps-api-action', args=[action]), json.dumps({'id': target}),
                                     content_type='application/json', HTTP_X_CSRFTOKEN=token)
        answer = act('approve', str(pending.pk)).json()
        live = answer['snapshot']['active'][0]
        app = InboundApp.objects.get(pk=live['id'])
        self.assertEqual(live['link'], link(app))
        self.assertEqual(act('approve', str(pending.pk)).status_code, 400)
        rotated = act('rotate', live['id']).json()['snapshot']
        self.assertNotEqual(rotated['active'][0]['link'], live['link'])
        self.assertEqual(rotated['stopped'][0]['reason'], 'Link replaced')
        # ADR 0201: a pane on the old record finds its successor by the shared request.
        self.assertEqual(rotated['stopped'][0]['request'], rotated['active'][0]['request'])
        self.assertIsNotNone(rotated['active'][0]['request'])
        self.guest.serve(8080, lambda reader, writer: None)
        stopped = act('stop', rotated['active'][0]['id']).json()
        self.assertEqual(stopped['snapshot']['active'], [])
        self.assertEqual(stopped['notice'], 'Notes is stopped. Its link no longer works. '
                                            'Its program on your computer is stopped too.')
        # A relay that does not confirm, as on an older computer image, is said plainly.
        self.guest.halt = lambda owner, port: asyncio.sleep(0, 'unavailable')
        self.registry.on_halt(self.guest.halt)
        again = act('approve', str(self.request().pk)).json()['snapshot']['active'][0]['id']
        # Pause keeps the link and setup and stops the program; Resume serves the same link again.
        before = next(item for item in act('pause', again).json()['snapshot']['paused'] if item['id'] == again)
        self.assertEqual(self.published[-1]['state'], 'paused')
        self.assertEqual(act('pause', again).json()['error'], 'Resume this app first.')
        resumed = act('resume', again).json()
        self.assertTrue(resumed['notice'].startswith('Notes is running again at the same link.'))
        self.assertEqual([item['link'] for item in resumed['snapshot']['active'] if item['id'] == again], [before['link']])
        self.assertEqual(self.published[-1]['state'], 'active')
        self.assertEqual(act('resume', again).json()['error'], 'This app is not paused.')
        self.assertTrue(act('stop', again).json()['notice'].endswith(
            'Its program may still run on your computer until the computer stops.'))
        self.assertEqual(act('stop', 'not-a-uuid').status_code, 404)
        self.assertEqual(act('launch', live['id']).status_code, 404)
        other_user = User.objects.create_user(username='apps-carol')
        other = Membership.objects.create(user=other_user, organization=self.company)
        foreign = InboundAppRequest.objects.create(membership=other, name='Other', port=8080, command=['x'], cwd='',
                                                   expires_at=pending.expires_at)
        self.assertEqual(act('decline', str(foreign.pk)).status_code, 404)
        # A new app is for company members by default: its link opens a Dezk pane and its
        # record says so; the owner can make it public and back, which the edge sees at once.
        member_app = InboundApp.objects.get(pk=act('approve', str(self.request(port=8081).pk)).json()['snapshot']['active'][0]['id'])
        self.assertEqual((member_app.visibility, link(member_app)),
                         ('company', f'{settings.PUBLIC_ORIGIN}/#pane=app:{member_app.pk}'))
        # An app that an agent asked for keeps full access.
        self.assertEqual((self.published[-1]['visibility'], self.published[-1]['access']), ('company', 'edit'))

        def visibility(value, **access):
            return self.browser.post(reverse('inbound-apps-api-action', args=['visibility']),
                                     json.dumps({'id': str(member_app.pk), 'visibility': value, **access}),
                                     content_type='application/json', HTTP_X_CSRFTOKEN=token)
        # The owner shares it to view; an unknown access is refused and changes nothing.
        self.assertIn('can view it in Dezk', visibility('company', access='view').json()['notice'])
        self.assertEqual((self.published[-1]['access'], self.published[-1]['revision']), ('view', 2))
        self.assertEqual(visibility('company', access='read').status_code, 400)
        self.assertEqual(self.published[-1]['revision'], 2)
        self.assertIn('Anyone with its link can view it', visibility('public').json()['notice'])
        self.assertEqual((self.published[-1]['visibility'], self.published[-1]['revision']), ('public', 3))
        # Owner, 2026-11-11: off by default, a public app carries no standing wake. When the company
        # allows it, the record carries one, the next cycle keeps it, and turning it off ends it.
        self.assertEqual(self.published[-1]['wake'], '')
        self.public_link_control_checks(visibility, member_app)
        # The owner shares it with several of their own groups, each to view or to edit,
        # and sees how many members each group has; another group, or one twice, is refused.
        ops = save_group(self.admin, name='Ops', subjects=[str(self.member.pk)])
        groups = self.browser.get(reverse('inbound-apps-api')).json()['groups']
        self.assertEqual(groups, [{'id': str(self.team.pk), 'name': 'Builders', 'members': 1},
                                  {'id': str(ops.pk), 'name': 'Ops', 'members': 1}])
        finance = save_group(self.admin, name='Finance', subjects=[str(self.admin.pk)])
        for shares in ([{'group': str(finance.pk), 'access': 'view'}], [],
                       [{'group': str(ops.pk), 'access': 'view'}, {'group': str(ops.pk), 'access': 'edit'}]):
            with self.subTest(shares=shares):
                self.assertEqual(visibility('company', shares=shares).status_code, 400)
        shared = visibility('company', shares=[{'group': str(self.team.pk), 'access': 'view'},
                                               {'group': str(ops.pk), 'access': 'edit'}]).json()
        self.assertIn('Members of Builders can view it; members of Ops can view and change it', shared['notice'])
        self.assertEqual(sorted((item['name'], item['access']) for item in shared['snapshot']['active'][0]['shares']),
                         [('Builders', 'view'), ('Ops', 'edit')])
        # A colleague sees the company's members-only apps and gets a visit; a member of another
        # company, a public app, and a stopped app all get the same refusal.
        self.browser.force_login(other_user)
        session = self.browser.session
        session['company_membership'] = str(other.pk)
        session.save()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"',
                          self.browser.get(reverse('home')).content.decode()).group(1)

        def visit(target):
            return self.browser.post(reverse('inbound-app-visit'), json.dumps({'id': target}),
                                     content_type='application/json', HTTP_X_CSRFTOKEN=token)
        # Outside the group the app is not listed and opens nothing; in the group it is.
        self.assertEqual(self.browser.get(reverse('inbound-apps-api')).json()['company'], [])
        self.assertEqual(visit(str(member_app.pk)).status_code, 404)
        self.team = save_group(self.admin, name='Builders', subjects=[str(self.member.pk), str(other.pk)],
                               group=self.team.pk, expected_revision=self.team.revision)
        listed = self.browser.get(reverse('inbound-apps-api')).json()['company']
        self.assertEqual([(item['id'], item['mine'], item['access'], item['groups']) for item in listed],
                         [(str(member_app.pk), False, 'view', ['Builders'])])
        from workspaces.app_contract import visit_digest

        def access_of(answer):
            return self.registry.visit(visit_digest(answer['path'].rstrip('/').rsplit('~', 1)[1]), str(member_app.pk))['access']
        self.assertEqual(access_of(visit(str(member_app.pk)).json()), 'view')
        # In two of the groups, the higher access wins.
        save_group(self.admin, name='Ops', subjects=[str(self.member.pk), str(other.pk)], group=ops.pk,
                   expected_revision=ops.revision)
        listed = self.browser.get(reverse('inbound-apps-api')).json()['company']
        self.assertEqual([(item['access'], item['groups']) for item in listed], [('edit', ['Builders', 'Ops'])])
        self.assertEqual(access_of(visit(str(member_app.pk)).json()), 'edit')
        opened = visit(str(member_app.pk)).json()
        self.assertTrue(opened['path'].startswith(f'/{self.company.pk}/{member_app.app_id}/~'))
        code = opened['path'].rstrip('/').rsplit('~', 1)[1]
        admitted = self.registry.visit(visit_digest(code), str(member_app.pk))
        self.assertEqual((admitted['member'], admitted['name'], admitted['owner']), (str(other.pk), 'apps-carol', False))
        # A colleague's visit carries the app's standing wake, an eligibility of the owner's
        # computer that the next visit reuses.
        from publication.models import DesktopEligibility
        wake = DesktopEligibility.objects.get(app_wake__app=member_app, revoked_at__isnull=True)
        self.assertEqual((admitted['wake'], wake.membership_id, wake.workspace_id),
                         (wake.session_digest, self.member.pk, self.workspace.pk))
        again = visit(str(member_app.pk)).json()['path'].rstrip('/').rsplit('~', 1)[1]
        self.assertEqual(self.registry.visit(visit_digest(again), str(member_app.pk))['wake'], wake.session_digest)
        # ADR 0138 amendment 2026-11-06: a running app needs no approval, opens only for its owner and is not listed.
        from .inbound_apps import bot_run, company_apps as company_list
        ready = bot_run(self.member, bot='b', name='Mine', port=8099, command=['python3', 'app.py'], cwd='')
        self.assertEqual(ready['state'], 'ready')
        self.browser.force_login(self.user)
        session = self.browser.session
        session['company_membership'] = str(self.member.pk)
        session.save()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"',
                          self.browser.get(reverse('home')).content.decode()).group(1)
        opened = self.browser.post(reverse('inbound-apps-api-action', args=['approve']),
                                   json.dumps({'id': ready['id'], 'visibility': 'private'}),
                                   content_type='application/json', HTTP_X_CSRFTOKEN=token)
        self.assertEqual(opened.status_code, 200)
        mine_only = InboundApp.objects.get(request_id=ready['id'])
        self.assertEqual(mine_only.visibility, InboundApp.Visibility.PRIVATE)
        self.assertEqual(bot_run(self.member, bot='b', name='Mine', port=8099, command=['python3', 'app.py'], cwd=''),
                         {'id': ready['id'], 'state': 'running'})
        self.browser.force_login(other_user)
        session = self.browser.session
        session['company_membership'] = str(other.pk)
        session.save()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"',
                          self.browser.get(reverse('home')).content.decode()).group(1)
        self.assertNotIn(str(mine_only.pk), [item['id'] for item in company_list(other)])
        self.assertEqual(visit(str(mine_only.pk)).status_code, 404)
        InboundApp.objects.filter(pk=mine_only.pk).update(membership=other)
        self.assertEqual(visit(str(mine_only.pk)).status_code, 200)
        InboundApp.objects.filter(pk=member_app.pk).update(membership=other)
        mine = visit(str(member_app.pk)).json()['path'].rstrip('/').rsplit('~', 1)[1]
        self.assertEqual((self.registry.visit(visit_digest(mine), str(member_app.pk))['owner'],
                          self.registry.visit(visit_digest(mine), str(member_app.pk))['wake']), (True, ''))
        # The owner (2026-11-12): the owner of a public app gets a visit, so the app lets its owner edit.
        InboundApp.objects.filter(pk=member_app.pk).update(visibility=InboundApp.Visibility.PUBLIC)
        owned = visit(str(member_app.pk)).json()['path'].rstrip('/').rsplit('~', 1)[1]
        self.assertTrue(self.registry.visit(visit_digest(owned), str(member_app.pk))['owner'])
        InboundApp.objects.filter(pk=member_app.pk).update(visibility=InboundApp.Visibility.COMPANY)
        self.assertEqual(visit(str(app.pk)).status_code, 404)
        stranger = Organization.objects.create(name='Elsewhere', slug='elsewhere')
        outside = Membership.objects.create(user=User.objects.create_user(username='apps-dave'), organization=stranger)
        self.assertEqual(company_apps(outside), [])
        # A stopped membership's visits end with it.
        stop_member_apps(other)
        self.assertIsNone(self.registry.visit(visit_digest(code), str(member_app.pk)))
        # A stopped app wakes no computer.
        InboundApp.objects.filter(pk=member_app.pk).update(membership=self.member)
        administrator_stop(self.admin, member_app.pk)
        self.assertFalse(DesktopEligibility.objects.filter(app_wake__app=member_app, revoked_at__isnull=True).exists())

    def test_approval_link_opens_the_application_panel(self):
        self.allow()
        pending = self.request()
        # Step 4b: the approval link and the old list address open the Published apps panel, even with ?client=template.
        for url in (reverse('inbound-app-approve', args=[pending.pk]), reverse('inbound-apps')):
            for query in ({}, {'client': 'template'}):
                response = self.browser.get(url, query)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response['Location'], reverse('home') + '#drawer=apps')
