import hashlib
import json
from uuid import UUID

from django.db import connection, transaction

from tenancy.models import Organization

from .models import AuthorityRecord, TenantAuthority


class AuthorityNotFound(Exception):
    pass


class LeaseDenied(Exception):
    pass


def _digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode("ascii")).hexdigest()


@transaction.atomic
def reserve_authority_change(
    *, organization_id: UUID, kind: str, payload: dict
) -> AuthorityRecord:
    organization = Organization.objects.filter(id=organization_id).first()
    if organization is None:
        raise AuthorityNotFound
    authority, _ = TenantAuthority.objects.select_for_update().get_or_create(
        organization=organization
    )
    authority.current_revision += 1
    if kind == AuthorityRecord.Kind.RESTRICTION:
        authority.pending_barrier_revision = authority.current_revision
    authority.save(
        update_fields=("current_revision", "pending_barrier_revision")
    )
    return AuthorityRecord.objects.create(
        organization=organization,
        revision=authority.current_revision,
        kind=kind,
        payload=payload,
    )


@transaction.atomic
def acknowledge_audit_and_publish(*, record_id: UUID) -> AuthorityRecord:
    record = AuthorityRecord.objects.select_for_update().get(id=record_id)
    record.audit_acknowledged = True
    record.published = True
    record.save(update_fields=("audit_acknowledged", "published"))
    if record.kind == AuthorityRecord.Kind.STATEMENT and connection.vendor == "postgresql":
        # ADR 0024 amendment of 2026-11-12: the hosts pin the company's statement again before its
        # next turn. PostgreSQL delivers the notice only when this transaction commits.
        from workspaces.stream_wake import NOTIFY, statement_key
        with connection.cursor() as cursor:
            cursor.execute(NOTIFY, [[statement_key(str(record.organization_id))]])
    return record
