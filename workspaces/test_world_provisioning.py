"""ADR 0107 slice 17b: company keys at runtime, closed custody refusals, and
the world provisioning loop."""
import shutil
import sys
from pathlib import Path
from unittest import mock
from uuid import uuid4

from django.test import TestCase as DjangoTestCase, override_settings

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import world_launch  # noqa: E402

from tenancy.models import Membership, Organization, User, WorldAssignment  # noqa: E402
from testing.edition_test_support import operator_history  # noqa: E402
from tenancy.world_assignment import assign, deployment_world  # noqa: E402
from workspaces.firecracker import ProviderDenied  # noqa: E402


class FakeKeys:
    def __init__(self, failing=()):
        self.created, self.failing = [], {str(value) for value in failing}

    def provision_tenant(self, tenant):
        if str(tenant) in self.failing:
            raise ProviderDenied('KMS unavailable.')
        self.created.append(str(tenant))
        return 'tenant-' + uuid4().hex


def company(slug):
    organization = Organization.objects.create(name=slug, slug=slug)
    Membership.objects.create(organization=organization, user=User.objects.create_user(username=slug + '-admin'))
    return organization


@override_settings(WORLD_ID='demo')
class ProvisioningLoopTests(DjangoTestCase):
    def setUp(self):
        # The service calls close_old_connections between passes, outside a transaction.
        # Inside this TestCase transaction it would close the PostgreSQL connection.
        self.enterContext(mock.patch('django.db.close_old_connections'))
        # Note: the fields that each operator action gives its history writer.
        self.history = self.enterContext(operator_history())

    @staticmethod
    def platform_defaults(organization):
        from publication.models import AuthorityRecord
        from tenancy.models import CompanyStatement
        return [(row.version, row.published_by_id, AuthorityRecord.objects.get(
                    organization=organization, revision=row.authority_revision).payload.get('actor'))
                for row in CompanyStatement.objects.filter(organization=organization, status='published')]

    def test_launch_companies_become_ready(self):
        launch = company('bot-handoff')
        world_launch.mark_launch_ready([launch], 'demo')
        world_launch.mark_launch_ready([launch], 'demo')
        self.assertEqual(WorldAssignment.objects.get(organization=launch).state, 'ready')
        self.assertEqual([row['action'] for row in self.history].count('world.ready'), 1)
        # ADR 0107 amendment of 2026-11-12: a ready company has the platform default, by the launcher.
        self.assertEqual(self.platform_defaults(launch), [(1, None, 'world-launcher')])
        # Note: the open assignment is ready at once, with no admission step; an older pending row is made ready.
        self.assertEqual((assign(company('fresh')).state, assign(company('fresh2')).reason), ('ready', ''))
        older = company('older')
        WorldAssignment.objects.create(organization=older, world=deployment_world(), state='pending')
        world_launch.mark_launch_ready([older], 'demo')
        self.assertEqual(WorldAssignment.objects.get(organization=older).state, 'ready')
        self.assertEqual(self.platform_defaults(older), [(1, None, 'world-launcher')])


    def test_failing_companies_never_hold_newer_ones_out_of_the_pass(self):
        """A failed company moves to the back; with every slot of a pass
        failing, the next pass still reaches the newer company."""
        from datetime import timedelta
        from django.utils import timezone
        broken = [company('broken-one'), company('broken-two')]
        newer = company('newer')
        start = timezone.now() - timedelta(minutes=5)
        for offset, organization in enumerate([*broken, newer]):
            WorldAssignment.objects.create(organization=organization, world=deployment_world(), state='pending')
            WorldAssignment.objects.filter(organization=organization).update(
                updated_at=start + timedelta(seconds=offset))
        keys = FakeKeys(failing=[row.pk for row in broken])
        with mock.patch.object(world_launch, 'PER_PASS', 2):
            self.assertEqual(world_launch.provision_pending(keys, 'demo'), [])
            self.assertEqual(world_launch.provision_pending(keys, 'demo'), [newer.pk])
        self.assertEqual(WorldAssignment.objects.get(organization=newer).state, 'ready')
        self.assertEqual({WorldAssignment.objects.get(organization=row).state for row in broken}, {'pending'})
        # Ready and the platform default commit together; a pending company has none.
        self.assertEqual(self.platform_defaults(newer), [(1, None, 'world-provisioner')])
        self.assertEqual(self.platform_defaults(broken[0]), [])
        # The loop outlives a failed pass and closes its own thread handles after
        # each pass, so a stopped launcher leaves no idle backend.
        from django.db import connections
        import threading
        closed, passed = [], threading.Event()
        def close_all():
            closed.append(threading.current_thread().name)
            passed.set()
        with mock.patch.object(world_launch, 'PASS_SECONDS', 0.01), \
                mock.patch.object(world_launch, 'provision_pending', side_effect=RuntimeError), \
                mock.patch.object(connections, 'close_all', side_effect=close_all):
            stop, thread = world_launch.start(keys, 'demo')
            self.assertTrue(passed.wait(5))
            stop.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(set(closed), {'world-provisioner'})

    def test_refused_and_other_world_companies_are_left_alone(self):
        other = company('elsewhere')
        WorldAssignment.objects.create(organization=other, world=assign(company('here')).world, state='refused')
        keys = FakeKeys()
        world_launch.provision_pending(keys, 'another-world')
        self.assertEqual(keys.created, [])
