"""Company alignment statement publication and signed delivery.

The statement is advisory guidance under the product contract. Publishing it
orders one authority record so consumers observe the version change, and
issuing it signs the exact published text for a model worker to verify.
Neither step grants policy authority, and a statement is never an enforced
control. This module does not deliver the envelope; the trusted launcher does.
"""
import hashlib
from dataclasses import dataclass
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from tenancy.models import CompanyStatement, Organization

from .models import AuthorityRecord
from .services import AuthorityNotFound, LeaseDenied, reserve_authority_change

STATEMENT_LIFETIME_SECONDS = 30 * 60


@dataclass(frozen=True)
class PinnedCompanyStatement:
    """A published version copied into trusted host configuration."""

    tenant: str
    statement: str
    version: int
    authority_revision: int
    guidance: str

    def issue(self, issuer, now=None):
        """Issue a short-lived envelope without returning to Django during a run."""
        now = now or timezone.now()
        issued = now.timestamp()
        return issuer.sign({
            "kind": "company-statement", "schema": 1,
            "issuer_incarnation": issuer.issuer_incarnation,
            "tenant": self.tenant,
            "statement": self.statement,
            "version": self.version,
            "authority_revision": self.authority_revision,
            "guidance": self.guidance,
            "issued_at": issued,
            "expires_at": issued + STATEMENT_LIFETIME_SECONDS,
        })


def _guidance_digest(guidance):
    return hashlib.sha256(guidance.encode("utf-8")).hexdigest()


def guidance_checked(guidance):
    if not isinstance(guidance, str) or not guidance.strip():
        raise ValueError("Statement guidance is required.")
    if len(guidance.encode("utf-8")) > CompanyStatement.GUIDANCE_LIMIT:
        raise ValueError("Statement guidance exceeds its limit.")
    return guidance


# The platform services that publish a company's platform default statement (ADR 0107).
PLATFORM_ACTORS = ("world-launcher", "world-provisioner")
PLATFORM_STATEMENT = "Protect customer trust and escalate material uncertainty."


@transaction.atomic
def publish_platform_statement(organization_id: UUID, *, actor: str):
    """ADR 0107 amendment of 2026-11-12: a ready company with no published statement gets the
    platform default as its next version, published by a platform service and by no member. Returns the
    statement record, or None when the company already has a published statement."""
    Organization.objects.select_for_update().get(id=organization_id)
    if published_statement(organization_id) is not None:
        return None
    latest = CompanyStatement.objects.filter(organization_id=organization_id).order_by("-version").first()
    if (latest is not None and latest.status == CompanyStatement.Status.DRAFT
            and latest.guidance == PLATFORM_STATEMENT):
        draft = latest
    else:
        draft = CompanyStatement.objects.create(
            organization_id=organization_id, guidance=PLATFORM_STATEMENT,
            version=(latest.version + 1) if latest is not None else 1)
    return publish_company_statement(statement_id=draft.pk, actor=actor)


@transaction.atomic
def publish_company_statement(*, statement_id: UUID, actor: str) -> AuthorityRecord:
    """Publish one draft version and order the change behind a statement record.

    The previously published version is withdrawn in the same transaction so at
    most one version is published per company. Runs that pinned the old version
    keep it for their lifetime under the product contract.

    ``actor`` names the platform service that published it (ADR 0107 amendment of 2026-11-12), with no user.
    """
    if actor not in PLATFORM_ACTORS:
        raise LeaseDenied("A statement is published by one platform service.")
    return publish_draft(statement_id, {"actor": actor})


def publish_draft(statement_id, publisher, *, published_by_id=None):
    """Publish one draft version with authority payload ``publisher`` and optional ``published_by_id``.
    The caller holds the transaction and validates the publisher."""
    statement = CompanyStatement.objects.select_for_update().select_related(
        "organization").filter(id=statement_id).first()
    if statement is None:
        raise AuthorityNotFound
    if statement.status != CompanyStatement.Status.DRAFT:
        raise LeaseDenied("Only a draft statement version can be published.")
    guidance_checked(statement.guidance)
    Organization.objects.select_for_update().get(id=statement.organization_id)
    latest = CompanyStatement.objects.select_for_update().filter(
        organization_id=statement.organization_id).exclude(
        id=statement.id).exclude(status=CompanyStatement.Status.DRAFT).order_by(
        "-version").first()
    if latest is not None and statement.version <= latest.version:
        raise LeaseDenied("A published statement version must increase.")
    previous = CompanyStatement.objects.select_for_update().filter(
        organization_id=statement.organization_id,
        status=CompanyStatement.Status.PUBLISHED).exclude(id=statement.id)
    now = timezone.now()
    for old in previous:
        old.status = CompanyStatement.Status.WITHDRAWN
        old.save(update_fields=("status",))
    record = reserve_authority_change(
        organization_id=statement.organization_id,
        kind=AuthorityRecord.Kind.STATEMENT,
        payload={
            "schema": 1,
            "operation": "company-statement-publication",
            **publisher,
            "statement": str(statement.id),
            "version": statement.version,
            "guidance_digest": _guidance_digest(statement.guidance),
        },
    )
    statement.status = CompanyStatement.Status.PUBLISHED
    statement.authority_revision = record.revision
    statement.published_by_id = published_by_id
    statement.published_at = now
    statement.save(update_fields=("status", "authority_revision", "published_by", "published_at"))
    return record


def published_statement(organization_id: UUID):
    return CompanyStatement.objects.filter(
        organization_id=organization_id, status=CompanyStatement.Status.PUBLISHED
    ).order_by("-version").first()


@transaction.atomic
def pin_company_statement(organization_id: UUID):
    """Copy one published version into trusted host configuration.

    The database is consulted before dispatch admission rather than from the
    model data path.
    """
    statement = CompanyStatement.objects.select_for_update().filter(
        organization_id=organization_id, status=CompanyStatement.Status.PUBLISHED
    ).order_by("-version").first()
    if statement is None or statement.authority_revision is None:
        raise LeaseDenied("No published company statement.")
    record = AuthorityRecord.objects.filter(
        organization_id=organization_id, revision=statement.authority_revision,
        kind=AuthorityRecord.Kind.STATEMENT, published=True, audit_acknowledged=True,
    ).first()
    if record is None or record.payload.get("statement") != str(statement.id) or (
            record.payload.get("guidance_digest") != _guidance_digest(statement.guidance)):
        raise LeaseDenied("Published statement record is not audited or does not match.")
    guidance_checked(statement.guidance)
    return PinnedCompanyStatement(
        str(organization_id), str(statement.id), statement.version,
        statement.authority_revision, statement.guidance)
