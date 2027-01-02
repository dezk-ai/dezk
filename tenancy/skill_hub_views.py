"""The company Manage skills page and the skills list reads, with session-derived scope (ADR 0124, ADR 0269).

These present catalog evidence. They do not grant tools or permissions.
"""
import json
from pathlib import Path

from workspaces.skill_catalog_contract import ASSISTANT_ONLY_SKILLS, read_only_skills, read_only_states
from .capability_contract import Capability as C
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import Q
from django.http import Http404, HttpResponseNotAllowed, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from . import skill_hub_pull
from .tenant_skills import published_for_subject
from .models import PlatformSkill, Team, TenantSkillRevision
from .views import selected
from workspaces.errors import ProviderDenied
from workspaces.skill_hub import SkillHub, SkillHubRefused, SkillHubUnavailable

# ADR 0130: uploads per authoring form, and one upload's size (the store's file bound).
MAX_UPLOADS = 16
MAX_UPLOAD_BYTES = 64 * 1024

GMAIL_READ_INSTALL_TEST = {
    'url': 'https://github.com/googleworkspace/cli/blob/705fb0ecac6f4249679958f6325b809b63fdde17/skills/gws-gmail-read/SKILL.md',
    'description': 'Dezk Community 2026.12.3.2 installed this revision and read back its skill file. '
                   'The checkout tested installation and file contents only.',
}


def _bounded_query(value):
    if type(value) is not str or len(value.encode('utf-8')) > 100:
        raise Http404
    return value.strip()


def _newest(rows):
    """The newest revision of each name, in name order."""
    newest = {}
    for row in rows:
        if row.name not in newest or row.revision > newest[row.name].revision:
            newest[row.name] = row
    return [newest[name] for name in sorted(newest)]


def _public_search(member, query):
    """One explicit search of the public hub, with the company's two switches. Rows, error, install on."""
    from .company_controls import settings_for
    controls = settings_for(member.organization_id)
    enabled = controls['skill_hub']
    install = enabled and controls['hub_skill_install']
    rows = []
    error = None
    if not enabled:
        error = 'Public skills are off for this company.'
    elif not settings.SKILL_HUB:
        error = 'The public skill hub is unavailable. Try again later.'
    elif query:
        try:
            from workspaces.skill_install_contract import install_identifier_checked
            for row in SkillHub(settings.SKILL_HUB).search(query):
                if row.get('installable') is False:
                    rows.append(dict(row))
                    continue
                try:
                    install_identifier_checked(row['identifier'])
                except ProviderDenied:
                    rows.append({**row, 'installable': False,
                        'install_reason': 'This source cannot be installed by the current computer runtime.'})
                else:
                    rows.append(dict(row))
        except (SkillHubRefused, SkillHubUnavailable, ProviderDenied):
            rows = []
            error = 'The public skill hub could not answer. Try again later.'
    return rows, error, install


