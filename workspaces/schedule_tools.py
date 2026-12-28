"""Scheduling as guest-called host tools.

The model sees three functions: ``schedule.propose``, ``schedule.list`` and
``schedule.cancel``. The guest's loop calls them itself over ``tool.call``; the
host executes each one as a content effect of the admitted turn, so the proposal
is bound to the run, the owner, the conversation and the login session that the
grant names, and never to anything the model supplied. Every call is reviewed by
the required action reviewer under the ``automation`` class before it runs.

Waking is not a tool: the host's own tick submits a due schedule as an ordinary
turn (``ChatHost.wake_due``). Nothing here lets a guest run at a time of its own
choosing, and Hermes's cron stays disabled (ADR 0024).
"""
import json
import re

from .errors import ProviderDenied
from .routine_checks import NEW_MESSAGES, SPANS
from .schedule_store import (EARLIEST_SECONDS, HORIZON_SECONDS, INTERVAL_MIN_SECONDS, NAME_LIMIT, PROMPT_LIMIT,
                             UNTIL_HORIZON_SECONDS)

RESULT_LIMIT = 8 * 1024
LIST_PROMPT = 200  # Characters of each prompt a list shows when the full prompts do not fit.

# ADR 0042, amendment of 2026-12-28: the optional check before each run, for both tools.
CHECK_PROPERTIES = {
    'check': {'type': 'string', 'enum': [NEW_MESSAGES, 'none'], 'description': (
        f"Optional, for a repeating routine. '{NEW_MESSAGES}': before each run the platform looks, without a model, for a "
        "new message of the user in this conversation (in a room: a new post in the room), and skips the run when there "
        "is none. Use it only when a run has nothing to do without a new message. The check does not see mail, web "
        "pages, files, calendars or connected services, so a routine that reads those must run each time. Omit it, or "
        "give 'none', to run each time.")},
    'check_max_hours': {'type': 'integer', 'description': (
        'Optional, with check: the routine runs at least once in this many hours, which is longer than the time '
        f'between two runs and at most {SPANS[-1] // 3600}. By default once a day, or for a longer interval once in '
        '7 or 30 days.')},
}
DECLARATIONS = {
    'schedule.propose': {
        'description': (
            'Ask the host to wake you later with a prompt, as a new turn of this conversation. '
            'For a plain repeat such as every 5 minutes, give every_seconds alone (300); the first run is one '
            'interval from now. '
            f'For one-time or fixed-interval work starting at a set time, give due as an RFC 3339 time or seconds from now '
            f'(at least {EARLIEST_SECONDS}, at most {HORIZON_SECONDS // 86400} days). '
            'For weekdays or daily hours, omit due and give calendar with weekdays, start_local, '
            'end_local, and the requested IANA timezone; give every_seconds as the spacing between slots. '
            'For example, every hour Monday through Friday from 09:00 through 17:00 in New York uses '
            'weekdays [0,1,2,3,4], start_local 09:00, end_local 17:00, '
            'timezone America/New_York, and every_seconds 3600. The end time is included. '
            'One schedule covers all the slots of a window; do not propose one schedule per hour. '
            'For one time a day, such as every weekday at 09:00, give start_local and end_local the same '
            'time and omit every_seconds. '
            f'An interval is at least {INTERVAL_MIN_SECONDS} seconds. Omit until for an ongoing repeat; '
            f'an explicit repeat end may be at most {UNTIL_HORIZON_SECONDS // 86400} days away. '
            'Use this instead of waiting or '
            'polling: a turn that must wait more than a few seconds ends and schedules. A result with a '
            'refused field names why the proposal was refused. Tell the user if their requested rule '
            'cannot fit; do not silently shorten its duration. The user can '
            'see and cancel every schedule. This call is the only way anything happens later: when the user '
            'asks for something at a later time, call it in this response; nothing is scheduled until '
            'its result returns an id, and an answer that describes a schedule or quotes an id without '
            'that result is false.'),
        'properties': {
            'preload_tools': {'type': 'array', 'maxItems': 16,
                              'items': {'type': 'string'},
                              'description': 'Optional exact host tool names to preload at each wake. Hints grant no permission.'},
            'due': {'type': 'string', 'description': 'RFC 3339 time with an explicit offset such as 2026-09-13T08:00:00-04:00 (or Z for UTC), or seconds from now as a string.'},
            'prompt': {'type': 'string', 'description': f'What to do when woken; at most {PROMPT_LIMIT} bytes.'},
            'name': {'type': 'string', 'description': (
                f'Optional short name that tells the user which routine this is, at most {NAME_LIMIT} characters '
                'of plain text on one line, for example "Morning inbox summary". The user can change it.')},
            'every_seconds': {'type': 'integer', 'description': f'Repeat interval in seconds, at least {INTERVAL_MIN_SECONDS}; omit for once.'},
            'until': {'type': 'string', 'description': 'Optional RFC 3339 time after which a repeating schedule stops; omit for an ongoing recurrence.'},
            # The description of ``room`` names the chat space of the edition (:func:`_worded`).
            'room': {'type': 'string', 'description': (
                'Optional name of one of the user\'s rooms on this platform (listed in your instructions), when the '
                'user wants each run\'s answer posted there. A room is not {chat_space}. The user approves '
                'the room and its members once before anything is posted. The platform posts each run\'s answer '
                'there itself, so write the prompt as the work only, for example "Run the date command and give '
                'its output", without asking the run to post anything.')},
            'calendar': {'type': 'object', 'description': 'Local weekday time window; omit due when provided.',
                         'properties': {
                             'weekdays': {'type': 'array', 'items': {'type': 'integer'}, 'description': 'Distinct days, Monday=0 through Sunday=6.'},
                             'start_local': {'type': 'string', 'description': 'First local slot, HH:MM in 24-hour time.'},
                             'end_local': {'type': 'string', 'description': 'Last included local slot, HH:MM in 24-hour time.'},
                             'timezone': {'type': 'string', 'description': 'The requested IANA zone, for example Asia/Kathmandu, Pacific/Auckland, or America/New_York. '
                                          'For an abbreviation such as EST, give the zone it most likely means and name that zone in your answer.'}},
                         'required': ['weekdays', 'start_local', 'end_local', 'timezone'],
                         'additionalProperties': False},
            **CHECK_PROPERTIES,
        },
        'required': ['prompt']},
    'schedule.list': {
        'description': ('List the schedules of this conversation: the pending ones with their identifiers and due '
                        'times, then those that ended in the last 7 days with how they ended (canceled, declined, '
                        'expired, or fired for the last time) and when. Only a pending schedule can be '
                        'canceled. A schedule listed as ended was set up and has stopped; say that, not that it '
                        'was never set up. A pending schedule with paused was paused by the user and does not '
                        'run until the user resumes it from the page; you cannot pause or resume one.'),
        'properties': {}, 'required': []},
    'schedule.cancel': {
        'description': 'Cancel one pending schedule of this conversation by identifier. A turn that a schedule woke cannot cancel that schedule; it keeps firing at its due times until the user cancels it, so in a scheduled run do the work the prompt asks for and do not re-plan the schedule.',
        'properties': {'id': {'type': 'string', 'description': 'The schedule identifier from propose or list.'}},
        'required': ['id']},
}


