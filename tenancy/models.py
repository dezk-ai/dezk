import re
import uuid

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models.functions import Now
from django.utils import timezone


def _canonical_uuid_list(value, label, *, required=False):
    if (not isinstance(value, list) or required and not value
            or any(not isinstance(item, str) for item in value)
            or value != sorted(set(value))):
        raise ValidationError(f"{label} must be a canonical UUID list.")
    try:
        canonical = [str(uuid.UUID(item)) for item in value]
    except ValueError as exc:
        raise ValidationError(f"{label} must be a canonical UUID list.") from exc
    if canonical != value:
        raise ValidationError(f"{label} must be a canonical UUID list.")
    return value


class ControlPlaneDatabaseIdentity(models.Model):
    """Operator-bound database copy identity; never tenant authorization."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    identity = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name='one_control_plane_database_identity')]


class ComputerAuthorityWatermark(models.Model):
    """Local source position; never sufficient evidence of current authority."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    archive = models.UUIDField(editable=False)
    specification_sha256 = models.CharField(max_length=64, editable=False)
    revision = models.PositiveBigIntegerField(default=0, editable=False)

    class Meta:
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
        constraints = [
            models.UniqueConstraint(fields=('kind', 'subject'), name='unique_computer_authority_scope'),
            models.CheckConstraint(condition=models.Q(kind__in=('company', 'account')), name='known_computer_authority_scope'),
        ]


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # ADR 0071: the IANA zone the person's times are in. The page reports the
    # browser's zone at each chat authorization; empty means unknown, and the
    # runtime then falls back to the host's zone as it always did.
    timezone = models.CharField(max_length=64, blank=True, default="")


# ADR 0139: the closed computer size catalog a company administrator assigns.
class ComputerSize(models.TextChoices):
    SMALL = "small", "Small"
    MEDIUM = "medium", "Medium"
    LARGE = "large", "Large"


class Organization(models.Model):
    class WorkspaceProfile(models.TextChoices):
        BASELINE = "baseline", "Baseline"
        LOCKDOWN = "lockdown", "Lockdown"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=80, unique=True)
    authority_epoch = models.UUIDField(default=uuid.uuid4, editable=False)
    # ADR 0149: existing companies preserve access until reviewed role cutover.
    workspace_profile = models.CharField(
        max_length=16, choices=WorkspaceProfile, default=WorkspaceProfile.BASELINE
    )
    # ADR 0098: stored sign-in policy choices (docs/editions.md decision 1).
    class SignInPolicy(models.TextChoices):
        PASSWORD_ALLOWED = "password_allowed", "Password or identity provider"
        FEDERATED_ONLY = "federated_only", "Identity provider only"

    sign_in_policy = models.CharField(
        max_length=16, choices=SignInPolicy, default=SignInPolicy.PASSWORD_ALLOWED
    )

    @property
    def sign_in_policy_label(self):
        # ADR 0245: this value is not a field choice, so it has no display name of its own. docs/editions.md: the
        # labels of the stored choices are the edition's words (``sign_in.policy_labels``, tenancy.edition_text).
        if self.sign_in_policy == SIGN_IN_PASSWORD_TOTP:
            return "Password and authenticator app"
        from .edition_text import text
        return text('sign_in.policy_labels').get(self.sign_in_policy) or self.get_sign_in_policy_display()
    # ADR 0109: a company lock ends every member's access. The open edition creates reviewed companies only.
    class Review(models.TextChoices):
        REVIEWED = "reviewed", "Reviewed"
        UNREVIEWED = "unreviewed", "Unreviewed"

    locked_at = models.DateTimeField(null=True, blank=True)
    locked_by = models.CharField(max_length=150, blank=True)
    lock_reason = models.CharField(max_length=500, blank=True)
    # ADR 0283: an operator deleted the locked company; the row stays so references resolve as not found.
    deleted_at = models.DateTimeField(null=True, blank=True)
    # ADR 0283 slice 2: when the operator step deleted the company's content-service rows.
    content_erased_at = models.DateTimeField(null=True, blank=True)
    review_state = models.CharField(max_length=16, choices=Review, default=Review.REVIEWED)
    # ADR 0139: the size of every member computer without its own size.
    default_computer_size = models.CharField(max_length=16, choices=ComputerSize, default=ComputerSize.SMALL)
    # ADR 0178: whether activity viewers see people's presence; bot activity stays on.
    activity_presence = models.BooleanField(default=True)
    # ADR 0178: how many days of bot runs the activity view keeps.
    activity_retention_days = models.PositiveSmallIntegerField(default=7)
    # ADR 0229: shared schema; an extension's retention run reads it. The open expiry run does not read it.
    conversation_expiry_on = models.BooleanField(default=False, db_default=False)
    # ADR 0243 section 4: the agents whose turns begin with no computer.
    deferred_turn_bots = models.JSONField(default=list, db_default=models.Value([], models.JSONField()), blank=True)
    # docs/editions.md owner decision of 2026-11-25: the company's own model prices in the open edition,
    # {model name: {"input", "output", "cache_read", "cache_write"}} in micro-USD per million tokens, and the
    # revision of the last change (0 for none) (tenancy/company_prices.py).
    model_prices = models.JSONField(default=dict, db_default=models.Value({}, models.JSONField()), blank=True)
    model_prices_revision = models.PositiveIntegerField(default=0, db_default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        permissions = [
            ("change_workspace_profile", "Can change workspace policy profile"),
        ]

    def __str__(self):
        return self.name


INVITATION_ROLE_SET = 'role_set'


class MembershipQuerySet(models.QuerySet):
    def create(self, *, role=None, roles=None, **kwargs):
        """Create a membership and its role rows in one transaction.

        `role` names one role and `roles` a list of roles; a membership has no
        scalar role column. With neither, the membership gets the Member role.
        An explicit empty `roles` creates no role row, so the member holds no role."""
        if role is not None and roles is not None:
            raise ValueError('Give role or roles, not both.')
        names = [role] if role is not None else (['member'] if roles is None else list(roles))
        if names:
            from .roles import checked_roles
            names = checked_roles(sorted(set(names)))
        with transaction.atomic(using=self.db):
            member = super().create(**kwargs)
            MembershipRole.objects.using(self.db).bulk_create(
                [MembershipRole(membership=member, role=name) for name in names])
        return member


class Membership(models.Model):
    objects = MembershipQuerySet.as_manager()

    class Role(models.TextChoices):
        MEMBER = "member", "Member"
        HOLD_OWNER = "hold_owner", "Incident hold owner"
        SECURITY_ADMIN = "security_admin", "Security administrator"
        COMPANY_ADMIN = "company_admin", "Company administrator"
        BILLING_ADMIN = "billing_admin", "Billing administrator"
        AUDITOR = "auditor", "Auditor"
        NETWORK_ADMIN = "network_admin", "Network administrator"
        COMPANY_OWNER = "company_owner", "Company owner"
        ACTIVITY_VIEWER = "activity_viewer", "Activity viewer"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        SUSPENDED = "suspended", "Suspended"
        # Never resolves as an ordinary membership; the open edition creates none.
        SETUP = "setup", "Setup"
        # ADR 0104: resolves as nothing; the open edition creates none.
        PROVISIONED = "provisioned", "Provisioned"
        # ADR 0150: deleted from a suspension; the computer is freed and the
        # membership never resolves or reactivates. Name, email, and records stay.
        DELETED = "deleted", "Deleted"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    user = models.ForeignKey(User, on_delete=models.PROTECT)
    role_revision = models.PositiveBigIntegerField(default=0)
    status = models.CharField(max_length=16, choices=Status, default=Status.ACTIVE)
    can_publish_network_scripts = models.BooleanField(default=False)
    network_publish_revision = models.PositiveBigIntegerField(default=0)
    setup_expires_at = models.DateTimeField(null=True, blank=True)
    # ADR 0104: shared-schema directory fields (docs/editions.md decision 1).
    scim_external_id = models.CharField(max_length=255, blank=True)
    scim_user_name = models.CharField(max_length=320, blank=True)
    scim_suspended = models.BooleanField(default=False)
    scim_departed_at = models.DateTimeField(null=True, blank=True)
    # ADR 0150: when the membership became deleted.
    deleted_at = models.DateTimeField(null=True, blank=True)
    # When the content service finished removing this deleted member's turns.
    content_erased_at = models.DateTimeField(null=True, blank=True)
    # When the publisher retired the member's conversation key, after their content erase.
    conversation_key_retired_at = models.DateTimeField(null=True, blank=True)
    appearance_theme = models.CharField(max_length=16, default="graphite")
    appearance_layout = models.CharField(max_length=16, default="workspace")
    # ADR 0139: this member's computer size; empty follows the company default.
    computer_size = models.CharField(max_length=16, choices=ComputerSize, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # ADR 0150: a deleted membership stays as a record; a person who
            # returns gets a new membership beside it.
            models.UniqueConstraint(
                fields=("organization", "user"), condition=~models.Q(status="deleted"),
                name="one_live_membership_per_user_org"
            )
        ]

    def __str__(self):
        return f"{self.organization.slug}:{self.user.username}"

    @property
    def assigned_roles(self):
        from .roles import assigned_roles
        return assigned_roles(self)

    def has_any_role(self, roles):
        from .roles import has_any_role
        return has_any_role(self, roles)

    def has_role(self, role):
        return self.has_any_role((role,))

    def has_capability(self, capability, *, acting=False):
        from .capabilities import has_capability
        return has_capability(self, capability, acting=acting)

    def get_role_display(self):
        labels = dict(self.Role.choices)
        return ', '.join(labels[role] for role in self.assigned_roles) or 'Unavailable roles'


class MembershipRole(models.Model):
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name='role_assignments')
    role = models.CharField(max_length=32, choices=Membership.Role)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('membership','role'), name='one_role_assignment_per_member'),
            models.CheckConstraint(condition=models.Q(role__in=('member','hold_owner','security_admin','billing_admin','auditor','network_admin','company_owner','company_admin','activity_viewer')),name='membership_role_known')]


class ModelAccessPolicy(models.Model):
    """Immutable company security ceiling for model identifiers and origins."""
    id = models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name='model_access_policies')
    revision = models.PositiveBigIntegerField()
    allowed_models = models.JSONField(null=True, blank=True, default=None)
    allowed_origins = models.JSONField(null=True, blank=True, default=None)
    # ADR 0200: empty on the system's drop of a removed built-in model name.
    created_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('organization','revision'),name='one_model_access_revision_per_company')]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('Model access policies are immutable.')
        # ADR 0200: only the system's drop of a removed built-in name writes a row without an actor.
        if self.created_by_id is not None and self.created_by.organization_id != self.organization_id:
            raise ValidationError('Model access policy actor crosses companies.')
        kwargs['force_insert'] = True
        super().save(*args, **kwargs)


class MembershipRoleChange(models.Model):
    id = models.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name='role_changes')
    actor = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name='role_changes_made')
    previous = models.JSONField()
    current = models.JSONField()
    revision = models.PositiveBigIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints=[models.UniqueConstraint(fields=('membership','revision'),name='one_role_change_per_revision')]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Role changes are immutable.')
        super().save(*args, **kwargs)


class CohortInvitation(models.Model):
    """One tenant-bound invitation (ADR 0059)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="pilot_invitations"
    )
    email = models.EmailField(max_length=254)
    token_sha256 = models.CharField(max_length=64, unique=True, editable=False)
    invited_by = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="issued_pilot_invitations"
    )
    expires_at = models.DateTimeField()
    # ADR 0082: the role the inviter chose; the accepted membership takes it.
    # 'role_set' marks an invitation whose roles are in `roles`.
    role = models.CharField(max_length=32, choices=[*Membership.Role.choices, (INVITATION_ROLE_SET, 'Multiple roles')],
                            default=Membership.Role.MEMBER)
    roles = models.JSONField(default=list)
    groups = models.JSONField(default=list)
    issued_role_revision = models.PositiveBigIntegerField(null=True,blank=True)
    owner_setup = models.BooleanField(default=False)
    # The administrator chose password and authenticator sign-in for this invitee.
    password_sign_in = models.BooleanField(default=False, db_default=False)
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.PROTECT,
        related_name="accepted_pilot_invitations",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "created_at", "id")
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(accepted_at__isnull=True, accepted_by__isnull=True)
                    | models.Q(accepted_at__isnull=False, accepted_by__isnull=False)
                ),
                name="pilot_invitation_acceptance_is_complete",
            )
        ]



class ActivitySettingChange(models.Model):
    """One immutable record of a security administrator changing a company
    activity setting (ADR 0178): presence on or off, or the run retention."""

    class Setting(models.TextChoices):
        PRESENCE = "presence", "Presence"
        RETENTION = "retention", "Run retention"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="activity_setting_changes")
    actor = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="activity_setting_changes_made")
    setting = models.CharField(max_length=16, choices=Setting)
    previous = models.CharField(max_length=16)
    current = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "created_at", "id")

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Activity setting changes are immutable.")
        super().save(*args, **kwargs)


class ComputerSizeChange(models.Model):
    """One immutable record of a security administrator changing the company's
    default computer size or one member's size (ADR 0139). An empty member size
    means the member follows the company default."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="computer_size_changes")
    # None for the company default.
    membership = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="computer_size_changes")
    actor = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="computer_size_changes_made")
    previous = models.CharField(max_length=16, blank=True)
    current = models.CharField(max_length=16, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "created_at", "id")

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Computer size changes are immutable.")
        super().save(*args, **kwargs)


class SpendCapPolicy(models.Model):
    """ADR 0148: immutable policy revision. Shared schema (docs/editions.md decision 1): the open edition keeps this table
    empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="spend_cap_policies")
    revision = models.PositiveBigIntegerField()
    organization_monthly = models.BigIntegerField(null=True, blank=True)
    default_monthly = models.BigIntegerField(null=True, blank=True)
    default_weekly = models.BigIntegerField(null=True, blank=True)
    default_daily = models.BigIntegerField(null=True, blank=True)
    members = models.JSONField(default=dict, blank=True)
    rates = models.JSONField(default=dict, blank=True)
    reason = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="spend_cap_policies")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "revision")
        constraints = [models.UniqueConstraint(fields=("organization", "revision"),
                                               name="spend_cap_policy_revision_unique")]


class Room(models.Model):
    """A tenant bot room (ADR 0133): members of one company talk with each other
    and with bots that other members own. A room identifier is not
    authorization; a room in another company, or an invitation-only room the
    viewer is not in, appears not to exist."""

    class Visibility(models.TextChoices):
        COMPANY = "company", "Anyone in the company may join"
        INVITATION = "invitation", "Invitation only"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="rooms")
    name = models.CharField(max_length=64)
    visibility = models.CharField(max_length=16, choices=Visibility, default=Visibility.COMPANY)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="rooms_created")
    # Room instructions apply to every bot turn in the room, after the platform
    # statement and the bot's own instructions. Each edit is a new version.
    instructions = models.TextField(blank=True, max_length=4000)
    members_edit_instructions = models.BooleanField(default=False)
    instructions_version = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    # ADR 0133, 2026-10-11: a deleted room is gone for every reader. The row,
    # its membership history, and its posts stay; its name is free.
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="rooms_deleted")

    class Meta:
        ordering = ("organization_id", "created_at", "id")
        constraints = [models.UniqueConstraint(fields=("organization", "name"), condition=models.Q(deleted_at=None),
                                               name="room_name_unique_per_company")]


class RoomMember(models.Model):
    """One member's time in a room. History follows membership, so the join and
    leave times are kept; a member who rejoins gets a new row."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="members")
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="room_memberships")
    # None when the member joined a company-visible room themself.
    added_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="room_members_added")
    joined_at = models.DateTimeField(auto_now_add=True)
    left_at = models.DateTimeField(null=True, blank=True)
    # The room creator who removed this member; None when the member left themself.
    removed_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="room_members_removed")

    class Meta:
        ordering = ("room_id", "joined_at", "id")
        constraints = [models.UniqueConstraint(fields=("room", "membership"), condition=models.Q(left_at=None),
                                               name="room_member_current_once")]


