"""Control-plane authority watermarks, holds, retention, four-eyes approvals, and announcements."""
import uuid

from django.core.exceptions import ValidationError
from django.db import models

from ._helpers import _retention_changed
from .identity import Membership, Organization, User


class ControlPlaneDatabaseIdentity(models.Model):
    """Operator-bound database copy identity; never tenant authorization."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    identity = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)

    class Meta:
        app_label = "tenancy"
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name='one_control_plane_database_identity')]


class ComputerAuthorityWatermark(models.Model):
    """Local source position; never sufficient evidence of current authority."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    archive = models.UUIDField(editable=False)
    specification_sha256 = models.CharField(max_length=64, editable=False)
    revision = models.PositiveBigIntegerField(default=0, editable=False)

    class Meta:
        app_label = "tenancy"
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name='one_computer_authority_watermark')]


class ScopedComputerAuthorityWatermark(models.Model):
    """Scoped local position; never proof of current independent authority."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    database = models.UUIDField(editable=False)
    kind = models.CharField(max_length=8, choices=(('company', 'Company'), ('account', 'Account')), editable=False)
    subject = models.UUIDField(editable=False)
    archive = models.UUIDField(unique=True, editable=False)
    specification_sha256 = models.CharField(max_length=64, editable=False)
    revision = models.PositiveBigIntegerField(default=0, editable=False)

    class Meta:
        app_label = "tenancy"
        constraints = [
            models.UniqueConstraint(fields=('kind', 'subject'), name='unique_computer_authority_scope'),
            models.CheckConstraint(condition=models.Q(kind__in=('company', 'account')), name='known_computer_authority_scope'),
        ]


class CompanyStatement(models.Model):
    """One immutable version of a company's alignment and risk statement.

    Advisory guidance only. Publishing a version grants no policy authority and
    never turns text into an enforced control.
    """

    GUIDANCE_LIMIT = 16 * 1024

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"
        WITHDRAWN = "withdrawn", "Withdrawn"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    version = models.PositiveBigIntegerField()
    guidance = models.TextField()
    status = models.CharField(max_length=16, choices=Status, default=Status.DRAFT)
    authority_revision = models.PositiveBigIntegerField(null=True, blank=True)
    published_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "tenancy"
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "version"),
                name="one_company_statement_version",
            )
        ]
        permissions = [
            ("publish_company_statement", "Can publish the company alignment statement"),
        ]
        ordering = ("organization_id", "version")

    def __str__(self):
        return f"{self.organization.slug} statement v{self.version} ({self.status})"


class IncidentHoldRecord(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty, and refuses to start while a row is placed."""

    class Status(models.TextChoices):
        PLACED = "placed", "Placed"
        RELEASED = "released", "Released"

    id = models.UUIDField(primary_key=True, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="incident_holds"
    )
    workspace = models.ForeignKey(
        "workspaces.Workspace", on_delete=models.PROTECT,
        related_name="incident_hold_records",
    )
    generation = models.PositiveBigIntegerField()
    owner = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="owned_incident_holds"
    )
    reason = models.CharField(max_length=500)
    runtime_record_sha256 = models.CharField(max_length=64)
    status = models.CharField(
        max_length=16, choices=Status, default=Status.PLACED
    )
    placed_at = models.DateTimeField()
    expires_at = models.DateTimeField(null=True, blank=True)
    review_at = models.DateTimeField(null=True, blank=True)
    released_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        app_label = "tenancy"
        ordering = ("organization_id", "-placed_at", "id")
        constraints = [
            models.UniqueConstraint(
                fields=("workspace", "generation"),
                condition=models.Q(status="placed"),
                name="one_placed_hold_per_workspace_generation",
            ),
        ]


