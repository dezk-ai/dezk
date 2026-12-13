"""Saved routines of the assistants.

A member who can use an assistant saves a routine: a short name, a prompt,
and a schedule (daily, weekly on chosen days, or monthly on one day) at a
local time in an IANA time zone. Only that membership reads or changes it.

The control plane schedules each run with ``run_assistant_routines``. A
claim advances ``next_run_at`` to the next due time after now with a
conditional update, under ``select_for_update(skip_locked=True)`` where the
database has row locks, so each due time runs once. A worker that was down
runs a missed routine once, not once for each missed time.

Each run rebuilds the principal from the stored membership, as the website
adapter does from a session; the model and the client never supply it. A
member who left, is suspended, or lost the role the routine needs pauses the
routine with the reason and an alert, and nothing runs. The run uses the
same administrative round service, grants, and limits as an interactive
turn, and it is offered read tools only. An extension assistant kind may
supply its own pre-run check through ``tenancy.assistant_bots``.

The answer is added to the routine's own conversation, and the owner gets
an alert. Creating, editing, pausing, resuming, deleting, and asking for a
run now go through the audit sink before the change commits.

Every check here is an application guard in the control plane.
"""
import calendar
import logging
import unicodedata
from dataclasses import dataclass
from datetime import datetime, time as clock_time, timedelta, timezone as dt_timezone
from functools import lru_cache
from uuid import UUID
from zoneinfo import ZoneInfo, available_timezones

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import audit_sink
from .models import AssistantRoutine, Membership

log = logging.getLogger(__name__)

NAME_LIMIT = 60
PROMPT_LIMIT = 2000
ROUTINES_PER_ASSISTANT = 20
RUNS_KEPT = 20
# A run takes at most eight rounds of up to 90 seconds; a claim older than this is abandoned.
RUN_LEASE = timedelta(minutes=20)
CLAIMS_PER_PASS = 5
# The typical run for the page's cost estimate: four steps of this size.
ESTIMATE_STEPS, ESTIMATE_INPUT, ESTIMATE_OUTPUT = 4, 12_000, 600
_REFUSED = frozenset('  ‪‫‬‭‮⁦⁧⁨⁩')
WEEKDAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')

# The closed run outcomes, in plain words for the page. The side of a reserved kind that an extension adds gives the
# text of its own outcomes, and its text comes first (docs/editions.md): see :func:`status_text`.
STATUS_TEXT = {
    'ready': 'Ready',
    'round_limit': 'Stopped: it needed too many steps',
    'paused': 'Paused',
    'not_permitted': 'Stopped: your access changed',
    'incomplete': 'Stopped: the answer was cut off',
    'busy': 'Skipped: the previous run was still running',
    'failed': 'Did not finish',
    'spend_cap': 'Stopped: it reached a cost limit',
}
PAUSE_TEXT = {
    AssistantRoutine.PauseReason.OWNER: 'You paused it.',
    AssistantRoutine.PauseReason.ROLE: 'You no longer have the role it needs.',
    AssistantRoutine.PauseReason.SUSPENDED: 'Your access is suspended.',
    AssistantRoutine.PauseReason.LEFT: 'You are no longer a member of this company.',
}


def _side_texts():
    """The routine texts of the side of a reserved kind that an extension adds (its ``routines``), or None in the
    open edition."""
    from .assistant_bots import sides
    return next((side.routines for side in sides().values()), None)


def status_text(status):
    """The plain words of a run outcome, or None for an unknown one."""
    texts = _side_texts()
    return (texts.STATUS_TEXT.get(status) if texts is not None else None) or STATUS_TEXT.get(status)


def pause_text(reason):
    texts = _side_texts()
    return PAUSE_TEXT.get(reason) or (texts.PAUSE_TEXT.get(reason) if texts is not None else None)


class RoutineError(Exception):
    """A closed refusal with a plain message for the page."""

    def __init__(self, message, not_found=False):
        super().__init__(message)
        self.not_found = not_found


NOT_FOUND = 'That routine was not found.'


# Validation ---------------------------------------------------------------

@lru_cache(maxsize=1)
def _zones():
    return frozenset(zone for zone in available_timezones() if '/' in zone or zone == 'UTC')


def checked_name(value):
    """An internal change rules: one line of plain text, at most 60 characters."""
    if type(value) is not str:
        raise ValidationError('Enter a name as plain text.')
    name = value.strip()
    if not name:
        raise ValidationError('Enter a name.')
    if any(unicodedata.category(character) == 'Cc' or character in _REFUSED for character in name):
        raise ValidationError('Use one line of plain text for the name.')
    if len(name) > NAME_LIMIT:
        raise ValidationError(f'Use a name of no more than {NAME_LIMIT} characters.')
    return name


