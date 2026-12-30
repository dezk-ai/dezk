"""The daily expiry run of the open edition (docs/editions.md decision 1, owner decision of 2026-11-28).

The open edition deletes conversation records after the retention period of the company.
``scripts/dezk_open.py expire`` runs :func:`expire_company` once a day for each company, from the timer of the
Community install.
It uses the store calls of the content stores: the old terminal and unfinished turns, the ended routines and
their turn links, the spool files of the expired attachments, and the marks of the assistant conversations that
hold no turn.
The period is the newest retention revision of the company, or ``DEFAULT_DAYS`` when it has none.
An Admin assistant conversation keeps ``ADMIN_ASSISTANT_DAYS`` when that is shorter.
The run reads no hold: an open install refuses to start on a database with a placed hold
(``tenancy.record_purges.refuse_placed_holds``, the hold decision of 2026-11-29).
The open edition reads no keep rule, so this run refuses an edition that registers keep rules.

Each step reads at most ``MAX_PAGES`` pages of ``PAGE`` rows, so one run is bounded; ``more`` says that a step
stopped at its bound, and the next run goes on.
The run writes no audit record.
It prints one line with the counts for each company.
These are application guards in a root maintenance process, not a security boundary.

The same run erases each deleted member (owner decision of 2026-11-28): their turns and attachment files, then
their notes, agents, routines, skills and room routine prompts, with no audit record and no hold:
:func:`deleted_members` reads the members whose computer is gone, which proves that no run of theirs is live
(ADR 0094 amendment of 2026-11-04).
The open edition sets no other wait: a member is erased at the first run after their computer is freed.
A member is marked erased (``Membership.content_erased_at``) only when all of these are gone, so a run that stops
at its bound or fails for one member goes on at the next run.
The open content service reads its conversation keys in process (``workspaces.local_keys``), so this run retires
no key.

This module does not cover the erase of a company, room turns, backups, or the computers.
"""
from .assistant_contract import ADMIN
from .errors import ProviderDenied

PAGE = 128
MAX_PAGES = 256
DAY = 86_400
# ADR 0155: an Admin assistant conversation keeps 30 days after its last change.
ADMIN_ASSISTANT_DAYS = 30
# Deleted members erased by one run of one company.
MEMBER_LIMIT = 8
COUNTS = ('turns', 'unfinished', 'schedules', 'schedule_links', 'members_erased', 'members_left', 'member_turns',
          'attachment_files', 'marks')


def company_periods():
    """[(company, days)] for every company, from the control-plane database (Django).

    ``days`` is the newest retention revision of the company, else ``DEFAULT_DAYS``."""
    from tenancy.models import Organization, RetentionPolicy
    from tenancy.retention import DEFAULT_DAYS
    days = {}
    for company, value in RetentionPolicy.objects.order_by('organization_id', 'revision').values_list(
            'organization_id', 'conversation_days'):
        days[str(company)] = value
    return [(company, days.get(company, DEFAULT_DAYS))
            for company in sorted(str(value) for value in Organization.objects.values_list('pk', flat=True))]


def deleted_members(companies):
    """{company: [member]}: the deleted members of each company whose records are not erased and whose computer is
    gone (no workspace, or each one observed deleted, as ``tenancy.member_deletion.computer_freed``), oldest deletion
    first, at most MEMBER_LIMIT of each company (Django). A member whose computer is still pending is not read, so it
    cannot take the place of a freed one."""
    from tenancy.models import Membership
    from workspaces.models import Workspace
    running = Workspace.objects.exclude(observed_state=Workspace.State.DELETED).values('subject_id')
    found = {}
    for company in companies:
        members = Membership.objects.filter(organization_id=company, status=Membership.Status.DELETED,
                                            content_erased_at__isnull=True).exclude(pk__in=running)
        found[company] = [str(pk) for pk in
                          members.order_by('deleted_at', 'pk').values_list('pk', flat=True)[:MEMBER_LIMIT]]
    return found


def mark_erased(erased):
    """Record ``content_erased_at`` for each member of ``erased`` ({company: [member]}) whose turns and other records
    are all gone (Django). A later run does not read the member again."""
    from django.utils import timezone
    from tenancy.models import Membership
    marked = 0
    for company, members in erased.items():
        if members:
            marked += Membership.objects.filter(organization_id=company, pk__in=members,
                                                status=Membership.Status.DELETED,
                                                content_erased_at__isnull=True).update(content_erased_at=timezone.now())
    return marked


def _pages(read, act, cursor):
    """Act on each row of at most MAX_PAGES pages; return (count, more)."""
    count, after = 0, None
    for _ in range(MAX_PAGES):
        rows = [tuple(row) for row in read(after)]
        for row in rows:
            act(row)
            count += 1
        if len(rows) < PAGE:
            return count, False
        after = cursor(rows[-1])
    return count, True


def _turns(conversations, cutoff, scope):
    """Expire the terminal and then the unfinished turns before ``cutoff``; ``scope`` limits them to these agents."""
    options = {} if scope is None else {'assistant_bots': scope}
    finished, more = _pages(
        lambda after: conversations.expired_terminal_turns_page(cutoff, after=after, limit=PAGE, **options),
        lambda row: conversations.expire_terminal_turn(row[0], row[1], row[2], cutoff),
        lambda row: (row[3], row[4]))
    # A turn has a deadline much shorter than the shortest period, so no run is live in an unfinished turn here.
    unfinished, also = _pages(
        lambda after: conversations.expired_unfinished_turns_page(cutoff, after=after, limit=PAGE, **options),
        lambda row: conversations.expire_unfinished_turn(row[0], row[1], row[2], cutoff),
        lambda row: (row[3], row[4]))
    return finished, unfinished, more or also


