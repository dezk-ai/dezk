"""Connector registrations, member grants, skills catalog, and company plugins."""
import re
import uuid

from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models, router, transaction
from django.db.models.functions import Now
from django.utils import timezone

from ._helpers import connection_label, everyone_audience
from . import Membership, Organization, User


LABEL_CHARACTERS = re.compile(r'[^A-Za-z0-9._-]')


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
        from ..edition_text import text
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
        from ..connector_endpoints import validate_connector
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
        from ..platform_skills import validate_platform_skill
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
        from ..tenant_skills import validate_tenant_skill
        validate_tenant_skill(self)

    def save(self, *args, **kwargs):
        from ..tenant_skills import validate_legacy_source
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
        from ..company_plugins import validate_company_plugin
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