@never_cache
@login_required
@require_http_methods(['GET', 'POST'])
def hub(request):
    member = selected(request)
    if member is None:
        raise Http404
    if not member.has_capability(C.CATALOG):
        # ADR 0269: a member browses, reads and selects skills in the agent's Skills list.
        return redirect('home')
    error = None
    if request.method != 'POST' and 'action' in request.GET:
        # A change is a POST only. A GET that names an action changes nothing, and it gets no page that looks like
        # the answer of that change.
        return HttpResponseNotAllowed(['POST'])
    if request.method == 'POST':
        try:
            notice = _manage(request, member)
        except ValidationError as exc:
            error = '; '.join(exc.messages)
        else:
            request.session['skill_hub_notice'] = notice
            return redirect(reverse('skills-hub') + '?scope=company&manage=1')
    scope = request.GET.get('scope', 'platform')
    if scope not in ('platform', 'company'):
        raise Http404
    query = _bounded_query(request.GET.get('q', ''))
    detail_id = request.GET.get('skill', '')
    if len(detail_id) > 256:
        raise Http404
    detail = None
    notice = request.session.pop('skill_hub_notice', None)
    manage = request.GET.get('manage') == '1'
    # A list names each skill once. Old revisions stay one link away, and review needs them all.
    show_all = request.GET.get('revisions') == 'all' or manage
    rows = []
    page = None
    # Note: the page also lists the read-only states of the part read_only_skills; the open edition has none.
    read_only = read_only_states()
    visible_platform = PlatformSkill.objects.filter(
        state__in=(PlatformSkill.State.PUBLISHED, *read_only)).exclude(name__in=ASSISTANT_ONLY_SKILLS).defer('files')
    platform_count = visible_platform.values('name').distinct().count()
    # A revision holds its whole bundle, and a company can hold thousands of revisions. The lists never show file
    # contents, so they defer them; only the one detail row loads its files.
    company_count = len(published_for_subject(member, files=False))
    if scope == 'platform':
        # A tenant session cannot enumerate candidate or retired entries.
        found = visible_platform
        if query:
            found = found.filter(Q(name__icontains=query) | Q(description__icontains=query))
        listed = found.order_by('name', '-revision')
        page = Paginator(listed if show_all else listed.distinct('name'), 20).get_page(request.GET.get('page', 1))
        rows = list(page.object_list)
        if detail_id:
            detail = found.defer(None).filter(pk=detail_id).first() if _is_uuid(detail_id) else None
    elif scope == 'company':
        found = (list(TenantSkillRevision.objects.filter(organization_id=member.organization_id).defer('files')
                        .order_by('name', '-revision')) if manage else published_for_subject(member, files=False))
        if query:
            lowered = query.casefold()
            found = [row for row in found if lowered in row.name.casefold() or lowered in row.description.casefold()]
        page = Paginator(found if show_all else _newest(found), 20).get_page(request.GET.get('page', 1))
        rows = list(page.object_list)
        if detail_id:
            detail = next((row for row in found if str(row.pk) == detail_id), None)
    if detail_id and detail is None and error is None:
        raise Http404
    files = detail['files'] if isinstance(detail, dict) else detail.files if detail else {}
    return render(request, 'tenancy/skill_hub.html', {
        'selected': member, 'scope': scope, 'query': query, 'rows': rows, 'page': page,
        'detail': detail, 'detail_files': sorted(files.items()), 'file_rows': range(3),
        'detail_curated': bool(scope == 'company' and detail is not None),
        'detail_id': detail_id, 'error': error, 'notice': notice,
        'manage': manage, 'show_all': show_all,
        'teams': Team.objects.filter(organization_id=member.organization_id, active=True).order_by('name'),
        'platform_count': platform_count, 'company_count': company_count, 'read_only_states': read_only,
    })


# An internal issue, as Hermes `/skills search` and `/skills install` read the hub: the composer's
# `/skills search` and `/skills add` read the same published Platform and Company skills
# that this page lists, newest revision of each name. Selection still goes through the
# owner-checked chat edge (bot_skill_catalog_select); this list grants nothing.
CATALOG_JSON_LIMIT = 20
CATALOG_BROWSE_LIMIT = 500  # ADR 0269: the skills page lists the whole catalog, with no separate page to browse it.
CATALOG_NAMES = 16  # workspaces.skill_store.PER_BOT
# Up to CATALOG_NAMES skill names of up to 64 characters each, with commas. In a live check, an agent with seven
# skills sent 115 bytes, which the search box's 100-byte bound refused, so its Skills tab never offered Update.
CATALOG_NAMES_BYTES = CATALOG_NAMES * 65


