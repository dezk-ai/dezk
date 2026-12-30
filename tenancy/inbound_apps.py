"""Inbound workspace apps under ADR 0138: requests, member approval, and stops.

A bot asks to publish an app on a guest port with a start command. Only the member
approves it, on this platform page, which says who can reach it: members of the
company in a Dezk pane (the default since an internal issue), or anyone with the link. Approval mints a random 128-bit app id and publishes the app's record to the
edge, which holds only the id's digest. The owner, a security administrator, a
switch, or membership loss stops an app; rotation stops it and publishes a successor.
These are control-plane application guards; the edge, the guest relay, and host
packet policy carry and confine the traffic.
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from workspaces.app_contract import (ACTIVE_APPS_BY_SIZE, RECORD_SCHEMA, VISIT_SECONDS, app_id_digest,
                                     checked_argv, checked_cwd, checked_name, checked_port, checked_record,
                                     checked_visit, new_app_id, new_visit_code, visit_digest)
from workspaces.errors import ProviderDenied
from workspaces.models import Workspace

from .groups import administrator
from .models import InboundApp, InboundAppRequest, InboundAppShare, Membership, Team
from .group_views import _display
from .views import publish, selected, session_digest

REQUEST_HOURS = 24


def app_limit(member):
    """The most active apps the member may hold, by their computer size (ADR 0138 amendment, 2026-11-13)."""
    from .computer_sizes import effective_size
    from .models import ComputerSize
    return ACTIVE_APPS_BY_SIZE[ComputerSize(effective_size(member)).value]


def _full(member, running=False):
    """The refusal when the member holds as many active apps as their computer size allows, or None."""
    from .computer_sizes import effective_size
    from .models import ComputerSize
    limit = app_limit(member)
    if _active(member).count() < limit:
        return None
    size = ComputerSize(effective_size(member)).label.lower()
    return (f'You already have {limit} running apps, the most for a {size} computer. Pause or stop one first.'
            if running else f'You already have {limit} apps, the most for a {size} computer. Stop one first.')
STOP_REASONS = {'owner': 'Stopped by you', 'rotated': 'Link replaced', 'administrator': 'Stopped by an administrator',
                'policy': 'No longer allowed', 'membership': 'Membership ended',
                'regulated': 'Stopped by company security settings'}
PENDING_REQUESTS_PER_MEMBER = 10


def permits(member):
    """Whether the member may run apps at all. With the company switch on, every member may
    run private apps; `may_share` decides whether others may open them."""
    from .computer_features import APPS_CAPABILITY, allowed_capabilities
    return member.status == Membership.Status.ACTIVE and APPS_CAPABILITY in allowed_capabilities(member)


def may_share(member):
    """Whether the member may let others open an app, members of the company or anyone with
    the link: a group of the member shares apps ("Share apps that agents build at public links")."""
    from .computer_features import apps_enabled, current_group_access_policy, newest_profile
    from .teams import subject_memberships_in_force
    if not permits(member) or not apps_enabled(newest_profile(member.organization)):
        return False
    teams = Team.objects.filter(pk__in=subject_memberships_in_force(member).values_list('team_id', flat=True))
    return any((setting := current_group_access_policy(team)) is not None and setting.apps_enabled
               for team in teams)


SHARE_REFUSAL = 'Your group does not share apps with others. You can run it for yourself.'
# An app that shows what only its owner may use, such as signing links.
OWNER_ONLY = 'This app opens only for you. It cannot be shared.'


def _owner(member):
    workspace = Workspace.objects.filter(subject=member).values_list('pk', flat=True).first()
    if workspace is None:
        raise ProviderDenied('The member has no workspace.')
    return {'tenant': str(member.organization_id), 'subject': str(member.pk), 'workspace': str(workspace)}


def _record(app, member, *, state, revision, visibility=None, access=None):
    visibility = visibility or app.visibility
    return checked_record({'schema': RECORD_SCHEMA, 'app': str(app.pk), 'revision': revision, 'state': state,
                           'owner': _owner(member), 'id_digest': app.id_digest, 'port': app.port,
                           'command': list(app.command), 'cwd': app.cwd, 'name': app.name,
                           'visibility': visibility, 'access': access or app.access,
                           'wake': _wake(app, member, state, visibility)})


def _wake(app, member, state, visibility):
    """The ``wake`` field that an extension gives the record of an app, or empty (docs/editions.md): the open
    edition gives none, so a visit by link never starts a stopped computer there."""
    from workspaces.extensions import contribute
    wake = contribute('app.recording', app=app, member=member, state=state, visibility=visibility).get('wake', '')
    if type(wake) is not str:
        raise ProviderDenied('Invalid app wake field.')
    return wake


def link(app):
    """The link a member shares. A public app's link is the only place its app id appears;
    a members-only app's link opens its Dezk pane and names only the record."""
    if app.visibility != InboundApp.Visibility.PUBLIC:
        return f'{settings.PUBLIC_ORIGIN}/#pane=app:{app.pk}'
    return f'{settings.PUBLIC_ORIGIN}/{app.membership.organization_id}/{app.app_id}/'


def _lifecycle():
    """Optional extension part ``share_lifecycle`` for share expiration or policy metadata."""
    from workspaces.extensions import provided
    return provided('share_lifecycle')


def public_allowed(member):
    """Whether a member may publish for anyone with the link. docs/editions.md decision 2f: the open edition has no
    public link controls, so it always allows a public link; the sharing part of an extension reads its control."""
    from workspaces.extensions import provided
    links = provided('link_effects')
    return True if links is None else links.public_allowed(member)


def _visibility(value, member):
    """The chosen visibility; a new publication is for company members unless the member chose public.
    A member who may not share gets only a private app."""
    if not may_share(member):
        if value in (None, '', InboundApp.Visibility.PRIVATE):
            return InboundApp.Visibility.PRIVATE
        raise ValidationError(SHARE_REFUSAL, code='not-allowed')
    if value in (None, '', InboundApp.Visibility.COMPANY):
        return InboundApp.Visibility.COMPANY
    if value == InboundApp.Visibility.PRIVATE:
        return InboundApp.Visibility.PRIVATE
    if value == InboundApp.Visibility.PUBLIC and public_allowed(member):
        return InboundApp.Visibility.PUBLIC
    raise ValidationError('Your company does not allow public links.', code='not-allowed')


def owner_groups(member):
    """The groups a member may share an app with: the active groups the member belongs
    to, with how many members each has now, so that a group is not read as the whole company."""
    from django.db.models import Count
    from .teams import memberships_in_force, subject_memberships_in_force
    teams = list(subject_memberships_in_force(member).values_list('team_id', flat=True))
    counts = dict(memberships_in_force(team_id__in=teams).values('team_id').annotate(count=Count('subject_id', distinct=True))
                  .values_list('team_id', 'count'))
    return [{'id': str(team.pk), 'name': team.name, 'members': counts.get(team.pk, 0)}
            for team in Team.objects.filter(pk__in=teams).order_by('name')]


