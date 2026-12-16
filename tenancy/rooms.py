"""Tenant bot rooms, first slice (ADR 0133): rooms, membership, and bot
invitation and acceptance.

A room belongs to one company. A company-visible room may be joined by any
active member; an invitation-only room is seen only by its members, who may
add other members. A member may leave, except the last one: a room keeps at
least one member until it is deleted. The room's creator, while a member, may
remove another member or delete the room; once the creator has left, the last
member may delete it. A deleted room does not exist for anyone. Any room member may invite a colleague's bot: that names
the owner and is only a request. The owner accepts naming one of their bots,
or declines, and may remove the bot later. An owner adds their own bot
directly. A room in another company, or an invitation-only room the viewer is
not in, answers as not found.

The room profile stays empty in this slice, so an accepted bot can answer only
from the room conversation; room turns and the room conversation store
follow. These are control-plane application guards; the content service
checks the bot's ownership again at each room turn.
"""
import copy
import threading
from uuid import UUID

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from workspaces.room_store import MEMORY_SOURCE, SKILL_SOURCE, connector_sources

from .models import Membership, Organization, Room, RoomBot, RoomMember
from .people import display_name

ROOM_LIMIT = 256
INSTRUCTIONS_LIMIT = 4000


def _uuid(value):
    try:
        return UUID(str(value))
    except ValueError as exc:
        raise Http404 from exc


def _viewer(request):
    """The acting member: an active membership of the selected company."""
    from .views import selected
    member = selected(request)
    if member is None or member.status != Membership.Status.ACTIVE:
        raise Http404
    return member


def current_members(room):
    return room.members.filter(left_at=None).select_related('membership__user')


def active_members(room):
    """Current members who can still act. A suspended member stays in the
    room but does not keep it alive."""
    return current_members(room).filter(membership__status=Membership.Status.ACTIVE)


def is_member(room, member):
    return room.members.filter(left_at=None, membership=member).exists()


def visible_room(member, pk, *, lock=False):
    """The room `pk` as `member` may see it: one of their company that is
    company-visible or that they are in. Anything else does not exist."""
    rooms = Room.objects.filter(organization_id=member.organization_id, deleted_at=None)
    if lock:
        rooms = rooms.select_for_update()
    try:
        room = rooms.get(pk=_uuid(pk))
    except Room.DoesNotExist as exc:
        raise Http404 from exc
    if room.visibility != Room.Visibility.COMPANY and not is_member(room, member):
        raise Http404
    return room


def member_room(member, pk, *, lock=False):
    """A room the member is currently in; others do not exist for this purpose."""
    room = visible_room(member, pk, lock=lock)
    if not is_member(room, member):
        raise Http404
    return room


def handle(member):
    """How a member's page names a colleague: the sign-in email, else the
    username. A member's page never carries another member's subject
    identifier."""
    return member.user.email or member.user.get_username()


def _room_person(room, value):
    """A current member of `room` with that handle, active or suspended, or
    None. The creator may remove a suspended member."""
    value = str(value or '').strip()
    if not value or len(value) > 254:
        raise Http404
    for row in current_members(room):
        if handle(row.membership).lower() == value.lower():
            return row.membership
    return None


def _colleague(member, value):
    """The active member of the same company with that handle, or not found."""
    from django.db.models import Q
    value = str(value or '').strip()
    if not value or len(value) > 254:
        raise Http404
    rows = Membership.objects.select_related('user').filter(
        Q(user__email__iexact=value) | Q(user__username=value),
        organization_id=member.organization_id, status=Membership.Status.ACTIVE).order_by('created_at')
    for row in rows:
        if handle(row).lower() == value.lower():
            return row
    raise Http404


def create_room(member, name, visibility, instructions=''):
    name = ' '.join(str(name).split())
    if not name or len(name) > 64:
        raise ValidationError('Give the room a name of up to 64 characters.')
    if visibility not in Room.Visibility.values:
        raise ValidationError('Choose who may join the room.')
    if len(instructions) > INSTRUCTIONS_LIMIT:
        raise ValidationError('Room instructions are limited to 4,000 characters.')
    # The company row lock serializes the room creations of one company, so the limit and the name checks below see
    # each room that an earlier creation committed. The name check ignores case; the database constraint does not.
    Organization.objects.select_for_update().only('pk').get(pk=member.organization_id)
    live = Room.objects.filter(organization_id=member.organization_id, deleted_at=None)
    if live.count() >= ROOM_LIMIT:
        raise ValidationError('This company has reached its limit of rooms.')
    if live.filter(name__iexact=name).exists():
        raise ValidationError('A room with that name already exists.')
    room = Room.objects.create(organization_id=member.organization_id, name=name, visibility=visibility,
                               created_by=member, instructions=instructions.strip(),
                               instructions_version=1 if instructions.strip() else 0)
    RoomMember.objects.create(room=room, membership=member)
    return room


