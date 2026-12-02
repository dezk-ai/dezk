"""ADR 0109: company lock and review."""
from datetime import timedelta

from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from workspaces.models import Workspace

from .company_lock import lock, unlock
from .enrollment import EnrollmentDenied, accept_password_invitation, issue_invitation
from .models import SIGN_IN_PASSWORD_TOTP, Membership, Organization, User
from .operator_actions import ConsoleDenied
from .sign_in import PasswordSignInForm, available_memberships, method_reaches
from unittest import skipUnless
from testing.edition_test_support import open_edition, operator_history

PASSWORD = 'a long enough company password'


@skipUnless(open_edition(), 'the suite of an extension runs these tests with its own checks')
class LockTests(TestCase):
    # The open edition knows no method that a company's own sign-in gives, so such a method reaches no company.
    company_method, company_method_reaches = 'unknown', []

    def admin_route_checks(self, settings, installed, operator_process):
        """docs/editions.md (amendment of 2026-11-24): the open edition has no Django admin, no loopback guard and no /admin/
        route, and no settings plugin changes the operator process. An extension's suite gives its own checks."""
        from django.urls import Resolver404, resolve
        self.assertEqual({'OperatorAdminConfig', 'LoopbackOnlyMiddleware'} & installed, set())
        self.assertEqual(('tenancy.sign_in.SessionLimitMiddleware' in operator_process['MIDDLEWARE'],
                          'PASSWORD_RECOVERY_TRUSTED_EDGE' in operator_process), (True, False))
        # Note: no plugin adds a setting, so the operator process keeps only the settings that it has.
        self.assertEqual(set(operator_process), self.given_settings)
        self.assertRaises(Resolver404, resolve, '/admin/', operator_process['ROOT_URLCONF'])

    def history_checks(self):
        """The open edition keeps no operator history row. An extension's suite checks its history writer here."""

    def setUp(self):
        User.objects.create_user(username='operator', is_staff=True)
        self.company = Organization.objects.create(name='Bank', slug='bank')
        self.other = Organization.objects.create(name='Other', slug='other')
        self.user = User.objects.create_user(username='member', password=PASSWORD)
        self.member = Membership.objects.create(organization=self.company, user=self.user)

    def sign_in(self):
        request = RequestFactory().post('/accounts/login/', REMOTE_ADDR='198.51.100.7')
        return PasswordSignInForm(request=request, data={'username': 'member', 'password': PASSWORD}).is_valid()

    def test_lock_and_unlock_are_recorded_with_reasons(self):
        # docs/editions.md (amendment of 2026-11-24): a Community operator has no operator site (no Django admin, no
        # loopback guard, no /admin/ route); the command locks and unlocks as the console does, under the
        # operator's staff account and reason.
        from io import StringIO
        from django.conf import settings
        from django.core.management import CommandError, call_command
        history = self.enterContext(operator_history())
        installed = {name.rsplit('.', 1)[-1] for name in (*settings.INSTALLED_APPS, *settings.MIDDLEWARE)}
        from workspaces.plugins import plugins
        operator_process = {'OPERATOR_SITE': True, 'PILOT_BOOTSTRAP_ONLY': False, 'ROOT_URLCONF': 'control_plane.no_urls',
                            'INSTALLED_APPS': [], 'MIDDLEWARE': ['django.middleware.common.CommonMiddleware',
                                                                 'tenancy.sign_in.SessionLimitMiddleware'],
                            'FEATURES': frozenset()}
        self.given_settings = set(operator_process)
        for configure in plugins('settings'):
            configure(operator_process, {})
        self.admin_route_checks(settings, installed, operator_process)
        output = StringIO()
        command = lambda action, reason, operator='operator': call_command(  # noqa: E731
            'company_lock', 'bank', action, operator=operator, reason=reason, stdout=output)
        with self.assertRaisesMessage(CommandError, 'active staff account'):
            command('lock', 'abuse report', operator='member')
        command('lock', 'abuse report')
        command('lock', 'again')
        self.company.refresh_from_db()
        self.assertEqual((self.company.locked_by, self.company.lock_reason), ('operator', 'abuse report'))
        command('unlock', 'resolved')
        self.assertEqual(output.getvalue().splitlines(), ['bank: locked', 'bank is already locked.', 'bank: unlocked'])
        self.company.refresh_from_db()
        self.assertIsNone(self.company.locked_at)
        # Note: each action gives its history writer the action and the reason.
        actions = [(row['action'], row['reason']) for row in history if row['organization'] == self.company]
        self.assertEqual(actions, [('organization.lock', 'abuse report'), ('organization.unlock', 'resolved')])
        self.history_checks()
        # docs/editions.md (amendment of 2026-11-24): company delete and its content erase are commercial; their checks are in
        # test_operator_console of the extension package.
        from unittest.mock import patch
        from . import audit_sink
        # An operator retires one stopped computer: a member's current computer gets a new disk, any other
        # is deleted; the host must answer ready, and the audit reservation comes before the host effect.
        from . import computer_retirement
        current = Workspace.objects.create(subject=self.member)
        owner = computer_retirement.checked_owner(self.company.pk, self.member.pk, current.pk)
        self.assertEqual(computer_retirement.mode_for(owner), 'reset')
        self.assertEqual(computer_retirement.mode_for({**owner, 'workspace': str(Workspace().pk)}), 'delete')
        retirement = dict(owner=owner, operator='operator', reason='old image')
        with override_settings(DESKTOP_AUTHORITY_SOCKET=''), self.assertRaisesMessage(ConsoleDenied, 'no host'):
            computer_retirement.retire(**retirement)
        answers = []

        def host(socket, request, **options):
            answers.append(request['action'])
            status = 'busy' if len(answers) == 1 else 'ready' if request['action'].endswith('inspect') else 'completed'
            return {'status': status, 'command': request['command']['command']}
        with override_settings(DESKTOP_AUTHORITY_SOCKET='/run/authority.sock'), \
                patch.object(computer_retirement, 'rpc', side_effect=host), \
                patch.object(audit_sink, 'enabled', return_value=True), \
                patch.object(audit_sink, 'emit') as emitted:
            with self.assertRaisesMessage(ConsoleDenied, 'The host answered busy'):
                computer_retirement.retire(**retirement)
            self.assertEqual(computer_retirement.retire(**retirement), 'completed')
        self.assertEqual(answers, ['computer_retire_inspect'] * 2 + ['computer_retire'])
        # Note: the tree makes the record of the outcome fields (audit_sink.composed); an open tree sends them.
        self.assertEqual([call.args[0]['outcome'] for call in emitted.call_args_list
                          if 'computer.retire' in (call.args[0].get('action'), call.args[0].get('kind'))],
                         ['reserved', 'succeeded'])
        self.assertEqual([row['detail']['mode'] for row in history if row['action'] == 'computer.retire'], ['reset'])


    def test_a_locked_company_resolves_for_no_member_and_refuses_password_sign_in(self):
        self.assertTrue(self.sign_in())
        lock(organization=self.company, operator='operator', reason='abuse report')
        request = RequestFactory().get('/')
        request.session = {'auth_method': self.company_method}
        self.assertFalse(available_memberships(Membership.objects.filter(user=self.user), request).exists())
        self.assertFalse(self.sign_in())
        Membership.objects.create(organization=self.other, user=self.user)
        self.assertTrue(self.sign_in())
        # A session of a company method reaches only the company whose own sign-in started it.
        self.assertFalse(available_memberships(Membership.objects.filter(user=self.user), request).exists())
        third = Organization.objects.create(name='Third', slug='third')
        Membership.objects.create(organization=third, user=self.user)
        request.session['auth_company'] = str(self.other.pk)
        self.assertEqual(list(available_memberships(Membership.objects.filter(user=self.user), request)
                              .values_list('organization__slug', flat=True)), self.company_method_reaches)
        # A method that the tree does not know reaches no company in either edition. Nor
        # does an operator method, whose session resolves no tenant: an operator is not a tenant.
        for method in ('unknown', None, 'operator', 'break_glass'):
            request.session['auth_method'] = method
            self.assertFalse(available_memberships(Membership.objects.filter(user=self.user), request).exists())
            self.assertFalse(method_reaches(method, self.other))
        self.tenantless_checks(request)
        # Review S3: a login that asks for a method that the tree does not know is refused and signed out; it never
        # becomes a password session.
        from importlib import import_module
        from django.conf import settings as django_settings
        from django.contrib.auth import login
        from django.core.exceptions import PermissionDenied
        refused = RequestFactory().post('/')
        refused.session, refused.sign_in_method = import_module(django_settings.SESSION_ENGINE).SessionStore(), 'unknown'
        with self.assertRaises(PermissionDenied):
            login(refused, self.user, backend='django.contrib.auth.backends.ModelBackend')
        self.assertEqual((refused.session.get('_auth_user_id'), refused.session.get('auth_method')), (None, None))

    def tenantless_checks(self, request):
        """The open tree knows no method whose session resolves no tenant. An extension's suite checks that
        such a session resolves none even where its part lists the method among its own."""