def _declaration(name, spec):
    return {'type': 'function', 'function': {
        'name': name, 'description': spec['description'],
        'parameters': {'type': 'object', 'properties': _worded(spec['properties']), 'required': spec['required'],
                       'additionalProperties': False}}}


def _worded(properties):
    """``properties`` with the description of ``room`` in the words of the edition
    (``workspaces.model_wording``)."""
    if 'room' not in properties:
        return properties
    from .model_wording import wording
    room = properties['room']
    return {**properties, 'room': {**room, 'description': room['description'].format(
        chat_space=wording('chat_space'))}}


def _due(value):
    """The model gives strings; a numeric string is seconds from now."""
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return value


def _check(arguments):
    """The ``check`` of a routine spec from the tool's two arguments; the host checks its bounds."""
    check, hours = arguments.get('check', 'none'), _due(arguments.get('check_max_hours'))
    if check == 'none':
        if hours is not None:
            raise CronScheduleRefused(f"Give check_max_hours only with check '{NEW_MESSAGES}'.")
        return None
    if hours is None:
        return {'kind': check}
    if type(hours) is not int:
        raise CronScheduleRefused('Give check_max_hours as a whole number of hours, for example 24.')
    return {'kind': check, 'max_seconds': hours * 3600}


class ScheduleToolExecutor:
    """Run-bound execution: ``content(grant, action, **values)`` is the worker
    session's content effect call, which binds the run and rechecks its grant."""

    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Schedule tool content effect unavailable.')
        self.content = content

    def execute(self, grant, request, call):
        try:
            name, arguments = call['name'], call['arguments']
        except (KeyError, TypeError) as exc:
            raise ProviderDenied('Schedule tool binding denied.') from exc
        if name not in DECLARATIONS or not isinstance(arguments, dict):
            raise ProviderDenied('Unknown schedule tool.')
        allowed = set(DECLARATIONS[name]['properties'])
        missing = sorted(set(DECLARATIONS[name]['required']) - set(arguments))
        foreign = sorted(set(arguments) - allowed)
        if missing or foreign:
            # Nothing has run. A foreign argument once ended a member's
            # scheduling turn twice (iteration 515); the model now reads the
            # argument names, never a value, and corrects its call.
            return json.dumps({'refused': 'invalid-arguments', 'missing': missing,
                               'not_taken': [field[:64] for field in foreign[:16]],
                               'accepted': sorted(allowed)}, sort_keys=True, separators=(',', ':'))
        if name == 'schedule.propose':
            # ADR 0133, 2026-10-11: "every 5 minutes" is every_seconds alone;
            # the host's spec check makes its first run one interval from now.
            # Without it the model improvised a calendar window over every day.
            plain_repeat = 'due' not in arguments and 'calendar' not in arguments and 'every_seconds' in arguments
            if not plain_repeat and ('due' in arguments) == ('calendar' in arguments):
                # A malformed model proposal made the whole live turn fail.
                # No effect has run, so let the model correct its arguments.
                return json.dumps({'refused': 'Specify exactly one of due or calendar for a schedule, or '
                                              'every_seconds alone for a plain repeat.'},
                                  sort_keys=True, separators=(',', ':'))
            spec = {'prompt': arguments['prompt']}
            if 'name' in arguments:
                # A suggestion only; the host checks it and the owner can change it.
                spec['name'] = arguments['name']
            if 'preload_tools' in arguments:
                spec['preload_tools'] = arguments['preload_tools']
            if 'due' in arguments:
                spec['due'] = _due(arguments['due'])
            if 'calendar' in arguments:
                spec['calendar'] = arguments['calendar']
            if 'every_seconds' in arguments:
                # A whole number given as a string ("300") is that many seconds;
                # Claude Haiku 4.5 sent it so and read the refusal as a minimum
                # it could not meet (iteration 779, 2026-10-11).
                every = _due(arguments['every_seconds'])
                if isinstance(every, float) and every.is_integer():
                    every = int(every)
                if type(every) is not int or every <= 0:
                    # A fraction or a negative number was refused as
                    # an invalid due time, a field the model never gave.
                    return json.dumps({'refused': 'Give every_seconds as a positive whole number of seconds, '
                                                  'for example 300 for every five minutes.'},
                                      sort_keys=True, separators=(',', ':'))
                spec['every'] = every
            if 'until' in arguments:
                spec['until'] = arguments['until']
            if 'room' in arguments:
                spec['room'] = arguments['room']
            try:
                if (check := _check(arguments)) is not None:
                    spec['check'] = check
            except CronScheduleRefused as exc:
                return json.dumps({'refused': str(exc)}, sort_keys=True, separators=(',', ':'))
            result = self.content(grant, 'schedule.propose', spec=spec)
        elif name == 'schedule.list':
            result = _fitting(self.content(grant, 'schedule.list'), lambda items, note: items)
        else:
            result = self.content(grant, 'schedule.cancel', schedule=arguments['id'])
        encoded = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        if len(encoded.encode('utf-8')) > RESULT_LIMIT:
            raise ProviderDenied('Schedule tool result too large.')
        return encoded