class RoomBot(models.Model):
    """A bot's participation in a room. An invitation names the bot's owner and
    is only a request; the owner accepts it naming one of their bots, which the
    content service checks at each room turn. The owner may remove the bot at
    any time; its earlier posts keep their recorded audience."""

    class State(models.TextChoices):
        INVITED = "invited", "Invited"
        ACCEPTED = "accepted", "Accepted"
        DECLINED = "declined", "Declined"
        REMOVED = "removed", "Removed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    room = models.ForeignKey(Room, on_delete=models.PROTECT, related_name="bots")
    owner = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="room_bots")
    invited_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="room_bots_invited")
    # The content service's bot identifier; set when the owner accepts.
    bot = models.UUIDField(null=True, blank=True)
    state = models.CharField(max_length=16, choices=State, default=State.INVITED)
    # The room profile the owner set (ADR 0133): the connector services, by
    # family name, the bot may read from in this room. Empty, the bot answers
    # only from the room conversation and its answers post at once; with any
    # source, every answer waits for the owner's review. Each change is a new version.
    profile = models.JSONField(default=list, blank=True)
    profile_version = models.PositiveIntegerField(default=0)
    invited_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("room_id", "invited_at", "id")


class MembershipChange(models.Model):
    """One immutable record of a security administrator changing a membership's
    role or status from the People tab (ADR 0082): who, what, from, to."""

    class Field(models.TextChoices):
        ROLE = "role", "Role"
        STATUS = "status", "Status"
        NETWORK_SCRIPTS = "network_scripts", "Network script publishing"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="membership_changes")
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="changes")
    actor = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="membership_changes_made")
    field = models.CharField(max_length=16, choices=Field)
    previous = models.CharField(max_length=32)
    current = models.CharField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "created_at", "id")

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Membership changes are immutable.")
        super().save(*args, **kwargs)

class FederatedIdentity(models.Model):
    """A trusted external subject binding without the provider's raw subject."""

    class Provider(models.TextChoices):
        GOOGLE = "google", "Google"
        OIDC = "oidc", "Organization OpenID Connect"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        User, on_delete=models.PROTECT, related_name="federated_identities"
    )
    provider = models.CharField(max_length=32, choices=Provider)
    issuer = models.CharField(max_length=255)
    subject_sha256 = models.CharField(max_length=64)
    email_at_link = models.EmailField(max_length=254)
    linked_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("provider", "issuer", "subject_sha256"),
                name="one_user_per_federated_subject",
            ),
            models.UniqueConstraint(
                fields=("user", "provider", "issuer"),
                name="one_federated_issuer_identity_per_user",
            ),
            models.UniqueConstraint(
                fields=("provider", "issuer", "email_at_link"),
                name="one_federated_subject_per_provider_email",
            ),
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


LABEL_CHARACTERS = re.compile(r'[^A-Za-z0-9._-]')


def connection_label(value):
    """A connection's name as a tool-name segment: the local part of an address
    keeps its letters, digits, dots, dashes and underscores; anything else is
    a dash; at most 63 characters (``connector_tools.ACCOUNT_LABEL``)."""
    local = value.split('@', 1)[0] if '@' in value else value
    label = LABEL_CHARACTERS.sub('-', local).strip('.-') or 'connection'
    return label[:63]


class ConnectorGrant(models.Model):
    """One delegated connector grant per subject and provider under ADR 0035.

    The control plane holds the key handle and descriptive fields only.
    The token secret lives in the key store and never in this database.
    """

    class Provider(models.TextChoices):
        GOOGLE = "google", "Google Workspace"
        # The removed built-in GitLab adapter's grants (ADR 0128): kept so
        # stored rows still load; no turn resolves them.
        GITLAB = "gitlab", "GitLab"
        # A provider value of the shared schema, stored with `offered` False, so that it never reaches a run, a
        # tool count or a member's connection list.
        GOOGLE_ADMIN = "google-admin", "Google Workspace admin audit"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        REVOKING = "revoking", "Revoking"
        REVOKED = "revoked", "Revoked"

    class ProviderRevocation(models.TextChoices):
        NONE = "", "Not requested"
        CONFIRMED = "confirmed", "Confirmed by the provider"
        FAILED = "failed", "Provider revocation failed"
        UNSUPPORTED = "unsupported", "Provider did not recognise the grant"
        REQUESTED = "requested", "Provider revocation requested"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    subject = models.ForeignKey(Membership, on_delete=models.PROTECT)
    provider = models.CharField(max_length=32, choices=Provider, default=Provider.GOOGLE)
    handle = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    grant_version = models.PositiveBigIntegerField(default=1)
    scopes = models.JSONField(default=list)

    @property
    def connection_label(self):
        """The name this connection carries: the member's label, or the
        account's local part, made a closed tool-name segment."""
        # An MCP grant carries the server's label as its provider and often no
        # account; that label names it.
        return connection_label(self.label or self.account or self.provider)

    account = models.CharField(max_length=320, blank=True)
    # ADR 0242: shared-schema external tenant ID; blank unless set by a provider extension.
    external_tenant = models.CharField(max_length=36, blank=True, db_default="")
    # ADR 0082: the member's name for this connection ("work", "personal");
    # the bot's tools carry it when the member has several connections to
    # the provider. Blank means the account's local part.
    label = models.CharField(max_length=63, blank=True)
    # ADR 0082: a connection the member keeps but does not offer to bots this
    # turn (the round's tool bound holds so many); revocation is separate.
    offered = models.BooleanField(default=True)
    # ADR 0264: the member signed in at the provider. False is a pasted token or an older grant.
    signed_in = models.BooleanField(default=False, db_default=False)
    status = models.CharField(max_length=16, choices=Status, default=Status.ACTIVE)
    provider_revocation = models.CharField(max_length=16, choices=ProviderRevocation, default=ProviderRevocation.NONE, blank=True)
    granted_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    def get_provider_display(self):
        """The provider's name for people. An extension names a provider that is a constant, not a choice,
        with the text ``connectors.provider_names`` (tenancy.edition_text)."""
        from .edition_text import text
        return text('connectors.provider_names').get(self.provider) or dict(self.Provider.choices).get(
            self.provider, self.provider)

    class Meta:
        ordering = ("subject_id", "provider", "-granted_at")

    def __str__(self):
        return f"{self.subject}:{self.provider}:{self.status}"


class ConnectorTokenCandidate(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    grant = models.OneToOneField(ConnectorGrant, on_delete=models.PROTECT)
    session_digest = models.CharField(max_length=64)
    connector_revision = models.PositiveBigIntegerField()
    configuration_digest = models.CharField(max_length=64)
    expires_at = models.DateTimeField()
    job = models.UUIDField(null=True, blank=True)
    replaces = models.ForeignKey(ConnectorGrant, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name='replacement_candidates')
    state = models.CharField(max_length=16, default='prepared', choices=[
        ('prepared', 'Prepared'), ('verifying', 'Verifying'),
        ('connected', 'Connected'), ('discarded', 'Discarded')])
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=['state', 'expires_at'], name='connector_candidate_expiry')]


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


class Team(models.Model):
    """One tenant-owned policy team."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="policy_teams"
    )
    name = models.CharField(max_length=200)
    revision = models.PositiveBigIntegerField()
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "name"), name="one_policy_team_name_per_org"
            )
        ]
        ordering = ("organization_id", "name", "id")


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
        from .address_policy import _address_rules, _team_address_grants
        from .hostname_policy import _delta_counts, _hostnames, _team_grants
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
        from .address_policy import _address_rules, _team_address_grants
        from .hostname_policy import _hostnames, _team_grants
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


class ModelProviderKey(models.Model):
    """One tenant's model-provider API key registration under ADR 0045 and ADR 0070.

    The control plane holds the key handle and descriptive fields only.
    The key bytes go to the model-provider key store once, over the
    registering administrator's authenticated request, and never come back.
    """

    class Provider(models.TextChoices):
        ANTHROPIC = "anthropic", "Anthropic"
        OPENAI = "openai", "OpenAI-compatible"
        OPENAI_API = "openai-api", "OpenAI API"

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        RETIRING = "retiring", "Retiring (custody retire not yet confirmed)"
        RETIRED = "retired", "Retired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    provider = models.CharField(max_length=32, choices=Provider, default=Provider.ANTHROPIC)
    # ADR 0199: the named key this version belongs to; never part of the custody binding.
    named_key = models.ForeignKey("ModelKey", on_delete=models.PROTECT, related_name="versions")
    handle = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    provider_workspace = models.CharField(max_length=256)
    key_id = models.CharField(max_length=256)
    key_version = models.PositiveBigIntegerField(default=1)
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    registered_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="registered_model_keys")
    created_at = models.DateTimeField(auto_now_add=True)
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "provider", "key_version"],
                                    name="one_model_key_version_per_tenant_provider"),
        ]

    def save(self, *args, **kwargs):
        # ADR 0199: a version saved without a named key belongs to the
        # provider's default named key, as every version did before named keys.
        if self.named_key_id is None:
            self.named_key = default_model_key(self.organization, self.provider, self.registered_by)
        if self.named_key.organization_id != self.organization_id or self.named_key.provider != self.provider:
            raise ValidationError("A key version must belong to a named key of its company and provider.")
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.provider} key v{self.key_version} for {self.organization}"


def default_model_key(organization, provider, created_by=None):
    """ADR 0199: the provider's default named key, created on first use."""
    named = ModelKey.objects.filter(organization=organization, provider=provider, default=True).first()
    if named is not None:
        return named
    label = ModelProviderKey.Provider(provider).label
    taken = set(ModelKey.objects.filter(organization=organization).values_list("name", flat=True))
    name = label if label not in taken else next(f"{label} {n}" for n in range(2, 1000) if f"{label} {n}" not in taken)
    return ModelKey.objects.create(organization=organization, provider=provider, name=name,
                                   default=True, created_by=created_by)


class LiveModelKeys(models.Manager):
    """Every list, choice, count and name check sees only keys that are not deleted."""

    def get_queryset(self):
        return super().get_queryset().filter(deleted_at__isnull=True)


class ModelKey(models.Model):
    """ADR 0199: one named company model key. Its versions are ModelProviderKey
    rows; the current version is the newest active one. The name is presentation
    only. The default key of a provider serves routes that name no endpoint key.
    A deleted key keeps its row, so old revisions still
    name it; `objects` leaves it out and `all_objects` reads it for history."""

    MAX_PER_COMPANY = 64

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="model_keys")
    provider = models.CharField(max_length=32, choices=ModelProviderKey.Provider)
    name = models.CharField(max_length=64)
    default = models.BooleanField(default=False)
    created_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="created_model_keys")
    created_at = models.DateTimeField(auto_now_add=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = LiveModelKeys()
    all_objects = models.Manager()

    class Meta:
        base_manager_name = "all_objects"
        constraints = [
            # A deleted key frees its name.
            models.UniqueConstraint(fields=["organization", "name"], condition=models.Q(deleted_at__isnull=True),
                                    name="one_model_key_name_per_tenant"),
            models.UniqueConstraint(fields=["organization", "provider"], condition=models.Q(default=True),
                                    name="one_default_model_key_per_tenant_provider"),
        ]

    def __str__(self):
        return f"{self.provider} key {self.name!r} for {self.organization}"


class ModelEndpoint(models.Model):
    """One model server a tenant's bots may answer from, under ADR 0076: an
    immutable revision naming the kind, the base URL, the model and its
    bounds, and whether the endpoint is enabled. A change is a new revision
    with the same label; disabling is a revision with the flag off. The
    runtime reads the selected revision before each turn and builds the
    turn's transport from it.
    """

    class Kind(models.TextChoices):
        OLLAMA = "ollama", "Ollama"
        LLAMA_SERVER = "llama-server", "llama-server (OpenAI-compatible)"
        ANTHROPIC = "anthropic", "Anthropic Messages API"
        OPENAI = "openai", "OpenAI API or compatible server (vLLM)"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="model_endpoints")
    revision = models.PositiveBigIntegerField()
    label = models.CharField(max_length=64)
    # Presentation metadata; a name-only edit keeps this configuration revision.
    display_name = models.CharField(max_length=64, blank=True, default="")
    removed = models.BooleanField(default=False)
    kind = models.CharField(max_length=16, choices=Kind)
    # Scheme, host and port only; https, or http for a loopback or RFC 1918 host.
    base_url = models.CharField(max_length=253)
    # The model name (Ollama, Anthropic) or the model path a llama-server reports.
    model = models.CharField(max_length=512)
    context_tokens = models.PositiveIntegerField()
    max_output_tokens = models.PositiveIntegerField()
    # The ADR 0070 registered key the endpoint sends, for a kind that needs one.
    key = models.ForeignKey(ModelProviderKey, null=True, blank=True, on_delete=models.PROTECT,
                            related_name="model_endpoints")
    enabled = models.BooleanField(default=True)
    # The administrator's reasoning effort, one of workspaces.model_endpoint.EFFORTS,
    # or "" for the model family's own setting.
    effort = models.CharField(max_length=8, blank=True, default="")
    # ADR 0289: Anthropic prompt caching for this model; ignored by other kinds, which cache
    # by themselves. On unless an administrator turns it off (owner, 2026-11-15).
    prompt_cache = models.BooleanField(default=True, db_default=True)
    # ADR 0289: for a model name the family table does not list, the presentation it behaves like
    # (a key of workspaces.model_family.BEHAVES_LIKE), or "" for the neutral one.
    family = models.CharField(max_length=32, blank=True, default="", db_default="")
    # ADR 0289: whether an OpenAI-compatible or llama-server model reads the member's images. An Anthropic
    # model always does (ADR 0141); off until an administrator turns it on, because not every model can.
    reads_images = models.BooleanField(default=False, db_default=False)
    # ADR 0289: the administrator's round limit and run time (seconds) of a turn with this model, within the
    # platform bounds; 0 keeps the family's.
    round_limit = models.PositiveSmallIntegerField(default=0, db_default=0)
    run_seconds = models.PositiveSmallIntegerField(default=0, db_default=0)
    # ADR 0289: the sampling of a self-hosted model ({} keeps the family's): any of temperature, top_p, top_k,
    # min_p and presence_penalty, in the bounds of a family presentation.
    sampling = models.JSONField(default=dict, db_default=models.Value({}, models.JSONField()), blank=True)
    # ADR 0289: whether the model gets Hermes's tool-use enforcement and execution discipline. On by default,
    # as every model had them; an administrator turns them off for a model that does not need them.
    strict_tool_rules = models.BooleanField(default=True, db_default=True)
    # ADR 0289: how the model sees the skills it may read. "described" lists each with its description, as
    # every model had; "matches" lists names only and describes the few skills that match the member's message.
    class SkillList(models.TextChoices):
        DESCRIBED = "described", "Full list"
        MATCHES = "matches", "Names plus matches"
    # ADR 0290: the share of the context window, in percent (20-95), at which the host compacts a conversation;
    # 0 keeps the platform default.
    compact_at = models.PositiveSmallIntegerField(default=0, db_default=0)
    # ADR 0289 section 8: a self-hosted model gets a one-token warm-up request that ends at the member's
    # message before each turn's first round, so a server that resumes its cache from checkpoints keeps it.
    cache_warmup = models.BooleanField(default=False, db_default=False)
    # Owner, 2026-11-17: a tool turn that ends with text before half its round limit gets a host check:
    # continue, or give the final answer. For a model that stops between steps, such as Qwen 3.8.
    check_ending = models.BooleanField(default=False, db_default=False)
    # Owner, 2026-11-19: the most follow-through corrections one turn may take on this model; 0 keeps the
    # Default, no fixed limit. Qwen 3.8 re-ran a finished task after 8 or more corrections.
    correction_limit = models.PositiveSmallIntegerField(default=0, db_default=0)
    skill_list = models.CharField(max_length=16, choices=SkillList.choices, default=SkillList.DESCRIBED,
                                  db_default=SkillList.DESCRIBED)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="model_endpoints")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "revision"],
                                    name="one_model_endpoint_revision_per_tenant"),
        ]

    @property
    def name(self):
        return self.display_name or self.label

    def __str__(self):
        return f"model endpoint r{self.revision} {self.label} ({self.kind} {self.model}) for {self.organization}"


