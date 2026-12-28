"""A routine's optional check: does a due run have anything new to look at? (ADR 0042, amendment of 2026-12-28)

The host answers from its own content database, with no model call and no code of a model or a member.
There is one kind, ``new-messages``: something new where the routine runs. For a private routine that is a message
of the member in its conversation, and for a room routine a post in its room.
``ScheduleStore`` and ``RoomStore`` make the two reads. This module holds the rules that both share.

The state is one JSON text in the routine's row, or NULL for a routine with no check, which runs at each due time.
It holds the last run's place and position (``seen``), never content.
Any doubt runs the routine: no run to compare with, a last run that did not complete, or a check that this version
cannot make.
"""
import json

from .errors import ProviderDenied

NEW_MESSAGES = 'new-messages'
DAY = 86400
# The longest time without a run. The default is the first span that is longer than the time between two runs.
SPANS = (DAY, 7 * DAY, 30 * DAY)
# So many runs in sequence with a check that could not be made tell the member.
BROKEN_RUNS = 3
BROKEN = 'The check before each run does not work: "{label}". The routine runs every time without it. {then}'


def checked_check(value, every, rule=None):
    """The check of a routine spec, or None for no check. ``rule`` is its calendar rule, or None."""
    from .schedule_store import ScheduleRefused
    if value is None:
        return None
    if every is None:
        raise ScheduleRefused('Only a repeating routine can have a check; omit check for a one-time run.', 'check',
                              'Only a repeating routine can have a check.')
    if type(value) is not dict or not {'kind'} <= set(value) <= {'kind', 'max_seconds'} or value['kind'] != NEW_MESSAGES:
        raise ScheduleRefused(f"Give check as '{NEW_MESSAGES}', or omit it.", 'check', 'Choose a check from the list.')
    span = value.get('max_seconds')
    if span is None:
        span = default_span(every, rule)
    if type(span) is not int or not _interval(every, rule) < span <= SPANS[-1]:
        raise ScheduleRefused('The longest time without a run must be longer than the time between two runs of the '
                              f'routine, and at most {SPANS[-1] // 3600} hours.', 'check',
                              'Choose a time that is longer than the time between two runs, or no check.')
    return {'kind': NEW_MESSAGES, 'max_seconds': span}


def _interval(every, rule):
    """The time between two runs. A calendar rule with one time a day can leave days out."""
    if rule is None or rule['start_local'] != rule['end_local']:
        return every
    days = sorted(rule['weekdays'])
    return DAY * max((later - day) % 7 or 7 for day, later in zip(days, days[1:] + days[:1], strict=True))


def default_span(every, rule=None):
    return next((span for span in SPANS if span > _interval(every, rule)), SPANS[-1])


def kept_check(text, every, rule=None):
    """The stored check of a routine that gets a new schedule, with a span that fits it."""
    if text is None or every is None:
        return None
    check = {key: json.loads(text)[key] for key in ('kind', 'max_seconds')}
    return check if check['max_seconds'] > _interval(every, rule) else {**check, 'max_seconds': default_span(every, rule)}


def new_state(check):
    """The stored text of a check that has no run to compare with yet."""
    return None if check is None else json.dumps(check, sort_keys=True)


def nothing_new(text, *, place, following, completed, changed):
    """Whether a due run can be skipped. ``following`` is the next due time: a run whose next chance is later than the
    chosen span is not skipped. ``completed()`` says whether the last run completed, and ``changed(seen)`` whether
    something is new after it. It raises for a check that this version cannot make."""
    state = json.loads(text)
    if state['kind'] != NEW_MESSAGES:
        raise ProviderDenied('Unknown routine check.')
    return (state.get('place') == place and state.get('seen') is not None
            and following <= state['ran'] + state['max_seconds'] and completed() and not changed(state['seen']))


def skipped(text, now):
    state = json.loads(text)
    return json.dumps({**state, 'checked': now, 'skipped': state.get('skipped', 0) + 1}, sort_keys=True)


def ran(text, *, place, seen, now, broken):
    """(the state after an accepted run, whether to tell the member now that the check does not work)."""
    state = json.loads(text)
    broken = state.get('broken', 0) + 1 if broken else 0
    state = {key: value for key, value in state.items() if key not in ('checked', 'skipped', 'broken')}
    return (json.dumps({**state, 'place': place, 'seen': seen, 'ran': now, **({'broken': broken} if broken else {})},
                       sort_keys=True), broken == BROKEN_RUNS)


def check_view(text):
    """What a routine list shows of the check, as a dict to merge: empty for a routine with none."""
    from .schedule_store import rfc3339
    if text is None:
        return {}
    state = json.loads(text)
    return {'check': {'kind': state['kind'], 'max_seconds': state['max_seconds'],
                      **({'checked': rfc3339(state['checked']), 'skipped': state['skipped']} if 'skipped' in state else {}),
                      **({'failing': True} if state.get('broken', 0) >= BROKEN_RUNS else {})}}