def join_room(member, room, *, added_by=None):
    """Join, or add `member` to, `room`; a current member is left as is."""
    if is_member(room, member):
        return False
    RoomMember.objects.create(room=room, membership=member, added_by=added_by)
    return True


def leave_room(member, room, *, removed_by=None):
    """`member` leaves `room`, or the creator `removed_by` removes them. The
    last member may not leave: a room keeps at least one member."""
    if is_member(room, member) and not active_members(room).exclude(membership=member).exists():
        raise ValidationError(f'You are the last person in "{room.name}", so you cannot leave it. '
                              'A room keeps at least one member; delete the room instead.')
    now = timezone.now()
    changed = False
    for row in room.members.filter(left_at=None, membership=member):
        row.left_at = now
        row.removed_by = removed_by
        row.save(update_fields=['left_at', 'removed_by'])
        changed = True
    # A member who leaves takes their bots with them: a bot owned by a subject
    # who is not a room member cannot be in the room.
    for bot in room.bots.filter(owner=member, state__in=(RoomBot.State.INVITED, RoomBot.State.ACCEPTED)):
        bot.state = RoomBot.State.REMOVED
        bot.decided_at = now
        # The member who removed the owner, not the bot's owner, removes the bot.
        bot._removed_by = str((removed_by or member).pk)
        bot.save(update_fields=['state', 'decided_at'])
    return changed


def remove_member(creator, room, person):
    """The room's creator removes another current member, who leaves as if they
    had left themself: their bots leave too, and their routines and relays
    posting to the room pause or end at the next room publication."""
    if room.created_by_id != creator.pk:
        raise ValidationError('Only the person who created this room can remove people from it.')
    if person.pk == creator.pk:
        raise ValidationError('Use Leave room to leave it yourself.')
    if not is_member(room, person):
        raise ValidationError(f'{display_name(person.user)} is not in "{room.name}".')
    return leave_room(person, room, removed_by=creator)


def may_delete(member, room):
    """The creator while in the room, or, once the creator has left, its last member."""
    if not is_member(room, member):
        return False
    if room.created_by_id == member.pk:
        return True
    return (not is_member(room, room.created_by)
            and not active_members(room).exclude(membership=member).exists())


def delete_room(member, room):
    """Delete `room` for everyone. The row stays, marked deleted, with its
    membership history; the next room publication drops it from the content
    service, which deletes its folder and ends its routines. An extension can
    refuse the delete.

    Every current member leaves and every bot in the room is
    removed, like a leave or removal; the deleting member leaves, and
    everyone else is removed by them. Waiting bot invitations lapse with the
    room and are not changed (ADR 0133)."""
    from .record_purges import record_holds
    if not may_delete(member, room):
        raise ValidationError('Only the person who created this room can delete it, '
                              'or its last member once they have left.')
    # docs/editions.md: only an extension refuses a delete; its part gives the reason.
    holds = record_holds()
    refusal = None if holds is None else holds.room_hold_reason(room.organization_id)
    if refusal is not None:
        raise ValidationError(refusal)
    now = timezone.now()
    for row in room.members.select_for_update().filter(left_at=None):
        row.left_at = now
        row.removed_by = None if row.membership_id == member.pk else member
        row.save(update_fields=['left_at', 'removed_by'])
    for bot in room.bots.select_for_update().filter(state=RoomBot.State.ACCEPTED):
        bot.state = RoomBot.State.REMOVED
        bot.decided_at = now
        bot._removed_by = str(member.pk)
        bot.save(update_fields=['state', 'decided_at'])
    room.deleted_at = now
    room.deleted_by = member
    room.save(update_fields=['deleted_at', 'deleted_by'])
    return room