class ModelEndpointTest(models.Model):
    """One run of the Test button under ADR 0076: which endpoint revision (or
    runtime pin) was tested, the fixed outcome, what the server reported
    within the fixed fields, who asked and when. The first `reachable` test
    of an Ollama endpoint records the model digest the runtime then pins.
    """

    class Outcome(models.TextChoices):
        REACHABLE = "reachable", "Reachable, model present"
        UNREACHABLE = "unreachable", "Unreachable"
        TLS_REFUSED = "tls-refused", "TLS refused"
        MODEL_MISSING = "model-missing", "Model missing"
        DIGEST_CHANGED = "digest-changed", "Model digest changed"
        VERSION_MISMATCH = "version-mismatch", "Server version mismatch"
        KEY_REFUSED = "key-refused", "Key refused"
        UNSUPPORTED = "unsupported", "Not testable from the page"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="model_endpoint_tests")
    endpoint = models.ForeignKey(ModelEndpoint, null=True, blank=True, on_delete=models.PROTECT, related_name="tests")
    # The runtime pin tested when `endpoint` is empty ('local:<resident>', the former host pin, 'anthropic-direct').
    pin = models.CharField(max_length=160, blank=True, default="")
    outcome = models.CharField(max_length=24, choices=Outcome)
    server_version = models.CharField(max_length=64, blank=True, default="")
    model_digest = models.CharField(max_length=128, blank=True, default="")
    model_path = models.CharField(max_length=512, blank=True, default="")
    # Whether the Anthropic model refuses thinking disabled ("required"),
    # accepts it ("optional"), or the provider did not say ("").
    thinking = models.CharField(max_length=16, blank=True, default="")
    # The effort levels the provider marks supported, a comma list low to high, or "".
    efforts = models.CharField(max_length=64, blank=True, default="")
    # "responses" when the OpenAI API refused the model's tool calls on Chat Completions, or "".
    # Not written since an internal issue: every OpenAI API model outside a Chat Completions family uses the Responses API.
    api = models.CharField(max_length=16, blank=True, default="")
    # ADR 0193: a pin's target digest as the runtime reported it.
    target_digest = models.CharField(max_length=64, blank=True, default="")
    # Bounded, escaped text and closed status of the explicit prompt test.
    generation = models.JSONField(default=dict, blank=True)
    tested_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="model_endpoint_tests")
    tested_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"model endpoint test {self.outcome} for {self.endpoint or self.pin}"


class ModelEndpointTrust(models.Model):
    """ADR 0194: one declaration for an exact endpoint revision or platform pin, or its withdrawal. Shared schema
    (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="model_endpoint_trust")
    endpoint = models.ForeignKey(ModelEndpoint, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="trust_marks")
    # A platform pin (the former host pin, 'local:<resident>') and the pin target digest a Test reported.
    pin = models.CharField(max_length=160, blank=True, default="")
    pin_target_digest = models.CharField(max_length=64, blank=True, default="")
    trusted = models.BooleanField()
    evidence = models.JSONField(null=True, blank=True)
    carried_from = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # ADR 0200: empty on the system's withdrawal of a removed platform pin.
    created_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=["endpoint", "-created_at"], name="endpoint_trust_newest")]


class ConfidentialCheckPolicy(models.Model):
    """ADR 0194: one immutable revision of a company setting. Shared schema (docs/editions.md decision 1): the open edition
    keeps this table empty. `checker` is an unused column, kept so that no table rebuild drops its authority
    triggers."""

    class Setting(models.TextChoices):
        DEFAULT = "default", "Default"
        ON = "on", "On"
        OFF = "off", "Off"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="confidential_check_policies")
    revision = models.PositiveBigIntegerField()
    setting = models.CharField(max_length=8, choices=Setting)
    # The checker model: `endpoint:<id>` of a trusted endpoint revision, or '' for none.
    checker = models.CharField(max_length=200, blank=True, default="")
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("organization", "revision"),
                                               name="one_confidential_check_revision_per_company")]


class ModelSelection(models.Model):
    """One tenant's model selection under ADR 0074: an immutable revision naming
    the transport the tenant's bots answer with and, for the local transport,
    the pinned resident model, or (ADR 0076) one of the tenant's registered
    endpoints. The runtime reads the newest revision before each turn;
    `default` returns the tenant to the launcher's flags.
    """

    class Transport(models.TextChoices):
        DEFAULT = "default", "Runtime default (the launch flags)"
        LOCAL = "local", "Local resident model (Ollama on this host)"
        ANTHROPIC_DIRECT = "anthropic-direct", "Anthropic direct (the registered API key)"
        ENDPOINT = "endpoint", "A registered model endpoint"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="model_selections")
    revision = models.PositiveBigIntegerField()
    transport = models.CharField(max_length=32, choices=Transport)
    # The pinned resident name for the local transport; blank otherwise.
    local_model = models.CharField(max_length=128, blank=True, default="")
    # The registered endpoint revision for the endpoint transport; empty otherwise.
    endpoint = models.ForeignKey(ModelEndpoint, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="selections")
    # ADR 0200: empty on the system's no-model revision that replaces a removed built-in choice.
    created_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="model_selections")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "revision"],
                                    name="one_model_selection_revision_per_tenant"),
        ]

    # This method replaces the get_transport_display that Django adds for the choices (Django keeps a method of the
    # class). For a current choice it gives Django's label. For another value it gives the former label that an
    # extension gives, and else the stored value, as Django does for a value that is not a choice.
    def get_transport_display(self):
        """The choice label; an extension gives the former label of a further removed transport."""
        if self.transport not in self.Transport.values:
            from .removed_models import removed_label
            label = removed_label(self.transport)
            if label is not None:
                return label
        return self._get_FIELD_display(self._meta.get_field('transport'))

    def __str__(self):
        return f"model selection r{self.revision} ({self.transport}) for {self.organization}"


class GroupModelPolicy(models.Model):
    """One immutable group model-policy revision under ADR 0083."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="group_model_policies"
    )
    team = models.ForeignKey(
        Team, on_delete=models.PROTECT, related_name="model_policies"
    )
    revision = models.PositiveBigIntegerField()
    # Null inherits the company catalog; an empty list explicitly denies use.
    allowed_models = models.JSONField(null=True, blank=True)
    # Empty inherits the company default.
    default_model = models.CharField(max_length=256, blank=True, default="")
    # ADR 0200: empty on the system's drop of a removed built-in model name.
    created_by = models.ForeignKey(
        Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="group_model_policies"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "revision"),
                name="one_group_model_policy_revision_per_org",
            ),
        ]
        ordering = ("organization_id", "team_id", "revision")

    def clean(self):
        if self.team_id and self.organization_id and self.team.organization_id != self.organization_id:
            raise ValidationError("Group model policy crosses tenants.")
        if self.created_by_id and self.organization_id and self.created_by.organization_id != self.organization_id:
            raise ValidationError("Group model policy actor crosses tenants.")
        if self.allowed_models is not None and (
            type(self.allowed_models) is not list
            or any(not isinstance(value, str) for value in self.allowed_models)
            or self.allowed_models != sorted(set(self.allowed_models))
        ):
            raise ValidationError("Group model policy has an invalid allowlist.")
        if self.default_model and (
            self.allowed_models is not None and self.default_model not in self.allowed_models
        ):
            raise ValidationError("Group default model must be allowed by that group.")

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Group model policy revisions are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class BotModelChoice(models.Model):
    """A member's pick for one of their bots among the models their groups
    allow (ADR 0083 amendment 2026-10-11, per bot). It is a preference, never
    a grant: resolution ignores a key the member's groups no longer allow. The
    bot identifier names a bot in the member's own content store; it carries
    no authority, because a pick only applies to runs the member owns."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="bot_model_choices"
    )
    membership = models.ForeignKey(
        Membership, on_delete=models.CASCADE, related_name="bot_model_choices"
    )
    bot = models.UUIDField()
    # Empty means the group or company default.
    model_key = models.CharField(max_length=256, blank=True, default="")
    # The bot's own reasoning effort, one of the levels its model accepts;
    # empty means the model's registered setting. A level the model no longer accepts is ignored.
    effort = models.CharField(max_length=8, blank=True, default="", db_default="")
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("membership", "bot"), name="one_model_choice_per_member_bot"),
        ]

    def clean(self):
        if self.membership_id and self.organization_id and self.membership.organization_id != self.organization_id:
            raise ValidationError("Bot model choice crosses tenants.")

    def save(self, *args, **kwargs):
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
        from .egress_requests import check_rule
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


def _is_uuid(value):
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, TypeError, AttributeError):
        return False





class ReviewPolicy(models.Model):
    """One immutable automated-review revision for a company or one group (ADR 0083).

    A row without a team is the company baseline. Each entry names an action class
    and a mode; an omitted class is neutral. The effective mode is the strictest of
    the company baseline and every applicable group, so a group only raises review.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="review_policies"
    )
    team = models.ForeignKey(
        Team, null=True, blank=True, on_delete=models.PROTECT, related_name="review_policies"
    )
    revision = models.PositiveBigIntegerField()
    modes = models.JSONField(default=dict)
    created_by = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="review_policies"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "revision"),
                name="one_review_policy_revision_per_org",
            ),
        ]
        ordering = ("organization_id", "team_id", "revision")

    def clean(self):
        from workspaces.review_modes import REVIEW_CLASSES, REVIEW_MODES
        if self.team_id and self.organization_id and self.team.organization_id != self.organization_id:
            raise ValidationError("Review policy crosses tenants.")
        if self.created_by_id and self.organization_id and self.created_by.organization_id != self.organization_id:
            raise ValidationError("Review policy actor crosses tenants.")
        if (type(self.modes) is not dict or set(self.modes) - set(REVIEW_CLASSES)
                or any(value not in REVIEW_MODES for value in self.modes.values())):
            raise ValidationError("Review policy has an invalid mode.")

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Review policy revisions are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class ReviewModelSelection(models.Model):
    """One immutable revision of the company's review model (ADR 0083 amendment, 2026-10-02).

    It names one of the company's Anthropic model endpoint revisions, or none
    (`endpoint` empty), which disables automated review for the configurable
    classes. The revision is the authority record that published the change.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="review_model_selections"
    )
    revision = models.PositiveBigIntegerField()
    endpoint = models.ForeignKey(
        ModelEndpoint, null=True, blank=True, on_delete=models.PROTECT, related_name="review_selections"
    )
    created_by = models.ForeignKey(
        Membership, on_delete=models.PROTECT, related_name="review_model_selections"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "revision"),
                name="one_review_model_selection_revision_per_org",
            ),
        ]
        ordering = ("organization_id", "revision")

    def clean(self):
        if self.endpoint_id and self.organization_id and self.endpoint.organization_id != self.organization_id:
            raise ValidationError("Review model crosses tenants.")
        if self.created_by_id and self.organization_id and self.created_by.organization_id != self.organization_id:
            raise ValidationError("Review model actor crosses tenants.")

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Review model revisions are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)


class HandoffCode(models.Model):
    """One single-use browser handoff code. Only the code's digest is kept."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code_sha256 = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True


class DesktopSignInCode(HandoffCode):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    challenge = models.CharField(max_length=43)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="desktop_sign_in_codes")
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="desktop_sign_in_codes")
    redirect_uri = models.CharField(max_length=64)
    auth_method = models.CharField(max_length=16, default="password")
    auth_provider = models.ForeignKey("IdentityProvider", null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name="desktop_sign_in_codes")
    auth_provider_revision = models.PositiveBigIntegerField(null=True, blank=True)


class InstalledDevice(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        PAUSED = "paused", "Paused"
        REVOKED = "revoked", "Revoked"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="installed_devices")
    public_key = models.CharField(max_length=43, unique=True)
    label = models.CharField(max_length=80)
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    removed_at = models.DateTimeField(null=True, blank=True)


class DeviceEnrollmentCode(HandoffCode):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    public_key = models.CharField(max_length=43)
    label = models.CharField(max_length=80)
    user = models.ForeignKey(User, on_delete=models.PROTECT)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT)
    redirect_uri = models.CharField(max_length=64)
    auth_method = models.CharField(max_length=16)


class DeviceFileGrantCode(HandoffCode):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    device = models.ForeignKey(InstalledDevice, on_delete=models.PROTECT)
    label = models.CharField(max_length=80)
    access = models.CharField(max_length=8, default='read')
    user = models.ForeignKey(User, on_delete=models.PROTECT)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT)
    auth_method = models.CharField(max_length=16)
    session_digest = models.CharField(max_length=64)


class InstalledFileGrant(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        REVOKED = "revoked", "Revoked"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(InstalledDevice, on_delete=models.PROTECT, related_name="file_grants")
    label = models.CharField(max_length=80)
    access = models.CharField(max_length=8, default='read')
    session_digest = models.CharField(max_length=64)
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    revision = models.PositiveBigIntegerField(default=1)
    max_file_bytes = models.PositiveBigIntegerField(default=10_485_760)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

class DeviceCommandGrantCode(HandoffCode):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    device = models.ForeignKey(InstalledDevice, on_delete=models.PROTECT)
    access = models.CharField(max_length=2)
    user = models.ForeignKey(User, on_delete=models.PROTECT)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT)
    auth_method = models.CharField(max_length=16)


class InstalledCommandGrant(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        REVOKED = "revoked", "Revoked"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(InstalledDevice, on_delete=models.PROTECT, related_name="command_grants")
    access = models.CharField(max_length=2)
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    revision = models.PositiveBigIntegerField(default=1)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)


class DeviceRouteCode(HandoffCode):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    device = models.ForeignKey(InstalledDevice, on_delete=models.PROTECT)
    user = models.ForeignKey(User, on_delete=models.PROTECT)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT)
    auth_method = models.CharField(max_length=16)
    session_digest = models.CharField(max_length=64)
    standing = models.BooleanField(default=False)


class RoutePrivateDestination(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="route_destinations")
    hostname = models.CharField(max_length=253)
    port = models.PositiveIntegerField()
    active = models.BooleanField(default=True)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    removed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "hostname", "port"],
                                               condition=models.Q(active=True), name="one_active_route_destination")]


