"""Session adapters for the closed ADR 0208 announcement interface."""
import json
from secrets import compare_digest
from datetime import timedelta
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from . import announcements as service
from .models import Announcement
from .people import display_name
from .views import selected


def _same_context(value, expected):
    return type(value) is str and compare_digest(value.encode(), expected.encode())


def _uuid(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise Http404 from None


@never_cache
@require_GET
def active(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'signed-out'}, status=401)
    if request.GET:
        return JsonResponse({'error': 'Audience selectors are not accepted.'}, status=400)
    member = selected(request)
    # The session supplies authority. A stale tab can only fail this binding.
    if member is None:
        raise Http404
    if not _same_context(request.headers.get('X-Announcement-Context', ''), service.owner_context(member=member)):
        return JsonResponse({'error': 'Company context changed. Reload this page.'}, status=409)
    return JsonResponse(service.feed(member))


@never_cache
@require_POST
def dismiss(request):
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'signed-out'}, status=401)
    try:
        data = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        data = None
    if (type(data) is not dict or set(data) != {'id', 'revision', 'context'} or type(data.get('context')) is not str or
            type(data['revision']) is not int or data['revision'] < 1):
        return JsonResponse({'error': 'Invalid dismissal.'}, status=400)
    member = selected(request)
    if member is None:
        raise Http404
    if not _same_context(data['context'], service.owner_context(member=member)):
        return JsonResponse({'error': 'Company context changed. Reload this page.'}, status=409)
    try:
        service.dismiss(member, _uuid(data['id']), data['revision'])
    except ValidationError as exc:
        return JsonResponse({'error': ' '.join(exc.messages)}, status=409)
    return JsonResponse({'dismissed': True})


class CompanyPage:
    """The Announcements page of a company member. :func:`_manage` reads these members of a page."""
    template = 'tenancy/announcements.html'

    def __init__(self, member):
        self.member, self.company, self.binding = member, member.organization_id, 'member:' + str(member.pk)

    def change(self, **values):
        return service.change(member=self.member, **values)

    def words(self, request):
        # Viewer times in the list keep the member's zone.
        return {'scope_label': 'Company announcement', 'audience': self.member.organization.name,
                'home_url': reverse('home'), 'viewer_zone': timezone.get_current_timezone_name()}

    def context(self, request):
        return {}


def _manage(request, page):
    if set(request.GET) - {'edit', 'page'}:
        return JsonResponse({'error': 'Unknown announcement selectors.'}, status=400)
    company = page.company
    context_key = service.bound(page.binding)
    if request.method == 'POST' and not _same_context(request.POST.get('context', ''), context_key):
        return JsonResponse({'error': 'Announcement context changed. Reload this page.'}, status=409)
    rows = Announcement.objects.filter(organization_id=company).order_by('-created_at')
    target = request.POST.get('id') if request.method == 'POST' else request.GET.get('edit')
    editing = None
    if target:
        editing = rows.filter(pk=_uuid(target)).first()
        if editing is None:
            raise Http404
    initial = ({name: getattr(editing, name) for name in service.FIELDS} if editing else
               {'importance': 10, 'repeat_hours': 0, 'starts_at': timezone.now().replace(second=0, microsecond=0),
                'ends_at': (timezone.now() + timedelta(hours=1)).replace(second=0, microsecond=0)})
    form = service.AnnouncementForm(request.POST or None, initial=initial)
    error = preview = None
    status = 200
    if request.method == 'POST':
        allowed = set(service.FIELDS) | {'csrfmiddlewaretoken', 'action', 'id', 'revision', 'reason', 'context'}
        if set(request.POST) - allowed:
            return JsonResponse({'error': 'Unknown announcement fields.'}, status=400)
        action = request.POST.get('action')
        if action == 'preview':
            if form.is_valid():
                preview = form.cleaned_data
            else:
                status = 400
        else:
            try:
                revision = int(request.POST.get('revision', '0'))
                page.change(action=action,
                    reason=request.POST.get('reason'), notice_id=editing.pk if editing else None,
                    expected_revision=revision, values=request.POST)
            except (ValidationError, ValueError) as exc:
                error = ' '.join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
                status = 400
            else:
                return redirect(request.path)
    now = timezone.now()
    listed = Paginator(rows, 25).get_page(request.GET.get('page'))
    records = [{'notice': row, 'state': service.state(row, now),
                'can_edit': row.cancelled_at is None and (not row.published or row.ends_at > now),
                'can_end': row.published and not row.cancelled_at and row.starts_at < now < row.ends_at}
               for row in listed]
    words = page.words(request)
    context = {'form': form, 'editing': editing, 'records': records, 'error': error, 'preview': preview,
               'scope_label': words['scope_label'], 'audience': words['audience'],
               'title': 'Announcements', 'home_url': words['home_url'],
               'page': listed, 'expected_revision': request.POST.get('revision') if request.method == 'POST' else editing.revision if editing else None,
               'preview_importance': service.IMPORTANCE.get(preview['importance']) if preview else None,
               'preview_issuer': display_name(request.user), 'announcement_context': context_key}
    context = {**page.context(request), **context}
    context['viewer_zone'] = words['viewer_zone']
    return render(request, page.template, context, status=status)


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def company_manage(request):
    return _manage(request, CompanyPage(service.manager(selected(request))))
