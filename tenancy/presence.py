"""Presence read for one company in one query (ADR 0178 step 0).

Each ``SessionMembership`` row copies its session's ``auth_seen`` stamp on
every save (``tenancy.session_store``). This module reads the newest stamp of
each active member of one company. It keeps no history: a stamp lives only on
the index row of a live session and goes when the session goes.

This is an application read, not a security boundary. It grants nothing and
does not decide whether a session is current; ``tenancy.sign_in`` still owns
the idle and absolute limits (ADR 0098). Callers authorize the reader first.
"""
import uuid

from django.contrib.sessions.models import Session
from django.conf import settings
from django.db.models import Case, CharField, Exists, F, FloatField, Func, IntegerField, Max, Q, Subquery, Value, When
from django.db.models.functions import Cast, Coalesce, Least
from django.utils import timezone

from .models import Membership, SessionLimitPolicy, SessionMembership


class _MembershipKey(Func):
    """A membership id as the text that sessions store: ``str(uuid)``.

    PostgreSQL casts a uuid to that text. The index column stays bare, so its index is usable.
    """
    output_field = CharField()

    def as_sql(self, compiler, connection, **extra_context):
        return compiler.compile(Cast(self.source_expressions[0], CharField()))


def last_seen_by_membership(organization, now=None):
    """``{membership_id: newest auth_seen}`` for one company, in one query.

    Only active memberships of ``organization`` count, and only sessions that
    have not expired. A member with no such session is absent from the result.
    A session not seen within the sign-in idle limit is no longer current
    (ADR 0098, ``tenancy.sign_in.session_is_current``), so it does not count.
    """
    now = now or timezone.now()
    # The company's own idle limit (None = off), read inside the same query.
    policy_qs = SessionLimitPolicy.objects.filter(organization_id=organization.pk).order_by('-revision')
    idle_expr = Case(
        When(Exists(policy_qs), then=Subquery(policy_qs.values('idle_seconds')[:1])),
        default=Value(settings.SIGN_IN_IDLE_SECONDS, output_field=IntegerField()),
        output_field=IntegerField(),
    )
    ceiling = settings.SIGN_IN_IDLE_CEILING
    idle = (Least(Coalesce(idle_expr, Value(ceiling)), Value(ceiling))
            if ceiling is not None else idle_expr)
    members = (Membership.objects
               .filter(organization_id=organization.pk, status=Membership.Status.ACTIVE)
               .annotate(key=_MembershipKey('pk')).values('key'))
    live = Session.objects.filter(expire_date__gt=now).values('session_key')
    rows = (SessionMembership.objects
            .alias(idle=Cast(idle, FloatField()))
            .filter(membership__in=members, session_key__in=live, last_seen__isnull=False)
            .filter(Q(idle__isnull=True) | Q(last_seen__gte=Value(now.timestamp()) - F('idle')))
            .values('membership').annotate(seen=Max('last_seen')).order_by()
            .values_list('membership', 'seen'))
    return {uuid.UUID(membership): seen for membership, seen in rows}
