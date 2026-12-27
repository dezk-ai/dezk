"""Durable issuer tests, not host qualification. Node authority is the only mode."""
import threading
from datetime import timedelta
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

from django.contrib.sessions.backends.db import SessionStore
from django.contrib.sessions.models import Session
from django.test import Client, TestCase, TransactionTestCase
from django.utils import timezone

from tenancy.models import Membership, Organization, User
from workspaces.models import Workspace
from .desktop import DesktopIssuer, enroll_desktop
from .models import AuthorityRecord, DesktopEligibility, TenantAuthority


class DesktopPublicationTests(TestCase):
    def setUp(self):
        self.organization = Organization.objects.create(name='Synthetic', slug='synthetic')
        self.user = User.objects.create_user(username='desktop-user', password='synthetic-password')
        self.member = Membership.objects.create(user=self.user, organization=self.organization)
        self.workspace = Workspace.objects.create(subject=self.member, desired_state=Workspace.State.AWAKE,
                                                   observed_state=Workspace.State.AWAKE)
        self.audit = []
        self.issuer = DesktopIssuer(issuer_incarnation=uuid4(), audit_publish=self.audit_ack)
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.enrollment = self.enroll()

    def audit_ack(self, record):
        self.audit.append(record.payload)
        return True

    def enroll(self):
        client = Client()
        client.force_login(self.user)
        session = client.session
        request = SimpleNamespace(user=self.user, session=session)
        return enroll_desktop(request, self.member, self.workspace, 'synthetic-csrf-value')

    def test_reauthorization_locks_the_eligibility_row_before_the_login_session(self):
        # The publisher's refresh holds the eligibility row while it locks the
        # session row; an authorization that wrote the session first deadlocked
        # against it on PostgreSQL. Same login, second authorization.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        client = Client()
        client.force_login(self.user)
        request = SimpleNamespace(user=self.user, session=client.session)
        enroll_desktop(request, self.member, self.workspace, 'first')
        with CaptureQueriesContext(connection) as queries:
            enroll_desktop(request, self.member, self.workspace, 'second')
        statements = [query['sql'] for query in queries.captured_queries]
        # SQLite has no FOR UPDATE; the locking select is the first read of the row.
        eligibility = next(index for index, sql in enumerate(statements)
                           if sql.upper().startswith('SELECT') and 'FROM "publication_desktopeligibility"' in sql)
        session_write = next(index for index, sql in enumerate(statements)
                             if 'django_session' in sql and sql.upper().startswith(('UPDATE', 'INSERT')))
        self.assertLess(eligibility, session_write)
        # A later request whose session is unchanged writes no session row, here or at its
        # response; the page's parallel authorizations each wrote the row twice and waited on each other.
        request = SimpleNamespace(user=self.user, session=client.session)
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(enroll_desktop(request, self.member, self.workspace, 'third').csrf, 'first')
        self.assertEqual([query['sql'] for query in queries.captured_queries
                          if query['sql'].upper().startswith(('UPDATE', 'INSERT', 'DELETE'))], [])
        self.assertFalse(request.session.modified)

    def test_a_lease_renewal_is_published_without_its_own_audit_and_pruned(self):
        # Every publisher cycle refreshed every login and gave each refresh to the audit sink
        # although only the lease's times moved: 111 events a minute and
        # 881,000 rows (approved by the owner).
        from .models import DesktopEligibilityPublication
        self.issuer.publish_pending(self.organization.pk)
        audited = len(self.audit)
        for _ in range(3):
            self.assertTrue(self.issuer.refresh(self.enrollment.pk))
            self.issuer.publish_pending(self.organization.pk)
        self.assertEqual(len(self.audit), audited)  # renewals: no new audit event
        rows = DesktopEligibilityPublication.objects.filter(eligibility=self.enrollment)
        self.assertEqual(rows.filter(renewal=True).count(), 1)  # superseded renewals are gone
        self.assertEqual(rows.filter(renewal=False).count(), 1)  # the change that the audit sink accepted stays
        # A refresh whose ceiling differs from the last published one is a
        # change and goes to the audit sink again (the last publication is made to carry
        # another ceiling; the login's own ceiling is the source's).
        last = rows.filter(published=True).order_by('-revision').first()
        last.payload = {**last.payload, 'permission_ceiling': {'changed': 1}}
        last.save(update_fields=('payload',))
        self.assertTrue(self.issuer.refresh(self.enrollment.pk))
        self.issuer.publish_pending(self.organization.pk)
        self.assertEqual(len(self.audit), audited + 1)
        self.assertEqual(rows.filter(renewal=False).count(), 2)

    def test_shortened_login_expiry_is_audited_once_then_renews_quietly(self):
        from .models import DesktopEligibilityPublication
        self.issuer.publish_pending(self.organization.pk)
        audited = len(self.audit)
        expiry = timezone.now() + timedelta(minutes=10)
        Session.objects.filter(session_key=self.enrollment.session_key).update(expire_date=expiry)
        self.assertTrue(self.issuer.refresh(self.enrollment.pk))
        self.issuer.publish_pending(self.organization.pk)
        self.assertEqual(len(self.audit), audited + 1)
        latest = DesktopEligibilityPublication.objects.filter(
            eligibility=self.enrollment).latest('revision')
        self.assertFalse(latest.renewal)
        self.assertEqual(latest.payload['absolute_login_expiry'], expiry.timestamp())
        self.assertTrue(self.issuer.refresh(self.enrollment.pk))
        self.issuer.publish_pending(self.organization.pk)
        self.assertEqual(len(self.audit), audited + 1)
        # Reusing the audit does not extend the login beyond its new deadline.
        self.assertFalse(self.issuer.refresh(self.enrollment.pk, now=expiry + timedelta(seconds=1)))

    def test_a_later_session_limit_renews_quietly_but_a_shortened_one_is_audited(self):
        from .models import DesktopEligibilityPublication
        self.issuer.publish_pending(self.organization.pk)
        audited = len(self.audit)
        later = self.enrollment.session_limit + timedelta(minutes=20)
        DesktopEligibility.objects.filter(pk=self.enrollment.pk).update(session_limit=later)
        self.assertTrue(self.issuer.refresh(self.enrollment.pk))
        self.issuer.publish_pending(self.organization.pk)
        self.assertTrue(DesktopEligibilityPublication.objects.filter(eligibility=self.enrollment).latest('revision').renewal)
        self.assertEqual(len(self.audit), audited)

    def test_shortened_session_limit_is_an_audited_change(self):
        self.issuer.publish_pending(self.organization.pk)
        audited = len(self.audit)
        # Beyond the renewal threshold, so the refresh publishes it unchanged.
        deadline = timezone.now() + timedelta(minutes=15)
        DesktopEligibility.objects.filter(pk=self.enrollment.pk).update(session_limit=deadline)
        self.assertTrue(self.issuer.refresh(self.enrollment.pk))
        self.issuer.publish_pending(self.organization.pk)
        self.assertEqual(len(self.audit), audited + 1)
        self.assertEqual(self.audit[-1]['session_limit'], deadline.timestamp())

    def test_refresh_judges_a_pending_restriction_by_the_node_document(self):
        """A judgement by consumer
        proofs held every login refresh, so every session went stale in thirty
        seconds and the node document emptied. One node document carries the
        mark and the logins together; only the tenant's own barrier holds a refresh."""
        from .desktop import restriction_hwm
        other = self.enroll()
        Session.objects.filter(session_key=other.session_key).delete()
        self.assertFalse(self.issuer.refresh(other.pk))  # a source restriction: tombstone and barrier
        self.assertGreater(restriction_hwm(self.organization.pk), 0)
        TenantAuthority.objects.filter(pk=self.organization.pk).update(pending_barrier_revision=None)
        self.enrollment.refresh_from_db()
        before = self.enrollment.valid_until
        node_issuer = self.issuer
        later = timezone.now() + timedelta(seconds=5)
        self.assertTrue(node_issuer.refresh(self.enrollment.pk, now=later))
        self.enrollment.refresh_from_db()
        self.assertGreater(self.enrollment.valid_until, before)
        # A barrier nobody acknowledges in node mode: it stands until the
        # published node document carries the mark, then the refresh runs.
        from uuid import uuid4 as fresh
        from workspaces.node_authority import NodeAuthorityBinding, NodeAuthorityDocument
        from .models import NodeAuthorityPublication
        barrier = restriction_hwm(self.organization.pk)
        TenantAuthority.objects.filter(pk=self.organization.pk).update(pending_barrier_revision=barrier)
        self.assertFalse(node_issuer.refresh(self.enrollment.pk, now=later + timedelta(seconds=1)))
        binding = NodeAuthorityBinding(str(fresh()), str(self.organization.pk), str(fresh()))
        now_ms = int(later.timestamp() * 1000)
        def publish(mark):
            document = NodeAuthorityDocument(binding, 1, mark, now_ms, now_ms + 30_000, (), ())
            NodeAuthorityPublication.objects.update_or_create(
                organization=self.organization, node=binding.node,
                defaults={'document': document.encode(), 'audit_event': fresh()})
        publish(barrier - 1)
        self.assertFalse(node_issuer.refresh(self.enrollment.pk, now=later + timedelta(seconds=2)))
        publish(barrier)
        self.assertTrue(node_issuer.refresh(self.enrollment.pk, now=later + timedelta(seconds=3)))
        # Satisfied, the barrier is cleared: later refreshes no longer decode
        # the whole node document, and a new restriction sets it again.
        self.assertIsNone(TenantAuthority.objects.get(pk=self.organization.pk).pending_barrier_revision)
        from unittest import mock
        with mock.patch.object(NodeAuthorityDocument, 'decode', side_effect=AssertionError('decoded')):
            self.assertTrue(node_issuer.refresh(self.enrollment.pk, now=later + timedelta(seconds=4)))
        TenantAuthority.objects.filter(pk=self.organization.pk).update(pending_barrier_revision=barrier + 1)
        self.assertFalse(node_issuer.refresh(self.enrollment.pk, now=later + timedelta(seconds=5)))

    def test_source_restrictions_create_durable_tombstone_and_barrier(self):
        # ADR 0109: 'lock' stays last; the company stays locked after it.
        for change in ('user', 'membership', 'workspace', 'policy', 'session', 'company', 'epoch', 'lock'):
            self.user.refresh_from_db()
            self.member.refresh_from_db()
            self.workspace.refresh_from_db()
            enrollment = self.enroll()
            if change == 'user':
                User.objects.filter(pk=self.user.pk).update(is_active=False)
            elif change == 'membership':
                Membership.objects.filter(pk=self.member.pk).update(status=Membership.Status.SUSPENDED)
            elif change == 'workspace':
                Workspace.objects.filter(pk=self.workspace.pk).update(desired_state=Workspace.State.SUSPENDED)
            elif change == 'policy':
                Workspace.objects.filter(pk=self.workspace.pk).update(authority_revision=1)
            elif change == 'session':
                Session.objects.filter(session_key=enrollment.session_key).delete()
            elif change == 'lock':
                Organization.objects.filter(pk=self.member.organization_id).update(locked_at=timezone.now())
            else:
                session = SessionStore(session_key=enrollment.session_key)
                session['company_membership' if change == 'company' else 'desktop_epoch'] = str(uuid4()) if change == 'company' else 2
                session.save()
            with self.subTest(change=change):
                self.assertFalse(self.issuer.refresh(enrollment.pk))
                enrollment.refresh_from_db()
                self.assertIsNotNone(enrollment.revoked_at)
                self.assertIsNotNone(TenantAuthority.objects.get(pk=self.organization.pk).pending_barrier_revision)
            User.objects.filter(pk=self.user.pk).update(is_active=True)
            Membership.objects.filter(pk=self.member.pk).update(status=Membership.Status.ACTIVE)
            Workspace.objects.filter(pk=self.workspace.pk).update(desired_state=Workspace.State.AWAKE, authority_revision=0)

    def test_idle_or_over_age_login_stops_renewing_edge_authority(self):
        # ADR 0098: the publisher reads the login's own idle and age stamps.
        from django.conf import settings
        from django.contrib.sessions.models import Session
        self.issuer.publish_pending(self.organization.pk)
        now = timezone.now()
        self.assertTrue(self.issuer.refresh(self.enrollment.pk, now=now))
        session = Session.objects.get(session_key=self.enrollment.session_key)
        data = session.get_decoded()
        data['auth_seen'] = now.timestamp() - settings.SIGN_IN_IDLE_SECONDS - 1
        Session.objects.filter(pk=session.pk).update(
            session_data=Session.objects.encode(data))
        self.assertFalse(self.issuer.refresh(self.enrollment.pk, now=now + timedelta(seconds=1)))
        self.enrollment.refresh_from_db()
        self.assertIsNotNone(self.enrollment.revoked_at)

    def test_natural_login_limit_retires_one_session_without_stopping_another(self):
        other_user = User.objects.create_user(username='other-desktop-user', password='synthetic-password')
        other_member = Membership.objects.create(user=other_user, organization=self.organization)
        other_workspace = Workspace.objects.create(subject=other_member, desired_state=Workspace.State.AWAKE,
                                                   observed_state=Workspace.State.AWAKE)
        client = Client()
        client.force_login(other_user)
        other = enroll_desktop(SimpleNamespace(user=other_user, session=client.session),
                               other_member, other_workspace, 'other-csrf')
        expiry = self.enrollment.session_limit
        # The absolute limit ends a login; a lapsed edge window alone does not.
        DesktopEligibility.objects.filter(pk=self.enrollment.pk).update(absolute_login_expiry=expiry)
        DesktopEligibility.objects.filter(pk=other.pk).update(session_limit=expiry + timedelta(hours=1))
        self.issuer.publish_pending(self.organization.pk)

        self.assertFalse(self.issuer.refresh(self.enrollment.pk, now=expiry + timedelta(seconds=1)))
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.revocation_reason, 'session-expired')
        self.assertFalse(AuthorityRecord.objects.filter(
            organization=self.organization, kind=AuthorityRecord.Kind.RESTRICTION).exists())
        self.assertIsNone(TenantAuthority.objects.get(pk=self.organization.pk).pending_barrier_revision)
        self.assertTrue(self.issuer.refresh(other.pk, now=expiry + timedelta(seconds=1)))

    def test_a_live_login_window_moves_forward_but_an_idle_login_still_ends(self):
        """A fixed 30-minute window signed a member out mid-use every half hour
        while the login itself was valid (2026-09-29)."""
        start = self.enrollment.session_limit - timedelta(minutes=30)
        now = start + timedelta(minutes=25)
        DesktopEligibility.objects.filter(pk=self.enrollment.pk).update(
            absolute_login_expiry=start + timedelta(hours=11))
        self._keep_login_active(now)
        self.assertTrue(self.issuer.refresh(self.enrollment.pk, now=now))
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.session_limit, now + timedelta(minutes=30))
        self.assertIsNone(self.enrollment.revoked_at)
        self.issuer.publish_pending(self.organization.pk)
        later = now + timedelta(minutes=29)
        self._keep_login_active(later)
        self.assertTrue(self.issuer.refresh(self.enrollment.pk, now=later))
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.session_limit, later + timedelta(minutes=30))
        # A move after the first publication is a renewal the audit does not record.
        from .models import DesktopEligibilityPublication
        self.assertTrue(DesktopEligibilityPublication.objects.filter(
            eligibility=self.enrollment).latest('revision').renewal)
        # Early in a window nothing moves, so renewals stay quiet.
        self.assertTrue(self.issuer.refresh(self.enrollment.pk, now=later + timedelta(minutes=1)))
        self.enrollment.refresh_from_db()
        self.assertEqual(self.enrollment.session_limit, later + timedelta(minutes=30))
        # A publisher that was down past the window (a server restart or recovery)
        # opens a new window for a login that is still valid; it does not retire
        # it and sign the desktop app out.
        down = later + timedelta(minutes=45)
        self._keep_login_active(down)
        self.assertTrue(self.issuer.refresh(self.enrollment.pk, now=down))
        self.enrollment.refresh_from_db()
        self.assertIsNone(self.enrollment.revoked_at)
        self.assertEqual(self.enrollment.session_limit, down + timedelta(minutes=30))
        self.assertTrue(DesktopEligibilityPublication.objects.filter(
            eligibility=self.enrollment).latest('revision').renewal)
        later = down
        # A company that turned both limits off: near its advertised end, the login's
        # expiry rolls forward to the session's own rolling expiry instead of ending.
        unlimited = self.enroll()
        session = Session.objects.get(session_key=unlimited.session_key)
        data = session.get_decoded()
        data['auth_limits'] = [data.get('company_membership'), None, None]
        data['auth_seen'] = data['auth_at'] = later.timestamp()
        Session.objects.filter(pk=session.pk).update(session_data=Session.objects.encode(data),
                                                     expire_date=later + timedelta(days=30))
        DesktopEligibility.objects.filter(pk=unlimited.pk).update(absolute_login_expiry=later + timedelta(minutes=20))
        self.assertTrue(self.issuer.refresh(unlimited.pk, now=later))
        unlimited.refresh_from_db()
        self.assertEqual(unlimited.absolute_login_expiry, later + timedelta(days=30))
        # An idle login stops renewing and its window ends as before.
        from django.conf import settings
        idle = later + timedelta(seconds=settings.SIGN_IN_IDLE_SECONDS + 1)
        self.assertFalse(self.issuer.refresh(self.enrollment.pk, now=idle))

    def _keep_login_active(self, now):
        session = Session.objects.get(session_key=self.enrollment.session_key)
        data = session.get_decoded()
        data['auth_seen'] = now.timestamp()
        data['auth_at'] = max(data.get('auth_at', 0), now.timestamp() - 3600)
        Session.objects.filter(pk=session.pk).update(session_data=Session.objects.encode(data),
                                                     expire_date=now + timedelta(hours=12))

    def test_limit_shortened_before_advertised_deadline_keeps_restriction_barrier(self):
        now = timezone.now()
        self.issuer.publish_pending(self.organization.pk)
        DesktopEligibility.objects.filter(pk=self.enrollment.pk).update(
            absolute_login_expiry=now + timedelta(seconds=5), valid_until=now + timedelta(seconds=5))

        self.assertFalse(self.issuer.refresh(self.enrollment.pk, now=now + timedelta(seconds=6)))
        self.assertIsNotNone(TenantAuthority.objects.get(pk=self.organization.pk).pending_barrier_revision)

    def test_the_regulated_profile_denies_the_desktop(self):
        """ADR 0157 slice 2: a company regulated profile denies desktop windows as lockdown does."""
        from tenancy.models import RegulatedProfileRevision
        from tenancy.policy import WorkspaceOperation
        from tenancy.company_control_guards import denies
        def allowed():
            self.organization.refresh_from_db()
            return not denies(self.organization, WorkspaceOperation.BROWSER_WINDOW, desktop=True)
        self.assertTrue(allowed())
        RegulatedProfileRevision.objects.create(organization=self.organization, revision=100, state='on',
                                                reason='Examiner', created_by=self.enrollment.membership, browser=True)
        self.assertFalse(allowed())
        # The desktop option admits it again (ADR 0157 options amendment); the browser option does not.
        RegulatedProfileRevision.objects.create(organization=self.organization, revision=101, state='on',
                                                reason='Examiner', created_by=self.enrollment.membership, desktop=True)
        self.assertTrue(allowed())

    def test_expiry_and_password_change_cannot_refresh_original_login(self):
        from django.conf import settings
        idle = timezone.now() + timedelta(seconds=settings.SIGN_IN_IDLE_SECONDS + 1)
        self.assertFalse(self.issuer.refresh(self.enrollment.pk, now=idle))
        enrollment = self.enroll()
        self.user.set_password('changed-synthetic-password')
        self.user.save(update_fields=('password',))
        self.assertFalse(self.issuer.refresh(enrollment.pk))
        self.assertEqual(DesktopEligibility.objects.filter(revoked_at__isnull=False).count(), 2)