class RouteDestinationCode(HandoffCode):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    device = models.ForeignKey(InstalledDevice, on_delete=models.PROTECT)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT)
    destinations = models.JSONField()


class InstalledRouteDestination(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        REVOKED = "revoked", "Revoked"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    selection = models.ForeignKey("InstalledRouteSelection", on_delete=models.PROTECT, related_name="destinations")
    destination = models.ForeignKey(RoutePrivateDestination, on_delete=models.PROTECT, related_name="grants")
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)


class InstalledRouteSelection(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        REVOKED = "revoked", "Revoked"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(InstalledDevice, on_delete=models.PROTECT, related_name="route_selections")
    session_digest = models.CharField(max_length=64)
    standing = models.BooleanField(default=False)
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    revision = models.PositiveBigIntegerField(default=1)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)


class DeviceFolderRequest(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        GRANTED = "granted", "Granted"
        DECLINED = "declined", "Declined"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="device_folder_requests")
    bot = models.CharField(max_length=128)
    run = models.CharField(max_length=64)
    access = models.CharField(max_length=8)
    reason = models.CharField(max_length=200)
    suggested_name = models.CharField(max_length=80, blank=True)
    state = models.CharField(max_length=16, choices=State, default=State.PENDING)
    session_digest = models.CharField(max_length=64, blank=True)
    auth_method = models.CharField(max_length=32, blank=True)
    grant = models.OneToOneField(InstalledFileGrant, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="folder_request")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    decided_at = models.DateTimeField(null=True, blank=True)


class InboundAppRequest(models.Model):
    """A bot's request to publish an app at a public link; only its member approves it (ADR 0138)."""

    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        DECLINED = "declined", "Declined"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="inbound_app_requests")
    bot = models.CharField(max_length=128, blank=True)
    name = models.CharField(max_length=64)
    port = models.PositiveIntegerField()
    command = models.JSONField()
    cwd = models.CharField(max_length=512, blank=True)
    # The app opens only for its owner (a skill app with signing links); it is never shared.
    owner_only = models.BooleanField(default=False, db_default=False)
    state = models.CharField(max_length=16, choices=State, default=State.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    decided_at = models.DateTimeField(null=True, blank=True)


class InboundApp(models.Model):
    """An approved app at `/<tenant>/<app_id>/`; a rotation stops it and creates its successor."""

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        # The owner paused the app; it keeps its link and setup, and Resume makes it active again.
        PAUSED = "paused", "Paused"
        STOPPED = "stopped", "Stopped"

    class Visibility(models.TextChoices):
        PRIVATE = "private", "Only its owner"
        COMPANY = "company", "Company members"
        PUBLIC = "public", "Anyone with the link"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="inbound_apps")
    request = models.ForeignKey(InboundAppRequest, on_delete=models.PROTECT, null=True, blank=True,
                                related_name="apps")
    # The bot that asked for the app: a label only; the member owns the app (ADR 0138).
    bot = models.CharField(max_length=128, blank=True)
    # The link's secret part; the edge holds only its digest.
    app_id = models.CharField(max_length=22, unique=True)
    id_digest = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=64)
    port = models.PositiveIntegerField()
    command = models.JSONField()
    cwd = models.CharField(max_length=512, blank=True)
    # Copied from its request; only the `private` visibility is allowed.
    owner_only = models.BooleanField(default=False, db_default=False)
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    # ADR 0138 members-only amendment: company members only, opened in a Dezk pane, or
    # anyone with the link. An app published before the amendment stays public, and so does a
    # row that the former release inserts during an upgrade (`db_default`).
    visibility = models.CharField(max_length=16, choices=Visibility, default=Visibility.COMPANY,
                                  db_default=Visibility.PUBLIC)

    class Access(models.TextChoices):
        VIEW = "view", "Can view"
        EDIT = "edit", "Can edit"

    # ADR 0138 amendment: what a visitor who is not the owner may do. An existing app,
    # and a row that the former release inserts during an upgrade, keep full access.
    access = models.CharField(max_length=8, choices=Access, db_default=Access.EDIT)
    revision = models.PositiveBigIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    stopped_at = models.DateTimeField(null=True, blank=True)
    stopped_reason = models.CharField(max_length=32, blank=True)
    # docs/editions.md decision 2f: when the app last became public; its public link's life starts here.
    # A row that exists before the column, or that the former release inserts, starts at the upgrade (`db_default`).
    public_since = models.DateTimeField(default=timezone.now, db_default=Now())


class InboundAppShare(models.Model):
    """ADR 0138 amendment: one audience of a `company` app, the whole company (no team)
    or one group, with its access. A `company` app with no share is shared with the whole
    company at the app's own access. The edge does not know the audiences: the control plane
    lists the app, and issues each visit with the visitor's highest access among them."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    app = models.ForeignKey(InboundApp, on_delete=models.CASCADE, related_name="shares")
    team = models.ForeignKey(Team, on_delete=models.PROTECT, null=True, blank=True, related_name="app_shares")
    access = models.CharField(max_length=8, choices=InboundApp.Access)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("app", "team"), name="one_share_per_app_group"),
            models.UniqueConstraint(fields=("app",), condition=models.Q(team__isnull=True),
                                    name="one_company_share_per_app"),
        ]


class PublishedPage(models.Model):
    """ADR 0224 amendment: an interactive page that a member published at
    `/p/<page_id>/`. The platform keeps the checked package: the source, the module that the
    host compiled from it, a frozen copy of its data, and the runtime version. Replacing a
    page stops it and creates its successor under a new id."""

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        STOPPED = "stopped", "Stopped"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="published_pages")
    # The link's secret part: 128 random bits, as for an app id.
    page_id = models.CharField(max_length=22, unique=True)
    title = models.CharField(max_length=200)
    source = models.TextField()
    module = models.TextField()
    data = models.JSONField()
    runtime = models.PositiveSmallIntegerField()
    digest = models.CharField(max_length=64)
    state = models.CharField(max_length=16, choices=State, default=State.ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)
    stopped_at = models.DateTimeField(null=True, blank=True)
    stopped_reason = models.CharField(max_length=32, blank=True)
    # A `company` page opens only in a Dezk pane for members of the owner's company.
    visibility = models.CharField(max_length=16, choices=[item for item in InboundApp.Visibility.choices if item[0] != 'private'],
                                  default=InboundApp.Visibility.COMPANY,
                                  db_default=InboundApp.Visibility.PUBLIC)
    # docs/editions.md decision 2f: when the page or file last became public, as for an app.
    public_since = models.DateTimeField(default=timezone.now, db_default=Now())
    # ADR 0280: a shared artifact that is not a page is a frozen copy of one shown file: its
    # bytes, its name and the type the host found in them. A page keeps the fields above.
    kind = models.CharField(max_length=8, choices=[('page', 'Page'), ('file', 'File')], default='page', db_default='page')
    file_name = models.CharField(max_length=255, blank=True, default='', db_default='')
    file_type = models.CharField(max_length=120, blank=True, default='', db_default='')
    # A file's copy is in the host share store (`tenancy.share_store`), named by `digest`;
    # the row keeps its size. A file row with size 0 has no stored copy and is stopped.
    size = models.PositiveBigIntegerField(default=0, db_default=0)
    # The version before the live one, kept while a visitor may still load it.
    previous_digest = models.CharField(max_length=64, blank=True, default='', db_default='')
    # The PDF that the member's computer made from a shared deck, so the page shows its slides.
    slides_digest = models.CharField(max_length=64, blank=True, default='', db_default='')
    slides_size = models.PositiveBigIntegerField(default=0, db_default=0)
    # ADR 0280 (owner, 2026-11-09): a share follows its file. When the host records a new version of
    # this workspace path in this conversation, the copy above is replaced.
    # A share without a path, or one its owner paused, stays as it is.
    conversation = models.UUIDField(null=True, blank=True)
    path = models.CharField(max_length=512, blank=True, default='', db_default='')
    follows = models.BooleanField(default=True, db_default=True)
    updated_at = models.DateTimeField(null=True, blank=True)
    # Owner, 2026-11-11: a new version of a following link for anyone waits here, as the
    # host sent it, until its owner publishes it. A members-only link takes it at once.
    # A page's waiting package is here; a file's waiting version is in the share store.
    pending = models.BinaryField(null=True, blank=True)
    pending_digest = models.CharField(max_length=64, blank=True, default='', db_default='')
    pending_size = models.PositiveBigIntegerField(default=0, db_default=0)
    pending_name = models.CharField(max_length=255, blank=True, default='', db_default='')
    pending_at = models.DateTimeField(null=True, blank=True)
    # Owner, 2026-11-11: the agent of the conversation that the share came from, as the
    # member's browser named it. A label for the Shared page only; it grants nothing.
    bot = models.CharField(max_length=36, blank=True, default='', db_default='')


def everyone_audience():
    return Connector.EVERYONE


class Connector(models.Model):
    """One entry of the tenant's connector catalog under ADR 0077: an
    immutable revision naming a connector by label (the tool-name prefix,
    `connector.<label>.<operation>`), its kind, where it reaches its provider
    (the origin, the trust store choice, the pinned addresses; ADR 0075), the
    operations the administrator enabled, who receives it (everyone, or the
    members of the named policy teams), how it is credentialed, and whether it
    is enabled. The runtime reads the newest revision per label per call.
    """

    class Kind(models.TextChoices):
        # The removed built-in GitLab adapter (ADR 0064, removed by ADR 0128):
        # kept so stored rows still load; nothing answers or offers them.
        GITLAB = "gitlab", "GitLab (built-in adapter)"
        # A registered remote MCP server (ADR 0051, ADR 0077 step two): the
        # only type the page registers.
        MCP = "mcp", "MCP server"

    class TrustStore(models.TextChoices):
        # Which CA bundle the transport verifies the origin against. The page
        # names a choice, never a file path; each side maps it to its own path.
        SYSTEM = "system", "System trust store"
        LAUNCHER = "launcher", "The launcher's pinned CA bundle"

    class CredentialMode(models.TextChoices):
        PER_USER = "per-user", "Each member's own credential"
        TEAM = "team", "A team credential in custody"
        NONE = "none", "No credential"

    class Route(models.TextChoices):
        DIRECT_HOST = "direct_host", "Host network"
        MEMBER_VPN = "member_vpn", "Member VPN"

    EVERYONE = "everyone"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="connectors")
    revision = models.PositiveBigIntegerField()
    # A short lowercase identifier, unique per tenant; the tool-name prefix.
    label = models.CharField(max_length=32)
    kind = models.CharField(max_length=16, choices=Kind)
    # One https origin: scheme, host and optional port; no path, query or userinfo.
    origin = models.CharField(max_length=253)
    # The MCP endpoint path under the origin (`mcp` only; blank means /mcp).
    path = models.CharField(max_length=253, blank=True, default="")
    ca = models.CharField(max_length=16, choices=TrustStore, default=TrustStore.SYSTEM)
    # IP literals the transport may connect to for the origin; every address
    # the name resolves to must be one of them. Empty: public addresses only.
    addresses = models.JSONField(default=list, blank=True)
    allow_private = models.BooleanField(default=False)
    # ADR 0156: placement is explicit; old registrations retain their host path.
    route = models.CharField(max_length=16, choices=Route, default=Route.DIRECT_HOST)
    # Unused since the company private-service review was removed.
    # Kept so the release stays additive; a later reviewed RemoveField may drop it.
    vpn_review = models.JSONField(default=dict, blank=True, editable=False)
    # The operation names the administrator enabled (the kind's own set for
    # `gitlab`, discovered tool names for `mcp`); a tool table carries only these.
    operations = models.JSONField(default=list, blank=True)
    # `mcp`: per enabled operation, the ADR 0004 effect class the administrator
    # chose (`read` in this profile).
    effects = models.JSONField(default=dict, blank=True)
    # `mcp`: the enabled tools migration 0114 changed from read to
    # write, each with the date it did, carried to new revisions until an
    # administrator saves an explicit choice for the tool. A review notice only.
    changed_to_write = models.JSONField(default=dict, blank=True)
    # `mcp`: the tools discovery recorded on this revision, each with its name,
    # description, input schema, fingerprint and whether it is offerable;
    # untrusted server metadata, never authority.
    tools = models.JSONField(default=list, blank=True)
    # `mcp`: operations a re-discovery suspended because their schema changed;
    # offered to no bot until the administrator enables them on a new revision.
    suspended = models.JSONField(default=list, blank=True)
    # `mcp`: the protocol revision discovery proved for this server (ADR
    # 0095); every call uses it. Blank until discovered, and then no tool is
    # offered; another origin or path clears it with the tools.
    protocol_revision = models.CharField(max_length=16, blank=True, default="")
    # `"everyone"`, or a list of the tenant's policy team ids (strings).
    audience = models.JSONField(default=everyone_audience)
    credential_mode = models.CharField(max_length=16, choices=CredentialMode, default=CredentialMode.PER_USER)
    # Empty means that each member pastes a token. Otherwise this holds the sign-in settings that an
    # extension confirmed.
    sign_in = models.JSONField(default=dict, db_default=models.Value({}, models.JSONField()), blank=True)
    # ADR 0127 amendment of 2026-11-20: per Write tool, the rules that show a readable name for
    # an identifier on its approval card (`mcp_names.rules_checked`). A page aid, never authority.
    name_rules = models.JSONField(default=dict, db_default=models.Value({}, models.JSONField()), blank=True)
    enabled = models.BooleanField(default=True)
    # A removed connector's final revision: disabled, with no tools, and shown
    # nowhere; its history stays, and registering the label again starts over.
    removed = models.BooleanField(default=False)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="connectors")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "label", "revision"],
                                    name="one_connector_revision_per_tenant_label"),
        ]
        ordering = ("organization_id", "label", "-revision")

    def clean(self):
        from .connector_endpoints import validate_connector
        validate_connector(self)

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Connector revisions are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def team_ids(self):
        return [] if self.audience == self.EVERYONE else list(self.audience)

    def __str__(self):
        return f"{self.label} ({self.kind}) r{self.revision} ({self.origin}) for {self.organization}"


class WebSearchSetting(models.Model):
    """ADR 0080 amendment 2026-10-24: a company's host-relayed web search entry.

    One row per company: the provider, whether it is on, who can use it, and
    the daily cap. The key is a separate WebSearchKey version row; this row
    never holds key bytes. The company Security control `web_search` and the
    network mode also apply; this row alone offers nothing.
    """

    class Provider(models.TextChoices):
        BRAVE = "brave", "Brave Search"
        TAVILY = "tavily", "Tavily"
        EXA = "exa", "Exa"
        PERPLEXITY = "perplexity", "Perplexity"
        PARALLEL = "parallel", "Parallel"
        # The install's operator instance; it has no key, so no WebSearchKey row names it.
        SEARXNG = "searxng", "SearXNG"

    DAILY_CAP_DEFAULT = 500
    DAILY_CAP_MAX = 10000
    EVERYONE = "everyone"

    organization = models.OneToOneField(Organization, on_delete=models.PROTECT, primary_key=True,
                                        related_name="web_search")
    provider = models.CharField(max_length=16, choices=Provider, default=Provider.BRAVE)
    enabled = models.BooleanField(default=False)
    # `"everyone"`, or a list of the company's policy team ids (strings), as Connector.audience.
    audience = models.JSONField(default=everyone_audience)
    daily_cap = models.PositiveIntegerField(default=DAILY_CAP_DEFAULT)
    updated_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="web_search_settings")
    updated_at = models.DateTimeField(auto_now=True)

    def clean(self):
        if self.provider not in self.Provider.values:
            raise ValidationError("Choose a supported web search provider.")
        if type(self.daily_cap) is not int or not 1 <= self.daily_cap <= self.DAILY_CAP_MAX:
            raise ValidationError(f"The daily limit must be a whole number from 1 to {self.DAILY_CAP_MAX}.")
        if self.audience != self.EVERYONE and (
                type(self.audience) is not list or not self.audience
                or any(type(item) is not str for item in self.audience)):
            raise ValidationError("Choose everyone or at least one group.")

    def save(self, *args, **kwargs):
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def team_ids(self):
        return [] if self.audience == self.EVERYONE else list(self.audience)

    def __str__(self):
        return f"web search ({self.provider}, {'on' if self.enabled else 'off'}) for {self.organization}"


class WebSearchKey(models.Model):
    """One version of a company's web search provider key (ADR 0015 amendment
    2026-10-24, class `search-provider-key`). The row holds the custody handle
    and the binding fields only; the key bytes go to custody once and never
    come back. RETIRING is never current."""

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        RETIRING = "retiring", "Retiring (custody retire not yet confirmed)"
        RETIRED = "retired", "Retired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="web_search_keys")
    provider = models.CharField(max_length=16, choices=WebSearchSetting.Provider,
                                default=WebSearchSetting.Provider.BRAVE)
    handle = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    key_id = models.UUIDField(default=uuid.uuid4, editable=False)
    key_version = models.PositiveBigIntegerField()
    state = models.CharField(max_length=16, choices=State, default=State.RETIRING)
    registered_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="web_search_keys")
    # The administrator whose replace or remove retired this version.
    retired_by = models.ForeignKey(Membership, on_delete=models.PROTECT, null=True, blank=True,
                                   related_name="retired_web_search_keys")
    # Custody retires not confirmed; retire_pending stops after RETIRE_ATTEMPTS.
    retire_attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    retired_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "provider", "key_version"],
                                    name="one_web_search_key_version_per_company_provider"),
        ]

    def __str__(self):
        return f"{self.provider} web search key v{self.key_version} for {self.organization}"


class SpeechSetting(models.Model):
    """ADR 0305: a company's voice settings.

    One row for each company. A company with no row has the defaults.
    `browser_voices` says which browser voices the chat page offers for read-aloud: local and online voices, local
    voices only, or none. An online voice sends the reply text to the browser vendor (ADR 0305 section 4a).
    The setting is an application guard, not a boundary: a member can still use another reader on the page text.

    Dictation (section 2) is off by default. When it is on, the host sends each clip to `base_url` with the current
    version of the named key `key` and asks for `model`. The key is a company model key of the `openai-api` kind
    (the OpenAI API) or of the `openai` kind (an OpenAI-compatible server); this row never holds key bytes.

    The provider voice (slice 2) is off by default. When it is on, "Listen" and "Auto-read replies" play audio that
    the host makes from each reply with `voice_base_url`, the current version of `voice_key`, `voice_model` and
    `voice_name`, in place of a browser voice. Its key follows the rules of the dictation key.
    """

    class BrowserVoices(models.TextChoices):
        LOCAL_AND_ONLINE = "local_and_online", "Local and online"
        LOCAL_ONLY = "local_only", "Local only"
        OFF = "off", "Off"

    organization = models.OneToOneField(Organization, on_delete=models.PROTECT, primary_key=True,
                                        related_name="speech_setting")
    browser_voices = models.CharField(max_length=16, choices=BrowserVoices,
                                      default=BrowserVoices.LOCAL_AND_ONLINE)
    dictation = models.BooleanField(default=False, db_default=False)
    key = models.ForeignKey("ModelKey", null=True, blank=True, on_delete=models.PROTECT, related_name="speech_settings")
    base_url = models.CharField(max_length=256, blank=True, default="", db_default="")
    model = models.CharField(max_length=128, blank=True, default="", db_default="")
    # Shared schema (docs/editions.md decision 1): the company's daily dictation allowance in minutes, which an
    # edition's ``speech_records`` part enforces (ADR 0305 section 5). The open edition has no allowance and does not
    # read it. The owner chose 60 minutes as a new company's default (2026-12-06).
    DAILY_MINUTES_DEFAULT = 60
    daily_minutes = models.PositiveIntegerField(default=DAILY_MINUTES_DEFAULT, db_default=DAILY_MINUTES_DEFAULT)
    provider_voice = models.BooleanField(default=False, db_default=False)
    voice_key = models.ForeignKey("ModelKey", null=True, blank=True, on_delete=models.PROTECT,
                                  related_name="speech_voice_settings")
    voice_base_url = models.CharField(max_length=256, blank=True, default="", db_default="")
    voice_model = models.CharField(max_length=128, blank=True, default="", db_default="")
    voice_name = models.CharField(max_length=64, blank=True, default="", db_default="")
    # ADR 0312: always-on local wake-word standby is allowed by default when dictation is on; an admin can turn it off.
    wake_word = models.BooleanField(default=True, db_default=True)
    updated_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="speech_settings")
    updated_at = models.DateTimeField(auto_now=True)


class SpeechUsage(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty.

    The dictation seconds and the estimated seconds of provider speech output of one company on one UTC day, which an edition's ``speech_records`` part adds and gives
    back (ADR 0305 section 5). The company is named by its id, as the web search usage is, so it holds no reference
    that a company deletion must follow."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    day = models.DateField()
    tenant = models.UUIDField()
    seconds = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("day", "tenant"), name="one_speech_usage_per_company_day")]


class PlatformSkill(models.Model):
    """A public skill revision under ADR 0124. Files and provenance are immutable.
    This catalog carries no tenant identity or tenant-private files.
    """

    class State(models.TextChoices):
        CANDIDATE = "candidate", "Candidate"
        VERIFIED = "verified", "Verified"
        PUBLISHED = "published", "Published"
        UNVERIFIED = "unverified", "Published (unverified)"
        RETIRED = "retired", "Retired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=64)
    revision = models.PositiveBigIntegerField()
    description = models.CharField(max_length=1024)
    identifier = models.CharField(max_length=256)
    source = models.CharField(max_length=32)
    trust_level = models.CharField(max_length=32)
    scan_verdict = models.CharField(max_length=32)
    digest = models.CharField(max_length=64)
    files = models.JSONField(default=dict)
    state = models.CharField(max_length=16, choices=State, default=State.CANDIDATE)
    verification = models.JSONField(default=list, blank=True)
    created_by = models.ForeignKey(User, on_delete=models.PROTECT, related_name="platform_skills")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["name", "revision"], name="one_platform_skill_revision_per_name")]
        ordering = ("name", "-revision")

    def clean(self):
        from .platform_skills import validate_platform_skill
        validate_platform_skill(self)

    def save(self, *args, **kwargs):
        self.full_clean()
        if self.pk:
            previous = type(self).objects.filter(pk=self.pk).first()
            if previous is not None:
                fixed = ("name", "revision", "description", "identifier", "source", "trust_level",
                         "scan_verdict", "digest", "files", "created_by_id")
                if any(getattr(self, field) != getattr(previous, field) for field in fixed):
                    raise ValidationError("Platform skill revision content is immutable.")
        return super().save(*args, **kwargs)


class TenantSkillRevision(models.Model):
    """Curated tenant revision, separate from ADR 0092 automatic delivery.

    Creating this record cannot change a member's current effective skills.
    A tenant cutover will consume only published exact revisions.
    """

    class State(models.TextChoices):
        CANDIDATE = "candidate", "Candidate"
        VERIFIED = "verified", "Verified"
        PUBLISHED = "published", "Published"
        RETIRED = "retired", "Retired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="curated_skills")
    name = models.CharField(max_length=64)
    revision = models.PositiveBigIntegerField()
    description = models.CharField(max_length=1024)
    identifier = models.CharField(max_length=256)
    source = models.CharField(max_length=32)
    trust_level = models.CharField(max_length=32)
    scan_verdict = models.CharField(max_length=32)
    digest = models.CharField(max_length=64)
    files = models.JSONField(default=dict)
    audience = models.JSONField(default=everyone_audience)
    state = models.CharField(max_length=16, choices=State, default=State.CANDIDATE)
    verification = models.JSONField(default=list, blank=True)
    source_scope = models.CharField(max_length=16)
    source_id = models.CharField(max_length=256)
    source_digest = models.CharField(max_length=64)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="curated_skills")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "name", "revision"],
                                               name="one_tenant_skill_revision_per_name")]
        ordering = ("organization_id", "name", "-revision")

    def clean(self):
        from .tenant_skills import validate_tenant_skill
        validate_tenant_skill(self)

    def save(self, *args, **kwargs):
        from .tenant_skills import validate_legacy_source
        database = kwargs.get('using') or router.db_for_write(type(self), instance=self)
        kwargs['using'] = database
        fixed = ("organization_id", "name", "revision", "description", "identifier", "source",
                 "trust_level", "scan_verdict", "digest", "files", "audience", "source_scope",
                 "source_id", "source_digest", "created_by_id")
        previous = type(self).objects.using(database).only(*fixed).filter(pk=self.pk).first() if self.pk else None
        validate_legacy_source(self, database=database, stored=previous is not None,
                               force_insert=kwargs.get('force_insert', False))
        if self.source_scope == 'legacy':
            # A historical update must not fall back to an INSERT if its row disappears.
            kwargs['force_update'] = True
        # Reuse the selected write database's result inside clean(), then remove it.
        self._legacy_source_stored = previous is not None
        try:
            self.full_clean()
        finally:
            del self._legacy_source_stored
        if previous is not None:
            if any(getattr(self, field) != getattr(previous, field) for field in fixed):
                raise ValidationError("Tenant skill revision content is immutable.")
        return super().save(*args, **kwargs)


class TenantSkillAction(models.Model):
    """Durable actor and outcome for tenant catalog configuration changes."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="skill_actions")
    actor = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="skill_actions")
    skill = models.ForeignKey(TenantSkillRevision, on_delete=models.PROTECT, related_name="actions")
    action = models.CharField(max_length=32)
    reason = models.CharField(max_length=500)
    detail = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)