def checked_prompt(value):
    if type(value) is not str or not value.strip():
        raise ValidationError('Enter what the assistant should do.')
    prompt = value.strip()
    if any(unicodedata.category(character) == 'Cc' and character not in '\n\t' for character in prompt) or any(
            character in _REFUSED for character in prompt):
        raise ValidationError('Use plain text for the prompt.')
    if len(prompt) > PROMPT_LIMIT:
        raise ValidationError(f'Use a prompt of no more than {PROMPT_LIMIT} characters.')
    return prompt


def checked_schedule(value):
    """The closed schedule: frequency, days, month day, local time, and zone."""
    if type(value) is not dict or not set(value) <= {'frequency', 'days', 'month_day', 'time', 'time_zone'}:
        raise ValidationError('Choose a schedule.')
    frequency = value.get('frequency')
    if frequency not in AssistantRoutine.Frequency.values:
        raise ValidationError('Choose daily, weekly, or monthly.')
    days, month_day = [], None
    if frequency == AssistantRoutine.Frequency.WEEKLY:
        days = value.get('days')
        if (type(days) is not list or not days or len(days) > 7
                or any(type(day) is not int or not 0 <= day <= 6 for day in days) or len(set(days)) != len(days)):
            raise ValidationError('Choose at least one day of the week.')
        days = sorted(days)
    elif frequency == AssistantRoutine.Frequency.MONTHLY:
        month_day = value.get('month_day')
        if type(month_day) is not int or not 1 <= month_day <= 31:
            raise ValidationError('Choose a day of the month from 1 to 31.')
    text = value.get('time')
    try:
        if type(text) is not str or len(text) != 5 or text[2] != ':':
            raise ValueError
        local = clock_time(int(text[:2]), int(text[3:]))
    except ValueError:
        raise ValidationError('Enter a time as HH:MM, for example 08:00.') from None
    zone = value.get('time_zone')
    if type(zone) is not str or zone not in _zones():
        raise ValidationError('Choose a time zone from the list.')
    return {'frequency': frequency, 'days': days, 'month_day': month_day, 'local_time': local, 'time_zone': zone}


# Schedule -----------------------------------------------------------------

def _matches(schedule, day):
    frequency = schedule['frequency']
    if frequency == AssistantRoutine.Frequency.DAILY:
        return True
    if frequency == AssistantRoutine.Frequency.WEEKLY:
        return day.weekday() in schedule['days']
    last = calendar.monthrange(day.year, day.month)[1]
    return day.day == min(schedule['month_day'], last)


def next_due(schedule, after):
    """The first due time strictly after ``after``, in UTC.

    The local time is read in the routine's zone. A local time that a
    spring-forward change skips runs at the same offset as before the change,
    which is one hour later on the wall clock. A local time that an autumn
    change repeats runs once, at its first occurrence. A monthly day past the
    end of a shorter month runs on that month's last day."""
    zone = ZoneInfo(schedule['time_zone'])
    local_after = after.astimezone(zone)
    day = local_after.date()
    for _ in range(400):
        if _matches(schedule, day):
            candidate = datetime.combine(day, schedule['local_time'], tzinfo=zone).astimezone(dt_timezone.utc)
            if candidate > after:
                return candidate
        day += timedelta(days=1)
    raise ValidationError('No run fits this schedule.')


def schedule_of(routine):
    return {'frequency': routine.frequency, 'days': list(routine.days or []), 'month_day': routine.month_day,
            'local_time': routine.local_time, 'time_zone': routine.time_zone}


def _side(assistant):
    """The side of the reserved kind that an extension adds for a routine `assistant` value that is not the Admin
    assistant's (`tenancy.assistant_bots.side_of_routine`). The open edition has none, so a routine of another
    kind refuses there; `can_use` and `owner_now` give no such routine to its members."""
    from workspaces.extensions import NOT_OFFERED
    from .assistant_bots import side_of_routine
    found, _ = side_of_routine(assistant)
    if found is None:
        raise ValidationError(NOT_OFFERED)
    return found


def _holds_role(current, assistant):
    """Whether a current member row holds the role of the side for a routine `assistant` value of a kind that an
    extension adds; False when no extension gives the kind."""
    from .assistant_bots import side_of_routine
    found, _ = side_of_routine(assistant)
    return found is not None and current is not None and current.has_role(found.ROLE)


# Access -------------------------------------------------------------------

def can_use(member, assistant):
    """Whether this member can use the assistant now: any administrative
    capability for the Admin assistant, or the role that the side of another
    kind names, composed with any other roles (ADR 0149)."""
    from django.conf import settings
    if not settings.ADMIN_ASSISTANT_ENABLED or not isinstance(member, Membership):
        return False
    if assistant != AssistantRoutine.Assistant.ADMIN:
        from .assistant_bots import side_of_routine
        from .capabilities import current_member
        return side_of_routine(assistant)[0] is not None and _holds_role(current_member(member), assistant)
    from .admin_commands import ADMIN_CAPABILITIES
    from .capabilities import capabilities
    return bool(capabilities(member) & ADMIN_CAPABILITIES)


