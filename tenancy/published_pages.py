"""Published interactive pages (ADR 0224 amendment).

A member publishes a page that a bot showed in their chat. The platform checks and
compiles the page source again with the pinned compiler, keeps the module, a frozen
copy of the data and the runtime version, and serves them at `/p/<page_id>/` to anyone
with the link. No computer runs for a visitor.
A page is for company members unless the member publishes it for anyone
with the link. A `company` page opens only in a Dezk pane: the signed-in page reads
it from `/pages/company/<id>` and runs it in the same frame; `/p/<id>/` refuses it. The public document starts the same
sandboxed page frame as the chat and sends it the kept module and data.

The member's own action publishes, after a confirmation that names the reach. The
owner stops or replaces the link; the company control, the interactive pages control
and membership loss make a link unavailable at once, because each request checks
them. These are application guards; the sandbox and the policy are the browser's.

ADR 0280: a member also shares a shown file that is not a page, such as a document, a
diagram or a PDF. The record keeps a frozen copy of its bytes and the type that the host
finds in them; the browser sends the bytes that its chat read, as it sends a page package.
The file is served only as an opaque download under a sandbox policy, and the viewer
renders it with the chat's renderers, which never run its scripts.

ADR 0280 (owner, 2026-11-09): a share follows its file. A share made from a shown file
names its conversation and workspace path; when the host records a new version of that
path, `update_shares` replaces the copy, checks it as a new share, and gives the update to the audit sink.
The owner pauses or resumes this on the share. The host proves the subject; the binding
is the member's own label for their own conversation, never an access grant.
Owner, 2026-11-11: a members-only share takes the new version at once. A share for
anyone with the link holds it until its owner publishes it, so only the member's own action
puts content on a public link.
"""
import hashlib
from html.parser import HTMLParser
import json
import logging
import uuid

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.template import TemplateDoesNotExist
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from workspaces.app_contract import new_app_id
from workspaces.page_packages import prepare

from . import audit_sink, share_store
from .models import InboundApp, Membership, PublishedPage
from .views import selected

ACTIVE_PAGES_PER_MEMBER = 20
REQUEST_LIMIT = 5 * 1024 * 1024
# ADR 0280: a shared file. Owner, 2026-11-13: as large as a shown file, 20 MiB
# (guest/workspace_files.py FILE_LIMIT); its copy is in the host share store, not in the row.
FILE_LIMIT = 20 * 1024 * 1024
STOP_REASONS = {'owner': 'Stopped by you', 'replaced': 'Link replaced'}
STORE_REFUSAL = 'Sharing files is not available now. Try again later.'
log = logging.getLogger(__name__)


class PageRefused(Exception):
    """Nothing was published; the message says why, in the member's words."""


def permits(member):
    """The company lets members publish pages, and lets the chat run them."""
    from .company_control_guards import interactive_pages
    from .company_controls import settings_for
    return (member is not None and member.status == Membership.Status.ACTIVE
            and interactive_pages(member.organization) and settings_for(member.organization_id)['page_publishing'])


def file_permits(member):
    """ADR 0280: the company lets members share; a file needs no interactive pages."""
    from .company_controls import settings_for
    return (member is not None and member.status == Membership.Status.ACTIVE
            and settings_for(member.organization_id)['page_publishing'])


def allows(row):
    """The owner of a shared page or file may still share it. A file row without a
    stored copy (size 0, from before the share store) shows nothing."""
    if row.kind == 'page':
        return permits(row.membership)
    return bool(row.size) and file_permits(row.membership)


def shareable(name, data, declared=''):
    """ADR 0280: the type of a file that a member may share, from its bytes and name, or None.
    A page shares as a page package; audio, video and unknown bytes do not share.
    CASA 5.2.1: the file must also be on the fixed list of ``workspaces.upload_types``, with its declared type."""
    from workspaces.shown_files import PAGE_TYPE, TYPES, sniff
    from workspaces.upload_types import allowed
    if not allowed(name, data, declared):
        return None
    kind = sniff(name, data)
    return None if kind in (PAGE_TYPE, 'application/octet-stream') or kind.startswith(('audio/', 'video/')) or kind not in TYPES else kind


def link(page):
    if page.visibility == InboundApp.Visibility.COMPANY:
        return f'{settings.PUBLIC_ORIGIN}/#pane=page:{page.pk}'
    return f'{settings.PUBLIC_ORIGIN}/p/{page.page_id}/'


def _audit(member, event, page, composer):
    """The record of a share change; each handler resolves ``composer`` (``audit_sink.records``) before its first
    effect."""
    audit_sink.reserve_then_record(audit_sink.composed(event, {
        'tenant': str(member.organization_id), 'member': str(member.pk), 'page': str(page.pk),
        'digest': page.digest}, composer))


def _page_digest(source, data):
    return hashlib.sha256(json.dumps({'source': source, 'data': data}, sort_keys=True,
                                     ensure_ascii=False).encode('utf-8')).hexdigest()


