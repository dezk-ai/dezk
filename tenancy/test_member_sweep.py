"""ADR 0150 slice 3: the directory's wait, the hourly sweep, and the setting."""
from unittest import skipUnless
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.utils import timezone

from workspaces.models import Workspace

from .member_deletion import command_for, scheduled_sweep, start_hourly_sweep, sweep
from .models import Membership, Organization, User
from testing.edition_test_support import open_edition


class _MemberSweepFixture:
    """A company, its security administrator and suspended members. An extension's suite adds its own directory."""

    def setUp(self):
        self.company = Organization.objects.create(name='Sweep Co', slug='sweep-co')
        self.admin = Membership.objects.create(user=User.objects.create_user(username='sweep-admin'),
                                               organization=self.company, role=Membership.Role.SECURITY_ADMIN)
        self.now = timezone.now()
        self.records = []
        patcher = patch('tenancy.member_deletion.audit_sink.reserve_then_record', side_effect=self.records.append)
        patcher.start()
        self.addCleanup(patcher.stop)

    def suspended(self, name, **fields):
        return Membership.objects.create(user=User.objects.create_user(username=name), organization=self.company,
                                         status=Membership.Status.SUSPENDED, **fields)


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class MemberSweepTests(_MemberSweepFixture, TestCase):
    # docs/editions.md: the counts of the site logins feature group come from an extension, and an extension ends a
    # grant of its own provider at that provider too (``grant.retiring``, S2.5); the open edition has neither. Its
    # grant is a remote MCP connection. An extension's suite gives its own values.
    EXTENSION_SWEEP_COUNTS = set()
    # The settings without which the hourly pass refuses. The open edition gives each outcome to its in-process
    # NullAudit, which keeps nothing, with or without an audit socket (audit_sink.enabled, docs/editions.md decision 5), so
    # only a missing desktop authority refuses. An extension's suite adds its own.
    MISSING_SETTINGS = ({'DESKTOP_AUTHORITY_SOCKET': ''},)
    GRANT_PROVIDER = 'research'
    GRANT_REVOCATION = ''
    # The client of an extension that asks the provider to revoke a grant; the open edition has none.
    REVOCATION_CLIENT = None
    REVOKED_ANSWER = None

    def revoking(self, **answer):
        from contextlib import nullcontext
        return patch(self.REVOCATION_CLIENT, **answer) if self.REVOCATION_CLIENT else nullcontext()

    def saved_login_checks(self, gone):
        """Saved site logins go only after the company's switch. They come from an extension, so the open
        edition stores none and reports nothing. An extension's suite checks the wait."""
        from .member_deletion import erase_deleted_member_records
        self.assertEqual(erase_deleted_member_records(), {})

    def test_pending_computers_are_retried_by_the_hourly_sweep(self):
        # The member is deleted, and its computer waits for the host. The deletions that an extension's
        # directory makes are tested in the suite of the extension.
        member = self.suspended('pending')
        Membership.objects.filter(pk=member.pk).update(status=Membership.Status.DELETED, deleted_at=self.now)
        workspace = Workspace.objects.create(subject=member)
        calls = []

        def host(socket, operation, wait):
            calls.append((socket, operation))
            return {'status': replies.pop(0), 'command': operation['command']['command']}
        replies = ['busy', 'completed']
        # The hourly pass fails closed without its settings.
        with patch('tenancy.member_deletion.rpc', side_effect=host):
            for missing in self.MISSING_SETTINGS:
                with self.subTest(missing=missing), override_settings(
                        **{'SECURITY_AUDIT_SOCKET': '/run/audit.sock', 'DESKTOP_AUTHORITY_SOCKET': '/run/authority.sock',
                           **missing}):
                    self.assertIsNone(scheduled_sweep())
            self.assertEqual((calls, Membership.objects.get(pk=member.pk).status), ([], 'deleted'))
            with override_settings(SECURITY_AUDIT_SOCKET='/run/audit.sock', DESKTOP_AUTHORITY_SOCKET='/run/authority.sock'):
                result = scheduled_sweep()
                self.assertEqual({key: result.pop(key) for key in (
                    'deleted', 'held', 'freed', 'pending', 'grants_revoked', 'grants_pending')},
                                 {'deleted': 0, 'held': 0, 'freed': 0, 'pending': 1, 'grants_revoked': 0,
                                  'grants_pending': 0})
                self.assertEqual(set(result.values()), self.EXTENSION_SWEEP_COUNTS)
            self.assertEqual(sweep(socket='/run/authority.sock')['freed'], 1)
            self.assertEqual(sweep(socket='/run/authority.sock'), {'deleted': 0, 'held': 0, 'freed': 0, 'pending': 0})
        intervals = []

        def stop(seconds):
            intervals.append(seconds)
            if len(intervals) == 5:
                raise SystemExit
        # The first pass waits for the host, and a pending computer or grant is asked again soon.
        # A database error in either call is logged and retried instead of stopping the thread.
        with override_settings(SECURITY_AUDIT_SOCKET='/run/audit.sock', SHARE_STORE_ROOT='/var/empty/share-store'), \
                patch('tenancy.member_deletion.scheduled_sweep',
                      side_effect=[{'pending': 1}, OperationalError('db'), {'pending': 0, 'grants_pending': 1},
                                   {'pending': 0}]) as hourly, \
                patch('tenancy.published_pages.reconcile_store',
                      side_effect=[OperationalError('db'), {'deleted': 0, 'missing': [], 'stopped': 0},
                                   {'deleted': 0, 'missing': [], 'stopped': 0}]) as reconcile, \
                self.assertLogs('tenancy.member_deletion', level='WARNING') as logs:
            start_hourly_sweep(sleep=stop).join(timeout=5)
        self.assertEqual((hourly.call_count, reconcile.call_count, intervals), (4, 3, [300, 300, 3600, 300, 3600]))
        self.assertIn('WARNING:tenancy.member_deletion:Share store reconcile failed: OperationalError', logs.output)
        self.assertIn('WARNING:tenancy.member_deletion:Member sweep pass failed: OperationalError', logs.output)
        workspace.refresh_from_db()
        self.assertEqual(workspace.observed_state, Workspace.State.DELETED)
        self.assertEqual([socket for socket, _ in calls], ['/run/authority.sock'] * 2)
        self.assertEqual(calls[0][1]['actor'], {'kind': 'system', 'id': 'directory'})
        self.assertEqual(calls[0][1]['command'], {'command': command_for(member), 'confirmation': 'DELETE'})

    def test_people_and_the_directory_share_the_deletion_rules(self):
        from .member_deletion import mark_deleted, revoke_deleted_grants
        # Only a deleted member's grants end, and one that custody refuses is asked again.
        from uuid import uuid4
        from workspaces.firecracker import ProviderDenied
        from .models import ConnectorGrant
        gone = self.suspended('gone')
        Membership.objects.filter(pk=gone.pk).update(status=Membership.Status.DELETED)
        def grant(subject, provider):
            return ConnectorGrant.objects.create(organization=self.company, subject=subject, provider=provider,
                                                 handle=uuid4(), grant_version=1)
        connection, token, kept = (grant(gone, self.GRANT_PROVIDER), grant(gone, 'files'),
                                   grant(self.admin, self.GRANT_PROVIDER))
        with patch('tenancy.views.custody', side_effect=ProviderDenied('down')), \
                self.revoking(side_effect=ProviderDenied('down')):
            self.assertEqual(revoke_deleted_grants(), {'grants_revoked': 0, 'grants_pending': 2})
        connection.refresh_from_db()
        self.assertEqual(connection.status, ConnectorGrant.Status.ACTIVE)
        with patch('tenancy.views.custody'), self.revoking(return_value=self.REVOKED_ANSWER):
            self.assertEqual(revoke_deleted_grants(), {'grants_revoked': 2, 'grants_pending': 0})
        for row, status in ((connection, 'revoked'), (token, 'revoked'), (kept, 'active')):
            row.refresh_from_db()
            self.assertEqual(row.status, status)
        self.assertEqual(ConnectorGrant.objects.get(pk=connection.pk).provider_revocation, self.GRANT_REVOCATION)
        self.saved_login_checks(gone)
        active = Membership.objects.create(user=User.objects.create_user(username='active'), organization=self.company)
        with self.assertRaisesMessage(ValidationError, 'Suspend the member'):
            mark_deleted(active, actor=self.admin)
