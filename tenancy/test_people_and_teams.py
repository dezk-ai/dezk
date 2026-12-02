"""The shared display name and policy-team queries."""
from datetime import timedelta

from django.utils import timezone

from .models import PolicyTeamMembership, Team
from .people import display_name
from .teams import RETIRED_TEAM, active_team_ids, memberships_in_force, subject_memberships_in_force, team_names
from .skill_test_fixtures import SkillCatalogFixture
from .views import _active_group_names


class TeamQueryTests(SkillCatalogFixture):
    def test_memberships_in_force_exclude_future_and_expired_rows(self):
        now = timezone.now()
        later = Team.objects.create(organization=self.company, name='Later', revision=1)
        gone = Team.objects.create(organization=self.company, name='Gone', revision=1)
        PolicyTeamMembership.objects.create(team=later, subject=self.inside, revision=1,
                                            starts_at=now + timedelta(hours=1))
        PolicyTeamMembership.objects.create(team=gone, subject=self.inside, revision=1,
                                            starts_at=now - timedelta(days=2), expires_at=now - timedelta(days=1))
        self.assertEqual(active_team_ids(self.inside, now), [str(self.engineering.pk)])
        self.assertEqual(list(subject_memberships_in_force(self.inside, now).values_list('team_id', flat=True)),
                         [self.engineering.pk])
        self.assertEqual(_active_group_names(self.inside, now), ['Engineering'])
        self.assertEqual(list(memberships_in_force(now, team=later)), [])

    def test_team_names_keep_order_and_never_name_another_tenants_team(self):
        self.assertEqual(team_names(self.company.pk, [str(self.retired.pk), str(self.foreign.pk), self.engineering.pk]),
                         [f'Removed group {str(self.retired.pk)[:8]} (applies to no one)', RETIRED_TEAM, 'Engineering'])