def binding(conversation, path):
    """ADR 0280: the shown file a share follows, as (conversation, path), or (None, '')."""
    from uuid import UUID
    from workspaces.shown_files import workspace_path
    if not conversation and not path:
        return None, ''
    try:
        value = UUID(str(conversation))
    except (TypeError, ValueError):
        raise PageRefused('This share cannot follow its file.') from None
    if type(path) is not str or workspace_path(path) != path:
        raise PageRefused('This share cannot follow its file.')
    return value, path


def agent_label(value):
    """The agent a share came from, as a UUID string, or ''. A label only."""
    from uuid import UUID
    try:
        return str(UUID(str(value))) if value else ''
    except (TypeError, ValueError):
        return ''


def _create(member, title, source, module, data, runtime, visibility, follow=(None, ''), follows=True, bot='', *,
            composer):
    page = PublishedPage.objects.create(
        membership=member, page_id=new_app_id(), title=title, source=source, module=module, data=data,
        runtime=runtime, visibility=visibility, digest=_page_digest(source, data),
        conversation=follow[0], path=follow[1], follows=follows, bot=bot)
    _audit(member, 'page.publish', page, composer)
    return page


def _put(member, share, data):
    """Keep bytes in the share store; a file kept before its row commits is deleted
    by the reconcile if the row never commits."""
    try:
        return share_store.put(member.organization_id, share, data)
    except (share_store.StoreUnavailable, OSError) as exc:
        log.warning('Share store write refused: %s', type(exc).__name__)
        raise PageRefused(STORE_REFUSAL) from None


def _stored(page):
    """The store files that the row names; after the commit, the store keeps only these."""
    if page.kind != 'file':
        return []
    if page.state != PublishedPage.State.ACTIVE:
        return []
    return [page.digest, page.previous_digest, page.slides_digest, page.pending_digest]


def _tidy(page):
    organization, share = page.membership.organization_id, page.pk
    if page.kind != 'file':
        return

    def tidy():
        try:
            with transaction.atomic():
                current = PublishedPage.objects.select_for_update().only(
                    'kind', 'state', 'digest', 'previous_digest', 'slides_digest', 'pending_digest'
                ).filter(pk=share).first()
                kept = [] if current is None else _stored(current)
                share_store.keep(organization, share, kept)
        except (share_store.StoreUnavailable, OSError, DatabaseError) as exc:
            # The reconcile deletes what this leaves.
            log.warning('Share store tidy failed: %s', type(exc).__name__)
    transaction.on_commit(tidy)


def _create_file(member, title, name, kind, body, visibility, follow=(None, ''), follows=True, bot='', *, composer):
    share = uuid.uuid4()
    digest, size = _put(member, share, body)
    page = PublishedPage.objects.create(
        id=share, membership=member, page_id=new_app_id(), title=title, source='', module='', data={}, runtime=0,
        visibility=visibility, kind='file', file_name=name, file_type=kind, digest=digest, size=size,
        conversation=follow[0], path=follow[1], follows=follows, bot=bot)
    _audit(member, 'page.publish', page, composer)
    return page


def stored_file(page, slides=False):
    """The bytes of a share's live file, or of its slides, checked against the row."""
    digest, size = (page.slides_digest, page.slides_size) if slides else (page.digest, page.size)
    return share_store.read(page.membership.organization_id, page.pk, digest, size)


def _room_left(member):
    """Lock the member and refuse a share past the combined limit of pages and files."""
    member = Membership.objects.select_for_update().get(pk=member.pk)
    if PublishedPage.objects.filter(membership=member, state=PublishedPage.State.ACTIVE).count() >= ACTIVE_PAGES_PER_MEMBER:
        raise PageRefused(f'You already have {ACTIVE_PAGES_PER_MEMBER} shared pages and files. Stop one first.')
    return member


def _lifecycle():
    """Optional extension part ``share_lifecycle`` for share expiration or policy metadata."""
    from workspaces import extensions
    return extensions.provided('share_lifecycle')


def _parse_share_options(raw):
    if not raw:
        return {}
    if len(raw) > 2048:
        raise PageRefused('Invalid share options.')
    try:
        value = json.loads(raw)
    except ValueError:
        raise PageRefused('Invalid share options.') from None
    if type(value) is not dict:
        raise PageRefused('Invalid share options.')
    return value


def _prepare_page(lc, member, visibility, options, page=None):
    if lc is None:
        return None
    try:
        return lc.prepare_page(member, visibility, options, page=page) if page is not None else lc.prepare_page(member, visibility, options)
    except ValidationError as exc:
        raise PageRefused(exc.message) from None


