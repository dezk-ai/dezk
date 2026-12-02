"""Egress access requests: a bot asks for network access it was denied (ADR 0120).

A request is a workflow row and an application guard. It grants nothing. An
approval by an administrator who may already edit the group's network policy
creates the same group grant that administrator could have written by hand,
through `create_hostname_policy`, bounded by company locks and restrictions,
platform denials, and mandatory mediation. The grant is enforced by the
existing generation boundary once the revision publishes.

Identity comes from trusted records: the organization and membership the
caller resolved, never a tenant or subject named by a guest.
"""
import ipaddress
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from workspaces.hostname_policy import HostnamePolicyError, _validate_wildcard, normalize_hostname
from workspaces.network_platform_ranges import INTRINSIC_PLATFORM_RANGES, platform_ranges
from workspaces.public_suffixes import public_suffixes

from .address_policy import _address_rule
from .connector_endpoints import active_team_ids
from .hostname_policy import create_hostname_policy, current_hostname_policy
from .models import EgressAccessRequest, Membership, Organization

REFUSALS = frozenset({
    'invalid-destination', 'wildcard', 'loopback-or-metadata', 'platform-denied', 'mandatory-mediation',
    'hostname-port-unsupported', 'no-network-policy', 'no-group', 'subject-limit', 'tenant-limit', 'unavailable',
})
SUBJECT_LIMIT = 10
TENANT_LIMIT = 100
LIFETIME = timedelta(days=7)
LIST_LIMIT = 32
MAX_DESTINATION = 320
HOSTNAME_PORT = 443
LOOPBACK_SUFFIXES = ('.localhost', '.internal', '.local')
LOOPBACK_NAMES = frozenset({'localhost', 'instance-data', 'metadata.google.internal'})
STALE_MESSAGE = 'The network policy changed. Reload before saving.'
SELF_APPROVAL_MESSAGE = 'You cannot approve your own request.'
NETWORK_ROLES = (Membership.Role.NETWORK_ADMIN, Membership.Role.SECURITY_ADMIN)


class EgressRefused(Exception):
    """A proposal refused with one closed reason code; nothing is stored."""

    def __init__(self, code):
        if code not in REFUSALS:
            raise ValueError(f'Unknown egress refusal {code!r}.')
        super().__init__(code)
        self.code = code


# Destination grammar


def _clean_text(text):
    if (not isinstance(text, str) or not text.strip() or len(text.encode('utf-8')) > MAX_DESTINATION
            or any(ord(character) < 32 or ord(character) == 127 for character in text)):
        raise EgressRefused('invalid-destination')
    return ' '.join(text.strip().lower().split())


def _hostname_matches(pattern, hostname):
    """The compiler's name match: exact, or a wildcard covering names below it."""
    if pattern.startswith('*.'):
        return hostname.endswith(pattern[1:]) and hostname != pattern[2:]
    return hostname == pattern


def _patterns(values):
    patterns = []
    for value in values:
        try:
            patterns.append(normalize_hostname(value))
        except HostnamePolicyError:
            continue
    return patterns


def _networks(values):
    networks = []
    for value in values:
        try:
            networks.append(ipaddress.ip_network(value, strict=True))
        except ValueError:
            continue
    return networks


def _parse_hostname(text):
    name, _, port = text.rpartition(':')
    if not name:
        name, port = port, ''
    if port and (not port.isdigit() or len(port) > 5):
        raise EgressRefused('invalid-destination')
    if port and int(port) != HOSTNAME_PORT:
        raise EgressRefused('hostname-port-unsupported')
    if name.startswith('*.'):
        raise EgressRefused('wildcard')
    bare = name[:-1] if name.endswith('.') else name
    if bare in LOOPBACK_NAMES or bare.endswith(LOOPBACK_SUFFIXES):
        raise EgressRefused('loopback-or-metadata')
    try:
        hostname = normalize_hostname(name)
    except HostnamePolicyError:
        raise EgressRefused('invalid-destination') from None
    if hostname.startswith('*.'):
        raise EgressRefused('wildcard')
    if any(_hostname_matches(pattern, hostname) for pattern in _patterns(settings.PLATFORM_DENIALS)):
        raise EgressRefused('platform-denied')
    if any(_hostname_matches(pattern, hostname) for pattern in _patterns(settings.MANDATORY_MEDIATION)):
        raise EgressRefused('mandatory-mediation')
    return EgressAccessRequest.Kind.HOSTNAME, hostname, {'hostname': hostname}


