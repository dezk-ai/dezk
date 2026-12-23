"""Member-owned presentation preferences; an application guard, not authority."""

import json
import re

from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from .views import selected


# ADR 0178: the closed colour schemes; Dark is the default, Light is its modern light counterpart, and Graphite remains available.
THEMES = ('dark', 'light', 'graphite', 'daylight', 'paper', 'sage', 'dusk', 'contrast')
# Owner, 2026-11-03: the Focus layout is retired, so the page has one wide layout. A page from
# before still sends 'focus'; it is accepted and saved as 'workspace', so no client breaks. A stored
# 'focus' needs no migration: the bootstrap and the page read every row as 'workspace'.
LAYOUT = 'workspace'
ACCEPTED_LAYOUTS = (LAYOUT, 'focus')


def text_preferences(member):
    """The member's text size and font style, or the defaults."""
    from .models import TextPreferences
    row = getattr(member, 'text_preferences', None) if member is not None else None
    if row is None or row.text_size not in TextPreferences.SIZES or row.font_style not in TextPreferences.FONTS:
        return TextPreferences.DEFAULT_SIZE, TextPreferences.DEFAULT_FONT
    return row.text_size, row.font_style


def interface_mode(member):
    """One member-owned presentation mode. A member without a choice starts in Simple (owner,
    2026-11-03); migration 0180 recorded Full for the members who had it by default."""
    from .models import TextPreferences
    row = getattr(member, 'text_preferences', None) if member is not None else None
    if row is None:
        return 'simple'
    return row.interface_mode if row.interface_mode in TextPreferences.INTERFACE_MODES else 'full'


def confirm_trash(member):
    """ADR 0188 amendment (owner, 2026-10-21): Files asks before Move to Trash unless the member said not to."""
    row = getattr(member, 'text_preferences', None) if member is not None else None
    return row.confirm_trash is not False if row is not None else True


BOT_ORDER_LIMIT = 256
BOT_ID = re.compile(r'[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}')


def bot_order(member):
    """The member's own order of their bot list. An identifier here is not authorization:
    the page orders only the bots the content service lists for the member."""
    row = getattr(member, 'text_preferences', None) if member is not None else None
    value = row.bot_order if row is not None else []
    return [item for item in value if isinstance(item, str) and BOT_ID.fullmatch(item)][:BOT_ORDER_LIMIT] if isinstance(value, list) else []


@require_POST
def bot_order_preferences(request):
    """Save the selected member's bot list order; it changes only the order the page shows."""
    from .models import TextPreferences
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'signed-out'}, status=401)
    member = selected(request)
    if member is None:
        return JsonResponse({'error': 'no-active-company'}, status=404)
    try:
        value = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'invalid-bot-order'}, status=400)
    order = value.get('bot_order') if isinstance(value, dict) and set(value) == {'bot_order'} else None
    if (not isinstance(order, list) or len(order) > BOT_ORDER_LIMIT or len(set(map(str, order))) != len(order)
            or not all(isinstance(item, str) and BOT_ID.fullmatch(item) for item in order)):
        return JsonResponse({'error': 'invalid-bot-order'}, status=400)
    TextPreferences.objects.update_or_create(membership=member, defaults={'bot_order': order})
    return JsonResponse({'bot_order': order})


TEMPLATE_SKILLS_LIMIT = 512


def template_skills_done(member):
    """The member's own bots whose template skills the page already selected.
    An identifier here is not authorization: the content service checks the owner of every selection."""
    row = getattr(member, 'text_preferences', None) if member is not None else None
    value = row.template_skills_done if row is not None else []
    return [item for item in value if isinstance(item, str) and BOT_ID.fullmatch(item)][-TEMPLATE_SKILLS_LIMIT:] \
        if isinstance(value, list) else []


@require_POST
def template_skills_preferences(request):
    """Add bots to the selected member's list of bots whose template skills were selected; it never removes one."""
    from django.db import transaction
    from .models import TextPreferences
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'signed-out'}, status=401)
    member = selected(request)
    if member is None:
        return JsonResponse({'error': 'no-active-company'}, status=404)
    try:
        value = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'invalid-template-skills'}, status=400)
    added = value.get('done') if isinstance(value, dict) and set(value) == {'done'} else None
    if (not isinstance(added, list) or not 1 <= len(added) <= BOT_ORDER_LIMIT
            or not all(isinstance(item, str) and BOT_ID.fullmatch(item) for item in added)):
        return JsonResponse({'error': 'invalid-template-skills'}, status=400)
    with transaction.atomic():
        row, _ = TextPreferences.objects.select_for_update().get_or_create(membership=member)
        current = row.template_skills_done if isinstance(row.template_skills_done, list) else []
        done = [item for item in current if isinstance(item, str) and BOT_ID.fullmatch(item)]
        done = (done + [item for item in dict.fromkeys(added) if item not in done])[-TEMPLATE_SKILLS_LIMIT:]
        row.template_skills_done = done
        row.save(update_fields=['template_skills_done', 'updated_at'])
    return JsonResponse({'done': done})


def getting_started_due(member):
    """Whether the page still makes this member's "Getting Started" agent. A member with no
    preferences row joined after migration 0202, so the agent is due."""
    row = getattr(member, 'text_preferences', None) if member is not None else None
    return member is not None and (row is None or row.getting_started_due is True)


