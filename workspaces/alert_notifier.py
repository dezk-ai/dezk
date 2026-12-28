"""The alert notifier service (ADR 0097).

An operator-owned service that keeps members' push subscriptions, stores
private alert records, and delivers content-free Web Push events.
It holds the VAPID key; Django only registers devices and resolves alerts over
this service's socket, with the owner it derived from the session. A run never
calls it and never waits for it.

The owner checks are application guards over Django's session authorization;
the push endpoint allowlist (``web_push.endpoint_checked``) is an application
guard on this service's egress.
"""
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time
from types import MappingProxyType
from uuid import UUID, uuid4

from cryptography.hazmat.primitives import serialization

from .errors import ProviderDenied
from .mcp_write_approval import APPROVAL_SECONDS
from .web_push import push_request, subscription_checked, vapid_key, vapid_public

SUBSCRIPTION_DAYS = 30
SUBSCRIPTIONS_PER_MEMBER = 10
EVENT_DAYS = 7
HISTORY_PAGE = 50
PUSH_TTL = 3600
# A write approval of the member's own turn also shows as a card in the open chat. No service knows whether the
# member looks at that chat, so the push waits this long, and a decision in that time cancels it.
ATTENDED_PUSH_SECONDS = 15
# The source of the MCP write approvals, and the most open alerts that one read of it asks about.
APPROVALS, OPEN_APPROVALS = 'write-approvals', 200
# Retry delays after each failed attempt; six attempts over about an hour.
RETRY_DELAYS = (60, 120, 300, 600, 1200)
# Only explicit requests for attention become alerts; turn outcomes and
# clarification questions stay in chat.
# ADR 0131: a scheduled turn that stopped at its limits is an exception,
# because no member is watching it. ADR 0316 amendment of 2026-12-28 (Proposed): so is a question of
# background work, which waits for the member's answer. ``question-closed`` resolves its alert.
TURN_KINDS = {'bot-requested': 'bot-requested',
              'paused': 'turn-paused',
              'question-asked': 'clarification-required',
              'question-closed': 'question-closed'}
# Recognize legacy kinds from earlier launches, but do not create new failed-turn alerts or an alert for a
# clarification of a turn that a member started.
# ADR 0133, 2026-10-11: a routine paused because its room changed; its owner
# must approve it again. A later approval or end resolves the alert. A routine
# that ended because its room was deleted tells its owner once.
# A routine of a host assistant finished, stopped, or
# paused. Django's uid posts it directly; the control plane has no source.
# docs/editions.md: an extension may add kinds on this path with their default severity (the ``alert.kinds``
# hooks). The open edition adds none, so it refuses each other kind.
def _added_kinds():
    from .extensions import contribute
    return dict(contribute('alert.kinds'))


ADDED_KINDS = _added_kinds()
ASSISTANT_KINDS = frozenset({'admin-routine', 'sign-in-policy', *ADDED_KINDS})
KINDS = frozenset(TURN_KINDS.values()) - {'question-closed'} | {'turn-finished', 'turn-failed', 'clarification-required',
                                          'reconnect-required', 'routine-paused', 'routine-ended',
                                          'write-approval', 'write-approval-expired'} | ASSISTANT_KINDS
DEFAULT_SEVERITY = {'turn-finished': 'info', 'turn-failed': 'warning',
                    'reconnect-required': 'warning',
                    'clarification-required': 'info', 'bot-requested': 'info', 'turn-paused': 'warning',
                    'routine-paused': 'warning', 'routine-ended': 'info',
                    'write-approval': 'warning', 'write-approval-expired': 'warning',
                    'admin-routine': 'info', 'sign-in-policy': 'warning', **ADDED_KINDS}
ASSISTANT_TEXT_LIMIT = 200
# One reconnect alert a member and provider a day; each expired call is a row.
RECONNECT_QUIET_SECONDS = 86400


def _identifier(value):
    try:
        if str(UUID(value)) == value:
            return value
    except (ValueError, TypeError, AttributeError):
        pass
    raise ProviderDenied('Invalid alert request.')


