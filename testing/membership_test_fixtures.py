"""Stable database rows only; clients and runtime resources remain per test."""
from django.test import TestCase

from tenancy.models import Membership, Organization, User


class CompanyMembershipFixture(TestCase):
    # TestCase copies model attributes per instance and rolls back per-test writes.
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.admin_user = User.objects.create_user(
            username='sec', password='synthetic-test-password', first_name='Sam', last_name='Admin')
        cls.inside_user = User.objects.create_user(
            username='eng', password='synthetic-test-password', email='eng@example.test')
        cls.outside_user = User.objects.create_user(
            username='ops', password='synthetic-test-password', email='ops@example.test')
        cls.company = Organization.objects.create(name='Fixture Company', slug='fixture')
        cls.other = Organization.objects.create(name='Other Company', slug='other')
        cls.admin = Membership.objects.create(
            user=cls.admin_user, organization=cls.company, role=Membership.Role.SECURITY_ADMIN)
        cls.inside = Membership.objects.create(user=cls.inside_user, organization=cls.company)
        cls.outside = Membership.objects.create(user=cls.outside_user, organization=cls.company)


def cutover_roles(member):
    """Give a scalar-role test member the roles produced by the role cutover.

    The legacy mapping let a security administrator also act in the company
    administrator role; the cutover made that role explicit. Extension test
    support may contribute additional cutover role mappings (``CUTOVER_ROLES``).
    """
    from tenancy.models import MembershipRole
    from tenancy.roles import assigned_roles
    from testing.edition_test_support import commercial_support
    roles = set(assigned_roles(member))
    if 'security_admin' in roles:
        roles.add('company_admin')
    support = commercial_support()
    for role, added in (support.CUTOVER_ROLES.items() if support is not None else ()):
        if role in roles:
            roles |= added
    MembershipRole.objects.filter(membership=member).delete()
    MembershipRole.objects.bulk_create([MembershipRole(membership=member, role=role) for role in sorted(roles)])
    Membership.objects.filter(pk=member.pk).update(role_revision=member.role_revision + 1)
    member.refresh_from_db()
    return member


def assign_roles(member, *roles):
    """Set a test member's role rows directly, with no revision or audit record."""
    from tenancy.models import MembershipRole
    MembershipRole.objects.filter(membership=member).delete()
    MembershipRole.objects.bulk_create([MembershipRole(membership=member, role=role) for role in roles])
    member._prefetched_objects_cache = {}
    return member