class IncidentHoldAccess(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class Operation(models.TextChoices):
        PLACE = "place", "Place"
        VIEW = "view", "View record"
        INSPECT = "inspect", "Inspect evidence"
        EXPORT = "export", "Export evidence"
        EXTEND = "extend", "Extend hold"
        RELEASE = "release", "Release"

    id = models.UUIDField(primary_key=True, editable=False)
    hold = models.ForeignKey(
        IncidentHoldRecord, on_delete=models.PROTECT, related_name="access_log"
    )
    actor = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="incident_hold_accesses"
    )
    operation = models.CharField(max_length=16, choices=Operation)
    purpose = models.CharField(max_length=500)
    effect_sha256 = models.CharField(max_length=64, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    review_at = models.DateTimeField(null=True, blank=True)
    occurred_at = models.DateTimeField()

    class Meta:
        app_label = "tenancy"
        ordering = ("hold_id", "occurred_at", "id")


class RetentionPolicy(models.Model):
    """One immutable revision of a company's conversation retention period
    (ADR 0147 slice 4). The newest revision is in force; the offline retention
    run reads it. Attached files are deleted with their turns."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="retention_policies")
    revision = models.PositiveBigIntegerField()
    conversation_days = models.PositiveIntegerField()
    reason = models.CharField(max_length=500)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="retention_policies")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "tenancy"
        ordering = ("organization_id", "revision")
        constraints = [models.UniqueConstraint(fields=("organization", "revision"),
                                               name="retention_policy_revision_unique")]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Retention revisions are immutable.")
        super().save(*args, **kwargs)
        _retention_changed(self.organization_id)


class LegalHold(models.Model):
    """ADR 0147: one hold record. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class Scope(models.TextChoices):
        MEMBER = "member", "Member"
        CONVERSATION = "conversation", "Conversation"
        DATES = "dates", "Date range"

    class Status(models.TextChoices):
        PLACED = "placed", "Placed"
        RELEASED = "released", "Released"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="legal_holds")
    scope = models.CharField(max_length=16, choices=Scope)
    member = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT,
                               related_name="legal_holds")
    conversation = models.UUIDField(null=True, blank=True)
    first_day = models.DateField(null=True, blank=True)
    last_day = models.DateField(null=True, blank=True)
    reason = models.CharField(max_length=500)
    placed_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="placed_legal_holds")
    placed_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=16, choices=Status, default=Status.PLACED)
    released_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="released_legal_holds")
    released_at = models.DateTimeField(null=True, blank=True)
    release_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        app_label = "tenancy"
        ordering = ("organization_id", "-placed_at")
        constraints = [
            models.CheckConstraint(name="legal_hold_scope_fields", condition=(
                models.Q(scope="member", member__isnull=False, conversation__isnull=True,
                         first_day__isnull=True, last_day__isnull=True)
                | models.Q(scope="conversation", member__isnull=True, conversation__isnull=False,
                           first_day__isnull=True, last_day__isnull=True)
                | models.Q(scope="dates", member__isnull=True, conversation__isnull=True,
                           first_day__isnull=False, last_day__isnull=False,
                           first_day__lte=models.F("last_day")))),
            models.CheckConstraint(name="legal_hold_release_fields", condition=(
                models.Q(status="placed", released_by__isnull=True, released_at__isnull=True, release_reason="")
                | models.Q(status="released", released_by__isnull=False, released_at__isnull=False))),
        ]