def _owner(value):
    if type(value) is not dict or set(value) != {'tenant', 'subject'}:
        raise ProviderDenied('Invalid alert owner.')
    return {'tenant': _identifier(value['tenant']), 'subject': _identifier(value['subject'])}


def _digest(value):
    if not isinstance(value, str) or len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
        raise ProviderDenied('Invalid alert request.')
    return value


def severity_for(kind, proposed=None, added=MappingProxyType({})):
    """The severity of an alert of ``kind``; ``added`` is {kind: default severity} of the further source kinds of a
    notifier (``AlertNotifier.added_kinds``)."""
    if kind not in KINDS and kind not in added:
        raise ProviderDenied('Invalid alert kind.')
    if proposed is None:
        return added[kind] if kind in added else DEFAULT_SEVERITY[kind]
    if kind in ASSISTANT_KINDS and proposed in ('info', 'warning'):
        return proposed
    if kind != 'bot-requested' or type(proposed) is not str or proposed not in ('info', 'warning', 'critical'):
        raise ProviderDenied('Invalid alert severity.')
    return proposed


def _private_directory(path):
    path = Path(path)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ProviderDenied('Private alert directory required.')
    return path


def load_vapid_key(root):
    """The service's VAPID key, created on first start in a 0600 file."""
    path = _private_directory(root) / 'vapid.pem'
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        key = vapid_key()
        data = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption())
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(descriptor, 'wb') as target:
            target.write(data)
        return key
    with os.fdopen(descriptor, 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ProviderDenied('Private VAPID key required.')
        return serialization.load_pem_private_key(source.read(), password=None)


# A full read of every source, beside the change feeds.
FULL_PASS_SECONDS = 300

class AlertNotifier:
    """Registration and resolution for Django's uid; ingestion and delivery for the loop."""

    # The alert kind of the rows of each source that a connector service reads (``connector_source``).
    source_kinds = MappingProxyType({'reconnects': 'reconnect-required', APPROVALS: 'write-approval'})
    # {kind: default severity} of the further kinds of a subclass's ``source_kinds``.
    added_kinds = MappingProxyType({})

    def __init__(self, store, *, key, contact, web_uid, sources=(), send=None, clock=time.time, feeds=()):
        if type(web_uid) is not int or not isinstance(contact, str) or not contact.startswith(('mailto:', 'https://')):
            raise ProviderDenied('Invalid alert notifier configuration.')
        self.store, self.key, self.contact, self.web_uid = store, key, contact, web_uid
        # Each source is (name, read): read(after) returns {'latest', 'rows'}; see ``content_source``.
        self.sources, self.send, self.clock = tuple(sources), send, clock
        # Change feeds name the companies whose sources changed;
        # cursors are cached because this loop is their only writer.
        self.feeds, self.feed_state, self.cursors = tuple(feeds), {}, {}
        # {source: {row: event}} of the open write approval alerts. A request ends with no new row, so a source with
        # an open alert is read on each pass.
        self.waiting = {}

    @classmethod
    def served(cls, call, tenants, connectors=()):
        """The sources and change feeds of a set of companies, as the keywords of the notifier and of ``serve``."""
        return {'sources': served_sources(call, tenants, connectors, cls.source_kinds),
                'feeds': served_feeds(call, tenants, connectors, cls.source_kinds)}

    def serve(self, sources, feeds=()):
        """Replace the sources for a grown company set (ADR 0097, amendment
        2026-10-12). Cursors stay per source name."""
        self.sources = tuple(sources)
        self.feeds = tuple(feeds)

    def changed_sources(self):
        """The source names whose feed reports a change. A feed that
        is new, restarted or unavailable names all of its sources; with no
        feeds the answer is None, which reads every source."""
        if not self.feeds:
            return None
        names = set()
        for key, call, by_tenant in self.feeds:
            boot, after = self.feed_state.get(key, (None, None))
            try:
                page = call({'action': 'alerts.changes', 'after': after if boot is not None else None})
                if type(page) is not dict or type(page.get('tenants')) is not list or type(page.get('position')) is not int:
                    raise ProviderDenied('Invalid alert change page.')
            except (ProviderDenied, OSError) as exc:
                print(f"{time.strftime('%H:%M:%S')} alert changes {key.split(':')[0]}: {type(exc).__name__}",
                      file=sys.stderr, flush=True)
                self.feed_state.pop(key, None)
                names.update(name for group in by_tenant.values() for name in group)
                continue
            if page.get('boot') != boot:
                names.update(name for group in by_tenant.values() for name in group)
            else:
                names.update(name for tenant in page['tenants'] for name in by_tenant.get(tenant, ()))
            self.feed_state[key] = (page.get('boot'), page['position'])
        return names

    def _settled(self, owner):
        """The state that a subclass reads before the history of ``owner``; the open notifier reads none."""
        return None

    def _history_fields(self, owner, rows, events, settled):
        """The further fields of a history page, which a subclass may add to its ``events``; the open notifier has
        none."""
        return {}

    def _resolve_grants(self, db, tenant, subject, grants):
        """Resolve the open reconnect alerts of these grants: the member
        reconnected or revoked them, or a later read succeeded."""
        resolved = 0
        for grant in grants:
            events = db.grant_events(tenant, subject, grant)
            db.resolve_events(tenant, subject, events, self.clock(), pending_only=True)
            resolved += len(events)
        return resolved

    # --- Django's actions -------------------------------------------------

    def handle(self, request, uid):
        if uid != self.web_uid:
            raise ProviderDenied('Alert caller denied.')
        if type(request) is not dict:
            raise ProviderDenied('Invalid alert request.')
        action = request.get('action')
        if request == {'action': 'alerts.key'}:
            return {'public_key': vapid_public(self.key)}
        if action == 'alerts.register' and set(request) == {'action', 'owner', 'device', 'subscription', 'session'}:
            return self.register(_owner(request['owner']), _identifier(request['device']),
                                 subscription_checked(request['subscription']), _digest(request['session']))
        if action == 'alerts.unregister' and set(request) == {'action', 'owner', 'device'}:
            owner = _owner(request['owner'])
            with self.store.operations() as db:
                db.end_subscriptions(owner['tenant'], owner['subject'], device=_identifier(request['device']))
            return {'ended': True}
        if action == 'alerts.end' and set(request) in ({'action', 'owner'}, {'action', 'owner', 'session'}):
            # Sign-out ends the session's devices; an end without a session
            # ends every device of the member.
            owner = _owner(request['owner'])
            session = _digest(request['session']) if 'session' in request else None
            with self.store.operations() as db:
                ended = db.end_subscriptions(owner['tenant'], owner['subject'], session=session)
            return {'ended': ended}
        if action == 'alerts.post' and set(request) == {'action', 'owner', 'kind', 'routine', 'run', 'text',
                                                        'severity'}:
            return self._post_assistant(request)
        if action == 'alerts.history' and set(request) == {'action', 'owner', 'before'}:
            owner, before = _owner(request['owner']), request['before']
            if before is not None and (type(before) is not int or before < 1):
                raise ProviderDenied('Invalid alert history cursor.')
            settled = self._settled(owner)
            with self.store.operations(readonly=True) as db:
                rows = db.history(owner['tenant'], owner['subject'], before or 2**63-1,
                                  self.clock() - EVENT_DAYS * 86400, HISTORY_PAGE+1)
                unread = db.unread(owner['tenant'], owner['subject'], self.clock() - EVENT_DAYS * 86400)
            events = [{'event': row[1], 'kind': row[2], 'created': row[3],
                                'text': row[4], 'markdown': row[5],
                                'severity': row[6] or severity_for(row[2], added=self.added_kinds),
                                'read': row[7] is not None,
                                'conversation': row[8],
                                **({'grant': row[11]} if row[2] == 'reconnect-required' and row[11] else {}),
                                **({'routine': row[12]} if row[2] in ASSISTANT_KINDS and row[12] else {})}
                               for row in rows[:HISTORY_PAGE]]
            fields = self._history_fields(owner, rows, events, settled)
            return {'events': events,
                    'before': rows[HISTORY_PAGE-1][0] if len(rows) > HISTORY_PAGE else None,
                    'unread': unread, **fields}
        if action == 'alerts.read' and set(request) == {'action', 'owner', 'event'}:
            owner = _owner(request['owner'])
            with self.store.operations() as db:
                changed = db.mark_read(owner['tenant'], owner['subject'], _identifier(request['event']),
                                       self.clock(), self.clock() - EVENT_DAYS * 86400)
            if not changed:
                raise ProviderDenied('Alert not found.')
            return {'read': True}
        if action == 'alerts.delete' and set(request) == {'action', 'owner', 'event'}:
            owner, event = _owner(request['owner']), _identifier(request['event'])
            with self.store.operations() as db:
                row = db.event(owner['tenant'], owner['subject'], event, self.clock() - EVENT_DAYS * 86400)
                if row is None:
                    raise ProviderDenied('Alert not found.')
                db.delete_event(owner['tenant'], owner['subject'], event)
            return {'deleted': True}
        if action == 'alerts.delete_all' and set(request) == {'action', 'owner'}:
            owner = _owner(request['owner'])
            with self.store.operations() as db:
                deleted = db.delete_all(owner['tenant'], owner['subject'])
            return {'deleted': deleted}
        if action == 'alerts.resolve_grants' and set(request) == {'action', 'owner', 'grants'}:
            owner, grants = _owner(request['owner']), request['grants']
            if type(grants) is not list or not 1 <= len(grants) <= 32:
                raise ProviderDenied('Invalid alert request.')
            grants = [_identifier(grant) for grant in grants]
            with self.store.operations() as db:
                return {'resolved': self._resolve_grants(db, owner['tenant'], owner['subject'], grants)}
        if action == 'alerts.resolve' and set(request) == {'action', 'owner', 'event'}:
            owner = _owner(request['owner'])
            event = _identifier(request['event'])
            with self.store.operations() as db:
                row = db.event(owner['tenant'], owner['subject'], event, self.clock() - EVENT_DAYS * 86400)
                if row is None:
                    raise ProviderDenied('Alert not found.')
                db.mark_read(owner['tenant'], owner['subject'], event, self.clock(),
                             self.clock() - EVENT_DAYS * 86400)
            return {'conversation': row[0], 'kind': row[1]}
        raise ProviderDenied('Invalid alert request.')

    def _post_assistant(self, request):
        """One alert for a routine run of a host
        assistant, from Django's uid. A run posts once: the routine and run
        number are the event's source and row, so a repeat is ignored. The
        text is plain and bounded; the page links the routine by its kind."""
        owner, kind, run, text = _owner(request['owner']), request['kind'], request['run'], request['text']
        if kind not in ASSISTANT_KINDS or type(run) is not int or not 0 < run < 2**53:
            raise ProviderDenied('Invalid alert request.')
        if type(text) is not str or not text.strip() or len(text) > ASSISTANT_TEXT_LIMIT:
            raise ProviderDenied('Invalid alert request.')
        routine, severity = _identifier(request['routine']), severity_for(kind, request['severity'])
        from .desktop_alert_tools import alert_text
        text = alert_text(text)
        event = str(uuid4())
        with self.store.operations() as db:
            inserted = db.insert_event((event, f'assistant:{routine}', run, owner['tenant'], owner['subject'],
                                        kind, None, self.clock(), text, None, severity, routine, None))
            if inserted:
                db.queue(event, owner['tenant'], owner['subject'], self.clock())
        return {'posted': bool(inserted)}

    def register(self, owner, device, subscription, session):
        now = self.clock()
        with self.store.operations() as db:
            db.register((owner['tenant'], owner['subject'], device, subscription['endpoint'],
                         subscription['keys']['p256dh'], subscription['keys']['auth'], session, now,
                         now + SUBSCRIPTION_DAYS * 86400), SUBSCRIPTIONS_PER_MEMBER)
        return {'registered': True, 'expires': now + SUBSCRIPTION_DAYS * 86400}

    # --- the loop ---------------------------------------------------------

    def ingest(self, names=None):
        """Read each source past its cursor and record one event per new row.
        With ``names``, read only those sources."""
        created = 0
        for name, read in self.sources:
            if names is not None and name not in names and not self.waiting.get(name):
                continue
            approvals = name.startswith(APPROVALS + ':')
            position_before = self.cursors.get(name)
            if position_before is None:
                with self.store.operations(readonly=True) as db:
                    position_before = db.cursor(name)
                    if approvals:
                        self.waiting[name] = db.open_approvals(name, OPEN_APPROVALS)
            try:
                page = read(position_before, sorted(self.waiting[name])) if approvals else read(position_before)
                latest, items = int(page['latest']), page['rows']
                if type(items) is not list:
                    raise ProviderDenied('Invalid alert source page.')
            except (ProviderDenied, OSError, KeyError, TypeError, ValueError) as exc:
                # One unavailable source never stops the others; its cursor waits.
                print(f"{time.strftime('%H:%M:%S')} alert source {name.split(':')[0]}: {type(exc).__name__}",
                      file=sys.stderr, flush=True)
                continue
            if position_before is not None and not items and latest <= position_before:
                self.cursors[name] = position_before
                continue  # Nothing new: no cursor write.
            with self.store.operations() as db:
                current = db.cursor(name)
                if current is None:
                    # The first read starts at the source's latest row: history raises no alerts.
                    db.start_cursor(name, latest)
                    self.cursors[name] = latest
                    continue
                position = max(current, latest)
                for item in items:
                    try:
                        created += self._record(db, name, item)
                    except (ProviderDenied, KeyError, TypeError, ValueError) as exc:
                        # A malformed row is skipped, never retried forever.
                        print(f"{time.strftime('%H:%M:%S')} alert source {name.split(':')[0]}: "
                              f"row skipped: {type(exc).__name__}", file=sys.stderr, flush=True)
                db.advance_cursor(name, position)
                waiting = db.open_approvals(name, OPEN_APPROVALS) if approvals else None
            if approvals:
                self.waiting[name] = waiting
            self.cursors[name] = position
        return created

    def _record(self, db, name, item):
        """Record one source row as an event with its pending deliveries."""
        if type(item) is not dict:
            raise TypeError('alert row')
        kind = item['kind']
        if kind == 'routine-resolved':
            # The routine was approved again or ended: its pause alert is done.
            routine = _identifier(item['routine'])
            events = db.routine_events(name, item['tenant'], item['subject'], routine)
            db.resolve_events(item['tenant'], item['subject'], events, self.clock(), pending_only=True)
            return 0
        if kind == 'question-closed':
            events = db.question_events(name, item['tenant'], item['subject'], _identifier(item['turn']))
            db.resolve_events(item['tenant'], item['subject'], events, self.clock(), pending_only=True)
            return 0
        if kind == 'reconnect-resolved':
            # ADR 0097 amendment 2026-10-11: a later read under the same grant.
            self._resolve_grants(db, item['tenant'], item['subject'], [_identifier(item['grant'])])
            return 0
        source = name
        if kind in ('write-approval-ended', 'write-approval-expired'):
            # The request no longer waits: its alert is done. An unattended one that expired says so once, unless the
            # member deleted its alert.
            event = self.waiting[name].get(item['id'])
            if event is not None:
                if db.event(item['tenant'], item['subject'], event, 0) is None:
                    return 0
                db.resolve_events(item['tenant'], item['subject'], [event], self.clock(), pending_only=True)
            source = f'{name}:expired'
        if (kind not in KINDS and kind not in self.added_kinds or kind == 'turn-failed'
                or kind == 'clarification-required' and item.get('turn') is None):
            return 0
        grant = _identifier(item['grant']) if kind == 'reconnect-required' and item.get('grant') else None
        if kind == 'reconnect-required' and db.reconnect_exists(
                name, item['subject'], kind, grant, self.clock() - RECONNECT_QUIET_SECONDS):
            return 0
        alert_message = (item.get('text') if kind in ('bot-requested', 'turn-paused',
                                                      'routine-paused', 'routine-ended') else None)
        if kind in ('routine-paused', 'routine-ended') and alert_message is None:
            return 0
        if alert_message is not None:
            from .desktop_alert_tools import alert_text
            alert_message = alert_text(alert_message)
        event = str(uuid4())
        alert_markdown = item.get('markdown') if kind == 'bot-requested' else None
        if alert_markdown is not None:
            from .desktop_alert_tools import alert_markdown as checked_markdown
            alert_markdown = checked_markdown(alert_markdown)
        # The time of a waiting request is when it began to wait, so its push ends with it also after a late read.
        created = (min(self.clock(), item['expires_at'] - APPROVAL_SECONDS)
                   if kind == 'write-approval' and 'expires_at' in item else self.clock())
        inserted = db.insert_event((event, source, item['id'], item['tenant'], item['subject'], kind,
                                    item.get('conversation'), created, alert_message, alert_markdown,
                                    severity_for(kind, item.get('severity'), self.added_kinds),
                                    # The routine that paused, or the turn that waits for an answer.
                                    _identifier(item['routine'] if kind == 'routine-paused' else item['turn'])
                                    if kind in ('routine-paused', 'clarification-required') else None, grant))
        if not inserted:
            return 0
        attended = kind == 'write-approval' and item.get('unattended') is not True
        db.queue(event, item['tenant'], item['subject'], self.clock() + (ATTENDED_PUSH_SECONDS if attended else 0))
        return 1

    def deliver(self):
        """Send each due delivery once; retry, end or give up by the answer."""
        now = self.clock()
        with self.store.operations(readonly=True) as db:
            due = db.due(now)
        outcomes = []
        for event, tenant, subject, device, attempts, kind, endpoint, p256dh, auth, created in due:
            # A push about a waiting request is urgent, and of no use after the request has ended.
            ttl, urgency = ((int(created + APPROVAL_SECONDS - now), 'high') if kind == 'write-approval'
                            else (PUSH_TTL, 'normal'))
            if endpoint is None or ttl <= 0:
                self._finish(event, device, 'ended')
                continue
            try:
                url, headers, body = push_request(self.key, {'endpoint': endpoint, 'keys': {'p256dh': p256dh, 'auth': auth}},
                                                  {'v': 1, 'event': event, 'kind': kind}, subject=self.contact,
                                                  ttl=ttl, urgency=urgency)
                status = self.send(url, headers, body)
            except ProviderDenied:
                status = None
            except OSError:
                status = 0
            outcomes.append((kind, status))
            if status is not None and 200 <= status < 300:
                self._finish(event, device, 'sent')
            elif status in (404, 410):
                with self.store.operations() as db:
                    db.end_subscriptions(tenant, subject, device=device)
                self._finish(event, device, 'ended')
            elif status is not None and (status == 0 or status == 429 or status >= 500) and attempts < len(RETRY_DELAYS):
                with self.store.operations() as db:
                    db.retry(event, device, attempts + 1, now + RETRY_DELAYS[attempts])
            else:
                self._finish(event, device, 'failed')
            if status is None or not 200 <= status < 300:
                print(f"{time.strftime('%H:%M:%S')} alert delivery {kind}: {status}", file=sys.stderr, flush=True)
        return outcomes

    def _finish(self, event, device, state):
        with self.store.operations() as db:
            db.finish(event, device, state)

    def purge(self):
        now = self.clock()
        with self.store.operations() as db:
            db.purge(now, now - EVENT_DAYS * 86400)


def content_source(call, tenant):
    """A source over the content service's ``alerts.since`` read for one tenant."""
    tenant = _identifier(tenant)

    def read(after):
        page = call({'action': 'alerts.since', 'tenant': tenant, 'after': after})
        rows = []
        for item in page['rows']:
            kind = TURN_KINDS.get(item['outcome'])
            if kind is None:
                continue
            rows.append({'id': item['id'], 'tenant': tenant, 'subject': item['subject'],
                         'kind': kind, 'conversation': item['conversation'],
                         **{key: item[key] for key in ('text', 'markdown', 'severity', 'turn') if key in item}})
        return {'latest': page['latest'], 'rows': rows}
    return f'content:{tenant}', read


def routine_source(call, tenant):
    """A source over the content service's routine pause alerts for one tenant
    (ADR 0133, 2026-10-11): a pause raises an alert, a resolution retires it."""
    tenant = _identifier(tenant)

    def read(after):
        page = call({'action': 'alerts.since', 'tenant': tenant, 'source': 'routines', 'after': after})
        rows = []
        for item in page['rows']:
            if item['outcome'] not in ('routine-paused', 'routine-resolved', 'routine-ended'):
                continue
            rows.append({'id': item['id'], 'tenant': tenant, 'subject': item['subject'], 'kind': item['outcome'],
                         'routine': item['routine'], 'conversation': item.get('conversation'),
                         **({'text': item['text']} if 'text' in item else {})})
        return {'latest': page['latest'], 'rows': rows}
    return f'routines:{tenant}', read


def connector_source(call, tenant, provider, source, kinds=AlertNotifier.source_kinds):
    """A source over a connector service's ``alerts.since`` read: the rows of
    one of ``kinds`` (by default expired credentials and write approvals) for one provider."""
    tenant = _identifier(tenant)
    if source not in kinds or not isinstance(provider, str) or not provider.isalnum():
        raise ProviderDenied('Invalid alert source.')
    kind = kinds[source]

    def read(after, waiting=()):
        page = call({'action': 'alerts.since', 'tenant': tenant, 'source': source, 'after': after,
                     **({'open': list(waiting)} if source == APPROVALS else {})})
        rows = []
        for item in page['rows']:
            # A reconnect opens Connections, so its row carries no conversation; the rows of each other kind do.
            row = {'id': item['id'], 'tenant': tenant, 'subject': item['subject'], 'kind': kind,
                   'conversation': None if source == 'reconnects' else item.get('conversation')}
            if source == APPROVALS:
                row['unattended'] = item.get('unattended') is True
                if 'expires_at' in item:
                    row['expires_at'] = item['expires_at']
                if item['outcome'] != 'waiting':
                    row['kind'] = ('write-approval-expired' if item['outcome'] == 'expired' and row['unattended']
                                   else 'write-approval-ended')
            if source == 'reconnects':
                # ADR 0097 amendment 2026-10-11: the grant a call used; a read
                # under a grant that once expired clears its alert.
                if item.get('grant'):
                    row['grant'] = item['grant']
                if item.get('outcome') == 'read':
                    row['kind'] = 'reconnect-resolved'
            rows.append(row)
        return {'latest': page['latest'], 'rows': rows}
    return f'{source}:{provider}:{tenant}', read


def send_push(url, headers, body, *, timeout=10):
    """One POST to an allowlisted push service; redirects are refused, never followed."""
    import urllib.request
    import urllib.error

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, data=body, headers=headers, method='POST')
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def served_sources(call, tenants, connectors=(), kinds=AlertNotifier.source_kinds):
    """The sources for a set of companies (ADR 0097, amendment 2026-10-12).
    Every source names its own company in each read and records each row under
    it, so one company's source never records another's."""
    from .service_rpc import rpc
    sources = [content_source(call, tenant) for tenant in tenants]
    sources += [routine_source(call, tenant) for tenant in tenants]
    # ADR 0097: connector services answer the rows of their sources, such as expired credentials.
    for connector in connectors:
        connector_call = (lambda socket, uid: lambda request: rpc(socket, request, expected_uid=uid))(
            connector['socket'], connector['uid'])
        sources.extend(connector_source(connector_call, tenant, connector['provider'], source, kinds)
                       for tenant in tenants for source in connector['sources'])
    return sources


