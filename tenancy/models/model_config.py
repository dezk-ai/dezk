"""AI model access policies, provider keys, endpoints, selections, web search, and speech settings."""
import uuid

from django.core.exceptions import ValidationError
from django.db import models

from ._helpers import default_model_key, everyone_audience
from .identity import Membership, Organization, Team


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
        app_label = "tenancy"
        constraints = [models.UniqueConstraint(fields=('organization','revision'),name='one_model_access_revision_per_company')]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError('Model access policies are immutable.')
        # ADR 0200: only the system's drop of a removed built-in name writes a row without an actor.
        if self.created_by_id is not None and self.created_by.organization_id != self.organization_id:
            raise ValidationError('Model access policy actor crosses companies.')
        kwargs['force_insert'] = True
        super().save(*args, **kwargs)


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
        AWS_BEDROCK = "aws-bedrock", "AWS Bedrock"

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
        app_label = "tenancy"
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
        app_label = "tenancy"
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
        BEDROCK = "bedrock", "AWS Bedrock"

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
    # Opt-in native server-side X search (`x_search` tool) over the Responses API for Grok models.
    x_search = models.BooleanField(default=False, db_default=False)
    # Owner, 2026-11-19: the most follow-through corrections one turn may take on this model; 0 keeps the
    # Default, no fixed limit. Qwen 3.8 re-ran a finished task after 8 or more corrections.
    correction_limit = models.PositiveSmallIntegerField(default=0, db_default=0)
    skill_list = models.CharField(max_length=16, choices=SkillList.choices, default=SkillList.DESCRIBED,
                                  db_default=SkillList.DESCRIBED)
    created_by = models.ForeignKey(Membership, on_delete=models.PROTECT, related_name="model_endpoints")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        app_label = "tenancy"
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

    class Meta:
        app_label = "tenancy"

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
        app_label = "tenancy"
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
        app_label = "tenancy"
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
        app_label = "tenancy"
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
            from ..removed_models import removed_label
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
        app_label = "tenancy"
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
    # ADR 0316: the model of the bot's background jobs; empty means the bot's own model.
    job_model_key = models.CharField(max_length=256, blank=True, default="", db_default="")
    revision = models.PositiveIntegerField(default=1)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "tenancy"
        constraints = [
            models.UniqueConstraint(fields=("membership", "bot"), name="one_model_choice_per_member_bot"),
        ]

    def clean(self):
        if self.membership_id and self.organization_id and self.membership.organization_id != self.organization_id:
            raise ValidationError("Bot model choice crosses tenants.")

    def save(self, *args, **kwargs):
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
        app_label = "tenancy"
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
        DEZK = "dezk", "Dezk Managed AI"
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

    class Meta:
        app_label = "tenancy"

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
        app_label = "tenancy"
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

    Dictation (section 2) defaults to on-device browser dictation (TinyASR, English) with no key and no host audio
    upload. When an administrator selects a speech provider (`dictation_engine = "provider"`), the host sends each
    clip to `base_url` with the current version of the named key `key` and asks for `model`. The key is a company
    model key of the `openai-api` kind (the OpenAI API) or of the `openai` kind (an OpenAI-compatible server); this
    row never holds key bytes.

    The provider voice (slice 2) is off by default; browser voices are the default. When provider voice is on,
    "Listen" and "Auto-read replies" play audio that the host makes from each reply with `voice_base_url`, the
    current version of `voice_key`, `voice_model` and `voice_name`, in place of a browser voice. Its key follows
    the rules of the dictation key.
    """

    class BrowserVoices(models.TextChoices):
        LOCAL_AND_ONLINE = "local_and_online", "Local and online"
        LOCAL_ONLY = "local_only", "Local only"
        OFF = "off", "Off"

    class DictationEngine(models.TextChoices):
        PROVIDER = "provider", "Speech provider"
        LOCAL = "local", "On-device in browser (TinyASR, English)"

    organization = models.OneToOneField(Organization, on_delete=models.PROTECT, primary_key=True,
                                        related_name="speech_setting")
    browser_voices = models.CharField(max_length=16, choices=BrowserVoices,
                                      default=BrowserVoices.LOCAL_AND_ONLINE)
    dictation = models.BooleanField(default=True, db_default=True)
    dictation_engine = models.CharField(max_length=16, choices=DictationEngine,
                                        default=DictationEngine.LOCAL, db_default=DictationEngine.LOCAL)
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

    class Meta:
        app_label = "tenancy"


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
        app_label = "tenancy"
        constraints = [models.UniqueConstraint(fields=("day", "tenant"), name="one_speech_usage_per_company_day")]


class SpeechReservation(models.Model):
    """Shared schema (docs/editions.md decision 1): the open edition keeps this table empty.

    Active cross-request streaming speech reservations consumed atomically on finish so duplicate finish
    calls across workers cannot double-refund a company's daily speech allowance (ADR 0305 section 5)."""
    request_id = models.CharField(max_length=32, primary_key=True)
    tenant = models.UUIDField()
    day = models.DateField()
    seconds = models.PositiveIntegerField()
    consumed = models.BooleanField(default=False, db_default=False)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        app_label = "tenancy"