@never_cache
@login_required
@require_http_methods(['GET'])
def catalog_json(request):
    member = selected(request)
    if member is None:
        raise Http404
    query = _bounded_query(request.GET.get('q', '')).casefold()
    # The exact names of an agent's selected skills, to find a newer revision of each.
    listed = request.GET.get('names', '')
    if len(listed.encode('utf-8')) > CATALOG_NAMES_BYTES:
        raise Http404
    names = {name.strip() for name in listed.split(',')[:CATALOG_NAMES]} - {''}
    rows, seen = [], set()
    hub_rows = skill_hub_pull.offered()  # ADR 0247: a hub revision that is newer than this install's.
    browse = request.GET.get('browse') == '1'
    # Note: a skill in a read-only state of the part read_only_skills can be read and not selected, so only the
    # page's list shows it, with the row fields of the part. The open edition has no such state.
    part = read_only_skills() if browse else None
    states = (PlatformSkill.State.PUBLISHED, *(part.STATES if part is not None else ()))
    platform_qs = PlatformSkill.objects.filter(state__in=states).exclude(name__in=ASSISTANT_ONLY_SKILLS)
    if names:
        platform_qs = platform_qs.filter(name__in=names)
    platform_qs = platform_qs.defer('files').order_by('name', '-revision')
    platform = platform_qs.distinct('name') if connection.vendor == 'postgresql' else platform_qs
    for scope, found in (('company', published_for_subject(member, files=False)), ('platform', platform)):
        for row in found:
            if (scope, row.name) in seen or names and row.name not in names or query \
                    and query not in row.name.casefold() and query not in row.description.casefold():
                continue
            seen.add((scope, row.name))
            newer = hub_rows.pop(row.name, None) if scope == 'platform' else None
            # A search lists the install's own revision, so a hub row never hides it. The names read of the
            # Update check gets the newer hub revision in its place.
            rows.append(newer if newer and names else
                        {'scope': scope, 'id': str(row.pk), 'revision': row.revision, 'name': row.name,
                         'description': row.description[:200],
                         **(part.row_fields(row.state) if part is not None else {})})
    rows += [row for name, row in sorted(hub_rows.items())
             if (not names or name in names) and (not query or query in name.casefold()
                                                  or query in row['description'].casefold())]
    return JsonResponse({'skills': rows[:2 * len(names) or (CATALOG_BROWSE_LIMIT if browse else CATALOG_JSON_LIMIT)]})


@never_cache
@login_required
@require_http_methods(['GET'])
def skill_text(request):
    """ADR 0269: the text of the newest revision (or a pinned historical revision) that this member can see. It is content, and it grants nothing."""
    member = selected(request)
    if member is None:
        raise Http404
    scope, name = request.GET.get('scope', ''), _bounded_query(request.GET.get('name', ''))
    raw_revision = request.GET.get('revision', '')
    revision = None
    if raw_revision != '':
        if len(raw_revision) > 9 or not raw_revision.isascii() or not raw_revision.isdigit() or int(raw_revision) < 1:
            raise Http404
        revision = int(raw_revision)
    if scope == 'platform':
        if revision is not None:
            row = PlatformSkill.objects.filter(
                name=name, revision=revision,
                state__in=(PlatformSkill.State.PUBLISHED, *read_only_states(), PlatformSkill.State.RETIRED),
            ).exclude(name__in=ASSISTANT_ONLY_SKILLS).first()
        else:
            rows = PlatformSkill.objects.filter(name=name, state__in=(
                PlatformSkill.State.PUBLISHED, *read_only_states())).exclude(name__in=ASSISTANT_ONLY_SKILLS)
            row = max(rows, key=lambda item: item.revision, default=None)
    elif scope == 'company':
        visible = [item for item in published_for_subject(member, files=False) if item.name == name]
        if revision is not None:
            if not visible:
                raise Http404
            row = TenantSkillRevision.objects.filter(
                organization_id=member.organization_id, name=name, revision=revision,
                state__in=(TenantSkillRevision.State.PUBLISHED, *read_only_states(),
                           TenantSkillRevision.State.RETIRED),
            ).first()
        else:
            row = max(visible, key=lambda item: item.revision, default=None)
    else:
        raise Http404
    if row is None:
        raise Http404
    return JsonResponse({'name': row.name, 'revision': row.revision, 'text': row.files.get('SKILL.md', '')})