MAX_SHARES = 20


def _shares(value, member):
    """The audiences an owner chose for a `company` app: a list of `{group, access}`,
    where `group` is one of the owner's groups or null for the whole company."""
    if type(value) is not list or not 1 <= len(value) <= MAX_SHARES:
        raise ValidationError('Choose who can open the app.', code='invalid-arguments')
    mine, chosen = {group['id'] for group in owner_groups(member)}, {}
    for item in value:
        if type(item) is not dict or set(item) != {'group', 'access'} or item['access'] not in InboundApp.Access.values:
            raise ValidationError('Choose view or edit for each.', code='invalid-arguments')
        group = item['group']
        if group is not None and (type(group) is not str or group not in mine):
            raise ValidationError('Choose one of your groups.', code='not-allowed')
        if group in chosen:
            raise ValidationError('Choose each group once.', code='invalid-arguments')
        chosen[group] = item['access']
    teams = {str(team.pk): team for team in Team.objects.filter(pk__in=[key for key in chosen if key])}
    return [(teams[group] if group else None, access) for group, access in chosen.items()]


def _share_key(shares):
    return sorted((str(team.pk) if team else '', access) for team, access in shares)


def best_access(values):
    values = [value for value in values if value]
    return None if not values else InboundApp.Access.EDIT if InboundApp.Access.EDIT in values else InboundApp.Access.VIEW


def shares_of(app):
    """An app's audiences as `(team or None, access)`: its share rows, or none (the whole
    company at the app's access). Reads `app.shares` as prefetched."""
    return [(share.team, share.access) for share in app.shares.all()]


def visitor_access(app, member, team_ids=None):
    """What `member` may do in `app`: edit for its owner; for a `company` app with no
    share, the app's access; otherwise the highest access of the shares that include the
    member; None when none does. Reads `app.shares` as prefetched."""
    if app.membership_id == member.pk:
        return InboundApp.Access.EDIT
    shares = shares_of(app)
    if not shares:
        return app.access
    if team_ids is None:
        from .teams import active_team_ids
        team_ids = active_team_ids(member)
    return best_access([access for team, access in shares if team is None or str(team.pk) in team_ids])


def audience(member):
    """The `company` apps that `member` may list: shared with the whole company, with a
    group the member is in, or the member's own. Join rows repeat, so callers take distinct."""
    from django.db.models import Q
    from .teams import active_team_ids
    teams = active_team_ids(member)
    return (Q(shares__isnull=True) | Q(shares__team__isnull=True) | Q(shares__team_id__in=teams) | Q(membership_id=member.pk))


def _checked(name, port, command, cwd):
    try:
        return checked_name(name), checked_port(port), list(command), checked_cwd(cwd), checked_argv(command)
    except (ProviderDenied, TypeError) as exc:
        raise ValidationError(str(exc) or 'Invalid app request.', code='invalid-arguments') from None


def propose(member, *, bot, name, port, command, cwd, owner_only=False):
    """A bot's request; the returned row's approval page is for its member only."""
    name, port, command, cwd, _text = _checked(name, port, command, cwd)
    if type(bot) is not str or len(bot) > 128:
        raise ValidationError('Invalid agent.', code='invalid-arguments')
    with transaction.atomic():
        member = Membership.objects.select_for_update().get(pk=member.pk)
        if not permits(member):
            raise ValidationError('Your company or group does not allow inbound apps.', code='not-allowed')
        pending = InboundAppRequest.objects.filter(membership=member, state=InboundAppRequest.State.PENDING,
                                                   expires_at__gt=timezone.now())
        if pending.count() >= PENDING_REQUESTS_PER_MEMBER:
            raise ValidationError('Too many app requests are waiting for approval.', code='too-many')
        return InboundAppRequest.objects.create(
            membership=member, bot=bot, name=name, port=port, command=command, cwd=cwd, owner_only=owner_only,
            expires_at=timezone.now() + timedelta(hours=REQUEST_HOURS))


class AppRefused(Exception):
    """A bot's request that created nothing, with a closed reason the model reads."""

    CODES = ('not-allowed', 'too-many', 'invalid-arguments', 'unavailable')

    def __init__(self, code):
        super().__init__(code)
        self.code = code if code in self.CODES else 'invalid-arguments'


def approval_url(row):
    return f'{settings.PUBLIC_ORIGIN}/apps/approve/{row.pk}'


def bot_propose(member, *, bot, name, port, command, cwd):
    """A run-bound bot's request: the answer names only the approval page, which opens for
    this member alone; the app id is minted at approval and never returned to a bot."""
    if not settings.PUBLIC_ORIGIN.startswith('https://'):
        # Without the public origin no approval link can be named; record nothing.
        raise AppRefused('unavailable')
    if not may_share(member):
        # Sharing an app needs a group that shares apps; app.run still works.
        raise AppRefused('not-allowed')
    try:
        row = propose(member, bot=bot, name=name, port=port, command=command, cwd=cwd)
    except ValidationError as exc:
        raise AppRefused(getattr(exc, 'code', None)) from None
    return {'id': str(row.pk), 'state': 'pending', 'approve_url': approval_url(row)}


def bot_run(member, *, bot, name, port, command, cwd, owner_only=False):
    """ADR 0138 amendment 2026-11-06: prepare an app for its owner alone. Nothing is shared, so no
    approval card asks first; the member's Open click starts it from their own session, because
    this service cannot publish an app record. The company's app switch still applies.
    An `owner_only` app can never be shared; a running app that may be shared gives way to it."""
    if not permits(member):
        raise AppRefused('not-allowed')
    try:
        name, port, command, cwd, _ = _checked(name, port, command, cwd)
    except ValidationError:
        raise AppRefused('invalid-arguments') from None
    running = _active(member).filter(visibility=InboundApp.Visibility.PRIVATE, port=port, name=name, cwd=cwd,
                                     owner_only=owner_only).first()
    if running is not None and list(running.command) == list(command):
        return {'id': str(running.request_id), 'state': 'running'}
    try:
        row = propose(member, bot=bot, name=name, port=port, command=command, cwd=cwd, owner_only=owner_only)
    except ValidationError as exc:
        raise AppRefused(getattr(exc, 'code', None)) from None
    return {'id': str(row.pk), 'state': 'ready'}


def bot_list(member):
    """The member's waiting requests and apps for a bot: names, ports and states.
    Owner, 2026-11-14: an active app that the member shared with anyone with the link also
    carries that link, so an agent can give it to the people the member published it for."""
    now = timezone.now()
    items = [{'id': str(row.pk), 'name': row.name, 'port': row.port, 'state': 'pending'}
             for row in InboundAppRequest.objects.filter(membership=member, state=InboundAppRequest.State.PENDING,
                                                         expires_at__gt=now).order_by('-created_at')[:16]]
    for row in InboundApp.objects.filter(membership=member).select_related('membership').order_by('state', '-created_at')[:16]:
        item = {'id': str(row.pk), 'name': row.name, 'port': row.port, 'state': row.state}
        if row.state == InboundApp.State.ACTIVE and row.visibility == InboundApp.Visibility.PUBLIC and not link_expired(row, now):
            item['link'] = link(row)
        items.append(item)
    return items


