"""ADR 0159: one query that fingerprints the sources of one company's node authority.

The node document of a company is built from many tables. The fingerprint reads all of
them in one query: the rows of each source table that the build can read for the
company, and the earliest time in those rows after a given moment. Equal fingerprints
mean equal sources; a time in the rows that has passed means the build can change with
no write (a group membership ends, a login goes idle), so the caller builds again.

This is part of an application guard: the publisher's source check. It is not a
security boundary. Every caller treats a fingerprint error as a change and builds.
A table the build reads must be listed in SOURCES or need no row source of its own.
"""
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone as datetime_timezone

from django.apps import apps
from django.conf import settings
from django.db import connection
from django.db.models import Aggregate, CharField, Count, DateTimeField, Exists, F, Max, Min, OuterRef, Q, Subquery, Value
from django.db.models.functions import JSONObject
from django.utils.dateparse import parse_datetime

# ADR 0159: an entry with no earlier time bound is used for at most this long.
FINGERPRINT_SECONDS = 60


class _Rows(Aggregate):
    """Each row as JSON text. SQLite returns the rows (a read in the process);
    PostgreSQL returns an md5 over the sorted row texts, so no rows cross the wire."""
    function = 'JSON_GROUP_ARRAY'
    output_field = CharField()

    def as_postgresql(self, compiler, connection, **extra):
        sql, params = compiler.compile(self.source_expressions[0])
        return f'md5(string_agg(({sql})::text, chr(30) ORDER BY ({sql})::text))', (*params, *params)


class _RowList(_Rows):
    """Each row as JSON text, on both databases (the few rows decoded in Python)."""

    def as_postgresql(self, compiler, connection, **extra):
        sql, params = compiler.compile(self.source_expressions[0])
        return f'json_agg({sql})::text', params


@dataclass(frozen=True)
class Source:
    model: str
    scope: object  # tenant -> Q over the model
    exclude: tuple = ()  # columns not compared: lease renewals and the publisher's own outputs
    bound_only: tuple = ()  # excluded time columns that are still time bounds
    rows: bool = False  # the rows are decoded in Python (login session stamps)
    aggregates: object = None  # tenant-independent aggregates in place of the rows


def _published_eligibility():
    from .models import DesktopEligibilityPublication
    return Exists(DesktopEligibilityPublication.objects.filter(
        eligibility=OuterRef('pk'), revision=OuterRef('revision'), published=True, audit_acknowledged=True))


def _live_sessions(tenant):
    from .models import DesktopEligibility
    return Q(session_key__in=DesktopEligibility.objects.filter(
        membership__organization_id=tenant, revoked_at__isnull=True).exclude(session_key='').values('session_key'))


def _organization(tenant):
    return Q(organization_id=tenant)


def _restriction_aggregates():
    from .models import AuthorityRecord
    return {'count': Count('pk'), 'revision': Max('revision'),
            'restriction': Max('revision', filter=Q(kind=AuthorityRecord.Kind.RESTRICTION)),
            'unpublished': Count('pk', filter=Q(published=False))}


