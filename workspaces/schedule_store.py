"""Scheduled turns: the guest proposes, the host wakes.

A schedule is a promise the host keeps on the owner's behalf: at its due time
the host submits the stored prompt as an ordinary turn of the conversation it
was proposed in, under the login session that proposed it. The guest never
decides *when*; it only asks, through a reviewed host tool, and the host
validates every bound here before recording anything.

The store is private to the content service. Rows carry the proposing session
as provenance; a wake runs under the schedule's own standing authority
(ADR 0053), a session the control plane publishes for the schedule and ends
when the owner cancels it, when it fires for the last time, or when the owner
loses the standing to have it run. Signing out ends nothing.
"""
import math
import json
import re
import time
import threading
import unicodedata
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from . import routine_checks
from .agent_goals import REPORTED, RESULTS, RESUMABLE, after_run, goal_limits
from .errors import ProviderDenied
from .identifiers import canonical_uuid, workspace_owner
from .timezones import zone, zone_name
from .synchronized import LeafLock, synchronized
from .schedule_records import ScheduleOperation
from .content_store_operation import stored_operation


def schedule_stops():
    """docs/editions.md: the further stops of a scheduled run that an extension gives (a named part of the providers
    registry), or None. The open edition has none, so it refuses a stop failure and its fields as it refuses any other
    unknown failure. One registry lookup, with no database query. An application guard, not a security boundary."""
    from .extensions import provided
    return provided('scheduled_stops')


def stored(*, readonly=False):
    return stored_operation(readonly=readonly, label='Schedule')

class ScheduleRefused(ProviderDenied):
    """A proposal the bounds refuse (too soon, too often, too far, too many):
    the model's spec is wrong, not its authority, so the tool answers with
    the reason and the turn goes on. ``field`` names the part of the spec at
    fault, for the owner's edit form; None when it is the whole.
    ``member`` says the same to a person, without the tool's field names."""

    def __init__(self, message, field=None, member=None):
        super().__init__(message)
        self.field = field
        self.member = member


EARLIEST_SECONDS = 60          # No wake sooner than this after the proposal.
HORIZON_SECONDS = 30 * 86400   # No wake further out than this.
UNTIL_HORIZON_SECONDS = 365 * 86400  # An explicit recurring end; omission remains indefinite.
INTERVAL_MIN_SECONDS = 300     # A repeating schedule fires at most this often.
PROMPT_LIMIT = 2000            # Bytes of UTF-8 in the stored prompt.
PER_CONVERSATION = 8           # Pending schedules per conversation.
PER_OWNER = 32                 # Pending schedules per owner.
LATE_SECONDS = 3600            # A wake missed by more than this expires instead of running.
BACK_OFF_SECONDS = 3600        # The longest wait of a routine whose computer does not start.
FIRED_GRACE_SECONDS = 1800     # A fired schedule's authority stands this long, for the turn it woke.
# A model's list still names a schedule that ended this recently, so it can say
# a routine was canceled rather than never set up (2026-10-11).
RECALL_SECONDS = 7 * 86400
# ADR 0316: an ended background job keeps its record, task and hidden turn this long; one pass removes at most
# JOB_REMOVE_LIMIT of them.
JOB_KEEP_SECONDS = 7 * 86400
JOB_REMOVE_LIMIT = 32
RECALL_BYTES = 2048            # Bytes of ended entries one list adds.
RECALL_PROMPT = 160            # Characters of an ended entry's prompt.
# A routine's optional short name, a label the owner or the model's
# proposal gives. It is untrusted text, never an identifier or authorization.
NAME_LIMIT = 60
# Bidirectional overrides and isolates, and the line and paragraph separators.
_NAME_REFUSED = frozenset('\u2028\u2029\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069')


def _uuid(value, what):
    return canonical_uuid(value, ProviderDenied, f'Invalid schedule {what}.')


def parse_due(value, now, zone_id=None, horizon=HORIZON_SECONDS):
    """An RFC 3339 time or a number of seconds from now, as a wall-clock float.
    A time with no offset is read in the owner's zone when one is known (ADR
    0071), else in UTC as before."""
    if isinstance(value, bool):
        raise ScheduleRefused('Invalid schedule due time.')
    if isinstance(value, (int, float)):
        if not (0 <= value <= horizon):
            raise ScheduleRefused('Schedule due time is out of bounds.')
        return now + float(value)
    if isinstance(value, str) and 10 <= len(value) <= 40:
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            raise ScheduleRefused('Invalid schedule due time.') from None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=zone(zone_id) or timezone.utc)
        return parsed.timestamp()
    raise ScheduleRefused('Invalid schedule due time.')


