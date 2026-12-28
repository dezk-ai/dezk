"""Durable desktop eligibility and issuer subset under ADR 0020.

This module belongs to the trusted asynchronous publisher, not the desktop data
path. It does not qualify distributed publication recovery or renew a guest.
"""
import hashlib
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.models import Session
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from tenancy.models import Membership
from tenancy.sign_in import session_is_current
from workspaces.edition import audit_accepted
from workspaces.models import Workspace
from .models import (AppWakeAuthority, AuthorityRecord, DesktopEligibility, DesktopEligibilityPublication, RoomTurnAuthority,
                     ScheduleAuthority, TenantAuthority)
from .services import LeaseDenied, acknowledge_audit_and_publish, reserve_authority_change


def eligibility_workspace(enrollment):
    """The workspace an eligibility's owner names: the member's computer, or
    for a room turn (ADR 0133) the turn's own fresh workspace."""
    if enrollment.room_turn_id is not None:
        return str(enrollment.room_turn.workspace)
    return str(enrollment.workspace_id)


def standing_eligibility(enrollment):
    """An eligibility that stands for a schedule, a room turn, or an app wake, not a login."""
    return (enrollment.schedule_id is not None or enrollment.room_turn_id is not None
            or enrollment.app_wake_id is not None)


def owner_of(enrollment):
    return {'tenant': str(enrollment.membership.organization_id), 'subject': str(enrollment.membership_id),
            'workspace': eligibility_workspace(enrollment)}


def source_is_current(enrollment, now, *, sources=None):
    """Read current committed sources; never infer authority from prior eligibility."""
    if enrollment.schedule_id is not None:
        return schedule_is_current(enrollment, now, sources=sources)
    if enrollment.room_turn_id is not None:
        return room_turn_is_current(enrollment, now, sources=sources)
    if enrollment.app_wake_id is not None:
        return app_wake_is_current(enrollment, now, sources=sources)
    session = (sources.sessions.get(enrollment.session_key) if sources is not None else
               Session.objects.select_for_update().filter(session_key=enrollment.session_key, expire_date__gt=now).first())
    # The 30-minute edge window (session_limit) is a lease that only this
    # publisher moves forward, not a login limit. While the publisher is down,
    # the edge stops at that window, which fails closed. A lapsed window must
    # not retire the login: a server restart or recovery longer than the window's
    # last ten minutes signed the desktop app and the page out. The next
    # refresh opens a new window (refresh_values) while the login is within
    # ADR 0098's idle and absolute limits.
    if session is None or session.expire_date <= now or now >= enrollment.absolute_login_expiry:
        return False
    data = session.get_decoded()
    # ADR 0098: an idle or over-age login stops renewing, so edge authority
    # ends with it even when the page makes no further request.
    if not session_is_current(data, now.timestamp()):
        return False
    from tenancy.session_limits import of_session
    enrollment._source_login_expiry = session.expire_date
    enrollment._unlimited_session = of_session(data)[1] is None
    user = enrollment.user
    return bool(user.is_active and data.get(SESSION_KEY) == str(user.pk)
                and constant_time_compare(data.get(HASH_SESSION_KEY, ''), user.get_session_auth_hash())
                and data.get('company_membership') == str(enrollment.membership_id)
                and data.get('desktop_epoch', 1) == enrollment.epoch
                and enrollment.membership.user_id == user.pk
                and enrollment.membership.status == Membership.Status.ACTIVE
                # ADR 0109: a locked company's logins end on the next cycle.
                and enrollment.membership.organization.locked_at is None
                and enrollment.workspace.subject_id == enrollment.membership_id
                and enrollment.workspace.desired_state not in (Workspace.State.SUSPENDED, Workspace.State.DELETED)
                and enrollment.workspace.observed_state not in (Workspace.State.SUSPENDED, Workspace.State.DELETED)
                and enrollment.permission_ceiling == {'workspace': enrollment.workspace.authority_revision})