class CompanyPlugin(models.Model):
    """One entry of the tenant's plugin library under ADR 0096: an immutable
    revision of a Hermes plugin (its text files) a security administrator
    uploaded, the host scanned with the pinned plugin scanner, and declared:
    each tool with its schema and action class, and the hooks it registers.
    The company shares it with everyone or with the members of named policy
    teams. Plugin code runs with a bot's guest privileges; nothing here makes
    it trusted, and the library, scan and declaration are application guards.
    """

    EVERYONE = "everyone"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="plugins")
    revision = models.PositiveBigIntegerField()
    # The plugin name: lowercase, unique per tenant, equal to its manifest name.
    name = models.CharField(max_length=64)
    version = models.CharField(max_length=32, blank=True)
    description = models.CharField(max_length=1024)
    # `safe` or `caution`; a dangerous verdict is never saved.
    scan_verdict = models.CharField(max_length=16)
    scanner_version = models.CharField(max_length=32)
    # The scanner's findings, bounded: [{"id", "severity", "file", "description"}].
    scan_findings = models.JSONField(default=list, blank=True)
    # Whether the author acknowledged a caution verdict's findings.
    acknowledged = models.BooleanField(default=False)
    # sha256 of the canonical files map; the guest loads only these bytes.
    digest = models.CharField(max_length=64)
    # relative path -> text; at most 64 files, 64 KiB each, 256 KiB together.
    files = models.JSONField(default=dict)
    # [{"name", "description", "parameters", "action_class"}], declared by the author.
    tools = models.JSONField(default=list, blank=True)
    # The allowed hooks the plugin registers, sorted.
    hooks = models.JSONField(default=list, blank=True)
    # `"everyone"`, or a list of the tenant's policy team ids (strings).
    audience = models.JSONField(default=everyone_audience)
    enabled = models.BooleanField(default=True)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="plugins")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "name", "revision"],
                                    name="one_company_plugin_revision_per_tenant_name"),
        ]
        ordering = ("organization_id", "name", "-revision")

    def clean(self):
        from .company_plugins import validate_company_plugin
        validate_company_plugin(self)

    def save(self, *args, **kwargs):
        if self.pk and type(self).objects.filter(pk=self.pk).exists():
            raise ValidationError("Company plugin revisions are immutable.")
        self.full_clean()
        return super().save(*args, **kwargs)

    @property
    def team_ids(self):
        return [] if self.audience == self.EVERYONE else list(self.audience)

    def __str__(self):
        return f"{self.name} r{self.revision} for {self.organization}"


class ConnectorSignInAttempt(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE)
    subject = models.ForeignKey(Membership, on_delete=models.CASCADE)
    label = models.CharField(max_length=32)
    connector_revision = models.PositiveBigIntegerField()
    state_digest = models.CharField(max_length=64, unique=True)
    session_digest = models.CharField(max_length=64)
    verifier = models.CharField(max_length=128)
    name = models.CharField(max_length=63, blank=True)
    replaces = models.UUIDField(null=True, blank=True)
    expires_at = models.DateTimeField()
    claimed = models.BooleanField(default=False, db_default=False)


class ConnectorClientSecret(models.Model):
    """ADR 0264: client secret handle. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        RETIRING = "retiring", "Retiring (custody retire not yet confirmed)"
        RETIRED = "retired", "Retired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    label = models.CharField(max_length=32)
    handle = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    key_id = models.UUIDField(default=uuid.uuid4, editable=False)
    key_version = models.PositiveBigIntegerField()
    state = models.CharField(max_length=16, choices=State, default=State.RETIRING)
    registered_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="connector_client_secrets")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "label", "key_version"],
                                               name="one_connector_client_secret_version")]


class ConnectorEndpointTest(models.Model):
    """One run of the Connectors tab's Test button under ADR 0076: the
    connector label and catalog revision (or the launcher's environment when
    none), the fixed outcome, the server version when it answered, who asked
    and when. No member's token is involved.
    """

    class Outcome(models.TextChoices):
        REACHABLE = "reachable", "Reachable, API answered"
        UNREACHABLE = "unreachable", "Unreachable"
        TLS_REFUSED = "tls-refused", "TLS refused"
        # An MCP server that answered at the origin but refused the endpoint
        # path, or that speaks none of the connector's revisions (ADR 0095).
        REFUSED = "refused", "Refused at the endpoint path"
        PROTOCOL = "protocol", "No shared protocol revision"
        UNSUPPORTED = "unsupported", "Not testable from the page"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="connector_endpoint_tests")
    # The catalog label tested (`gitlab` for the launcher's environment too).
    provider = models.CharField(max_length=32)
    connector = models.ForeignKey(Connector, null=True, blank=True, on_delete=models.PROTECT, related_name="tests")
    origin = models.CharField(max_length=253)
    outcome = models.CharField(max_length=24, choices=Outcome)
    server_version = models.CharField(max_length=64, blank=True, default="")
    tested_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="connector_endpoint_tests")
    tested_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.provider} endpoint test {self.outcome} ({self.origin})"


class LoginActivity(models.Model):
    """Human sign-in events, independent of runtime session renewals."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    actor = models.ForeignKey(Membership, on_delete=models.PROTECT)
    operation = models.CharField(max_length=32)
    method = models.CharField(max_length=16)
    # ADR 0099: stored assurance assertion; blank when none was required.
    assurance = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['organization', '-created_at', '-id'], name='login_activity_page')]


