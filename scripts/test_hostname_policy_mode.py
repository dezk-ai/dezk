"""The operator mode script keeps every rule, refuses an unknown actor, and
records the revision as the administrator's."""
import contextlib
import io
from pathlib import Path
from unittest import mock

from django.test import TestCase

from tenancy.hostname_policy import current_hostname_policy
from tenancy.models import HostnamePolicyDocument, Membership, Organization, User
from workspaces.firecracker import ProviderDenied


class HostnamePolicyModeScriptTests(TestCase):
    def setUp(self):
        self.company = Organization.objects.create(name='Fixture', slug='fixture')
        user = User.objects.create_user(username='synthetic', password='x')
        self.admin = Membership.objects.create(user=user, organization=self.company, role=Membership.Role.SECURITY_ADMIN)
        HostnamePolicyDocument.objects.create(organization=self.company, revision=1, mode='defaults-plus-team',
            company_defaults=['example.test'], company_restrictions=[], company_locks=[], team_grants={},
            created_by=self.admin)


    def test_script_keeps_address_rules_across_a_mode_change(self):
        """A mode change carries every saved rule over, address rules included;
        losing an address restriction or lock would widen the policy."""
        from scripts.hostname_policy_mode import main
        from tenancy.hostname_policy import create_hostname_policy
        restriction = {'cidr': '93.184.216.0/24', 'protocol': 'tcp', 'port_start': 443, 'port_end': 443}
        lock = {'cidr': '8.8.8.0/24', 'protocol': 'tcp', 'port_start': 53, 'port_end': 53}
        grant = {'cidr': '1.1.1.0/24', 'protocol': 'tcp', 'port_start': 443, 'port_end': 443}
        create_hostname_policy(self.admin, mode='defaults-plus-team', company_defaults=['example.test'],
            company_restrictions=[], company_locks=[], team_grants={},
            company_address_grants=[grant], company_address_restrictions=[restriction],
            company_address_locks=[lock], team_address_grants={})
        arguments = ['--state-root', '/state', '--company', 'fixture', '--mode', 'team-only']
        # A state root without its selected PostgreSQL profile changes nothing.
        refused = mock.patch('scripts.hostname_policy_mode.configure_operator_database',
                             side_effect=ProviderDenied('unavailable'))
        with refused, contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(main(arguments), 2)
        self.assertEqual(current_hostname_policy(self.company).revision, 2)
        with mock.patch('scripts.hostname_policy_mode.configure_operator_database') as configure, \
                contextlib.redirect_stdout(io.StringIO()):
            code = main(arguments)
        self.assertEqual(code, 0)
        configure.assert_called_once_with(Path('/state'))
        saved = current_hostname_policy(self.company)
        self.assertEqual((saved.revision, saved.mode), (3, 'team-only'))
        self.assertEqual(saved.company_defaults, ['example.test'])
        self.assertEqual([rule['cidr'] for rule in saved.company_address_grants], ['1.1.1.0/24'])
        self.assertEqual([rule['cidr'] for rule in saved.company_address_restrictions], ['93.184.216.0/24'])
        self.assertEqual([rule['cidr'] for rule in saved.company_address_locks], ['8.8.8.0/24'])
        self.assertEqual(saved.delta_counts.get('new-address', 0), 0)