def schedule_is_current(enrollment, now, *, sources=None):
    """ADR 0053: a schedule's authority stands while the schedule stands and
    its owner keeps the standing to have it run. The proposing login is not
    consulted."""
    authority = (sources.schedules.get(enrollment.schedule_id) if sources is not None else
                 ScheduleAuthority.objects.select_for_update().filter(pk=enrollment.schedule_id).first())
    if authority is None or authority.revoked_at is not None or now >= authority.ends_at:
        return False
    enrollment._source_login_expiry = authority.ends_at
    membership, workspace = enrollment.membership, enrollment.workspace
    # A permission revision change ends this eligibility as a login's would;
    # the authority stands, and the publisher enrols it again under the new
    # revision, so the wake runs under current permissions.
    return bool(enrollment.user.is_active
                and enrollment.permission_ceiling == {'workspace': workspace.authority_revision}
                and membership.user_id == enrollment.user_id
                and membership.status == Membership.Status.ACTIVE
                and membership.organization.locked_at is None
                and workspace.subject_id == enrollment.membership_id
                and authority.membership_id == enrollment.membership_id
                and authority.workspace_id == enrollment.workspace_id
                and workspace.desired_state not in (Workspace.State.SUSPENDED, Workspace.State.DELETED)
                and workspace.observed_state not in (Workspace.State.SUSPENDED, Workspace.State.DELETED))


def room_turn_is_current(enrollment, now, *, sources=None):
    """ADR 0133: a room turn's authority stands while the turn is unanswered,
    the owner keeps the standing to run bots, the bot is still accepted in the
    room, and the owner is still a member of it."""
    from tenancy.models import RoomBot, RoomMember
    authority = (sources.turns.get(enrollment.room_turn_id) if sources is not None else
                 RoomTurnAuthority.objects.select_for_update().filter(pk=enrollment.room_turn_id).first())
    if authority is None or authority.revoked_at is not None or now >= authority.ends_at:
        return False
    enrollment._source_login_expiry = authority.ends_at
    membership, workspace = enrollment.membership, enrollment.workspace
    if sources is not None:
        participant = (authority.room_bot_id, authority.room_id, authority.membership_id) in sources.bots
        present = (authority.room_id, authority.membership_id) in sources.members
    else:
        participant = RoomBot.objects.filter(pk=authority.room_bot_id, room_id=authority.room_id, room__deleted_at=None,
                                             owner_id=authority.membership_id, state=RoomBot.State.ACCEPTED).exists()
        present = RoomMember.objects.filter(room_id=authority.room_id, membership_id=authority.membership_id,
                                            left_at=None).exists()
    return bool(enrollment.user.is_active
                and enrollment.permission_ceiling == {'workspace': workspace.authority_revision}
                and membership.user_id == enrollment.user_id
                and membership.status == Membership.Status.ACTIVE
                and membership.organization.locked_at is None
                and workspace.subject_id == enrollment.membership_id
                and authority.membership_id == enrollment.membership_id
                and participant and present
                and workspace.desired_state not in (Workspace.State.SUSPENDED, Workspace.State.DELETED)
                and workspace.observed_state not in (Workspace.State.SUSPENDED, Workspace.State.DELETED))


def app_wake_is_current(enrollment, now, *, sources=None):
    """ADR 0138 amendment of 2026-11-07: an app wake's authority stands until it ends
    or is revoked, and while its owner keeps the standing to have the computer run. The app's
    stop or a change away from members-only revokes the authority in the same transaction, so
    the app row is not read here."""
    authority = (sources.app_wakes.get(enrollment.app_wake_id) if sources is not None else
                 AppWakeAuthority.objects.select_for_update().filter(pk=enrollment.app_wake_id).first())
    if authority is None or authority.revoked_at is not None or now >= authority.ends_at:
        return False
    enrollment._source_login_expiry = authority.ends_at
    membership, workspace = enrollment.membership, enrollment.workspace
    return bool(enrollment.user.is_active
                and enrollment.permission_ceiling == {'workspace': workspace.authority_revision}
                and membership.user_id == enrollment.user_id
                and membership.status == Membership.Status.ACTIVE
                and membership.organization.locked_at is None
                and workspace.subject_id == enrollment.membership_id
                and authority.membership_id == enrollment.membership_id
                and authority.workspace_id == enrollment.workspace_id
                and workspace.desired_state not in (Workspace.State.SUSPENDED, Workspace.State.DELETED)
                and workspace.observed_state not in (Workspace.State.SUSPENDED, Workspace.State.DELETED))