def schedule_host_tools(executor):
    """The closed host tool table for the ModelBroker: reviewed automation, guest-called."""
    if not isinstance(executor, ScheduleToolExecutor):
        raise ProviderDenied('Schedule tool executor unavailable.')
    return {name: {'declaration': _declaration(name, spec), 'execute': executor.execute,
                   'action_class': 'automation', 'execution': 'guest-called'}
            for name, spec in DECLARATIONS.items()}


# ADR 0230 slice 8 (2026-11-02): a private member turn schedules through
# Hermes's own tool name, `cronjob_manage` (its legacy alias `cronjob` resolves
# to it in Hermes), as ADR 0080 took Hermes's `web_search` name. The host
# declares a narrowed copy of the Hermes schema and runs it on the host
# schedule store: there is no guest job store and no guest timer, and the
# Hermes `cronjob` toolset stays prohibited in the guest. Rooms (ADR 0133)
# keep the `schedule.*` tools above.
CRONJOB_TOOL = 'cronjob_manage'
CRONJOB_ACTIONS = ('create', 'list', 'update', 'remove')
# Hermes actions the host does not take from the model: pause, resume and edit
# are the owner's on the Routines page (ADR 0042), and only the host fires a run.
# ``update`` takes the check only (amendment of 2026-12-28).
CRONJOB_OWNER_ACTIONS = ('pause', 'resume', 'run')
CRONJOB_UPDATE_FIELDS = {'action', 'job_id', *CHECK_PROPERTIES}
CRONJOB_DESCRIPTION = (
    "Manage the user's routines: scheduled prompts that the platform runs later as new turns of this "
    "conversation. action='create' sets one up from a self-contained prompt and a schedule; it is active "
    "at once and needs no approval. 'list' shows this conversation's routines with their job_id, then "
    "those that ended in the last 7 days and how they ended. 'remove' cancels one by job_id (list first; "
    "never guess an id). 'update' sets or removes only the check of one routine, by job_id. Only the user "
    "can pause or resume a routine or edit anything else of it, on the Routines page. "
    "Use this instead of waiting or polling: a turn that must wait more than a few seconds ends and "
    "creates a routine. When the user asks for something later or repeatedly, call create in this "
    "response; nothing is scheduled until its result returns a job_id, and an answer that describes a "
    "routine without that result is false. A refused result says why; tell the user when their rule "
    "cannot fit, and do not silently change it. A run that a routine started cannot remove or change that routine.")