class ReviewTests(TestCase):
    def setUp(self):
        User.objects.create_user(username='operator', is_staff=True)
        self.now = timezone.now()
        self.company = Organization.objects.create(name='Bank', slug='bank',
                                                   review_state=Organization.Review.UNREVIEWED)
        self.admin = User.objects.create_user(username='security', password=PASSWORD)
        Membership.objects.create(organization=self.company, user=self.admin, role=Membership.Role.SECURITY_ADMIN)

    def test_existing_and_operator_created_companies_are_reviewed(self):
        self.assertEqual(Organization.objects.create(name='New', slug='new').review_state,
                         Organization.Review.REVIEWED)

    def enroll(self, email):
        # A password invitation (ADR 0245) joins in each edition; federated enrollment is commercial.
        Organization.objects.filter(pk=self.company.pk).update(sign_in_policy=SIGN_IN_PASSWORD_TOTP)
        invitation, secret = issue_invitation(organization=self.company, actor=self.admin, email=email,
                                              expires_at=self.now + timedelta(hours=1), now=self.now, password=True)
        return accept_password_invitation(secret, PASSWORD, now=self.now)


    def test_a_locked_company_refuses_enrollment(self):
        lock(organization=self.company, operator='operator', reason='abuse report')
        with self.assertRaises(EnrollmentDenied):
            self.enroll('first@bank.example')
