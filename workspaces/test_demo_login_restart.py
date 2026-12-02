"""Durable web login continuity; these are application guards, not VM evidence."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import json
import os
from functools import partial
from unittest.mock import patch
import stat
import sys
from uuid import uuid4

from django.contrib.sessions.models import Session
from django.test import Client, TestCase
from django.utils import timezone

from publication.desktop import DesktopIssuer, enroll_desktop, revoke_desktop
from tenancy.models import Membership, Organization, User
from workspaces.models import Workspace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from demo_runtime import StatePins, demo_password, provision_fixture_principals, retire_fixture_logins


class DemoLoginRestartTests(TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.organization = Organization.objects.create(name='Demo', slug='demo')
        from host_support import private_file
        writer = patch('demo_runtime.private_file', partial(private_file, uid=os.getuid()))
        writer.start()
        self.addCleanup(writer.stop)
        self.pinned = StatePins(self.root, True)
        self.password = demo_password(self.pinned, interactive=True)
        self.provision(self.password)
        self.user = User.objects.get(username='synthetic')
        self.member = Membership.objects.get(user=self.user)
        self.workspace = Workspace.objects.get(subject=self.member)

    def provision(self, password):
        return provision_fixture_principals(organizations=[self.organization], owner_count=1,
            password=password, user_model=User, membership_model=Membership, workspace_model=Workspace)

    def enroll(self):
        client = Client()
        self.assertTrue(client.login(username='synthetic', password=self.password))
        enrollment = enroll_desktop(SimpleNamespace(user=self.user, session=client.session),
                                    self.member, self.workspace, 'fixture-csrf')
        return client, enrollment

    def restart(self):
        pinned = StatePins(self.root, True)
        self.provision(demo_password(pinned, interactive=True))
        retire_fixture_logins(pinned)
        # A person can delete the fixture member of a durable root; the start goes on without it.
        from demo_runtime import fixture_login_usable
        from types import SimpleNamespace as Row
        self.assertEqual([fixture_login_usable(Row(status=status), Row(desired_state=state))
                          for status, state in (('active', 'awake'), ('deleted', 'awake'), ('active', 'deleted'))],
                         [True, False, False])


    def test_restart_never_revives_logout_expiry_membership_or_permission_changes(self):
        for reason in ('logout', 'expiry', 'limit', 'membership', 'permissions'):
            with self.subTest(reason=reason):
                _, entry = self.enroll()
                if reason == 'logout':
                    revoke_desktop(entry.pk)
                elif reason == 'expiry':
                    Session.objects.filter(session_key=entry.session_key).update(expire_date=timezone.now())
                elif reason == 'limit':
                    # The absolute limit; a passed edge window alone is renewed after a restart.
                    type(entry).objects.filter(pk=entry.pk).update(
                        absolute_login_expiry=timezone.now()-timedelta(seconds=1))
                elif reason == 'membership':
                    Membership.objects.filter(pk=self.member.pk).update(status=Membership.Status.SUSPENDED)
                else:
                    Workspace.objects.filter(pk=self.workspace.pk).update(authority_revision=99)
                self.restart()
                issuer = DesktopIssuer(issuer_incarnation=uuid4())
                self.assertFalse(issuer.refresh(entry.pk))
                entry.refresh_from_db()
                self.assertIsNotNone(entry.revoked_at)
                Membership.objects.filter(pk=self.member.pk).update(status=Membership.Status.ACTIVE)
                Workspace.objects.filter(pk=self.workspace.pk).update(authority_revision=self.workspace.authority_revision)

    def test_password_rotation_still_invalidates_old_browser_login(self):
        browser, _ = self.enroll()
        replacement = demo_password(StatePins(self.root, True), interactive=True,
                                    configured='explicit-replacement-password')
        self.provision(replacement)
        self.assertFalse(browser.get('/', secure=True).wsgi_request.user.is_authenticated)

    def test_disposable_qualification_credentials_are_not_reused(self):
        first = demo_password(self.pinned, interactive=False, configured=self.password)
        second = demo_password(self.pinned, interactive=False, configured=self.password)
        self.assertNotEqual(first, second)
        self.assertNotEqual(first, self.password)
