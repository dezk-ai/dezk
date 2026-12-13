"""Core tenancy models: organizations, users, memberships, teams, and workspace preferences."""
import re
import uuid

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models.functions import Now
from django.utils import timezone

from ._helpers import _canonical_uuid_list, _retention_changed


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


# ADR 0245: a stored sign_in_policy value that a password alone never reaches. It is not a
# field choice yet: the release classifier refuses a changed field on an existing table.
SIGN_IN_PASSWORD_TOTP = "password_totp"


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
        from ..edition_text import text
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
            from ..roles import checked_roles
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
        from ..roles import assigned_roles
        return assigned_roles(self)

    def has_any_role(self, roles):
        from ..roles import has_any_role
        return has_any_role(self, roles)

    def has_role(self, role):
        return self.has_any_role((role,))

    def has_capability(self, capability, *, acting=False):
        from ..capabilities import has_capability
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