def _has_local_hermes_skill(*parts):
    config = settings.SKILL_HUB
    source = config.get('source') if isinstance(config, dict) else None
    if type(source) is not str or not Path(source).is_absolute():
        return False
    try:
        root = Path(source).resolve()
        skill = root.joinpath(*parts, 'SKILL.md').resolve()
        return skill.is_relative_to(root) and skill.is_file()
    except (OSError, RuntimeError):
        return False


def _public_source(row):
    """Describe the source of a bound result using local evidence where available."""
    if row.get('installable') is not True:
        return 'Public', None
    source, identifier = row['source'], row['identifier']
    parts = identifier.split('/')
    if source == 'official':
        local = parts[0] == 'official' and _has_local_hermes_skill('optional-skills', *parts[1:])
        return ('Official Hermes' if local else 'Public'), None
    if source in ('skills.sh', 'skills-sh') and len(parts) == 4 and parts[0] == 'skills-sh':
        owner, repo, slug = parts[1:]
        if owner.casefold() == row.get('publisher', '').casefold():
            repository = f'{owner}/{repo}'
            if repository.casefold() == 'nousresearch/hermes-agent' and slug == 'google-workspace':
                if _has_local_hermes_skill('skills', 'productivity', 'google-workspace'):
                    return 'Hermes bundled copy available', None
            test = GMAIL_READ_INSTALL_TEST if (repository.casefold(), slug) == ('googleworkspace/cli', 'gws-gmail-read') else None
            return repository, test
    if source == 'github' and len(parts) >= 2 and parts[0].casefold() == row.get('publisher', '').casefold():
        return '/'.join(parts[:2]), None
    return row.get('publisher') or 'Public', None


@never_cache
@login_required
@require_http_methods(['GET'])
def public_json(request):
    """ADR 0269: the public hub's search for the skills page. A search leaves the install only when a member asks."""
    member = selected(request)
    if member is None:
        raise Http404
    rows, error, install = _public_search(member, _bounded_query(request.GET.get('q', '')))
    skills = []
    for row in rows:
        source_label, install_test = _public_source(row)
        skills.append({
            'name': row.get('name', ''), 'description': row.get('description', ''), 'identifier': row.get('identifier', ''),
            'source': row.get('source', ''), 'source_label': source_label, 'install_test': install_test,
            'installable': bool(install and row.get('installable')),
            'reason': row.get('install_reason', '') if not row.get('installable') else
            '' if install else 'Public skill installation is off for this company.',
        })
    return JsonResponse({'error': error, 'skills': skills})


@never_cache
@login_required
@require_http_methods(['POST'])
def hub_copy(request):
    """ADR 0247: keep a local copy of one hub skill, before the owner-checked selection."""
    member = selected(request)
    if member is None:
        raise Http404
    try:
        name = json.loads(request.body).get('name')
    except (AttributeError, ValueError):
        raise Http404 from None
    try:
        row = skill_hub_pull.copy(member, name)
    except ValidationError:
        return JsonResponse({'refused': skill_hub_pull.UNAVAILABLE})
    return JsonResponse({'skill': {'scope': 'platform', 'id': str(row.pk), 'revision': row.revision, 'name': row.name,
                                   'description': row.description[:200]}})