def _claim(row):
    revision = row.revision + 1
    InboundApp.objects.filter(pk=row.pk).update(revision=revision)
    return revision


def _reserve_app_revision(pk):
    with transaction.atomic(durable=True):
        row = InboundApp.objects.select_for_update().filter(pk=pk).first()
        if row is None or row.state == InboundApp.State.STOPPED:
            return None
        return _claim(row)


def _stop(app, member, reason, request=None, *, revision):
    if app.state == InboundApp.State.STOPPED:
        return
    if app.revision != revision:
        raise ProviderDenied('A newer app publication replaced this request.')
    # A stopped app wakes no computer.
    from publication.desktop import revoke_app_wakes
    revoke_app_wakes(app, 'stopped')
    publish(request, {'action': 'app.publish', 'record': _record(app, member, state='stopped', revision=revision)})
    app.state = InboundApp.State.STOPPED
    app.revision = revision
    app.stopped_at = timezone.now()
    app.stopped_reason = reason
    app.save(update_fields=['state', 'revision', 'stopped_at', 'stopped_reason'])
    if reason != 'rotated' and (lc := _lifecycle()) is not None:
        lc.on_app_stop(app)


def _pause(app, member, request=None, *, revision):
    """The owner's pause. The edge serves nothing for the app and ends its visits; the app
    keeps its link, command, port, folder, reach and shares, and Resume makes it active again."""
    if app.revision != revision:
        raise ProviderDenied('A newer app publication replaced this request.')
    from publication.desktop import revoke_app_wakes
    revoke_app_wakes(app, 'stopped')
    publish(request, {'action': 'app.publish', 'record': _record(app, member, state='paused', revision=revision)})
    app.state, app.revision, app.stopped_at = InboundApp.State.PAUSED, revision, timezone.now()
    app.save(update_fields=['state', 'revision', 'stopped_at'])


def resume_reach(app, member):
    """The reach that a resumed app gets: its own, narrowed to what the member may still use."""
    reach = app.visibility
    if reach in (InboundApp.Visibility.PUBLIC, InboundApp.Visibility.COMPANY) and link_expired(app):
        # docs/editions.md decision 2f: as `expire_public_apps` does for an active app.
        reach = InboundApp.Visibility.PRIVATE
    if reach == InboundApp.Visibility.PUBLIC and not public_allowed(member):
        reach = InboundApp.Visibility.COMPANY
    if reach == InboundApp.Visibility.COMPANY and not may_share(member):
        reach = InboundApp.Visibility.PRIVATE
    return reach


def _records():
    """The record composer of the audit sink (``tenancy.audit_sink.records``). A handler resolves it first, before
    any effect, and passes it on; a commercial tree without it refuses there."""
    from . import audit_sink
    return audit_sink.records()


_RESOLVE = object()


def _audit(member, event, app, composer, **detail):
    """ADR 0295: a change of who can open an app gives its outcome fields to the audit sink in the change's
    transaction; a refused reservation refuses the change (AuditUnavailable). ``composer`` is the one that the
    handler resolved before its first effect."""
    from . import audit_sink
    audit_sink.reserve_then_record(audit_sink.composed(event, {
        'tenant': str(member.organization_id), 'member': str(member.pk), 'app': str(app.pk), **detail}, composer))


def _resume(app, member, request=None, *, composer, revision):
    """The same link serves again; the next request starts the program, as after approval."""
    if app.revision != revision:
        raise ProviderDenied('A newer app publication replaced this request.')
    reach = resume_reach(app, member)
    _audit(member, 'apps.resume', app, composer, reach=reach)
    if reach != InboundApp.Visibility.COMPANY:
        app.shares.all().delete()
    publish(request, {'action': 'app.publish', 'record': _record(app, member, state='active', revision=revision,
                                                                 visibility=reach)})
    app.state, app.revision, app.stopped_at, app.visibility = InboundApp.State.ACTIVE, revision, None, reach
    app.save(update_fields=['state', 'revision', 'stopped_at', 'visibility'])


def halt_notice(app, request=None, whose='your'):
    """After an owner's or an administrator's stop commits, end the program that served
    the app on the computer, and say what happened. A rotation, a successor on the same port,
    and a policy stop keep the program. A stopped computer is not woken: nothing runs there."""
    try:
        result = publish(request, {'action': 'app.halt', 'halt': {'schema': 1, 'app': str(app.pk)}})
        halted = result.get('halted')
    except (ProviderDenied, OSError, TimeoutError):
        halted = 'unavailable'
    if halted == 'stopped':
        return f' Its program on {whose} computer is stopped too.'
    if halted in ('idle', 'asleep'):
        return ''
    return f' Its program may still run on {whose} computer until the computer stops.'


def _create(member, source, request=None, visibility=None, *, composer):
    """Mint a new app id for `source` (a request or a rotated app) and publish it; a rotated
    app keeps its visibility and access; an app an agent asked for keeps full access."""
    app_id = new_app_id()
    if visibility is None:
        visibility = (source.visibility if isinstance(source, InboundApp) else InboundApp.Visibility.COMPANY
                      if may_share(member) else InboundApp.Visibility.PRIVATE)
    if source.owner_only and visibility != InboundApp.Visibility.PRIVATE:
        raise ValidationError(OWNER_ONLY, code='not-allowed')
    access = source.access if isinstance(source, InboundApp) else InboundApp.Access.EDIT
    app = InboundApp.objects.create(
        membership=member, request=getattr(source, 'request', None) if isinstance(source, InboundApp) else source,
        bot=source.bot, visibility=visibility, access=access, owner_only=source.owner_only,
        app_id=app_id, id_digest=app_id_digest(app_id), name=source.name, port=source.port,
        command=list(source.command), cwd=source.cwd)
    if isinstance(source, InboundApp):
        # A replaced link keeps who can open the app.
        InboundAppShare.objects.bulk_create([InboundAppShare(app=app, team_id=share.team_id, access=share.access)
                                             for share in source.shares.all()])
    # ADR 0295: an approval and a new link each publish an app to its reach.
    _audit(member, 'apps.publish', app, composer, reach=visibility, access=access, shares=app.shares.count())
    publish(request, {'action': 'app.publish', 'record': _record(app, member, state='active', revision=1)})
    return app


def _supersede(member, row):
    """Publishing one request closes the member's other waiting requests for the same port."""
    InboundAppRequest.objects.filter(membership=member, port=row.port, state=InboundAppRequest.State.PENDING) \
        .exclude(pk=row.pk).update(state=InboundAppRequest.State.DECLINED, decided_at=timezone.now())