def owner_now(routine):
    """The routine's owner as a current membership, or None and the pause
    reason. Built from the stored membership, never from the model or a client."""
    from .capabilities import capabilities, current_member
    from .admin_commands import ADMIN_CAPABILITIES
    stored = Membership.objects.filter(pk=routine.membership_id, organization_id=routine.organization_id).select_related(
        'user', 'organization').first()
    reasons = AssistantRoutine.PauseReason
    if stored is None or stored.status in (Membership.Status.DELETED, Membership.Status.PROVISIONED,
                                           Membership.Status.SETUP):
        return None, reasons.LEFT
    if stored.status == Membership.Status.SUSPENDED or not stored.user.is_active or stored.organization.locked_at:
        return None, reasons.SUSPENDED
    current = current_member(stored)
    if current is None:
        return None, reasons.LEFT
    if routine.assistant != AssistantRoutine.Assistant.ADMIN:
        allowed = _holds_role(current, routine.assistant)
    else:
        allowed = bool(capabilities(current) & ADMIN_CAPABILITIES)
    return (current, None) if allowed else (None, reasons.ROLE)


# Audit sink --------------------------------------------------------------

def _audit(routine, verb, composer, member=None, reason=None):
    """Give the record to the audit sink inside the caller's transaction, before
    the change commits (ADR 0103). The caller resolved the ``composer``
    (:func:`audit_sink.records`) before any effect."""
    audit_sink.reserve_then_record(audit_sink.composed('routine', {
        'tenant': str(routine.organization_id), 'member': str(member.pk) if member is not None else None,
        'verb': verb, 'assistant': routine.assistant, 'routine': str(routine.pk), 'reason': reason}, composer))


# Management ---------------------------------------------------------------

def _uuid(value):
    try:
        return UUID(value) if type(value) is str else None
    except ValueError:
        return None


def mine(member, assistant):
    return AssistantRoutine.objects.filter(membership=member, organization_id=member.organization_id,
                                           assistant=assistant)


def owned(member, assistant, identifier, lock=False):
    """The member's own routine of this assistant; any other answers not found."""
    key = _uuid(identifier)
    rows = mine(member, assistant)
    found = None if key is None else (rows.select_for_update() if lock else rows).filter(pk=key).first()
    if found is None:
        raise RoutineError(NOT_FOUND, not_found=True)
    return found


def _check_schedule(member, assistant, schedule):
    if assistant == AssistantRoutine.Assistant.ADMIN:
        return
    _side(assistant).routines.check_schedule(member.organization, schedule)


def _cleaned(values):
    if type(values) is not dict:
        raise ValidationError('Invalid request.')
    return checked_name(values.get('name')), checked_prompt(values.get('prompt')), checked_schedule(values.get('schedule'))


def create(member, assistant, values, now=None):
    now = now or timezone.now()
    composer = audit_sink.records()
    name, prompt, schedule = _cleaned(values)
    _check_schedule(member, assistant, schedule)
    with transaction.atomic():
        Membership.objects.select_for_update().filter(pk=member.pk).values_list('pk').first()
        if mine(member, assistant).count() >= ROUTINES_PER_ASSISTANT:
            raise ValidationError(f'You can have at most {ROUTINES_PER_ASSISTANT} routines here. Delete one first.')
        routine = AssistantRoutine(organization_id=member.organization_id, membership=member, assistant=assistant,
                                   name=name, prompt=prompt, next_run_at=next_due(schedule, now), **schedule)
        routine.save()
        _audit(routine, 'created', composer, member)
    return routine


def edit(member, assistant, identifier, revision, values, now=None):
    now = now or timezone.now()
    composer = audit_sink.records()
    name, prompt, schedule = _cleaned(values)
    _check_schedule(member, assistant, schedule)
    with transaction.atomic():
        routine = owned(member, assistant, identifier, lock=True)
        if type(revision) is not int or revision != routine.revision:
            raise ValidationError('This routine changed in another window. Refresh and try again.')
        routine.name, routine.prompt, routine.revision = name, prompt, routine.revision + 1
        for field, value in schedule.items():
            setattr(routine, field, value)
        if not routine.paused:
            routine.next_run_at = next_due(schedule, now)
        _audit(routine, 'edited', composer, member)
        routine.save()
    return routine


def pause(member, assistant, identifier):
    composer = audit_sink.records()
    with transaction.atomic():
        routine = owned(member, assistant, identifier, lock=True)
        if routine.paused:
            return routine
        routine.paused, routine.pause_reason, routine.next_run_at = True, AssistantRoutine.PauseReason.OWNER, None
        routine.run_requested_at = None
        _audit(routine, 'paused', composer, member)
        routine.save()
    return routine


def resume(member, assistant, identifier, now=None):
    """Only the owner resumes a routine, and only while they qualify again."""
    now = now or timezone.now()
    composer = audit_sink.records()
    with transaction.atomic():
        routine = owned(member, assistant, identifier, lock=True)
        if not routine.paused:
            return routine
        current, reason = owner_now(routine)
        if current is None:
            raise ValidationError(PAUSE_TEXT[reason])
        _check_schedule(current, assistant, schedule_of(routine))
        routine.paused, routine.pause_reason = False, ''
        routine.next_run_at = next_due(schedule_of(routine), now)
        _audit(routine, 'resumed', composer, member)
        routine.save()
    return routine