def publish_file(member, name, title, visibility, body, follow=(None, ''), bot='', declared='', options=None):
    """ADR 0280: share a copy of one shown file that is not a page; it follows its file."""
    from workspaces.shown_files import display_name
    if not file_permits(member):
        raise PageRefused('Your company does not allow sharing.')
    composer = audit_sink.records()
    try:
        name = display_name(name)
    except Exception:
        raise PageRefused('This file cannot be shared.') from None
    if not body or len(body) > FILE_LIMIT:
        raise PageRefused('This file is too large to share.' if body else 'This file is empty.')
    kind = shareable(name, body, declared)
    if kind is None:
        raise PageRefused('This type of file cannot be shared. Share a document, text, code, image or archive file.')
    visibility = _visibility(visibility, member)
    lc = _lifecycle()
    prepared = _prepare_page(lc, member, visibility, options or {})
    with transaction.atomic():
        member = _room_left(member)
        page = _create_file(member, (title or name).strip()[:200] or name, name, kind, body, visibility, follow,
                            bot=agent_label(bot), composer=composer)
        if lc is not None:
            lc.after_page_save(page, prepared)
        return page


def publish(member, body):
    """Check and compile the page package that the member's chat showed, then publish it."""
    if not permits(member):
        raise PageRefused('Your company does not allow publishing interactive pages.')
    composer = audit_sink.records()
    try:
        value = json.loads(body)
        package = {key: value[key] for key in ('page', 'source', 'data')}
        if 'title' in value:
            package['title'] = value['title']
        visibility = _visibility(value.get('visibility'), member)
        follow = binding(value.get('conversation'), value.get('path'))
        bot = agent_label(value.get('bot'))
    except (ValueError, TypeError, KeyError, AttributeError):
        raise PageRefused('This is not an interactive page.') from None
    lc = _lifecycle()
    prepared = _prepare_page(lc, member, visibility, value)
    kept, refusal = prepare(json.dumps(package, ensure_ascii=False).encode('utf-8'))
    if refusal is not None:
        raise PageRefused('This page cannot be published: it does not pass the page check now.')
    kept = json.loads(kept)
    with transaction.atomic():
        member = _room_left(member)
        title = (kept.get('title') or 'Interactive page')[:200]
        page = _create(member, title, kept['source'], kept['module'], kept['data'], kept['runtime'], visibility, follow,
                       bot=bot, composer=composer)
        if lc is not None:
            lc.after_page_save(page, prepared)
        return page


def _stop(page, member, reason, composer):
    if page.state == PublishedPage.State.STOPPED:
        return
    page.state, page.stopped_at, page.stopped_reason = PublishedPage.State.STOPPED, timezone.now(), reason
    page.save(update_fields=['state', 'stopped_at', 'stopped_reason'])
    _audit(member, 'page.stop', page, composer)
    _tidy(page)
    if reason != 'replaced' and (lc := _lifecycle()) is not None:
        lc.on_page_stop(page)


def _mine(member, pk):
    page = PublishedPage.objects.select_for_update().filter(pk=pk, membership=member).first()
    if page is None:
        raise Http404
    return page


def stop(member, pk):
    composer = audit_sink.records()
    with transaction.atomic():
        _stop(_mine(member, pk), member, 'owner', composer)


def set_slides(member, pk, body):
    """The PDF that the member's computer made from the deck that this share holds.
    The member's page sends the bytes it read from the chat; only a PDF for an active deck share
    is kept, and the share's own file does not change."""
    from workspaces.shown_files import PDF, PRESENTATIONS, sniff
    if not body or len(body) > FILE_LIMIT or sniff('slides.pdf', body) != PDF:
        raise PageRefused('These slides cannot be shared.')
    composer = audit_sink.records()
    with transaction.atomic():
        page = _mine(member, pk)
        if page.state != PublishedPage.State.ACTIVE or page.kind != 'file' or page.file_type not in PRESENTATIONS:
            raise PageRefused('This share is not a presentation.')
        page.slides_digest, page.slides_size = _put(member, page.pk, body)
        page.save(update_fields=['slides_digest', 'slides_size'])
        _audit(member, 'page.update', page, composer)
        _tidy(page)


def replace(member, pk):
    """End the old link at once and publish the same page under a new id."""
    composer = audit_sink.records()
    lc = _lifecycle()
    with transaction.atomic():
        page = _mine(member, pk)
        if page.state != PublishedPage.State.ACTIVE or not allows(page):
            raise Http404
        _stop(page, member, 'replaced', composer)
        follow = (page.conversation, page.path)
        if page.kind == 'file':
            try:
                body = stored_file(page)
            except (share_store.StoreUnavailable, OSError):
                raise PageRefused(STORE_REFUSAL) from None
            created = _create_file(member, page.title, page.file_name, page.file_type, body, page.visibility,
                                   follow, page.follows, bot=page.bot, composer=composer)
        else:
            created = _create(member, page.title, page.source, page.module, page.data, page.runtime, page.visibility,
                              follow, page.follows, bot=page.bot, composer=composer)
        if lc is not None:
            lc.on_page_replace(page, created)
        return created


def set_follows(member, pk, value):
    """ADR 0280: the owner pauses or resumes the updates of one share."""
    composer = audit_sink.records()
    with transaction.atomic():
        page = _mine(member, pk)
        if page.state != PublishedPage.State.ACTIVE or not page.path or page.follows == value:
            return
        page.follows = value
        page.save(update_fields=['follows'])
        _audit(member, 'page.follow' if value else 'page.pause', page, composer)