# A colleague's visit starts the owner's computer, also while the owner is signed out.
WAKES = ' Opening it starts your computer when it is off.'


def _can(access):
    return 'view it' if access == InboundApp.Access.VIEW else 'view and change it'


def _reach(app):
    """Who reaches an app, in plain words."""
    if app.visibility == InboundApp.Visibility.PRIVATE:
        return 'Only you can open it in Dezk.'
    if app.visibility == InboundApp.Visibility.COMPANY:
        shares = sorted(shares_of(app), key=lambda share: (share[0] is not None, share[0].name if share[0] else ''))
        who = '; '.join(f"members of {team.name if team else 'your company'} can {_can(access)}"
                        for team, access in shares) or f'members of your company can {_can(app.access)}'
        return f'{who[0].upper()}{who[1:]} in Dezk, and the app learns who opens it.{WAKES}'
    return f'Anyone with its link can {_can(app.access)}.'


def _chosen(body, member):
    """The visibility a member chose in an API request, or None when the company refuses it."""
    try:
        return _visibility(body.get('visibility'), member)
    except ValidationError:
        return None


KEEP = object()


def _resolved_reach(app, visibility, access, shares):
    current = shares_of(app)
    shares = current if shares is KEEP else shares
    if visibility != InboundApp.Visibility.COMPANY:
        shares = []
    if shares:
        access = best_access([value for _, value in shares])
    access = access or app.access
    return shares, access, _share_key(current) != _share_key(shares)


def set_visibility(app, member, visibility, request=None, access=None, shares=KEEP, audited=True, via=None,
                   composer=_RESOLVE, revision=None):
    """Publish an active app's new visibility and access; the edge applies it within 5 seconds
    and ends its visits when the app becomes public. `access` None keeps the current one.

    `shares` is a list of `(team or None, access)`: the audiences of a `company` app, each
    with its access. The record's access is then the highest of them. The edge does not know
    the audiences, so a change of them ends the app's visits, and each member whom the new
    shares include gets a new visit, with that member's access, when their pane asks again.

    `via` sends the publication in place of the desktop service, as for the publication cycle's expiry.
    `composer` is the record composer that the caller resolved before its first effect; this call resolves it
    itself, before its own effects, when the caller gives none."""
    if audited and composer is _RESOLVE:
        composer = _records()
    if app.state != InboundApp.State.ACTIVE:
        return
    if revision is not None and app.revision != revision:
        raise ProviderDenied('A newer app publication replaced this request.')
    send = via or publish
    shares, access, changed = _resolved_reach(app, visibility, access, shares)
    # ADR 0295: an owner's change of reach, access or shares gives its outcome fields to the audit sink first. A caller
    # that passes `audited=False` gives none here.
    if audited and (changed or (app.visibility, app.access) != (visibility, access)):
        import hashlib
        key = hashlib.sha256(repr(_share_key(shares)).encode()).hexdigest()[:16]
        _audit(member, 'apps.visibility', app, composer, reach=visibility, access=access, shares=len(shares),
               key=key)
    if changed:
        if via is not _expiry_publish:
            send(request, {'action': 'app.visit.end', 'end': {'by': 'app', 'value': str(app.pk)}})
        app.shares.all().delete()
        InboundAppShare.objects.bulk_create([InboundAppShare(app=app, team=team, access=value) for team, value in shares])
    if (app.visibility, app.access) == (visibility, access):
        return
    if visibility != InboundApp.Visibility.COMPANY:
        # Only a members-only app wakes its owner's computer for a colleague.
        from publication.desktop import revoke_app_wakes
        revoke_app_wakes(app, 'visibility')
    if revision is None:
        revision = app.revision + 1
    send(request, {'action': 'app.publish', 'record': _record(app, member, state='active', revision=revision,
                                                              visibility=visibility, access=access)})
    if visibility == InboundApp.Visibility.PUBLIC and app.visibility != visibility:
        # docs/editions.md decision 2f: a link that becomes public starts a new life.
        app.public_since = timezone.now()
    app.visibility, app.access, app.revision = visibility, access, revision
    app.save(update_fields=['visibility', 'access', 'revision', 'public_since'])
    if visibility == InboundApp.Visibility.PRIVATE and (lc := _lifecycle()) is not None:
        lc.on_app_stop(app)


def _active(member):
    return InboundApp.objects.filter(membership=member, state=InboundApp.State.ACTIVE)


def _mine(request, model, pk):
    member = selected(request)
    if member is None:
        raise Http404
    row = model.objects.select_for_update().filter(pk=pk, membership=member).first()
    if row is None:
        raise Http404
    return member, row


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def approve(request, pending):
    """The member approves or declines a bot's app request; another member's request does not exist."""
    composer = _records()
    with transaction.atomic():
        member, row = _mine(request, InboundAppRequest, pending)
        open_request = row.state == InboundAppRequest.State.PENDING and row.expires_at > timezone.now()
        if request.method == 'GET':
            # The application's Published apps panel shows the request with Publish and Decline.
            return redirect(reverse('home') + '#drawer=apps')
        if not open_request:
            return render(request, 'tenancy/inbound_app_approve.html', {
                'member': member, 'pending': row, 'open': open_request, 'allowed': permits(member),
                'public_allowed': public_allowed(member),
                'command_text': _checked(row.name, row.port, row.command, row.cwd)[4]})
        if request.POST.get('decision') == 'decline':
            row.state, row.decided_at = InboundAppRequest.State.DECLINED, timezone.now()
            row.save(update_fields=['state', 'decided_at'])
            return redirect('inbound-apps')
        if request.POST.get('decision') != 'approve':
            raise Http404
        Membership.objects.select_for_update().get(pk=member.pk)
        error = visibility = None
        if not permits(member):
            error = 'Your company or group does not allow inbound apps.'
        elif (full := _full(member)) is not None:
            error = full
        elif row.owner_only:
            # An owner-only app runs only for the member.
            if request.POST.get('visibility') in (None, '', InboundApp.Visibility.PRIVATE):
                visibility = InboundApp.Visibility.PRIVATE
            else:
                error = OWNER_ONLY
        else:
            try:
                visibility = _visibility(request.POST.get('visibility'), member)
            except ValidationError as exc:
                error = exc.message
        if error is not None:
            return render(request, 'tenancy/inbound_app_approve.html', {
                'member': member, 'pending': row, 'open': True, 'allowed': permits(member), 'error': error,
                'public_allowed': public_allowed(member),
                'command_text': _checked(row.name, row.port, row.command, row.cwd)[4]}, status=400)
        _create(member, row, request, visibility, composer=composer)
        row.state, row.decided_at = InboundAppRequest.State.APPROVED, timezone.now()
        row.save(update_fields=['state', 'decided_at'])
        _supersede(member, row)
    return redirect('inbound-apps')