class FourEyesApproval(models.Model):
    """ADR 0206: one request for a second person's approval. Shared schema (docs/editions.md decision 1): the open edition
    keeps this table empty."""

    class Purpose(models.TextChoices):
        AUDIT_POLICY_CHANGE = "audit_policy_change", "Audit policy change"
        # ADR 0207: stored approval purposes (shared schema).
        AUDIT_REVEAL_IDENTITY = "audit_reveal_identity", "Reveal an identity to an auditor"
        AUDIT_READ_CONTENT = "audit_read_content", "Open conversation content for an auditor"

    class State(models.TextChoices):
        PENDING = "pending", "Waiting"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        EXPIRED = "expired", "Expired"
        WITHDRAWN = "withdrawn", "Withdrawn"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="four_eyes_approvals")
    purpose = models.CharField(max_length=32, choices=Purpose)
    # The identifier of the thing to approve.
    subject = models.UUIDField()
    summary = models.CharField(max_length=200)
    approver_roles = models.JSONField()
    requested_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    requested_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    state = models.CharField(max_length=12, choices=State, default=State.PENDING)
    decided_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    decided_at = models.DateTimeField(null=True, blank=True)
    sole_approver_at_request = models.BooleanField(default=False)
    self_approved = models.BooleanField(default=False)

    class Meta:
        app_label = "tenancy"
        ordering = ("organization_id", "requested_at", "id")
        indexes = [models.Index(fields=("organization", "purpose", "state"), name="four_eyes_waiting")]
        constraints = [
            models.UniqueConstraint(fields=("purpose", "subject"), name="one_four_eyes_approval_per_subject"),
            models.CheckConstraint(name="four_eyes_decision_shape", condition=(
                models.Q(state="pending", decided_by__isnull=True, decided_at__isnull=True)
                | models.Q(state="expired", decided_by__isnull=True, decided_at__isnull=False)
                | (models.Q(state__in=("approved", "rejected", "withdrawn"), decided_by__isnull=False,
                            decided_at__isnull=False)))),
            models.CheckConstraint(name="four_eyes_second_person",
                                   condition=~models.Q(state__in=("approved", "rejected"),
                                                       decided_by=models.F("requested_by"), self_approved=False)),
            models.CheckConstraint(name="four_eyes_self_approval_shape", condition=(
                models.Q(self_approved=False)
                | models.Q(state="approved", decided_by=models.F("requested_by"), sole_approver_at_request=True))),
        ]


class Announcement(models.Model):
    """ADR 0208: null organization is platform scope, never client-selected."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, null=True, blank=True, on_delete=models.PROTECT)
    title = models.CharField(max_length=120)
    message = models.TextField(max_length=4000)
    importance = models.PositiveSmallIntegerField(default=10, choices=((10, 'Information'), (20, 'Important'), (30, 'Critical')))
    issuer = models.CharField(max_length=200)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    published = models.BooleanField(default=False)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    popup = models.BooleanField(default=False)
    repeat_hours = models.PositiveSmallIntegerField(default=0)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "tenancy"
        constraints = [models.CheckConstraint(condition=models.Q(ends_at__gt=models.F('starts_at')),
                                               name='announcement_valid_interval')]
        indexes = [models.Index(fields=['organization', 'published', 'ends_at'])]


class AnnouncementDismissal(models.Model):
    announcement = models.ForeignKey(Announcement, on_delete=models.CASCADE)
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE)
    revision = models.PositiveIntegerField()
    dismissed_at = models.DateTimeField()

    class Meta:
        app_label = "tenancy"
        constraints = [models.UniqueConstraint(fields=['announcement', 'membership'], name='announcement_member_dismissal')]


class AnnouncementChange(models.Model):
    """The retained actor, scope, and exact values of a committed change."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    announcement = models.ForeignKey(Announcement, on_delete=models.PROTECT)
    organization = models.ForeignKey(Organization, null=True, blank=True, on_delete=models.PROTECT)
    actor = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT)
    operator = models.CharField(max_length=150, blank=True)
    action = models.CharField(max_length=20)
    reason = models.CharField(max_length=500)
    previous = models.JSONField(default=dict)
    current = models.JSONField()
    outcome = models.CharField(max_length=20, default='succeeded', editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "tenancy"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Announcement changes are immutable.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Announcement changes are retained.')


class SetupStepEvent(models.Model):
    """One event of an Admin Overview setup step.

    `completed` marks the first time the summary saw the step done, so a later
    Off does not open it again; it has no actor. `confirmed` keeps a review step's
    current values, and `dismissed` and `restored` hide and show a step that is
    not needed. Those three name the member who chose them. Rows never change."""

    class Action(models.TextChoices):
        COMPLETED = "completed", "Completed"
        CONFIRMED = "confirmed", "Confirmed"
        DISMISSED = "dismissed", "Dismissed"
        RESTORED = "restored", "Restored"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="setup_step_events")
    step = models.CharField(max_length=32)
    action = models.CharField(max_length=16, choices=Action.choices)
    actor = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "tenancy"
        indexes = [models.Index(fields=("organization", "created_at"), name="setup_step_event_company")]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("A setup step event never changes.")
        if (self.action == self.Action.COMPLETED) != (self.actor_id is None):
            raise ValidationError("Only a completed setup step has no member.")
        return super().save(*args, **kwargs)