CRONJOB_PROPERTIES = {
    'action': {'type': 'string', 'enum': list(CRONJOB_ACTIONS),
               'description': "One of: create, list, update, remove. For create, 'schedule' and 'prompt' are required. "
                              "For update, 'job_id' and 'check' are required."},
    'job_id': {'type': 'string', 'description': 'Required for update and remove: the job_id from create or list.'},
    'prompt': {'type': 'string', 'description': (
        f'For create: the full self-contained prompt each run follows, at most {PROMPT_LIMIT} bytes.')},
    'schedule': {'type': 'string', 'description': (
        "Required for create. Forms: (1) repeat - '30m', 'every 2h', 'every hour' (first run one interval "
        f"from now, at least every {INTERVAL_MIN_SECONDS // 60} minutes); (2) once after a delay - 'in 30m', "
        "'in 2h' (use this for 'remind me in N minutes'); (3) day and time - 'every monday 9am', "
        "'weekdays at 9am', 'every day at 18:30'; (4) cron - '0 9 * * 1-5', '0 9-17 * * 1-5' (every hour from "
        "09:00 through 17:00 on weekdays), '*/15 9-17 * * 1-5', '0 7-17/2 * * 1-5' (minute and "
        "hour fields, every day of the month and month); (5) once at a time - an ISO timestamp such as "
        "'2026-06-01T09:00:00'. Day, time and cron forms and a timestamp without an offset use the user's "
        f"time zone. A first run is at least one minute and at most {HORIZON_SECONDS // 86400} days away. "
        "One routine covers all the runs of a time window; create one routine per hour only when the user "
        "asks for separate routines.")},
    'name': {'type': 'string', 'description': (
        f'Optional short name that tells the user which routine this is, at most {NAME_LIMIT} characters of '
        'plain text on one line. The user can change it.')},
    'timezone': {'type': 'string', 'description': (
        'Optional IANA zone for a day, time or cron schedule, for example America/New_York, when the user '
        'names a zone other than their own. For an abbreviation such as EST or Eastern time, give the zone '
        'it most likely means, such as America/New_York, which changes with daylight saving time, and name '
        'that zone in your answer.')},
    'until': {'type': 'string', 'description': (
        f'Optional RFC 3339 time after which a repeating routine stops, at most '
        f'{UNTIL_HORIZON_SECONDS // 86400} days away; omit it for an ongoing repeat.')},
    # The description of ``room`` names the chat space of the edition (:func:`_worded`).
    'room': {'type': 'string', 'description': (
        "Optional name of one of the user's rooms on this platform (listed in your instructions), when the "
        "user wants each run's answer posted there. A room is not {chat_space}. The user approves the "
        "room and its members once before anything is posted. Write the prompt as the work only, without "
        "asking the run to post anything.")},
    'preload_tools': {'type': 'array', 'maxItems': 16, 'items': {'type': 'string'},
                      'description': 'Optional exact host tool names to preload at each run. Hints grant no permission.'},
    **CHECK_PROPERTIES,
}
_DURATION_UNITS = {'m': 60, 'min': 60, 'mins': 60, 'minute': 60, 'minutes': 60,
                   'h': 3600, 'hr': 3600, 'hrs': 3600, 'hour': 3600, 'hours': 3600,
                   'd': 86400, 'day': 86400, 'days': 86400}
