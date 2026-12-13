"""Installed devices, private network attachments, Tailscale, and credential vault models."""
import re
import uuid

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models.functions import Now
from django.utils import timezone

from .core import Membership, Organization, User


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
