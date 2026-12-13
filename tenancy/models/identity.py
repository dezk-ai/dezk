"""Authentication, MFA factors, SSO/SCIM identity providers, and sign-up models."""
import re
import uuid

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models.functions import Now
from django.utils import timezone

from .core import Membership, Organization, SIGN_IN_PASSWORD_TOTP, User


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


class DomainCheck(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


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


class PasswordRecoveryThrottle(models.Model):
    """Content-free shared request limits; keys use a deployment-keyed digest."""

    key = models.CharField(max_length=64, primary_key=True)
    window_started = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)
    next_allowed = models.DateTimeField(null=True, blank=True)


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
