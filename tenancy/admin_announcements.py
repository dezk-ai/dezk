"""ADR 0155 amendment 2026-10-23: company announcements in the Admin assistant.

The read and the four proposals use the ADR 0208 announcement service. A
read shows only the notices of the principal's own company. A proposal binds the notice and its
revision and changes nothing. Confirmation applies it through
`announcements.change`, the function that the Announcements page uses, so
validation and the change record are the
same. Every check here is an application guard in the control plane, not a
security boundary.
"""
from datetime import timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.db.models import Count, Q
from django.http import Http404

from .admin_commands import (
    IMPORTANCE as IMPORTANCE_KEYS, REPEAT, START_NOW, Action, AdminCommandError, Failure, Operation, Reason,
    announcement_utc, digest,
)
from .announcements import IMPORTANCE, REPEATS, AnnouncementForm, change, state
from .models import Announcement, AnnouncementChange
from .people import display_name

ROWS = 100
PREVIEW = 160
HISTORY = 10
REPEAT_LABELS = dict(REPEATS)
# A form field of the Announcements page as the field of the tool call.
FORM_FIELDS = {'title': 'title', 'message': 'message', 'importance': 'importance', 'starts_at': 'starts_at',
               'ends_at': 'ends_at', 'popup': 'popup', 'repeat_hours': 'repeat', 'reason': 'reason'}
CLOSED = 'An ended or cancelled announcement cannot be changed.'
# The owner (2026-10-23): a proposed start may be this far in the past, for the time the
# administrator takes to read the proposal; an earlier one is refused. "now" is never refused.
PAST_START = timedelta(minutes=5)
PAST_START_DETAIL = ('The start is in the past. To start the announcement when the administrator confirms, '
                     'use starts_at "now". Otherwise give a later start.')
STARTS_ON_CONFIRM = 'When you confirm'


# The state at confirmation, as the receipt and the proposal result say it.
PUBLICATIONS = {'Draft': 'announcement_draft', 'Upcoming': 'announcement_upcoming'}
OUTCOME_NOTES = {
    'Active': 'Active now. Members see it within about 15 seconds.',
    'Upcoming': 'Upcoming, not active yet. Members see it from its start: {start}.',
    'Draft': 'Saved as a draft. Members do not see a draft until it is scheduled.',
    'Cancelled': 'Cancelled. Members no longer see it.',
    'Ended': 'Ended. Members no longer see it.',
}


def _zone(member):
    from .assistant_routines import _member_zone
    return _member_zone(member)