def _marks(conversations, bots, tenant):
    """Forget the marks of assistant conversations that hold no turn, while each mark is unchanged."""
    forgotten, after = 0, None
    for _ in range(MAX_PAGES):
        page = bots.assistant_marks_page(tenant, after=after, limit=PAGE)
        if not page:
            return forgotten, False
        retained = conversations.conversations_with_turns([conversation for conversation, _ in page])
        candidates = [(conversation, updated) for conversation, updated in page if conversation not in retained]
        if candidates:
            forgotten += len(bots.assistant_forget_marks(tenant, candidates))
        if len(page) < PAGE:
            return forgotten, False
        after = page[-1][0]
    return forgotten, True


def _erase_member(tenant, subject, stores, now):
    """Erase every turn of the deleted member ``subject``, then their notes, agents, routines, skills and room
    routine prompts. Return (turns, erased); ``erased`` is False when the pass stopped at its bound, so the member
    keeps their other records and is not marked."""
    conversations, schedules, bots, skills, rooms = stores
    cutoff, turns, after = now + 1, 0, 0
    for _ in range(MAX_PAGES):
        rows = [tuple(row) for row in conversations.member_turns_page(subject, after=after, limit=PAGE)]
        for conversation, message, _recorded_at, activity, terminal in rows:
            after = activity
            (conversations.expire_terminal_turn if terminal else conversations.expire_unfinished_turn)(
                subject, conversation, message, cutoff)
            turns += 1
        if len(rows) < PAGE:
            try:
                conversations.notes_delete(subject)
                bots.erase_member(tenant, subject)
                schedules.erase_member(tenant, subject)
                skills.erase_member(tenant, subject)
                rooms.erase_member(tenant, subject)
            except (ProviderDenied, OSError):
                return turns, False
            return turns, True
    return turns, False


def _erase_members(tenant, members, stores, now):
    """Erase each member of ``members``; return (turns, [erased member], members left, more).
    A member whose erase fails or stops at its bound is left unmarked, and the next run tries again."""
    turns, erased, left = 0, [], 0
    for subject in members:
        try:
            count, done = _erase_member(tenant, subject, stores, now)
        except (ProviderDenied, OSError):
            count, done = 0, False
        turns += count
        if done:
            erased.append(subject)
        else:
            left += 1
    return turns, erased, left


def expire_company(conversations, schedules, bots, *, tenant, days, now, spool_root=None, members=(), skills=None,
                   rooms=None):
    """Expire the records of the company ``tenant`` that are older than ``days`` at ``now``; return the counts.

    ``conversations`` is the conversation store of the company; ``schedules`` and ``bots`` are the content stores.
    ``spool_root`` is the attachment spool; the caller can remove the files there.
    ``members`` are deleted members whose computer is gone (:func:`deleted_members`); ``skills`` and ``rooms`` are
    the content stores that their erase also needs. ``erased`` names the members whose records are all gone, for
    :func:`mark_erased`.
    The old turns go first, then the routines and their links, then the deleted members, then the files, and last
    the marks, so a step that stops leaves only records that a later run removes, and a member that cannot be erased
    does not stop the expiry of the company."""
    from .chat_attachments import remove_expired_attachment_files
    if type(days) is not int or not 1 <= days <= 3650 or type(now) not in (int, float) or not now > days * DAY:
        raise ProviderDenied('Invalid open expiry period.')
    cutoff = now - days * DAY
    kinds = bots.assistant_kinds(tenant)
    if any(kind != ADMIN for kind in kinds.values()):
        # The open edition has only the Admin assistant; an agent of another kind keeps its records.
        raise ProviderDenied('An assistant kind of another edition has no open period.')
    if members and (skills is None or rooms is None):
        raise ProviderDenied('The erase of a deleted member needs the skill and room stores.')
    counts = dict.fromkeys(COUNTS, 0)
    counts['turns'], counts['unfinished'], more = _turns(conversations, cutoff, None)
    assistant = now - ADMIN_ASSISTANT_DAYS * DAY
    if kinds and assistant > cutoff:
        finished, unfinished, also = _turns(conversations, assistant, frozenset(kinds))
        counts['turns'] += finished
        counts['unfinished'] += unfinished
        more = more or also
    counts['schedules'], also = _pages(
        lambda after: schedules.expired_schedules_page(tenant, cutoff, after=after, limit=PAGE),
        lambda row: schedules.expire_schedule(tenant, row[2], cutoff),
        lambda row: (row[3], row[2]))
    more = more or also
    for fired in (False, True):
        forgotten, also = _pages(
            lambda after, *, fired=fired: schedules.expired_schedule_links_page(tenant, cutoff, fired=fired, after=after, limit=PAGE),
            lambda row, *, fired=fired: schedules.forget_schedule_link(tenant, row[0], row[1], row[2], cutoff, fired=fired),
            lambda row: (row[3], row[2]))
        counts['schedule_links'] += forgotten
        more = more or also
    counts['member_turns'], erased, counts['members_left'] = _erase_members(
        tenant, members, (conversations, schedules, bots, skills, rooms), now)
    counts['members_erased'] = len(erased)
    more = more or counts['members_left'] > 0
    if spool_root is not None:
        counts['attachment_files'] = remove_expired_attachment_files(conversations, spool_root)
    bots.assistant_purge(now=now)
    counts['marks'], also = _marks(conversations, bots, tenant)
    return dict(counts, more=more or also, erased=erased)


def summary(tenant, days, counts):
    """The log line of one company."""
    return (f'Open expiry: tenant={tenant} days={days} '
            + ' '.join(f'{name}={counts[name]}' for name in COUNTS) + f" more={'yes' if counts['more'] else 'no'}")