# Monday=0 through Sunday=6, the host calendar's numbering.
_WEEKDAYS = {'monday': 0, 'mon': 0, 'tuesday': 1, 'tue': 1, 'tues': 1, 'wednesday': 2, 'wed': 2, 'weds': 2,
             'thursday': 3, 'thu': 3, 'thur': 3, 'thurs': 3, 'friday': 4, 'fri': 4,
             'saturday': 5, 'sat': 5, 'sunday': 6, 'sun': 6}
_DAY_KEYWORDS = {'day': list(range(7)), 'daily': list(range(7)), 'everyday': list(range(7)),
                 'weekday': [0, 1, 2, 3, 4], 'weekdays': [0, 1, 2, 3, 4], 'weekend': [5, 6], 'weekends': [5, 6]}
_CRON_DAYS = {'sun': 0, 'mon': 1, 'tue': 2, 'wed': 3, 'thu': 4, 'fri': 5, 'sat': 6}
SCHEDULE_FORMS = ("Use '30m' or 'every 2h' to repeat, 'in 30m' for once, 'weekdays at 9am', a cron line such as "
                  "'0 9 * * 1-5', or an ISO timestamp.")


class CronScheduleRefused(ValueError):
    """A schedule text the host cannot map onto its schedule rules."""


def _duration(text):
    """Seconds of a Hermes duration ('30m', '2h', '1d', a bare 'hour'), or None."""
    match = re.fullmatch(r'(\d*)\s*([a-z]+)', text.strip().lower())
    if match is None or match.group(2) not in _DURATION_UNITS:
        return None
    count = int(match.group(1)) if match.group(1) else 1
    return count * _DURATION_UNITS[match.group(2)] if count > 0 else None


def _clock(text):
    """(hour, minute) of '9am', '9:30pm', '14:00', '7', 'noon' or 'midnight', or None."""
    text = text.strip().lower().replace(' ', '')
    if text in ('noon', 'midday'):
        return 12, 0
    if text == 'midnight':
        return 0, 0
    match = re.fullmatch(r'(\d{1,2})(?::(\d{2}))?(am|pm)?', text)
    if match is None:
        return None
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    if match.group(3):
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match.group(3) == 'pm' else 0)
    return (hour, minute) if hour <= 23 and minute <= 59 else None