@never_cache
@login_required
@require_http_methods(['GET'])
def apps(request):
    """ADR 0084 step 4b: the standalone page's Published apps panel lists the apps."""
    if selected(request) is None:
        raise Http404
    return redirect(reverse('home') + '#drawer=apps')


@never_cache
@login_required
@require_POST
def stop_app(request, app):
    with transaction.atomic(durable=True):
        member, row = _mine(request, InboundApp, app)
        revision = None if row.state == InboundApp.State.STOPPED else _claim(row)
    if revision is not None:
        with transaction.atomic():
            member, row = _mine(request, InboundApp, app)
            _stop(row, member, 'owner', request, revision=revision)
    halt_notice(row, request)
    return redirect('inbound-apps')


@never_cache
@login_required
@require_POST
def rotate_app(request, app):
    """End the old link at once and publish the same app under a new app id."""
    composer = _records()
    lc = _lifecycle()
    with transaction.atomic(durable=True):
        member, row = _mine(request, InboundApp, app)
        if row.state != InboundApp.State.ACTIVE or not permits(member):
            raise Http404
        revision = _claim(row)
    with transaction.atomic():
        member, row = _mine(request, InboundApp, app)
        if row.state != InboundApp.State.ACTIVE or not permits(member):
            raise Http404
        _stop(row, member, 'rotated', request, revision=revision)
        created = _create(member, row, request, composer=composer)
        if lc is not None:
            lc.on_app_replace(row, created)
    return redirect('inbound-apps')


def listed(organization):
    """Active apps for the Security page; no app id leaves this function."""
    return [{'id': str(row.pk), 'name': row.name, 'port': row.port, 'member': _display(row.membership),
             'created_at': row.created_at.isoformat()}
            for row in InboundApp.objects.select_related('membership__user').filter(
                membership__organization=organization, state=InboundApp.State.ACTIVE).order_by('-created_at')[:200]]


def administrator_stop(member, app):
    with transaction.atomic(durable=True):
        member = administrator(member)
        row = InboundApp.objects.select_for_update().select_related('membership').filter(
            pk=app, membership__organization_id=member.organization_id).first()
        if row is None:
            raise ValidationError('App unavailable.')
        revision = None if row.state == InboundApp.State.STOPPED else _claim(row)
    if revision is not None:
        with transaction.atomic():
            member = administrator(member)
            row = InboundApp.objects.select_for_update().select_related('membership').filter(
                pk=app, membership__organization_id=member.organization_id).first()
            if row is None:
                raise ValidationError('App unavailable.')
            _stop(row, row.membership, 'administrator', revision=revision)
    return row


def end_member_visits(member, request=None):
    """A suspended or ended membership's visits to members-only apps end at once."""
    try:
        publish(request, {'action': 'app.visit.end', 'end': {'by': 'member', 'value': str(member.pk)}})
    except (ProviderDenied, OSError, TimeoutError):
        return False
    return True


def stop_member_apps(member):
    """A suspended or ended membership's apps stop at once, and its visits end; returns
    unconfirmed stops."""
    end_member_visits(member)
    failed = []
    for row in InboundApp.objects.filter(membership_id=member.pk, state__in=(InboundApp.State.ACTIVE, InboundApp.State.PAUSED)):
        try:
            revision = _reserve_app_revision(row.pk)
            if revision is None:
                continue
            with transaction.atomic():
                locked = InboundApp.objects.select_for_update().select_related('membership').get(pk=row.pk)
                _stop(locked, locked.membership, 'membership', revision=revision)
        except (ProviderDenied, OSError, TimeoutError):
            failed.append(row.pk)
    return failed


def revoke_unpermitted_apps(organization_id, request=None):
    """After a company, team, or membership change, stop apps their member may no longer publish.
    Returns the apps whose stop could not be confirmed, which the caller must retry."""
    failed = []
    # A paused app the member may no longer run stops too, so Resume never revives it.
    rows = InboundApp.objects.select_related('membership').filter(
        membership__organization_id=organization_id, state__in=(InboundApp.State.ACTIVE, InboundApp.State.PAUSED))
    for row in rows:
        member = row.membership
        # A member who may still run apps but no longer share keeps only private apps.
        if permits(member) and (row.visibility == InboundApp.Visibility.PRIVATE or may_share(member)):
            continue
        try:
            revision = _reserve_app_revision(row.pk)
            if revision is None:
                continue
            with transaction.atomic():
                locked = InboundApp.objects.select_for_update().select_related('membership').get(pk=row.pk)
                _stop(locked, locked.membership, 'policy', request, revision=revision)
        except (ProviderDenied, OSError, TimeoutError):
            failed.append(row.pk)
    return failed


def unpermitted_active_apps(organization_id):
    """Published apps whose member's resolved policy no longer allows publishing."""
    return [row for row in InboundApp.objects.select_related('membership').filter(
        membership__organization_id=organization_id, state=InboundApp.State.ACTIVE)
        if not permits(row.membership) or (row.visibility != InboundApp.Visibility.PRIVATE
                                           and not may_share(row.membership))]


def stop_unpermitted_apps(organization_id, *, member):
    """ADR 0157 amendment of 2026-10-14: when the company controls turn off member device access and shared apps
    (a stored company control that the open edition has no setter for), stop every published app that the
    resolved policy no longer permits. Each stop gives the outcome fields of its reservation to the audit sink
    before the withdrawal is published, and then of its exact outcome. Returns the apps whose
    stop is not confirmed; they stay listed, the controls read partly in force, and the publication cycle tries
    again."""
    from uuid import uuid4
    from .audit_sink import AuditUnavailable, composed, emit, records
    composer, failed = records(), []
    for row in unpermitted_active_apps(organization_id):
        fields = {'tenant': str(organization_id), 'member': member, 'app': str(row.pk), 'request': uuid4().hex}
        try:
            emit(composed('apps.stop-regulated', {**fields, 'outcome': 'reserved'}, composer), required=True)
        except AuditUnavailable:
            failed.append(row.pk)
            continue
        try:
            revision = _reserve_app_revision(row.pk)
            if revision is None:
                continue
            with transaction.atomic():
                locked = InboundApp.objects.select_for_update().select_related('membership').get(pk=row.pk)
                _stop(locked, locked.membership, 'regulated', revision=revision)
        except (ProviderDenied, OSError, TimeoutError):
            # The withdrawal may have reached the host before the failure; it is not retried blindly,
            # the next cycle publishes it again from the unchanged record.
            emit(composed('apps.stop-regulated', {**fields, 'outcome': 'unknown'}, composer))
            failed.append(row.pk)
            continue
        emit(composed('apps.stop-regulated', {**fields, 'outcome': 'succeeded'}, composer))
    return failed