def rfc3339(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def readable_utc(value):
    """A time as a model repeats it to a person, to the minute: '2026-10-11
    17:10 UTC'. Takes epoch seconds or an RFC 3339 string (2026-10-11)."""
    moment = (datetime.fromisoformat(value) if type(value) is str
              else datetime.fromtimestamp(value, timezone.utc)).astimezone(timezone.utc)
    return moment.strftime('%Y-%m-%d %H:%M UTC')


def next_due(due, every, now, zone_id=None):
    """The first due time after ``now`` on a repeating schedule.

    An interval of whole days repeats at the same wall-clock time in the
    owner's zone, so a daily or weekly reminder keeps its hour across a
    daylight-saving change; any other interval is a fixed number of seconds.
    Missed periods are skipped, never replayed in a burst."""
    calendar = zone(zone_id) if every % 86400 == 0 else None
    if calendar is None:
        following = due + every
        while following <= now:
            following += every
        return following
    days = int(every // 86400)
    local = datetime.fromtimestamp(due, calendar)
    following = local
    while following.timestamp() <= now:
        following = (following + timedelta(days=days)).replace(fold=0)
    return following.timestamp()


def calendar_rule(value):
    """Validate the closed local-window recurrence the host stores."""
    if isinstance(value, dict) and set(value) == {'weekdays', 'start_local', 'end_local'}:
        # ADR 0230 slice 8: a cronjob_manage rule when the session names no zone.
        raise ScheduleRefused("The user's time zone is not known; give timezone as an IANA name, for example "
                              'America/New_York.', 'calendar', 'Choose a time zone from the list.')
    if not isinstance(value, dict) or set(value) != {'weekdays', 'start_local', 'end_local', 'timezone'}:
        raise ScheduleRefused('Invalid calendar schedule.', 'calendar', 'Check the days and times.')
    days = value['weekdays']
    if (not isinstance(days, list) or not 1 <= len(days) <= 7
            or any(type(day) is not int or not 0 <= day <= 6 for day in days)
            or len(set(days)) != len(days)):
        raise ScheduleRefused('Invalid calendar weekdays.', 'calendar', 'Choose at least one day.')
    if not isinstance(value['timezone'], str) or zone_name(value['timezone']) != value['timezone']:
        raise ScheduleRefused('Invalid calendar timezone; use a valid IANA name.', 'calendar',
                              'Choose a time zone from the list.')
    for key in ('start_local', 'end_local'):
        clock = value[key]
        if (not isinstance(clock, str) or not re.fullmatch(r'[0-2][0-9]:[0-5][0-9]', clock)
                or int(clock[:2]) > 23):
            raise ScheduleRefused('Invalid calendar local time; use HH:MM.', 'calendar',
                                  'Enter each time as hours and minutes.')
    start = int(value['start_local'][:2]) * 60 + int(value['start_local'][3:])
    end = int(value['end_local'][:2]) * 60 + int(value['end_local'][3:])
    # GUI sweep, 2026-10-11: equal start and end is one time a day ("every
    # weekday at 9:00"), the form models send for it.
    if start > end:
        raise ScheduleRefused('Calendar end must not be before start on the same day.', 'calendar',
                              'The time window must end after it starts.')
    return {'weekdays': sorted(days), 'start_local': value['start_local'],
            'end_local': value['end_local'], 'timezone': value['timezone']}


def next_calendar_due(after, rule, every):
    """First eligible local slot strictly after ``after``; no missed-slot burst."""
    calendar = zone(rule['timezone'])
    first = datetime.fromtimestamp(after, calendar).date()
    start = int(rule['start_local'][:2]) * 60 + int(rule['start_local'][3:])
    end = int(rule['end_local'][:2]) * 60 + int(rule['end_local'][3:])
    # A civil date can be skipped entirely when a jurisdiction changes its UTC
    # offset. Eight dates would miss a weekly rule on that date; 31 reaches
    # the next occurrence. The proposal checks the first-wake horizon.
    for offset in range(31):
        day = first + timedelta(days=offset)
        if day.weekday() not in rule['weekdays']:
            continue
        for minute in range(start, end + 1, int(every // 60)):
            local = datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=calendar)
            stamp = local.timestamp()
            # A spring-forward gap has no such wall-clock time. Fold zero
            # chooses the first occurrence of an autumn ambiguous time.
            if datetime.fromtimestamp(stamp, calendar).replace(tzinfo=None) != local.replace(tzinfo=None):
                continue
            if stamp > after:
                return stamp
    raise ScheduleRefused('No calendar slot is available within 30 local days.', 'calendar',
                          'No run fits these days and times in the next 30 days.')


# Monday=0 through Sunday=6, the numbering of calendar_rule.
DAY_NAMES = ('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')


def calendar_words(rule, due, run='first run'):
    """A calendar rule and its first run in the rule's zone, in
    words, for the proposal result. In a live run Qwen sent weekdays [1..5] for every
    weekday and then told the user Monday to Friday; the days by name let the
    model see and correct the rule it set."""
    clock = (rule['start_local'] if rule['start_local'] == rule['end_local']
             else f"{rule['start_local']} to {rule['end_local']}")
    first = datetime.fromtimestamp(due, zone(rule['timezone']))
    return (f"{', '.join(DAY_NAMES[day] for day in rule['weekdays'])} at {clock} {rule['timezone']}; "
            f"{run} {first:%a %Y-%m-%d %H:%M}")


def checked_name(value):
    """A routine name, trimmed, or None for no name. At most
    ``NAME_LIMIT`` characters of plain text; a control character, a
    bidirectional control, or a line separator is refused."""
    if value is None:
        return None
    if type(value) is not str:
        raise ScheduleRefused('Give name as a short text, or omit it.', 'name', 'Enter a name as plain text.')
    name = value.strip()
    if any(unicodedata.category(character) == 'Cc' or character in _NAME_REFUSED for character in name):
        raise ScheduleRefused('The routine name must be one line of plain text without control characters.', 'name',
                              'Use one line of plain text for the name.')
    if len(name) > NAME_LIMIT:
        raise ScheduleRefused(f'The routine name is longer than {NAME_LIMIT} characters; give a shorter name.', 'name',
                              f'Use a name of no more than {NAME_LIMIT} characters.')
    return name or None


# The longest label a host message gives a routine (ADR 0131 alerts). A name is at
# most 60 characters, so only a task is cut at this default.
LABEL_LIMIT = 80


def routine_label(name, prompt, limit=LABEL_LIMIT):
    """How a host message names a routine: its name, else its task, cut short
    with an ellipsis when longer than ``limit``."""
    label = name or ' '.join(prompt.split())
    return label if len(label) <= limit else label[:limit - 1].rstrip() + '…'


def checked_spec(spec, now, zone_id=None):
    """Every bound of a schedule proposal, the host's: the prompt,
    the first due time, the interval, the end, the calendar rule and its zone,
    and the preload hints. Room routines (ADR 0133) use the same bounds."""
    if not isinstance(spec, dict):
        raise ProviderDenied('Invalid schedule proposal.')
    keys = set(spec)
    allowed = ({'prompt', 'calendar', 'every', 'until', 'preload_tools', 'name', 'check'} if 'calendar' in spec else
               {'due', 'prompt', 'every', 'until', 'preload_tools', 'name', 'check'})
    if not keys <= allowed:
        raise ProviderDenied('Invalid schedule proposal.')
    # A missing field is the model's to correct, not a failed turn (GUI sweep,
    # 2026-10-11): a refused result names what to give.
    if 'prompt' not in keys or not ({'due', 'calendar', 'every'} & keys):
        raise ScheduleRefused('Give due for one time, calendar for weekday times, or every_seconds for a '
                              'plain repeat.')
    from .tool_preload import checked_names
    hints = spec.get('preload_tools', [])
    if type(hints) is str and hints.lstrip().startswith('['):
        # In a live run (2026-11-13) Haiku 5.5 sent the list as JSON text in four tries, and the refusal did not
        # say so. A list written as JSON text is read as that list; any other text is still refused.
        try:
            hints = json.loads(hints)
        except ValueError:
            pass
    try:
        preload_tools = checked_names(hints)
    except ProviderDenied:
        raise ScheduleRefused('preload_tools is a list of at most sixteen exact tool names, such as '
                              '["terminal", "web_search"], not text.') from None
    name = checked_name(spec.get('name'))
    prompt = spec['prompt']
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode('utf-8')) > PROMPT_LIMIT:
        raise ScheduleRefused('Schedule prompt is empty or too long.', 'prompt',
                              'Enter a task of no more than about 2,000 characters.')
    rule = calendar_rule(spec['calendar']) if 'calendar' in spec else None
    if rule is not None:
        zone_id = rule['timezone']
    every = spec.get('every')
    if every is not None:
        if isinstance(every, bool) or not isinstance(every, (int, float)) or not INTERVAL_MIN_SECONDS <= every <= HORIZON_SECONDS:
            raise ScheduleRefused(f'Schedule interval is out of bounds: give every_seconds as a number of seconds '
                                  f'from {INTERVAL_MIN_SECONDS} through {int(HORIZON_SECONDS)}, for example 300 for '
                                  'every five minutes.', 'every', 'Choose an interval from 5 minutes through 30 days.')
        if rule is not None and (type(every) is not int or every > 86400 or every % 60):
            raise ScheduleRefused('Calendar interval must be whole minutes from five minutes through one day.', 'every',
                                  'Choose a window interval from 5 minutes through 1 day.')
        every = float(every)
    if rule is not None and every is None:
        if rule['start_local'] != rule['end_local']:
            raise ScheduleRefused('A calendar window from start_local to end_local needs every_seconds, the '
                                  'interval between its slots in whole minutes; for one time a day, give '
                                  'start_local and end_local the same time.', 'every',
                                  'Choose how often it runs in the time window.')
        every = 86400.0  # one slot a day
    # A calendar rule with the same start and end is daily, so the check runs
    # after that rule sets its interval.
    # A prompt that calls itself recurring ("Hourly commit review (recurring,
    # request #2)") proposed with no interval fired once and vanished
    # (2026-09-21); the refusal names the missing field for the model.
    # A word inside a path or a hyphenated name ("daily-finance-calendar-email")
    # names a skill, not a recurrence; a one-time test run of that skill was
    # refused and the model gave up (iteration 517, 2026-10-03).
    recurring = re.search(r'(?<![\w/.-])(?:recurring|hourly|daily|weekly|every (?:\d+ )?(?:minutes?|hours?|days?|weeks?))(?![\w/.-])',
                          prompt, re.I)
    if every is None and recurring:
        raise ScheduleRefused(f'The prompt says "{recurring.group(0).lower()}", a recurring schedule, but no interval '
                              'was given; set every (seconds) for a recurring schedule, or reword the prompt '
                              'without that word for a one-time run.', 'every',
                              f'The task says "{recurring.group(0).lower()}". Choose a repeating schedule, or '
                              'change the task.')
    # ADR 0133, 2026-10-11: an interval alone is a plain repeat whose first run
    # is one interval from now, for every caller.
    timing = 'calendar' if rule is not None else 'due' if 'due' in spec else 'every'
    try:
        due = (next_calendar_due(now + EARLIEST_SECONDS - 0.000001, rule, every)
               if rule is not None else parse_due(spec['due'] if 'due' in spec else every, now, zone_id))
    except ScheduleRefused as exc:
        exc.field = exc.field or timing
        raise
    if due < now + EARLIEST_SECONDS:
        raise ScheduleRefused('Schedule due time is too soon.', timing,
                              'Choose a first run at least one minute from now.')
    if due > now + HORIZON_SECONDS:
        raise ScheduleRefused('Schedule due time is beyond the horizon.', timing, 'Choose a first run within 30 days.')
    until = spec.get('until')
    if until is not None:
        horizon = UNTIL_HORIZON_SECONDS if every is not None else HORIZON_SECONDS
        try:
            until = parse_due(until, now, zone_id, horizon=horizon)
        except ScheduleRefused as exc:
            exc.field = 'until'
            raise
        if until < due or until > now + horizon:
            raise ScheduleRefused('Schedule end is out of bounds.', 'until',
                                  'Choose an end after the first run and within one year.')
    return {'prompt': prompt.strip(), 'due': due, 'every': every, 'until': until, 'rule': rule,
            'zone_id': zone_id, 'preload_tools': preload_tools, 'name': name,
            'run_check': routine_checks.new_state(routine_checks.checked_check(spec.get('check'), every, rule))}


AGENT_MESSAGE_SECONDS = 86400  # ADR 0260 section 4: a pending message expires after 24 hours.


class ScheduleStore:
    """Schedules in the content database, opened only through `from_records`."""

    @classmethod
    def from_records(cls, records):
        """Select current component records."""
        store = cls.__new__(cls)
        store.publication_lock = threading.RLock()
        store.lock, store.records = LeafLock('schedules'), records
        store._records_active = store._records_readonly = False
        return store

    @synchronized
    def close(self):
        self.records.close()

    @staticmethod
    def _owner(owner):
        return workspace_owner(owner, ProviderDenied, 'Invalid schedule owner.')

    @stored()
    def propose(self, owner, conversation, *, session_digest, permission_revision, run, spec, now=None, bot=None,
                timezone=None):
        """Record one schedule after checking every bound; returns its public view."""
        now = time.time() if now is None else now
        zone_id = zone_name(timezone)
        owner = self._owner(owner)
        _uuid(conversation, 'conversation')
        _uuid(run, 'proposer')
        checked = checked_spec(spec, now, zone_id)
        prompt, due, every, until, rule, zone_id, preload_tools = (
            checked['prompt'], checked['due'], checked['every'], checked['until'], checked['rule'],
            checked['zone_id'], checked['preload_tools'])
        with self.records.transaction():
            counts = self.records.execute(ScheduleOperation.PROPOSE_SELECT,
                (conversation, owner['tenant'], owner['subject'])).fetchone()
            if (counts[0] or 0) >= PER_CONVERSATION:
                raise ScheduleRefused('Too many pending schedules for this conversation.')
            if counts[1] >= PER_OWNER:
                raise ScheduleRefused('Too many pending schedules.')
            identifier = str(uuid4())
            self.records.execute(ScheduleOperation.PROPOSE_INSERT,
                (identifier, owner['tenant'], owner['subject'], owner['workspace'], conversation,
                 session_digest, permission_revision, run, prompt.strip(), due, every, until, now,
                 _uuid(bot, 'bot') if bot is not None else None, zone_id,
                 json.dumps(rule, sort_keys=True) if rule is not None else None,
                 json.dumps(preload_tools, separators=(',', ':')), checked['name'], checked['run_check']))
        result = self.view(self.records.execute(ScheduleOperation.PROPOSE_SELECT_2, (identifier,)).fetchone())
        if rule is not None:
            result['when'] = calendar_words(rule, due)
        return result

    @staticmethod
    def view(row):
        result = {'id': row['id'], 'conversation': row['conversation'], 'due': rfc3339(row['due']),
                'timezone': row['timezone'],
                'prompt': row['prompt'], 'every_seconds': row['every'],
                'until': rfc3339(row['until']) if row['until'] is not None else None,
                'state': row['state'], 'fired_count': row['fired_count'],
                'revision': row['revision']}
        if row['name'] is not None:
            result['name'] = row['name']
        if row['calendar'] is not None:
            result['calendar'] = json.loads(row['calendar'])
        if hints := json.loads(row['preload_tools']):
            result['preload_tools'] = hints
        if row['stopped_reason'] is not None:
            result['stopped'] = {'reason': row['stopped_reason'], 'at': rfc3339(row['stopped_at'])}
        if row['paused_at'] is not None:
            result['paused'] = rfc3339(row['paused_at'])
        result.update(routine_checks.check_view(row['run_check']))
        return result

    @stored(readonly=True)
    def list(self, owner, conversation):
        owner = self._owner(owner)
        _uuid(conversation, 'conversation')
        rows = self.records.execute(ScheduleOperation.LIST_SELECT, (owner['tenant'], owner['subject'], conversation)).fetchall()
        return [self.view(row) for row in rows]

    @stored(readonly=True)
    def latest_messages(self, owner, conversation):
        """Map each pending schedule id in this conversation to its latest fired message id."""
        owner = self._owner(owner)
        _uuid(conversation, 'conversation')
        rows = self.records.execute(ScheduleOperation.LIST_SELECT, (owner['tenant'], owner['subject'], conversation)).fetchall()
        return {row['id']: row['fired_message'] for row in rows if row['fired_message'] is not None}

    @stored(readonly=True)
    def recall(self, owner, conversation, now=None):
        """The model's list: the pending schedules, then those that ended in
        the last `RECALL_SECONDS`, newest first, each with how it ended."""
        owner = self._owner(owner)
        _uuid(conversation, 'conversation')
        now = time.time() if now is None else now
        rows = self.records.execute(ScheduleOperation.LIST_SELECT, (owner['tenant'], owner['subject'], conversation)).fetchall()
        result = [self.view(row) for row in rows]
        ended = self.records.execute(ScheduleOperation.RECALL_SELECT,
            (owner['tenant'], owner['subject'], conversation, now - RECALL_SECONDS)).fetchall()
        size = 0
        for row in ended:
            item = {'id': row['id'], 'prompt': row['prompt'][:RECALL_PROMPT], 'every_seconds': row['every'],
                    'state': row['state'], 'reason': row['reason'], 'ended': readable_utc(row['ended_at']),
                    'fired_count': row['fired_count']}
            if row['name'] is not None:
                item['name'] = row['name']
            size += len(json.dumps(item, ensure_ascii=False).encode('utf-8'))
            if size > RECALL_BYTES:
                break
            result.append(item)
        return result

    @stored(readonly=True)
    def pending(self):
        """Host-only rows used to repair reset transfers after an interrupted write."""
        return self.records.execute(ScheduleOperation.PENDING_SELECT).fetchall()

    @stored(readonly=True)
    def repairs(self):
        """Pending rows not in their bot's active conversation, the only rows a reset
        repair can move; the historical journal file holds no active rows."""
        operation = ScheduleOperation.PENDING_SELECT if hasattr(self, 'db') else ScheduleOperation.REPAIR_SELECT
        return self.records.execute(operation).fetchall()

    @stored(readonly=True)
    def pending_one(self, identifier):
        """Return one host wake candidate; this identifier is not authorization."""
        return self.records.execute(ScheduleOperation.PENDING_ONE, (_uuid(identifier, 'schedule'),)).fetchone()

    @stored(readonly=True)
    def next_due(self, tenant, start, end):
        """ADR 0178: the next due time of each owner's bot within [start, end], for the
        company activity view. Metadata only: never the prompt."""
        rows = self.records.execute(ScheduleOperation.NEXT_DUE_SELECT, (_uuid(tenant, 'tenant'), float(start), float(end))).fetchall()
        return {(row['subject'], row['bot']): row['due'] for row in rows}

    @stored()
    def rebind(self, owner, identifier, old_conversation, new_conversation):
        """Move a pending routine to its bot's current context without changing its clock.

        The old standing digest is discarded. Publication must enrol the moved
        conversation before the next wake can run.
        """
        owner = self._owner(owner)
        _uuid(identifier, 'identifier')
        _uuid(old_conversation, 'conversation')
        _uuid(new_conversation, 'conversation')
        if old_conversation == new_conversation:
            return False
        with self.records.transaction():
            changed = self.records.execute(ScheduleOperation.REBIND_UPDATE,
                (new_conversation, identifier, owner['tenant'], owner['subject'], owner['workspace'],
                 old_conversation)).rowcount
        return bool(changed)

    @stored()
    def cancel(self, owner, conversation, identifier, *, reason='canceled', running_message=None):
        """Cancel a pending schedule. ``running_message`` names the turn making
        the call: a woken turn that cancels the schedule which woke it ends its
        own authority mid-run (the hourly review on 2026-09-21 listed, canceled
        and re-proposed itself in its second round and died unconfirmed in the
        third), so that is refused as a result the model can act on."""
        owner = self._owner(owner)
        _uuid(conversation, 'conversation')
        _uuid(identifier, 'identifier')
        with self.records.transaction():
            if running_message is not None:
                row = self.records.execute(ScheduleOperation.CANCEL_SELECT, (identifier, owner['tenant'], owner['subject'], conversation)).fetchone()
                if row is not None and row['fired_message'] == running_message:
                    raise ScheduleRefused('This schedule woke the current turn and cannot cancel itself while it runs; '
                                          'it fires again at its next due time. Propose a new schedule instead, or '
                                          'tell the user to cancel it from the page.')
            changed = self.records.execute(ScheduleOperation.CANCEL_UPDATE,
                (reason, time.time(), identifier, owner['tenant'], owner['subject'], conversation)).rowcount
        if not changed:
            raise ProviderDenied('Schedule not found.')
        return True

    @stored(readonly=True)
    def agent_messages_standing(self, now=None):
        """ADR 0260: each unfinished agent message, in the shape of a standing schedule. Its
        delivery id names its own authority, so a message outlives the login or the routine
        that sent it, until it ends or expires."""
        return [{'id': row['id'], 'owner': {'tenant': row['tenant'], 'subject': row['subject'],
                                            'workspace': row['workspace']},
                 'conversation': row['conversation'], 'proposer_session_digest': row['session_digest'],
                 'proposer_run': row['run'], 'permission_revision': row['permission_revision'],
                 'ends': row['created'] + AGENT_MESSAGE_SECONDS, 'authority_digest': row['authority_digest']}
                for row in self.records.execute(ScheduleOperation.AGENT_MESSAGE_STANDING_SELECT).fetchall()]

    @stored(readonly=True)
    def agent_message_rows(self):
        return [dict(row) for row in self.records.execute(ScheduleOperation.AGENT_MESSAGE_STANDING_SELECT).fetchall()]

    @stored(readonly=True)
    def agent_message(self, delivery):
        row = self.records.execute(ScheduleOperation.AGENT_MESSAGE_ROW_SELECT, (delivery,)).fetchone()
        return None if row is None else dict(row)

    @stored(readonly=True)
    def agent_message_for_turn(self, message):
        row = self.records.execute(ScheduleOperation.AGENT_MESSAGE_TURN_SELECT, (message, message)).fetchone()
        return None if row is None else dict(row)

    @stored()
    def agent_message_bind(self, delivery, digest):
        with self.records.transaction():
            self.records.execute(ScheduleOperation.AGENT_MESSAGE_BIND_UPDATE, (digest, delivery))

    @stored()
    def agent_messages_cancel(self, message):
        """ADR 0260 section 5: Stop on the starting turn cancels each message that has not started."""
        with self.records.transaction():
            self.records.execute(ScheduleOperation.AGENT_MESSAGE_CANCEL_UPDATE, (message,))

    @stored()
    def agent_message_state(self, delivery, before, after):
        with self.records.transaction():
            return self.records.execute(ScheduleOperation.AGENT_MESSAGE_STATE_UPDATE,
                                        (after, delivery, before)).rowcount == 1

    @stored()
    def agent_message_woken(self, delivery, conversation, turn):
        with self.records.transaction():
            self.records.execute(ScheduleOperation.AGENT_MESSAGE_WOKEN_UPDATE, (conversation, turn, delivery))

    @stored()
    def agent_message_reply_woken(self, delivery, turn):
        with self.records.transaction():
            self.records.execute(ScheduleOperation.AGENT_MESSAGE_REPLY_WOKEN_UPDATE, (turn, delivery))

    # ADR 0316 section 3: the content service's copy of each background job. Its delivery-free authority is its own
    # row, bound by the publisher as an agent message's is, until the job ends or its run time is past.
    JOB_STANDING_GRACE = 3600

    @stored(readonly=True)
    def agent_jobs_standing(self, now=None):
        # ADR 0316 section 4: an ended job whose report waits keeps its authority, within the same standing time.
        rows = (self.records.execute(ScheduleOperation.AGENT_JOB_STANDING_SELECT).fetchall()
                + self.records.execute(ScheduleOperation.AGENT_JOB_REPORT_STANDING_SELECT).fetchall())
        return [{'id': row['id'], 'owner': {'tenant': row['tenant'], 'subject': row['subject'],
                                            'workspace': row['workspace']},
                 'conversation': row['conversation'], 'proposer_session_digest': row['session_digest'],
                 'proposer_run': row['run'], 'permission_revision': row['permission_revision'],
                 'ends': row['created'] + json.loads(row['limits'])['run_seconds'] + self.JOB_STANDING_GRACE,
                 'authority_digest': row['authority_digest']} for row in rows]

    @stored(readonly=True)
    def agent_job_rows(self):
        return [dict(row) for row in self.records.execute(ScheduleOperation.AGENT_JOB_STANDING_SELECT).fetchall()]

    @stored(readonly=True)
    def agent_job_report_rows(self):
        """ADR 0316 section 4: the ended jobs whose report waits, oldest end first."""
        return [dict(row) for row in self.records.execute(
            ScheduleOperation.AGENT_JOB_REPORT_STANDING_SELECT).fetchall()]

    @stored(readonly=True)
    def agent_job_reports(self, owner, conversation):
        """The waiting reports of the owner's jobs that one conversation started, oldest end first."""
        owner = self._owner(owner)
        return [dict(row) for row in self.records.execute(ScheduleOperation.AGENT_JOB_REPORTS_SELECT, (
            owner['tenant'], owner['subject'], _uuid(conversation, 'conversation'))).fetchall()]

    @stored()
    def agent_job_report_turn(self, jobs, message):
        """Record the turn that carries waiting reports, in one transaction; a report keeps its first turn."""
        values = [(_uuid(message, 'message'), _uuid(job, 'job')) for job in jobs]
        with self.records.transaction():
            for value in values:
                self.records.execute(ScheduleOperation.AGENT_JOB_REPORT_TURN_UPDATE, value)

    @stored()
    def agent_job_report_end(self, job, report):
        """End a waiting report as ``delivered`` or ``undeliverable``. Return whether it changed."""
        if report not in ('delivered', 'undeliverable'):
            raise ProviderDenied('Invalid job report.')
        with self.records.transaction():
            return self.records.execute(ScheduleOperation.AGENT_JOB_REPORT_END_UPDATE,
                                        (report, _uuid(job, 'job'))).rowcount == 1

    @stored()
    def agent_jobs_reported(self, message):
        """The turn that carried reports ended: each of its reports is delivered. Return how many."""
        with self.records.transaction():
            return self.records.execute(ScheduleOperation.AGENT_JOB_REPORTED_UPDATE,
                                        (_uuid(message, 'message'),)).rowcount

    @stored(readonly=True)
    def agent_job(self, job):
        row = self.records.execute(ScheduleOperation.AGENT_JOB_ROW_SELECT, (job,)).fetchone()
        return None if row is None else dict(row)

    @stored(readonly=True)
    def agent_jobs_of(self, owner, agent, *, limit):
        """At most ``limit`` jobs that one agent started for this owner: the unended ones first, then the newest."""
        owner = self._owner(owner)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ProviderDenied('Invalid job list limit.')
        return [dict(row) for row in self.records.execute(ScheduleOperation.AGENT_JOBS_OF_SELECT, (
            owner['tenant'], owner['subject'], _uuid(agent, 'bot'), limit)).fetchall()]

    @stored(readonly=True)
    def agent_job_for_turn(self, message):
        row = self.records.execute(ScheduleOperation.AGENT_JOB_TURN_SELECT, (message,)).fetchone()
        return None if row is None else dict(row)

    @stored()
    def agent_job_conversation(self, owner, conversation):
        """Whether ``conversation`` is the own conversation of a background job of this owner."""
        row = self.records.execute(ScheduleOperation.AGENT_JOB_CONVERSATION_SELECT, (conversation,)).fetchone()
        return row is not None and (row['tenant'], row['subject']) == (owner['tenant'], owner['subject'])

    @stored()
    def agent_job_bind(self, job, digest):
        with self.records.transaction():
            self.records.execute(ScheduleOperation.AGENT_JOB_BIND_UPDATE, (digest, job))

    @stored()
    def agent_job_woken(self, job, conversation, message):
        with self.records.transaction():
            self.records.execute(ScheduleOperation.AGENT_JOB_WOKEN_UPDATE, (conversation, message, job))

    @stored(readonly=True)
    def agent_jobs_ended(self, cutoff, *, limit=JOB_REMOVE_LIMIT):
        """ADR 0316 retention: at most ``limit`` ended jobs, oldest end first, that ended before ``cutoff`` or whose
        agent is deleted. So a pass retries a deleted agent's job whose removal at once did not complete."""
        if type(cutoff) not in (int, float) or not 0 < cutoff < 2**40 or type(limit) is not int or not 1 <= limit <= 256:
            raise ProviderDenied('Invalid job retention.')
        return [dict(row) for row in self.records.execute(ScheduleOperation.AGENT_JOB_ENDED_SELECT,
                                                          (float(cutoff), limit)).fetchall()]

    @stored(readonly=True)
    def agent_jobs_ended_of(self, owner, agent):
        """ADR 0316 retention: the owner's ended jobs of one agent, for the removal at the agent's deletion."""
        owner = self._owner(owner)
        return [dict(row) for row in self.records.execute(ScheduleOperation.AGENT_JOB_AGENT_ENDED_SELECT,
                (owner['tenant'], owner['subject'], _uuid(agent, 'bot'))).fetchall()]

    @stored()
    def remove_agent_job(self, job):
        """Delete one ended job's row, with its encrypted task; an unended job stays. Return whether it went."""
        with self.records.transaction():
            return self.records.execute(ScheduleOperation.AGENT_JOB_ENDED_DELETE, (_uuid(job, 'job'),)).rowcount == 1

    @stored()
    def agent_job_state(self, job, state, *, outcome=None, now=None):
        """Copy the host's state of an unended job; an ended job keeps its end. Return whether it changed."""
        ended = (time.time() if now is None else now) if state in ('finished', 'failed', 'stopped', 'expired') else None
        with self.records.transaction():
            if ended is None:
                return self.records.execute(ScheduleOperation.AGENT_JOB_PROGRESS_UPDATE, (state, job)).rowcount == 1
            return self.records.execute(ScheduleOperation.AGENT_JOB_STATE_UPDATE,
                                        (state, ended, outcome, job)).rowcount == 1

    # ADR 0316 section 8: the goals. A goal that is not active has no standing authority.
    @stored(readonly=True)
    def agent_goals_standing(self, now=None):
        return [{'id': row['authority'] or row['id'],
                 'owner': {'tenant': row['tenant'], 'subject': row['subject'], 'workspace': row['workspace']},
                 'conversation': row['conversation'], 'proposer_session_digest': row['session_digest'],
                 'proposer_run': row['run'], 'permission_revision': row['permission_revision'],
                 'ends': None, 'authority_digest': row['authority_digest']}
                for row in self.records.execute(ScheduleOperation.AGENT_GOAL_STANDING_SELECT).fetchall()]

    @staticmethod
    def _goal_row(row):
        return None if row is None else {**dict(row), 'limits': json.loads(row['limits'])}

    @stored(readonly=True)
    def agent_goals_open(self):
        """The active goals, and each goal whose last run is not counted yet."""
        return [self._goal_row(row)
                for row in self.records.execute(ScheduleOperation.AGENT_GOAL_OPEN_SELECT).fetchall()]

    @stored(readonly=True)
    def agent_goal(self, goal):
        return self._goal_row(self.records.execute(ScheduleOperation.AGENT_GOAL_ROW_SELECT, (goal,)).fetchone())

    @stored()
    def agent_goal_run_note(self, owner, agent, turn, *, result=None, cost=None):
        """Keep the result or the cost, in millionths of a US dollar, of the goal run whose turn this is. The caller
        takes the owner, the agent and the turn from the run's grant. Return whether the run took it: a turn that is
        no goal's run, or a run that ended, takes nothing."""
        if ((result is None) == (cost is None) or result is not None and result not in RESULTS
                or cost is not None and (type(cost) is not int or not 0 <= cost < 2**53)):
            raise ProviderDenied('Invalid goal run report.')
        owner = self._owner(owner)
        with self.records.transaction():
            return self.records.execute(ScheduleOperation.AGENT_GOAL_RUN_NOTE_UPDATE, (
                result, cost, owner['tenant'], owner['subject'], _uuid(agent, 'bot'),
                _uuid(turn, 'turn'))).rowcount == 1

    @stored(readonly=True)
    def agent_goal_of(self, owner, agent):
        """The goal of one agent for its owner: the one that has not ended, or else the newest one."""
        owner = self._owner(owner)
        return self._goal_row(self.records.execute(ScheduleOperation.AGENT_GOAL_OF_SELECT, (
            owner['tenant'], owner['subject'], _uuid(agent, 'bot'))).fetchone())

    @stored(readonly=True)
    def agent_goal_authority(self, authority):
        """Whether a standing authority of this name is a goal's."""
        return self.records.execute(ScheduleOperation.AGENT_GOAL_AUTHORITY_SELECT, (authority,)).fetchone() is not None

    @stored()
    def agent_goal_bind(self, authority, digest):
        with self.records.transaction():
            self.records.execute(ScheduleOperation.AGENT_GOAL_BIND_UPDATE, (digest, authority))

    @stored()
    def agent_goal_confirm(self, owner, goal, now=None):
        """The member confirms a proposed goal of their own, and its first run is due. Return whether it changed."""
        owner = self._owner(owner)
        with self.records.transaction():
            return self.records.execute(ScheduleOperation.AGENT_GOAL_CONFIRM_UPDATE, (
                time.time() if now is None else now, _uuid(goal, 'goal'), owner['tenant'],
                owner['subject'])).rowcount == 1

    @stored()
    def agent_goal_resume(self, owner, goal, runs, budget_micros, now=None):
        """The member continues a goal of their own that stopped, under a new standing authority. ``runs`` and
        ``budget_micros`` are the new totals: each is at least the old one, and each must leave room for a run.
        Return whether it changed."""
        owner = self._owner(owner)
        with self.records.transaction():
            row = self._goal_row(self.records.execute(
                ScheduleOperation.AGENT_GOAL_ROW_SELECT, (_uuid(goal, 'goal'),)).fetchone())
            if (row is None or (row['tenant'], row['subject']) != (owner['tenant'], owner['subject'])
                    or row['state'] not in RESUMABLE):
                return False
            limits = goal_limits({**row['limits'], 'runs': runs, 'budget_micros': budget_micros})
            if (runs < row['limits']['runs'] or budget_micros < row['limits']['budget_micros']
                    or runs <= row['runs'] or budget_micros <= row['spent_micros']):
                raise ProviderDenied('Goal limit.')
            return self.records.execute(ScheduleOperation.AGENT_GOAL_RESUME_UPDATE, (
                json.dumps(limits, sort_keys=True, separators=(',', ':')), time.time() if now is None else now,
                str(uuid4()), row['id'], owner['tenant'], owner['subject'], row['state'], row['runs'],
                row['spent_micros'])).rowcount == 1

    @stored()
    def agent_goal_clear(self, owner, goal, now=None, proposed=False):
        """The member ends a goal of their own that has not ended, and its active run gets a stop request in the
        same transaction. With ``proposed``, only a goal that never started ends. Return whether it changed."""
        owner, goal = self._owner(owner), _uuid(goal, 'goal')
        with self.records.transaction():
            if self.records.execute(ScheduleOperation.AGENT_GOAL_DECLINE_UPDATE if proposed
                                    else ScheduleOperation.AGENT_GOAL_CLEAR_UPDATE, (
                    time.time() if now is None else now, goal, owner['tenant'], owner['subject'])).rowcount != 1:
                return False
            self.records.execute(ScheduleOperation.AGENT_GOAL_RUN_STOP_UPDATE, (
                goal, owner['tenant'], owner['subject']))
        return True

    @stored()
    def agent_goal_settle(self, goal, job):
        """Count the end of a goal's run once and move the goal to what follows. When the goal then needs the
        member, the run's report waits in the same transaction. Return the goal's new state, or None."""
        changed = after_run(goal, {**job, 'limits': json.loads(job['limits'])})
        state = changed['state']
        with self.records.transaction():
            if self.records.execute(ScheduleOperation.AGENT_GOAL_SETTLE_UPDATE, (
                    state, changed['reason'], changed['idle'], changed['spent_micros'], changed['next_run'],
                    changed['runs'], changed['waiting_since'],
                    goal['ended'] if state == goal['state'] else job['ended'] if state == 'complete' else None,
                    goal['id'], job['id'], goal['state'])).rowcount != 1:
                return None
            if state != goal['state'] and state in REPORTED:
                self.records.execute(ScheduleOperation.AGENT_GOAL_REPORT_UPDATE, (job['id'],))
        return state

    @stored()
    def agent_goal_end(self, goal, state, reason, now):
        """Pause or clear an active goal that can run no more. Return whether it changed."""
        if state not in ('paused', 'cleared'):
            raise ProviderDenied('Invalid goal state.')
        with self.records.transaction():
            return self.records.execute(ScheduleOperation.AGENT_GOAL_END_UPDATE, (
                state, reason, now if state == 'cleared' else None, goal)).rowcount == 1

    @stored()
    def remove_ended_goals(self, cutoff):
        """Delete the goals that ended before ``cutoff`` and the goals of a deleted agent."""
        with self.records.transaction():
            return self.records.execute(ScheduleOperation.AGENT_GOAL_ENDED_DELETE, (float(cutoff),)).rowcount

    @stored(readonly=True)
    def standing(self, now=None):
        """Every schedule whose authority stands, for the publisher that keeps it
        (ADR 0053): the pending ones, and the ones fired within the grace the
        woken turn needs to run; identity, owner, conversation, provenance,
        and the digest of the authority session it currently runs under."""
        now = time.time() if now is None else now
        rows = self.records.execute(ScheduleOperation.STANDING_SELECT, (now - FIRED_GRACE_SECONDS,)).fetchall()
        return [{'id': row['id'], 'owner': {'tenant': row['tenant'], 'subject': row['subject'], 'workspace': row['workspace']},
                 'conversation': row['conversation'], 'proposer_session_digest': row['session_digest'],
                 'proposer_run': row['proposer_run'], 'permission_revision': row['permission_revision'],
                 # The authority outlives the last firing by the missed window,
                 # so a late wake still finds it standing.
                 'ends': (row['until'] if row['until'] is not None else row['due'] if row['every'] is None else None)
                         and (row['until'] if row['until'] is not None else row['due']) + LATE_SECONDS,
                 'authority_digest': row['authority_digest']} for row in rows]

    @stored()
    def bind(self, identifier, authority_digest, conversation):
        """Name the authority session a pending schedule runs under."""
        _uuid(identifier, 'identifier')
        _uuid(conversation, 'conversation')
        if not isinstance(authority_digest, str) or len(authority_digest) != 64 or not all(
                character in '0123456789abcdef' for character in authority_digest):
            raise ProviderDenied('Invalid schedule authority digest.')
        with self.records.transaction():
            changed = self.records.execute(ScheduleOperation.BIND_UPDATE, (authority_digest, identifier, conversation)).rowcount
        if not changed:
            raise ProviderDenied('Schedule not found.')
        return True

    @stored()
    def due(self, now=None):
        """Pending schedules whose time has come, oldest first, as rows.
        A paused routine whose end has passed can never run again,
        so this poll ends it as it would have ended on resume."""
        now = time.time() if now is None else now
        with self.records.transaction():
            self.records.execute(ScheduleOperation.DUE_UPDATE,
                            (now, now))
        return self.records.execute(ScheduleOperation.DUE_SELECT, (now,)).fetchall()

    @stored()
    def fired(self, identifier, message, now=None, check_broken=False):
        """Record the wake; a repeating schedule is re-armed at its next due time. ``check_broken`` says that the
        schedule's check failed. Return whether to tell the member of that now."""
        now = time.time() if now is None else now
        with self.records.transaction():
            row = self.records.execute(ScheduleOperation.FIRED_SELECT, (identifier,)).fetchone()
            if row is None:
                raise ProviderDenied('Schedule not found.')
            # ADR 0131: the woken turn's chain row names its schedule.
            try:
                chained = _uuid(message, 'message')
            except ProviderDenied:
                chained = None  # Not a turn identifier; no turn reads its schedule.
            if chained is not None:
                self.records.execute(ScheduleOperation.FIRED_INSERT, (chained, identifier, chained, now))
            if row['every'] is not None:
                following = (next_calendar_due(max(row['due'], now), json.loads(row['calendar']), row['every'])
                             if row['calendar'] is not None else next_due(row['due'], row['every'], now, row['timezone']))
                if row['until'] is None or following <= row['until']:
                    self.records.execute(ScheduleOperation.FIRED_UPDATE_2, (following, now, message, identifier))
                    return self._check_ran(row, message, now, check_broken)
            self.records.execute(ScheduleOperation.FIRED_UPDATE, (now, message, now, identifier))
        return False

    # ADR 0042, amendment of 2026-12-28: the optional check before a run.
    def _check_ran(self, row, message, now, broken):
        """The accepted run is what the next check compares with: it reads every earlier turn of its conversation."""
        if row['run_check'] is None:
            return False
        turn = self.records.execute(ScheduleOperation.CHECK_CURSOR_SELECT, (
            row['tenant'], row['subject'], row['conversation'], message)).fetchone()
        state, tell = routine_checks.ran(row['run_check'], place=row['conversation'],
                                         seen=None if turn is None else turn['cursor'], now=now, broken=broken)
        self.records.execute(ScheduleOperation.CHECK_RAN_UPDATE, (state, row['id']))
        return tell

    def _nothing_new(self, row, now):
        """The next due time when the row's check finds nothing new, else None. It raises for a check that fails.
        It reads metadata of the schedule's own conversation only."""
        if row is None or row['run_check'] is None or row['due'] > now:
            return None
        following = (next_calendar_due(max(row['due'], now), json.loads(row['calendar']), row['every'])
                     if row['calendar'] is not None else next_due(row['due'], row['every'], now, row['timezone']))
        if row['until'] is not None and following > row['until']:
            return None  # The last run always runs.
        return following if routine_checks.nothing_new(
            row['run_check'], place=row['conversation'], following=following,
            completed=lambda: self.records.execute(ScheduleOperation.CHECK_COMPLETED_SELECT, (
                row['tenant'], row['fired_message'])).fetchone() is not None,
            changed=lambda seen: self.records.execute(ScheduleOperation.CHECK_NEW_SELECT, (
                row['tenant'], row['subject'], row['conversation'], seen)).fetchone() is not None) else None

    @stored(readonly=True)
    def nothing_new(self, identifier, now):
        """Whether the check of a due schedule finds nothing new. It raises for a check that fails."""
        row = self.records.execute(ScheduleOperation.PENDING_ONE, (_uuid(identifier, 'schedule'),)).fetchone()
        return self._nothing_new(row, now) is not None

    @stored()
    def skip_unchanged(self, identifier, now):
        """Move a due schedule to its next time when its check finds nothing new, and record the skip. Return whether
        it did. It raises for a check that fails."""
        with self.records.transaction():
            row = self.records.execute(ScheduleOperation.PENDING_ONE, (_uuid(identifier, 'schedule'),)).fetchone()
            following = self._nothing_new(row, now)
            if following is None:
                return False
            self.records.execute(ScheduleOperation.CHECK_SKIP_UPDATE, (
                following, routine_checks.skipped(row['run_check'], now), identifier))
            return True

    @stored()
    def set_check(self, owner, conversation, identifier, check, *, running_message=None):
        """Set or remove (None) the check of the owner's routine, for the agent's tool. Nothing else changes.
        A run that the routine started cannot change it, as it cannot cancel it."""
        with self.records.transaction():
            row = self._owned(owner, conversation, identifier)
            if running_message is not None and row['fired_message'] == running_message:
                raise ScheduleRefused('This routine started the current run, so the run cannot change it. Tell the user.')
            checked = routine_checks.checked_check(check, row['every'], json.loads(row['calendar'] or 'null'))
            self.records.execute(ScheduleOperation.CHECK_SET_UPDATE, (routine_checks.new_state(checked), identifier))
        return self.view(self.records.execute(ScheduleOperation.PROPOSE_SELECT_2, (identifier,)).fetchone())

    @stored()
    def pause(self, owner, conversation, identifier, paused, now=None):
        """ADR 0042, 2026-10-12: the owner pauses or resumes a pending repeating
        schedule. A paused one is never offered as due; resuming skips the
        slots it missed and arms the first one after now, or ends it as
        expired when that is past its end. Repeating the current state is a no-op."""
        owner = self._owner(owner)
        _uuid(conversation, 'conversation')
        _uuid(identifier, 'identifier')
        if type(paused) is not bool:
            raise ProviderDenied('Invalid schedule pause.')
        now = time.time() if now is None else now
        with self.records.transaction():
            row = self.records.execute(ScheduleOperation.PAUSE_SELECT, (identifier, owner['tenant'], owner['subject'], conversation)).fetchone()
            if row is None:
                raise ProviderDenied('Schedule not found.')
            if row['every'] is None:
                raise ScheduleRefused('A one-time routine cannot be paused; cancel it instead.')
            if paused and row['paused_at'] is None:
                self.records.execute(ScheduleOperation.PAUSE_UPDATE, (now, identifier))
            elif not paused and row['paused_at'] is not None:
                following = row['due']
                if following <= now:
                    following = (next_calendar_due(now, json.loads(row['calendar']), row['every'])
                                 if row['calendar'] is not None
                                 else next_due(row['due'], row['every'], now, row['timezone']))
                if row['until'] is not None and following > row['until']:
                    self.records.execute(ScheduleOperation.PAUSE_UPDATE_2, (now, identifier))
                else:
                    self.records.execute(ScheduleOperation.PAUSE_UPDATE_3, (following, identifier))
        return self.view(self.records.execute(ScheduleOperation.PROPOSE_SELECT_2, (identifier,)).fetchone())

    def _edited(self, row, spec, timezone, now):
        """The bounds of an owner's edit: those of a proposal,
        checked from now, for the owner's prompt, timing and zone. The routine
        keeps its preload hints, its limits, and whether it is paused.
        A spec without ``name`` keeps the routine's name; an empty name
        removes it. A spec without ``check`` keeps the routine's check; None
        removes it. An edited routine always runs at its next due time."""
        if not isinstance(spec, dict) or not set(spec) <= {'prompt', 'due', 'every', 'until', 'calendar', 'name', 'check'}:
            raise ProviderDenied('Invalid schedule edit.')
        if timezone is not None and (not isinstance(timezone, str) or zone_name(timezone) != timezone):
            raise ScheduleRefused('Invalid schedule time zone.', 'timezone', 'Choose a time zone from the list.')
        checked = checked_spec(spec, now, timezone)
        if 'name' not in spec:
            checked['name'] = row['name']
        if 'check' not in spec:
            checked['run_check'] = routine_checks.new_state(
                routine_checks.kept_check(row['run_check'], checked['every'], checked['rule']))
        if row['paused_at'] is not None and checked['every'] is None:
            raise ScheduleRefused('A paused routine must keep repeating.', 'every',
                                  'A paused routine must keep repeating. Resume it first, or cancel it.')
        return checked

    def _owned(self, owner, conversation, identifier):
        owner = self._owner(owner)
        _uuid(conversation, 'conversation')
        _uuid(identifier, 'identifier')
        row = self.records.execute(ScheduleOperation.OWNED_SELECT, (identifier, owner['tenant'], owner['subject'],
                                                      conversation)).fetchone()
        if row is None:
            raise ProviderDenied('Schedule not found.')
        return row

    @stored(readonly=True)
    def preview(self, owner, conversation, identifier, spec, timezone, now=None):
        """The routine as an edit would leave it, with nothing recorded."""
        now = time.time() if now is None else now
        row = self._owned(owner, conversation, identifier)
        checked = self._edited(row, spec, timezone, now)
        return self.view({**dict(row), 'prompt': checked['prompt'], 'name': checked['name'],
                          'due': checked['due'], 'every': checked['every'],
                          'until': checked['until'], 'timezone': checked['zone_id'],
                          'run_check': checked['run_check'],
                          'calendar': json.dumps(checked['rule'], sort_keys=True) if checked['rule'] is not None else None})

    @stored()
    def edit(self, owner, conversation, identifier, revision, spec, timezone, now=None):
        """The owner replaces a pending routine's prompt, timing and
        zone, and its name, in place. Its identifier, run history, authority, room, limits and
        pause stay. A turn already woken keeps the prompt it was given. An edit
        made from an older revision is a conflict and changes nothing."""
        if type(revision) is not int:
            raise ProviderDenied('Invalid schedule revision.')
        now = time.time() if now is None else now
        with self.records.transaction():
            row = self._owned(owner, conversation, identifier)
            if row['revision'] != revision:
                return {'saved': False, 'conflict': True, 'routine': self.view(row)}
            checked = self._edited(row, spec, timezone, now)
            self.records.execute(ScheduleOperation.EDIT_UPDATE,
                            (checked['prompt'], checked['name'], checked['due'], checked['every'], checked['until'],
                             json.dumps(checked['rule'], sort_keys=True) if checked['rule'] is not None else None,
                             checked['zone_id'], checked['run_check'], identifier))
        row = self.records.execute(ScheduleOperation.PROPOSE_SELECT_2, (identifier,)).fetchone()
        return {'saved': True, 'routine': self.view(row)}

    @stored()
    def skip(self, identifier, now=None):
        """ADR 0133, 2026-10-11: a due run held back because its room is not
        approved. A repeating schedule moves to its next due time without
        waking; a one-time one keeps its time and expires as missed when late."""
        now = time.time() if now is None else now
        with self.records.transaction():
            row = self.records.execute(ScheduleOperation.FIRED_SELECT, (identifier,)).fetchone()
            if row is None or row['every'] is None or row['due'] > now:
                return False
            following = (next_calendar_due(max(row['due'], now), json.loads(row['calendar']), row['every'])
                         if row['calendar'] is not None else next_due(row['due'], row['every'], now, row['timezone']))
            if row['until'] is not None and following > row['until']:
                self.records.execute(ScheduleOperation.SKIP_UPDATE,
                                (now, identifier))
            else:
                self.records.execute(ScheduleOperation.SKIP_UPDATE_2, (following, identifier))
            return True

    @stored(readonly=True)
    def proposed_by(self, owner, conversation, run):
        """The schedules this run proposed in the owner's conversation, in any state."""
        owner = self._owner(owner)
        return [row['id'] for row in self.records.execute(
            ScheduleOperation.PROPOSED_BY_SELECT,
            (owner['tenant'], owner['subject'], _uuid(conversation, 'conversation'), _uuid(run, 'proposer')))]

    @stored(readonly=True)
    def chain(self, message):
        """ADR 0131: the schedule row and chain place of a turn a schedule woke (or continued, before an internal issue), or None."""
        turn = self.records.execute(ScheduleOperation.CHAIN_SELECT, (_uuid(message, 'message'),)).fetchone()
        if turn is None:
            return None
        row = self.records.execute(ScheduleOperation.PROPOSE_SELECT_2, (turn['schedule'],)).fetchone()
        if row is None or row['session_digest'] == '':
            return None
        return {'schedule': row, 'origin': turn['origin'], 'sequence': turn['sequence'], 'started': turn['started']}

    @stored()
    def stopped(self, message, reason, now=None):
        """Record why the run of a turn this schedule woke or
        continued stopped, so its owner sees it; None clears it after a run finishes.
        docs/editions.md: a reason is a failure of an extension's stop (:func:`schedule_stops`); the open edition
        has none and records only the clear."""
        if reason is not None:
            stops = schedule_stops()
            if stops is None or reason not in stops.FAILURES:
                raise ProviderDenied('Invalid schedule stop reason.')
        now = time.time() if now is None else now
        with self.records.transaction():
            self.records.execute(ScheduleOperation.STOPPED_UPDATE,
                (reason, None if reason is None else now, _uuid(message, 'message')))

    @stored()
    def computer_not_started(self, message, now=None):
        """A run that this schedule woke ended because the computer did not start.

        A repeating routine backs off: its next run waits at least its interval, and then as long as the
        failures have lasted, so the wait doubles up to BACK_OFF_SECONDS. The stop reason, with the time
        of the first failure, shows the member why; a run that completes clears it (``stopped``), and the
        next failure starts again at the interval. The due time of the stored routine, or None."""
        now = time.time() if now is None else now
        reason = 'computer-not-started'
        with self.records.transaction():
            turn = self.records.execute(ScheduleOperation.CHAIN_SELECT, (_uuid(message, 'message'),)).fetchone()
            if turn is None:
                return None
            row = self.records.execute(ScheduleOperation.FIRED_SELECT, (turn['schedule'],)).fetchone()
            if row is None or row['every'] is None:
                self.records.execute(ScheduleOperation.STOPPED_UPDATE, (reason, now, turn['message']))
                return None
            first = (row['stopped_at'] if row['stopped_reason'] == reason and row['stopped_at'] is not None
                     and row['stopped_at'] <= now else now)
            following = max(row['due'], now + min(BACK_OFF_SECONDS, max(row['every'], now - first)))
            self.records.execute(ScheduleOperation.BACK_OFF_UPDATE, (following, reason, first, row['id']))
            return following

    @stored()
    def expire_bot(self, owner, bot, reason='bot-suspended'):
        """ADR 0052: suspending or deleting a bot ends its pending schedules. ADR 0316: each unended background
        job of the bot gets a stop request. ``job.due`` names it, and the owner's host cancels the job's turn, ends
        the controller job and copies the end here; the host's record is the source of the state."""
        owner = self._owner(owner)
        now = time.time()
        with self.records.transaction():
            self.records.execute(ScheduleOperation.AGENT_JOB_BOT_UPDATE,
                                 (owner['tenant'], owner['subject'], _uuid(bot, 'bot')))
            self.records.execute(ScheduleOperation.AGENT_GOAL_BOT_UPDATE,
                                 (owner['tenant'], owner['subject'], _uuid(bot, 'bot')))
            return self.records.execute(ScheduleOperation.EXPIRE_BOT_UPDATE, (reason, now, owner['tenant'], owner['subject'],
                                                    _uuid(bot, 'bot'))).rowcount

    @stored(readonly=True)
    def finished(self, identifiers, now=None):
        """Of these schedules, those that will never run or post again,
        with why. A fired one-time schedule counts once its woken turn can no
        longer finish; one that no longer exists counts too."""
        now = time.time() if now is None else now
        result = {}
        for identifier in identifiers:
            row = self.records.execute(ScheduleOperation.FINISHED_SELECT,
                                  (identifier,)).fetchone()
            if row is None:
                result[identifier] = 'schedule-gone'
            elif row['state'] == 'canceled':
                result[identifier] = 'canceled'
            elif row['state'] == 'expired':
                result[identifier] = row['reason'] or 'expired'
            elif row['state'] == 'fired' and (row['fired_at'] or 0) + FIRED_GRACE_SECONDS <= now:
                result[identifier] = 'done'
        return result

    @stored()
    def expire(self, identifier, reason):
        with self.records.transaction():
            self.records.execute(ScheduleOperation.EXPIRE_UPDATE,
                            (reason, time.time(), identifier))

    # Retention (ADR 0094 amendment 2026-10-10). A pending schedule's prompt is
    # the owner's standing instruction and is kept while it can still run; an
    # ended schedule is deleted with its turn links once it ended before the
    # cutoff. Rows from before `ended_at` existed count from their last wake,
    # else their creation, which is never later than their end.
    @stored(readonly=True)
    def expired_schedules_page(self, tenant, cutoff, *, after=None, limit=128):
        """Ended schedules of `tenant` that ended before `cutoff`, oldest first:
        (subject, conversation, id, ended) rows after the (ended, id) cursor."""
        after = after or (-1.0, '')
        return [tuple(row) for row in self.records.execute(
            ScheduleOperation.EXPIRED_SCHEDULES_PAGE_SELECT,
            (tenant, cutoff, after[0], after[0], after[1], limit)).fetchall()]

    @stored()
    def expire_schedule(self, tenant, identifier, cutoff):
        """Delete one ended schedule, its prompt and its turn links; refuses a
        pending schedule or one that ended at or after `cutoff`."""
        with self.records.transaction():
            row = self.records.execute(ScheduleOperation.EXPIRE_SCHEDULE_SELECT,
                                  (_uuid(identifier, 'id'), tenant)).fetchone()
            if row is None or row['state'] == 'pending' or not row['ended'] < cutoff:
                raise ProviderDenied('Schedule is not expired.')
            self.records.execute(ScheduleOperation.EXPIRE_SCHEDULE_DELETE, (identifier,))
            self.records.execute(ScheduleOperation.EXPIRE_SCHEDULE_DELETE_2, (identifier,))

    @stored()
    def erase_member(self, tenant, subject):
        """Delete a deleted member's schedules, pending or ended, with their prompts, and the member's background job
        rows (ADR 0316). The jobs' hidden turns go with the member's other turns."""
        with self.records.transaction():
            target = (_uuid(tenant, 'tenant'), _uuid(subject, 'subject'))
            self.records.execute(ScheduleOperation.AGENT_JOB_ERASE_DELETE, target)
            self.records.execute(ScheduleOperation.AGENT_GOAL_ERASE_DELETE, target)
            self.records.execute(ScheduleOperation.ERASE_MEMBER_TURNS_DELETE, target)
            return self.records.execute(ScheduleOperation.ERASE_MEMBER_DELETE, target).rowcount

    def _link_rows(self, tenant, subject, conversation, message, *, fired):
        for value in (tenant, subject, conversation, message):
            _uuid(value, 'link identity')
        if type(fired) is not bool:
            raise ProviderDenied('Invalid schedule link kind.')
        if fired:
            return self.records.execute(ScheduleOperation.LINK_ROWS_SELECT_2, (tenant, subject, conversation, message)).fetchall()
        return self.records.execute(ScheduleOperation.LINK_ROWS_SELECT,
            (tenant, subject, conversation, message)).fetchall()

    # A link older than the cutoff is forgotten whatever the
    # schedule's state, so an ended schedule kept until its own end passes the
    # cutoff does not keep links to turns already expired.
    @stored(readonly=True)
    def expired_schedule_links_page(self, tenant, cutoff, *, fired=False, after=None, limit=128):
        _uuid(tenant, 'tenant')
        if (type(fired) is not bool or type(limit) is not int or not 1 <= limit <= 128
                or type(cutoff) not in (int, float) or not math.isfinite(cutoff) or cutoff < 0):
            raise ProviderDenied('Invalid schedule link retention window.')
        if after is not None:
            if (type(after) is not tuple or len(after) != 2 or type(after[0]) not in (int, float)
                    or not math.isfinite(after[0]) or after[0] < 0):
                raise ProviderDenied('Invalid schedule link cursor.')
            _uuid(after[1], 'cursor')
        operation = ((ScheduleOperation.EXPIRED_LINKS_FIRED_AFTER if after is not None
                      else ScheduleOperation.EXPIRED_LINKS_FIRED_FIRST) if fired else
                     (ScheduleOperation.EXPIRED_LINKS_CHAIN_AFTER if after is not None
                      else ScheduleOperation.EXPIRED_LINKS_CHAIN_FIRST))
        values = (tenant, cutoff) if after is None else (tenant, cutoff, after[0], after[0], after[1])
        return self.records.execute(operation, (*values, limit)).fetchall()


    @stored()
    def forget_schedule_link(self, tenant, subject, conversation, message, cutoff, *, fired=False):
        if type(cutoff) not in (int, float) or not math.isfinite(cutoff) or cutoff < 0:
            raise ProviderDenied('Invalid schedule link retention window.')
        with self.records.transaction():
            rows = self._link_rows(tenant, subject, conversation, message, fired=fired)
            if len(rows) != 1 or rows[0][1] is None or not rows[0][1] < cutoff:
                raise ProviderDenied('Schedule link is not expired.')
            if fired:
                self.records.execute(ScheduleOperation.FORGET_SCHEDULE_LINK_UPDATE, (rows[0][0],))
            else:
                self.records.execute(ScheduleOperation.FORGET_SCHEDULE_LINK_DELETE, (message, rows[0][0]))