def remove_member_bots_everywhere(member, *, actor=None):
    """An owner who leaves the company removes all their bots from every room.
    ``actor``, a Membership, is the administrator who removed the owner."""
    now = timezone.now()
    for bot in RoomBot.objects.filter(owner=member, state__in=(RoomBot.State.INVITED, RoomBot.State.ACCEPTED)):
        bot.state = RoomBot.State.REMOVED
        bot.decided_at = now
        bot._removed_by = str((actor or member).pk)
        bot.save(update_fields=['state', 'decided_at'])


def remove_deleted_bot(owner, bot):
    """Owner, 2026-11-11: the owner deleted the agent, so it leaves every room it is in, as if
    the owner removed it; its room routines end at the next room publication ("the agent left the
    room"). Only the owner's own rows change, so a wrong identifier removes nothing of another member."""
    now = timezone.now()
    removed = 0
    for participant in RoomBot.objects.select_for_update().filter(owner=owner, bot=bot, state=RoomBot.State.ACCEPTED):
        participant.state = RoomBot.State.REMOVED
        participant.decided_at = now
        participant.save(update_fields=['state', 'decided_at'])
        removed += 1
    return removed


def invite_bot(member, room, owner, bot=None):
    """Ask `owner`, a current room member, to put one of their bots in the room.
    A member adding their own bot names it and it joins at once, answering any
    invitation waiting for them: asking themself for consent would add
    nothing. Without a bot named, an owner inviting themself gets a pending
    invitation as before."""
    if not is_member(room, owner):
        raise ValidationError(f'{display_name(owner.user)} is not in this room. Add them first.')
    if bot:
        if owner.pk != member.pk:
            raise ValidationError('Only an agent\'s owner can add it to a room. Ask them instead.')
        try:
            bot = UUID(str(bot))
        except ValueError as exc:
            raise ValidationError('Choose one of your agents.') from exc
        if room.bots.filter(bot=bot, state=RoomBot.State.ACCEPTED).exists():
            raise ValidationError('That agent is already in this room.')
        # A waiting invitation for this owner is answered by the bot they add.
        waiting = room.bots.select_for_update().filter(owner=owner, state=RoomBot.State.INVITED).first()
        if waiting:
            return accept_bot(owner, room, waiting.pk, bot)
        return RoomBot.objects.create(room=room, owner=owner, invited_by=member, bot=bot,
                                      state=RoomBot.State.ACCEPTED, decided_at=timezone.now())
    if room.bots.filter(owner=owner, state=RoomBot.State.INVITED).exists():
        raise ValidationError(f'{display_name(owner.user)} already has an invitation waiting in this room.')
    return RoomBot.objects.create(room=room, owner=owner, invited_by=member)


def _invitation(owner, room, pk):
    try:
        return room.bots.select_for_update().get(pk=_uuid(pk), owner=owner, state=RoomBot.State.INVITED)
    except RoomBot.DoesNotExist as exc:
        raise Http404 from exc


def accept_bot(owner, room, pk, bot):
    """The owner answers an invitation with one of their bots. The content
    service checks that the bot is theirs at each room turn; here the
    identifier is only recorded."""
    invitation = _invitation(owner, room, pk)
    try:
        bot = UUID(str(bot))
    except ValueError as exc:
        raise ValidationError('Choose one of your agents.') from exc
    if room.bots.filter(bot=bot, state=RoomBot.State.ACCEPTED).exists():
        raise ValidationError('That agent is already in this room.')
    invitation.bot = bot
    invitation.state = RoomBot.State.ACCEPTED
    invitation.decided_at = timezone.now()
    invitation.save(update_fields=['bot', 'state', 'decided_at'])
    return invitation


def decline_bot(owner, room, pk):
    invitation = _invitation(owner, room, pk)
    invitation.state = RoomBot.State.DECLINED
    invitation.decided_at = timezone.now()
    invitation.save(update_fields=['state', 'decided_at'])
    return invitation


def remove_bot(owner, room, pk):
    """The owner takes their accepted bot out of the room."""
    try:
        participant = room.bots.select_for_update().get(pk=_uuid(pk), owner=owner, state=RoomBot.State.ACCEPTED)
    except RoomBot.DoesNotExist as exc:
        raise Http404 from exc
    participant.state = RoomBot.State.REMOVED
    participant.decided_at = timezone.now()
    participant.save(update_fields=['state', 'decided_at'])
    return participant