# An app wake authority lasts this long. A visit gets a new one when less than
# APP_WAKE_RENEW_BELOW is left, which is more than the bot session bound (4 hours),
# so a computer held for the app never outlives the authority it was woken under.
APP_WAKE_SECONDS = 24 * 3600
APP_WAKE_RENEW_BELOW = timedelta(hours=5)


def app_wake_digest(token):
    return hashlib.sha256(('app-wake-authority:' + token).encode()).hexdigest()


@transaction.atomic
def enroll_app_wake(app, now=None):
    """The eligibility digest under which a visit to `app` wakes its owner's computer: the
    live one, or a new authority when the live one ends within APP_WAKE_RENEW_BELOW. Called
    only by the control plane: when it issues a colleague's visit to an active members-only
    app, or for the record of an app that an extension wakes. An older
    authority stands until it ends."""
    now = now or timezone.now()
    member = app.membership
    workspace = Workspace.objects.filter(subject=member).first()
    if workspace is None:
        raise LeaseDenied('The app owner has no workspace.')
    live = DesktopEligibility.objects.select_for_update().filter(
        app_wake__app=app, app_wake__revoked_at__isnull=True, app_wake__ends_at__gt=now + APP_WAKE_RENEW_BELOW,
        revoked_at__isnull=True, workspace=workspace).order_by('-app_wake__ends_at').first()
    if live is not None:
        return live
    TenantAuthority.objects.select_for_update().get_or_create(organization_id=member.organization_id)
    ends_at = now + timedelta(seconds=APP_WAKE_SECONDS)
    authority = AppWakeAuthority.objects.create(app=app, membership=member, workspace=workspace, ends_at=ends_at)
    enrollment = DesktopEligibility.objects.create(session_digest=app_wake_digest(secrets.token_hex(32)), session_key='',
        user=member.user, membership=member, workspace=workspace, epoch=1, csrf=secrets.token_hex(16),
        permission_ceiling={'workspace': workspace.authority_revision}, absolute_login_expiry=ends_at,
        session_limit=ends_at, validated_at=now, valid_until=min(ends_at, now + timedelta(seconds=30)),
        revision=1, app_wake=authority)
    if not source_is_current(enrollment, now):
        raise LeaseDenied('App wake authority sources unavailable.')
    _reserve_eligibility(enrollment)
    return enrollment


# The stored end reasons of an app's wake authority: the app stopped, its visibility changed, or an extension's
# rule ended it (the stored value 'policy').
APP_WAKE_END_REASONS = ('stopped', 'visibility', 'policy')


@transaction.atomic
def revoke_app_wakes(app, reason):
    """End every wake authority of an app for one of the stored end reasons."""
    if reason not in APP_WAKE_END_REASONS:
        raise LeaseDenied('Unknown app wake end reason.')
    # Eligibility rows before the authorities, as refresh takes them.
    enrollments = list(DesktopEligibility.objects.select_for_update().select_related(
        'user', 'membership', 'workspace').filter(app_wake__app=app, revoked_at__isnull=True))
    now = timezone.now()
    AppWakeAuthority.objects.select_for_update().filter(app=app, revoked_at__isnull=True).update(
        revoked_at=now, revocation_reason=reason)
    for enrollment in enrollments:
        _tombstone(enrollment, 'source-restriction', now)


def room_turn_digest(token):
    return hashlib.sha256(('room-turn-authority:' + token).encode()).hexdigest()