def _parse_address(text):
    parts = text.split(' ')
    if len(parts) != 3:
        raise EgressRefused('invalid-destination')
    cidr, protocol, ports = parts
    start, separator, end = ports.partition('-')
    if not separator:
        end = start
    if not (start.isdigit() and end.isdigit() and len(start) <= 5 and len(end) <= 5):
        raise EgressRefused('invalid-destination')
    try:
        rule = _address_rule({'cidr': cidr, 'protocol': protocol, 'port_start': int(start), 'port_end': int(end)})
    except ValidationError:
        raise EgressRefused('invalid-destination') from None
    network = ipaddress.ip_network(rule['cidr'])
    if network.version != 4 or rule['cidr'] != cidr:
        raise EgressRefused('invalid-destination')
    for intrinsic in _networks(INTRINSIC_PLATFORM_RANGES):
        if intrinsic.version == 4 and network.overlaps(intrinsic):
            raise EgressRefused('loopback-or-metadata')
    if (network.is_multicast or network.is_reserved or network.is_unspecified
            or network.overlaps(ipaddress.ip_network('0.0.0.0/8'))):
        raise EgressRefused('loopback-or-metadata')
    if any(denied.version == 4 and network.overlaps(denied)
           for denied in _networks(platform_ranges(settings.NETWORK_PLATFORM_RANGES))):
        raise EgressRefused('platform-denied')
    if any(mediated.version == 4 and network.overlaps(mediated)
           for mediated in _networks(settings.MANDATORY_ADDRESS_MEDIATION)):
        raise EgressRefused('mandatory-mediation')
    destination = f"{rule['cidr']} {rule['protocol']} {rule['port_start']}-{rule['port_end']}"
    return EgressAccessRequest.Kind.ADDRESS, destination, rule


def parse_destination(text):
    """Return `(kind, destination, rule)` for one public hostname with an optional
    `:443`, or one IPv4 `CIDR protocol start-end` rule; raise `EgressRefused`.

    The checks are application guards on the proposal. A refused destination is
    never stored.
    """
    text = _clean_text(text)
    if ' ' in text:
        return _parse_address(text)
    return _parse_hostname(text)


def check_rule(kind, destination, rule):
    """Model validation: the stored destination and rule are canonical and agree."""
    try:
        if kind == EgressAccessRequest.Kind.HOSTNAME:
            hostname = normalize_hostname(destination)
            _validate_wildcard(hostname, public_suffixes())
            if hostname.startswith('*.') or rule != {'hostname': hostname} or destination != hostname:
                raise ValidationError('Egress request hostname is not canonical.')
            return
        if kind == EgressAccessRequest.Kind.ADDRESS:
            canonical = _address_rule(rule)
            if (canonical != rule or ipaddress.ip_network(rule['cidr']).version != 4 or destination
                    != f"{rule['cidr']} {rule['protocol']} {rule['port_start']}-{rule['port_end']}"):
                raise ValidationError('Egress request address rule is not canonical.')
            return
    except HostnamePolicyError:
        raise ValidationError('Egress request destination is invalid.') from None
    raise ValidationError('Egress request kind is unknown.')


# Proposals


def _refused(organization, member, event, code):
    """The outcome fields of a refused proposal or approval, with its closed refusal code. The record is best
    effort, but a commercial tree without the record composer fails closed: EditionRefused propagates."""
    from .audit_sink import composed, emit, records
    emit(composed(event, {'tenant': str(organization.pk), 'member': str(member.pk), 'code': code,
                          'outcome': 'refused'}, records()))


def _uuid(value, label):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError(f'Egress request {label} is invalid.') from None


def _subject(organization, member):
    if (not isinstance(organization, Organization) or not isinstance(member, Membership)
            or str(member.organization_id) != str(organization.pk)
            or member.status != Membership.Status.ACTIVE):
        raise ValidationError('Egress requests require an active member of the tenant.')