def _iso(moment):
    return moment.astimezone(dt_timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _local(moment, zone):
    return moment.astimezone(ZoneInfo(zone)).strftime('%Y-%m-%dT%H:%M')


def _when(moment, zone):
    """A time in UTC and, for another zone, in that zone too."""
    text = f'{moment.astimezone(dt_timezone.utc):%Y-%m-%d %H:%M} UTC'
    if zone != 'UTC':
        text += f' ({moment.astimezone(ZoneInfo(zone)):%Y-%m-%d %H:%M} {zone})'
    return text


STATES = ('active', 'upcoming', 'draft', 'ended', 'cancelled')


def _state_filter(name, now):
    live = Q(cancelled_at__isnull=True, published=True)
    return {'cancelled': Q(cancelled_at__isnull=False),
            'draft': Q(cancelled_at__isnull=True, published=False),
            'ended': live & Q(ends_at__lte=now),
            'upcoming': live & Q(ends_at__gt=now, starts_at__gt=now),
            'active': live & Q(ends_at__gt=now, starts_at__lte=now)}[name]


def _audience(member):
    return f'Everyone in {member.organization.name}'


def _row(row, member, zone, now):
    text = row.message if len(row.message) <= PREVIEW else row.message[:PREVIEW - 1].rstrip() + '…'
    return {'announcement': str(row.pk), 'state': state(row, now).lower(), 'importance': IMPORTANCE[row.importance],
            'title': row.title, 'preview': text, 'starts_at': _iso(row.starts_at), 'ends_at': _iso(row.ends_at),
            'starts_local': _local(row.starts_at, zone), 'ends_local': _local(row.ends_at, zone), 'time_zone': zone,
            'audience': _audience(member), 'popup': row.popup, 'repeat': REPEAT_LABELS.get(row.repeat_hours, 'Never'),
            'revision': row.revision, 'issuer': row.issuer}


def _notice(member, target):
    """The company's own notice; another company's and a missing one answer alike."""
    row = Announcement.objects.filter(pk=target, organization_id=member.organization_id).first()
    if row is None:
        raise AdminCommandError(Failure.NOT_FOUND)
    return row


def read(member, call, now):
    """The company's notices, newest first, with a short preview of each
    text; or one notice in full with its latest changes."""
    zone = _zone(member)
    if call.operation is Operation.INSPECT:
        row = _notice(member, call.arguments['target'])
        changes = AnnouncementChange.objects.filter(announcement=row, organization_id=member.organization_id) \
            .select_related('actor__user').order_by('-created_at')[:HISTORY + 1]
        changes = list(changes)
        from .edition_text import text
        other_issuer = text('announcements.other_issuer')
        history = [{'at': _iso(item.created_at), 'action': item.action, 'reason': item.reason,
                    'by': display_name(item.actor.user) if item.actor else other_issuer}
                   for item in changes[:HISTORY]]
        value = {**_row(row, member, zone, now), 'message': row.message, 'history': history}
        value.pop('preview')
        if len(changes) > HISTORY:
            value['history_truncated'] = True
        return value
    rows = Announcement.objects.filter(organization_id=member.organization_id)
    if 'state' in call.arguments['filters']:
        rows = rows.filter(_state_filter(call.arguments['filters']['state'], now))
    rows = list(rows.order_by('-created_at', 'pk')[:ROWS + 1])
    # The owner (2026-10-23): the count in each state over all of the company's notices, so an
    # answer about active banners also sees the upcoming ones and the drafts.
    counts = Announcement.objects.filter(organization_id=member.organization_id).aggregate(
        **{name: Count('pk', filter=_state_filter(name, now)) for name in STATES})
    answer = {'time_zone': zone, 'now': _when(now, zone), 'counts': counts,
              'rows': [_row(row, member, zone, now) for row in rows[:ROWS]],
              'note': 'counts are over all of the company\'s announcements. An upcoming one is not shown to '
                      'members until its start. A draft is never shown. '
                      'Use inspect_record with the announcement identifier for the full text.'}
    if len(rows) > ROWS:
        answer['truncated'] = True
        answer['note'] = f'Only the newest {ROWS} announcements are listed. ' + answer['note']
    return answer


def _values(changes, now, base=None):
    """The Announcements page's form values for a call's changes, over a current notice's values.
    A start of "now", or a new start that is already past, is this time: the confirmation time when
    the proposal is applied."""
    values = dict(base or {})
    for field in ('title', 'message', 'popup'):
        if field in changes:
            values[field] = changes[field]
    if 'importance' in changes:
        values['importance'] = IMPORTANCE_KEYS[changes['importance']]
    if 'repeat' in changes:
        values['repeat_hours'] = REPEAT[changes['repeat']]
    for field in ('starts_at', 'ends_at'):
        if field in changes:
            values[field] = now if changes[field] == START_NOW else announcement_utc(changes[field],
                                                                                    changes['time_zone'])
    if 'starts_at' in changes and values['starts_at'] < now:
        values['starts_at'] = now
    if not values.get('popup'):
        if changes.get('repeat', 'never') != 'never':
            raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'A repeat needs a popup.', field='repeat',
                                    reason=Reason.CONFLICT)
        values['repeat_hours'] = 0
    return values


def _current(row):
    return {field: getattr(row, field) for field in ('title', 'message', 'importance', 'starts_at', 'ends_at',
                                                     'popup', 'repeat_hours')}


def _checked(values, now):
    """The same form and rule that the Announcements page applies, as a
    refusal with the field and a closed reason."""
    form = AnnouncementForm({**values, 'reason': 'checked'})
    if not form.is_valid():
        field = next(iter(form.errors))
        if field == '__all__':
            raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'End must be later than start.', field='ends_at',
                                    reason=Reason.CONFLICT)
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, field=FORM_FIELDS.get(field), reason=Reason.OPERATION_RULE)
    if values['ends_at'] <= now:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'End must be in the future.', field='ends_at',
                                reason=Reason.OUT_OF_RANGE)


def check_start(call, now):
    """Refuse a proposed start more than a few minutes in the past. Only a new
    proposal is checked; at confirmation a past start begins at that time."""
    changes = call.arguments.get('changes') or {}
    start = changes.get('starts_at')
    if start in (None, START_NOW):
        return
    if announcement_utc(start, changes['time_zone']) < now - PAST_START:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, PAST_START_DETAIL, field='starts_at',
                                reason=Reason.OUT_OF_RANGE)


def _shown(values, shown_state, zone, changes=None):
    starts_now = (changes or {}).get('starts_at') == START_NOW
    return {'state': shown_state, 'title': values['title'], 'message': values['message'],
            'importance': IMPORTANCE[values['importance']],
            'start': STARTS_ON_CONFIRM if starts_now else _when(values['starts_at'], zone),
            'end': _when(values['ends_at'], zone), 'popup': values['popup'],
            'repeat': REPEAT_LABELS.get(values['repeat_hours'], 'Never') if values['popup'] else 'Never'}


def _scheduled_state(values, now):
    return 'Upcoming' if values['starts_at'] > now else 'Active'


def _notice_preview(member, values):
    """The notice as members see it, for the confirmation page."""
    return {'title': values['title'], 'message': values['message'], 'importance': IMPORTANCE[values['importance']],
            'issuer': display_name(member.user), 'audience': _audience(member)}