@transaction.atomic
def enroll_room_turn(turn, member, workspace, *, room, room_bot, asker, ends_at):
    """Create the authority one room turn runs under (ADR 0133), with an
    eligibility row the publishers refresh like a schedule's. Called only by
    the trusted content publisher. The turn's own fresh workspace is chosen
    here, once, and never reused."""
    now = timezone.now()
    if workspace.subject_id != member.pk:
        raise LeaseDenied('Room turn owner mismatch.')
    list(DesktopEligibility.objects.select_for_update().filter(room_turn_id=turn, revoked_at__isnull=True))
    authority = RoomTurnAuthority.objects.select_for_update().filter(pk=turn).first()
    if authority is not None:
        if authority.revoked_at is not None:
            raise LeaseDenied('Room turn authority ended.')
        if (authority.membership_id, authority.room_bot_id) != (member.pk, room_bot.pk):
            raise LeaseDenied('Room turn authority binding changed.')
        live = DesktopEligibility.objects.select_for_update().filter(room_turn=authority, revoked_at__isnull=True).first()
        if live is not None:
            return live
        ends_at = authority.ends_at
    else:
        ends_at = min(ends_at, now + timedelta(hours=1))
        TenantAuthority.objects.select_for_update().get_or_create(organization_id=member.organization_id)
        authority = RoomTurnAuthority.objects.create(turn=turn, membership=member, room=room, room_bot=room_bot,
                                                     asker=asker, workspace=uuid4(), ends_at=ends_at)
    if ends_at <= now + timedelta(seconds=60):
        raise LeaseDenied('Room turn authority would end at once.')
    token = secrets.token_hex(32)
    enrollment = DesktopEligibility.objects.create(session_digest=room_turn_digest(token), session_key='',
        user=member.user, membership=member, workspace=workspace, epoch=1, csrf=secrets.token_hex(16),
        permission_ceiling={'workspace': workspace.authority_revision}, absolute_login_expiry=ends_at,
        session_limit=ends_at, validated_at=now, valid_until=min(ends_at, now + timedelta(seconds=30)),
        revision=1, room_turn=authority)
    if not source_is_current(enrollment, now):
        raise LeaseDenied('Room turn authority sources unavailable.')
    _reserve_eligibility(enrollment)
    return enrollment


@transaction.atomic
def revoke_room_turn(turn, reason):
    """End a room turn's authority: answered, failed, or a restriction."""
    if reason not in ('ended', 'answered', 'failed', 'expired', 'source-restriction'):
        raise LeaseDenied('Unknown room turn end reason.')
    enrollments = list(DesktopEligibility.objects.select_for_update().select_related(
        'user', 'membership', 'workspace').filter(room_turn_id=turn, revoked_at__isnull=True))
    authority = RoomTurnAuthority.objects.select_for_update().filter(pk=turn).first()
    if authority is None:
        return None
    now = timezone.now()
    if authority.revoked_at is None:
        authority.revoked_at, authority.revocation_reason = now, reason
        authority.save(update_fields=('revoked_at', 'revocation_reason'))
    for enrollment in enrollments:
        _tombstone(enrollment, 'source-restriction', now)
    return authority


def schedule_digest(token):
    return hashlib.sha256(('schedule-authority:' + token).encode()).hexdigest()