def _calendar(weekdays, start, end, every=None):
    spec = {'calendar': {'weekdays': sorted(set(weekdays)), 'start_local': '%02d:%02d' % start,
                         'end_local': '%02d:%02d' % end}}
    if every is not None:
        spec['every'] = every
    return spec


def _natural(rest):
    """A calendar spec for '<days> [at] <time>' ('monday 9am', 'weekdays at 9am'), or None."""
    tokens = rest.lower().replace(',', ' ').split()
    if not tokens:
        return None
    days, index = _DAY_KEYWORDS.get(tokens[0]), 1
    if days is None:
        days, index = [], len(tokens)
        for position, token in enumerate(tokens):
            if token == 'and':
                continue
            if token not in _WEEKDAYS:
                index = position
                break
            days.append(_WEEKDAYS[token])
        if not days:
            return None
    rest = tokens[index:]
    if rest and rest[0] == 'at':
        rest = rest[1:]
    clock = _clock(' '.join(rest)) if rest else None
    return None if clock is None else _calendar(days, clock, clock)


def _cron_number(text, low, high):
    if not text.isdigit() or not low <= int(text) <= high:
        raise CronScheduleRefused(f"The cron field '{text}' is not a number from {low} through {high}.")
    return int(text)


def _cron_days(field):
    """Host weekdays (Monday=0) of a cron day-of-week field: '*', numbers, names and ranges."""
    if field == '*':
        return list(range(7))
    days = set()
    for part in field.lower().split(','):
        bounds = [str(_CRON_DAYS[item]) if item in _CRON_DAYS else item for item in part.split('-')]
        if len(bounds) == 1:
            bounds = bounds * 2
        if len(bounds) != 2:
            raise CronScheduleRefused(f"The cron day field '{field}' is not supported.")
        first, last = _cron_number(bounds[0], 0, 7), _cron_number(bounds[1], 0, 7)
        if first > last:
            raise CronScheduleRefused(f"The cron day field '{field}' is not supported.")
        days.update((day - 1) % 7 for day in range(first, last + 1))
    return sorted(days)


def _cron(fields):
    """A calendar spec for a five-field cron line the host's daily window can express exactly."""
    minute, hour, month_day, month, weekday = fields
    if month_day != '*' or month != '*':
        raise CronScheduleRefused('A cron line must use * for the day of the month and the month.')
    days = _cron_days(weekday)
    step = None
    if minute == '*' or minute.startswith('*/'):
        step = 1 if minute == '*' else _cron_number(minute[2:], 1, 59)
        first_minute = 0
    else:
        first_minute = _cron_number(minute, 0, 59)
    if hour.isdigit():
        hours = (_cron_number(hour, 0, 23),) * 2
        hour_step = None
    elif hour == '*' or re.fullmatch(r'\d{1,2}-\d{1,2}', hour):
        hours = (0, 23) if hour == '*' else tuple(_cron_number(item, 0, 23) for item in hour.split('-'))
        hour_step = 1
    elif stepped := re.fullmatch(r'(\*|\d{1,2}-\d{1,2})/(\d{1,2})', hour):
        # '*/6' or '7-17/2': every Nth hour from the first hour of the range through its last.
        hour_step = _cron_number(stepped[2], 1, 23)
        first, last = (0, 23) if stepped[1] == '*' else (_cron_number(item, 0, 23) for item in stepped[1].split('-'))
        if first > last:
            raise CronScheduleRefused(f"The cron hour field '{hour}' is not supported.")
        hours = (first, last - (last - first) % hour_step)
    else:
        raise CronScheduleRefused(f"The cron hour field '{hour}' is not supported.")
    if hours[0] > hours[1]:
        raise CronScheduleRefused(f"The cron hour field '{hour}' is not supported.")
    if step is not None:
        # Minute steps restart each hour; the host's daily window repeats them
        # exactly within one hour, or across whole hours when the step divides 60.
        if hour_step not in (None, 1) or hour_step == 1 and 60 % step:
            raise CronScheduleRefused(f"The cron minute step '{minute}' is not supported with this hour field.")
        return _calendar(days, (hours[0], 0), (hours[1], 59 - 59 % step), step * 60)
    if hour_step is None:
        return _calendar(days, (hours[0], first_minute), (hours[0], first_minute))
    return _calendar(days, (hours[0], first_minute), (hours[1], first_minute), hour_step * 3600)


