import uuid

from django.conf import settings
from django.db import models

from tenancy.models import Organization


class TenantAuthority(models.Model):
    organization = models.OneToOneField(
        Organization, primary_key=True, on_delete=models.PROTECT
    )
    current_revision = models.PositiveBigIntegerField(default=0)
    pending_barrier_revision = models.PositiveBigIntegerField(null=True, blank=True)
    node_revision = models.PositiveBigIntegerField(default=0)


class AuthorityRecord(models.Model):
    class Kind(models.TextChoices):
        RESTRICTION = "restriction", "Restriction"
        MARKER = "marker", "Marker"
        STATEMENT = "statement", "Statement"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    kind = models.CharField(max_length=16, choices=Kind)
    payload = models.JSONField(default=dict)
    audit_acknowledged = models.BooleanField(default=False)
    published = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "revision"),
                name="one_authority_record_per_revision",
            )
        ]
        ordering = ("organization_id", "revision")


class SubjectPolicyPublication(models.Model):
    """Durable control-plane outbox for one exact normalized subject change."""
    class State(models.TextChoices):
        RECORDED = "recorded", "Recorded"
        PREPARED = "prepared", "Prepared"
        PUBLISHING = "publishing", "Publishing"
        FAILED = "failed", "Failed"
        UNKNOWN = "unknown", "Unknown"
        PUBLISHED = "published", "Published"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    authority_record = models.OneToOneField(
        AuthorityRecord, on_delete=models.PROTECT, related_name="subject_policy_publication"
    )
    subject = models.ForeignKey("tenancy.Membership", on_delete=models.PROTECT)
    old_policy = models.BinaryField()
    new_policy = models.BinaryField()
    old_policy_sha256 = models.CharField(max_length=64)
    new_policy_sha256 = models.CharField(max_length=64)
    prepared_candidate = models.JSONField(default=dict)
    intended_consumers = models.JSONField(default=list)
    state = models.CharField(max_length=16, choices=State, default=State.RECORDED)
    attempt_token = models.UUIDField(null=True, blank=True)
    attempt_started_at = models.DateTimeField(null=True, blank=True)
    attempt_count = models.PositiveIntegerField(default=0)
    last_error = models.CharField(max_length=200, blank=True)
    publication_event = models.UUIDField(null=True, blank=True)
    published_command_sha256 = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("authority_record__organization_id", "authority_record__revision")

class DesktopEligibility(models.Model):
    """Private durable enrollment; raw session keys never enter publications."""
    session_digest = models.CharField(max_length=64, primary_key=True)
    session_key = models.CharField(max_length=40)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    membership = models.ForeignKey('tenancy.Membership', on_delete=models.PROTECT)
    workspace = models.ForeignKey('workspaces.Workspace', on_delete=models.PROTECT)
    epoch = models.PositiveBigIntegerField()
    csrf = models.CharField(max_length=256)
    permission_ceiling = models.JSONField(default=dict)
    absolute_login_expiry = models.DateTimeField()
    session_limit = models.DateTimeField()
    validated_at = models.DateTimeField()
    valid_until = models.DateTimeField()
    revision = models.PositiveBigIntegerField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=40, blank=True)
    # ADR 0053: an eligibility that stands for a schedule, not a login. Its
    # session key is empty and its sources are the schedule authority's.
    schedule = models.ForeignKey('ScheduleAuthority', null=True, blank=True, on_delete=models.PROTECT,
                                 related_name='eligibilities')
    # ADR 0133: an eligibility that stands for one room turn. Its workspace row
    # is the owner's, for the permission ceiling; its published owner names the
    # turn's fresh workspace instead.
    room_turn = models.ForeignKey('RoomTurnAuthority', null=True, blank=True, on_delete=models.PROTECT,
                                  related_name='eligibilities')
    # ADR 0138 amendment: an eligibility that stands for a members-only app, so that a
    # colleague's visit starts the owner's computer while the owner is signed out.
    app_wake = models.ForeignKey('AppWakeAuthority', null=True, blank=True, on_delete=models.PROTECT,
                                 related_name='eligibilities')