@transaction.atomic
def enroll_schedule(schedule, member, workspace, *, conversation, proposer_session_digest, proposer_run,
                    permission_revision, ends_at, extend=False):
    """Create the standing authority of a schedule the bot proposed under the
    owner's login (ADR 0053), with an eligibility row the publishers refresh
    like a login's. Called only by the trusted content publisher. Returns the
    eligibility; its digest is that of a token nothing else ever holds."""
    now = timezone.now()
    if workspace.subject_id != member.pk:
        raise LeaseDenied('Schedule owner mismatch.')
    # The publisher's order: the schedule's eligibility rows before the
    # schedule authority, which refresh takes through schedule_is_current.
    list(DesktopEligibility.objects.select_for_update().filter(schedule_id=schedule, revoked_at__isnull=True))
    authority = ScheduleAuthority.objects.select_for_update().filter(pk=schedule).first()
    if authority is not None:
        if authority.revoked_at is not None:
            raise LeaseDenied('Schedule authority ended.')
        if (authority.membership_id, authority.workspace_id) != (member.pk, workspace.pk):
            raise LeaseDenied('Schedule authority binding changed.')
        capped = min(ends_at, now + timedelta(days=31))
        extended = extend and capped > authority.ends_at + timedelta(seconds=1)
        if authority.conversation != UUID(str(conversation)) or extended:
            # Reset moves the routine, or a background job asked a question and
            # needs its standing window extended. End the old eligibility first.
            for enrollment in DesktopEligibility.objects.select_for_update().filter(
                    schedule=authority, revoked_at__isnull=True):
                _tombstone(enrollment, 'source-restriction', now)
            updates = []
            if authority.conversation != UUID(str(conversation)):
                authority.conversation = conversation
                updates.append('conversation')
            if extended:
                authority.ends_at = capped
                updates.append('ends_at')
            authority.save(update_fields=tuple(updates))
        live = DesktopEligibility.objects.select_for_update().filter(schedule=authority, revoked_at__isnull=True).first()
        if live is not None:
            return live
        ends_at = authority.ends_at
    else:
        ends_at = min(ends_at, now + timedelta(days=31))
        TenantAuthority.objects.select_for_update().get_or_create(organization_id=member.organization_id)
        authority = ScheduleAuthority.objects.create(schedule=schedule, membership=member, workspace=workspace,
            conversation=conversation, proposer_session_digest=proposer_session_digest, proposer_run=proposer_run,
            proposal_permission_revision=permission_revision, ends_at=ends_at)
    if ends_at <= now + timedelta(seconds=60):
        raise LeaseDenied('Schedule authority would end at once.')
    # A fresh token per eligibility: a re-enrolment after a permission change
    # is a new digest, so no consumer sees one digest change its revision.
    token = secrets.token_hex(32)
    enrollment = DesktopEligibility.objects.create(session_digest=schedule_digest(token), session_key='',
        user=member.user, membership=member, workspace=workspace, epoch=1, csrf=secrets.token_hex(16),
        permission_ceiling={'workspace': workspace.authority_revision}, absolute_login_expiry=ends_at,
        session_limit=ends_at, validated_at=now, valid_until=min(ends_at, now + timedelta(seconds=30)),
        revision=1, schedule=authority)
    if not source_is_current(enrollment, now):
        raise LeaseDenied('Schedule authority sources unavailable.')
    _reserve_eligibility(enrollment)
    return enrollment


@transaction.atomic
def revoke_schedule(schedule, reason):
    """End a schedule's authority: cancel, the last firing, or a restriction."""
    if reason not in ('ended', 'canceled', 'fired', 'expired', 'source-restriction', 'permissions-changed', 'session-ended'):
        raise LeaseDenied('Unknown schedule end reason.')
    # Eligibility rows before the schedule authority, as refresh takes them.
    enrollments = list(DesktopEligibility.objects.select_for_update().select_related(
        'user', 'membership', 'workspace').filter(schedule_id=schedule, revoked_at__isnull=True))
    authority = ScheduleAuthority.objects.select_for_update().filter(pk=schedule).first()
    if authority is None:
        return None
    now = timezone.now()
    if authority.revoked_at is None:
        authority.revoked_at, authority.revocation_reason = now, reason
        authority.save(update_fields=('revoked_at', 'revocation_reason'))
    for enrollment in enrollments:
        _tombstone(enrollment, 'source-restriction', now)  # the schedule's own reason is on the authority
    return authority


def _load(digest):
    # The same rows locked as before; the organization is read, not locked. The lock is FOR NO KEY UPDATE: the
    # foreign-key check of a company change that commits a row of this user or member does not wait for it.
    return DesktopEligibility.objects.select_for_update(
        of=('self', 'user', 'membership', 'workspace'), no_key=True).select_related(
        'user', 'membership__organization', 'workspace').get(session_digest=digest)