def _file_kind(name, data):
    from workspaces.shown_files import display_name
    return shareable(display_name(name), data) if 0 < len(data) <= FILE_LIMIT else None


def _version_fields(page, name, data):
    """ADR 0280: the fields that a new version gives this share after the checks of a new
    share, or None when it would not share as new."""
    from workspaces.shown_files import display_name
    if page.kind == 'file':
        kind = _file_kind(name, data)
        if kind is None:
            return None
        # The slides belong to the earlier deck; a new version shows none until slides are set again.
        # The version before stays in the store while a visitor may still load it.
        digest, size = _put(page.membership, page.pk, data)
        return {'file_name': display_name(name), 'file_type': kind, 'digest': digest, 'size': size,
                'previous_digest': page.digest if page.digest != digest else page.previous_digest,
                'slides_digest': '', 'slides_size': 0}
    if len(data) > REQUEST_LIMIT:
        return None
    package, refusal = prepare(data)
    if refusal is not None:
        return None
    package = json.loads(package)
    fields = {key: package[key] for key in ('source', 'module', 'data', 'runtime')}
    return {**fields, 'digest': _page_digest(fields['source'], fields['data'])}


def _take(member, page, fields, composer):
    for key, value in fields.items():
        setattr(page, key, value)
    page.pending, page.pending_name, page.pending_at, page.updated_at = None, '', None, timezone.now()
    page.pending_digest, page.pending_size = '', 0
    page.save(update_fields=[*fields, 'pending', 'pending_digest', 'pending_size', 'pending_name', 'pending_at',
                             'updated_at'])
    _audit(member, 'page.update', page, composer)
    _tidy(page)


def update_shares(member, conversation, path, name, data):
    """ADR 0280: the host recorded a new version of a shown file. Every active share of the
    member that follows this conversation and path gets it, after the checks of a new share.
    A members-only share takes it at once; a share for anyone with the link holds it until the
    member publishes it. A version that would not share as new leaves that share as it
    is. `updated` counts the links that changed; each change goes to the audit sink."""
    follow = binding(conversation, path)
    if follow[0] is None or not data:
        return {'updated': 0, 'kept': 0}
    composer = audit_sink.records()
    updated = kept_count = 0
    with transaction.atomic():
        rows = PublishedPage.objects.select_for_update().filter(
            membership=member, state=PublishedPage.State.ACTIVE, follows=True, conversation=follow[0], path=follow[1])
        for page in rows:
            public = page.visibility == InboundApp.Visibility.PUBLIC
            if not allows(page) or (page.kind == 'file' and _file_kind(name, data) is None):
                kept_count += 1
                continue
            if public:
                # The version waits for its owner. A file's version waits in the store.
                if page.kind == 'file':
                    page.pending_digest, page.pending_size = _put(member, page.pk, data)
                elif _version_fields(page, name, data) is None:
                    kept_count += 1
                    continue
                else:
                    page.pending = data
                page.pending_name, page.pending_at = name, timezone.now()
                page.save(update_fields=['pending', 'pending_digest', 'pending_size', 'pending_name', 'pending_at'])
                _tidy(page)
                kept_count += 1
                continue
            fields = _version_fields(page, name, data)
            if fields is None:
                kept_count += 1
            else:
                _take(member, page, fields, composer)
                updated += 1
    return {'updated': updated, 'kept': kept_count}


def publish_pending(member, pk, take):
    """The owner publishes the version that waits for a link, or keeps the link as it is."""
    composer = audit_sink.records()
    with transaction.atomic():
        page = _mine(member, pk)
        waiting = page.pending_digest if page.kind == 'file' else page.pending is not None
        if page.state != PublishedPage.State.ACTIVE or not waiting:
            return
        fields = None
        if take and allows(page):
            try:
                data = (share_store.read(member.organization_id, page.pk, page.pending_digest, page.pending_size)
                        if page.kind == 'file' else bytes(page.pending))
            except (share_store.StoreUnavailable, OSError):
                raise PageRefused(STORE_REFUSAL) from None
            fields = _version_fields(page, page.pending_name, data)
        if take and fields is None:
            raise PageRefused('This version cannot be shared now.')
        if fields is not None:
            _take(member, page, fields, composer)
            return
        page.pending, page.pending_digest, page.pending_size, page.pending_name, page.pending_at = None, '', 0, '', None
        page.save(update_fields=['pending', 'pending_digest', 'pending_size', 'pending_name', 'pending_at'])
        _tidy(page)


def follows(member, conversation, path):
    """ADR 0280: whether any active share of the member follows this shown file."""
    try:
        follow = binding(conversation, path)
    except PageRefused:
        return False
    return follow[0] is not None and PublishedPage.objects.filter(
        membership=member, state=PublishedPage.State.ACTIVE, follows=True, conversation=follow[0], path=follow[1]).exists()


def _visibility(value, member):
    """The chosen reach; public only where the company allows public links."""
    from .inbound_apps import public_allowed
    if value in (None, '', InboundApp.Visibility.COMPANY):
        return InboundApp.Visibility.COMPANY
    if value == InboundApp.Visibility.PUBLIC and public_allowed(member):
        return InboundApp.Visibility.PUBLIC
    raise PageRefused('Your company does not allow public links.')