def delete(member, assistant, identifier):
    """Delete the routine. Its conversation stays until its retention ends."""
    composer = audit_sink.records()
    with transaction.atomic():
        routine = owned(member, assistant, identifier, lock=True)
        _audit(routine, 'deleted', composer, member)
        routine.delete()


def run_now(member, assistant, identifier, now=None):
    """Ask the scheduler to run the routine at its next pass."""
    now = now or timezone.now()
    composer = audit_sink.records()
    with transaction.atomic():
        routine = owned(member, assistant, identifier, lock=True)
        if routine.paused:
            raise ValidationError('Resume the routine first.')
        if routine.running_since is not None and routine.running_since > now - RUN_LEASE:
            raise ValidationError('The routine is running now.')
        if assistant != AssistantRoutine.Assistant.ADMIN:
            _side(assistant).routines.check_run_now(routine, now)
        if routine.run_requested_at is None:
            routine.run_requested_at = now
            _audit(routine, 'run-now', composer, member)
            routine.save(update_fields=['run_requested_at', 'updated_at'])
    return routine


# Views of the page --------------------------------------------------------

def _iso(value):
    return value.isoformat() if value is not None else None


def summary(routine, now=None):
    now = now or timezone.now()
    running = routine.running_since is not None and routine.running_since > now - RUN_LEASE
    return {
        'id': str(routine.pk), 'name': routine.name, 'prompt': routine.prompt, 'revision': routine.revision,
        'schedule': {'frequency': routine.frequency, 'days': list(routine.days or []), 'month_day': routine.month_day,
                     'time': routine.local_time.strftime('%H:%M'), 'time_zone': routine.time_zone},
        'schedule_text': schedule_text(routine),
        'next_run_at': _iso(routine.next_run_at), 'last_run_at': _iso(routine.last_run_at),
        'last_status': routine.last_status or None, 'status_text': status_text(routine.last_status),
        'paused': routine.paused, 'pause_text': pause_text(routine.pause_reason) if routine.paused else None,
        'running': running, 'queued': routine.run_requested_at is not None,
    }


def schedule_text(routine):
    return schedule_words(schedule_of(routine))


def schedule_words(schedule):
    """A checked schedule in plain words, for example "Every day at 08:00 (UTC)"."""
    at = f"{schedule['local_time']:%H:%M} ({schedule['time_zone']})"
    if schedule['frequency'] == AssistantRoutine.Frequency.DAILY:
        return f'Every day at {at}'
    if schedule['frequency'] == AssistantRoutine.Frequency.WEEKLY:
        days = [WEEKDAYS[day] for day in schedule['days'] or []]
        listed = days[0] if len(days) == 1 else ', '.join(days[:-1]) + f' and {days[-1]}'
        return f'Every {listed} at {at}'
    return f"Monthly on day {schedule['month_day']} at {at}"


def listing(member, assistant):
    """The page's Routines section: one query for the routines."""
    now = timezone.now()
    rows = mine(member, assistant).order_by('created_at')
    value = {'routines': [summary(row, now) for row in rows], 'starters': starters(member, assistant),
             'cost': cost_estimate(member.organization), 'time_zone': _member_zone(member),
             'limits': {'name': NAME_LIMIT, 'prompt': PROMPT_LIMIT, 'routines': ROUTINES_PER_ASSISTANT}}
    if assistant != AssistantRoutine.Assistant.ADMIN:
        value.update(_side(assistant).routines.listing_fields(member.organization))
    return value


def _member_zone(member):
    zone = getattr(member.user, 'timezone', '') or ''
    return zone if zone in _zones() else 'UTC'


def now_line(member=None, now=None):
    """The owner (2026-10-23): the current time for an assistant's instructions,
    built by the server for each round, in UTC and in the member's account zone.
    Without it a model guessed "now" and a banner started hours late."""
    now = (now or timezone.now()).astimezone(dt_timezone.utc)
    line = f'Today is {now.date().isoformat()} (UTC). Now: {now:%A %Y-%m-%d %H:%M} UTC'
    zone = _member_zone(member) if member is not None else 'UTC'
    if zone != 'UTC':
        line += f' ({now.astimezone(ZoneInfo(zone)):%A %Y-%m-%d %H:%M} {zone}, the local time of the person you help)'
    return line + '.'