def cron_schedule_spec(text):
    """Map a Hermes `cronjob_manage` schedule onto the host's schedule spec.

    The result has `every` (seconds) for a plain repeat, `due` (seconds from
    now, or the timestamp text) for one run, or `calendar` without its zone
    for a day and time rule; the content service gives a calendar the
    person's zone. The host's schedule bounds still apply when it is recorded."""
    if not isinstance(text, str) or not text.strip() or len(text) > 120:
        raise CronScheduleRefused('Give schedule as text. ' + SCHEDULE_FORMS)
    text = ' '.join(text.split())
    lower = text.lower()
    repeat = lower.startswith('every ')
    rest = text[6:].strip() if repeat else lower
    natural = _natural(rest)
    if natural is not None:
        return natural
    if repeat:
        seconds = _duration(rest)
        if seconds is None:
            raise CronScheduleRefused(f"The schedule '{text}' is not supported. " + SCHEDULE_FORMS)
        return {'every': seconds}
    fields = text.split()
    if len(fields) == 5 and all(re.fullmatch(r'[A-Za-z\d*,/-]+', field) for field in fields):
        return _cron(fields)
    if re.match(r'\d{4}-\d{2}-\d{2}', text):
        return {'due': text}
    if lower.startswith('in '):
        seconds = _duration(text[3:])
        if seconds is None:
            raise CronScheduleRefused(f"The delay '{text[3:]}' is not supported; use for example 'in 30m' or 'in 2h'.")
        return {'due': seconds}
    seconds = _duration(text)
    if seconds is None:
        raise CronScheduleRefused(f"The schedule '{text}' is not supported. " + SCHEDULE_FORMS)
    return {'every': seconds}


def _refused(message):
    return {'success': False, 'error': message}