def restriction_hwm(organization_id):
    return AuthorityRecord.objects.filter(organization_id=organization_id,
        kind=AuthorityRecord.Kind.RESTRICTION).aggregate(value=Max('revision'))['value'] or 0


def restriction_pending(authority):
    # One complete node document carries the restriction mark and the
    # refreshed logins together, and the node store admits nothing from
    # a document behind the mark it was told to require; there is no
    # consumer that could hold widened eligibility on a stale snapshot.
    # Nothing acknowledges the barrier: it stands until the published
    # node document carries the mark.
    barrier = authority.pending_barrier_revision
    if barrier is None:
        return False
    from workspaces.node_authority import NodeAuthorityDocument
    from .models import NodeAuthorityPublication
    row = NodeAuthorityPublication.objects.filter(
        organization_id=authority.organization_id).order_by('-updated_at').first()
    if row is None:
        return True
    if NodeAuthorityDocument.decode(bytes(row.document)).restriction_high_water < barrier:
        return True
    # The published document carries the mark: the barrier is satisfied.
    # Left standing, it made every later refresh of every login decode the
    # whole document. The caller holds the tenant authority row; a new
    # restriction sets a new barrier.
    authority.pending_barrier_revision = None
    authority.save(update_fields=('pending_barrier_revision',))
    return False


def _tombstone(enrollment, reason, now):
    if enrollment.revoked_at is not None:
        return enrollment
    reserve_authority_change(organization_id=enrollment.membership.organization_id,
        kind=AuthorityRecord.Kind.RESTRICTION,
        payload={'operation': 'desktop-revoke', 'session_digest': enrollment.session_digest, 'reason': reason})
    enrollment.revoked_at, enrollment.valid_until = now, now
    enrollment.revocation_reason = reason
    enrollment.revision += 1
    enrollment.save(update_fields=('revoked_at', 'valid_until', 'revocation_reason', 'revision'))
    return enrollment


def _retire_source_loss(enrollment, now):
    """Use the advertised deadline for natural expiry; barrier every early loss."""
    expiry = min(enrollment.absolute_login_expiry, enrollment.session_limit)
    published_payloads = DesktopEligibilityPublication.objects.filter(
        eligibility=enrollment, published=True).values_list('payload', flat=True)
    if (not standing_eligibility(enrollment) and now >= expiry
            and enrollment.valid_until <= expiry
            and all(type(payload) is dict
                    and type(payload.get('valid_until')) in (int, float)
                    and payload['valid_until'] <= expiry.timestamp()
                    for payload in published_payloads)):
        enrollment.revoked_at = enrollment.valid_until = now
        enrollment.revocation_reason = 'session-expired'
        enrollment.revision += 1
        enrollment.save(update_fields=('revoked_at', 'valid_until', 'revocation_reason', 'revision'))
        return enrollment
    return _tombstone(enrollment, 'source-restriction', now)


# The payload fields a renewal may move; any other difference from the last
# published payload is a change and goes to the audit sink.
_LEASE_FIELDS = frozenset({'eligibility_revision', 'validated_at', 'valid_until'})
# A login's edge authority runs in 30-minute windows. While the login itself is
# within ADR 0098's idle and absolute limits (source_is_current checks them on
# every refresh), the window moves forward before it closes; a fixed window
# signed members out every 30 minutes mid-use (2026-09-29).
LOGIN_WINDOW = timedelta(minutes=30)
LOGIN_WINDOW_RENEW_BELOW = timedelta(minutes=10)


def _reserve_eligibility(enrollment, *, renewal=False):
    payload = eligibility_payload(enrollment)
    if renewal:
        previous = DesktopEligibilityPublication.objects.filter(eligibility=enrollment, published=True).order_by('-revision').first()
        renewal = eligibility_renews(payload, previous)
    return DesktopEligibilityPublication.objects.create(eligibility=enrollment,
        organization_id=enrollment.membership.organization_id, revision=enrollment.revision,
        payload=payload, renewal=bool(renewal))


