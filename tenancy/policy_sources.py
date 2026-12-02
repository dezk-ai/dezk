"""Fresh scalar inputs for the existing model and review resolver contracts."""
from functools import cached_property

from . import model_access
from .models import Team
from .teams import subject_memberships_in_force


class MemberPolicySources:
    """One member resolution only; no process or cross-member cache."""

    def __init__(self, member, now):
        self.organization, self.now = member.organization, now

    def _groups(self, member):
        ids = subject_memberships_in_force(member, self.now).values_list('team_id', flat=True)
        return Team.objects.filter(pk__in=ids, organization=self.organization, active=True).order_by('pk')

    def model_policies(self, member):
        from .group_model_policy import current_group_model_policy
        return [current_group_model_policy(team) for team in self._groups(member)]

    def review_policies(self, member):
        from .review_policy import current_review_policy
        return [(team.pk, current_review_policy(self.organization, team)) for team in self._groups(member)]

    def company_key(self):
        from .group_model_policy import _company_key
        return _company_key(self.organization)

    @cached_property
    def access(self):
        return model_access.current(self.organization)

    def permitted(self, key):
        return model_access.allowed(self.organization, key, policy=self.access)

    def selection(self, key, revision):
        from .group_model_policy import _selection_answer
        return _selection_answer(self.organization, key, revision)

    def choosable(self, allowed):
        from .group_model_policy import member_choosable
        return member_choosable(self.organization, allowed)

    @cached_property
    def review_selection(self):
        from .review_model import current_review_model_selection
        return current_review_model_selection(self.organization)

    @cached_property
    def company_review(self):
        from .review_policy import current_review_policy
        return current_review_policy(self.organization)

    @cached_property
    def regulated(self):
        from .company_control_guards import restricting
        return restricting(self.organization.pk)