# The connector services an owner may name in a room profile, by family.
# MEMORY_SOURCE, the agent's own note read and written in the room, is a source
# like the others, so the owner turns it on per room; it is not a connector read.
SOURCE_LABELS = {MEMORY_SOURCE: "Your agent's notes (two-way)"}


def source_labels():
    """The labels of the sources of a room: the open notes source and the sources that an extension names
    (tenancy.edition_text)."""
    from .edition_text import text
    return {**SOURCE_LABELS, **text('rooms.source_labels')}


def available_sources(member):
    """The sources a profile may name: the agent's own notes, the sources that an extension offers to the member
    (``room.sources``; the open edition has none), the read tools of the member's MCP servers and the room skills."""
    from workspaces.extensions import contribute
    notes = [{'value': MEMORY_SOURCE, 'label': SOURCE_LABELS[MEMORY_SOURCE]}]
    provided = list(contribute('room.sources', member=member) or ())
    return notes + provided + mcp_sources(member) + skill_sources(member)


_SKILL_SOURCE_CACHE_LIMIT = 1024
_SKILL_SOURCE_CACHE_LOCK = threading.Lock()
# Skill revisions are content-addressed by (scope, pk, digest), so extracted helper metadata is immutable.
_SKILL_SOURCE_CACHE: dict[tuple[str, str, str], tuple[str, list] | None] = {}


def skill_sources(member):
    """ADR 0292: each published platform skill, and each published company skill shared with the
    whole company, whose newest revision pins helpers that a room turn may run, as `skill:<name>`. A room
    turn reads only these skills (ADR 0133 amendment of 2026-11-16), so a team skill is not offered."""
    from django.db import connection
    from workspaces.skill_frontmatter import room_helpers_of, room_views_of
    from .models import Connector, PlatformSkill, TenantSkillRevision
    pg = connection.vendor == 'postgresql'
    platform_qs = PlatformSkill.objects.filter(state=PlatformSkill.State.PUBLISHED).order_by('name', '-revision')
    if pg:
        platform_qs = platform_qs.distinct('name')
    tenant_qs = TenantSkillRevision.objects.filter(
        organization=member.organization, state=TenantSkillRevision.State.PUBLISHED,
    ).order_by('name', '-revision')
    if pg:
        tenant_qs = tenant_qs.distinct('name')

    candidates, seen = [], set()
    for pk, name, _rev, digest in platform_qs.values_list('pk', 'name', 'revision', 'digest'):
        if name in seen:
            continue
        seen.add(name)
        candidates.append(('platform', pk, name, digest))
    for pk, name, _rev, digest, audience in tenant_qs.values_list('pk', 'name', 'revision', 'digest', 'audience'):
        if name in seen:
            continue
        seen.add(name)
        if audience != Connector.EVERYONE:
            continue
        candidates.append(('company', pk, name, digest))

    resolved: dict[tuple[str, str, str], tuple[str, list] | None] = {}
    misses = {'platform': [], 'company': []}
    with _SKILL_SOURCE_CACHE_LOCK:
        for tag, pk, _name, digest in candidates:
            key = (tag, str(pk), digest)
            if key in _SKILL_SOURCE_CACHE:
                resolved[key] = _SKILL_SOURCE_CACHE[key]
            else:
                misses[tag].append((pk, digest))
    for tag, model in (('platform', PlatformSkill), ('company', TenantSkillRevision)):
        if not misses[tag]:
            continue
        pks = [pk for pk, _ in misses[tag]]
        files_by_pk = dict(model.objects.filter(pk__in=pks).values_list('pk', 'files'))
        updates = []
        for pk, digest in misses[tag]:
            key = (tag, str(pk), digest)
            text = (files_by_pk.get(pk) or {}).get('SKILL.md')
            pins = room_helpers_of(text) if isinstance(text, str) else None
            entry = (pins[1], room_views_of(text)) if pins else None
            resolved[key] = entry
            updates.append((key, entry))
        with _SKILL_SOURCE_CACHE_LOCK:
            for key, entry in updates:
                while len(_SKILL_SOURCE_CACHE) >= _SKILL_SOURCE_CACHE_LIMIT and key not in _SKILL_SOURCE_CACHE:
                    oldest = next(iter(_SKILL_SOURCE_CACHE), None)
                    if oldest is None:
                        break
                    _SKILL_SOURCE_CACHE.pop(oldest, None)
                _SKILL_SOURCE_CACHE[key] = entry

    newest = {}
    for tag, pk, name, digest in candidates:
        entry = resolved.get((tag, str(pk), digest))
        if entry is not None:
            newest[name] = entry
    # ADR 0292 amendment 2026-11-17: the room panel folds the files under the prefix and shows the views.
    return [{'value': f'skill:{name}', 'label': f'{name} (skill helpers)', 'files': prefix, 'views': copy.deepcopy(views)}
            for name, (prefix, views) in sorted(newest.items())]