def results(member, assistant, identifier):
    """One routine with the runs in its conversation, for its owner only."""
    routine = owned(member, assistant, identifier)
    value = {'routine': summary(routine), 'messages': [], 'runs': []}
    if assistant == AssistantRoutine.Assistant.ADMIN:
        conversation = routine.admin_conversation
        if conversation is not None:
            from .admin_assistant import _shown, view
            value['messages'] = view(conversation)['messages']
    else:
        side = _side(assistant)
        conversation = getattr(routine, side.ROUTINE_FIELD)
        if conversation is not None:
            _shown, value['messages'] = side.assistant._shown, side.assistant.view(conversation, member)['messages']
    if conversation is not None:
        stored = conversation.messages
        for run in routine.runs or []:
            if type(run) is dict and type(run.get('start')) is int and run['start'] <= len(stored):
                value['runs'].append({'at': run.get('at'), 'status': run.get('status'),
                                      'status_text': status_text(run.get('status')),
                                      'index': len(_shown(stored[:run['start']]))})
    return value


# Suggestions --------------------------------------------------------------
# The owner (2026-10-23): an assistant can suggest a routine draft in a conversation. The draft is
# checked with the same rules as the Routines form and saves nothing. The page shows it as a card,
# and the person saves it through the Routines form and `create`, with its checks.
# The model never creates a routine. An application guard.

SUGGEST_TOOL = 'suggest_routine'
DAY_NAMES = tuple(day.lower() for day in WEEKDAYS)
SUGGEST_FIELDS = ('name', 'prompt', 'frequency', 'days', 'month_day', 'time', 'time_zone')


def suggest_declaration():
    """The closed tool declaration of the routine draft, offered in a conversation, never in a routine run."""
    return {'type': 'function', 'function': {
        'name': SUGGEST_TOOL,
        'description': 'Suggest a routine draft when the administrator asks for something on a '
                       'schedule. It saves nothing; the person can save it on the page. prompt is the'
                       ' question each run asks, using only reads. days is for weekly, month_day for '
                       "monthly, time is HH:MM (24-hour); without time_zone the person's own zone "
                       'applies.',
        'parameters': {'type': 'object', 'additionalProperties': False,
                       'required': ['name', 'prompt', 'frequency', 'time'], 'properties': {
                           'name': {'type': 'string', 'description': f'A short name, at most {NAME_LIMIT} characters.'},
                           'prompt': {'type': 'string'},
                           'frequency': {'type': 'string', 'enum': ['daily', 'weekly', 'monthly']},
                           'days': {'type': 'array', 'maxItems': 7, 'items': {'type': 'string', 'enum': list(DAY_NAMES)}},
                           'month_day': {'type': 'integer', 'description': 'From 1 to 31.'},
                           'time': {'type': 'string', 'description': 'HH:MM, for example 08:00.'},
                           'time_zone': {'type': 'string', 'description': 'An IANA time zone, for example America/New_York.'}}}}}


class SuggestionRefused(Exception):
    """A closed refusal of a routine draft: a plain, server-owned message and
    a detail that names one declared field and a reason, never a caller value."""

    def __init__(self, code, message, field=None, reason='operation_rule'):
        super().__init__(message)
        self.code, self.field, self.reason = code, field if field in SUGGEST_FIELDS else None, reason

    def wire(self):
        return {'error': self.code, 'message': str(self), 'detail': {'field': self.field, 'reason': self.reason}}


def _invalid(message, field, reason):
    return SuggestionRefused('invalid_arguments', message, field, reason)


def suggest(member, assistant, arguments):
    """Check a routine draft from the model and return it for the page, or
    raise ``SuggestionRefused``. Nothing is written, because nothing changes;
    saving it goes through ``create``."""
    if not can_use(member, assistant):
        raise SuggestionRefused('not_permitted', 'You cannot save routines for this assistant now.')
    if type(arguments) is not dict:
        raise _invalid('Send the draft as an object.', None, 'wrong_type')
    unknown = set(arguments) - set(SUGGEST_FIELDS)
    if unknown:
        raise _invalid('Use only name, prompt, frequency, days, month_day, time, and time_zone.', None, 'unknown_field')
    for field in ('name', 'prompt', 'frequency', 'time'):
        if field not in arguments:
            raise _invalid(f'The draft needs {field}.', field, 'missing')
    try:
        name = checked_name(arguments['name'])
    except ValidationError as error:
        raise _invalid(error.messages[0], 'name', 'bad_format') from None
    try:
        prompt = checked_prompt(arguments['prompt'])
    except ValidationError as error:
        raise _invalid(error.messages[0], 'prompt', 'bad_format') from None
    frequency = arguments['frequency']
    if frequency not in AssistantRoutine.Frequency.values:
        raise _invalid('Choose daily, weekly, or monthly.', 'frequency', 'not_allowed_value')
    schedule = {'frequency': frequency, 'time': arguments['time'],
                'time_zone': arguments.get('time_zone', _member_zone(member))}
    if 'days' in arguments:
        if frequency != AssistantRoutine.Frequency.WEEKLY:
            raise _invalid('Days are only for a weekly routine.', 'days', 'conflict')
        days = arguments['days']
        if type(days) is not list or any(day not in DAY_NAMES for day in days):
            raise _invalid('Name days as monday to sunday.', 'days', 'not_allowed_value')
        schedule['days'] = [DAY_NAMES.index(day) for day in days]
    elif frequency == AssistantRoutine.Frequency.WEEKLY:
        raise _invalid('Choose at least one day of the week.', 'days', 'missing')
    if 'month_day' in arguments:
        if frequency != AssistantRoutine.Frequency.MONTHLY:
            raise _invalid('A day of the month is only for a monthly routine.', 'month_day', 'conflict')
        schedule['month_day'] = arguments['month_day']
    try:
        checked = checked_schedule(schedule)
    except ValidationError as error:
        field = {'weekly': 'days', 'monthly': 'month_day'}.get(frequency)
        message = error.messages[0]
        field = 'time' if 'HH:MM' in message else 'time_zone' if 'time zone' in message else field
        raise _invalid(message, field, 'bad_format') from None
    try:
        _check_schedule(member, assistant, checked)
    except ValidationError as error:
        # An extension assistant kind may validate or refuse the schedule.
        raise SuggestionRefused('not_permitted', error.messages[0], 'frequency') from None
    if mine(member, assistant).count() >= ROUTINES_PER_ASSISTANT:
        raise SuggestionRefused('not_permitted', f'You have {ROUTINES_PER_ASSISTANT} routines here, the most allowed. '
                                                 'Delete one in Routines first.')
    return {'name': name, 'prompt': prompt, 'schedule': {
        'frequency': checked['frequency'], 'days': checked['days'], 'month_day': checked['month_day'],
        'time': checked['local_time'].strftime('%H:%M'), 'time_zone': checked['time_zone']},
        'schedule_text': schedule_words(checked)}


