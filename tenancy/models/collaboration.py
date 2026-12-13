"""Rooms, inbound apps, published pages, and administrative assistant models."""
import re
import uuid

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models.functions import Now
from django.utils import timezone

from .commercial_records import AuditConversation
from .core import Membership, Organization, Team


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
