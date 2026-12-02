
from django.db import IntegrityError, transaction
from django.test import TestCase

from .models import Membership, Organization, User
from .policy import WorkspaceOperation, profile_restricts


class MembershipTests(TestCase):


    def test_lockdown_profile_is_a_closed_additional_restriction(self):
        for operation in (
            WorkspaceOperation.BROWSER_WINDOW,
            WorkspaceOperation.UNMEDIATED_ROUTE,
            WorkspaceOperation.CONNECTOR_WRITE,
        ):
            with self.subTest(operation=operation):
                self.assertTrue(profile_restricts(
                    Organization.WorkspaceProfile.LOCKDOWN, operation
                ))
                self.assertFalse(profile_restricts(
                    Organization.WorkspaceProfile.BASELINE, operation
                ))
        self.assertFalse(profile_restricts(
            Organization.WorkspaceProfile.LOCKDOWN,
            WorkspaceOperation.MEDIATED_READ,
        ))

    def test_user_cannot_have_duplicate_membership_in_organization(self):
        user = User.objects.create_user(username="alice")
        organization = Organization.objects.create(name="First", slug="first")
        Membership.objects.create(organization=organization, user=user)

        with self.assertRaises(IntegrityError), transaction.atomic():
            Membership.objects.create(organization=organization, user=user)

# Create your tests here.