def propose(organization, member, *, bot, run, destination, reason, now=None):
    """Create or return the member's pending request for one destination.

    Returns `{'id', 'state', 'destination'}`. Raises `EgressRefused` with a
    closed code when the destination, the member's groups, the tenant's
    policy, or the limits refuse it; nothing is stored then. Raises
    `ValidationError` for malformed trusted input.
    """
    _subject(organization, member)
    bot, run = _uuid(bot, 'bot'), _uuid(run, 'run')
    if (not isinstance(reason, str) or len(reason.encode('utf-8')) > EgressAccessRequest.MAX_REASON_BYTES
            or any(ord(character) < 32 and character not in '\n\t' for character in reason)):
        raise ValidationError('Egress request reason is invalid.')
    now = timezone.now() if now is None else now
    try:
        kind, canonical, rule = parse_destination(destination)
    except EgressRefused as exc:
        _refused(organization, member, 'policy.egress-request', exc.code)
        raise
    from .audit_sink import AuditUnavailable
    try:
        # Lazy expiry first, in its own transactions, so a refused proposal never rolls back an expiry.
        expire(now=now, organization=organization)
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=organization.pk)
            pending = EgressAccessRequest.objects.filter(
                organization_id=organization.pk, state=EgressAccessRequest.State.PENDING)
            existing = pending.filter(subject=member, destination=canonical).first()
            if existing is not None:
                return _answer(existing)
            document = current_hostname_policy(organization)
            if document is None:
                raise EgressRefused('no-network-policy')
            teams = active_team_ids(member, now)
            if not teams:
                raise EgressRefused('no-group')
            if pending.filter(subject=member).count() >= SUBJECT_LIMIT:
                raise EgressRefused('subject-limit')
            if pending.count() >= TENANT_LIMIT:
                raise EgressRefused('tenant-limit')
            row = EgressAccessRequest(
                organization=organization, subject=member, team_id=teams[0] if len(teams) == 1 else None,
                candidate_teams=teams, bot=bot, run=run, policy_revision=document.revision, kind=kind,
                destination=canonical, rule=rule, reason=reason, expires_at=now + LIFETIME)
            try:
                row.save()
            except (IntegrityError, ValidationError):
                # A concurrent proposal for the same destination won the
                # partial unique index (a backend without the row lock, or a
                # writer outside it); the save's own savepoint is rolled back
                # and the existing request is the answer, as ADR 0120 requires.
                existing = pending.filter(subject=member, destination=canonical).first()
                if existing is None:
                    raise
                return _answer(existing)
            return _answer(row)
    except EgressRefused as exc:
        _refused(organization, member, 'policy.egress-request', exc.code)
        raise
    except AuditUnavailable:
        raise EgressRefused('unavailable') from None


def _answer(row):
    return {'id': str(row.pk), 'state': str(row.state), 'destination': row.destination}


def list_for_subject(organization, member):
    """The member's newest requests: identifier, state, destination, and note only."""
    _subject(organization, member)
    rows = EgressAccessRequest.objects.filter(organization_id=organization.pk, subject=member)
    return [{**_answer(row), 'note': row.note}
            for row in rows.order_by('-created_at', 'id')[:LIST_LIMIT]]


# Decisions


def _ports_overlap(rule, other):
    return rule['port_start'] <= other['port_end'] and other['port_start'] <= rule['port_end']


def _address_overlaps(rule, rules):
    network = ipaddress.ip_network(rule['cidr'])
    for other in rules:
        if other['protocol'] != rule['protocol'] or not _ports_overlap(rule, other):
            continue
        try:
            if network.overlaps(ipaddress.ip_network(other['cidr'])):
                return True
        except ValueError:
            continue
    return False


CEILING_MESSAGES = {
    'mode-none': "Your company blocks all outbound access, so this site can't be approved for a group. "
                 "Change the default rule under Network first.",
    'platform-denied': "The platform blocks this destination for every company, so it can't be approved.",
    'company-locked': "Your company's restrictions lock this destination, so it can't be approved for a group. "
                      "A security administrator can change the restrictions first.",
    'mandatory-mediated': "This destination can only be reached through the platform's own connectors, "
                          "not directly, so it can't be approved here.",
    'restricted': "Your company's restrictions block this destination, so it can't be approved for a group. "
                  "A security administrator can change the restrictions first.",
}


