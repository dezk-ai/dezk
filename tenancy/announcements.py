"""ADR 0208 announcement application guards and company writes.

Each write has an owner (:class:`Owner`) that a trusted adapter resolves; :func:`change` resolves a company member.
"""
from dataclasses import dataclass
from datetime import timedelta, timezone as datetime_timezone
from uuid import uuid4

from django import forms
from django.core.exceptions import ValidationError
from django.core.signing import Signer
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone

from .announcement_contract import AnnouncementFeed
from .capability_contract import Capability as C
from .capabilities import current_member
from .authority_write_hooks import routed_write
from .models import Announcement, AnnouncementChange, AnnouncementDismissal, Organization
from .people import display_name
from .audit_sink import reserve_then_record

IMPORTANCE = {10: 'Information', 20: 'Important', 30: 'Critical'}
REPEATS = ((0, 'Never'), (24, 'Every 24 hours'), (168, 'Every seven days'))
FIELDS = ('title', 'message', 'importance', 'starts_at', 'ends_at', 'popup', 'repeat_hours')


@dataclass(frozen=True)
class Owner:
    """The owner of one announcement write: its company (None for unowned), the shown issuer, and the member or
    external actor label of the change row."""
    company: object
    issuer: str
    member: object = None
    external_actor: str = ''


def _checked_reason(reason):
    """The reason of an announcement write: 1 to 500 characters after the spaces at its ends. A refusal is a form
    error of the page that wrote it (``ValidationError``)."""
    reason = (reason or '').strip()
    if not reason or len(reason) > 500:
        raise ValidationError('A reason of 1 to 500 characters is required.')
    return reason


def bound(binding):
    """A display/action consistency binding, never an authority principal."""
    return Signer(salt='announcements.ui-owner').sign_object(binding)


def owner_context(*, member):
    if member is None:
        raise Http404
    return bound('member:' + str(member.pk))


class UTCDateTimeField(forms.DateTimeField):
    def to_python(self, value):
        with timezone.override(datetime_timezone.utc):
            return super().to_python(value)

    def prepare_value(self, value):
        with timezone.override(datetime_timezone.utc):
            return super().prepare_value(value)


