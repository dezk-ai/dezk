"""ADR 0080 amendment 2026-10-24: the Connectors page web search card's actions.

Each action answers like the other connector actions, with the result and a
fresh catalog. The services in `tenancy.web_search` authorize every change.
"""
from django.contrib.auth.decorators import login_required
from django.views.decorators.debug import sensitive_post_parameters
from django.core.exceptions import ValidationError
from django.http import Http404
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST

from workspaces.firecracker import ProviderDenied
from . import web_search
from .capability_contract import Capability as C
from .views import _connector_answer, _connector_result, selected

LABEL = 'web-search'
UNAVAILABLE = 'The key could not be saved right now. Nothing was changed. Try again later.'


def _member(request):
    member = selected(request)
    if member is None or not member.has_capability(C.CATALOG) or not web_search.available():
        raise Http404
    return member


def _provider(request):
    """The posted provider, or None so the service keeps the saved provider."""
    value = request.POST.get('provider', '')
    return value or None


def _done(request, member, text, ok):
    provider = _provider(request) or web_search.selected_provider(member.organization_id)
    name = web_search.PROVIDER_LABELS.get(provider, 'Web search')
    _connector_result(request, LABEL, f'{name}: {text}', ok=ok)
    request.session['settings_tab'] = 'connectors'
    return _connector_answer(request, member)


@never_cache
@require_POST
@login_required
@sensitive_post_parameters('api_key')
def save(request):
    member = _member(request)
    audience = 'everyone' if request.POST.get('audience', 'everyone') == 'everyone' else request.POST.getlist('teams')
    try:
        if request.POST.get('api_key', '').strip():
            raise ValidationError('Use Test and save with the key field. An Off save accepts no key.')
        row = web_search.save_settings(member, enabled=request.POST.get('enabled') == 'on', audience=audience,
                                       daily_cap=request.POST.get('daily_cap', ''), provider=_provider(request))
    except (ProviderDenied, OSError):
        return _done(request, member, UNAVAILABLE, False)
    except ValidationError as exc:
        return _done(request, member, '; '.join(exc.messages), False)
    state = 'on' if row.enabled else 'off'
    return _done(request, member, f'Saved web search: {state}, at most {row.daily_cap} searches a day. '
                                  'Agents use it from their next reply.', True)


@never_cache
@require_POST
@login_required
@sensitive_post_parameters('api_key')
def key(request):
    member = _member(request)
    try:
        _record, retired = web_search.register_key(member, request.POST.get('api_key', ''),
                                                   provider=_provider(request), enabled=request.POST.get('enabled') == 'on',
                                                   audience=('everyone' if request.POST.get('audience', 'everyone') == 'everyone'
                                                             else request.POST.getlist('teams')),
                                                   daily_cap=request.POST.get('daily_cap', ''))
    except ValidationError as exc:
        return _done(request, member, '; '.join(exc.messages), False)
    except (ProviderDenied, OSError):
        return _done(request, member, UNAVAILABLE, False)
    text = 'The provider accepted the key and turned web search on. The key is saved and never shown again.'
    if not retired:
        text += ' The previous key is no longer used; its removal is retried at the next key change.'
    return _done(request, member, text, True)


@never_cache
@require_POST
@login_required
def remove_key(request):
    member = _member(request)
    try:
        retired = web_search.remove_key(member, provider=_provider(request))
    except ValidationError as exc:
        return _done(request, member, '; '.join(exc.messages), False)
    except (ProviderDenied, OSError):
        return _done(request, member, 'The key could not be removed right now. Try again later.', False)
    text = 'Removed the web search key and turned web search off.'
    if not retired:
        text += ' Its removal is retried at the next key change.'
    return _done(request, member, text, True)


@never_cache
@require_POST
@login_required
def test_key(request):
    member = _member(request)
    try:
        report = web_search.test_saved_key(member, provider=_provider(request), enabled=request.POST.get('enabled') == 'on')
    except ValidationError as exc:
        return _done(request, member, '; '.join(exc.messages) + ' Nothing was changed.', False)
    except (ProviderDenied, OSError):
        return _done(request, member, 'Dezk could not run the key test right now. '
                                      'Nothing was changed. Try again in a few minutes.', False)
    provider = _provider(request) or web_search.selected_provider(member.organization_id)
    text, ok = key_test_text(report, keyless=provider in web_search.KEYLESS)
    return _done(request, member, text, ok)


def _seconds(ms):
    return f'{ms / 1000:.1f} s'


# What a page read means for an admin, by the closed outcome.
READ_PAGE = {
    'empty': ('The provider answered but could not read that page. Agents can still search.', True),
    'throttled': ('The page read was not tried because the daily limit is reached.', False),
    'credential-expired': ('The provider refused the key for reading pages. Check the key and its plan.', False),
    'denied': ('Reading pages was refused. Try again later.', False),
    'provider-failed': ('The provider did not answer the page read. Try again later.', False),
    'unknown': ('The page read result was lost. Try again later.', False),
}


def key_test_text(report, keyless=False):
    """The key test in plain words: the search, the page read, the times and today's use.
    A keyless provider (SearXNG) has no key to accept."""
    search, extract = report['search'], report['extract']
    answered = 'The instance answered' if keyless else 'The provider accepted the key'
    if search['results']:
        parts, ok = [f'Search worked in {_seconds(search["ms"])}. First result: {search["url"]} .'], True
    else:
        parts, ok = [f'{answered} in {_seconds(search["ms"])}, but the test search found no result.'], True
    if extract is None:
        if search['results']:
            parts.append('This provider does not read pages, so agents get search results only.')
    elif extract['outcome'] == 'read':
        title = f' “{extract["title"]}”' if extract['title'] else ''
        parts.append(f'Reading the page{title} worked in {_seconds(extract["ms"])}.')
    else:
        sentence, fine = READ_PAGE[extract['outcome']]
        parts.append(sentence)
        ok = ok and fine
    left = max(0, report['cap'] - report['used'])
    parts.append(f'Today: {report["used"]} of {report["cap"]} searches used, {left} left. Nothing was changed.')
    return ' '.join(parts), ok