def reach(page, now=None, *, expired=None):
    """Who can open a share now. A public link older than the edition's longest life (docs/editions.md
    decision 2f) opens for nobody, and only its owner sees the share, so its reach is `private`."""
    from .company_controls import public_link_life
    life = public_link_life()
    current = now or timezone.now()
    if (page.visibility == InboundApp.Visibility.PUBLIC and life is not None
            and page.public_since <= current - life):
        return InboundApp.Visibility.PRIVATE
    if expired is not None:
        if page.pk in expired:
            return InboundApp.Visibility.PRIVATE
    elif (lc := _lifecycle()) is not None and lc.page_expired(page, current):
        return InboundApp.Visibility.PRIVATE
    return page.visibility


def set_visibility(member, pk, value, options=None):
    composer = audit_sink.records()
    lc = _lifecycle()
    with transaction.atomic():
        page = _mine(member, pk)
        visibility = _visibility(value, member)
        if page.state != PublishedPage.State.ACTIVE:
            return
        prepared = _prepare_page(lc, member, visibility, options or {}, page=page)
        # "public" on an expired public link starts a new life.
        if reach(page) == visibility:
            if lc is not None and lc.has_update(prepared):
                lc.after_page_save(page, prepared)
            return
        page.visibility = visibility
        # docs/editions.md decision 2f: a link that becomes public starts a new life.
        page.public_since = timezone.now()
        page.save(update_fields=['visibility', 'public_since'])
        _audit(member, 'page.visibility', page, composer)
        if lc is not None:
            lc.after_page_save(page, prepared)


def _shared(member, pk=None):
    """The company's active members-only pages whose owner may still publish; for an active member only."""
    if member is None or member.status != Membership.Status.ACTIVE:
        return []
    rows = PublishedPage.objects.select_related('membership__user', 'membership__organization').defer('pending').filter(
        membership__organization_id=member.organization_id, membership__status=Membership.Status.ACTIVE,
        state=PublishedPage.State.ACTIVE, visibility=InboundApp.Visibility.COMPANY)
    if pk is not None:
        rows = rows.filter(pk=pk)
    allowed = [row for row in rows.order_by('title')[:200] if allows(row)]
    if (lc := _lifecycle()) is not None and allowed:
        expired = lc.expired_page_ids(allowed, timezone.now())
        return [row for row in allowed if row.pk not in expired]
    return allowed


def _viewable(member, pk):
    """A share the signed-in member may read inside Dezk: a colleague's members-only share, or
    any active share of the member's own (the Shared page previews it). Others do not exist."""
    rows = _shared(member, pk)
    if rows or member is None or member.status != Membership.Status.ACTIVE:
        return rows
    row = PublishedPage.objects.select_related('membership__user', 'membership__organization').defer('pending').filter(
        pk=pk, membership=member, state=PublishedPage.State.ACTIVE).first()
    return [row] if row is not None and allows(row) else []


def company_pages(member):
    from .group_views import _display
    rows = _shared(member)
    lc = _lifecycle()
    extra = lc.page_fields_many(rows, timezone.now()) if lc is not None and rows else {}
    return [{'id': str(row.pk), 'title': row.title, 'kind': row.kind, 'owner': _display(row.membership),
             'mine': row.membership_id == member.pk, **extra.get(row.pk, {})} for row in rows]


def unstored_shares():
    """Audit 18 N18-TB-6 (docs/editions.md, owner decision ND-TB-1): the named part ``unstored_shares``
    (``workspaces.extensions.provided``), or None. The part stops the active file shares that have no stored copy
    (``stop_each``) and names the reasons of its stops (``STOP_REASONS``). Every open writer stores a copy, so an
    open install holds no such share, and the open edition gives no part.
    The tree decides (``workspaces.edition.open_tree``): an open tree reads no part. A tree with extensions that gives
    no part, a None-valued part or a part that lacks a member refuses (``EditionRefused``) before any change.
    This is an application guard, not a security boundary."""
    from workspaces import extensions
    from workspaces.edition import COMMERCIAL, EditionRefused, open_tree
    if open_tree():
        return None
    part = extensions.provided('unstored_shares', {'DEZK_EDITION': COMMERCIAL})
    if not callable(getattr(part, 'stop_each', None)) or type(getattr(part, 'STOP_REASONS', None)) is not dict:
        raise EditionRefused('The unstored_shares part is missing or malformed.')
    return part