def served_feeds(call, tenants, connectors=(), kinds=AlertNotifier.source_kinds):
    """One change feed per service that writes alert source rows,
    with the source names of each company it can mark."""
    from .service_rpc import rpc
    feeds = [('content', call, {tenant: [content_source(call, tenant)[0], routine_source(call, tenant)[0]]
                                for tenant in tenants})]
    for connector in connectors:
        connector_call = (lambda socket, uid: lambda request: rpc(socket, request, expected_uid=uid))(
            connector['socket'], connector['uid'])
        feeds.append((f"{connector['provider']}:{connector['socket']}", connector_call,
                      {tenant: [connector_source(connector_call, tenant, connector['provider'], source, kinds)[0]
                                for source in connector['sources']] for tenant in tenants}))
    return feeds


def served_companies(path, current):
    """The companies to serve: ``current`` and those the launcher's private set
    file adds (ADR 0097, amendment 2026-10-12). Only the launcher writes the
    file, from the world's assignments; the set only grows. A missing,
    malformed or foreign file leaves ``current`` unchanged."""
    current = list(current)
    if path is None:
        return current
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return current
    except OSError as exc:
        print(f"{time.strftime('%H:%M:%S')} alert companies: {type(exc).__name__}", file=sys.stderr, flush=True)
        return current
    try:
        with os.fdopen(descriptor, 'rb') as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise ProviderDenied('Private alert company set required.')
            value = json.loads(source.read(1 << 20))
        if type(value) is not dict or set(value) != {'tenants'} or type(value['tenants']) is not list:
            raise ProviderDenied('Invalid alert company set.')
        added = [_identifier(tenant) for tenant in value['tenants']]
    except (ProviderDenied, OSError, ValueError) as exc:
        print(f"{time.strftime('%H:%M:%S')} alert companies: {type(exc).__name__}", file=sys.stderr, flush=True)
        return current
    return list(dict.fromkeys(current + added))