def link_expired(app, now=None):
    """docs/editions.md decision 2f: whether a public app's link is older than the edition's longest life."""
    from .company_controls import public_link_life
    life = public_link_life()
    current = now or timezone.now()
    if app.visibility == InboundApp.Visibility.PUBLIC and life is not None and app.public_since <= current - life:
        return True
    if (lc := _lifecycle()) is not None and lc.app_expired(app, current):
        return True
    return False


def _expiry_publish(request, operation):
    """The publication cycle has no desktop service socket. It sends an expiry on its own edge socket,
    which takes only a record that makes an active public app open for its owner alone."""
    if not settings.APP_EXPIRY_SOCKET:
        raise ProviderDenied('App expiry socket is not configured.')
    from workspaces.service_rpc import rpc
    result = rpc(settings.APP_EXPIRY_SOCKET, operation, wait=8)
    if not isinstance(result, dict) or result.get('confirmed') is not True:
        raise ProviderDenied('App expiry publication is unconfirmed.')
    return result


def expire_public_apps(organizations, now=None):
    """docs/editions.md decision 2f: an active public app whose link is older than the edition's longest life
    opens only for its owner, so its public link answers as a link that never existed. The edge holds the app's
    record, not its age, so the publication cycle calls this; the owner can make the app public again for a new
    life. Returns the apps not confirmed; the next cycle tries them again, and each one writes one log line in each
    cycle. A tree that sets no life reads nothing here."""
    from .company_controls import public_link_life
    current = now or timezone.now()
    tenants = list(organizations)
    life = public_link_life()
    pks = set()
    if life is not None:
        cutoff = current - life
        pks.update(InboundApp.objects.filter(
            membership__organization_id__in=tenants, state=InboundApp.State.ACTIVE,
            visibility=InboundApp.Visibility.PUBLIC, public_since__lte=cutoff).values_list('pk', flat=True))
    if (lc := _lifecycle()) is not None:
        pks.update(lc.expired_app_ids_for_orgs(tenants, current))
    if not pks:
        return []
    failed = []
    for pk in sorted(pks):
        try:
            with transaction.atomic(durable=True):
                app = InboundApp.objects.select_for_update().select_related('membership').filter(
                    pk=pk, membership__organization_id__in=tenants, state=InboundApp.State.ACTIVE,
                    visibility__in=(InboundApp.Visibility.PUBLIC, InboundApp.Visibility.COMPANY)).first()
                if app is None or not link_expired(app, current):
                    continue
                revision = _claim(app)
            with transaction.atomic():
                app = InboundApp.objects.select_for_update().select_related('membership').filter(
                    pk=pk, membership__organization_id__in=tenants, state=InboundApp.State.ACTIVE,
                    visibility__in=(InboundApp.Visibility.PUBLIC, InboundApp.Visibility.COMPANY)).first()
                if app is None or not link_expired(app, current):
                    continue
                set_visibility(app, app.membership, InboundApp.Visibility.PRIVATE, audited=False, via=_expiry_publish,
                               revision=revision)
        except (ProviderDenied, OSError, TimeoutError) as exc:
            logging.getLogger(__name__).warning('Public link expiry refused: app=%s reason=%s', pk, type(exc).__name__)
            failed.append(pk)
    return failed


def _snapshot(member):
    """The member's apps for the in-app panel; links only for live apps, never in audit."""
    now = timezone.now()
    pending = InboundAppRequest.objects.filter(membership=member, state=InboundAppRequest.State.PENDING,
                                               expires_at__gt=now).order_by('-created_at')[:20]
    active = InboundApp.objects.prefetch_related('shares__team').filter(
        membership=member, state=InboundApp.State.ACTIVE).order_by('-created_at')
    stopped = InboundApp.objects.filter(membership=member, state=InboundApp.State.STOPPED).order_by('-stopped_at')[:20]
    paused = InboundApp.objects.filter(membership=member, state=InboundApp.State.PAUSED).order_by('-stopped_at')[:50]

    def command(row):
        return _checked(row.name, row.port, row.command, row.cwd)[4]
    snap = {'schema': 1, 'allowed': permits(member), 'share_allowed': may_share(member),
            'public_allowed': public_allowed(member),
            'company': company_apps(member), 'groups': owner_groups(member),
            'pending': [{'id': str(row.pk), 'name': row.name, 'port': row.port, 'command': command(row), 'bot': row.bot,
                         'cwd': row.cwd, 'owner_only': row.owner_only, 'created_at': row.created_at.isoformat()}
                        for row in pending],
            'active': [{'id': str(row.pk), 'name': row.name, 'port': row.port, 'command': command(row), 'cwd': row.cwd,
                        'owner_only': row.owner_only,
                        'bot': row.bot, 'request': str(row.request_id) if row.request_id else None,
                        'link': link(row), 'visibility': row.visibility, 'access': row.access,
                        'shares': [{'group': str(team.pk) if team else None, 'name': team.name if team else None,
                                    'access': access} for team, access in shares_of(row)],
                        'created_at': row.created_at.isoformat()} for row in active],
            # A paused app keeps its link for Resume; the link opens nothing while it is paused.
            'paused': [{'id': str(row.pk), 'name': row.name, 'port': row.port, 'bot': row.bot, 'link': link(row),
                        'request': str(row.request_id) if row.request_id else None, 'owner_only': row.owner_only,
                        'visibility': row.visibility, 'access': row.access,
                        'paused_at': row.stopped_at.isoformat() if row.stopped_at else None} for row in paused],
            'stopped': [{'id': str(row.pk), 'name': row.name, 'port': row.port, 'bot': row.bot,
                         'request': str(row.request_id) if row.request_id else None,
                         'reason': STOP_REASONS.get(row.stopped_reason, 'Stopped'),
                         'stopped_at': row.stopped_at.isoformat() if row.stopped_at else None} for row in stopped]}
    if (lc := _lifecycle()) is not None:
        lc.annotate_apps_snapshot(member, snap, now)
    return snap


@never_cache
@login_required
@require_http_methods(['GET'])
def apps_api(request):
    member = selected(request)
    if member is None:
        raise Http404
    return JsonResponse(_snapshot(member))