def listed(member):
    part = unstored_shares()
    reasons = STOP_REASONS if part is None else {**STOP_REASONS, **part.STOP_REASONS}
    rows = list(PublishedPage.objects.filter(membership=member).defer('pending').order_by('state', '-created_at')[:40])
    now = timezone.now()
    lc = _lifecycle()
    expired = lc.expired_page_ids(rows, now) if lc is not None and rows else set()
    extra = lc.page_fields_many(rows, now) if lc is not None and rows else {}
    return [{'id': str(row.pk), 'title': row.title, 'kind': row.kind, 'state': row.state,
             'conversation': str(row.conversation) if row.conversation else '', 'path': row.path, 'follows': row.follows,
             'updated_at': row.updated_at.isoformat() if row.updated_at else '', 'link': link(row) if row.state == 'active' else '',
             'visibility': reach(row, now=now, expired=expired), 'bot': row.bot, 'waiting_at': row.pending_at.isoformat() if row.pending_at else '',
             'created_at': row.created_at.isoformat(), 'stopped_reason': reasons.get(row.stopped_reason, ''),
             **extra.get(row.pk, {})}
            for row in rows]


def _viewed(member, row, part):
    """ADR 0295 slice 4 (owner, 2026-11-18): a company member's view of a shared page or file gives its outcome
    fields (the share, the part and its digest; no title or file name) to the audit sink before the content, as a
    required record. A refused record refuses the view."""
    digest = row.slides_digest if part == 'slides' else row.digest
    audit_sink.emit(audit_sink.composed('page.view', {
        'tenant': str(row.membership.organization_id), 'member': str(member.pk), 'share': str(row.pk), 'part': part,
        'digest': digest, 'outcome': 'read'}, audit_sink.records()), required=True)


def _public_viewer(request, row):
    """The signed-in viewer's active membership of the share's company, or None. Owner choice (2026-11-18):
    an anonymous viewer of a public link has no record, and a tree without a record composer reads no viewer."""
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated or audit_sink.records() is None:
        return None
    return Membership.objects.filter(user=user, organization_id=row.membership.organization_id,
                                     status=Membership.Status.ACTIVE).first()


def _member(request):
    member = selected(request)
    if member is None:
        raise Http404
    return member


@never_cache
@login_required
@require_POST
def publish_api(request):
    member = _member(request)
    if len(request.body) > REQUEST_LIMIT:
        return JsonResponse({'error': 'This page is too large to publish.'}, status=400)
    try:
        page = publish(member, request.body)
    except PageRefused as refused:
        return JsonResponse({'error': str(refused)}, status=400)
    lc = _lifecycle()
    return JsonResponse({'id': str(page.pk), 'link': link(page), 'visibility': page.visibility,
                         **(lc.page_fields(page) if lc is not None else {})})


@never_cache
@login_required
@require_POST
def publish_file_api(request):
    """ADR 0280: the bytes of one shown file; its name, title and reach in headers."""
    from urllib.parse import unquote
    member = _member(request)
    length = request.META.get('CONTENT_LENGTH') or ''
    if not length.isdigit() or int(length) > FILE_LIMIT:
        return JsonResponse({'error': 'This file is too large to share.'}, status=413)
    try:
        follow = binding(request.headers.get('X-Conversation', ''), unquote(request.headers.get('X-Path', '')))
        options = _parse_share_options(request.headers.get('X-Share-Options', ''))
        page = publish_file(member, unquote(request.headers.get('X-File-Name', '')), unquote(request.headers.get('X-Title', '')),
                            request.headers.get('X-Visibility'), request.read(FILE_LIMIT + 1), follow,
                            bot=request.headers.get('X-Bot', ''), declared=request.content_type, options=options)
    except PageRefused as refused:
        return JsonResponse({'error': str(refused)}, status=400)
    lc = _lifecycle()
    return JsonResponse({'id': str(page.pk), 'link': link(page), 'visibility': page.visibility,
                         **(lc.page_fields(page) if lc is not None else {})})


@never_cache
@login_required
@require_GET
def pages_api(request):
    from .inbound_apps import public_allowed
    member = _member(request)
    lc = _lifecycle()
    return JsonResponse({'allowed': permits(member), 'public_allowed': public_allowed(member), 'pages': listed(member),
                         'company': company_pages(member), **(lc.pages_snapshot(member) if lc is not None else {})})


@never_cache
@login_required
@require_POST
def page_action_api(request, page, action):
    member = _member(request)
    if action == 'stop':
        stop(member, page)
    elif action == 'replace':
        replace(member, page)
    elif action in ('pause', 'follow'):
        set_follows(member, page, action == 'follow')
    elif action == 'slides':
        length = request.META.get('CONTENT_LENGTH') or ''
        try:
            if not length.isdigit() or int(length) > FILE_LIMIT:
                raise PageRefused('These slides cannot be shared.')
            set_slides(member, page, request.read(FILE_LIMIT + 1))
        except PageRefused as refused:
            return JsonResponse({'error': str(refused)}, status=400)
    elif action in ('company', 'public', 'publish-version', 'keep-version'):
        try:
            if action.endswith('-version'):
                publish_pending(member, page, action == 'publish-version')
            else:
                if len(request.body) > 4096:
                    raise PageRefused('Invalid share options.')
                try:
                    options = json.loads(request.body) if request.body else {}
                except ValueError:
                    raise PageRefused('Invalid share options.') from None
                if type(options) is not dict:
                    raise PageRefused('Invalid share options.')
                set_visibility(member, page, action, options=options)
        except PageRefused as refused:
            return JsonResponse({'error': str(refused)}, status=400)
    else:
        raise Http404
    return JsonResponse({'pages': listed(member)})