@require_POST
def getting_started_claim(request):
    """Claim the selected member's "Getting Started" agent once. Only the page that claims it makes
    the agent, so two open pages make one. The claim grants nothing: the member makes their own agent."""
    from django.db import transaction
    from .models import TextPreferences
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'signed-out'}, status=401)
    member = selected(request)
    if member is None:
        return JsonResponse({'error': 'no-active-company'}, status=404)
    with transaction.atomic():
        row, _ = TextPreferences.objects.select_for_update().get_or_create(membership=member)
        claimed = row.getting_started_due is True
        if claimed:
            row.getting_started_due = False
            row.save(update_fields=['getting_started_due', 'updated_at'])
    return JsonResponse({'claimed': claimed})


@require_POST
def files_preferences(request):
    """Save the selected member's Files choice; it changes only what the page asks, never what it may do."""
    from .models import TextPreferences
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'signed-out'}, status=401)
    member = selected(request)
    if member is None:
        return JsonResponse({'error': 'no-active-company'}, status=404)
    try:
        value = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'invalid-files-preferences'}, status=400)
    if not isinstance(value, dict) or set(value) != {'confirm_trash'} or type(value['confirm_trash']) is not bool:
        return JsonResponse({'error': 'invalid-files-preferences'}, status=400)
    TextPreferences.objects.update_or_create(membership=member, defaults={'confirm_trash': value['confirm_trash']})
    return JsonResponse({'confirm_trash': value['confirm_trash']})


@require_POST
def update(request):
    """Save the selected member's colors and, when sent, text size and font style."""
    from .models import TextPreferences
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'signed-out'}, status=401)
    member = selected(request)
    if member is None:
        return JsonResponse({'error': 'no-active-company'}, status=404)
    try:
        value = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'invalid-appearance'}, status=400)
    # A page from before an internal change sends colors and layout only; the text choices then stay as they are.
    if not isinstance(value, dict):
        return JsonResponse({'error': 'invalid-appearance'}, status=400)
    fields = set(value) - {'interface_mode'}
    if fields not in ({'theme', 'layout'}, {'theme', 'layout', 'text_size', 'font'}):
        return JsonResponse({'error': 'invalid-appearance'}, status=400)
    theme, layout = value['theme'], value['layout']
    if theme not in THEMES or layout not in ACCEPTED_LAYOUTS:
        return JsonResponse({'error': 'invalid-appearance'}, status=400)
    text = 'text_size' in value
    if text and (type(value['text_size']) is not int or value['text_size'] not in TextPreferences.SIZES
                 or not isinstance(value['font'], str) or value['font'] not in TextPreferences.FONTS):
        return JsonResponse({'error': 'invalid-appearance'}, status=400)
    if 'interface_mode' in value and (not isinstance(value['interface_mode'], str)
                                     or value['interface_mode'] not in TextPreferences.INTERFACE_MODES):
        return JsonResponse({'error': 'invalid-appearance'}, status=400)
    with transaction.atomic():
        member.appearance_theme = theme
        member.appearance_layout = LAYOUT
        member.save(update_fields=['appearance_theme', 'appearance_layout'])
        choices = {'text_size': value['text_size'], 'font_style': value['font']} if text else {}
        if 'interface_mode' in value:
            choices['interface_mode'] = value['interface_mode']
        if choices:
            TextPreferences.objects.update_or_create(
                membership=member, defaults=choices)
    size, font = (value['text_size'], value['font']) if text else text_preferences(member)
    # Old clients keep their existing response shape and never reset the mode.
    result = {'theme': theme, 'layout': LAYOUT, 'text_size': size, 'font': font}
    if 'interface_mode' in value:
        result['interface_mode'] = value['interface_mode']
    return JsonResponse(result)


# ADR 0178: a saved layout keeps the panes that are not tied to one conversation's
# turns: empty, steps, activity, desktop, a room, a published app (ADR 0201), and a file path to follow.
PANE = re.compile(r'(empty|steps|activity|desktop|files|(room|app):[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}|file:[^\x00-\x1f\x7f@/][^\x00-\x1f\x7f@]{0,511})')
LAYOUTS = 8
NAME_LIMIT = 40


def checked_layouts(value):
    if not isinstance(value, list) or len(value) > LAYOUTS:
        return None
    names = set()
    for item in value:
        if not isinstance(item, dict) or set(item) != {'name', 'panes'}:
            return None
        name, panes = item['name'], item['panes']
        if (not isinstance(name, str) or not name.strip() or len(name) > NAME_LIMIT or name != name.strip()
                or any(ord(c) < 32 or ord(c) == 127 for c in name) or name.casefold() in names):
            return None
        names.add(name.casefold())
        if (not isinstance(panes, list) or not 1 <= len(panes) <= 4
                or not all(isinstance(pane, str) and PANE.fullmatch(pane) for pane in panes)):
            return None
    return value


@require_POST
def pane_layouts(request):
    """Replace the member's saved pane layouts with the list the page sends."""
    if not request.user.is_authenticated:
        return JsonResponse({'error': 'signed-out'}, status=401)
    member = selected(request)
    if member is None:
        return JsonResponse({'error': 'no-active-company'}, status=404)
    try:
        value = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'error': 'invalid-layouts'}, status=400)
    layouts = checked_layouts(value.get('layouts')) if isinstance(value, dict) and set(value) == {'layouts'} else None
    if layouts is None:
        return JsonResponse({'error': 'invalid-layouts'}, status=400)
    from .models import PaneLayouts
    PaneLayouts.objects.update_or_create(membership=member, defaults={'layouts': layouts})
    return JsonResponse({'layouts': layouts})