def suggestion_result(member, assistant, arguments):
    """The tool result the model reads: the checked draft, or the refusal."""
    try:
        draft = suggest(member, assistant, arguments)
    except SuggestionRefused as error:
        return error.wire()
    return {'draft': draft, 'saved': False,
            'note': 'Nothing is saved. The page shows this draft as a card. The person can save it as a routine '
                    'or change it first.'}


def drafts_of(conversation, assistant, shown):
    """The routine drafts of a stored conversation for the page, each placed
    after the shown messages before it, with whether the person already saved
    a routine with that name and prompt. Read from the stored tool results,
    which only the server writes."""
    import json
    drafts, count = [], 0
    for message in conversation.messages:
        if shown(message):
            count += 1
        elif message.get('role') == 'tool' and message.get('name') == SUGGEST_TOOL:
            try:
                value = json.loads(message.get('content') or '')
            except ValueError:
                continue
            draft = value.get('draft') if type(value) is dict else None
            if type(draft) is dict:
                drafts.append({'id': str(message.get('tool_call_id') or ''), 'after': count, **draft})
    if drafts:
        saved = set(AssistantRoutine.objects.filter(
            membership_id=conversation.membership_id, organization_id=conversation.organization_id, assistant=assistant,
            name__in=[draft['name'] for draft in drafts]).values_list('name', 'prompt'))
        for draft in drafts:
            draft['saved'] = (draft.get('name'), draft.get('prompt')) in saved
    return drafts[-20:]


# Starters and cost --------------------------------------------------------

WEEKLY_MONDAY = {'frequency': 'weekly', 'days': [0], 'time': '08:00'}
# The side of a reserved kind that an extension adds gives the starters of its own reads (docs/editions.md).
ADMIN_STARTERS = (
    ('People and invitations', 'New members and pending invitations',
     'List members who joined in the last 7 days, members who are suspended, and every pending invitation with '
     'the date it was sent.', ('members', 'invitations')),
    ('Access review', 'Who can use connectors and plugins',
     'List the enabled connectors and plugins and who can use each one.', ('connectors', 'plugins')),
)


def starters(member, assistant):
    """The starter routines this member's access allows: each is offered
    only when every read it needs is allowed now."""
    if assistant == AssistantRoutine.Assistant.ADMIN:
        from .admin_command_service import MembershipPrincipal, access_summary
        from .admin_commands import Adapter
        reads = set(access_summary(MembershipPrincipal(member, adapter=Adapter.ROUTINE))['reads'])
        texts = _side_texts()
        table = ADMIN_STARTERS + (texts.ADMIN_STARTERS if texts is not None else ())
        schedule = dict(WEEKLY_MONDAY)
    else:
        # The side gives its reads, its starter table and the schedule it chose, or None when it offers none.
        found = _side(assistant).routines.starters(member.organization)
        if found is None:
            return []
        reads, table, schedule = found
    return [{'label': label, 'name': name, 'prompt': prompt, 'schedule': schedule}
            for label, name, prompt, needs in table if set(needs) <= reads]


