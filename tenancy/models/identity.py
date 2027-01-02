"""Core tenant identity, organizations, memberships, teams, and member preferences."""
import uuid

from django.contrib.auth.models import AbstractUser
from django.db import models, transaction


# ADR 0245: a stored sign_in_policy value that a password alone never reaches. It is not a
# field choice yet: the release classifier refuses a changed field on an existing table.
SIGN_IN_PASSWORD_TOTP = "password_totp"


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # ADR 0071: the IANA zone the person's times are in. The page reports the
    # browser's zone at each chat authorization; empty means unknown, and the
    # runtime then falls back to the host's zone as it always did.
    timezone = models.CharField(max_length=64, blank=True, default="")

    class Meta(AbstractUser.Meta):
        app_label = "tenancy"


# ADR 0139: the closed computer size catalog a company administrator assigns.
class ComputerSize(models.TextChoices):
    SMALL = "small", "Small"
    MEDIUM = "medium", "Medium"
    LARGE = "large", "Large"


class RowLockQuerySet(models.QuerySet):
    """The lock of a company row or of a member row, which serializes the changes of one company.

    ``select_for_update()`` takes FOR NO KEY UPDATE on these rows. It still excludes each other change that locks
    the row. It does not make a foreign-key check wait: PostgreSQL makes that check at the commit of each new row
    that names the company or the member. With FOR UPDATE, the publisher (member and authority rows first, the
    company key check at its commit) and a company change (the company row first) deadlocked.
    No product code deletes these rows or changes their keys. ``no_key=False`` asks for FOR UPDATE."""

    def select_for_update(self, nowait=False, skip_locked=False, of=(), no_key=True):
        return super().select_for_update(nowait=nowait, skip_locked=skip_locked, of=of, no_key=no_key)


class Organization(models.Model):
    objects = RowLockQuerySet.as_manager()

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
        app_label = "tenancy"
        permissions = [
            ("change_workspace_profile", "Can change workspace policy profile"),
        ]

    def __str__(self):
        return self.name


INVITATION_ROLE_SET = 'role_set'


class MembershipQuerySet(RowLockQuerySet):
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
    appearance_theme = models.CharField(max_length=16, default="dark")
    appearance_layout = models.CharField(max_length=16, default="workspace")
    # ADR 0139: this member's computer size; empty follows the company default.
    computer_size = models.CharField(max_length=16, choices=ComputerSize, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "tenancy"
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
        app_label = "tenancy"
        constraints = [models.UniqueConstraint(fields=('membership','role'), name='one_role_assignment_per_member'),
            models.CheckConstraint(condition=models.Q(role__in=('member','hold_owner','security_admin','billing_admin','auditor','network_admin','company_owner','company_admin','activity_viewer')),name='membership_role_known')]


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
        app_label = "tenancy"
        constraints=[models.UniqueConstraint(fields=('membership','revision'),name='one_role_change_per_revision')]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError('Role changes are immutable.')
        super().save(*args, **kwargs)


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
        app_label = "tenancy"
        ordering = ("organization_id", "created_at", "id")

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Membership changes are immutable.")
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
        app_label = "tenancy"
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
        app_label = "tenancy"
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

    class Meta:
        app_label = "tenancy"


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
        app_label = "tenancy"
        ordering = ("organization_id", "membership_id", "name", "revision")
        constraints = [models.UniqueConstraint(fields=("membership", "name", "revision"),
                                               name="one_member_attribute_revision")]
        indexes = [models.Index(fields=("organization", "name", "value"), name="member_attribute_lookup")]


class PaneLayouts(models.Model):
    """ADR 0178: a member's named pane layouts, each a list of closed pane specs.
    A table of its own, so the membership table and its triggers stay as they are."""

    membership = models.OneToOneField(Membership, on_delete=models.CASCADE, related_name='pane_layouts')
    layouts = models.JSONField(default=list)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "tenancy"


class TextPreferences(models.Model):
    """ADR 0178: a member's text size, font style and interface mode.
    A table of its own, so the membership table and its triggers stay as they are."""

    # The closed choices; the server refuses any other value.
    SIZES = (90, 100, 110, 125, 140)
    FONTS = ('condensed', 'standard', 'system')
    DEFAULT_SIZE = 100
    DEFAULT_FONT = 'system'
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

    class Meta:
        app_label = "tenancy"


class SavedCollection(models.Model):
    """A member-owned named collection for organizing saved library references.

    Deleting a collection keeps every saved item and never deletes underlying
    conversations, files, or shared dashboards.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="saved_collections")
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="saved_collections")
    name = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "tenancy"
        ordering = ["name", "created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["membership", "name"],
                name="uniq_saved_collection_member_name",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "membership"], name="saved_coll_org_member_idx"),
        ]


class SavedItem(models.Model):
    """A lightweight, member-scoped bookmark reference to a chat, message, file, or dashboard.

    A saved item stores no file copy and grants no access: opening the referenced
    object still uses its authorized endpoint.
    """

    KIND_CHAT = "chat"
    KIND_MESSAGE = "message"
    KIND_FILE = "file"
    KIND_DASHBOARD = "dashboard"
    KINDS = (KIND_CHAT, KIND_MESSAGE, KIND_FILE, KIND_DASHBOARD)
    KIND_CHOICES = [
        (KIND_CHAT, "Chat"),
        (KIND_MESSAGE, "Message"),
        (KIND_FILE, "File"),
        (KIND_DASHBOARD, "Dashboard"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="saved_items")
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="saved_items")
    collection = models.ForeignKey(
        SavedCollection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="items",
    )
    kind = models.CharField(max_length=16, choices=KIND_CHOICES)
    ref_key = models.CharField(max_length=640)
    title = models.CharField(max_length=200)
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "tenancy"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["membership", "kind", "ref_key"],
                name="uniq_saved_item_member_ref",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "membership", "kind"], name="saved_item_org_mem_kind_idx"),
        ]


class SavedSearch(models.Model):
    """A member-owned saved conversation search query."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="saved_searches")
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="saved_searches")
    name = models.CharField(max_length=64)
    query = models.CharField(max_length=200)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "tenancy"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["membership", "query"],
                name="uniq_saved_search_member_query",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "membership"], name="saved_srch_org_member_idx"),
        ]


class RoutineInboxState(models.Model):
    """Member-scoped read and archive state for scheduled routine turns.

    Archiving a turn hides it from the Routine Inbox without modifying or
    deleting conversation history or activity records.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="routine_inbox_states")
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE, related_name="routine_inbox_states")
    schedule_id = models.UUIDField()
    message_id = models.UUIDField()
    read_at = models.DateTimeField(null=True, blank=True)
    archived_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "tenancy"
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["membership", "message_id"],
                name="uniq_routine_inbox_member_msg",
            ),
        ]
        indexes = [
            models.Index(
                fields=["organization", "membership", "schedule_id"],
                name="routine_inbox_org_mem_sch_idx",
            ),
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
        app_label = "tenancy"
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
        app_label = "tenancy"
        ordering = ("organization_id", "created_at", "id")

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError("Computer size changes are immutable.")
        super().save(*args, **kwargs)