def _notifier_class():
    """The notifier of this tree: the open one, or the notifier part (``provided``) that a tree with extensions gives,
    which adds the actions and history fields of its connectors; such a tree without the part refuses."""
    from .edition import COMMERCIAL, open_tree
    from .extensions import provided
    return AlertNotifier if open_tree() else provided('notifier_extension', {'DEZK_EDITION': COMMERCIAL})


def service_process(config):
    """Serve Django's actions and run ingestion and delivery on one loop."""
    from .service_rpc import rpc, serve
    root = _private_directory(config['root'])
    from .alert_selection import open_alert_store
    if ('database_profile_fd' in config) != ('database_selection_sha256' in config):
        raise ProviderDenied('Alert database configuration is incomplete.')
    store = open_alert_store(root, config.get('database_profile_fd'), config.get('database_selection_sha256'))
    content = config['content']
    call = lambda request: rpc(content['socket'], request, expected_uid=content['uid'])
    connectors = config.get('connectors', [])
    # ADR 0097 amendment 2026-10-12: the launcher's companies, from world state.
    companies = config.get('companies')
    served = served_companies(companies, [_identifier(tenant) for tenant in config['tenants']])
    notifier_class = _notifier_class()
    notifier = notifier_class(store, key=load_vapid_key(root), contact=config['contact'], web_uid=config['web_uid'],
                              send=send_push, **notifier_class.served(call, served, connectors))

    def loop():
        last_purge = last_full = 0
        nonlocal served
        while True:
            try:
                current = served_companies(companies, served)
                if current != served:
                    # A company made ready while the world runs: its new
                    # sources start as every source does at a start.
                    notifier.serve(**notifier_class.served(call, current, connectors))
                    served, last_full = current, 0
                # Read only changed companies' sources; a full pass
                # at start, after growth and every FULL_PASS_SECONDS.
                if time.time() - last_full >= FULL_PASS_SECONDS:
                    notifier.changed_sources()  # Keep the feed positions current.
                    notifier.ingest()
                    last_full = time.time()
                else:
                    notifier.ingest(notifier.changed_sources())
                notifier.deliver()
                if time.time() - last_purge > 3600:
                    notifier.purge(); last_purge = time.time()
            except Exception as exc:
                # The loop is the only ingester: any failure is logged and the
                # next pass retries, so it never dies silently.
                print(f"{time.strftime('%H:%M:%S')} alert loop: {type(exc).__name__}", file=sys.stderr, flush=True)
            time.sleep(config.get('interval', 5))
    threading.Thread(target=loop, daemon=True, name='alert-loop').start()
    with serve(config['socket'], notifier, config.get('gid')) as server:
        server.serve_forever(poll_interval=.1)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    service_process(json.loads(parser.parse_args().config.read_text()))
