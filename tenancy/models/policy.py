"""Managed policy rules, network/egress policies, regulated profiles, and legal holds."""
import re
import uuid

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models.functions import Now
from django.utils import timezone

from ._helpers import _canonical_uuid_list, _is_uuid
from .core import Membership, Organization, Team


class PolicyProfile(models.Model):
    """One immutable version of typed company policy inputs."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="policy_profiles"
    )
    revision = models.PositiveBigIntegerField()
    platform_envelope = models.JSONField()
    company_defaults = models.JSONField()
    team_delegation_ceiling = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "revision"),
                name="one_policy_profile_revision_per_org",
            )
        ]
        ordering = ("organization_id", "revision")

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Policy profile versions are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class PolicyTeamMembership(models.Model):
    """Membership evidence; group administration may close its active interval.

    Identity and start time remain immutable. ADR 0083 records interval closure
    in the tenant outbox before the trusted group editor changes expires_at.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    team = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="memberships")
    subject = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="policy_team_memberships"
    )
    revision = models.PositiveBigIntegerField()
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("team", "subject", "revision"),
                name="one_policy_team_membership_revision",
            )
        ]

    def clean(self):
        if self.team_id and self.subject_id:
            if self.team.organization_id != self.subject.organization_id:
                raise ValidationError("Policy team membership crosses tenants.")
            if not self.team.active or self.subject.status != Membership.Status.ACTIVE:
                raise ValidationError("Policy team membership requires active principals.")
        if self.expires_at is not None and self.expires_at <= self.starts_at:
            raise ValidationError("Policy team membership has an invalid lifetime.")

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Policy team membership records are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class PolicyTeamAdministrator(models.Model):
    """Immutable time-bounded team administration authority."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    team = models.ForeignKey(
        Team, on_delete=models.PROTECT, related_name="administrators"
    )
    subject = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="administered_policy_teams"
    )
    issued_by = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="issued_team_administration"
    )
    revision = models.PositiveBigIntegerField()
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("team", "subject", "revision"),
                name="one_policy_team_administrator_revision",
            )
        ]


class ManagedPolicyRule(models.Model):
    """Immutable policy rule with authority captured when it was issued."""

    class Operation(models.TextChoices):
        GRANT = "grant", "Grant"
        RESTRICT = "restrict", "Restrict"

    class Tier(models.TextChoices):
        TEAM = "team", "Team"
        USER = "user", "User"
        COMPANY_LOCK = "company-lock", "Company lock"

    class Authority(models.TextChoices):
        SUBJECT = "subject", "Subject"
        TEAM_ADMIN = "team-admin", "Team administrator"
        COMPANY_SECURITY = "company-security", "Company security"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="managed_policy_rules"
    )
    dimension = models.JSONField()
    operation = models.CharField(max_length=16, choices=Operation)
    tier = models.CharField(max_length=16, choices=Tier)
    owner = models.UUIDField()
    actor = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="issued_policy_rules"
    )
    actor_authority = models.CharField(max_length=32, choices=Authority)
    administered_teams = models.JSONField(default=list, blank=True)
    revision = models.PositiveBigIntegerField()
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField(null=True, blank=True)
    locked = models.BooleanField(default=False)
    reason = models.CharField(max_length=512)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "id")

    def clean(self):
        if self.organization_id and self.actor_id:
            if self.actor.organization_id != self.organization_id:
                raise ValidationError("Managed policy rule actor crosses tenants.")
            teams = _canonical_uuid_list(
                self.administered_teams, "Administered teams")
            if self.actor_authority == "subject":
                authorized = (self.tier == "user" and self.actor_id == self.owner
                              and self.actor.status == Membership.Status.ACTIVE)
            elif self.actor_authority == "company-security":
                authorized = (self.actor.status == Membership.Status.ACTIVE
                              and self.actor.has_role(Membership.Role.SECURITY_ADMIN))
            elif self.actor_authority == "team-admin":
                now = timezone.now()
                grants = PolicyTeamAdministrator.objects.filter(
                    subject_id=self.actor_id,
                    team_id__in=teams,
                    team__organization_id=self.organization_id,
                    starts_at__lte=now,
                ).filter(models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now))
                authorized = (str(self.owner) in teams
                              and grants.values("team_id").distinct().count() == len(set(teams)))
            else:
                authorized = False
            if not authorized:
                raise ValidationError("Managed policy rule lacks recorded actor authority.")
        if self.expires_at is not None and self.expires_at <= self.starts_at:
            raise ValidationError("Managed policy rule has an invalid lifetime.")

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Managed policy rule records are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class ManagedPolicyException(models.Model):
    """Immutable named rule displacement with issuance authority."""

    class Authority(models.TextChoices):
        TEAM_ADMIN = "team-admin", "Team administrator"
        COMPANY_SECURITY = "company-security", "Company security"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="managed_policy_exceptions"
    )
    subject = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="managed_policy_exceptions"
    )
    dimension = models.JSONField()
    displaced_rule_ids = models.JSONField()
    actor = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="issued_policy_exceptions"
    )
    actor_authority = models.CharField(max_length=32, choices=Authority)
    administered_teams = models.JSONField(default=list, blank=True)
    revision = models.PositiveBigIntegerField()
    starts_at = models.DateTimeField()
    expires_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=512)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "subject_id", "id")

    def clean(self):
        if self.organization_id and self.subject_id and self.actor_id:
            if (self.subject.organization_id != self.organization_id
                    or self.actor.organization_id != self.organization_id):
                raise ValidationError("Managed policy exception crosses tenants.")
            teams = _canonical_uuid_list(
                self.administered_teams, "Administered teams")
            _canonical_uuid_list(
                self.displaced_rule_ids, "Displaced rules", required=True)
            if self.actor_authority == "company-security":
                authorized = (self.actor.status == Membership.Status.ACTIVE
                              and self.actor.has_role(Membership.Role.SECURITY_ADMIN))
            elif self.actor_authority == "team-admin":
                now = timezone.now()
                grants = PolicyTeamAdministrator.objects.filter(
                    subject_id=self.actor_id,
                    team_id__in=teams,
                    team__organization_id=self.organization_id,
                    starts_at__lte=now,
                ).filter(models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now))
                authorized = (bool(teams)
                              and grants.values("team_id").distinct().count() == len(set(teams)))
            else:
                authorized = False
            if not authorized:
                raise ValidationError("Managed policy exception lacks recorded actor authority.")
        if self.expires_at is not None and self.expires_at <= self.starts_at:
            raise ValidationError("Managed policy exception has an invalid lifetime.")

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Managed policy exception records are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class HostnamePolicyDocument(models.Model):
    """One immutable tenant-owned hostname egress policy version."""

    class Mode(models.TextChoices):
        NONE = "none", "No egress"
        ALLOW_ALL = "allow-all", "Allow all public hostnames"
        DEFAULTS_PLUS_TEAM = "defaults-plus-team", "Company defaults plus team grants"
        TEAM_ONLY = "team-only", "Team grants only"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="hostname_policy_documents"
    )
    revision = models.PositiveBigIntegerField()
    mode = models.CharField(max_length=32, choices=Mode)
    company_defaults = models.JSONField(default=list, blank=True)
    company_restrictions = models.JSONField(default=list, blank=True)
    company_locks = models.JSONField(default=list, blank=True)
    team_grants = models.JSONField(default=dict, blank=True)
    company_address_grants = models.JSONField(default=list, blank=True)
    company_address_restrictions = models.JSONField(default=list, blank=True)
    company_address_locks = models.JSONField(default=list, blank=True)
    team_address_grants = models.JSONField(default=dict, blank=True)
    # ADR 0120: the revision delta counts per finding class, computed from the
    # compiled subject policies before this revision was saved. An application
    # guard's evidence, kept on the revision.
    delta_counts = models.JSONField(default=dict, blank=True)
    created_by = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="created_hostname_policy_documents"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "revision")
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "revision"),
                name="one_hostname_policy_revision_per_org",
            )
        ]

    def clean(self):
        from ..address_policy import _address_rules, _team_address_grants
        from ..hostname_policy import _delta_counts, _hostnames, _team_grants
        _delta_counts(self.delta_counts)
        if self.organization_id:
            _hostnames(self.company_defaults, "Company defaults")
            _hostnames(self.company_restrictions, "Company restrictions")
            _hostnames(self.company_locks, "Company locks")
            _team_grants(self.organization, self.team_grants)
            _address_rules(self.company_address_grants, "Company address grants")
            _address_rules(self.company_address_restrictions, "Company address restrictions")
            _address_rules(self.company_address_locks, "Company address locks")
            _team_address_grants(self.organization, self.team_address_grants)
        if (self.organization_id and self.created_by_id
                # The two may be a str and a UUID for the same organization (a
                # fixture that got_or_created the tenant by its string id).
                and (str(self.created_by.organization_id) != str(self.organization_id)
                     or self.created_by.status != Membership.Status.ACTIVE
                     or not self.created_by.has_any_role({
                         Membership.Role.NETWORK_ADMIN,
                         Membership.Role.SECURITY_ADMIN,
                     }))):
            raise ValidationError("Hostname policy requires an active tenant administrator.")

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Hostname policy versions are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class NetworkPolicyObservation(models.Model):
    """One candidate network restriction observed beside the enforced policy (ADR 0120).

    The candidate carries the nine policy fields of a `HostnamePolicyDocument`
    without being one: it is never enforced until `enforce_observation` saves
    it as a revision. The row is immutable except for its one end transition
    from `observing` to `enforced`, `withdrawn`, or `expired`. The delta that
    admitted it is bounded: a candidate that widens the enforced policy or
    touches a platform range is refused before the row exists. The node host
    writes the report rows (S10); this model only holds them.
    """

    CANDIDATE_FIELDS = (
        "mode", "company_defaults", "company_restrictions", "company_locks", "team_grants",
        "company_address_grants", "company_address_restrictions", "company_address_locks",
        "team_address_grants",
    )
    END_FIELDS = frozenset({"state", "ended_at", "ended_by", "enforced_revision", "report"})
    MAX_REPORT_BYTES = 256 * 1024

    class State(models.TextChoices):
        OBSERVING = "observing", "Observing"
        ENFORCED = "enforced", "Enforced"
        WITHDRAWN = "withdrawn", "Withdrawn"
        EXPIRED = "expired", "Expired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="network_policy_observations"
    )
    candidate = models.JSONField(default=dict)
    candidate_digest = models.CharField(max_length=64, db_index=True)
    base_revision = models.PositiveBigIntegerField()
    delta_counts = models.JSONField(default=dict)
    state = models.CharField(max_length=16, choices=State, default=State.OBSERVING)
    started_by = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="started_network_observations"
    )
    started_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = models.ForeignKey(
        Membership, null=True, blank=True, on_delete=models.PROTECT,
        related_name="ended_network_observations",
    )
    enforced_revision = models.ForeignKey(
        HostnamePolicyDocument, null=True, blank=True, on_delete=models.PROTECT,
        related_name="network_observations",
    )
    report = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ("organization_id", "started_at")
        constraints = [
            models.UniqueConstraint(
                fields=("organization",),
                condition=models.Q(state="observing"),
                name="one_observing_network_candidate_per_org",
            )
        ]

    def clean(self):
        from hashlib import sha256
        from workspaces.service_rpc import canonical
        from workspaces.hostname_policy import FINDING_CLASSES, WIDENING_CLASSES
        from ..address_policy import _address_rules, _team_address_grants
        from ..hostname_policy import _hostnames, _team_grants
        candidate = self.candidate
        if type(candidate) is not dict or set(candidate) != set(self.CANDIDATE_FIELDS):
            raise ValidationError("An observed candidate needs every network policy field.")
        if candidate["mode"] not in HostnamePolicyDocument.Mode.values:
            raise ValidationError("Unknown hostname egress mode.")
        if self.organization_id:
            _hostnames(candidate["company_defaults"], "Company defaults")
            _hostnames(candidate["company_restrictions"], "Company restrictions")
            _hostnames(candidate["company_locks"], "Company locks")
            _team_grants(self.organization, candidate["team_grants"])
            _address_rules(candidate["company_address_grants"], "Company address grants")
            _address_rules(candidate["company_address_restrictions"], "Company address restrictions")
            _address_rules(candidate["company_address_locks"], "Company address locks")
            _team_address_grants(self.organization, candidate["team_address_grants"])
        if self.candidate_digest != sha256(canonical(candidate).encode("ascii")).hexdigest():
            raise ValidationError("The candidate digest does not match the candidate.")
        counts = self.delta_counts
        if (type(counts) is not dict or set(counts) != set(FINDING_CLASSES)
                or any(type(value) is not int or value < 0 for value in counts.values())):
            raise ValidationError("Observation delta counts are invalid.")
        if any(counts[cls] for cls in WIDENING_CLASSES):
            raise ValidationError("A candidate that widens policy cannot be observed.")
        if counts["platform-adjacent"]:
            raise ValidationError("A candidate that overlaps a platform range cannot be observed.")
        if self.started_at and self.expires_at and self.expires_at <= self.started_at:
            raise ValidationError("Observation expiry must follow its start.")
        if (self.state == self.State.OBSERVING) != (self.ended_at is None):
            raise ValidationError("An ended observation records when it ended.")
        if (self.enforced_revision_id is not None) != (self.state == self.State.ENFORCED):
            raise ValidationError("Only an enforced observation names its revision.")
        if type(self.report) is not dict or len(canonical(self.report)) > self.MAX_REPORT_BYTES:
            raise ValidationError("Observation report is invalid.")
        for member, label in ((self.started_by if self.started_by_id else None, "actor"),
                              (self.ended_by if self.ended_by_id else None, "ending actor")):
            if (member is not None and self.organization_id
                    and (str(member.organization_id) != str(self.organization_id)
                         or member.status != Membership.Status.ACTIVE
                         or not member.has_any_role({
                             Membership.Role.NETWORK_ADMIN,
                             Membership.Role.SECURITY_ADMIN,
                         }))):
                raise ValidationError(f"Network observation {label} must be an active tenant administrator.")
        if (self.enforced_revision_id and self.organization_id
                and str(self.enforced_revision.organization_id) != str(self.organization_id)):
            raise ValidationError("Network observation revision crosses tenants.")

    def save(self, *args, **kwargs):
        if self.pk:
            existing = type(self).objects.filter(pk=self.pk).first()
            if existing is not None:
                fixed = [field.attname for field in self._meta.concrete_fields
                         if field.name not in self.END_FIELDS]
                if any(getattr(existing, name) != getattr(self, name) for name in fixed):
                    raise ValidationError("Network observations change only when they end.")
                if existing.state != self.State.OBSERVING or self.state == self.State.OBSERVING:
                    raise ValidationError("An ended network observation is immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class EgressAccessRequest(models.Model):
    """One bot's request for network access it was denied (ADR 0120).

    The row is a workflow record, never a policy change: approval creates the
    same group grant an administrator could have written by hand, through the
    single hostname policy save path. A row is created pending and moves once
    to approved, rejected, or expired; nothing else about it ever changes.
    """

    class Kind(models.TextChoices):
        HOSTNAME = "hostname", "Hostname"
        ADDRESS = "address", "Address"

    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"
        EXPIRED = "expired", "Expired"

    MAX_REASON_BYTES = 512
    MAX_NOTE = 200
    MAX_CANDIDATE_TEAMS = 128
    TRANSITION_FIELDS = frozenset({"state", "note", "decided_at", "decided_by_id", "granted_revision", "team_id"})

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="egress_requests")
    subject = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="egress_requests")
    team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.PROTECT, related_name="egress_requests")
    candidate_teams = models.JSONField(default=list, blank=True)
    bot = models.UUIDField()
    run = models.UUIDField()
    policy_revision = models.PositiveBigIntegerField()
    kind = models.CharField(max_length=16, choices=Kind)
    destination = models.CharField(max_length=320)
    rule = models.JSONField(default=dict)
    reason = models.TextField(blank=True)
    state = models.CharField(max_length=16, choices=State, default=State.PENDING)
    note = models.CharField(max_length=MAX_NOTE, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.ForeignKey(
        Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="decided_egress_requests")
    granted_revision = models.PositiveBigIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("subject", "destination"),
                condition=models.Q(state="pending"),
                name="one_pending_egress_request_per_destination",
            )
        ]
        indexes = [
            models.Index(fields=("organization", "state"), name="egress_request_org_state"),
            models.Index(fields=("subject", "state"), name="egress_request_subject_state"),
            models.Index(fields=("state", "expires_at"), name="egress_request_state_expiry"),
        ]
        ordering = ("-created_at", "id")

    def clean(self):
        from ..egress_requests import check_rule
        if self.subject_id and self.organization_id and str(self.subject.organization_id) != str(self.organization_id):
            raise ValidationError("Egress request crosses tenants.")
        if self.team_id and self.organization_id and str(self.team.organization_id) != str(self.organization_id):
            raise ValidationError("Egress request group crosses tenants.")
        if (self.decided_by_id and self.organization_id
                and str(self.decided_by.organization_id) != str(self.organization_id)):
            raise ValidationError("Egress request decider crosses tenants.")
        if (not isinstance(self.candidate_teams, list) or len(self.candidate_teams) > self.MAX_CANDIDATE_TEAMS
                or any(not isinstance(item, str) or not _is_uuid(item) for item in self.candidate_teams)):
            raise ValidationError("Egress request candidate groups are invalid.")
        if self.team_id and str(self.team_id) not in self.candidate_teams:
            raise ValidationError("Egress request group is not a candidate.")
        if not isinstance(self.reason, str) or len(self.reason.encode("utf-8")) > self.MAX_REASON_BYTES:
            raise ValidationError("Egress request reason is too long.")
        if not isinstance(self.note, str) or len(self.note) > self.MAX_NOTE:
            raise ValidationError("Egress request note is too long.")
        check_rule(self.kind, self.destination, self.rule)
        decided = self.state != self.State.PENDING
        if decided != (self.decided_at is not None):
            raise ValidationError("Egress request decision time does not match its state.")
        if self.state in (self.State.APPROVED, self.State.REJECTED) and not self.decided_by_id:
            raise ValidationError("Egress request decision requires a decider.")
        if self.state == self.State.APPROVED and (self.granted_revision is None or not self.team_id):
            raise ValidationError("Egress request approval requires a group and a granted revision.")
        if self.state != self.State.APPROVED and self.granted_revision is not None:
            raise ValidationError("Only an approved egress request carries a granted revision.")

    def save(self, *args, **kwargs):
        current = type(self).objects.filter(pk=self.pk).values().first() if self.pk else None
        if current is not None:
            if current["state"] != self.State.PENDING or self.state == self.State.PENDING:
                raise ValidationError("An egress request moves once from pending to a decision.")
            for field in self._meta.concrete_fields:
                name = field.attname
                if name not in self.TRANSITION_FIELDS and str(current[name]) != str(getattr(self, name)):
                    raise ValidationError("Egress request fields other than its decision are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class RegulatedProfileRevision(models.Model):
    """Immutable company security settings and historical regulated revisions.

    ADR 0163 stores ordinary controls in ``controls``. Null identifies a
    legacy row. State and option columns remain for compatible readers.
    Applied profiles are separate references, not runtime predicates.
    """

    class State(models.TextChoices):
        ON = "on", "On"
        # Before slice 10 (2026-10-13) an off request kept the restriction; such a row still restricts.
        OFF_REQUESTED = "off-requested", "Off requested"
        OFF = "off", "Off"

    class ConnectorWrites(models.TextChoices):
        ALLOWED = "allowed", "Allowed under normal approval rules"
        APPROVAL = "approval", "Approval-only"
        OFF = "off", "Off"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="regulated_profiles")
    revision = models.PositiveBigIntegerField()
    state = models.CharField(max_length=16, choices=State)

    # ADR 0163: ordinary settings; null identifies a historical overlay row.
    controls = models.JSONField(null=True, blank=True)
    # Item options of the profile (ADR 0157 decision 4 and the 2026-10-13 options amendment).
    automated_review = models.BooleanField(default=False)
    connector_writes = models.CharField(max_length=16, choices=ConnectorWrites, default=ConnectorWrites.APPROVAL)
    browser = models.BooleanField(default=False)
    desktop = models.BooleanField(default=False)
    # Decision 5: company network tunnels stay on only as a recorded exception.
    tunnels = models.BooleanField(default=False)
    reason = models.CharField(max_length=500)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("organization", "revision"), name="one_regulated_profile_revision_per_org")]
        ordering = ("organization_id", "revision")

    def clean(self):
        if self.created_by_id and self.organization_id and self.created_by.organization_id != self.organization_id:
            raise ValidationError("Regulated profile actor crosses tenants.")


class SecurityProfileApplication(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    settings_revision = models.PositiveBigIntegerField()
    document = models.JSONField()
    applied_by = models.ForeignKey(Membership, on_delete=models.PROTECT)
    applied_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-applied_at', '-id')
        constraints = [models.UniqueConstraint(fields=('organization', 'settings_revision'),
                                               name='one_security_profile_per_settings_revision')]


class RegulatedProfileComputer(models.Model):
    """ADR 0157 decision 2 (option C): a company computer listed when restricting
    controls turned on; confirmed once seen stopped, suspended, or deleted."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    profile_revision = models.PositiveBigIntegerField()
    workspace_id = models.UUIDField()
    subject = models.ForeignKey(Membership, on_delete=models.PROTECT)
    scheduled_for = models.DateTimeField(null=True, blank=True)
    scheduled_by = models.ForeignKey(Membership, on_delete=models.PROTECT, null=True, blank=True,
                                     related_name="+")
    requested_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("organization", "profile_revision", "workspace_id"), name="one_regulated_restart_per_computer")]
        ordering = ("organization_id", "created_at", "id")