SOURCES = {
    # The company, its members, their logins, users, and computers.
    'organization': Source('tenancy.Organization', lambda tenant: Q(pk=tenant)),
    'membership': Source('tenancy.Membership', _organization),
    'membership_role': Source('tenancy.MembershipRole', lambda tenant: Q(membership__organization_id=tenant)),
    'user': Source('tenancy.User', lambda tenant: Q(pk__in=apps.get_model('tenancy.Membership').objects.filter(
        organization_id=tenant).values('user_id'))),
    'workspace': Source('workspaces.Workspace', lambda tenant: Q(subject__organization_id=tenant)),
    # A renewal moves only its revision and lease times (revision, validated_at, valid_until),
    # so those are not compared: valid_until is still a time bound (every time column is),
    # and whether the current revision is published is read as its own column. A lease is
    # never shortened without revoked_at or a shorter absolute_login_expiry or
    # session_limit, which are compared (publication/desktop.py).
    'eligibility': Source('publication.DesktopEligibility',
                          lambda tenant: Q(membership__organization_id=tenant, revoked_at__isnull=True),
                          exclude=('revision', 'validated_at', 'valid_until'), bound_only=('valid_until',)),
    'session': Source('sessions.Session', _live_sessions, rows=True),
    'schedule_authority': Source('publication.ScheduleAuthority', lambda tenant: Q(membership__organization_id=tenant)),
    'room_turn_authority': Source('publication.RoomTurnAuthority',
                                  lambda tenant: Q(membership__organization_id=tenant)),
    'app_wake_authority': Source('publication.AppWakeAuthority', lambda tenant: Q(membership__organization_id=tenant)),
    'room': Source('tenancy.Room', _organization),
    'room_member': Source('tenancy.RoomMember', lambda tenant: Q(room__organization_id=tenant)),
    'room_bot': Source('tenancy.RoomBot', lambda tenant: Q(room__organization_id=tenant)),
    # The publisher allocates node_revision, an output. pending_barrier_revision is read by the
    # eligibility refresh, not by the build or the check; the publisher clears it after a
    # publication, and the restriction mark itself is compared through authority_record.
    'world_assignment': Source('tenancy.WorldAssignment', _organization),
    'tenant_authority': Source('publication.TenantAuthority', _organization,
                               exclude=('node_revision', 'pending_barrier_revision')),
    'authority_record': Source('publication.AuthorityRecord', _organization, aggregates=_restriction_aggregates),
    # Groups and their members.
    'team': Source('tenancy.Team', _organization),
    'team_membership': Source('tenancy.PolicyTeamMembership', lambda tenant: Q(team__organization_id=tenant)),
    # Model settings (ADR 0067, 0083, 0148).
    'model_selection': Source('tenancy.ModelSelection', _organization),
    'model_endpoint': Source('tenancy.ModelEndpoint', _organization),
    'model_endpoint_test': Source('tenancy.ModelEndpointTest', _organization),
    'model_provider_key': Source('tenancy.ModelProviderKey', _organization),
    'model_key': Source('tenancy.ModelKey', _organization),
    'model_access_policy': Source('tenancy.ModelAccessPolicy', _organization),
    'group_model_policy': Source('tenancy.GroupModelPolicy', _organization),
    'bot_model_choice': Source('tenancy.BotModelChoice', _organization),
    'review_policy': Source('tenancy.ReviewPolicy', _organization),
    'review_model_selection': Source('tenancy.ReviewModelSelection', _organization),
    'regulated_profile': Source('tenancy.RegulatedProfileRevision', _organization),
    # Network policy (ADR 0120).
    'hostname_policy': Source('tenancy.HostnamePolicyDocument', _organization),
    'network_observation': Source('tenancy.NetworkPolicyObservation', _organization),
    # Content catalog sources are also checked by the safety sweep.
    'platform_skill': Source('tenancy.PlatformSkill', lambda tenant: Q()),
    'tenant_skill': Source('tenancy.TenantSkillRevision', _organization),
    # Subject policy (managed policy profile, rules, exceptions, the group computer settings).
    'policy_profile': Source('tenancy.PolicyProfile', _organization),
    'policy_rule': Source('tenancy.ManagedPolicyRule', _organization),
    'policy_exception': Source('tenancy.ManagedPolicyException', _organization),
    'group_device_ssh': Source('tenancy.GroupDeviceSshPolicy', _organization),
    # Connector grants and the connectors of each route (ADR 0156).
    'connector': Source('tenancy.Connector', _organization),
    'connector_grant': Source('tenancy.ConnectorGrant', _organization),
}


def _extension_sources():
    """docs/editions.md: the company tables of an extension's features that its build reads (the named part
    ``publication_sources``), each scoped to the company. The open edition has none."""
    from workspaces.extensions import provided
    part = provided('publication_sources')
    return {} if part is None else {name: Source(model, _organization) for name, model in part.COMPANY_SOURCES.items()}


SOURCES.update(_extension_sources())


@dataclass(frozen=True)
class Fingerprint:
    digest: str
    bound: datetime | None  # the earliest source time after `since`, or None
    parts: dict = field(default_factory=dict)  # source names and digests only


