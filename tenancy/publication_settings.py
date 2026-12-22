"""Fresh, tenant-scoped model and review sources for one publication pass.

The batch is an application guard, not an enforcement boundary.
It is discarded before the independent check after audit.
"""
from collections import defaultdict
from copy import deepcopy

from django.db.models import F, Window
from django.db.models.functions import RowNumber
from django.utils import timezone

from workspaces.denials import DiagnosticDenied
from workspaces.errors import ProviderDenied
from workspaces.node_authority import MAX_POLICIES
from workspaces.node_model_registry import MAX_BOT_PICKS
from workspaces.review_modes import REVIEW_CLASSES

from . import group_model_policy as models
from . import model_access, review_policy
from .models import (BotModelChoice, GroupModelPolicy, Membership, Organization,
                     ReviewPolicy)
from .company_control_guards import restricting
from .review_model import current_review_model_selection
from .teams import memberships_in_force


class PublicationSettings:
    """SubjectSettings implementation with no cache outside this exact pass."""

    def __init__(self, tenant, subjects):
        self.subjects = frozenset(subjects)
        if len(self.subjects) > MAX_POLICIES:
            raise ProviderDenied('Node model settings publication unavailable.')
        self.organization = Organization.objects.get(pk=tenant)
        self.members = {str(row.pk): row for row in Membership.objects.filter(
            organization=self.organization, status=Membership.Status.ACTIVE,
            pk__in=self.subjects).select_related('organization')}
        self.groups = defaultdict(set)
        for subject, team in memberships_in_force(
                timezone.now(), subject_id__in=[row.pk for row in self.members.values()],
                team__organization=self.organization).values_list('subject_id', 'team_id'):
            self.groups[str(subject)].add(team)
        team_ids = {team for teams in self.groups.values() for team in teams}
        self.group_models = self._latest(GroupModelPolicy.objects.filter(
            team__organization=self.organization, team_id__in=team_ids))
        reviews = self._latest(ReviewPolicy.objects.filter(
            organization=self.organization).filter(team_id__in=team_ids))
        self.group_reviews = reviews
        self.company_review = review_policy.current_review_policy(self.organization)
        self.review_selection = current_review_model_selection(self.organization)
        self.regulated = restricting(self.organization.pk)
        self.access = model_access.current(self.organization)
        self._company_key = models._company_key(self.organization)
        self._choices = None
        self._selections, self._permissions = {}, {}
        self._effective, self._reviews = {}, {}
        self.picks = defaultdict(list)
        rows = (models.picked_rows(BotModelChoice.objects.filter(membership_id__in=[row.pk for row in self.members.values()]))
                .annotate(position=Window(
                    expression=RowNumber(), partition_by=[F('membership_id')],
                    order_by=F('updated_at').desc())).filter(position__lte=MAX_BOT_PICKS)
                .order_by('membership_id', '-updated_at').values_list('membership_id', 'bot', 'model_key', 'effort', 'job_model_key'))
        for subject, *pick in rows:
            self.picks[str(subject)].append(tuple(pick))

    @staticmethod
    def _latest(rows):
        from .revisions import newest
        answer = {}
        for row in newest(rows, 'team_id').order_by('team_id'):
            answer.setdefault(row.team_id, row)
        return answer

    def _member(self, subject):
        member = self.members.get(subject) if subject in self.subjects else None
        if member is None:
            raise ProviderDenied('Effective group model is unavailable.')
        return member

    def _groups(self, member):
        # All groups came from current membership in this tenant's active teams.
        return tuple(sorted(self.groups[str(member.pk)]))

    def model_policies(self, member):
        return [self.group_models.get(team) for team in self._groups(member)]

    def review_policies(self, member):
        return [(team, self.group_reviews.get(team)) for team in self._groups(member)]

    def company_key(self):
        return self._company_key

    def permitted(self, key):
        if key not in self._permissions:
            self._permissions[key] = model_access.allowed(self.organization, key, policy=self.access)
        return self._permissions[key]

    def selection(self, key, revision):
        identity = (key, revision)
        if identity not in self._selections:
            self._selections[identity] = models._selection_answer(self.organization, key, revision)
        return deepcopy(self._selections[identity])

    def choosable(self, allowed):
        if self._choices is None:
            self._choices = {row['key'] for row in models.model_choices(self.organization)}
        return models.choosable_keys(allowed, self._choices)

    def models(self, subject):
        member = self._member(subject)
        identity = self._groups(member)
        if identity not in self._effective:
            try:
                answer = models.effective_group_model(member, sources=self)
            except ProviderDenied as exc:
                answer = exc
            self._effective[identity] = answer
        effective = self._effective[identity]
        if isinstance(effective, ProviderDenied):
            raise effective
        if not effective['available']:
            raise DiagnosticDenied('model-unavailable')
        try:
            bots = models.bot_selections(member, effective, rows=self.picks[subject], sources=self)
        except ProviderDenied:
            bots = {}
        return deepcopy(effective['selection']), bots

    def jobs(self, subject):
        if not any(job for *_, job in self.picks[subject]):
            return {}
        effective = self._effective[self._groups(self._member(subject))]
        try:
            return deepcopy(models.job_selections(effective, self.picks[subject], self))
        except ProviderDenied:
            return {}

    def review(self, subject):
        try:
            member = self._member(subject)
            identity = self._groups(member)
            if identity not in self._reviews:
                try:
                    modes = review_policy.effective_review(member, sources=self)['modes']
                except ProviderDenied:
                    modes = dict.fromkeys(REVIEW_CLASSES, 'required')
                self._reviews[identity] = modes
            return dict(self._reviews[identity])
        except ProviderDenied:
            return dict.fromkeys(REVIEW_CLASSES, 'required')