class ConnectorReadOnlyAttestation(models.Model):
    """ADR 0157: a security administrator's attestation that one MCP connector
    revision's enabled tools only read. The platform cannot verify it."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    label = models.CharField(max_length=32)
    revision = models.PositiveBigIntegerField()
    attested_by = models.ForeignKey(Membership, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("organization", "label", "revision"), name="one_read_only_attestation_per_connector_revision")]


class GroupDeviceFilePolicy(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    team = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="device_file_policies")
    revision = models.PositiveBigIntegerField()
    read_enabled = models.BooleanField()
    create_enabled = models.BooleanField()
    update_enabled = models.BooleanField(default=False)
    delete_enabled = models.BooleanField(default=False)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("organization", "revision"), name="one_group_device_file_revision_per_org")]
        ordering = ("organization_id", "team_id", "revision")


class GroupDeviceSshPolicy(models.Model):
    """One immutable revision of a group's setting row. The open edition writes only `apps_enabled`
    (tenancy.computer_features.save_group_access_policy); the other choices are shared schema (docs/editions.md
    decision 1) that it keeps False."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    team = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="device_ssh_policies")
    revision = models.PositiveBigIntegerField()
    ssh_enabled = models.BooleanField(default=False)
    standing_enabled = models.BooleanField(default=False)
    exec_enabled = models.BooleanField(default=False)
    route_enabled = models.BooleanField(default=False)
    route_private_enabled = models.BooleanField(default=False)
    route_standing_enabled = models.BooleanField(default=False)
    # ADR 0138: members may publish inbound workspace apps at public links.
    apps_enabled = models.BooleanField(default=False)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("organization", "revision"), name="one_group_device_ssh_revision_per_org")]
        ordering = ("organization_id", "team_id", "revision")

    # The open rules of a group setting row: one company, and a saved revision never changes. An extension that
    # adds choices to the row replaces both methods with its own rules.
    def clean(self):
        if self.team_id and self.organization_id and self.team.organization_id != self.organization_id:
            raise ValidationError("A group setting crosses companies.")
        if self.created_by_id and self.organization_id and self.created_by.organization_id != self.organization_id:
            raise ValidationError("A group setting crosses companies.")

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("A group setting revision never changes.")
        self.full_clean()
        return super().save(*args, **kwargs)


class GroupBrowserPolicy(models.Model):
    """Immutable group browser restriction setting."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    team = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="browser_policies")
    revision = models.PositiveBigIntegerField()
    enabled = models.BooleanField()
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=("organization", "revision"), name="one_group_browser_revision_per_org")]
        ordering = ("organization_id", "team_id", "revision")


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
        ordering = ("hold_id", "occurred_at", "id")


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