@never_cache
@login_required
@require_POST
def apps_api_action(request, action):
    """approve, decline, stop, rotate, or set the visibility of one of the member's own requests or apps."""
    import json
    if action not in ('approve', 'decline', 'stop', 'rotate', 'visibility', 'pause', 'resume'):
        raise Http404
    try:
        body = json.loads(request.body or b'{}')
        target = str(body['id'])
    except (ValueError, KeyError, TypeError):
        return JsonResponse({'error': 'Choose an app.'}, status=400)
    notice, error, stopped = '', '', None
    composer = _records()
    lc = _lifecycle()
    try:
        if action in ('approve', 'decline'):
            prepared, reserved, phase1_chosen = None, {}, None
            if action == 'approve':
                with transaction.atomic(durable=True):
                    member, row = _mine(request, InboundAppRequest, target)
                    if row.state != InboundAppRequest.State.PENDING or row.expires_at <= timezone.now():
                        error = 'This request is no longer waiting for approval.'
                    else:
                        Membership.objects.select_for_update().get(pk=member.pk)
                        # An owner-only app runs only for the member.
                        chosen = InboundApp.Visibility.PRIVATE if row.owner_only else _chosen(body, member)
                        phase1_chosen = chosen
                        shared = row.owner_only and body.get('visibility') not in (None, '', InboundApp.Visibility.PRIVATE)
                        if not shared and chosen is not None and lc is not None:
                            try:
                                prepared = lc.prepare_app(member, chosen, body)
                            except ValidationError as exc:
                                error = exc.message
                        if not shared and not error and chosen == InboundApp.Visibility.PRIVATE and permits(member):
                            older = (InboundApp.objects.select_for_update().filter(
                                membership=member, port=row.port,
                                state__in=(InboundApp.State.ACTIVE, InboundApp.State.PAUSED))
                                if row.owner_only else _active(member).select_for_update().filter(
                                    visibility=chosen, port=row.port)).order_by('pk')
                            reserved = {old.pk: _claim(old) for old in older}
            if not error:
                with transaction.atomic():
                    member, row = _mine(request, InboundAppRequest, target)
                    if row.state != InboundAppRequest.State.PENDING or row.expires_at <= timezone.now():
                        error = 'This request is no longer waiting for approval.'
                    elif action == 'decline':
                        row.state, row.decided_at = InboundAppRequest.State.DECLINED, timezone.now()
                        row.save(update_fields=['state', 'decided_at'])
                        notice = f'{row.name} was declined.'
                    else:
                        Membership.objects.select_for_update().get(pk=member.pk)
                        # An owner-only app runs only for the member.
                        chosen = InboundApp.Visibility.PRIVATE if row.owner_only else _chosen(body, member)
                        if chosen != phase1_chosen:
                            raise ProviderDenied('A newer app publication replaced this request.')
                        shared = row.owner_only and body.get('visibility') not in (None, '', InboundApp.Visibility.PRIVATE)
                        if not shared and not error and chosen == InboundApp.Visibility.PRIVATE and permits(member):
                            # A running app on this port gives way to the new one. An owner-only
                            # app also ends every share and paused app of the port, which serve the same program.
                            older = (InboundApp.objects.select_for_update().filter(
                                membership=member, port=row.port,
                                state__in=(InboundApp.State.ACTIVE, InboundApp.State.PAUSED))
                                if row.owner_only else _active(member).select_for_update().filter(
                                    visibility=chosen, port=row.port)).order_by('pk')
                            for old in older:
                                if old.pk not in reserved:
                                    raise ProviderDenied('A newer app publication replaced this request.')
                                _stop(old, member, 'owner', request, revision=reserved[old.pk])
                        if shared or error:
                            error = error or OWNER_ONLY
                        elif not permits(member):
                            error = 'Your company or group does not allow inbound apps.'
                        elif (full := _full(member)) is not None:
                            error = full
                        elif chosen is None:
                            error = SHARE_REFUSAL if not may_share(member) else 'Your company does not allow public links.'
                        else:
                            app = _create(member, row, request, chosen, composer=composer)
                            if lc is not None:
                                lc.after_app_save(app, prepared)
                            row.state, row.decided_at = InboundAppRequest.State.APPROVED, timezone.now()
                            row.save(update_fields=['state', 'decided_at'])
                            _supersede(member, row)
                            running = chosen == InboundApp.Visibility.PRIVATE
                            notice = f"{row.name} is {'running' if running else 'shared'}. {_reach(app)}"
        else:
            revision, prepared, phase1_chosen = None, None, None
            with transaction.atomic(durable=True):
                member, row = _mine(request, InboundApp, target)
                if row.state == InboundApp.State.STOPPED:
                    error = 'This app is already stopped.'
                elif action == 'resume':
                    Membership.objects.select_for_update().get(pk=member.pk)
                    if row.state != InboundApp.State.PAUSED:
                        error = 'This app is not paused.'
                    elif not permits(member):
                        error = 'Your company or group does not allow inbound apps.'
                    elif (full := _full(member, running=True)) is not None:
                        error = full
                    else:
                        revision = _claim(row)
                elif row.state == InboundApp.State.PAUSED and action != 'stop':
                    error = 'Resume this app first.'
                elif action in ('pause', 'stop'):
                    revision = _claim(row)
                elif action == 'visibility':
                    chosen, access = _chosen(body, member), body.get('access')
                    phase1_chosen = chosen
                    try:
                        shares = _shares(body['shares'], member) if 'shares' in body else KEEP
                        prepared = lc.prepare_app(member, chosen, body, app=row) if lc is not None and chosen is not None else None
                    except ValidationError as exc:
                        error = exc.message
                    else:
                        if row.owner_only and chosen != InboundApp.Visibility.PRIVATE:
                            error = OWNER_ONLY
                        elif chosen is None:
                            error = SHARE_REFUSAL if not may_share(member) else 'Your company does not allow public links.'
                        elif access is not None and access not in InboundApp.Access.values:
                            error = 'Choose view or edit.'
                        else:
                            _, resolved_access, _ = _resolved_reach(row, chosen, access, shares)
                            if (row.visibility, row.access) != (chosen, resolved_access):
                                revision = _claim(row)
                elif not permits(member):
                    error = 'Your company or group does not allow inbound apps.'
                else:
                    revision = _claim(row)
            if not error:
                with transaction.atomic():
                    member, row = _mine(request, InboundApp, target)
                    if row.state == InboundApp.State.STOPPED:
                        error = 'This app is already stopped.'
                    elif action == 'resume':
                        # Resume runs the checks of an approval and narrows a reach the member may no longer use.
                        Membership.objects.select_for_update().get(pk=member.pk)
                        if row.state != InboundApp.State.PAUSED:
                            error = 'This app is not paused.'
                        elif not permits(member):
                            error = 'Your company or group does not allow inbound apps.'
                        elif (full := _full(member, running=True)) is not None:
                            error = full
                        else:
                            if revision is None:
                                raise ProviderDenied('A newer app publication replaced this request.')
                            narrowed = resume_reach(row, member) != row.visibility
                            _resume(row, member, request, composer=composer, revision=revision)
                            notice = (f'{row.name} is running again at the same link. {_reach(row)}'
                                      + (' Its reach is narrower, because your company or group allows less now.' if narrowed else ''))
                    elif row.state == InboundApp.State.PAUSED and action != 'stop':
                        error = 'Resume this app first.'
                    elif action == 'pause':
                        if revision is None:
                            raise ProviderDenied('A newer app publication replaced this request.')
                        _pause(row, member, request, revision=revision)
                        notice, stopped = f'{row.name} is paused. Its link opens nothing until you resume it.', row
                    elif action == 'stop':
                        if revision is None:
                            raise ProviderDenied('A newer app publication replaced this request.')
                        _stop(row, member, 'owner', request, revision=revision)
                        notice, stopped = f'{row.name} is stopped. Its link no longer works.', row
                    elif action == 'visibility':
                        chosen, access = _chosen(body, member), body.get('access')
                        if chosen != phase1_chosen:
                            raise ProviderDenied('A newer app publication replaced this request.')
                        try:
                            shares = _shares(body['shares'], member) if 'shares' in body else KEEP
                        except ValidationError as exc:
                            error = exc.message
                        else:
                            if row.owner_only and chosen != InboundApp.Visibility.PRIVATE:
                                error = OWNER_ONLY
                            elif chosen is None:
                                error = SHARE_REFUSAL if not may_share(member) else 'Your company does not allow public links.'
                            elif access is not None and access not in InboundApp.Access.values:
                                error = 'Choose view or edit.'
                            else:
                                _, resolved_access, _ = _resolved_reach(row, chosen, access, shares)
                                if revision is None and (row.visibility, row.access) != (chosen, resolved_access):
                                    raise ProviderDenied('A newer app publication replaced this request.')
                                set_visibility(row, member, chosen, request, access, shares, composer=composer,
                                               revision=revision)
                                if lc is not None:
                                    lc.after_app_save(row, prepared)
                                notice = f'{row.name}: {_reach(row)}'
                    elif not permits(member):
                        error = 'Your company or group does not allow inbound apps.'
                    else:
                        if revision is None:
                            raise ProviderDenied('A newer app publication replaced this request.')
                        _stop(row, member, 'rotated', request, revision=revision)
                        created = _create(member, row, request, composer=composer)
                        if lc is not None:
                            lc.on_app_replace(row, created)
                        notice = f'{row.name} has a new link. The old link no longer works.'
    except ValidationError:
        raise Http404 from None
    except (ProviderDenied, OSError, TimeoutError):
        error = 'The change could not be confirmed. Try again.'
    if stopped is not None and not error:
        notice += halt_notice(stopped, request)
    member = selected(request)
    return JsonResponse({'notice': notice, 'error': error, 'snapshot': _snapshot(member)},
                        status=400 if error else 200)


