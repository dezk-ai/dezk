"""Shared member, team and bundle fixtures for curated skill and policy tests."""
from datetime import timedelta

from django.utils import timezone

from tenancy.models import PolicyTeamMembership, Team
from testing.membership_test_fixtures import CompanyMembershipFixture, cutover_roles


def bundle(name='pdf', **files):
    return {'name': name, 'description': 'Read PDFs.', 'identifier': 'anthropics/skills/skills/' + name, 'source': 'github',
            'trust_level': 'trusted', 'scan_verdict': 'safe', 'files': {'SKILL.md': '---\nname: ' + name + '\n---\nRead PDFs.', **files}}


class SkillCatalogFixture(CompanyMembershipFixture):
    # A subclass sets this when its admin needs the roles the reviewed cutover made explicit.
    cutover_admin = False

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        if cls.cutover_admin:
            cutover_roles(cls.admin)
        cls.engineering = Team.objects.create(organization=cls.company, name='Engineering', revision=1)
        cls.retired = Team.objects.create(organization=cls.company, name='Retired', revision=1, active=False)
        cls.foreign = Team.objects.create(organization=cls.other, name='Foreign', revision=1)
        PolicyTeamMembership.objects.create(team=cls.engineering, subject=cls.inside, revision=1, starts_at=timezone.now() - timedelta(days=1))


def legacy_skill_source(name='old-guide'):
    """A retired source reference; no current table stores these bundles."""
    from types import SimpleNamespace
    from uuid import uuid4
    from workspaces.skill_store import bundle_digest
    fields = bundle(name)
    return SimpleNamespace(pk=uuid4(), digest=bundle_digest(fields['files']), **fields)
