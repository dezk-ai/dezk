"""The operator script's defaults keep the launch's operations, and its report
names exactly the members whose group was granted browser automation."""
from django.test import TestCase

from publication.models import TenantAuthority
from tenancy.browser_automation import CAPABILITY, delegate_browser_automation, grant_group_browser_automation
from tenancy.groups import save_group
from tenancy.models import Membership, Organization, User


class BrowserAutomationPolicyScriptTests(TestCase):
    def setUp(self):
        self.company = Organization.objects.create(name='Fixture', slug='fixture')
        self.admin = Membership.objects.create(user=User.objects.create_user(username='admin'),
            organization=self.company, role=Membership.Role.SECURITY_ADMIN)
        self.person = Membership.objects.create(user=User.objects.create_user(username='person'),
            organization=self.company)
        TenantAuthority.objects.create(organization=self.company, current_revision=1)

    def test_launch_defaults_keep_the_world_operations_without_the_capability(self):
        from scripts.browser_automation_policy import launch_defaults
        from tenancy.company_defaults import refused
        from workspaces.node_world_runtime import WORLD_OPERATIONS
        operations = set(launch_defaults()[0]['value'])
        # Audit 17 N17-SR-3: the first profile's operations of the edition; an operation that an administrator
        # switches on is not among them.
        self.assertTrue({operation for operation in WORLD_OPERATIONS if not refused(operation)} <= operations)
        self.assertFalse(any(refused(operation) for operation in operations))
        self.assertNotIn(CAPABILITY, operations)
        # Note: a tool kind adds the operations of its tools to the world's operations (``operations``), and
        # the defaults are the first profile's operations over them.
        from types import SimpleNamespace
        from unittest.mock import patch
        from tenancy.company_defaults import default_operations
        from workspaces.node_world_runtime import bot_operations, world_operations
        kinds = SimpleNamespace(entries=lambda: ({'operations': frozenset({'example:run'})}, {}))
        from workspaces import extensions
        original = extensions.registry
        with patch('workspaces.extensions.registry',
                   lambda kind, environment=None: kinds if kind == 'tools' else original(kind, environment)):
            self.assertIn('example:run', world_operations())
            self.assertEqual(launch_defaults()[0]['value'], default_operations(world_operations()))
            self.assertIn('example:run', bot_operations())

    def test_report_names_only_granted_group_members(self):
        from scripts.browser_automation_policy import launch_defaults, members_with_capability
        delegate_browser_automation(self.company, defaults=launch_defaults())
        group = save_group(self.admin, name='Researchers', subjects=[str(self.person.pk)])
        self.assertEqual(members_with_capability(self.company), {'admin': False, 'person': False})
        grant_group_browser_automation(self.admin, str(group.pk), reason='Supplier portal.')
        self.assertEqual(members_with_capability(self.company), {'admin': False, 'person': True})