@never_cache
@login_required
@require_GET
def company_page_api(request, page):
    """A members-only page, or the member's own share, for the signed-in member's pane."""
    member = _member(request)
    rows = _viewable(member, page)
    if not rows:
        raise Http404
    row = rows[0]
    if row.kind != 'file':  # a file's bytes come from its file address, which gives them to the audit sink
        _viewed(member, row, 'page')
    live = _live(row, f'/pages/company/{row.pk}/version')
    if row.kind == 'file':
        return JsonResponse({'title': row.title, 'visibility': row.visibility, 'file': {'name': row.file_name, 'type': row.file_type, 'size': row.size,
                                                          'url': f'/pages/company/{row.pk}/file', **live, 'runs': runs(row),
                                                          **_slides(row, f'/pages/company/{row.pk}/slides')}})
    return JsonResponse({'title': row.title, 'visibility': row.visibility, **live, 'page': {'page': 1, 'title': row.title, 'source': row.source,
                                                              'module': row.module, 'data': row.data, 'runtime': row.runtime}})


def runs(row):
    """Owner, 2026-11-13: whether a shared HTML file with scripts runs in the run frame: when the
    owner's company lets the chat run pages (ADR 0224's one control). An application guard."""
    from .company_control_guards import interactive_pages
    return bool(interactive_pages(row.membership.organization))


def _live(row, check):
    """A viewer of a share that follows its file asks its check address for the version."""
    return {'version': row.digest, 'check': check} if row.path and row.follows else {}


def _slides(row, url):
    """Where a shared deck's slides are, and their size; {} without slides."""
    return {'slides': url, 'slides_size': row.slides_size} if row.slides_digest else {}


def _version(row):
    """The digest, and a file's size."""
    return {'version': row.digest, 'size': row.size} if row.kind == 'file' else {'version': row.digest}


@never_cache
@login_required
@require_GET
def company_version(request, page):
    """The version of a members-only share, with no content; any other share does not exist."""
    rows = _viewable(_member(request), page)
    if not rows:
        raise Http404
    return JsonResponse(_version(rows[0]))


@never_cache
@require_GET
def public_version(request, page_id):
    row = _public_row(page_id)
    if row is None:
        raise Http404
    response = JsonResponse(_version(row))
    response['X-Robots-Tag'] = 'noindex'
    return response


def _file_response(row, slides=False):
    """ADR 0280: the bytes of a shared file, as an opaque download that runs nothing.
    With `slides`, the PDF of the shared deck, named after it."""
    from urllib.parse import quote
    from django.http import FileResponse
    digest, size = (row.slides_digest, row.slides_size) if slides else (row.digest, row.size)
    if not digest:
        raise Http404
    try:
        # Streamed from the share store with its size, after the size and SHA-256 check.
        handle = share_store.open_checked(row.membership.organization_id, row.pk, digest, size)
    except (share_store.StoreUnavailable, OSError) as exc:
        log.warning('Shared file not served: page=%s reason=%s', str(row.pk)[:8], type(exc).__name__)
        raise Http404 from None
    response = FileResponse(handle, content_type='application/octet-stream')
    response['Content-Length'] = str(size)
    response['Content-Security-Policy'] = "sandbox; default-src 'none'"
    response['X-Content-Type-Options'] = 'nosniff'
    response['X-File-Type'] = 'application/pdf' if slides else row.file_type
    response['X-File-Name'] = quote(row.file_name.rsplit('.', 1)[0] + '.pdf' if slides else row.file_name)
    response['Content-Disposition'] = 'attachment'
    response['Referrer-Policy'] = 'no-referrer'
    return response


@never_cache
@login_required
@require_GET
def company_file(request, page, slides=False):
    member = _member(request)
    rows = _viewable(member, page)
    if not rows or rows[0].kind != 'file':
        raise Http404
    if slides and not rows[0].slides_digest:
        raise Http404
    _viewed(member, rows[0], 'slides' if slides else 'file')
    return _file_response(rows[0], slides)


def company_slides(request, page):
    return company_file(request, page, slides=True)


def _public_row(page_id):
    """The active public page or file of a link, or None. docs/editions.md decision 2f: a link older than the
    edition's longest life is None too, so it answers as a link that never existed."""
    from .company_controls import public_link_life
    rows = PublishedPage.objects.select_related('membership__organization').defer('pending').filter(
        page_id=page_id, state=PublishedPage.State.ACTIVE, visibility=InboundApp.Visibility.PUBLIC)
    life = public_link_life()
    now = timezone.now()
    if life is not None:
        rows = rows.filter(public_since__gt=now - life)
    row = rows.first()
    if row is None or not allows(row):
        return None
    if (lc := _lifecycle()) is not None and lc.page_expired(row, now):
        return None
    return row


