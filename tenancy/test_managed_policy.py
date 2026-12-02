"""Trusted Django managed-policy adapter tests."""
from datetime import timedelta
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from publication.models import TenantAuthority
from workspaces.firecracker import ProviderDenied

from .managed_policy import (
    build_rule_bundle,
    resolve_subject_policy,
)
from .models import (
    ManagedPolicyException,
    ManagedPolicyRule,
    Membership,
    Organization,
    PolicyProfile,
    PolicyTeamAdministrator,
    PolicyTeamMembership,
    Team,
    User,
)


def connector_write_operations():
    """The connector write operations that every company policy admits: the ones that the policy reading adds to an
    empty operations set (tenancy.managed_policy.with_extension_dimensions). The open edition adds none."""
    from .managed_policy import with_extension_dimensions
    added = with_extension_dimensions([{"name": "operations", "type": "allowed-set", "value": []}])
    return frozenset(next(item["value"] for item in added if item["name"] == "operations"))


class DjangoManagedPolicyTests(TestCase):
    def setUp(self):
        self.now = timezone.now().replace(microsecond=0)
        self.organization = Organization.objects.create(name="First", slug="first")
        self.user = User.objects.create_user(username="subject")
        self.subject = Membership.objects.create(
            organization=self.organization, user=self.user)
        self.security_user = User.objects.create_user(username="security")
        self.security = Membership.objects.create(
            organization=self.organization, user=self.security_user,
            role=Membership.Role.SECURITY_ADMIN)
        self.team_user = User.objects.create_user(username="team-admin")
        self.team_actor = Membership.objects.create(
            organization=self.organization, user=self.team_user)
        self.team = Team.objects.create(
            organization=self.organization, name="Engineering", revision=2)
        PolicyTeamMembership.objects.create(
            team=self.team, subject=self.subject, revision=3,
            starts_at=self.now - timedelta(days=1))
        PolicyTeamAdministrator.objects.create(
            team=self.team, subject=self.team_actor, issued_by=self.security,
            revision=4, starts_at=self.now - timedelta(days=1))
        self.defaults = [
            {"name": "browser", "type": "boolean", "value": False},
            {"name": "operations", "type": "allowed-set", "value": ["read"]},
            {"name": "runs", "type": "ceiling", "value": 5},
        ]
        self.envelope = [
            {"name": "browser", "type": "boolean", "value": True},
            {"name": "operations", "type": "allowed-set",
             "value": ["admin", "model:respond", "read"]},
            {"name": "runs", "type": "ceiling", "value": 20},
        ]
        self.ceiling = [
            {"name": "browser", "type": "boolean", "value": True},
            {"name": "operations", "type": "allowed-set", "value": ["model:respond", "read"]},
            {"name": "runs", "type": "ceiling", "value": 10},
        ]
        self.profile = PolicyProfile.objects.create(
            organization=self.organization, revision=1,
            platform_envelope=self.envelope, company_defaults=self.defaults,
            team_delegation_ceiling=self.ceiling)
        TenantAuthority.objects.create(
            organization=self.organization, current_revision=10)

    def rule(self, dimension, operation="restrict", *, actor=None,
             authority="team-admin", owner=None, tier="team", locked=False,
             starts_at=None, expires_at=None):
        actor = actor or self.team_actor
        owner = owner or self.team.id
        teams = [str(self.team.id)] if authority == "team-admin" else []
        return ManagedPolicyRule.objects.create(
            organization=self.organization, dimension=dimension,
            operation=operation, tier=tier, owner=owner, actor=actor,
            actor_authority=authority, administered_teams=teams,
            revision=6, starts_at=starts_at or self.now - timedelta(hours=1),
            expires_at=expires_at, locked=locked, reason="test rule")

    def values(self, result):
        return {item.name: item.value for item in result.policy.dimensions}

    def test_adapter_derives_tenant_and_resolves_current_team_policy(self):
        grant = self.rule(
            {"name": "operations", "type": "allowed-set",
             "value": ["model:respond", "read"]}, operation="grant")
        result = resolve_subject_policy(self.subject, self.now)
        self.assertEqual(result.policy.tenant, str(self.organization.id))
        self.assertEqual(result.policy.subject, str(self.subject.id))
        self.assertEqual(result.policy.contributing_revisions, (3, 6, 10))
        values = self.values(result)
        # A team grant adds a known operation; the open edition refuses an operation that it does not know.
        # docs/editions.md: the policy also admits the operations that an extension adds; the open edition adds none.
        writes = connector_write_operations()
        self.assertEqual(values["operations"], tuple(sorted({"read", "model:respond"} | writes)))
        self.assertEqual(result.applied_rule_ids, (str(grant.id),))

    def test_another_subjects_self_restriction_is_not_in_this_bundle(self):
        other_user = User.objects.create_user(username="same-tenant-other")
        other = Membership.objects.create(
            organization=self.organization, user=other_user)
        self.rule({"name": "browser", "type": "boolean", "value": False},
                  actor=other, authority="subject", owner=other.id, tier="user")
        bundle = build_rule_bundle(self.subject, self.now)
        self.assertFalse(bundle.rules)

    def test_adapter_requires_exact_active_membership_principal(self):
        with self.assertRaises(ProviderDenied):
            build_rule_bundle(str(self.subject.id), self.now)
        self.subject.status = Membership.Status.SUSPENDED
        self.subject.save(update_fields=("status",))
        with self.assertRaises(ProviderDenied):
            build_rule_bundle(self.subject, self.now)


    def test_authority_identifier_lists_must_be_canonical(self):
        with self.assertRaises(ValidationError):
            ManagedPolicyRule.objects.create(
                organization=self.organization,
                dimension={"name": "browser", "type": "boolean", "value": True},
                operation="grant", tier="team", owner=self.team.id,
                actor=self.team_actor, actor_authority="team-admin",
                administered_teams=["not-a-uuid"], revision=6,
                starts_at=self.now, reason="invalid scope")

    def test_company_rule_requires_active_security_administrator(self):
        with self.assertRaises(ValidationError):
            self.rule({"name": "browser", "type": "boolean", "value": False},
                      actor=self.team_actor, authority="company-security",
                      owner=self.organization.id, tier="company-lock", locked=True)


    def test_rule_records_are_immutable(self):
        rule = self.rule({"name": "browser", "type": "boolean", "value": False})
        rule.reason = "rewritten"
        with self.assertRaises(ValidationError):
            rule.save()


    def test_future_membership_is_embedded_for_local_reevaluation(self):
        future = self.now + timedelta(minutes=10)
        team = Team.objects.create(
            organization=self.organization, name="Later", revision=7)
        PolicyTeamMembership.objects.create(
            team=team, subject=self.subject, revision=8, starts_at=future)
        PolicyTeamAdministrator.objects.create(
            team=team, subject=self.team_actor, issued_by=self.security,
            revision=9, starts_at=self.now - timedelta(days=1))
        ManagedPolicyRule.objects.create(
            organization=self.organization,
            dimension={"name": "browser", "type": "boolean", "value": True},
            operation="grant", tier="team", owner=team.id,
            actor=self.team_actor, actor_authority="team-admin",
            administered_teams=[str(team.id)], revision=10,
            starts_at=self.now - timedelta(minutes=1), reason="future member")
        result = resolve_subject_policy(self.subject, self.now)
        self.assertFalse(self.values(result)["browser"])
        self.assertEqual(result.policy.next_reevaluation_ms,
                         int(future.timestamp() * 1000))


    def test_malformed_profile_dimension_fails_closed(self):
        PolicyProfile.objects.filter(pk=self.profile.pk).update(company_defaults=[
            {"name": "browser", "type": "boolean", "value": False, "extra": True}
        ])
        with self.assertRaises(ProviderDenied):
            build_rule_bundle(self.subject, self.now)

    def test_profile_versions_are_immutable(self):
        self.profile.revision = 2
        with self.assertRaises(ValidationError):
            self.profile.save()

    def test_exception_uses_recorded_scope_and_is_immutable(self):
        restriction = self.rule(
            {"name": "browser", "type": "boolean", "value": False})
        exception = ManagedPolicyException.objects.create(
            organization=self.organization, subject=self.subject,
            dimension={"name": "browser", "type": "boolean", "value": True},
            displaced_rule_ids=[str(restriction.id)], actor=self.team_actor,
            actor_authority="team-admin", administered_teams=[str(self.team.id)],
            revision=7, starts_at=self.now - timedelta(minutes=1),
            expires_at=self.now + timedelta(days=1), reason="temporary access")
        result = resolve_subject_policy(self.subject, self.now)
        self.assertTrue(self.values(result)["browser"])
        self.assertEqual(result.applied_exception_ids, (str(exception.id),))
        exception.reason = "rewritten"
        with self.assertRaises(ValidationError):
            exception.save()

    def test_cross_tenant_actor_cannot_enter_through_ordinary_model_save(self):
        other = Organization.objects.create(name="Other", slug="other")
        other_user = User.objects.create_user(username="other")
        actor = Membership.objects.create(organization=other, user=other_user)
        with self.assertRaises(ValidationError):
            self.rule({"name": "browser", "type": "boolean", "value": False},
                      actor=actor, authority="subject", owner=actor.id, tier="user")
