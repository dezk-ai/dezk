"""Operator, billing, marketplace metering, entitlement, and audit workflow models."""
import uuid

from django.db import models

from . import Membership, Organization, Team, User
from . import FourEyesApproval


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
    tenant = models.CharField(max_length=36, default='')
    day = models.DateField()
    small = models.PositiveIntegerField()
    medium = models.PositiveIntegerField()
    large = models.PositiveIntegerField()
    envelope = models.JSONField()
    operator = models.CharField(max_length=150)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['install', 'tenant', 'day'], name='one_install_usage_report_per_tenant_day'),
        ]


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
    cycle = models.ForeignKey(BillingCycle, on_delete=models.PROTECT, related_name='invoices')
    # Zero is the first invoice of the cycle; each invoice that replaces a void one has the next number.
    replacement = models.PositiveSmallIntegerField(default=0, db_default=0)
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
                       models.UniqueConstraint(fields=['cycle', 'replacement'], name='one_billing_invoice_per_replacement'),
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