def mcp_sources(member):
    """ADR 0254, 2026-11-12: each remote MCP connector that this member receives,
    that the host calls itself, and that has a Read tool, as `mcp:<label>`. A room's computer runs
    no tools, so a connector that a member reaches through their own network is not offered."""
    from .connector_endpoints import current_connectors
    from .models import Connector
    from .company_control_guards import mcp_served
    from .teams import active_team_ids
    teams, sources = None, []
    for record in current_connectors(member.organization):
        if (record.kind != Connector.Kind.MCP or not record.enabled or record.route != Connector.Route.DIRECT_HOST
                or not any(record.effects.get(operation) == 'read' for operation in record.operations)
                or not mcp_served(record)):
            continue
        if record.audience != Connector.EVERYONE:
            teams = set(active_team_ids(member)) if teams is None else teams
            if not set(record.audience) & teams:
                continue
        sources.append({'value': f'mcp:{record.label}', 'label': f'{record.label} (read tools)'})
    return sources


def set_profile(owner, room, pk, families, available):
    """The owner sets their accepted bot's room profile: a subset of the
    sources their own connections offer. An answer that read a connector source
    waits for the owner's review; the agent's notes alone do not make it wait."""
    try:
        participant = room.bots.select_for_update().get(pk=_uuid(pk), owner=owner, state=RoomBot.State.ACCEPTED)
    except RoomBot.DoesNotExist as exc:
        raise Http404 from exc
    offered = {item['value'] for item in available}
    chosen = []
    for family in families:
        family = str(family)
        if family not in offered:
            raise ValidationError('Choose only sources your own connections offer.')
        if family not in chosen:
            chosen.append(family)
    chosen.sort()
    from workspaces.room_store import ROOM_SKILLS, skill_names
    if len(skill_names(chosen)) > ROOM_SKILLS:
        raise ValidationError(f'Choose at most {ROOM_SKILLS} skills for one room.')
    if chosen == list(participant.profile):
        return participant, False
    participant.profile = chosen
    participant.profile_version += 1
    participant._profile_change = True
    participant.save(update_fields=['profile', 'profile_version'])
    return participant, True


def set_instructions(member, room, text, members_edit=None):
    """Edit the room instructions: the creator, or any member when the creator allows it."""
    if room.created_by_id != member.pk and not room.members_edit_instructions:
        raise Http404
    if len(text) > INSTRUCTIONS_LIMIT:
        raise ValidationError('Room instructions are limited to 4,000 characters.')
    text = text.strip()
    fields = []
    if text != room.instructions:
        room.instructions = text
        room.instructions_version += 1
        fields += ['instructions', 'instructions_version']
    if members_edit is not None and room.created_by_id == member.pk and members_edit != room.members_edit_instructions:
        room.members_edit_instructions = members_edit
        fields.append('members_edit_instructions')
    if fields:
        room.save(update_fields=fields)
    return bool(fields)