def _subquery(name, source, tenant, since, renewable_bounds=True):
    model = apps.get_model(source.model)
    rows = model.objects.filter(source.scope(tenant)).order_by()
    if source.aggregates is not None:
        value = JSONObject(**source.aggregates())
    else:
        columns = {field.attname: F(field.attname) for field in model._meta.concrete_fields
                   if field.attname not in source.exclude}
        if source.model == 'publication.DesktopEligibility':
            rows = rows.annotate(fingerprint_published=_published_eligibility())
            columns['published'] = F('fingerprint_published')
        times = {f'after_{field.attname}': Min(field.attname, filter=Q(**{f'{field.attname}__gt': since}))
                 for field in model._meta.concrete_fields if isinstance(field, DateTimeField)
                 and (field.attname not in source.exclude or
                      (renewable_bounds and field.attname in source.bound_only))}
        aggregate = _RowList if source.rows else _Rows
        value = JSONObject(rows=aggregate(JSONObject(**columns)), **times)
    return Subquery(rows.annotate(fingerprint_group=Value(1)).values('fingerprint_group').annotate(
        fingerprint=value).values('fingerprint')[:1])


def _time(value):
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, datetime_timezone.utc)
    parsed = parse_datetime(str(value).replace(' ', 'T', 1)) if isinstance(value, str) else None
    if parsed is None:
        raise ValueError('Unreadable source time.')
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=datetime_timezone.utc)


def _session_bounds(rows):
    """ADR 0098: a login ends at its idle and absolute limits with no write."""
    from django.contrib.sessions.models import Session
    from tenancy.session_limits import of_session
    from tenancy.sign_in import AUTH_AT, AUTH_SEEN
    for row in rows:
        # Decoded as source_is_current decodes the row; With the session's own limits.
        data = Session(session_data=row['session_data']).get_decoded()
        idle, absolute = of_session(data)
        for stamp, limit in ((AUTH_AT, absolute), (AUTH_SEEN, idle)):
            if limit is not None and type(data.get(stamp)) in (int, float):
                yield _time(data[stamp] + limit)


def _login_row(row):
    """The compared part of one login session row (ADR 0162 amendment, 2026-10-22).

    The encoded data carries its signing time and the activity stamp, which change
    on saves that do not change publication. They are not compared; the activity
    stamp still sets the idle time limit above, and every renewal reads it.
    """
    from django.contrib.sessions.models import Session
    from tenancy.session_store import publication_fields
    data = Session(session_data=row['session_data']).get_decoded()
    return {'session_key': row['session_key'], 'expire_date': row['expire_date'], 'login': publication_fields(data)}


def _settings_stamp():
    """Inputs outside the database: Django settings (fixed for the life of a process, but a
    test may override them) and the environment the build modules read at import."""
    import os
    values = [(name, repr(getattr(settings, name))) for name in dir(settings) if name.isupper()]
    values.append(('LOCAL_LLM_MODEL', os.environ.get('LOCAL_LLM_MODEL')))
    return hashlib.sha256(repr(sorted(values)).encode()).hexdigest()


def _query(tenant, since, renewable_bounds):
    from tenancy.models import Organization
    return Organization.objects.filter(pk=tenant).values(**{
        'source_' + name: _subquery(name, source, tenant, since, renewable_bounds)
        for name, source in SOURCES.items()}).order_by('pk')[:1]


def _compiled(tenant, since, renewable_bounds):
    query = _query(tenant, since, renewable_bounds)
    return query.query.get_compiler(using=query.db).as_sql()


def _bound(tenant, since):
    """The company key and the time as the compiled statement binds them."""
    from tenancy.models import Organization
    return (Organization._meta.pk.get_db_prep_value(tenant, connection),
            DateTimeField().get_db_prep_value(since, connection))


# The statement text depends only on the sources and renewable_bounds, and building it took about 45 ms of
# the 50 ms of a call. Each process builds it once for each key and then binds the company key and the time.
_STATEMENTS = {}