class ScheduleAuthority(models.Model):
    """The standing authority a scheduled turn runs under (ADR 0053): the
    owner's, created by the schedule the bot proposed inside the owner's own
    turn, ended by cancel, the last firing, suspension, membership end or a
    permission change — never by the proposing login's end. Its eligibility
    row is published to the consumers like a login's; the digest is that of a
    private token no browser cookie can reproduce."""
    schedule = models.UUIDField(primary_key=True)
    membership = models.ForeignKey('tenancy.Membership', on_delete=models.PROTECT)
    workspace = models.ForeignKey('workspaces.Workspace', on_delete=models.PROTECT)
    conversation = models.UUIDField()
    proposer_session_digest = models.CharField(max_length=64)  # provenance, not a binding
    proposer_run = models.UUIDField()
    proposal_permission_revision = models.PositiveBigIntegerField()
    ends_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=40, blank=True)


class RoomTurnAuthority(models.Model):
    """The authority one room turn runs under (ADR 0133): the bot owner's,
    created by a room member's mention of the owner's accepted bot and ended
    when the turn is answered, fails, or the owner's standing ends. Its
    eligibility is published like a schedule's; its owner names a fresh
    workspace of its own, never the owner's computer."""
    turn = models.UUIDField(primary_key=True)
    membership = models.ForeignKey('tenancy.Membership', on_delete=models.PROTECT)
    room = models.ForeignKey('tenancy.Room', on_delete=models.PROTECT)
    room_bot = models.ForeignKey('tenancy.RoomBot', on_delete=models.PROTECT)
    asker = models.ForeignKey('tenancy.Membership', on_delete=models.PROTECT, related_name='room_turns_asked')
    # The disposable workspace the turn runs in, provisioned by the host from
    # the pinned image and deleted after the turn.
    workspace = models.UUIDField()
    ends_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=40, blank=True)


class AppWakeAuthority(models.Model):
    """The standing authority under which a colleague's visit to a members-only app starts
    the owner's stopped computer (ADR 0138 amendment of 2026-11-07). The control plane
    creates it when it issues a visit and ends it when the app stops or stops being
    members-only. It wakes the computer and holds it for the app; it starts no run. Its
    eligibility is published like a schedule's."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    app = models.ForeignKey('tenancy.InboundApp', on_delete=models.PROTECT, related_name='wake_authorities')
    membership = models.ForeignKey('tenancy.Membership', on_delete=models.PROTECT)
    workspace = models.ForeignKey('workspaces.Workspace', on_delete=models.PROTECT)
    ends_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revocation_reason = models.CharField(max_length=40, blank=True)


class DesktopEligibilityPublication(models.Model):
    """Eligibility refresh ordering is independent of permission revisions."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    eligibility = models.ForeignKey(DesktopEligibility, on_delete=models.PROTECT)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    payload = models.JSONField(default=dict)
    audit_acknowledged = models.BooleanField(default=False)
    published = models.BooleanField(default=False)
    # A renewal moves only the lease's times; the ceiling, owner and login
    # expiry are those of the last change that the audit sink accepted. It is
    # published with no record of its own, and superseded rows are removed.
    renewal = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('eligibility', 'revision'), name='one_desktop_eligibility_revision')]
        # The publishers read one company's live eligibilities. On
        # organization alone SQLite scanned 904,369 rows of one company.
        indexes = [models.Index(fields=('organization', 'eligibility'), name='desktop_elig_pub_org_elig'),
                   # publish_pending reads the few unpublished rows of a company each
                   # cycle; without this it scanned all 904,000 (iteration 852).
                   models.Index(fields=('organization', 'created_at', 'revision'), name='desktop_elig_pub_pending',
                                condition=models.Q(published=False))]


class NodeAuthorityPublication(models.Model):
    """One latest candidate for an assigned node and tenant."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    node = models.UUIDField()
    document = models.BinaryField()
    audit_event = models.UUIDField()
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=('organization', 'node'), name='one_node_document_per_org')]


class AuthorityChange(models.Model):
    """Committed source changes, including a NULL tenant for global changes.

    No foreign key: deletion of a company must retain its invalidation record.
    Source triggers append rows in the source transaction.
    """
    id = models.BigAutoField(primary_key=True)
    tenant = models.UUIDField(null=True)
    source = models.CharField(max_length=64)
    at = models.DateTimeField(auto_now_add=True)