def cost_estimate(organization):
    """An estimate for one typical run with the company model, in
    micro-dollars, or None when the model has no known price. It is shown as
    an estimate; the real cost depends on the answer."""
    from .model_selection import current_model_selection
    from workspaces.model_prices import MICRO
    from .company_prices import estimated, prices
    record = current_model_selection(organization)
    if record is None or record.transport != 'endpoint' or record.endpoint_id is None:
        return {'estimate_micro_usd': None, 'max_steps': _max_steps()}
    model = record.endpoint.model
    rates = estimated(prices(organization), model)
    if rates is None:
        return {'estimate_micro_usd': None, 'max_steps': _max_steps()}
    each = ESTIMATE_INPUT * rates['input'] + ESTIMATE_OUTPUT * rates['output']
    return {'estimate_micro_usd': -(-ESTIMATE_STEPS * each // MICRO), 'max_steps': _max_steps()}


def _max_steps():
    from .admin_assistant import MAX_ROUNDS_PER_TURN
    return MAX_ROUNDS_PER_TURN


# Scheduler ----------------------------------------------------------------

@dataclass(frozen=True)
class Claim:
    routine: str
    number: int
    scheduled: bool


def _due(now):
    return (Q(paused=False) & (Q(next_run_at__lte=now) | Q(run_requested_at__isnull=False))
            & (Q(running_since__isnull=True) | Q(running_since__lte=now - RUN_LEASE)))


def claim(row, now):
    """Claim one due routine with a conditional update: only the claimer that
    still sees the run count it read takes the run. The next due time is the
    first one after now, so a missed time runs once, not once for each."""
    scheduled = row.next_run_at is not None and row.next_run_at <= now
    fields = {'run_count': row.run_count + 1, 'running_since': now, 'run_requested_at': None}
    if scheduled:
        fields['next_run_at'] = next_due(schedule_of(row), now)
    taken = AssistantRoutine.objects.filter(_due(now), pk=row.pk, run_count=row.run_count).update(**fields)
    return Claim(str(row.pk), row.run_count + 1, scheduled) if taken == 1 else None


def claim_due(now=None, limit=CLAIMS_PER_PASS):
    """Claim up to ``limit`` due routines. Where the database has row locks,
    a second worker skips the rows that this one holds."""
    now = now or timezone.now()
    with transaction.atomic():
        rows = list(AssistantRoutine.objects.select_for_update(skip_locked=True).filter(_due(now)).only(
            'pk', 'run_count', 'next_run_at', 'frequency', 'days', 'month_day', 'local_time', 'time_zone',
            'paused', 'run_requested_at', 'running_since').order_by('next_run_at')[:limit])
        return [taken for taken in (claim(row, now) for row in rows) if taken is not None]


def run_claimed(taken, model, now=None):
    """Run one claimed routine and record its outcome. Returns the outcome,
    or None when the routine was deleted or claimed again."""
    now = now or timezone.now()
    routine = AssistantRoutine.objects.select_related('organization').filter(
        pk=taken.routine, run_count=taken.number).first()
    if routine is None:
        return None
    try:
        return _run(routine, taken, model, now)
    finally:
        AssistantRoutine.objects.filter(pk=routine.pk, run_count=taken.number).update(running_since=None)


def pause_run(routine, taken, reason):
    composer = audit_sink.records()
    with transaction.atomic():
        locked = AssistantRoutine.objects.select_for_update().filter(pk=routine.pk, run_count=taken.number).first()
        if locked is None:
            return None
        locked.paused, locked.pause_reason, locked.next_run_at = True, reason, None
        locked.run_requested_at, locked.last_status = None, 'paused'
        _audit(locked, 'paused', composer, reason=reason)
        locked.save()
    notify(routine, taken.number, 'paused', reason)
    return 'paused'


_pause = pause_run


def record_run(routine, taken, status, now, start=None, extra=None):
    """Record one run; `extra` holds further routine fields that the side of the kind records with it."""
    run = {'n': taken.number, 'at': now.isoformat(), 'status': status}
    if start is not None:
        run['start'] = start
    fields = {'last_run_at': now, 'last_status': status, **(extra or {})}
    with transaction.atomic():
        locked = AssistantRoutine.objects.select_for_update().filter(pk=routine.pk, run_count=taken.number).first()
        if locked is None:
            return
        for field, value in fields.items():
            setattr(locked, field, value)
        locked.runs = [*(locked.runs or []), run][-RUNS_KEPT:]
        locked.save(update_fields=[*fields, 'runs', 'updated_at'])


_record = record_run


def ensure_conversation(routine, member):
    """The routine's conversation, created again when retention deleted it."""
    if routine.assistant == AssistantRoutine.Assistant.ADMIN:
        if routine.admin_conversation_id is not None:
            return routine.admin_conversation_id
        from .admin_assistant import routine_conversation
        conversation = routine_conversation(member)
        AssistantRoutine.objects.filter(pk=routine.pk).update(admin_conversation=conversation)
        return conversation.pk
    side = _side(routine.assistant)
    if getattr(routine, f'{side.ROUTINE_FIELD}_id') is not None:
        return getattr(routine, f'{side.ROUTINE_FIELD}_id')
    conversation = side.assistant.routine_conversation(member)
    AssistantRoutine.objects.filter(pk=routine.pk).update(**{side.ROUTINE_FIELD: conversation})
    return conversation.pk


_conversation = ensure_conversation


def _trim(routine, conversation_id):
    """Keep the conversation to the runs that ``runs`` still lists."""
    runs = [run for run in routine.runs or [] if type(run) is dict and type(run.get('start')) is int]
    if len(runs) < RUNS_KEPT:
        return
    from .models import AdminConversation
    model = (AdminConversation if routine.assistant == AssistantRoutine.Assistant.ADMIN
             else _side(routine.assistant).CONVERSATION)
    cut = runs[-(RUNS_KEPT - 1)]['start']
    with transaction.atomic():
        conversation = model.objects.select_for_update().filter(pk=conversation_id).first()
        if conversation is None or conversation.pending or cut > len(conversation.messages):
            return
        conversation.messages = conversation.messages[cut:]
        conversation.save(update_fields=['messages', 'updated_at'])
        locked = AssistantRoutine.objects.select_for_update().filter(pk=routine.pk).first()
        locked.runs = [{**run, 'start': run['start'] - cut} for run in locked.runs or []
                       if type(run) is dict and type(run.get('start')) is int and run['start'] >= cut]
        locked.save(update_fields=['runs', 'updated_at'])
        routine.runs = locked.runs


def _run(routine, taken, model, now):
    from .admin_command_service import MembershipPrincipal
    from .admin_commands import Adapter
    member, reason = owner_now(routine)
    if member is None:
        return _pause(routine, taken, reason)
    side = None if routine.assistant == AssistantRoutine.Assistant.ADMIN else _side(routine.assistant)
    if side is not None:
        # The side may stop the run before it reads; it then records the run itself and gives its outcome.
        stopped = side.routines.before_run(routine, taken, member, now)
        if stopped is not None:
            return stopped
    conversation = _conversation(routine, member)
    _trim(routine, conversation)
    # The trusted adapter: the principal comes from the stored membership, current at this run.
    principal = MembershipPrincipal(member, adapter=Adapter.ROUTINE)
    if side is not None:
        routine_turn = side.assistant.routine_turn
    else:
        from .admin_assistant import routine_turn
    outcome, start = routine_turn(principal, conversation, model, routine.prompt)
    _record(routine, taken, outcome, now, start, side.routines.run_fields(outcome, now) if side is not None else None)
    if outcome != 'busy':
        notify(routine, taken.number, outcome)
    return outcome


# Alerts -------------------------------------------------------------------

# The alert kind of the Admin assistant's routines; the side of another kind names its own.
ALERT_KIND = {AssistantRoutine.Assistant.ADMIN: 'admin-routine'}


def alert_kind(assistant):
    """The stored alert kind of a routine of `assistant`."""
    return ALERT_KIND.get(assistant) or _side(assistant).ALERT_KIND


def alert_text(routine, outcome, reason=None):
    name = routine.name
    if outcome == 'ready':
        return f'{name} is ready.', 'info'
    if outcome == 'paused':
        return f'{name} is paused. {pause_text(reason)} Resume it in Routines when that changes.', 'warning'
    if outcome == 'round_limit':
        return f'{name} stopped because it needed too many steps. Open it to see what it found.', 'warning'
    texts = _side_texts()
    if texts is not None and outcome in texts.ALERT_TEXT:
        return texts.ALERT_TEXT[outcome].format(name=name), 'warning'
    if outcome == 'spend_cap':
        return f'{name} stopped because it reached a cost limit. Open it to see what happened.', 'warning'
    return f'{name} did not finish. Open it to see what happened.', 'warning'


def _post(request):
    from django.conf import settings
    from workspaces.service_rpc import rpc
    return rpc(settings.ALERT_NOTIFIER_SOCKET, request, expected_uid=settings.ALERT_NOTIFIER_UID)


def notify(routine, number, outcome, reason=None):
    """Post the owner's alert to the alert notifier, once for each run. An
    unavailable notifier loses the alert, never the result in the conversation."""
    from django.conf import settings
    if not settings.ALERT_NOTIFIER_SOCKET:
        return False
    text, severity = alert_text(routine, outcome, reason)
    try:
        _post({'action': 'alerts.post', 'owner': {'tenant': str(routine.organization_id),
                                                  'subject': str(routine.membership_id)},
               'kind': alert_kind(routine.assistant), 'routine': str(routine.pk), 'run': number,
               'text': text, 'severity': severity})
    except Exception as error:  # noqa: BLE001 - an alert is best effort
        log.warning('Routine alert not delivered: %s', type(error).__name__)
        return False
    return True


def run_pass(model, now=None):
    """One scheduler pass: claim the due routines and run each in turn."""
    from django.conf import settings
    if not settings.ADMIN_ASSISTANT_ENABLED:
        return []
    outcomes = []
    for taken in claim_due(now):
        try:
            outcomes.append(run_claimed(taken, model))
        except Exception:  # noqa: BLE001 - one routine never stops the others
            log.exception('Routine run failed')
            outcomes.append('failed')
    return outcomes