def rooms_snapshot(member):
    """Credential-free Rooms drawer data for `member`: the rooms they may see,
    with members and bots, and the bot invitations waiting for them."""
    if member is None or member.status != Membership.Status.ACTIVE:
        return None
    mine = set(RoomMember.objects.filter(membership=member, left_at=None).values_list('room_id', flat=True))
    rooms = Room.objects.filter(organization_id=member.organization_id, deleted_at=None).filter(
        models_q_visible(mine)).select_related('created_by__user').prefetch_related(
        'members__membership__user', 'bots__owner__user', 'bots__invited_by__user')
    def person(row):
        return {'handle': handle(row), 'name': display_name(row.user)}
    rows = []
    for room in rooms:
        joined = room.pk in mine
        # The creator, while in the room, may remove anyone else in it.
        removes = joined and room.created_by_id == member.pk
        members = [{**person(row.membership), 'removable': removes and row.membership_id != member.pk}
                   for row in room.members.all() if row.left_at is None]
        bots = [{'id': str(bot.pk), 'owner_name': display_name(bot.owner.user),
                 'invited_by': display_name(bot.invited_by.user), 'invited_by_me': bot.invited_by_id == member.pk,
                 'state': bot.state,
                 'bot': str(bot.bot) if bot.bot else '', 'mine': bot.owner_id == member.pk,
                 'profile': list(bot.profile), 'profile_version': bot.profile_version}
                for bot in room.bots.all() if bot.state in (RoomBot.State.INVITED, RoomBot.State.ACCEPTED)]
        # The control plane sees membership and bot changes, not posts: the
        # newest of those is the room's last change a non-member may read.
        stamps = [room.created_at, *(row.joined_at for row in room.members.all()),
                  *(row.left_at for row in room.members.all() if row.left_at),
                  *(row.decided_at for row in room.bots.all() if row.decided_at)]
        rows.append({'id': str(room.pk), 'name': room.name, 'visibility': room.visibility,
                     'created_by': display_name(room.created_by.user), 'joined': joined,
                     'changed_at': int(max(stamps).timestamp()),
                     'members': members, 'bots': bots, 'instructions': room.instructions,
                     'instructions_version': room.instructions_version,
                     'can_edit_instructions': joined and (room.created_by_id == member.pk or room.members_edit_instructions),
                     'is_creator': room.created_by_id == member.pk,
                     'can_delete': joined and _may_delete_loaded(room, member),
                     'members_edit_instructions': room.members_edit_instructions})
    colleagues = [person(row) for row in Membership.objects.filter(
        organization_id=member.organization_id, status=Membership.Status.ACTIVE).exclude(pk=member.pk)
        .select_related('user').order_by('created_at')[:4096]]
    return {'rooms': rows, 'colleagues': colleagues, 'viewer': handle(member), 'chat': settings.BOT_CHAT_CONFIGURED,
            'sources': available_sources(member),
            'visibilities': [{'value': value, 'label': label} for value, label in Room.Visibility.choices],
            'actions': {name: reverse(f'room-{name}') for name in
                        ('create', 'join', 'leave', 'delete', 'remove-member', 'add-member', 'invite-bot', 'accept-bot', 'decline-bot',
                         'remove-bot', 'instructions', 'bot-profile')}}


def _may_delete_loaded(room, member):
    """`may_delete` over the prefetched members, for the snapshot."""
    present = {row.membership_id for row in room.members.all() if row.left_at is None}
    return room.created_by_id == member.pk or (room.created_by_id not in present and present == {member.pk})


def models_q_visible(mine):
    from django.db.models import Q
    return Q(visibility=Room.Visibility.COMPANY) | Q(pk__in=mine)


def _wants_json(request):
    return 'application/json' in request.headers.get('Accept', '')


def _done(request, text):
    """A form post returns to the page with a notice; the chat page's rooms
    island asks for JSON and gets the notice with the fresh snapshot."""
    if _wants_json(request):
        return JsonResponse({'notice': text, 'snapshot': rooms_snapshot(_viewer(request))})
    request.session['room_notice'] = text
    return redirect('home')


@never_cache
@login_required
def room_snapshot(request):
    """The viewer's current rooms, for the chat page's rooms island."""
    if request.method != 'GET':
        raise Http404
    return JsonResponse(rooms_snapshot(_viewer(request)))


def _form(request, *names):
    return [request.POST.get(name, '') for name in names]


def _action(request, run):
    """Run one room change for the viewer inside a transaction; validation
    messages become the drawer notice, and not-found stays not found."""
    member = _viewer(request)
    try:
        with transaction.atomic():
            text = run(member)
    except ValidationError as exc:
        return _done(request, '; '.join(exc.messages))
    return _done(request, text)