def eligibility_payload(enrollment):
    return {'operation': 'desktop-eligibility', 'session_digest': enrollment.session_digest,
            'owner': owner_of(enrollment), 'eligibility_revision': enrollment.revision,
            'permission_ceiling': enrollment.permission_ceiling,
            'absolute_login_expiry': enrollment.absolute_login_expiry.timestamp(),
            'session_limit': enrollment.session_limit.timestamp(),
            'validated_at': enrollment.validated_at.timestamp(), 'valid_until': enrollment.valid_until.timestamp()}


def eligibility_renews(payload, previous):
    # A later login window is routine renewal; an earlier window is a change.
    return previous is not None and all(
        payload.get(key) == previous.payload.get(key) for key in set(payload) | set(previous.payload)
        if key not in _LEASE_FIELDS and key != 'session_limit') and (
        type(previous.payload.get('session_limit')) in (int, float)
        and payload['session_limit'] >= previous.payload['session_limit'])


def refresh_values(enrollment, now):
    enrollment.validated_at = now
    roll = getattr(enrollment, '_unlimited_session', False) and enrollment.absolute_login_expiry - now < LOGIN_WINDOW
    enrollment.absolute_login_expiry = (enrollment._source_login_expiry if roll
                                        else min(enrollment.absolute_login_expiry, enrollment._source_login_expiry))
    if not standing_eligibility(enrollment) and enrollment.session_limit - now < LOGIN_WINDOW_RENEW_BELOW:
        enrollment.session_limit = max(enrollment.session_limit,
                                       min(now + LOGIN_WINDOW, enrollment.absolute_login_expiry))
    enrollment.valid_until = min(now + timedelta(seconds=30), enrollment.absolute_login_expiry, enrollment.session_limit)
    enrollment.revision += 1


@transaction.atomic
def enroll_desktop(request, member, workspace, csrf):
    """Called only by the authenticated, CSRF-protected trusted web adapter.

    ``csrf`` is the token of a first enrollment; the returned enrollment's
    ``csrf`` is the login's published token, which the caller answers with."""
    now = timezone.now()
    if member.user_id != request.user.pk or workspace.subject_id != member.pk:
        raise LeaseDenied('Enrollment owner mismatch.')
    # Lock order is the publisher's: the eligibility row, then the login's
    # session row, then the tenant's authority. Saving the session first took
    # its row ahead of the eligibility row and deadlocked against a
    # concurrent refresh of the same login on PostgreSQL.
    digest = hashlib.sha256(request.session.session_key.encode()).hexdigest()
    old = DesktopEligibility.objects.select_for_update().filter(session_digest=digest).first()
    binding = {'company_membership': str(member.pk), 'desktop_epoch': request.session.get('desktop_epoch', 1)}
    for key, value in binding.items():
        if request.session.get(key) != value:
            request.session[key] = value
    # A reauthorization of a login whose session this request did not change
    # writes no session row. The page authorizes from several parts at once, and each wrote
    # the same row twice (here and at the response), so each waited for the others.
    if old is None or request.session.modified:
        request.session.save()

    def reauthorize(old):
        if old.revoked_at is not None:
            raise LeaseDenied('A retired login requires a new login session.')
        if (old.membership_id, old.workspace_id, old.epoch) != (member.pk, workspace.pk, request.session['desktop_epoch']):
            raise LeaseDenied('Enrollment binding changed.')
        # The login keeps the token of its first enrollment, and the
        # caller answers with it. The page's parallel first authorizations each
        # made a token; replacing the row's token refused, with a plain 403 at
        # the chat edge, every client that held an earlier answer.
        return old
    if old is not None:
        return reauthorize(old)
    login_expiry = Session.objects.get(session_key=request.session.session_key).expire_date
    TenantAuthority.objects.select_for_update().get_or_create(organization_id=member.organization_id)
    try:
        with transaction.atomic():
            enrollment = DesktopEligibility.objects.create(session_digest=digest, session_key=request.session.session_key,
                user=request.user, membership=member, workspace=workspace, epoch=request.session['desktop_epoch'], csrf=csrf,
                permission_ceiling={'workspace': workspace.authority_revision}, absolute_login_expiry=login_expiry,
                session_limit=now + LOGIN_WINDOW, validated_at=now, valid_until=min(login_expiry, now + timedelta(seconds=30)),
                revision=1)
    except IntegrityError:
        # The page authorizes chat and desktop together, so two first
        # enrollments of one login race: neither read found a row to lock, the
        # second insert loses. The loser is a reauthorization of the winner's row.
        # The loser holds the session row by now, so it reads the winner's
        # committed row without a lock. A locking read here took the eligibility row after
        # the session row, against the order above; it deadlocked with a publisher refresh
        # or a third authorization of the login that held the eligibility row and waited
        # for the session row. The loser writes nothing to that row.
        return reauthorize(DesktopEligibility.objects.get(session_digest=digest))
    if not source_is_current(enrollment, now):
        raise LeaseDenied('Enrollment sources unavailable.')
    _reserve_eligibility(enrollment)
    return enrollment