class SignInFailure(models.Model):
    """ADR 0098: one refused sign-in. It keeps a keyed digest of the attempted
    username and never the password or the raw username; rows feed throttling."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    username_digest = models.CharField(max_length=64)
    address = models.CharField(max_length=45, blank=True)
    method = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["username_digest", "created_at"], name="sign_in_failure_user"),
            models.Index(fields=["address", "created_at"], name="sign_in_failure_address"),
        ]


class SignInPolicyChange(models.Model):
    """ADR 0098: a change to an organization's sign-in policy, by an operator
    or, under ADR 0102, by the organization's security administrator."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="sign_in_policy_changes")
    actor = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    operator = models.CharField(max_length=150)
    reason = models.CharField(max_length=500)
    previous = models.CharField(max_length=16)
    current = models.CharField(max_length=16)
    created_at = models.DateTimeField(auto_now_add=True)


class OperatorFactor(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, primary_key=True, related_name="operator_factor")
    break_glass = models.BooleanField(default=False)
    last_step = models.BigIntegerField(default=-1)
    enrolled_at = models.DateTimeField(auto_now=True)


# ADR 0245: a stored sign_in_policy value that a password alone never reaches. It is not a
# field choice yet: the release classifier refuses a changed field on an existing table.
SIGN_IN_PASSWORD_TOTP = "password_totp"


class SignInFactor(models.Model):
    """ADR 0245: one user's authenticator. A password belongs to a user, so the
    factor does too. The seed stays in custody under `handle`; this row holds
    only the last accepted time step, so a code is accepted once."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, primary_key=True, related_name="sign_in_factor")
    handle = models.UUIDField(unique=True, default=uuid.uuid4, editable=False)
    # The custody binding owner: the membership that enrolled. RETIRING is never current.
    tenant = models.UUIDField(null=True, blank=True)
    subject = models.UUIDField(null=True, blank=True)
    state = models.CharField(max_length=12, db_default="retiring", default="retiring")
    last_step = models.BigIntegerField(default=-1)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class SignInRecoveryCode(models.Model):
    """ADR 0245: one single-use recovery code, stored only as a password hash."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    factor = models.ForeignKey(SignInFactor, on_delete=models.CASCADE, related_name="recovery_codes")
    digest = models.CharField(max_length=128)
    used_at = models.DateTimeField(null=True, blank=True)
    # CASA 1.3.1: a code expires a year after this time (sign_in_factor.RECOVERY_LIFETIME). A code made before the
    # column existed takes the time of its migration.
    created_at = models.DateTimeField(default=timezone.now, db_default=Now())


class BreakGlassUse(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operator = models.CharField(max_length=150)
    address = models.CharField(max_length=45, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.CharField(max_length=150, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, max_length=4000)


class IdentityProvider(models.Model):
    """ADR 0099: an organization's OpenID Connect provider. Shared schema (docs/editions.md decision 1): the open edition
    keeps this table empty."""

    # ADR 0102: stored provider kinds (shared schema).
    class Kind(models.TextChoices):
        OIDC = "oidc", "OpenID Connect"
        GOOGLE_WORKSPACE = "google_workspace", "Google Workspace"
        MICROSOFT_365 = "microsoft_365", "Microsoft 365"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.OneToOneField(Organization, on_delete=models.PROTECT, related_name="identity_provider")
    kind = models.CharField(max_length=16, choices=Kind, default=Kind.OIDC)
    # Optional pinned external tenant; empty otherwise.
    external_tenant = models.CharField(max_length=36, blank=True)
    issuer = models.CharField(max_length=255)
    authorization_endpoint = models.URLField(max_length=512)
    token_endpoint = models.URLField(max_length=512)
    jwks_uri = models.URLField(max_length=512)
    client_id = models.CharField(max_length=255)
    algorithms = models.JSONField(default=list)
    required_amr = models.JSONField(default=list, blank=True)
    required_acr = models.CharField(max_length=255, blank=True)
    email_claim = models.CharField(max_length=32, default="email")
    active = models.BooleanField(default=True)
    pending = models.JSONField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)


class IdentityProviderChange(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="identity_provider_changes")
    actor = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    operator = models.CharField(max_length=150)
    reason = models.CharField(max_length=500)
    action = models.CharField(max_length=16)
    previous = models.JSONField(null=True, blank=True)
    current = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class SignInDomain(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="sign_in_domains")
    domain = models.CharField(max_length=253, unique=True)
    token = models.CharField(max_length=64)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class OperatorAction(models.Model):
    """ADR 0102: an operator action that has no narrower record."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    action = models.CharField(max_length=96)
    organization = models.ForeignKey(Organization, null=True, blank=True, on_delete=models.PROTECT,
                                     related_name="operator_actions")
    operator = models.CharField(max_length=150)
    reason = models.CharField(max_length=500)
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class AuditBootstrapJournal(models.Model):
    """One row of an extension's audit journal state. Shared schema (docs/editions.md decision 1): the open edition
    keeps this table empty."""

    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    opened_at = models.DateTimeField(auto_now_add=True)


class PendingAuditRecord(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.BigAutoField(primary_key=True)
    record = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class DomainCheck(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class CompanyLogo(models.Model):
    """Backlog row 16a: a company's checked PNG or JPEG logo."""

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, primary_key=True,
                                        related_name="logo")
    content = models.BinaryField(max_length=256 * 1024)
    content_type = models.CharField(max_length=16)
    width = models.PositiveSmallIntegerField()
    height = models.PositiveSmallIntegerField()
    sha256 = models.CharField(max_length=64)
    uploaded_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)


class ScimDirectory(models.Model):
    """ADR 0104: directory token digest. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, primary_key=True,
                                        related_name="scim_directory")
    token_sha256 = models.CharField(max_length=64, blank=True)
    enabled = models.BooleanField(default=False)
    changed_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    changed_at = models.DateTimeField(auto_now=True)
    last_request_at = models.DateTimeField(null=True, blank=True)
    delete_after_days = models.PositiveSmallIntegerField(default=30)


class AuditExportToken(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_export_tokens")
    token_sha256 = models.CharField(max_length=64, unique=True)
    label = models.CharField(max_length=100)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    grace_until = models.DateTimeField(null=True, blank=True)


class OrganizationEntitlement(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    organization = models.OneToOneField(Organization, on_delete=models.CASCADE, primary_key=True,
                                        related_name="entitlement")
    tier = models.CharField(max_length=32)
    add_ons = models.JSONField(default=list, blank=True)
    catalog_revision = models.PositiveIntegerField()
    revision = models.PositiveIntegerField()
    updated_at = models.DateTimeField(auto_now=True)


class EntitlementChange(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="entitlement_changes")
    operator = models.CharField(max_length=150)
    member = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    reason = models.CharField(max_length=500)
    previous = models.JSONField(null=True, blank=True)
    current = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class PlanChangeRequest(models.Model):
    """ADR 0105: plan change request. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        ACTIVATED = "activated", "Activated"
        DECLINED = "declined", "Declined"
        WITHDRAWN = "withdrawn", "Withdrawn"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="plan_requests")
    tier = models.CharField(max_length=32)
    state = models.CharField(max_length=16, choices=State, default=State.PENDING)
    requested_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    entitlement_revision = models.PositiveIntegerField()
    price_list_revision = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    decided_by = models.CharField(max_length=150, blank=True)
    decision_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("organization",), condition=models.Q(state="pending"),
                                               name="one_pending_plan_request")]


class SignUpAttempt(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email_digest = models.CharField(max_length=64)
    address = models.CharField(max_length=45, blank=True)
    succeeded = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class SignUpConfirmation(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="signup_confirmation")
    token_sha256 = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    confirmed_at = models.DateTimeField(null=True, blank=True)
    sends = models.PositiveSmallIntegerField(default=0)
    last_sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class SignUpCode(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code_sha256 = models.CharField(max_length=64, unique=True)
    issued_by = models.CharField(max_length=150)
    note = models.CharField(max_length=200, blank=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)
    organization = models.OneToOneField(Organization, null=True, blank=True, on_delete=models.PROTECT,
                                        related_name="sign_up_code")
    created_at = models.DateTimeField(auto_now_add=True)


class World(models.Model):
    """ADR 0107: one launcher process tree on one run root, as the control
    plane knows it. The deployment creates its own world once
    (``world_assignment.deployment_world``)."""

    id = models.SlugField(max_length=64, primary_key=True)
    seat_capacity = models.PositiveIntegerField(
        default=0, help_text="Seats the world's host can serve; 0 means capacity is not yet measured.")
    company_backstop = models.PositiveIntegerField(default=20)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)


class WorldAssignment(models.Model):
    """ADR 0107: the world that serves an organization. Only a ready company
    is published, admitted, or provisioned; an assignment grants nothing."""

    class State(models.TextChoices):
        PENDING = "pending", "Pending"
        READY = "ready", "Ready"
        REFUSED = "refused", "Refused"

    organization = models.OneToOneField(Organization, on_delete=models.PROTECT, primary_key=True,
                                        related_name="world_assignment")
    world = models.ForeignKey(World, on_delete=models.PROTECT, related_name="assignments")
    state = models.CharField(max_length=16, choices=State, default=State.PENDING)
    revision = models.PositiveIntegerField(default=1)
    reason = models.CharField(max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class SessionMembership(models.Model):
    """Which web session is signed in to which membership.

    Kept by ``tenancy.session_store`` on every session save and delete, so
    deactivation finds a membership's sessions without decoding every
    session in the deployment. An index only: the sweep re-checks each
    session's own data before ending it.
    """
    session_key = models.CharField(max_length=40, primary_key=True)
    membership = models.CharField(max_length=64, db_index=True)
    user = models.CharField(max_length=64, blank=True)
    # The session's own ``auth_seen`` stamp, copied on each save (ADR 0178
    # step 0). It changes only when the session is saved; no history is kept.
    last_seen = models.FloatField(null=True)

    class Meta:
        indexes = [models.Index(fields=['membership', 'last_seen'], name='session_membership_seen')]


class CompanyNetworkAttachment(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    attachment = models.UUIDField(editable=False)
    revision = models.PositiveBigIntegerField()
    label = models.CharField(max_length=120)
    enabled = models.BooleanField(default=False)
    acknowledged = models.BooleanField(default=False)
    audience = models.JSONField(default=str)
    kind = models.CharField(max_length=16, default='custom')
    client_config = models.JSONField(default=dict)
    recipe_id = models.CharField(max_length=64, blank=True, default='')
    recipe_config = models.JSONField(default=dict)
    rollout_stage = models.CharField(max_length=16, default='draft')
    test_subjects = models.JSONField(default=list)
    promoted_from = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT)
    verification_note = models.CharField(max_length=2000, blank=True)
    setup = models.TextField()
    check_script = models.TextField(blank=True)
    enrollment = models.CharField(max_length=16, default='member')
    secret = models.ForeignKey('NetworkEnrollmentKey', null=True, blank=True, on_delete=models.PROTECT)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('organization', 'revision'), name='network_attachment_revision')]


class NetworkEnrollmentKey(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    handle = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    attachment = models.UUIDField(editable=False)
    key_version = models.PositiveBigIntegerField()
    expires_at = models.DateTimeField()
    state = models.CharField(max_length=12, default='pending')
    registered_by = models.ForeignKey(Membership, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('organization', 'attachment', 'key_version'), name='network_enrollment_key_version')]


class MemberNetworkProfile(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    organization = models.ForeignKey(Organization,on_delete=models.PROTECT)
    certificate_fingerprint = models.CharField(max_length=64)
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    subject = models.ForeignKey(Membership, on_delete=models.PROTECT)
    attachment = models.UUIDField()
    config_digest = models.CharField(max_length=64)
    version = models.PositiveBigIntegerField()
    handle = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    expires_at = models.DateTimeField()
    enabled = models.BooleanField(default=False)
    disabled_at = models.DateTimeField(null=True, blank=True)
    state = models.CharField(max_length=12, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('subject','version'), name='member_network_profile_version'),
            models.UniqueConstraint(fields=('subject',),condition=models.Q(state='active'),name='one_active_network_profile'),
            models.UniqueConstraint(fields=('subject',),condition=models.Q(state='pending'),name='one_pending_network_profile')]


class VaultItem(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="vault_items")
    subject = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="vault_items")
    origin = models.CharField(max_length=300)
    label = models.CharField(max_length=80)
    identifier = models.CharField(max_length=256)
    all_bots = models.BooleanField(default=True)
    kind = models.CharField(max_length=8, default="login")
    command_env = models.CharField(max_length=64, blank=True, default="", db_default="")
    state = models.CharField(max_length=12, default="active")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=["subject", "state"], name="vault_item_subject_state")]
        constraints = [models.CheckConstraint(condition=models.Q(state__in=("active", "deleting")),
                                              name="vault_item_state"),
                       models.CheckConstraint(condition=models.Q(kind__in=("login", "token")), name="vault_item_kind"),
                       models.UniqueConstraint(fields=["subject", "identifier"],
                                               condition=models.Q(kind="token", state="active"),
                                               name="one_active_vault_token_name")]


class VaultSecret(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    item = models.ForeignKey(VaultItem, on_delete=models.PROTECT, related_name="secrets")
    field = models.CharField(max_length=8)
    handle = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    key_version = models.PositiveBigIntegerField()
    state = models.CharField(max_length=12, default="retiring")
    retire_attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(field__in=("password", "seed", "token")), name="vault_secret_field"),
            models.CheckConstraint(condition=models.Q(state__in=("active", "retiring", "retired")),
                                   name="vault_secret_state"),
            models.UniqueConstraint(fields=["item", "field", "key_version"], name="vault_secret_version"),
            models.UniqueConstraint(fields=["item", "field"], condition=models.Q(state="active"),
                                    name="one_active_vault_secret"),
        ]


class VaultItemBot(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    item = models.ForeignKey(VaultItem, on_delete=models.CASCADE, related_name="bots")
    bot = models.UUIDField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["item", "bot"], name="one_vault_item_bot")]


class VaultSaveRequest(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="vault_save_requests")
    subject = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="vault_save_requests")
    bot = models.UUIDField()
    run = models.UUIDField()
    origin = models.CharField(max_length=300)
    label = models.CharField(max_length=80)
    state = models.CharField(max_length=10, default="open")
    item = models.ForeignKey(VaultItem, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["subject", "state"], name="vault_save_subject_state")]
        constraints = [models.CheckConstraint(condition=models.Q(state__in=("open", "saved", "declined")),
                                              name="vault_save_request_state")]


class BillingStatement(models.Model):
    """ADR 0147: closed-month estimate. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="billing_statements")
    month = models.CharField(max_length=7)
    price_list_revision = models.PositiveIntegerField()
    body = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "month"], name="one_statement_per_month")]


class PriceAgreement(models.Model):
    """One immutable revision of a company's agreed prices (ADR 0147). Shared schema (docs/editions.md decision 1): the open
    edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="price_agreements")
    revision = models.PositiveIntegerField()
    effective_month = models.CharField(max_length=7)
    prices = models.JSONField(default=dict, blank=True)
    reference = models.CharField(max_length=200, blank=True)
    operator = models.CharField(max_length=150)
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["organization", "revision"], name="one_price_agreement_revision")]