class DesktopEnrollmentRaceTests(TransactionTestCase):
    def test_two_first_enrollments_of_one_login_do_not_error(self):
        """The page authorizes chat and desktop together on load: with twenty
        owners signing in at once, the second insert of a login's eligibility
        row lost on PostgreSQL with a 500. The loser reauthorizes the winner's row.

        The loser has written the login's session row by then. A locking read of
        the winner's row waited for a publisher refresh that held that row and waited for
        the session row: a deadlock, a 500 for one of the page's authorizations. A refresh
        runs here between the two, as it did on the Community VM."""
        from unittest.mock import patch
        from django.db import connection
        from . import desktop
        organization = Organization.objects.create(name='Synthetic', slug='synthetic')
        user = User.objects.create_user(username='desktop-user', password='synthetic-password')
        member = Membership.objects.create(user=user, organization=organization)
        workspace = Workspace.objects.create(subject=member, desired_state=Workspace.State.AWAKE,
                                             observed_state=Workspace.State.AWAKE)
        client = Client()
        client.force_login(user)
        request = SimpleNamespace(user=user, session=client.session)
        winner = enroll_desktop(request, member, workspace, 'winner')
        held, saved, failures = threading.Event(), threading.Event(), []
        real_load, real_save = desktop._load, request.session.save

        def holding(digest):
            row = real_load(digest)
            held.set()
            saved.wait(10)
            return row

        def refresh():
            try:
                DesktopIssuer(issuer_incarnation=uuid4()).refresh(winner.pk)
            except Exception as exc:
                failures.append(exc)
            finally:
                connection.close()

        def saving(*args, **kwargs):
            real_save(*args, **kwargs)
            saved.set()
        publisher = threading.Thread(target=refresh)
        with patch.object(desktop, '_load', holding):
            publisher.start()
            self.assertTrue(held.wait(10))
        real = DesktopEligibility.objects.select_for_update
        reads = []
        class NothingYet:
            # The loser's locking read ran before the winner's insert landed.
            def filter(self, **fields): return self
            def first(self): return None
        def racing_select_for_update(*args, **kwargs):
            if not reads:
                reads.append(1)
                return NothingYet()
            return real(*args, **kwargs)
        try:
            with patch.object(DesktopEligibility.objects, 'select_for_update', side_effect=racing_select_for_update), \
                    patch.object(request.session, 'save', side_effect=saving):
                loser = enroll_desktop(request, member, workspace, 'loser')
        finally:
            saved.set()
            publisher.join(20)
        self.assertEqual(failures, [])
        self.assertEqual(loser.pk, winner.pk)
        # The winner's token stands; replacing it refused the winner's caller.
        self.assertEqual(loser.csrf, 'winner')
        self.assertEqual(DesktopEligibility.objects.get(pk=winner.pk).csrf, 'winner')
        self.assertEqual(DesktopEligibility.objects.filter(session_key=client.session.session_key).count(), 1)

        # A security scan of a staging install changed one company from four threads at one time. The changes and
        # the publisher deadlocked on PostgreSQL. A company change holds the company row and the administrator's
        # row. The commit of a refresh checks the company key of its publication row. A check that waits for the
        # row lock makes the cycle, so the commit of a refresh and of a new computer must not wait for these locks.
        from django.db import transaction
        administrator = Membership.objects.create(
            user=User.objects.create_user(username='administrator'), organization=organization)

        def commits(write):
            """The failures of ``write`` in a second connection that cannot wait for a row lock."""
            def run():
                try:
                    with transaction.atomic():
                        with connection.cursor() as cursor:
                            cursor.execute("SET LOCAL lock_timeout = '500ms'")
                        write()
                except Exception as exc:
                    failures.append(exc)
                finally:
                    connection.close()
            thread = threading.Thread(target=run)
            thread.start()
            thread.join(20)
            return failures

        def refresh_and_computer():
            self.assertTrue(DesktopIssuer(issuer_incarnation=uuid4()).refresh(winner.pk))
            Workspace.objects.create(subject=administrator)
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=organization.pk)
            Membership.objects.select_for_update().get(pk=administrator.pk)
            self.assertEqual(commits(refresh_and_computer), [])
        # The other direction: a refresh holds the user and member rows of a login, and the commit of a company
        # change checks the keys of that member and that user.
        from tenancy.models import MembershipRole
        from .renewals import locked_eligibilities
        roles = iter((Membership.Role.AUDITOR, Membership.Role.NETWORK_ADMIN))

        def change():
            role = next(roles)
            MembershipRole.objects.create(membership=member, role=role)
            Membership.objects.create(user=user, organization=Organization.objects.create(name=role, slug=role))
        for lock in (lambda: desktop._load(winner.pk), lambda: locked_eligibilities([organization.pk])):
            with transaction.atomic():
                lock()
                self.assertEqual(commits(change), [])