def _statement(renewable_bounds):
    """(sql, params, slots) with a slot of 0 or 1 at each parameter that is the company key or the time, or None when
    two compilations with different values do not agree on the slots (the caller then compiles each call)."""
    key = (connection.vendor, connection.alias, renewable_bounds)
    if key not in _STATEMENTS:
        import uuid
        first = (uuid.uuid4(), datetime(2001, 2, 3, 4, 5, 6, 789012, datetime_timezone.utc))
        second = (uuid.uuid4(), datetime(2002, 3, 4, 5, 6, 7, 890123, datetime_timezone.utc))
        (sql, params), (other_sql, other_params) = (_compiled(*values, renewable_bounds) for values in (first, second))
        bound = [_bound(*values) for values in (first, second)]
        slots = [next((index for index in (0, 1) if left == bound[0][index] and right == bound[1][index]), None)
                 for left, right in zip(params, other_params, strict=False)]
        agree = (sql == other_sql and len(params) == len(other_params) and 0 in slots and 1 in slots
                 and all(slot is not None or left == right
                         for slot, left, right in zip(slots, params, other_params, strict=True)))
        _STATEMENTS[key] = (sql, tuple(params), tuple(slots)) if agree else None
    return _STATEMENTS[key]


def _source_values(tenant, since, renewable_bounds):
    """The source columns of one company, or None when it does not exist."""
    statement = _statement(renewable_bounds)
    if statement is None:
        return next(iter(_query(tenant, since, renewable_bounds)), None)
    sql, params, slots = statement
    bound = _bound(tenant, since)
    with connection.cursor() as cursor:
        cursor.execute(sql, [param if slot is None else bound[slot] for param, slot in zip(params, slots, strict=True)])
        row = cursor.fetchone()
        names = [column[0] for column in cursor.description]
    return None if row is None else dict(zip(names, row, strict=True))


def fingerprint(tenant, *, since, renewable_bounds=True):
    """The fingerprint of one company's sources, or None when the company does not exist."""
    values = _source_values(tenant, since, renewable_bounds)
    if values is None:
        return None
    digest = hashlib.sha256(f'{connection.vendor};{_settings_stamp()};'.encode())
    bounds, parts = [], {}
    for name in sorted(SOURCES):
        value = values['source_' + name]
        if isinstance(value, str):
            value = json.loads(value)
        if value is None:
            parts[name] = hashlib.sha256(f'{name}:none;'.encode()).hexdigest()
            digest.update(f'{name}:none;'.encode())
            continue
        if not isinstance(value, dict):
            raise ValueError('Unreadable source fingerprint.')
        rows = value.pop('rows', None)
        if isinstance(rows, str) and not SOURCES[name].rows and connection.vendor == 'postgresql':
            part = rows  # an md5 over the sorted row texts
        else:
            if isinstance(rows, str):
                rows = json.loads(rows)
            rows = rows or []
            if SOURCES[name].rows:
                bounds += list(_session_bounds(rows))
                rows = [_login_row(row) for row in rows]
            part = sorted(json.dumps(row, sort_keys=True, separators=(',', ':')) for row in rows)
        aggregates = {key: item for key, item in value.items() if not key.startswith('after_')}
        bounds += [_time(item) for key, item in value.items() if key.startswith('after_') and item is not None]
        encoded = json.dumps([name, part, aggregates], sort_keys=True, separators=(',', ':')).encode()
        parts[name] = hashlib.sha256(encoded).hexdigest()
        digest.update(encoded)
        digest.update(b';')
    later = [item for item in bounds if item is not None and item > since]
    return Fingerprint(digest.hexdigest(), min(later) if later else None, parts)


@dataclass(frozen=True)
class Held:
    """What a full build or check established, under which fingerprint, until when."""
    digest: str
    since: datetime
    expires: datetime
    document: str  # sha256 of the document bytes it established

    def holds(self, current, now, document):
        return (current is not None and current.digest == self.digest and document == self.document
                and now < self.expires and (current.bound is None or now < current.bound))


def held(current, since, document, *, expires=None):
    limit = since + timedelta(seconds=FINGERPRINT_SECONDS)
    return Held(current.digest, since, min(limit, expires) if expires is not None else limit,
                hashlib.sha256(document).hexdigest())
