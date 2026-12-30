"""Storing a connector grant: custody first, then the control-plane row (ADR 0035).

The secret exists in this process only on its way to custody. Each connection of
a member goes through `store_grant`. A replacement
is placed in custody before the active database reference changes atomically.
Failed replacement creation preserves the current grant. Superseded handles lose
resolution authority when their rows become revoked, then custody retires them.

docs/editions.md: this module keeps the grant mechanics that every provider shares. An extension that adds
providers of its own sets their defaults and fields, and keeps their caches and their health reads.
"""
import base64
import logging

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from workspaces.service_rpc import rpc
from workspaces.errors import ProviderDenied
from .models import LABEL_CHARACTERS, ConnectorGrant, Membership, Organization
from .edition_text import text

def grant_binding(member, provider, grant_version):
    return {'class': 'delegated-token', 'provider': provider,
            'owner': {'tenant': str(member.organization_id), 'subject': str(member.pk)},
            'grant_version': grant_version}


def mcp_token_socket():
    """The custody socket of members' pasted MCP keys, or ''. In the open edition it is the open
    store, which refuses every grant but a pasted MCP key. In a tree with extensions the grant
    classes part names its own custody first (``custody_socket``); the tree decides, not the edition setting of the
    process, and such a tree without the part refuses (``EditionRefused``)."""
    from workspaces.edition import COMMERCIAL, open_tree
    if not open_tree():
        from workspaces.extensions import provided
        socket = provided('grant_classes', {'DEZK_EDITION': COMMERCIAL}).custody_socket()
        if socket:
            return socket
    return settings.MCP_TOKEN_CUSTODY_SOCKET


def custody(operation):
    if not mcp_token_socket():
        raise ProviderDenied(text('connectors.storage_unconfigured'))
    return rpc(mcp_token_socket(), operation)


def checked_label(label):
    """A member's name for a connection: blank, or 1 to 63 characters of
    letters, digits, dots, dashes and underscores; anything else is refused."""
    if label is None or label == '':
        return ''
    if type(label) is not str or len(label) > 63 or LABEL_CHARACTERS.search(label) or label.strip('.-') != label:
        raise ProviderDenied('A connection name is up to 63 letters, digits, dots, dashes or underscores.')
    return label


def store_grant(member, secret, scopes, account, *, provider, before_publish=None, replaces=None, label='',
                fields=None):
    """Create custody material, atomically publish local authority, then retire replaced handles.

    A member may hold several active connections to one provider (ADR 0082),
    each its own grant named by its account. A new grant replaces only what
    ``replaces`` names (one identifier, or a tuple of them): the earlier grant for the same account (a
    reconnect), or a grant that the caller names. Other connections stay.
    ``before_publish`` checks the locked membership before each step that publishes the grant.
    The membership row serializes grant changes, including the first grant.
    A reserved version remains revoked until custody creation is acknowledged.
    Retirement is post-commit cleanup; its failure does not reactivate old grants.
    ``fields`` gives more fields of the new grant row; a grant is offered to the member's agents unless they say
    otherwise.
    """
    from .computer_credential_preflight import require_credential_profile
    require_credential_profile()
    def check_selection(locked):
        if before_publish is not None:
            before_publish(locked)
    def replaced(locked):
        """The active grants this one replaces: the one named, and the earlier
        connection of the same account (one connection per account)."""
        query = ConnectorGrant.objects.filter(subject=locked, provider=provider, status=ConnectorGrant.Status.ACTIVE)
        named = [str(pk) for pk in (replaces if type(replaces) is tuple else () if replaces is None else (replaces,))]
        return list(query.filter(Q(pk__in=named) | Q(account=account)) if account else query.filter(pk__in=named))
    # Reserve the version durably before contacting custody. Even an ambiguous
    # failed create must never acquire authority if a later attempt succeeds.
    try:
        with transaction.atomic(durable=True):
            # Lock the organization before the membership to match connector writes and prevent deadlocks.
            Organization.objects.select_for_update().filter(pk=member.organization_id).values_list('pk').first()
            locked = Membership.objects.select_for_update().get(pk=member.pk,
                organization_id=member.organization_id, status=Membership.Status.ACTIVE)
            check_selection(locked)
            version = 1 + max((g.grant_version for g in ConnectorGrant.objects.filter(
                subject=locked, provider=provider)), default=0)
            # A reconnect keeps the connection's label unless a new one is given.
            kept = ''
            if not label:
                for old in replaced(locked):
                    kept = kept or old.label
            grant = ConnectorGrant.objects.create(organization=locked.organization, subject=locked,
                provider=provider, grant_version=version, scopes=list(scopes), account=account,
                label=checked_label(label or kept), status=ConnectorGrant.Status.REVOKED, revoked_at=timezone.now(),
                **{'offered': True, **(fields or {})})
    except Membership.DoesNotExist:
        raise ProviderDenied('Connector grant subject is not active.') from None
    try:
        custody({'action': 'create', 'handle': str(grant.handle),
                 'binding': grant_binding(member, provider, version),
                 'secret': base64.b64encode(secret).decode()})
        with transaction.atomic():
            Organization.objects.select_for_update().filter(pk=member.organization_id).values_list('pk').first()
            locked = Membership.objects.select_for_update().get(pk=member.pk,
                organization_id=member.organization_id, status=Membership.Status.ACTIVE)
            check_selection(locked)
            previous = replaced(locked)
            if any(old.grant_version >= version for old in ConnectorGrant.objects.filter(
                    subject=locked, provider=provider, status=ConnectorGrant.Status.ACTIVE, account=account)):
                raise ProviderDenied('A newer connector grant replaced this request.')
            ConnectorGrant.objects.filter(pk__in=[g.pk for g in previous]).update(
                status=ConnectorGrant.Status.REVOKED, revoked_at=timezone.now())
            grant.status, grant.revoked_at = ConnectorGrant.Status.ACTIVE, None
            grant.save(update_fields=['status', 'revoked_at'])
            for old in previous:
                transaction.on_commit(lambda old=old: _retire_replaced_handle(member, old))
    except Exception as exc:
        _retire_replaced_handle(member, grant)
        if isinstance(exc, Membership.DoesNotExist):
            raise ProviderDenied('Connector grant subject is not active.') from None
        raise
    return grant


def resolve_reconnect_alerts(member, grants):
    """Retire the reconnect alerts of grants a member replaced or revoked; best effort."""
    handles = [str(grant.handle) for grant in grants][:32]
    if not settings.ALERT_NOTIFIER_SOCKET or not handles:
        return
    try:
        rpc(settings.ALERT_NOTIFIER_SOCKET, {'action': 'alerts.resolve_grants',
            'owner': {'tenant': str(member.organization_id), 'subject': str(member.pk)}, 'grants': handles},
            expected_uid=settings.ALERT_NOTIFIER_UID)
    except (ProviderDenied, OSError) as exc:
        logging.getLogger(__name__).warning('Reconnect alert not resolved: %s', type(exc).__name__)


def _retire_replaced_handle(member, grant):
    """Local revocation already denies resolution; cleanup never changes that row."""
    resolve_reconnect_alerts(member, [grant])
    try:
        custody({'action': 'retire', 'handle': str(grant.handle),
                 'binding': grant_binding(member, grant.provider, grant.grant_version)})
    except (ProviderDenied, OSError) as exc:
        logging.getLogger(__name__).warning('Connector token cleanup pending: %s', type(exc).__name__)