class InstallStack(models.Model):
    """ADR 0234: one install record. Shared schema (docs/editions.md decision 1): the open edition keeps this table
    empty."""

    class OperationMode(models.TextChoices):
        PLATFORM = "platform", "Platform operates"
        CUSTOMER = "customer", "Customer operates"

    class Status(models.TextChoices):
        REGISTERED = "registered", "Registered"
        SERVING = "serving", "Serving"
        FAILED = "failed", "Failed"
        UNKNOWN = "unknown", "Unknown"

    class Infrastructure(models.TextChoices):
        # ADR 0234 decision 9: stored infrastructure values and labels stay (shared schema).
        TEMPLATE = "template", "Install template"
        UNMANAGED = "unmanaged", "Registered without the template"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="install_stacks")
    name = models.CharField(max_length=200)
    account = models.CharField(max_length=12)
    region = models.CharField(max_length=32)
    domain = models.CharField(max_length=253)
    role_arn = models.CharField(max_length=2048)
    external_id = models.CharField(max_length=64)
    operation_mode = models.CharField(max_length=16, choices=OperationMode.choices)
    infrastructure = models.CharField(max_length=16, choices=Infrastructure.choices, default=Infrastructure.TEMPLATE)
    checkout_required = models.BooleanField(default=False, db_default=False)
    ssh_host = models.CharField(max_length=253, blank=True, default="", db_default="")
    ssh_port = models.PositiveIntegerField(default=22, db_default=22)
    host_key = models.CharField(max_length=120, blank=True, default="", db_default="")
    host_instance = models.CharField(max_length=19, blank=True, default="", db_default="")
    upgrade_document = models.CharField(max_length=128, blank=True, default="", db_default="")
    release_bucket = models.CharField(max_length=63, blank=True, default="", db_default="")
    api_port = models.PositiveIntegerField(default=8744, db_default=8744)
    api_cert_sha256 = models.CharField(max_length=64, blank=True, default="", db_default="")
    release = models.CharField(max_length=40, blank=True)
    window_weekday = models.PositiveSmallIntegerField()
    window_start_hour = models.PositiveSmallIntegerField()
    window_hours = models.PositiveSmallIntegerField()
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.REGISTERED)
    retired_at = models.DateTimeField(null=True, blank=True)
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["account", "region"], name="one_install_per_account_region"),
            models.CheckConstraint(condition=models.Q(window_weekday__lte=6, window_start_hour__lte=23,
                                                      window_hours__gte=1, window_hours__lte=24),
                                   name="install_window_range"),
        ]


class InstallKey(models.Model):
    """ADR 0234: one registered install key; immutable. Shared schema (docs/editions.md decision 1): the open edition
    keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    install = models.ForeignKey(InstallStack, on_delete=models.PROTECT, related_name="keys")
    fingerprint = models.CharField(max_length=64, unique=True)
    public_key = models.BinaryField(max_length=32)
    first_valid_day = models.DateField()
    rotation = models.JSONField(default=dict, blank=True)
    operator = models.CharField(max_length=150)
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["install", "first_valid_day"], name="one_install_key_per_day")]


def _retention_changed(organization_id):
    """ADR 0229: the publisher sends the company's retention facts again at once."""
    from publication.authority_changes import record_changes
    record_changes([organization_id], 'retention')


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


class AdminProposal(models.Model):
    """One server-owned administrative change proposal (ADR 0155). It binds the
    initiating membership, the exact canonical command, the target state and
    role revision it was prepared against, and an expiry. Its identifier is a
    locator held as a digest; confirmation rechecks everything."""

    class State(models.TextChoices):
        PENDING = "pending", "Waiting for confirmation"
        APPLIED = "applied", "Applied"
        REFUSED = "refused", "Refused"
        EXPIRED = "expired", "Expired"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="admin_proposals")
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="admin_proposals")
    token_sha256 = models.CharField(max_length=64, unique=True, editable=False)
    adapter = models.CharField(max_length=16)
    credential_id = models.CharField(max_length=64, blank=True)
    action = models.CharField(max_length=32)
    arguments = models.JSONField()
    command_sha256 = models.CharField(max_length=64)
    state_sha256 = models.CharField(max_length=64)
    role_revision = models.PositiveBigIntegerField()
    preview = models.JSONField()
    state = models.CharField(max_length=16, choices=State, default=State.PENDING)
    outcome = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    decided_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=("membership", "created_at"), name="admin_proposal_rate")]
        constraints = [
            models.CheckConstraint(condition=models.Q(expires_at__gt=models.F("created_at")),
                                   name="admin_proposal_expires_after_creation"),
            models.CheckConstraint(
                condition=models.Q(state="pending", decided_at__isnull=True, outcome__isnull=True)
                | (~models.Q(state="pending") & models.Q(decided_at__isnull=False)),
                name="admin_proposal_decision_is_complete"),
        ]


class AdminConversation(models.Model):
    """One administrator's conversation with the built-in assistant (ADR 0155).
    Only its membership reads it; it is deleted 30 days after its last change.
    `messages` is the closed model context; `pending` names the tool calls the
    website panel must answer from the node before the next round. An internal issue:
    `closed_at` is set when the administrator starts a new conversation; a
    closed conversation is kept unchanged and takes no further turns."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="admin_conversations")
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="admin_conversations")
    messages = models.JSONField(default=list)
    pending = models.JSONField(null=True, blank=True)
    proposals = models.JSONField(default=list)
    task = models.CharField(max_length=64, blank=True)
    round = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    # ADR 0209 phase 2: the Admin assistant bot conversation in the data plane whose answered calls this
    # row serves. It holds only the control plane's own records (proposal cards); the messages stay empty.
    bot_conversation = models.UUIDField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=("membership", "updated_at"), name="admin_conversation_owner")]
        constraints = [models.UniqueConstraint(fields=("membership", "bot_conversation"),
                                               condition=models.Q(bot_conversation__isnull=False),
                                               name="admin_conversation_bot_once")]


class AdminApiKey(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="admin_api_keys")
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="admin_api_keys")
    client_name = models.CharField(max_length=80)
    key_sha256 = models.CharField(max_length=64, unique=True, editable=False)
    hint = models.CharField(max_length=12)
    operations = models.JSONField()
    capabilities = models.JSONField()
    role_revision = models.PositiveBigIntegerField()
    created_at = models.DateTimeField()
    expires_at = models.DateTimeField()
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=("membership", "created_at"), name="admin_api_key_owner")]
        constraints = [models.CheckConstraint(condition=models.Q(expires_at__gt=models.F("created_at")),
                                              name="admin_api_key_expires_after_creation")]


class AdminConnectorDiscovery(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT)
    proposal = models.OneToOneField(AdminProposal, on_delete=models.PROTECT)
    connector_label = models.CharField(max_length=64)
    connector_revision = models.PositiveBigIntegerField()
    workspace_id = models.UUIDField()
    session_digest = models.CharField(max_length=64)
    job = models.UUIDField(null=True)
    state = models.CharField(max_length=32, default='requested')
    created_at = models.DateTimeField(auto_now_add=True)


class BillingAccount(models.Model):
    """ADR 0164: client account. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.OneToOneField(Organization, on_delete=models.PROTECT, related_name='billing_account')
    legal_name = models.CharField(max_length=200)
    contact_email = models.EmailField(blank=True)
    address = models.TextField(max_length=2000, blank=True)
    currency = models.CharField(max_length=3, default='USD')
    start_date = models.DateField()
    payment_terms = models.CharField(max_length=200, blank=True)
    auto_close = models.BooleanField(default=False)
    close_owner = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name='billing_close_accounts')
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)


class BillingCycle(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(BillingAccount, on_delete=models.PROTECT, related_name='cycles')
    start = models.DateField()
    end = models.DateField()
    service_start = models.DateField()
    account_revision = models.PositiveIntegerField()
    identity = models.JSONField()
    state = models.CharField(max_length=12, default='open', choices=[('open', 'Open'), ('blocked', 'Blocked'), ('closed', 'Closed')])
    blocker = models.CharField(max_length=500, blank=True)
    body = models.JSONField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['account', 'start'], name='one_billing_cycle_per_month'),
                       models.CheckConstraint(condition=models.Q(end__gt=models.F('start')), name='billing_cycle_positive_period'),
                       models.CheckConstraint(condition=models.Q(service_start__gte=models.F('start'), service_start__lt=models.F('end')), name='billing_cycle_service_period'),
                       models.CheckConstraint(condition=(models.Q(state='closed', body__isnull=False, closed_at__isnull=False) | models.Q(state__in=['open', 'blocked'], body__isnull=True, closed_at__isnull=True)), name='billing_cycle_close_complete')]


class ImmutableBillingRecord(models.Model):
    """The abstract base of append-only records. An extension that writes them gives their save and delete rules."""

    class Meta:
        abstract = True


class BillingUsageEvidence(ImmutableBillingRecord):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    cycle = models.ForeignKey(BillingCycle, on_delete=models.PROTECT, related_name='usage_evidence')
    model_micro_usd = models.PositiveBigIntegerField()
    rating_digest = models.CharField(max_length=64)
    source_body = models.JSONField(default=dict, blank=True)
    reference = models.CharField(max_length=200)
    operator = models.CharField(max_length=150)
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)


class InstallUsageReport(ImmutableBillingRecord):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    install = models.ForeignKey(InstallStack, on_delete=models.PROTECT, related_name='usage_reports')
    key = models.ForeignKey(InstallKey, on_delete=models.PROTECT, related_name='usage_reports')
    day = models.DateField()
    small = models.PositiveIntegerField()
    medium = models.PositiveIntegerField()
    large = models.PositiveIntegerField()
    envelope = models.JSONField()
    operator = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['install', 'day'], name='one_install_usage_report_per_day')]


class InstallUsageConflict(ImmutableBillingRecord):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    report = models.ForeignKey(InstallUsageReport, on_delete=models.PROTECT, related_name='conflicts')
    small = models.PositiveIntegerField()
    medium = models.PositiveIntegerField()
    large = models.PositiveIntegerField()
    envelope = models.JSONField()
    operator = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)


class MarketplaceMeterHour(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class State(models.TextChoices):
        PENDING = 'pending'
        ACCEPTED = 'accepted'
        UNMETERED = 'unmetered'

    hour = models.DateTimeField(unique=True)
    seats = models.PositiveIntegerField()
    state = models.CharField(max_length=16, choices=State.choices, default=State.PENDING)
    record_id = models.CharField(max_length=100, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    failure = models.CharField(max_length=40, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class InstallUsageSelection(ImmutableBillingRecord):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    report = models.ForeignKey(InstallUsageReport, on_delete=models.PROTECT, related_name='selections')
    conflict = models.ForeignKey(InstallUsageConflict, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name='selections')
    operator = models.CharField(max_length=150)
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)


class BillingInvoice(ImmutableBillingRecord):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(BillingAccount, on_delete=models.PROTECT, related_name='invoices')
    cycle = models.OneToOneField(BillingCycle, on_delete=models.PROTECT, related_name='invoice')
    source = models.CharField(max_length=100)
    external_id = models.CharField(max_length=200)
    number = models.CharField(max_length=100)
    issued_on = models.DateField()
    due_on = models.DateField()
    currency = models.CharField(max_length=3)
    total = models.DecimalField(max_digits=16, decimal_places=2)
    identity = models.JSONField()
    has_document = models.BooleanField(default=False)
    document = models.BinaryField(null=True, blank=True, max_length=2 * 1024 * 1024)
    operator = models.CharField(max_length=150)
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['account', 'due_on'], name='billing_invoice_due_idx')]
        constraints = [models.UniqueConstraint(fields=['account', 'source', 'external_id'], name='one_external_billing_invoice'),
                       models.CheckConstraint(condition=models.Q(total__gte=0), name='billing_invoice_nonnegative')]


class BillingInvoiceEntry(ImmutableBillingRecord):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    invoice = models.ForeignKey(BillingInvoice, on_delete=models.PROTECT, related_name='entries')
    operation = models.UUIDField(unique=True)
    kind = models.CharField(max_length=16, choices=[(s, s.capitalize()) for s in (
        'payment', 'refund', 'credit', 'debit', 'writeoff', 'void', 'uncollectible', 'reopen', 'dispute', 'dispute_closed')])
    amount = models.DecimalField(max_digits=16, decimal_places=2, default=0)
    occurred_on = models.DateField()
    reference = models.CharField(max_length=200)
    operator = models.CharField(max_length=150)
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=['invoice', 'created_at'], name='billing_entry_time_idx')]
        constraints = [models.CheckConstraint(condition=models.Q(amount__gte=0), name='billing_entry_nonnegative')]


class BillingTestCustomer(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    account = models.OneToOneField(BillingAccount, primary_key=True, on_delete=models.PROTECT)
    stripe_account = models.CharField(max_length=100)
    customer = models.CharField(max_length=100)
    owner = models.ForeignKey(User, on_delete=models.PROTECT, related_name='billing_test_customers')
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['stripe_account', 'customer'], name='one_billing_test_customer')]


class BillingTestExport(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    cycle = models.OneToOneField(BillingCycle, on_delete=models.PROTECT)
    mapping = models.ForeignKey(BillingTestCustomer, on_delete=models.PROTECT)
    request = models.JSONField()
    invoice = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=16, default='pending')
    blocker = models.CharField(max_length=200, blank=True)
    lease = models.UUIDField(null=True, blank=True)
    lease_until = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['mapping', 'invoice'], condition=~models.Q(invoice=''), name='one_billing_test_invoice')]


class BillingTestObservation(ImmutableBillingRecord):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    export = models.ForeignKey(BillingTestExport, on_delete=models.PROTECT, related_name='observations')
    body = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class BillingTestReceipt(ImmutableBillingRecord):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    event = models.CharField(primary_key=True, max_length=100)
    export = models.ForeignKey(BillingTestExport, on_delete=models.PROTECT, related_name='receipts')
    event_type = models.CharField(max_length=100)
    digest = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)


class MemberTailscaleConnection(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    subject = models.ForeignKey(Membership, on_delete=models.PROTECT)
    attachment = models.UUIDField()
    revision = models.PositiveBigIntegerField(default=1)
    enabled = models.BooleanField(default=True)
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('subject', 'attachment'), name='member_tailscale_connection_unique')]


class GooglePermissionPolicy(models.Model):
    """Company connector scope ceiling. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT)
    revision = models.PositiveBigIntegerField()
    capabilities = models.JSONField(default=list)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT)
    reason = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('organization', 'revision'), name='google_permission_policy_revision')]


class PasswordRecoveryThrottle(models.Model):
    """Content-free shared request limits; keys use a deployment-keyed digest."""

    key = models.CharField(max_length=64, primary_key=True)
    window_started = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)
    next_allowed = models.DateTimeField(null=True, blank=True)


class PaneLayouts(models.Model):
    """ADR 0178: a member's named pane layouts, each a list of closed pane specs.
    A table of its own, so the membership table and its triggers stay as they are."""

    membership = models.OneToOneField(Membership, on_delete=models.CASCADE, related_name='pane_layouts')
    layouts = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)


class TextPreferences(models.Model):
    """ADR 0178: a member's text size, font style and interface mode.
    A table of its own, so the membership table and its triggers stay as they are."""

    # The closed choices; the server refuses any other value.
    SIZES = (90, 100, 110, 125, 140)
    FONTS = ('condensed', 'standard', 'system')
    DEFAULT_SIZE = 100
    DEFAULT_FONT = 'condensed'
    INTERFACE_MODES = ('full', 'simple')

    membership = models.OneToOneField(Membership, on_delete=models.CASCADE, related_name='text_preferences')
    text_size = models.PositiveSmallIntegerField(default=DEFAULT_SIZE)
    font_style = models.CharField(max_length=16, default=DEFAULT_FONT)
    # The owner (2026-11-03): new members start in Simple; migration 0180 kept Full for existing ones.
    interface_mode = models.CharField(max_length=8, default='simple')
    # ADR 0188 amendment (owner, 2026-10-21): Files asks before Move to Trash unless the member turned it off.
    confirm_trash = models.BooleanField(default=True)
    # The member's own order of their bot list, as bot identifiers; presentation only.
    bot_order = models.JSONField(default=list)
    # The member's own bots whose template skills the page already selected, as bot identifiers.
    # The page selects a template's skills once per bot, so a skill the member removes stays removed.
    template_skills_done = models.JSONField(default=list)
    # Owner, 2026-11-07: the page makes a "Getting Started" agent once for a new member.
    # A new row is due; migration 0202 marked every existing member as not due.
    getting_started_due = models.BooleanField(default=True, db_default=False)
    updated_at = models.DateTimeField(auto_now=True)


class AuditPolicy(models.Model):
    """ADR 0206: one company policy. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_policies")
    current_version = models.OneToOneField("AuditPolicyVersion", null=True, blank=True, on_delete=models.PROTECT,
                                           related_name="current_of")
    created_at = models.DateTimeField(auto_now_add=True)


