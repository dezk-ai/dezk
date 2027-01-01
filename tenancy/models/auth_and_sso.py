"""Authentication, federated identity, MFA factors, SSO providers, SCIM, sign-up, and sessions."""
import uuid

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Now
from django.utils import timezone

from .identity import Membership, Organization, User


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
        app_label = "tenancy"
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
        app_label = "tenancy"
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
        app_label = "tenancy"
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

    class Meta:
        app_label = "tenancy"


class OperatorFactor(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, primary_key=True, related_name="operator_factor")
    break_glass = models.BooleanField(default=False)
    last_step = models.BigIntegerField(default=-1)
    enrolled_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "tenancy"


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

    class Meta:
        app_label = "tenancy"


class SignInRecoveryCode(models.Model):
    """A former recovery code (ADR 0245). CASA 1.3.1: no code is made or accepted since 2026-12-28. The table stays
    for a rollback to the release before that; a reset deletes the rows of its factor."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    factor = models.ForeignKey(SignInFactor, on_delete=models.CASCADE, related_name="recovery_codes")
    digest = models.CharField(max_length=128)
    used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_default=Now())

    class Meta:
        app_label = "tenancy"


class BreakGlassUse(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    operator = models.CharField(max_length=150)
    address = models.CharField(max_length=45, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.CharField(max_length=150, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, max_length=4000)

    class Meta:
        app_label = "tenancy"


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

    class Meta:
        app_label = "tenancy"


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

    class Meta:
        app_label = "tenancy"


class SignInDomain(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="sign_in_domains")
    domain = models.CharField(max_length=253, unique=True)
    token = models.CharField(max_length=64)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "tenancy"


class DomainCheck(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        app_label = "tenancy"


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

    class Meta:
        app_label = "tenancy"


class SignUpAttempt(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email_digest = models.CharField(max_length=64)
    address = models.CharField(max_length=45, blank=True)
    succeeded = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        app_label = "tenancy"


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

    class Meta:
        app_label = "tenancy"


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

    class Meta:
        app_label = "tenancy"


class SessionMembership(models.Model):
    """Which web session is signed in to which membership.

    Kept by ``tenancy.session_store`` on every session save and delete, so
    deactivation finds a membership's sessions without decoding every
    session in the deployment. An index only: the sweep re-checks each
    session's own data before ending it. ``public_id`` is safe to expose to
    clients; ``session_key`` stays internal.
    """
    session_key = models.CharField(max_length=40, primary_key=True)
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    membership = models.CharField(max_length=64, db_index=True)
    user = models.CharField(max_length=64, blank=True)
    # The session's own ``auth_seen`` stamp, copied on each save (ADR 0178
    # step 0). It changes only when the session is saved; no history is kept.
    last_seen = models.FloatField(null=True)
    auth_method = models.CharField(max_length=32, blank=True, default='')
    sign_in_ip = models.CharField(max_length=45, blank=True, default='')
    last_ip = models.CharField(max_length=45, blank=True, default='')
    sign_in_country = models.CharField(max_length=2, blank=True, default='')
    last_country = models.CharField(max_length=2, blank=True, default='')
    ip_changed_at = models.DateTimeField(null=True, blank=True)
    client_label = models.CharField(max_length=80, blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        app_label = "tenancy"
        indexes = [
            models.Index(fields=['membership', 'last_seen'], name='session_membership_seen'),
            models.Index(fields=['last_ip'], name='session_membership_last_ip'),
        ]


class PasswordRecoveryThrottle(models.Model):
    """Content-free shared request limits; keys use a deployment-keyed digest."""

    key = models.CharField(max_length=64, primary_key=True)
    window_started = models.DateTimeField()
    count = models.PositiveIntegerField(default=0)
    next_allowed = models.DateTimeField(null=True, blank=True)

    class Meta:
        app_label = "tenancy"


class SessionLimitPolicy(models.Model):
    """One revision of a company's sign-in session limits.

    The idle limit and the maximum session length, in seconds, from closed
    choices (None disables a limit). The newest revision is current; with none,
    the platform defaults apply. Any configured platform ceiling bounds both.
    Rows never change."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="session_limit_policies")
    revision = models.PositiveIntegerField()
    idle_seconds = models.PositiveIntegerField(null=True, blank=True)
    absolute_seconds = models.PositiveIntegerField(null=True, blank=True)
    max_concurrent_sessions = models.PositiveSmallIntegerField(null=True, blank=True)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "tenancy"
        constraints = [models.UniqueConstraint(fields=("organization", "revision"), name="session_limit_revision")]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("A session limit revision never changes.")
        return super().save(*args, **kwargs)