@transaction.atomic
def revoke_desktop(session_digest, reason='logout'):
    if reason not in ('logout', 'company-switch', 'source-restriction', 'session-expired'):
        raise LeaseDenied('Unknown restriction reason.')
    try:
        enrollment = _load(session_digest)
    except DesktopEligibility.DoesNotExist:
        return None
    return _tombstone(enrollment, reason, timezone.now())


def unavailable(*args, **kwargs):
    raise LeaseDenied('Authenticated publication or audit acknowledgment unavailable.')


class DesktopIssuer:
    """Refresh and publish login eligibility for node authority."""

    def __init__(self, *, issuer_incarnation, audit_publish=unavailable):
        self.issuer_incarnation = str(UUID(str(issuer_incarnation)))
        self.audit_publish = audit_publish

    @transaction.atomic
    def refresh(self, digest, now=None, *, renew_below=None):
        """Check the eligibility's sources and renew its lease. With renew_below, a lease
        with at least that much time left is not renewed yet; its sources are
        still checked, so a lost source still retires it at once."""
        now = now or timezone.now()
        enrollment = _load(digest)
        if enrollment.revoked_at is not None:
            return False
        if not source_is_current(enrollment, now):
            _retire_source_loss(enrollment, now)
            return False
        if renew_below is not None and enrollment.valid_until - now >= renew_below:
            return True
        authority, _ = TenantAuthority.objects.select_for_update().get_or_create(
            organization_id=enrollment.membership.organization_id)
        if restriction_pending(authority):
            return False
        refresh_values(enrollment, now)
        enrollment.save(update_fields=('validated_at', 'valid_until', 'revision', 'absolute_login_expiry', 'session_limit'))
        _reserve_eligibility(enrollment, renewal=True)
        return True

    def publish_pending(self, organization_id):
        for record in AuthorityRecord.objects.filter(organization_id=organization_id, published=False).order_by('revision'):
            # The callback gives the record to the audit sink, which must accept it (in a tree with extensions,
            # after the audit reservation).
            if not audit_accepted(self.audit_publish(record)):
                raise LeaseDenied('Publication audit was not acknowledged.')
            acknowledge_audit_and_publish(record_id=record.id)
        for record in DesktopEligibilityPublication.objects.filter(organization_id=organization_id,
                                                                     published=False).order_by('created_at', 'revision'):
            if record.renewal:
                # A lease renewal carries the ceiling, owner and login expiry of
                # the last change that the audit sink accepted: it is published
                # with no record of its own, and the renewal it supersedes is
                # no longer needed.
                DesktopEligibilityPublication.objects.filter(pk=record.pk).update(audit_acknowledged=True, published=True)
                DesktopEligibilityPublication.objects.filter(
                    eligibility_id=record.eligibility_id, renewal=True, published=True, revision__lt=record.revision).delete()
                continue
            if not audit_accepted(self.audit_publish(record)):
                raise LeaseDenied('Eligibility audit was not acknowledged.')
            DesktopEligibilityPublication.objects.filter(pk=record.pk).update(audit_acknowledged=True, published=True)