def company_apps(member):
    """The members-only apps of the member's company that the member can open in a pane.
    No app id leaves this function."""
    if member is None or member.status != Membership.Status.ACTIVE:
        return []
    from .teams import active_team_ids
    teams = active_team_ids(member)
    rows = list(InboundApp.objects.select_related('membership__user').prefetch_related('shares__team').filter(
        audience(member), membership__organization_id=member.organization_id,
        membership__status=Membership.Status.ACTIVE,
        state=InboundApp.State.ACTIVE, visibility=InboundApp.Visibility.COMPANY).distinct().order_by('name')[:200])
    now = timezone.now()
    lc = _lifecycle()
    if lc is not None and rows:
        expired = lc.expired_app_ids(rows, now)
        rows = [row for row in rows if row.pk not in expired]
    extra = lc.app_fields_many(rows, now) if lc is not None and rows else {}
    # Each colleague sees their own access and the groups through which the app reaches them.
    return [{'id': str(row.pk), 'name': row.name, 'owner': _display(row.membership), 'mine': row.membership_id == member.pk,
             'access': visitor_access(row, member, teams),
             'groups': sorted(team.name for team, _ in shares_of(row) if team and str(team.pk) in teams),
             **extra.get(row.pk, {})}
            for row in rows]


def issue_visit(request, member, app_pk, renew=None):
    """A visit to one members-only app of the visitor's own company, for one hour.
    `renew` keeps an open pane's code; the edge accepts it only for the same member and session.

    The visit names the visitor's membership, display name, email, and session; the edge holds
    only the digest of its code. A stopped, public, unknown, or other company's app, or an owner
    whose membership is not active, gives the same refusal."""
    from .people import display_name
    import time
    if member is None or member.status != Membership.Status.ACTIVE:
        raise Http404
    try:
        app = InboundApp.objects.select_related('membership').get(
            pk=app_pk, state=InboundApp.State.ACTIVE,
            visibility__in=(InboundApp.Visibility.COMPANY, InboundApp.Visibility.PRIVATE, InboundApp.Visibility.PUBLIC),
            membership__organization_id=member.organization_id, membership__status=Membership.Status.ACTIVE)
    except (InboundApp.DoesNotExist, ValidationError, ValueError):
        raise Http404 from None
    # The owner (2026-11-12): the owner of a public app opens it in a pane with a visit, so the app learns that
    # its owner may edit; everyone else uses the public link.
    if app.visibility in (InboundApp.Visibility.PRIVATE, InboundApp.Visibility.PUBLIC) and app.membership_id != member.pk:
        raise Http404
    if app.membership_id != member.pk and (lc := _lifecycle()) is not None and lc.app_expired(app, timezone.now()):
        raise Http404
    access = visitor_access(app, member)
    if access is None:
        raise Http404
    user = member.user
    code = renew if renew is not None else new_visit_code()
    expires_at = int(time.time()) + VISIT_SECONDS
    # ADR 0138 amendment of 2026-11-07: a colleague's visit carries the app's standing
    # wake, so that it starts the owner's computer while the owner is signed out.
    wake = ''
    if app.membership_id != member.pk and app.visibility == InboundApp.Visibility.COMPANY:
        from publication.desktop import enroll_app_wake
        from publication.services import LeaseDenied
        try:
            wake = enroll_app_wake(app).session_digest
        except LeaseDenied:
            wake = ''
    visit = checked_visit({'schema': 1, 'visit_digest': visit_digest(code), 'app': str(app.pk),
                           'member': str(member.pk), 'name': display_name(user)[:200] or user.get_username(),
                           'email': user.email, 'owner': app.membership_id == member.pk, 'wake': wake,
                           'access': access,
                           'session_digest': session_digest(request), 'expires_at': expires_at})
    publish(request, {'action': 'app.visit', 'visit': visit})
    return {'path': f'/{app.membership.organization_id}/{app.app_id}/~{code}/', 'expires_at': expires_at,
            'name': app.name}


@never_cache
@login_required
@require_POST
def visit_api(request):
    """The signed-in Dezk page asks for a pane's visit; the app id and code go to this member only."""
    import json
    try:
        body = json.loads(request.body or b'{}')
        target, renew = str(body['id']), body.get('renew')
        if renew is not None:
            from workspaces.app_contract import checked_visit_code
            checked_visit_code(renew)
    except (ValueError, KeyError, TypeError, ProviderDenied):
        return JsonResponse({'error': 'Choose an app.'}, status=400)
    try:
        return JsonResponse(issue_visit(request, selected(request), target, renew))
    except (ProviderDenied, OSError, TimeoutError):
        return JsonResponse({'error': 'The app could not be opened. Try again.'}, status=503)