class AnnouncementForm(forms.Form):
    title = forms.CharField(max_length=120)
    message = forms.CharField(max_length=4000, widget=forms.Textarea(attrs={'rows': 5}))
    importance = forms.TypedChoiceField(choices=IMPORTANCE.items(), coerce=int)
    starts_at = UTCDateTimeField(label='Start (UTC)', widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'))
    ends_at = UTCDateTimeField(label='End (UTC)', widget=forms.DateTimeInput(attrs={'type': 'datetime-local'}, format='%Y-%m-%dT%H:%M'))
    popup = forms.BooleanField(required=False, label='Also show a popup')
    repeat_hours = forms.TypedChoiceField(choices=REPEATS, coerce=int, label='Repeat popup after dismissal')
    reason = forms.CharField(max_length=500)

    def clean(self):
        data = super().clean()
        if data.get('starts_at') and data.get('ends_at') and data['ends_at'] <= data['starts_at']:
            raise ValidationError('End must be later than start.')
        if not data.get('popup'):
            data['repeat_hours'] = 0
        return data


def manager(member):
    member = current_member(member)
    if member is None or not member.has_capability(C.PEOPLE):
        raise Http404
    return member


def snapshot(row):
    site = None if row.organization_id else feed_rows()
    return {**{name: getattr(row, name) for name in ('title', 'message', 'importance', 'popup', 'repeat_hours', 'published', 'revision', 'issuer')},
            'starts_at': row.starts_at.isoformat(), 'ends_at': row.ends_at.isoformat(),
            'cancelled_at': row.cancelled_at.isoformat() if row.cancelled_at else None,
            'audience': str(row.organization_id) if row.organization_id else ('' if site is None else site.scope)}


def state(row, now=None):
    now = now or timezone.now()
    if row.cancelled_at:
        return 'Cancelled'
    if not row.published:
        return 'Draft'
    if row.ends_at <= now:
        return 'Ended'
    return 'Upcoming' if row.starts_at > now else 'Active'


def _member_owner(member):
    member = manager(member)
    Organization.objects.select_for_update().get(pk=member.organization_id)
    member = manager(member)
    return Owner(company=member.organization_id, issuer=display_name(member.user), member=member)


def change(*, action, reason, member, **values):
    """A company member's announcement write (:func:`write`)."""
    if member is None:
        raise Http404
    return write(owner=lambda: _member_owner(member), action=action, reason=reason, **values)


@routed_write
def write(*, owner, action, reason, notice_id=None, expected_revision=None, values=None, now=None):
    """Write one announcement. ``owner`` is called in the transaction and gives its :class:`Owner`."""
    from .audit_sink import composed, records
    composer = records()
    now = now or timezone.now()
    with transaction.atomic():
        owner = owner()
        company, issuer = owner.company, owner.issuer
        reason = _checked_reason(reason)
        if action not in ('draft', 'schedule', 'edit', 'cancel', 'end'):
            raise ValidationError('Unknown announcement action.')
        row = None
        if notice_id is not None:
            row = Announcement.objects.select_for_update().filter(pk=notice_id, organization_id=company).first()
            if row is None:
                raise Http404
            if row.revision != expected_revision:
                raise ValidationError('This announcement changed. Reload it before saving.')
            if row.cancelled_at or (row.published and row.ends_at <= now):
                raise ValidationError('An ended or cancelled announcement cannot be changed.')
        elif action not in ('draft', 'schedule'):
            raise ValidationError('Choose an announcement.')
        previous = snapshot(row) if row else {}
        row = row or Announcement(id=uuid4(), organization_id=company)
        if action in ('draft', 'schedule', 'edit'):
            form = AnnouncementForm({**{name: (values or {}).get(name) for name in FIELDS}, 'reason': reason})
            if not form.is_valid():
                raise ValidationError(form.errors.as_text())
            data = form.cleaned_data
            if data['ends_at'] <= now:
                raise ValidationError('End must be in the future.')
            for name in FIELDS:
                setattr(row, name, data[name])
            if action == 'schedule':
                row.published = True
            elif action == 'draft' and row.published:
                raise ValidationError('A published announcement cannot become a draft.')
        elif action == 'cancel':
            row.cancelled_at = now
        elif action == 'end':
            if not row.published or row.starts_at >= now:
                raise ValidationError('Only an active announcement can end early.')
            row.ends_at = now
        row.issuer = issuer[:200]
        row.revision = previous.get('revision', 0) + 1
        reserve_then_record(composed('announcement', {
            'company': None if company is None else str(company),
            'member': None if owner.member is None else str(owner.member.pk),
            'external_actor': owner.external_actor, 'action': action, 'announcement': str(row.pk),
            'revision': row.revision}, composer))
        row.save()
        AnnouncementChange.objects.create(announcement=row, organization_id=company, actor=owner.member,
            operator=owner.external_actor, action=action, reason=reason, previous=previous, current=snapshot(row))
        return row


def feed_rows():
    """The extension part that adds announcements without a company to each member's feed, or None in the open edition."""
    from workspaces.extensions import provided
    return provided('unowned_announcements')


def visible(member):
    member = current_member(member)
    if member is None:
        raise Http404
    rows, site = Q(organization_id=member.organization_id), feed_rows()
    return Announcement.objects.filter(rows if site is None else site.rows | rows)


def feed(member, *, now=None) -> AnnouncementFeed:
    now = now or timezone.now()
    site = feed_rows()
    candidates = visible(member).filter(published=True, cancelled_at__isnull=True, ends_at__gt=now)
    rows = list(candidates.filter(starts_at__lte=now))
    rows.sort(key=lambda row: (-row.importance, row.organization_id is not None, row.starts_at, str(row.pk)))
    dismissed = {row.announcement_id: row for row in AnnouncementDismissal.objects.filter(membership=member, announcement__in=rows)}
    items = []
    for row in rows:
        dismissal = dismissed.get(row.pk)
        due = row.popup and (dismissal is None or dismissal.revision != row.revision or
            (row.repeat_hours > 0 and dismissal.dismissed_at + timedelta(hours=row.repeat_hours) <= now))
        items.append({'id': str(row.pk), 'revision': row.revision, 'title': row.title, 'message': row.message,
            'scope': 'company' if row.organization_id else site.scope, 'issuer': row.issuer,
            'importance': IMPORTANCE[row.importance], 'starts_at': row.starts_at.isoformat(),
            'ends_at': row.ends_at.isoformat(), 'popup_due': bool(due)})
    next_start = candidates.filter(starts_at__gt=now).order_by('starts_at').values_list('starts_at', flat=True).first()
    boundaries = [row.ends_at for row in rows] + ([next_start] if next_start else [])
    # Owner decision, 2026-10-29: a new banner can wait a minute, and with notices
    # (ADR 0225) the page bounds this by its own 60 s or 10-minute timer; known boundaries are read on time.
    delay = min([600.0] + [max(1.0, (end - now).total_seconds()) for end in boundaries])
    return {'server_now': now.isoformat(), 'poll_after_seconds': delay, 'announcements': items}


@routed_write
def dismiss(member, notice_id, revision, *, now=None):
    now = now or timezone.now()
    with transaction.atomic():
        row = visible(member).select_for_update().filter(pk=notice_id, published=True,
            cancelled_at__isnull=True, starts_at__lte=now, ends_at__gt=now).first()
        if row is None:
            raise Http404
        if row.revision != revision:
            raise ValidationError('This announcement changed. Read its new revision.')
        # A retry of an exact dismissal does not postpone the repeat time.
        previous = AnnouncementDismissal.objects.filter(announcement=row, membership=member).first()
        if previous and previous.revision == revision and (not row.repeat_hours or
                previous.dismissed_at + timedelta(hours=row.repeat_hours) > now):
            return
        AnnouncementDismissal.objects.update_or_create(announcement=row, membership=member,
            defaults={'revision': revision, 'dismissed_at': now})