def ceiling_refusal(request, document):
    """The closed reason the company ceiling refuses this grant, or None."""
    if document is None:
        return 'mode-none'
    if document.mode == document.Mode.NONE:
        return 'mode-none'
    if request.kind == EgressAccessRequest.Kind.HOSTNAME:
        hostname = request.destination
        for rules, reason in ((_patterns(settings.PLATFORM_DENIALS), 'platform-denied'),
                              (document.company_locks, 'company-locked'),
                              (_patterns(settings.MANDATORY_MEDIATION), 'mandatory-mediated'),
                              (document.company_restrictions, 'restricted')):
            if any(_hostname_matches(pattern, hostname) for pattern in rules):
                return reason
        return None
    rule = request.rule
    platform = [{'cidr': cidr, 'protocol': rule['protocol'], 'port_start': 1, 'port_end': 65535}
                for cidr in platform_ranges(settings.NETWORK_PLATFORM_RANGES)]
    mediated = [{'cidr': cidr, 'protocol': rule['protocol'], 'port_start': 1, 'port_end': 65535}
                for cidr in settings.MANDATORY_ADDRESS_MEDIATION]
    for rules, reason in ((platform, 'platform-denied'),
                          (document.company_address_locks, 'company-locked'),
                          (mediated, 'mandatory-mediated'),
                          (document.company_address_restrictions, 'restricted')):
        if _address_overlaps(rule, rules):
            return reason
    return None


def _actor(actor):
    if (not isinstance(actor, Membership) or actor.status != Membership.Status.ACTIVE
            or not actor.has_any_role(NETWORK_ROLES)):
        raise ValidationError("You can't decide access requests. Ask a network administrator.")


def _locked_request(actor, request_id, now):
    """The pending, unexpired request under the tenant lock, or a ValidationError.

    A request of another tenant appears not to exist. The caller ran the lazy
    expiry first, so an overdue request is normally already expired here.
    """
    organization = Organization.objects.select_for_update().get(pk=actor.organization_id)
    row = EgressAccessRequest.objects.select_for_update().filter(
        pk=_uuid(request_id, 'identifier'), organization=organization).first()
    if row is None:
        raise ValidationError('Unknown egress request.')
    if row.state != EgressAccessRequest.State.PENDING:
        raise ValidationError(f'This request is already {row.get_state_display().lower()}.')
    if row.expires_at <= now:
        raise ValidationError('This request has expired.')
    return organization, row


def _chosen_team(row, team, now):
    candidates = [item for item in row.candidate_teams if item in set(active_team_ids(row.subject, now))]
    if not candidates:
        raise ValidationError('The requester no longer belongs to a group this request can grant to.')
    if team is None:
        team = str(row.team_id) if row.team_id else (candidates[0] if len(candidates) == 1 else None)
    if team is None:
        raise ValidationError('Choose the group that receives this grant.')
    team = str(_uuid(team, 'group'))
    if team not in candidates:
        raise ValidationError('That group is not available for this request.')
    return team


def merged_fields(document, row, team):
    """The `create_hostname_policy` fields of the revision carrying the grant,
    or None when the current revision already carries it."""
    if row.kind == EgressAccessRequest.Kind.HOSTNAME:
        grants = {key: list(value) for key, value in document.team_grants.items()}
        current = grants.get(team, [])
        if row.destination in current:
            return None
        grants[team] = sorted({*current, row.destination})
        address_grants = document.team_address_grants
    else:
        address_grants = {key: list(value) for key, value in document.team_address_grants.items()}
        current = address_grants.get(team, [])
        if row.rule in current:
            return None
        address_grants[team] = [*current, dict(row.rule)]
        grants = document.team_grants
    return dict(
        mode=document.mode, company_defaults=document.company_defaults,
        company_restrictions=document.company_restrictions, company_locks=document.company_locks,
        team_grants=grants, company_address_grants=document.company_address_grants,
        company_address_restrictions=document.company_address_restrictions,
        company_address_locks=document.company_address_locks, team_address_grants=address_grants)


