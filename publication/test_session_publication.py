"""ADR 0162 amendment, 2026-10-22: login session changes and the change log.

These tests drive the real sign-in, authorization and sign-out views against the
change-driven publisher. They are application guards, not a boundary qualification.
"""
from io import StringIO
from unittest import mock

from django.conf import settings
from django.contrib.sessions.models import Session
from django.test import Client, TestCase, override_settings

from tenancy.session_store import SessionStore
from .desktop import DesktopEligibility, revoke_desktop
from .fingerprint_sweep import FingerprintSweep
from .models import AuthorityChange, NodeAuthorityPublication
from .publisher_loop import PublicationLoop
from .test_publisher_query_counts import PublisherFixture

PASSWORD = 'session-publication-Pass-2026'


@override_settings(DESKTOP_RENEWAL_ENABLED=True, BOT_CHAT_CONFIGURED=True)
class SessionPublicationTests(PublisherFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.seconds = 0
        patcher = mock.patch('time.monotonic', side_effect=lambda: self.seconds)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.sweep = self.publisher.fingerprint_sweep = FingerprintSweep(monotonic=lambda: self.seconds)
        self.loop = self.publisher._change_loop = PublicationLoop(
            self.publisher.companies, self.publisher._publish_work, source_changes=self.sweep,
            wall=lambda: self.clock[0], monotonic=lambda: self.seconds, prune=lambda *args, **kwargs: None)
        for _ in range(3):
            self.tick(1)
        self.member, _ = self.members[2]
        self.user = self.member.user
        self.user.set_password(PASSWORD)
        self.user.save()
        # The fixture enrolled this member without a page; the page signs in below.
        revoke_desktop(DesktopEligibility.objects.get(membership=self.member).session_digest)
        self.tick(1)
        self.client = Client()

    def tick(self, seconds):
        self.seconds += seconds
        self.advance(seconds)
        with self.captureOnCommitCallbacks(execute=True):
            self.publisher.step()

    def stored(self):
        from workspaces.node_authority import NodeAuthorityDocument
        return NodeAuthorityDocument.decode(bytes(NodeAuthorityPublication.objects.get().document))

    def sign_in(self):
        response = self.client.post('/accounts/login/', {'username': self.user.username, 'password': PASSWORD},
                                    secure=True)
        self.assertEqual(response.status_code, 302)

    def authorize(self):
        response = self.client.post('/desktop/authorize', '{}', content_type='application/json', secure=True)
        self.assertEqual(response.status_code, 200)
        return DesktopEligibility.objects.get(membership=self.member, revoked_at__isnull=True)

    def published(self):
        return {session.session_digest for session in self.stored().sessions}

    def changes(self, source):
        return AuthorityChange.objects.filter(source=source, tenant=self.organization.pk).count()

    def tick_without_sweep(self, seconds=1):
        # The next sweep is far away: only the change log can wake this work.
        deadline = self.sweep.deadlines[self.binding.tenant] = self.seconds + 1000
        self.tick(seconds)
        self.assertEqual(self.sweep.deadlines[self.binding.tenant], deadline)

    def settle(self):
        """Wake until a full build's evidence stands; the sign-in's own writes come first."""
        for _ in range(3):
            self.tick_without_sweep()
            if self.sweep.entries and not self.loop.pending:
                return
        self.fail('No source evidence after the sign-in.')

    def sweep_output(self):
        self.assertTrue(self.sweep.entries)
        self.sweep.deadlines[self.binding.tenant] = self.seconds + 1
        with mock.patch('sys.stdout', new_callable=StringIO) as output:
            self.tick(1)
        return output.getvalue()

    # A 15-minute idle limit needs 4 publisher wakes; the default 8 hours needed 97.
    @override_settings(SIGN_IN_IDLE_SECONDS=900)
    def test_a_new_sign_in_after_an_idle_end_is_published_at_the_next_wake(self):
        self.sign_in()
        first = self.authorize()
        self.tick_without_sweep()
        self.assertIn(first.session_digest, self.published())
        # The idle limit ends the login with no write; the publisher withdraws it.
        for _ in range(settings.SIGN_IN_IDLE_SECONDS // 300 + 1):
            self.tick(300)
        self.assertNotIn(first.session_digest, self.published())
        self.assertEqual(self.client.get('/', secure=True).status_code, 302)
        self.sign_in()
        second = self.authorize()
        self.assertNotEqual(second.session_digest, first.session_digest)
        self.tick_without_sweep()
        self.assertIn(second.session_digest, self.published())
        # The page authorizes again and reports activity; neither is a change.
        self.settle()
        self.advance(60)
        self.assertEqual(self.authorize(), second)
        self.client.post('/api/session/activity', '{}', content_type='application/json', secure=True)
        self.assertNotIn('mismatch', self.sweep_output())


    def test_a_rolled_back_session_save_records_nothing(self):
        from django.db import transaction
        self.sign_in()
        enrollment = self.authorize()
        before = self.changes('session')
        store = SessionStore(session_key=enrollment.session_key)
        with transaction.atomic():
            store['desktop_epoch'] = 9
            store.save()
            self.assertEqual(self.changes('session'), before + 1)
            transaction.set_rollback(True)
        self.assertEqual(self.changes('session'), before)
        self.assertEqual(Session.objects.get(session_key=enrollment.session_key).get_decoded()['desktop_epoch'], 1)