def _open(row, now):
    if row.cancelled_at or (row.published and row.ends_at <= now):
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, CLOSED, field='announcement', reason=Reason.OPERATION_RULE)


def _edit_action(row, changes):
    if changes.get('schedule') and row.published:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'This announcement is already scheduled.',
                                field='schedule', reason=Reason.CONFLICT)
    return 'schedule' if changes.get('schedule') else 'edit'


def bind(member, call, now):
    """The state digest and preview of one announcement proposal."""
    from .admin_command_service import _expected
    action = Action(call.arguments['action'])
    changes = call.arguments['changes']
    zone = changes.get('time_zone') or _zone(member)
    if action is Action.CREATE_ANNOUNCEMENT:
        values = _values(changes, now)
        _checked(values, now)
        scheduled = changes['schedule']
        return digest({'announcement': None, 'company': str(member.organization_id)}), {
            'target': {'name': values['title']}, 'before': {},
            'after': _shown(values, _scheduled_state(values, now) if scheduled else 'Draft', zone, changes),
            'notice': _notice_preview(member, values), 'reason': changes['reason'],
            'warning': (f'{_audience(member)} sees this banner{" and a popup" if values["popup"] else ""} '
                        'from its start until its end.' if scheduled else ''),
            'consequence': ('Open apps show the banner within about 15 seconds of its start.' if scheduled else
                            'A draft is shown only on the Announcements page. Schedule it to show it to members.')}
    row = _notice(member, call.arguments['target'])
    _expected(row.revision, call)
    _open(row, now)
    current = _current(row)
    target = {'announcement': str(row.pk), 'name': row.title}
    bound = digest({'announcement': str(row.pk), 'revision': row.revision})
    before = _shown(current, state(row, now), zone)
    if action is Action.EDIT_ANNOUNCEMENT:
        name = _edit_action(row, changes)
        values = _values(changes, now, current)
        _checked(values, now)
        after_state = _scheduled_state(values, now) if (row.published or name == 'schedule') else 'Draft'
        return bound, {
            'target': target, 'before': before, 'after': _shown(values, after_state, zone, changes),
            'notice': _notice_preview(member, values), 'reason': changes['reason'],
            'warning': ('Members who dismissed the popup see it again after this change.'
                        if values['popup'] and after_state != 'Draft' else ''),
            'consequence': 'Open apps show the new revision within about 15 seconds.' if after_state != 'Draft'
            else 'A draft is shown only on the Announcements page.'}
    notice = _notice_preview(member, current)
    if action is Action.CANCEL_ANNOUNCEMENT:
        return bound, {
            'target': target, 'before': {'state': before['state']}, 'after': {'state': 'Cancelled'},
            'notice': notice, 'reason': changes['reason'],
            'warning': 'A cancelled announcement cannot be scheduled again.',
            'consequence': 'Members stop seeing it within about 15 seconds. The announcement and its history are kept.'}
    if not row.published or row.starts_at >= now:
        raise AdminCommandError(Failure.INVALID_ARGUMENTS, 'Only an active announcement can end early.',
                                field='announcement', reason=Reason.OPERATION_RULE)
    return bound, {
        'target': target, 'before': {'state': before['state'], 'end': before['end']},
        'after': {'state': 'Ended', 'end': 'When you confirm'}, 'notice': notice, 'reason': changes['reason'],
        'consequence': 'Members stop seeing it within about 15 seconds. The announcement and its history are kept.'}


def apply(member, proposal, now):
    """Apply one confirmed proposal through the Announcements page's function."""
    action = Action(proposal.action)
    arguments = proposal.arguments
    changes = arguments['changes']
    try:
        if action is Action.CREATE_ANNOUNCEMENT:
            row = change(member=member, action='schedule' if changes['schedule'] else 'draft', reason=changes['reason'],
                         values=_values(changes, now), now=now)
        else:
            row = _notice(member, arguments['target'])
            if action is Action.EDIT_ANNOUNCEMENT:
                name, values = _edit_action(row, changes), _values(changes, now, _current(row))
            else:
                name, values = ('cancel' if action is Action.CANCEL_ANNOUNCEMENT else 'end'), None
            row = change(member=member, action=name, reason=changes['reason'], notice_id=row.pk,
                         expected_revision=arguments['expected_revision'], values=values, now=now)
    except Http404:
        raise AdminCommandError(Failure.NOT_FOUND) from None
    shown = state(row, now)
    zone = _zone(member)
    # The owner (2026-10-23): the real state at confirmation, which the proposal result shows the model.
    return {'announcement': str(row.pk), 'saved_revision': row.revision, 'state': shown.lower(),
            'starts_at': _iso(row.starts_at), 'ends_at': _iso(row.ends_at),
            'start': _when(row.starts_at, zone), 'end': _when(row.ends_at, zone),
            'note': OUTCOME_NOTES.get(shown, '').format(start=_when(row.starts_at, zone)),
            'publication': PUBLICATIONS.get(shown, 'announcement')}