class CronjobToolExecutor:
    """Hermes's `cronjob_manage` on the host schedule store, through the same
    run-bound content effects as `schedule.propose`, `schedule.list`,
    `schedule.cancel` and `schedule.check`: the routine belongs to the run's owner, bot and
    conversation from the grant, never to a model-supplied name."""

    def __init__(self, content):
        if not callable(content):
            raise ProviderDenied('Schedule tool content effect unavailable.')
        self.content = content

    def execute(self, grant, request, call):
        try:
            name, arguments = call['name'], call['arguments']
        except (KeyError, TypeError) as exc:
            raise ProviderDenied('Schedule tool binding denied.') from exc
        if name != CRONJOB_TOOL or not isinstance(arguments, dict):
            raise ProviderDenied('Unknown schedule tool.')
        result = self._run(grant, arguments)
        encoded = json.dumps(result, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        if len(encoded.encode('utf-8')) > RESULT_LIMIT:
            raise ProviderDenied('Schedule tool result too large.')
        return encoded

    def _run(self, grant, arguments):
        action = arguments.get('action')
        if action in CRONJOB_OWNER_ACTIONS or action == 'update' and set(arguments) - CRONJOB_UPDATE_FIELDS:
            return _refused(f"The platform does not take action '{action}'. Only the user can pause, resume or "
                            "edit a routine, on the Routines page, and the platform starts each run itself. To "
                            "change a routine, tell the user, or remove it and create a new one if they ask.")
        allowed = {'create': set(CRONJOB_PROPERTIES), 'update': CRONJOB_UPDATE_FIELDS,
                   'remove': {'action', 'job_id'}}.get(action, {'action'})
        required = {'create': {'action', 'prompt', 'schedule'}, 'update': {'action', 'job_id', 'check'},
                    'remove': {'action', 'job_id'}}.get(action, {'action'})
        missing = sorted(required - set(arguments))
        foreign = sorted(set(arguments) - allowed)
        if action not in CRONJOB_ACTIONS or missing or foreign:
            # Nothing has run; the model reads the field names, never a value (iteration 515).
            return {'success': False, 'error': 'invalid-arguments', 'missing': missing,
                    'not_taken': [field[:64] for field in foreign[:16]],
                    'accepted': sorted(allowed), 'actions': list(CRONJOB_ACTIONS)}
        if action == 'list':
            return _fitting([self._job(item) for item in self.content(grant, 'schedule.list')], _jobs)
        if action in ('update', 'remove') and not isinstance(arguments['job_id'], str):
            return _refused('Give job_id as the text id from create or list.')
        try:
            check = _check(arguments)
        except CronScheduleRefused as exc:
            return _refused(str(exc))
        if action == 'update':
            result = self.content(grant, 'schedule.check', schedule=arguments['job_id'], check=check)
            if isinstance(result, dict) and 'refused' in result:
                return _refused(result['refused'])
            return {'success': True, 'updated_job': self._job(result)}  # Only ``create`` answers with a new job_id.
        if action == 'remove':
            result = self.content(grant, 'schedule.cancel', schedule=arguments['job_id'])
            if isinstance(result, dict) and 'refused' in result:
                return _refused(result['refused'])
            return {'success': True, 'removed_job': {'job_id': arguments['job_id']}}
        try:
            spec = cron_schedule_spec(arguments['schedule'])
        except CronScheduleRefused as exc:
            return _refused(str(exc))
        spec['prompt'] = arguments['prompt']
        if 'timezone' in arguments:
            if 'calendar' not in spec:
                return _refused('Give timezone only with a day, time or cron schedule; give a '
                                'timestamp with its offset instead.')
            spec['calendar']['timezone'] = arguments['timezone']
        for key in ('name', 'until', 'room', 'preload_tools'):
            if key in arguments:
                spec[key] = arguments[key]
        if check is not None:
            spec['check'] = check
        result = self.content(grant, 'schedule.propose', spec=spec)
        if isinstance(result, dict) and 'refused' in result:
            return _refused(result['refused'])
        return {'success': True, **self._job(result)}

    @staticmethod
    def _job(item):
        """A host routine view under Hermes's `job_id` name."""
        if not isinstance(item, dict):
            raise ProviderDenied('Invalid schedule tool result.')
        return {('job_id' if key == 'id' else key): value for key, value in item.items()}


def _fitting(items, shape):
    """`shape(items, note)` within RESULT_LIMIT. Eight routines with long prompts do not fit, so
    the prompts are shortened, then left out, before the list is refused (an install, 2026-11-25)."""
    fits = isinstance(items, list) and all(isinstance(item, dict) for item in items)
    for limit in (None, LIST_PROMPT, 0) if fits else (None,):
        shown = items if limit is None else [
            {key: value[:limit] if key == 'prompt' and isinstance(value, str) else value
             for key, value in item.items() if limit or key != 'prompt'} for item in items]
        note = (None if limit is None else f'Each prompt is shortened to its first {limit} characters.' if limit
                else 'Prompts are left out because the list is too long.')
        result = shape(shown, note)
        if len(json.dumps(result, sort_keys=True, separators=(',', ':'),
                          ensure_ascii=False).encode('utf-8')) <= RESULT_LIMIT:
            return result
    raise ProviderDenied('Schedule tool result too large.')


def _jobs(jobs, note):
    return {'success': True, 'count': len(jobs), 'jobs': jobs, **({'note': note} if note else {})}


def cronjob_host_tools(executor):
    """ADR 0230 slice 8: the private turn's one schedule tool, reviewed automation, guest-called."""
    if not isinstance(executor, CronjobToolExecutor):
        raise ProviderDenied('Schedule tool executor unavailable.')
    declaration = _declaration(CRONJOB_TOOL, {'description': CRONJOB_DESCRIPTION,
                                              'properties': CRONJOB_PROPERTIES, 'required': ['action']})
    return {CRONJOB_TOOL: {'declaration': declaration, 'execute': executor.execute,
                           'action_class': 'automation', 'execution': 'guest-called'}}