@never_cache
@login_required
@require_POST
def room_create(request):
    name, visibility, instructions = _form(request, 'name', 'visibility', 'instructions')
    def run(member):
        room = create_room(member, name, visibility or Room.Visibility.COMPANY, instructions)
        return f'Room "{room.name}" created. You are its first member.'
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_join(request):
    def run(member):
        room = visible_room(member, request.POST.get('room'), lock=True)
        if room.visibility != Room.Visibility.COMPANY:
            raise Http404
        return (f'You joined "{room.name}".' if join_room(member, room) else f'You are already in "{room.name}".')
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_leave(request):
    def run(member):
        room = member_room(member, request.POST.get('room'), lock=True)
        leave_room(member, room)
        return f'You left "{room.name}". Your agents left with you.'
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_delete(request):
    def run(member):
        room = member_room(member, request.POST.get('room'), lock=True)
        delete_room(member, room)
        return f'"{room.name}" is deleted. Its people and agents left, and its routines ended.'
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_remove_member(request):
    def run(member):
        room = member_room(member, request.POST.get('room'), lock=True)
        value = request.POST.get('person')
        person = _room_person(room, value) or _colleague(member, value)
        remove_member(member, room, person)
        return (f'{display_name(person.user)} is no longer in "{room.name}". Their agents left with them, '
                'and their earlier posts keep their audience.')
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_add_member(request):
    def run(member):
        room = member_room(member, request.POST.get('room'), lock=True)
        colleague = _colleague(member, request.POST.get('person'))
        name = display_name(colleague.user)
        return (f'{name} is now in "{room.name}".' if join_room(colleague, room, added_by=member)
                else f'{name} is already in "{room.name}".')
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_invite_bot(request):
    def run(member):
        room = member_room(member, request.POST.get('room'), lock=True)
        owner = _colleague(member, request.POST.get('owner'))
        if invite_bot(member, room, owner, request.POST.get('bot')).state == RoomBot.State.ACCEPTED:
            return f'Your agent is in "{room.name}". It answers only from the room conversation.'
        if owner.pk == member.pk:
            return f'Choose which of your agents joins "{room.name}".'
        return f'{display_name(owner.user)} has been asked to put one of their agents in "{room.name}".'
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_accept_bot(request):
    def run(member):
        room = member_room(member, request.POST.get('room'), lock=True)
        accept_bot(member, room, request.POST.get('invitation'), request.POST.get('bot'))
        return f'Your agent is in "{room.name}". It answers only from the room conversation.'
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_decline_bot(request):
    def run(member):
        room = member_room(member, request.POST.get('room'), lock=True)
        decline_bot(member, room, request.POST.get('invitation'))
        return f'You declined the invitation in "{room.name}".'
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_remove_bot(request):
    def run(member):
        room = member_room(member, request.POST.get('room'), lock=True)
        remove_bot(member, room, request.POST.get('participant'))
        return f'Your agent left "{room.name}". Its earlier posts keep their audience.'
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_bot_profile(request):
    def run(member):
        room = member_room(member, request.POST.get('room'), lock=True)
        participant, changed = set_profile(member, room, request.POST.get('participant'),
                                           request.POST.getlist('sources'), available_sources(member))
        if not changed:
            return f'Your agent\'s sources in "{room.name}" are unchanged.'
        connectors = connector_sources(participant.profile)
        if participant.profile:
            names = ', '.join(source_labels().get(f, f[4:] + ' read tools' if f.startswith('mcp:') else
                                                f[6:] + ' skill helpers' if SKILL_SOURCE.fullmatch(f) else f)
                              for f in participant.profile)
            return (f'Your agent may now read {names} in "{room.name}". '
                    + ('An answer that reads your connected services waits for your review before the room sees it. '
                       if connectors else '')
                    + ('Members can ask it about its notes, and what it notes in the room your other chats see.'
                       if MEMORY_SOURCE in participant.profile else ''))
        return (f'Your agent answers only from the conversation in "{room.name}" again; '
                'its answers post at once.')
    return _action(request, run)


@never_cache
@login_required
@require_POST
def room_instructions(request):
    def run(member):
        room = member_room(member, request.POST.get('room'), lock=True)
        members_edit = {'on': True, 'off': False}.get(request.POST.get('members_edit', ''))
        changed = set_instructions(member, room, request.POST.get('instructions', ''), members_edit)
        return (f'Room instructions for "{room.name}" saved as version {room.instructions_version}.'
                if changed else f'Room instructions for "{room.name}" are unchanged.')
    return _action(request, run)