class AuditPolicyVersion(models.Model):
    """ADR 0206: one immutable version of a policy. Shared schema (docs/editions.md decision 1): the open edition keeps this
    table empty."""

    class State(models.TextChoices):
        ACTIVE = "active", "Active"
        RETIRED = "retired", "Retired"

    class ScopeKind(models.TextChoices):
        COMPANY = "company", "Whole company"
        GROUP = "group", "Group"
        ATTRIBUTE = "attribute", "Member attribute"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    policy = models.ForeignKey(AuditPolicy, on_delete=models.PROTECT, related_name="versions")
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_policy_versions")
    version = models.PositiveIntegerField()
    previous = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT, related_name="next")
    name = models.CharField(max_length=100)
    state = models.CharField(max_length=8, choices=State)
    template = models.CharField(max_length=40)
    template_version = models.PositiveSmallIntegerField()
    settings = models.JSONField()
    scope_kind = models.CharField(max_length=10, choices=ScopeKind)
    scope_group = models.ForeignKey(Team, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    scope_attribute = models.CharField(max_length=40, blank=True)
    scope_value = models.CharField(max_length=100, blank=True)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    approval = models.OneToOneField("FourEyesApproval", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="audit_policy_version")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "policy_id", "version")
        constraints = [
            models.UniqueConstraint(fields=("policy", "version"), name="one_audit_policy_version_number"),
            models.CheckConstraint(name="audit_policy_scope_shape", condition=(
                models.Q(scope_kind="company", scope_group__isnull=True, scope_attribute="", scope_value="")
                | models.Q(scope_kind="group", scope_group__isnull=False, scope_attribute="", scope_value="")
                | (models.Q(scope_kind="attribute", scope_group__isnull=True) & ~models.Q(scope_attribute="")
                   & ~models.Q(scope_value="")))),
        ]


class MemberAttribute(models.Model):
    """ADR 0206: one immutable revision of a company-defined member attribute. Shared schema (docs/editions.md decision 1):
    the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="member_attributes")
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="attributes")
    name = models.CharField(max_length=40)
    value = models.CharField(max_length=100, blank=True)
    revision = models.PositiveIntegerField()
    set_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "membership_id", "name", "revision")
        constraints = [models.UniqueConstraint(fields=("membership", "name", "revision"),
                                               name="one_member_attribute_revision")]
        indexes = [models.Index(fields=("organization", "name", "value"), name="member_attribute_lookup")]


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


class AuditPolicyChange(models.Model):
    """ADR 0206: pending policy change. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_policy_changes")
    approval = models.OneToOneField(FourEyesApproval, on_delete=models.PROTECT, related_name="audit_policy_change")
    # Empty for a new policy.
    policy = models.ForeignKey(AuditPolicy, null=True, blank=True, on_delete=models.PROTECT, related_name="changes")
    expected_version = models.PositiveIntegerField(null=True, blank=True)
    candidate = models.JSONField()
    changes = models.JSONField()
    widening = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class AuditPseudonymKey(models.Model):
    """ADR 0207: one company key. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    organization = models.OneToOneField(Organization, primary_key=True, on_delete=models.PROTECT,
                                        related_name="audit_pseudonym_key")
    key = models.BinaryField()
    created_at = models.DateTimeField(auto_now_add=True)


class AuditConversation(models.Model):
    """ADR 0207: one conversation record. Shared schema (docs/editions.md decision 1): the open edition keeps this table
    empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_conversations")
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="audit_conversations")
    messages = models.JSONField(default=list)
    pending = models.JSONField(null=True, blank=True)
    returned = models.JSONField(default=dict)
    subjects = models.JSONField(default=dict)
    findings = models.JSONField(default=list)
    task = models.CharField(max_length=64, blank=True)
    round = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)
    # ADR 0209 phase 2: optional data-plane conversation identifier for this row.
    bot_conversation = models.UUIDField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=("organization", "updated_at"), name="audit_conversation_age"),
                   models.Index(fields=("membership", "updated_at"), name="audit_conversation_owner")]
        constraints = [models.UniqueConstraint(fields=("membership", "bot_conversation"),
                                               condition=models.Q(bot_conversation__isnull=False),
                                               name="audit_conversation_bot_once")]


class AuditAccessRequest(models.Model):
    """ADR 0207: one access request; immutable. Shared schema (docs/editions.md decision 1): the open edition keeps this
    table empty."""

    class Kind(models.TextChoices):
        REVEAL = "reveal", "Reveal an identity"
        CONTENT = "content", "Open conversation content"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_access_requests")
    conversation = models.ForeignKey(AuditConversation, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="access_requests")
    requested_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=8, choices=Kind)
    subject = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    pseudonym = models.CharField(max_length=40)
    bot = models.CharField(max_length=200, blank=True)
    target_conversation = models.UUIDField(null=True, blank=True)
    approval = models.OneToOneField("FourEyesApproval", null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="audit_access_request")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organization_id", "created_at", "id")
        indexes = [models.Index(fields=("requested_by", "kind", "subject"), name="audit_access_lookup")]
        constraints = [models.CheckConstraint(name="audit_access_request_shape", condition=(
            models.Q(kind="reveal", target_conversation__isnull=True)
            | models.Q(kind="content", target_conversation__isnull=False)))]


class AuditAccessUse(models.Model):
    """ADR 0207: one access record. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_access_uses")
    request = models.ForeignKey(AuditAccessRequest, on_delete=models.PROTECT, related_name="uses")
    actor = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    # Policy versions in force for this use.
    policy_versions = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)


class AuditFindingMark(models.Model):
    """ADR 0207: one mark of a finding; immutable. Shared schema (docs/editions.md decision 1): the open edition keeps this
    table empty."""

    class Mark(models.TextChoices):
        TRUE_POSITIVE = "true_positive", "True positive"
        FALSE_POSITIVE = "false_positive", "False positive"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_finding_marks")
    finding = models.UUIDField()
    conversation = models.ForeignKey(AuditConversation, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="marks")
    marked_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    mark = models.CharField(max_length=16, choices=Mark)
    note = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [models.Index(fields=("organization", "finding", "created_at"), name="audit_finding_mark_latest")]


class AuditSuppression(models.Model):
    """ADR 0207: one suppression rule. Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_suppressions")
    signal = models.CharField(max_length=32)
    # Empty for every member of the company.
    subject = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    pseudonym = models.CharField(max_length=40, blank=True)
    reason = models.CharField(max_length=500)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        indexes = [models.Index(fields=("organization", "signal", "expires_at"), name="audit_suppression_active")]


class AuditCase(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        CLOSED = "closed", "Closed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_cases")
    title = models.CharField(max_length=200)
    status = models.CharField(max_length=8, choices=Status, default=Status.OPEN)
    opened_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    policy_versions = models.JSONField(default=list)
    assignee = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    due_on = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=("organization", "updated_at"), name="audit_case_age")]


class AuditCaseEntry(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class Kind(models.TextChoices):
        NOTE = "note", "Note"
        FINDING = "finding", "Finding"
        STATUS = "status", "Status change"
        ASSIGN = "assign", "Assignment"
        DUE = "due", "Due date"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_case_entries")
    case = models.ForeignKey(AuditCase, on_delete=models.CASCADE, related_name="entries")
    author = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    kind = models.CharField(max_length=8, choices=Kind)
    text = models.CharField(max_length=4000)
    finding = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("case_id", "created_at", "id")


class AssistantSkillChoice(models.Model):
    """ADR 0241 amendment: one member's change to the skills of their assistant.

    A row with a revision selects that revision. A row with no revision removes a default.
    A default with no row uses this release's copy.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="assistant_skill_choices")
    assistant = models.CharField(max_length=8, choices=(("admin", "Admin"), ("audit", "Audit")))
    name = models.CharField(max_length=64)
    revision = models.PositiveBigIntegerField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["membership", "assistant", "name"],
                                               name="one_assistant_skill_choice")]


class AssistantRoutine(models.Model):
    """One saved question that an assistant answers on a schedule,
    for the member who saved it. Only that membership reads or changes it. A
    run is read-only and is appended to the routine's own conversation, which
    is created closed so the interactive assistant never shows or continues it.
    ``next_run_at`` is the next due time in UTC; the scheduler advances it when
    it claims a run, so a due time runs once. ``runs`` keeps the recent runs
    and where each starts in the conversation. Application guards in the
    control plane."""

    class Assistant(models.TextChoices):
        ADMIN = "admin", "Admin assistant"
        AUDIT = "audit", "Audit assistant"

    class Frequency(models.TextChoices):
        DAILY = "daily", "Daily"
        WEEKLY = "weekly", "Weekly"
        MONTHLY = "monthly", "Monthly"

    class PauseReason(models.TextChoices):
        OWNER = "owner", "Paused by its owner"
        ROLE = "role", "The owner no longer has the role it needs"
        SUSPENDED = "suspended", "The owner is suspended"
        LEFT = "left", "The owner left the company"
        POLICY = "policy", "The audit policy does not allow this schedule"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="assistant_routines")
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="assistant_routines")
    assistant = models.CharField(max_length=8, choices=Assistant)
    name = models.CharField(max_length=60)
    prompt = models.CharField(max_length=2000)
    frequency = models.CharField(max_length=8, choices=Frequency)
    # Weekly: the ISO weekdays 0 (Monday) to 6; monthly: the day 1 to 31, the last day of a shorter month.
    days = models.JSONField(default=list)
    month_day = models.PositiveSmallIntegerField(null=True, blank=True)
    local_time = models.TimeField()
    time_zone = models.CharField(max_length=64)
    revision = models.PositiveIntegerField(default=1)
    next_run_at = models.DateTimeField(null=True, blank=True)
    run_requested_at = models.DateTimeField(null=True, blank=True)
    running_since = models.DateTimeField(null=True, blank=True)
    run_count = models.PositiveIntegerField(default=0)
    paused = models.BooleanField(default=False)
    pause_reason = models.CharField(max_length=16, choices=PauseReason, blank=True)
    last_run_at = models.DateTimeField(null=True, blank=True)
    # The last run that read records.
    last_read_at = models.DateTimeField(null=True, blank=True)
    last_status = models.CharField(max_length=16, blank=True)
    runs = models.JSONField(default=list)
    admin_conversation = models.ForeignKey(AdminConversation, null=True, blank=True, on_delete=models.SET_NULL,
                                           related_name="+")
    audit_conversation = models.ForeignKey(AuditConversation, null=True, blank=True, on_delete=models.SET_NULL,
                                           related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [models.Index(fields=("paused", "next_run_at"), name="assistant_routine_due"),
                   models.Index(fields=("membership", "assistant"), name="assistant_routine_owner")]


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
        constraints = [models.CheckConstraint(condition=models.Q(ends_at__gt=models.F('starts_at')),
                                               name='announcement_valid_interval')]
        indexes = [models.Index(fields=['organization', 'published', 'ends_at'])]


class AnnouncementDismissal(models.Model):
    announcement = models.ForeignKey(Announcement, on_delete=models.CASCADE)
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE)
    revision = models.PositiveIntegerField()
    dismissed_at = models.DateTimeField()

    class Meta:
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

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Announcement changes are immutable.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Announcement changes are retained.')


class AuditFindingFile(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    class Kind(models.TextChoices):
        FINDING = "finding", "Finding"
        CASE = "case", "Case"

    class State(models.TextChoices):
        RESERVED = "reserved", "Waiting for the page"
        SAVED = "saved", "Saved"
        EXISTS = "exists", "A file with this name already exists"
        FAILED = "failed", "Not saved"
        UNKNOWN = "outcome_unknown", "No outcome reported"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="audit_finding_files")
    membership = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="audit_finding_files")
    conversation = models.ForeignKey(AuditConversation, null=True, blank=True, on_delete=models.SET_NULL,
                                     related_name="finding_files")
    kind = models.CharField(max_length=8, choices=Kind)
    subject = models.CharField(max_length=64)
    name = models.CharField(max_length=200)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)
    policy_versions = models.JSONField(default=list)
    state = models.CharField(max_length=16, choices=State, default=State.RESERVED)
    request = models.CharField(max_length=64)
    call = models.UUIDField()
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=("membership", "name"), name="audit_finding_file_name"),
                   models.Index(fields=("state", "expires_at"), name="audit_finding_file_open")]
        constraints = [models.UniqueConstraint(fields=("membership", "call"), name="audit_finding_file_call"),
                       models.UniqueConstraint(fields=("membership", "name"), name="audit_finding_file_live_name",
                                               condition=models.Q(state__in=("reserved", "saved", "exists")))]


class AssistantCallAnswered(models.Model):
    """ADR 0209 phase 2: a marker that the control plane answered one relayed
    assistant call. It holds no answer, content, or token. A replay of the same
    signed event gets a fixed refusal, so a read is not run or sent
    twice and a proposal is not made twice (finding 4). The marker goes
    after the event's own deadline, when `_verified` refuses the event anyway.
    Application guard in the control plane."""

    id = models.BigAutoField(primary_key=True)
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="+")
    call = models.UUIDField()
    expires_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=("membership", "call"), name="assistant_call_answered_once")]
        indexes = [models.Index(fields=("expires_at",), name="assistant_call_answered_age")]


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
        indexes = [models.Index(fields=("organization", "created_at"), name="setup_step_event_company")]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("A setup step event never changes.")
        if (self.action == self.Action.COMPLETED) != (self.actor_id is None):
            raise ValidationError("Only a completed setup step has no member.")
        return super().save(*args, **kwargs)


class SessionLimitPolicy(models.Model):
    """One revision of a company's sign-in session limits.

    The idle limit and the maximum session length, in seconds, from closed
    choices. The newest revision is current; with none, the platform defaults
    apply. The platform ceilings bound both. Rows never change."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="session_limit_policies")
    revision = models.PositiveIntegerField()
    idle_seconds = models.PositiveIntegerField()
    absolute_seconds = models.PositiveIntegerField()
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("organization", "revision"), name="session_limit_revision")]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("A session limit revision never changes.")
        return super().save(*args, **kwargs)


class MicrosoftConnectorPolicy(models.Model):
    """ADR 0242: company connector rule revision. Shared schema (docs/editions.md decision 1): the open edition keeps this
    table empty."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="microsoft_connector_policies")
    revision = models.PositiveIntegerField()
    any_tenant = models.BooleanField()
    scopes = models.JSONField()
    reason = models.CharField(max_length=500)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=("organization", "revision"), name="microsoft_connector_revision")]
