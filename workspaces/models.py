import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models

from tenancy.models import Membership


class Workspace(models.Model):
    class State(models.TextChoices):
        ABSENT = "absent", "Absent"
        STOPPED = "stopped", "Stopped"
        HIBERNATED = "hibernated", "Hibernated"
        AWAKE = "awake", "Awake"
        SUSPENDED = "suspended", "Suspended"
        DELETED = "deleted", "Deleted"

    _LIVE_STATES = frozenset({
        State.STOPPED, State.HIBERNATED, State.AWAKE, State.SUSPENDED, State.DELETED,
    })
    DESIRED_TRANSITIONS = {
        State.ABSENT: frozenset({State.ABSENT}) | _LIVE_STATES,
        State.STOPPED: _LIVE_STATES,
        State.HIBERNATED: _LIVE_STATES,
        State.AWAKE: _LIVE_STATES,
        State.SUSPENDED: _LIVE_STATES,
        State.DELETED: frozenset({State.DELETED}),
    }
    OBSERVED_TRANSITIONS = {
        State.ABSENT: frozenset({State.ABSENT}) | _LIVE_STATES,
        State.STOPPED: _LIVE_STATES,
        State.HIBERNATED: _LIVE_STATES,
        State.AWAKE: _LIVE_STATES,
        State.SUSPENDED: _LIVE_STATES,
        State.DELETED: frozenset({State.DELETED}),
    }

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    subject = models.OneToOneField(
        Membership, on_delete=models.PROTECT, related_name="workspace"
    )
    desired_state = models.CharField(
        max_length=16, choices=State, default=State.ABSENT
    )
    observed_state = models.CharField(
        max_length=16, choices=State, default=State.ABSENT
    )
    revision = models.PositiveBigIntegerField(default=0)
    lease_generation = models.PositiveBigIntegerField(default=0)
    disk_generation = models.PositiveBigIntegerField(default=0)
    authority_revision = models.PositiveBigIntegerField(default=0)
    last_error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        permissions = [
            ("suspend_workspace", "Can request workspace suspend and fence"),
        ]

    @property
    def organization_id(self):
        return self.subject.organization_id

    def __str__(self):
        return f"{self.subject}:workspace"

    @classmethod
    def _validate_transition(cls, field, previous, current, transitions):
        if current not in transitions.get(previous, frozenset()):
            raise ValidationError(
                {field: f"Cannot transition {field} from {previous!r} to {current!r}."}
            )

    def _validate_states(self, *, previous=None, update_fields=None):
        check_desired = update_fields is None or "desired_state" in update_fields
        check_observed = update_fields is None or "observed_state" in update_fields
        if check_desired and self.desired_state not in self.State.values:
            raise ValidationError({"desired_state": f"Unsupported workspace state {self.desired_state!r}."})
        if check_observed and self.observed_state not in self.State.values:
            raise ValidationError({"observed_state": f"Unsupported workspace state {self.observed_state!r}."})
        if previous is not None:
            prev_desired, prev_observed = previous
            if check_desired:
                self._validate_transition("desired_state", prev_desired, self.desired_state, self.DESIRED_TRANSITIONS)
            if check_observed:
                self._validate_transition("observed_state", prev_observed, self.observed_state, self.OBSERVED_TRANSITIONS)

    def clean(self):
        super().clean()
        previous = None
        if self.pk:
            row = (
                type(self).objects.filter(pk=self.pk)
                .values_list("desired_state", "observed_state")
                .first()
            )
            if row is not None:
                previous = row
        self._validate_states(previous=previous)

    def transition_desired(self, target, *, save=True, using=None):
        self._validate_transition("desired_state", self.desired_state, target, self.DESIRED_TRANSITIONS)
        self.desired_state = target
        if save:
            self.save(update_fields=["desired_state", "updated_at"], using=using)
        return self

    def transition_observed(self, target, *, save=True, using=None):
        self._validate_transition("observed_state", self.observed_state, target, self.OBSERVED_TRANSITIONS)
        self.observed_state = target
        if save:
            self.save(update_fields=["observed_state", "updated_at"], using=using)
        return self

    def save(self, *args, **kwargs):
        database = kwargs.get("using")
        previous = None
        if self.pk:
            qs = type(self).objects.using(database) if database else type(self).objects
            row = qs.filter(pk=self.pk).values_list("subject_id", "desired_state", "observed_state").first()
            if row is not None:
                original_subject_id, prev_desired, prev_observed = row
                if original_subject_id != self.subject_id:
                    raise ValidationError({"subject": "Workspace ownership is immutable."})
                previous = (prev_desired, prev_observed)
        self._validate_states(previous=previous, update_fields=kwargs.get("update_fields"))
        return super().save(*args, **kwargs)


class LifecycleCommand(models.Model):
    class Action(models.TextChoices):
        PROVISION = "provision", "Provision"
        WAKE = "wake", "Wake"
        HIBERNATE = "hibernate", "Hibernate"
        STOP = "stop", "Stop"
        SUSPEND = "suspend", "Suspend"
        REPAIR = "repair", "Repair system"
        RESET = "reset", "Reset"
        DELETE = "delete", "Delete"

    class Status(models.TextChoices):
        RECORDED = "recorded", "Recorded"
        APPLYING = "applying", "Applying"
        APPLIED = "applied", "Applied"
        FAILED = "failed", "Failed"
        UNRESOLVED = "unresolved", "Unresolved"

    id = models.UUIDField(primary_key=True, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.PROTECT, related_name="commands"
    )
    action = models.CharField(max_length=16, choices=Action)
    expected_revision = models.PositiveBigIntegerField()
    resulting_revision = models.PositiveBigIntegerField()
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    requested_as_operator = models.BooleanField(default=False)
    reason = models.CharField(max_length=500)
    status = models.CharField(max_length=16, choices=Status, default=Status.RECORDED)
    prior_observed_state = models.CharField(max_length=16, choices=Workspace.State)
    error = models.TextField(blank=True)
    attempt_count = models.PositiveIntegerField(default=0)
    claim_token = models.UUIDField(null=True, blank=True, editable=False)
    claim_expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class WorkspaceLease(models.Model):
    workspace = models.OneToOneField(
        Workspace, primary_key=True, on_delete=models.CASCADE, related_name="lease"
    )
    generation = models.PositiveBigIntegerField()
    owner_node = models.CharField(max_length=100)
    expires_at = models.DateTimeField()
    active = models.BooleanField(default=True)


class Dispatch(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        RETIRED = "retired", "Retired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey(
        Workspace, on_delete=models.PROTECT, related_name="dispatches"
    )
    workspace_generation = models.PositiveBigIntegerField()
    capability_ceiling = models.JSONField(default=dict)
    status = models.CharField(max_length=16, choices=Status, default=Status.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("workspace",),
                condition=models.Q(status="active"),
                name="one_active_dispatch_per_workspace",
            )
        ]

# Create your models here.