def _manage(request, member):
    from . import tenant_skills
    action = request.POST.get('action')
    identifier = request.POST.get('skill', '')
    reason = request.POST.get('reason', '')
    if action == 'author':
        if not settings.SKILL_HUB:
            raise ValidationError("Adding skills isn't available right now because the safety scanner is offline. Try again later, or ask whoever runs Dezk for your company.")
        from workspaces.skill_hub import SkillHubRefused
        audience_mode = request.POST.get('audience')
        audience = (request.POST.getlist('teams') if audience_mode == 'teams' else
                    'everyone' if audience_mode == 'everyone' else None)
        try:
            row = tenant_skills.create_candidate_from_text(
                member, name=request.POST.get('name', ''),
                description=request.POST.get('description', ''),
                skill_md=request.POST.get('skill_md', ''), audience=audience,
                reason=reason, scanner=SkillHub(settings.SKILL_HUB).scan,
                files=_supporting_files(request), preload=request.POST.get('preload_tools', ''))
        except (SkillHubRefused, SkillHubUnavailable, ProviderDenied) as exc:
            raise ValidationError(str(exc)) from None
        return f'{row.name} revision {row.revision} staged for review.'
    if action == 'stage':
        source_scope = request.POST.get('source_scope')
        if not _is_uuid(identifier) or source_scope != 'platform':
            raise ValidationError('Choose a listed source revision.')
        source = PlatformSkill.objects.filter(pk=identifier, state=PlatformSkill.State.PUBLISHED).exclude(
            name__in=ASSISTANT_ONLY_SKILLS).first()
        if source is None:
            raise ValidationError('Choose a listed source revision.')
        audience_mode = request.POST.get('audience')
        audience = (request.POST.getlist('teams') if audience_mode == 'teams' else
                    'everyone' if audience_mode == 'everyone' else None)
        row = tenant_skills.stage_from_source(member, source, audience=audience, reason=reason)
        return f'{row.name} revision {row.revision} staged for review.'
    if action == 'verify':
        row = tenant_skills.verify(member, identifier, reason=reason,
                                   profile=request.POST.get('profile', '').strip(),
                                   report_sha256=request.POST.get('report_sha256', '').strip(),
                                   scenario=request.POST.get('scenario', '').strip(),
                                   guest_image=request.POST.get('guest_image', '').strip(),
                                   tool_contract=request.POST.get('tool_contract', '').strip(),
                                   required_executables=_terms(request.POST.get('required_executables', '')),
                                   required_packages=_terms(request.POST.get('required_packages', '')),
                                   network=request.POST.get('network', '').strip(),
                                   permissions=_terms(request.POST.get('permissions', '')),
                                   model_families=_terms(request.POST.get('model_families', '')),
                                   limitations=request.POST.get('limitations', '').strip())
        return f'{row.name} revision {row.revision} verified for {request.POST.get("profile", "").strip()}.'
    if action == 'publish':
        row = tenant_skills.publish(member, identifier, reason=reason)
        return f'{row.name} revision {row.revision} published.'
    if action == 'retire':
        row = tenant_skills.retire(member, identifier, reason=reason)
        return f'{row.name} revision {row.revision} retired.'
    raise ValidationError('Choose a listed skill action.')


def _supporting_files(request):
    """ADR 0130: a candidate's supporting files from the authoring form, as
    path and text rows and as uploads placed in one optional folder. The
    bundle's own bounds are checked when the candidate is staged."""
    files = {}

    def add(path, text):
        path = (path or '').strip().strip('/')
        if not path:
            raise ValidationError('Each supporting file needs a path.')
        if path in files:
            raise ValidationError(f'{path} is given twice.')
        files[path] = text

    for path, text in zip(request.POST.getlist('file_path'), request.POST.getlist('file_text'), strict=False):
        if path.strip() or text.strip():
            add(path, text)
    folder = request.POST.get('file_folder', '').strip().strip('/')
    for upload in request.FILES.getlist('file_upload')[:MAX_UPLOADS]:
        if upload.size > MAX_UPLOAD_BYTES:
            raise ValidationError(f'{upload.name} is larger than a skill file may be.')
        try:
            text = upload.read().decode('utf-8')
        except UnicodeDecodeError:
            raise ValidationError(f'{upload.name} is not UTF-8 text; skill files are text.') from None
        add(f'{folder}/{upload.name}' if folder else upload.name, text)
    return files


def _terms(value):
    return [item.strip() for item in value.split(',') if item.strip()]


def _is_uuid(value):
    from uuid import UUID
    try:
        UUID(value)
    except (TypeError, ValueError, AttributeError):
        return False
    return True