def grant_preview(row, team):
    """The exact grant entry an approval for `team` adds to the policy document."""
    if row.kind == EgressAccessRequest.Kind.HOSTNAME:
        return {'team_grants': {team: [row.destination]}}
    return {'team_address_grants': {team: [dict(row.rule)]}}


def grant_delta(organization, document, row, team):
    """The ADR 0120 revision delta an approval for `team` would produce, or
    None when the current revision already carries the grant."""
    from .network_delta import candidate_document, policy_delta
    fields = merged_fields(document, row, team)
    if fields is None:
        return None
    return policy_delta(organization, candidate_document(organization, **fields))


def _merged_document(actor, organization, document, row, team):
    """The revision carrying the grant: the current one when it already does.

    The candidate is compared with the current revision as every editor save
    is (ADR 0120); the counts are stored on the revision and a
    `platform-adjacent` finding refuses the approval.
    """
    from .network_delta import candidate_document, policy_delta, refusal_message
    fields = merged_fields(document, row, team)
    if fields is None:
        return document
    result = policy_delta(organization, candidate_document(organization, **fields))
    if result['refused']:
        _refused(organization, actor, 'policy.egress-approve', 'platform-adjacent')
        raise ValidationError(refusal_message(result))
    return create_hostname_policy(actor, **fields, delta_counts=result['counts'])


def approve(actor, request_id, *, note='', expected_network_revision, team=None, now=None):
    """Approve one pending request and create its group grant.

    The actor holds a network role, is not the requester, and names the
    network revision the page showed. A grant the company ceiling refuses
    raises `ValidationError` and creates no document. Returns the request.
    """
    _actor(actor)
    now = timezone.now() if now is None else now
    expire(now=now, organization=actor.organization)
    return _approve(actor, request_id, note, expected_network_revision, team, now)


@transaction.atomic
def _approve(actor, request_id, note, expected_network_revision, team, now):
    organization, row = _locked_request(actor, request_id, now)
    if row.subject_id == actor.pk:
        _refused(organization, actor, 'policy.egress-approve', 'self-approval')
        raise ValidationError(SELF_APPROVAL_MESSAGE)
    document = current_hostname_policy(organization)
    if document is None or str(expected_network_revision) != str(document.revision):
        raise ValidationError(STALE_MESSAGE)
    team = _chosen_team(row, team, now)
    refusal = ceiling_refusal(row, document)
    if refusal is not None:
        _refused(organization, actor, 'policy.egress-approve', refusal)
        raise ValidationError(CEILING_MESSAGES.get(refusal, CEILING_MESSAGES['restricted']))
    granted = _merged_document(actor, organization, document, row, team)
    row.state = EgressAccessRequest.State.APPROVED
    row.note = note or ''
    row.decided_at = now
    row.decided_by = actor
    row.granted_revision = granted.revision
    row.team_id = team
    row.save()
    return row


def reject(actor, request_id, *, note='', now=None):
    """Reject one pending request; returns it."""
    _actor(actor)
    now = timezone.now() if now is None else now
    expire(now=now, organization=actor.organization)
    return _reject(actor, request_id, note, now)


@transaction.atomic
def _reject(actor, request_id, note, now):
    _, row = _locked_request(actor, request_id, now)
    row.state = EgressAccessRequest.State.REJECTED
    row.note = note or ''
    row.decided_at = now
    row.decided_by = actor
    row.save()
    return row


def expire(*, now=None, limit=100, organization=None):
    """Mark up to `limit` overdue pending requests expired; returns the count.

    Each row moves in its own transaction.
    """
    now = timezone.now() if now is None else now
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValidationError('Egress expiry limit is out of range.')
    overdue = EgressAccessRequest.objects.filter(state=EgressAccessRequest.State.PENDING, expires_at__lte=now)
    if organization is not None:
        overdue = overdue.filter(organization_id=organization.pk)
    count = 0
    for pk in list(overdue.order_by(
            'expires_at', 'id').values_list('pk', flat=True)[:limit]):
        with transaction.atomic():
            row = EgressAccessRequest.objects.select_for_update().filter(
                pk=pk, state=EgressAccessRequest.State.PENDING).first()
            if row is None:
                continue
            row.state = EgressAccessRequest.State.EXPIRED
            row.decided_at = now
            row.save()
            count += 1
    return count