@never_cache
@require_GET
def public_file(request, page_id, slides=False):
    row = _public_row(page_id)
    if row is None or row.kind != 'file' or slides and not row.slides_digest:
        raise Http404
    viewer = _public_viewer(request, row)
    if viewer is not None:
        _viewed(viewer, row, 'slides' if slides else 'file')
    response = _file_response(row, slides)
    response['X-Robots-Tag'] = 'noindex'
    return response


def public_slides(request, page_id):
    return public_file(request, page_id, slides=True)


class _StylesheetHrefParser(HTMLParser):
    """Extract the first stylesheet href from rendered frame asset HTML."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.href = ''

    def handle_starttag(self, tag, attrs):
        if self.href or tag.lower() != 'link':
            return
        values = {name.lower(): val or '' for name, val in attrs}
        rel_tokens = values.get('rel', '').lower().split()
        if 'stylesheet' in rel_tokens and values.get('href'):
            self.href = values['href']


def _page_kit_stylesheet_href(assets_html: str) -> str:
    parser = _StylesheetHrefParser()
    parser.feed(assets_html)
    parser.close()
    return parser.href


@never_cache
@require_GET
def public_page(request, page_id):
    """The public document: it starts the sandboxed page frame and sends it the kept module
    and data. A stopped page, a member who left, a company that turned publishing or
    pages off, or a members-only page answers 404 with no detail."""
    row = _public_row(page_id)
    viewer = None if row is None or row.kind == 'file' else _public_viewer(request, row)
    if viewer is not None:
        _viewed(viewer, row, 'page')
    if row is None:
        response = render(request, 'tenancy/published_page_gone.html', status=404)
    elif row.kind == 'file':
        # ADR 0280: the chat's renderers draw the file; the bytes come from the link's file address.
        # An HTML file with scripts runs in this site's run frame (`/files/run-frame/`).
        response = render(request, 'tenancy/published_file.html', {
            'title': row.title, 'updated': row.updated_at or row.created_at, 'follows': bool(row.path and row.follows), 'runs': runs(row), 'file': {'name': row.file_name, 'title': row.title, 'type': row.file_type,
                                         'size': row.size, 'url': f'/p/{row.page_id}/file', **_live(row, f'/p/{row.page_id}/version'), 'runs': runs(row),
                                         **_slides(row, f'/p/{row.page_id}/slides')}})
        response['Content-Security-Policy'] = (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "font-src 'self' data:; connect-src 'self'; worker-src 'self' blob:; frame-src 'self' blob:; object-src 'none'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        response['Referrer-Policy'] = 'no-referrer'
        response['X-Robots-Tag'] = 'noindex'
        return response
    else:
        try:
            assets_html = render_to_string('tenancy/page_frame_assets.html')
        except TemplateDoesNotExist:
            log.warning('tenancy/page_frame_assets.html missing when rendering public page %s.', page_id)
            assets_html = ''
        css_href = _page_kit_stylesheet_href(assets_html)
        if not css_href:
            log.warning('Could not find page-kit stylesheet href for public page %s.', page_id)
        from .company_control_guards import page_link_policy_for_published
        response = render(request, 'tenancy/published_page.html', {
            'title': row.title, 'updated': row.updated_at or row.created_at,
            'page_kit_css': css_href,
            'page': {'module': row.module, 'data': row.data, 'runtime': row.runtime,
                     'links': page_link_policy_for_published(row),
                     **_live(row, f'/p/{row.page_id}/version')}})
    # ADR 0280, an exception to ADR 0224: a document whose page follows its file may ask this
    # site for the version. The page runs in its own sandboxed frame, whose policy keeps connect-src 'none'.
    connect = "'self'" if row is not None and row.path and row.follows else "'none'"
    response['Content-Security-Policy'] = (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; frame-src 'self'; "
        f"img-src data:; connect-src {connect}; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
    response['Referrer-Policy'] = 'no-referrer'
    response['X-Robots-Tag'] = 'noindex'
    return response


def reconcile_store(now=None):
    """The part ``unstored_shares`` (an extension) first stops each active file share that has no stored
    copy; then this deletes the store files that no live share names. A share of a deleted member or company is not
    live. Returns counts and the shares whose stored file is missing; it names no file content and no member's path."""
    part = unstored_shares()
    stopped = 0 if part is None else part.stop_each(_stop)
    live = {}
    for row in PublishedPage.objects.filter(
            kind='file', state=PublishedPage.State.ACTIVE, membership__deleted_at__isnull=True,
            membership__organization__deleted_at__isnull=True).values(
            'pk', 'membership__organization_id', 'digest', 'previous_digest', 'slides_digest', 'pending_digest'):
        live[(str(row['membership__organization_id']), str(row['pk']))] = {
            row[key] for key in ('digest', 'previous_digest', 'slides_digest', 'pending_digest') if row[key]}
    result = share_store.reconcile(live, now=now)
    result['stopped'] = stopped
    if stopped or result['deleted'] or result['missing']:
        log.warning('Share store reconcile: stopped=%d deleted=%d missing=%d', stopped, result['deleted'],
                    len(result['missing']))
    return result
