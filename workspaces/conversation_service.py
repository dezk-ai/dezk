"""Private content/publication transport for the controlled ADR 0021 profile.

Unix peer credentials authenticate distinct publisher and content-adapter
roles. This is not a public chat API, dispatch service, or model broker.
"""
from .identifiers import json_copy
from contextlib import ExitStack, nullcontext
import functools
import logging
import json
import os
import sqlite3
import threading
import time
from types import MappingProxyType
from uuid import uuid4

from .conversation_authority import ConversationAccess, ConversationKeyWindows
from .agent_message_tools import AGENT_MESSAGE_HOPS, FAILED_NOTE, delivered_answer, fitted
from .conversations import MESSAGE_LIMIT, ConversationStore, KeyChecks, TranscriptChecks, identifier
from .service_rpc import canonical, RPC_HISTORY_RESPONSE_LIMIT, RPC_RESPONSE_LIMIT
from .desktop_authority import canonical_bytes
from .alert_changes import alert_changes
from .errors import ProviderDenied

# ADR 0131: the host diagnostics that mean a turn stopped at its time or round
# limit. Since the amendment (2026-10-24) a paused scheduled turn is not
# continued; it alerts its owner once, and the member can press Continue.
SCHEDULE_LIMIT_FAILURES = frozenset({'turn-time-limit', 'tool-round-limit', 'model-answer-empty'})
# The host's codes for a scheduled turn whose computer did not start; the routine backs off.
SCHEDULE_START_FAILURES = frozenset({'computer-not-started', 'computer-start-timeout', 'computer-recovery-required'})
LIMITS_ALERT = 'A scheduled run paused at its limits: "{label}". Open the conversation to continue it.{relay}'
# ADR 0133, amendment: the member's Continue is an ordinary turn, so a
# routine's room does not get the continued answer.
LIMITS_RELAY_CLAUSE = ' Its room does not get the continued answer; you can share it there.'

# What the owner's edit form says beside a field whose bound has no wording of its own.
SCHEDULE_EDIT_REFUSALS = {'due': 'Enter a valid date and time.', 'until': 'Enter a valid end date and time.',
                          'every': 'Enter a valid interval.', 'calendar': 'Check the days and times.',
                          'prompt': 'Check the task.', 'name': 'Check the name.'}
from .schedule_store import AGENT_MESSAGE_SECONDS, LABEL_LIMIT, LATE_SECONDS, ScheduleRefused, routine_label, schedule_stops
from .activity_state import (CACHE_SECONDS, DEFAULT_REACH_DAYS, LOST_SECONDS, RANGES, REACH_DAYS, REACH_WARMUP_SECONDS,
                             STOP_SINCE_TOLERANCE,
                             RULES, STEP_SECONDS, WINDOW_SECONDS,
                             LiveRuns, bot_states)
from .skill_catalog_contract import ASSISTANT_SKILLS_REFUSED
from .skill_store import HUB_SKILLS_OFF, SkillRefused, hub_skills_offered
from .stream_wake import owner_key, room_key


def paused_alert_text(template, row, **values):
    """A paused alert with the routine's label cut to fit the alert text limits
    (200 characters and 400 UTF-8 bytes), so a long routine name or prompt never
    refuses the alert. A cut label ends with an ellipsis."""
    keep = LABEL_LIMIT
    while True:
        text = template.format(label=routine_label(row['name'], row['prompt'], limit=keep), **values)
        if keep <= 1 or (len(text) <= 200 and len(text.encode('utf-8')) <= 400):
            return text
        keep -= 1


def bounded_history_response(history, *, response_limit=RPC_RESPONSE_LIMIT):
    """Fit optional action previews inside the exact existing RPC wire limit."""
    result = json_copy(history)
    candidates = []
    for turn in result:
        actions = turn.get('actions', [])
        omitted = sum(action.get('omitted_after', 0) for action in actions)
        # A preview keeps its omitted_after, the place of a gap, so later steps keep their numbers.
        # actions_omitted still counts every step that is not sent.
        candidates.append(actions)
        turn['actions'] = []
        if actions or omitted:
            turn['actions_omitted'] = len(actions) + omitted
    size = len((canonical({'ok': True, 'result': result}) + '\n').encode('utf-8'))
    if size > response_limit:
        raise ProviderDenied('Conversation history exceeds the transport limit.')
    # Preserve current activity before optional previews from older turns.
    # The returned conversation and per-turn action ordering stay unchanged.
    for turn, actions in zip(reversed(result), reversed(candidates), strict=True):
        before = len(canonical(turn).encode('utf-8'))
        for action in actions:
            omitted = turn['actions_omitted']
            turn['actions'].append(action)
            if omitted == 1:
                del turn['actions_omitted']
            else:
                turn['actions_omitted'] = omitted - 1
            after = len(canonical(turn).encode('utf-8'))
            if size + after - before > response_limit:
                turn['actions'].pop()
                turn['actions_omitted'] = omitted
                break
            size += after - before
            before = after
    return result


def _smallest_size(turn):
    """The turn's encoded size with every action preview held back, as
    bounded_history_response first sizes it: its smallest possible size."""
    actions = turn.get('actions', [])
    omitted = sum(action.get('omitted_after', 0) for action in actions)
    stripped = {**turn, 'actions': []}
    if actions or omitted:
        stripped['actions_omitted'] = len(actions) + omitted
    return len(canonical(stripped).encode('utf-8'))


def bounded_history_page(page, *, response_limit=RPC_RESPONSE_LIMIT):
    """Keep complete newest turns reachable without exceeding the RPC envelope."""
    turns, next_before = page['turns'], page['next_before']
    # Dropping the oldest turn and re-fitting the rest, one turn at a time,
    # re-encoded the whole conversation for every turn dropped. Turns
    # whose newer remainder cannot fit even before any envelope are certainly
    # dropped, in one step; the loop below then fits the rest as before.
    remaining = sum(_smallest_size(turn) for turn in turns)
    skip = 0
    while skip < len(turns) - 1 and remaining > response_limit:
        remaining -= _smallest_size(turns[skip])
        skip += 1
    if skip:
        turns = turns[skip:]
        next_before = turns[0].get('cursor')
    while True:
        # The existing list fitter counts its own list and RPC envelope. Reserve
        # the additional page-object overhead, including its continuation cursor.
        overhead = len(canonical({'turns': [], 'next_before': next_before}).encode('utf-8')) - 2
        try:
            fitted = bounded_history_response(turns, response_limit=response_limit - overhead)
        except ProviderDenied:
            if len(turns) <= 1:
                # One turn alone is past the envelope: show it cut rather than
                # refuse the conversation (the product owner's page read "Chat
                # is unavailable" for a conversation whose newest answer was
                # larger than the envelope, 2026-09-21). The record is intact.
                turns = [_display_cut(turns[0], response_limit - overhead)]
                fitted = bounded_history_response(turns, response_limit=response_limit - overhead)
                return {'turns': fitted, 'next_before': next_before}
            turns = turns[1:]
            next_before = turns[0].get('cursor')
            continue
        return {'turns': fitted, 'next_before': next_before}


DISPLAY_CUT_NOTE = '\n\n[The rest of this answer is too large to show here.]'


def _display_cut(turn, response_limit):
    """A copy of ``turn`` whose text fits ``response_limit`` with actions and
    the trailing part of the answer removed; the note says so. Sizes are
    measured on the wire form (escaped, canonical), never on characters."""
    cut = json_copy(turn)
    cut['actions'] = []
    cut['display_cut'] = True
    # Citation spans describe the complete answer. A display-cut copy uses
    # the historical generic warning, not spans for text that is no longer here.
    cut.pop('citation_details', None)
    # Source titles and snippets are a display aid; the cut copy keeps the text instead.
    cut.pop('source_details', None)
    text = ''.join(chunk for chunk in cut.get('chunks', []) if isinstance(chunk, str))
    user = cut.get('text') if isinstance(cut.get('text'), str) else ''

    def wire(answer, question, note_on_question):
        value = {**cut, 'chunks': [answer + DISPLAY_CUT_NOTE] if answer else [],
                 'text': question + (DISPLAY_CUT_NOTE if note_on_question else '')}
        return len((canonical({'ok': True, 'result': [value]}) + '\n').encode('utf-8')), value
    question_cut = False
    size, value = wire(text, user, question_cut)
    # The answer goes first, a quarter at a time; the question only once the
    # answer is gone, and never below a line of it.
    while size > response_limit and (text or len(user) > 64):
        if text:
            text = text[:len(text) * 3 // 4] if len(text) > 4 else ''
        else:
            user = user[:max(64, len(user) * 3 // 4)]
            question_cut = True
        size, value = wire(text, user, question_cut)
    return value


# The companies whose records one content request thread keeps at most.
KEPT_RECORDS_LIMIT = 256


def extension_requests():
    """``{action: (closed request shapes, handler)}``: the content requests that the chat edge actions of an
    extension forward (``content`` of the ``chat_actions`` registry, ``workspaces.extensions``). The content service
    answers each one with ``handler(service, request)`` after its own login and key checks. The open edition has
    none, so the content service refuses each such request as an unknown operation. Read once per registry."""
    from .extensions import registry
    return _extension_requests(registry('chat_actions'))


@functools.cache
def _extension_requests(actions):
    from .edition import EditionRefused
    found = {}
    for entry in actions.entries():
        for name, part in entry.get('content', {}).items():
            if (name in found or type(part) is not tuple or len(part) != 2 or not callable(part[1])
                    or type(part[0]) is not tuple or any(type(shape) not in (set, frozenset) for shape in part[0])):
                raise EditionRefused('A content request of the chat_actions registry is malformed.')
            found[name] = part
    return MappingProxyType(found)


# The requests that the content publisher sends to the content service (node-backed content accepts no consumer
# session, snapshot or lease publication).
PUBLISHER_ACTIONS = frozenset({'schedule.standing', 'schedule.bind', 'room.sync', 'room.standing', 'room.bind'})


# One-release compatibility: a publisher of an older release sends this request for each company. An
# open content service takes it with an empty ``holds`` list and keeps nothing, so that a Community upgrade that starts
# the new content service before the new publisher does not refuse every company's preparation. Remove it once no
# supported Community release sends retention.sync.
FORMER_RETENTION_SYNC = 'retention.sync'
_FORMER_RETENTION_FIELDS = frozenset({'action', 'tenant', 'revision', 'conversation_days', 'issued_at', 'holds'})


def former_retention_request(request):
    """Whether ``request`` is the exact one-release :data:`FORMER_RETENTION_SYNC` request with no keep rule, which the
    agent effect service routes from the publisher to the content service (an open tree has no handler for it)."""
    return (request.get('action') == FORMER_RETENTION_SYNC and set(request) == _FORMER_RETENTION_FIELDS
            and request['holds'] == [])


def request_part():
    """The named providers part of the further requests of a tree with extensions, or None in the open tree.
    It gives further publisher requests (``publisher_requests``, ``{action: handler(service, request)}``), further
    consumer roles (``roles``, ``{role: classes()}``, see ``workspaces.bot_authority_service.role_classes``) and a
    conversation key source (``key_source(config)``). The open tree has none: its content service refuses every other
    publisher request, serves no other role and reads its keys in process. The tree decides, not the edition setting
    of the process: a tree with extensions that lacks the part refuses."""
    from .edition import COMMERCIAL, open_tree
    if open_tree():
        return None
    from .extensions import provided
    return provided('added_requests', {'DEZK_EDITION': COMMERCIAL})


def publisher_request(action):
    """The handler of a further publisher request ``action`` (:func:`request_part`), or None."""
    if action in PUBLISHER_ACTIONS or type(action) is not str:
        return None
    authority = request_part()
    return None if authority is None else authority.publisher_requests.get(action)


class ConversationService:
    turn_observer = None
    # The service roles of this class; an extension's subclass serves the further role that it gives.
    ROLES = frozenset({'content'})
    stream_wake = None
    # ADR 0178: one key release per shown file read. The first part's read keeps
    # the key for the file's later parts, bound to the owner and the file, for a
    # minute; the cookie is checked on every part as before. A read handle is not
    # authorization: one that names another owner or file is not found.
    SHOWN_READ_SECONDS = 60
    SHOWN_READS = 64

    def shown_file_part(self, store, owner, request):
        import secrets
        lock, reads = self.shown_reads_lock, self.shown_reads
        bound = (owner['tenant'], owner['subject'], request['conversation'], request['message'], request['file'])
        handle = request.get('read')
        if handle is not None and (type(handle) is not str or len(handle) != 32
                                   or any(c not in '0123456789abcdef' for c in handle)):
            raise ProviderDenied('Shown file not found.')
        now = time.monotonic()
        with lock:
            for stale in [key for key, item in reads.items() if item['expires'] <= now]:
                del reads[stale]
            item = reads.get(handle) if handle is not None else None
        if item is not None and item['bound'] == bound:
            data = store.shown_read(item['cipher'], owner['subject'], request['conversation'], request['message'],
                                    item['index'], item['meta'], request['part'])
            return {**item['meta'], 'part': request['part'], 'data': data, 'read': handle}
        cipher, index, meta = store.shown_open(owner['subject'], request['conversation'], request['message'],
                                               request['file'])
        data = store.shown_read(cipher, owner['subject'], request['conversation'], request['message'],
                                index, meta, request['part'])
        if meta['parts'] - 1 <= request['part']:
            return {**meta, 'part': request['part'], 'data': data}
        handle = secrets.token_hex(16)
        with lock:
            while len(reads) >= self.SHOWN_READS:
                del reads[min(reads, key=lambda key: reads[key]['expires'])]
            reads[handle] = {'bound': bound, 'cipher': cipher, 'index': index, 'meta': meta,
                             'expires': now + self.SHOWN_READ_SECONDS}
        return {**meta, 'part': request['part'], 'data': data, 'read': handle}

    REFRESHABLE_READS = frozenset({'history', 'history_page', 'changes', 'bots', 'bot_skills', 'bot_personal_skills',
                                  'schedules', 'turn_bot', 'skill_install_prepare', 'conversations', 'active', 'conversation_search', 'past_conversations',
                                  'rooms', 'room_history', 'room_changes'})

    def __init__(self, consumer, *, publisher_uid, caller_uid, role, content_root=None,
                 keys=None, initialize=False, platform_bot_version=None,
                 capabilities=None, alerts_uid=None, skill_catalog=None, skill_runtime_profile=None,
                 skill_catalog_authoring=None, observer_target=None,
                 content_database=None, skill_runtime_tools=()):
        from .skill_catalog_contract import runtime_tools_checked
        from .skill_catalog_snapshot import FreshSelections
        self.skill_runtime_tools = runtime_tools_checked(skill_runtime_tools)
        self.fresh_selections = FreshSelections()  # An internal issue
        if content_database is not None and (type(content_database) is not dict or role != 'content'
                or not content_root or initialize):
            raise ProviderDenied('Current content component capability requires existing schemas and supported publication.')
        self.content_database = None if content_database is None else dict(content_database)
        if publisher_uid == caller_uid or role not in self.ROLES:
            raise ProviderDenied('Distinct supported service roles required.')
        self.shown_reads_lock, self.shown_reads = threading.Lock(), {}
        self.consumer, self.publisher_uid, self.caller_uid = consumer, publisher_uid, caller_uid
        # ADR 0097: the notifier's uid reads finished turns by cursor and nothing else.
        if alerts_uid is not None and (type(alerts_uid) is not int or alerts_uid in (publisher_uid, caller_uid)):
            raise ProviderDenied('Distinct alert notifier uid required.')
        self.alerts_uid = alerts_uid
        # ADR 0059: the declared profile's ceiling on the user path's effects
        # (schedules, bot sharing); None means the service's full surface.
        self.capabilities = capabilities
        self.role, self.root, self.keys = role, content_root, keys or {}
        self.key_windows = ConversationKeyWindows() if role == 'content' else None
        # An extension's observer of turn states, opened for the service's target. The open edition has none and
        # refuses a target.
        self.turn_observer = None
        if observer_target is not None:
            if role != 'content' or not content_root:
                raise ProviderDenied('Content turn observer role required.')
            from .extensions import require_provided
            outcomes = require_provided('outcome_relay')
            if self.content_database is None:
                raise ProviderDenied('Current content database required.')
            self.turn_observer = outcomes.opened_relay(self.content_database, content_root, observer_target)
        # Set by the effects service: creates and records the conversation key
        # of an owner the service did not start with (enrolled after the world
        # started), with that owner's published login; None keeps the start
        # set closed.
        self.admit_key = None
        # Set by the effects service: the effects service of this content service, for the publisher requests of an
        # extension (:func:`request_part`).
        self.effects_service = None
        # Scheduled turns: the guest proposes through BotEffectsService,
        # the chat host wakes through the actions below; one store, this process.
        with ExitStack() as stores:
            if self.turn_observer is not None:
                stores.callback(self.turn_observer.close)
            if self.content_database is not None:
                from .content_database import open_content_schedules
                self.schedules = open_content_schedules(self.content_database, expected_uid=os.geteuid())
            else:
                # Schedules are only in the content database; a content
                # service without it has no schedules and never opens a SQLite file.
                self.schedules = None
            if self.schedules is not None:
                stores.callback(self.schedules.close)
            self.publication_lock = self.schedules.publication_lock if self.schedules is not None else threading.RLock()
            # Several bots for one owner (ADR 0052): the bot record and its versions
            # live here, next to the conversations they bind; the platform's pinned
            # version is the owner's default bot's first version.
            # ADR 0198: bots are in the content database only; no SQLite bot store remains.
            if self.content_database is not None:
                from .content_database import open_content_bots
                self.bots = open_content_bots(self.content_database, expected_uid=os.geteuid(), platform_version=platform_bot_version)
            else:
                self.bots = None
            if self.bots is not None:
                stores.callback(self.bots.close)
            self.platform_bot_version = platform_bot_version
            # Each member's default agent identifier once known; see ``default_bot``.
            self.default_bots, self.default_bots_lock = {}, threading.Lock()
            # Skills the owner attached to a conversation from the hub (ADR 0091):
            # host-fetched bundles next to the schedules, served to the guest as
            # untrusted tool results, never installed in the workspace by the host.
            # ADR 0198: skills are in the content database only; no SQLite skill store remains.
            if self.content_database is not None:
                from .content_database import open_content_skills
                self.skills = open_content_skills(self.content_database, expected_uid=os.geteuid())
            else:
                self.skills = None
            if self.skills is not None:
                stores.callback(self.skills.close)
            self.skill_catalog = skill_catalog
            self.skill_runtime_profile = skill_runtime_profile
            # Tenant bot rooms (ADR 0133): the control plane's rooms and members,
            # copied here by the publisher, and every room post.
            if self.content_database is not None:
                from .content_database import open_content_rooms
                self.rooms = open_content_rooms(self.content_database, expected_uid=os.geteuid())
            else:
                # Rooms are only in the content database.
                self.rooms = None
            if self.rooms is not None:
                stores.callback(self.rooms.close)
                if self.bots is not None:
                    # ADR 0254 amendment 2026-11-12: an agent can ask a room agent that no one asked there yet.
                    self.rooms.agent_labels = self.bots.activity_labels
            # A store opened per request takes this factory's kept
            # connection instead of a new TLS session each time.
            self.content_factory = None
            if self.content_database is not None:
                from .content_database import open_content_factory
                self.content_factory = open_content_factory(self.content_database, expected_uid=os.geteuid())
                stores.callback(self.content_factory.close)
            # Each request thread keeps the checked records of each company it opened.
            self.kept_records = threading.local()
            # Open pages wake on a change instead of polling for one.
            if self.content_database is not None:
                from .content_database import open_content_wake
                self.stream_wake = open_content_wake(self.content_database, expected_uid=os.geteuid())
                stores.callback(self.stream_wake.close)
            self.room_versions = {}
            self.skill_catalog_authoring = skill_catalog_authoring
            self.wall = time.time
            # Per-conversation change counters, in memory: a reader polls these
            # instead of the history itself, which costs a key release from the key source
            # on every call. Both writers (the owner's submit and cancel here, the
            # bot's effects in BotEffectsService) share this process. A restart
            # resets them, which only makes the next poll read once more.
            self.versions = {}
            self.versions_lock = threading.Lock()  # ADR 0056: several threads count changes
            # ADR 0052 amendment of 2026-11-12: the checked bot version of each run, read at its
            # first effect. Suspension refuses dispatch; a running turn keeps its version.
            self.run_versions = {}
            # A conversation's bot is written once when the conversation is created and never
            # changes, so it is read once. Ownership is checked on each call of conversation_bot.
            self.conversation_bots = {}
            # Decision A of the turn-statement review (owner, 2026-11-12): the key checks that passed.
            self.key_checks = KeyChecks()
            # Owner, 2026-11-13: the append check state of the turns that run in this process.
            self.transcript_checks = TranscriptChecks()
            # Decision D: the members whose notes are known to be on the host.
            self.notes_known = set()
            # ADR 0178: each company's unfinished runs, in memory, and one shared read per company.
            self.live_runs = LiveRuns()
            self.activity_cache = {}
            # ADR 0178: each company's activity history reach in days, as the publisher sent it.
            self.activity_reach = {}
            self.activity_lock = threading.Lock()
            self.store_lock = threading.Lock()  # ADR 0107: one runtime store creation at a time
            self._stores = stores.pop_all()

    def former_retention_sync(self, request):
        """The one-release answer to an older publisher's retention publication (:data:`FORMER_RETENTION_SYNC`): an
        exact request with no keep rule is a no-op, and any other request refuses as before."""
        if self.role != 'content':
            raise ProviderDenied('Publisher operation denied.')
        if set(request) != _FORMER_RETENTION_FIELDS or request['holds'] != []:
            raise ProviderDenied('Retention publication unavailable.')
        return {'holds': 0}

    def close(self):
        if self.key_windows is not None:
            self.key_windows.close()
        self._stores.close()

    def catalog_for(self, owner, bot):
        """Bind locally published revisions to this owner's current selections."""
        from .skill_catalog_snapshot import SkillCatalogSnapshot
        if self.skill_catalog is None or self.skill_runtime_profile is None or self.skills is None:
            raise ProviderDenied('Skill catalog unavailable.')
        catalog = self.skill_catalog(owner)
        if not isinstance(catalog, SkillCatalogSnapshot):
            raise ProviderDenied('Skill catalog unavailable.')
        catalog = self.fresh_selections.merged(catalog)
        kind = self.bots.kind_of(owner, bot) if self.bots is not None else None
        return catalog.with_selections(catalog.assistant_selections(bot, kind) if kind is not None
                                       else self.skills.bot_catalog_refs(owner, bot))

    def _assistant_bot_skills(self, owner, bot):
        """The Skills tab of an assistant bot: what its member chose, for reading. The identifier
        names no revision, so the page offers no update here."""
        from .tool_catalog import RunOwner
        try:
            effective = self.catalog_for(owner, bot).effective_skills(
                RunOwner(owner['tenant'], owner['subject'], str(uuid4())), bot, None, self.skill_runtime_profile)
        except (ProviderDenied, OSError, ValueError, TypeError):
            return []
        return [{'name': item.name, 'description': item.description, 'identifier': f'assistant:{item.name}',
                 'source': item.scope, 'trust_level': 'verified', 'scan_verdict': 'safe', 'digest': item.digest,
                 'selected': 0.0, 'unavailable': False} for item in effective if item.available]

    def access(self, session_digest):
        """The conversation access of a login session by digest, as the chat host
        (not a browser) names it; None when that session has ended."""
        try:
            content = self.consumer.session(session_digest)
        except ProviderDenied:
            return None
        value = content['payload']
        custody = self.consumer.custody_access(content)
        owner = value['owner']
        keys = self.keys.get((owner['tenant'], owner['subject']))
        if keys is None and custody is not None and self.admit_key is not None:
            keys = self.admit_key(owner, custody)
        if custody is None or keys is None:
            return None
        self.tenant_store(owner['tenant'])
        return content, ConversationAccess(self.consumer, content, custody, keys, self.key_windows)

    def open_conversation(self, tenant, *, authorize, resolve_key, owner=None):
        """``owner``: the member whose turns the store records; the service's turn observer, if any, observes them."""
        capability = getattr(self, 'content_database', None)
        if capability is None:
            # Conversations are only in the content database; no SQLite store remains.
            raise ProviderDenied('Current content database required.')
        from .content_database import open_content_conversations
        from .conversation_records import ConversationNamespaceMissing
        factory = getattr(self, 'content_factory', None)
        observe = None if owner is None or self.turn_observer is None else self.turn_observer.observer(owner)
        # A request thread reuses the records it opened for this company. Opening them ran the
        # binding and namespace checks; the namespace foreign keys refuse a write of a namespace
        # removed later (BoundNamespaceRecords). The store and its authorization are new.
        kept = None if factory is None else self.kept_records.__dict__.setdefault('records', {})
        records = None if kept is None else kept.get(tenant)
        if records is not None and not records._active:
            store = ConversationStore.from_records(records, authorize=authorize, resolve_key=resolve_key,
                                                   observe=observe, checked=False)
            store.kept_records, store.key_checks = True, self.__dict__.get('key_checks')
            store.transcript_checks = self.__dict__.get('transcript_checks')
            store.notes_known = self.__dict__.get('notes_known')
            return store
        try:
            store = open_content_conversations(capability, tenant, expected_uid=os.geteuid(),
                authorize=authorize, resolve_key=resolve_key, observe=observe,
                factory=factory)
        except ConversationNamespaceMissing:
            raise FileNotFoundError('Conversation namespace not registered.') from None
        if kept is not None:
            if len(kept) >= KEPT_RECORDS_LIMIT:
                kept.clear()
            kept[tenant], store.kept_records = store.records, True
        store.key_checks = self.__dict__.get('key_checks')
        store.transcript_checks = self.__dict__.get('transcript_checks')
        store.notes_known = self.__dict__.get('notes_known')
        return store

    def content_tenants(self, *, after, limit):
        """Registered content namespaces after ``after``, for the hourly pack; no content."""
        records = self.content_factory.open_backend()
        try:
            with records.transaction(readonly=True):
                return [row[0] for row in records._execute('''SELECT tenant FROM content_service.conversation_namespaces
                    WHERE tenant>%s ORDER BY tenant LIMIT %s''', (after, limit)).fetchall()]
        finally:
            records.close()

    def tenant_store(self, tenant):
        """ADR 0107: create a company's conversation store on the first request
        whose login resolved through that company's node binding. Callers pass
        only the owner of such a login, never a presented identifier."""
        if self.role != 'content' or not self.root:
            return
        if getattr(self, 'content_database', None) is None:
            raise ProviderDenied('Current content database required.')
        from .content_database import register_content_namespace
        # Namespace rows are never deleted, so this process registers each
        # tenant once, not on every request.
        registered = self.__dict__.setdefault('registered_tenants', set())
        with self.store_lock:
            if tenant not in registered:
                register_content_namespace(self.content_database, tenant, expected_uid=os.geteuid())
                registered.add(tenant)

    def wake(self, action, request):
        return ConversationService._wake(self, action, request)

    def _wake(self, action, request):
        """Host-side scheduling: ``schedule.due`` names the schedules whose
        time has come under a login that still stands, expiring the rest;
        ``schedule.wake`` submits one as a turn of its conversation, attributed to
        the schedule, and re-arms or retires it."""
        if self.schedules is None:
            raise ProviderDenied('Scheduling unavailable.')
        if action == 'schedule.standing':
            if set(request) != {'action'}:
                raise ProviderDenied('Content operation denied.')
            self.reconcile_schedules()
            return self.schedules.standing(self.wall()) + self.schedules.agent_messages_standing(self.wall())
        if action == 'schedule.bind':
            if set(request) != {'action', 'schedule', 'authority_digest', 'conversation'}:
                raise ProviderDenied('Content operation denied.')
            if self.schedules.agent_message(request['schedule']) is not None:
                return self.schedules.agent_message_bind(request['schedule'], request['authority_digest'])
            return self.schedules.bind(request['schedule'], request['authority_digest'], request['conversation'])
        if action == 'schedule.continue':
            stops = schedule_stops()
            failures, fields = (frozenset(), frozenset()) if stops is None else (stops.FAILURES, stops.FIELDS)
            if (not {'action', 'message'} <= set(request) <= {'action', 'message', 'failure'} | fields
                    or request.get('failure', 'turn-time-limit') not in (
                        SCHEDULE_LIMIT_FAILURES | failures | SCHEDULE_START_FAILURES)
                    or fields & set(request) and request.get('failure') not in failures):
                raise ProviderDenied('Content operation denied.')
            identifier(request['message'])
            self.agent_message_ended(request['message'])
            return self.continue_schedule(request['message'], request.get('failure'),
                                          **{name: request.get(name) for name in sorted(fields)})
        if action == 'schedule.due':
            if set(request) != {'action'}:
                raise ProviderDenied('Content operation denied.')
            # The 5 s poll repairs at most every REPAIR_SECONDS while nothing is
            # due; a due schedule is repaired before it is offered.
            now = self.wall()
            rows = self.schedules.due(now)
            if rows:
                self.reconcile_schedules()
                rows = self.schedules.due(now)
            else:
                # Repair can rebind a routine, but cannot make an empty poll due.
                self.reconcile_schedules(throttled=True)
            due = []
            for row in rows:
                # ADR 0133, 2026-10-11: a routine that posts to a room runs only
                # while its owner's approval of the room and its members stands.
                held = self.rooms.relay_state(row['id']) if self.rooms is not None else None
                if held == 'ended':
                    self.schedules.expire(row['id'], 'room-gone')
                    continue
                if held not in (None, 'active') and not (row['every'] is None and now - row['due'] > LATE_SECONDS):
                    self.schedules.skip(row['id'], now)
                    continue
                if now - row['due'] > LATE_SECONDS:
                    # A one-time routine still awaiting its room's
                    # approval expires on time too, not when approved late.
                    self.schedules.expire(row['id'], 'missed')
                    continue
                # ADR 0053: the schedule's standing authority, published by the
                # control plane; a schedule the publisher has not yet bound, or
                # whose authority is between eligibilities (a permission change),
                # simply waits. Only a schedule past its window expires here.
                if row['authority_digest'] is None:
                    continue
                found = self.access(row['authority_digest'])
                if found is None or found[0]['payload']['owner']['subject'] != row['subject']:
                    continue
                payload = found[0]['payload']
                due.append({'id': row['id'], 'conversation': row['conversation'], 'due': row['due'],
                            'owner': payload['owner'], 'session_digest': row['authority_digest'],
                            'permission_revision': payload['permission_revision']})
            self.end_finished_relays(now)
            return due
        if set(request) != {'action', 'schedule', 'request'}:
            raise ProviderDenied('Content operation denied.')
        self.reconcile_schedules()
        identifier(request['schedule'])
        identifier(request['request'])
        # ADR 0042, 2026-10-12: a wake that races the owner's pause is not due.
        row = self.schedules.pending_one(request['schedule'])
        if row is None or row['due'] > self.wall():
            raise ProviderDenied('Schedule not due.')
        if self.rooms is not None and self.rooms.relay_state(row['id']) not in (None, 'active'):
            raise ProviderDenied('Schedule not due.')
        found = self.access(row['authority_digest']) if row['authority_digest'] is not None else None
        if found is None:
            raise ProviderDenied('Schedule authority unavailable.')
        content, access = found
        owner = content['payload']['owner']
        if owner['subject'] != row['subject'] or owner['tenant'] != row['tenant']:
            raise ProviderDenied('Schedule owner conflicts.')
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                  owner=owner)
        try:
            message = store.submit(owner['subject'], row['conversation'], request['request'], row['prompt'],
                                   origin='schedule', preload_tools=json.loads(row['preload_tools']),
                                   routine=row['name'])
        finally:
            store.close()
        self.changed(owner, row['conversation'])
        self.schedules.fired(row['id'], message, now=self.wall())
        self.consumer.check(content)
        # ADR 0052: the wake runs under the conversation's bot, current at the wake.
        bot_version = None
        if self.bots is not None:
            try:
                bot_version = self.turn_bot_version({**owner, 'workspace': owner.get('workspace')}, row['conversation'])['bot_version']
            except ProviderDenied:
                bot_version = None
        return {'message': message, 'conversation': row['conversation'], 'owner': owner,
                'session_digest': row['authority_digest'],
                'permission_revision': content['payload']['permission_revision'], 'bot_version': bot_version}

    def agent_message_failed(self, row, state):
        """ADR 0260 section 4: a fixed note in the sender's conversation, and no model turn."""
        found = self.access(row['authority_digest']) if row['authority_digest'] is not None else None
        if found is not None:
            content, access = found
            store = self.open_conversation(row['tenant'], authorize=access.authorize, resolve_key=access.resolve_key)
            try:
                store.record_paused_alert(row['subject'], row['conversation'], row['message'], FAILED_NOTE,
                                          cause='agent-message')
            except ProviderDenied:
                pass  # The message still ends: a lost note must not start a turn.
            finally:
                store.close()
        return self.schedules.agent_message_state(row['id'], row['state'], state)

    def agent_message_ended(self, message):
        """A delivered turn ended: the target's answer becomes one reply, and a reply ends the chain."""
        row = self.schedules.agent_message_for_turn(message)
        if row is None:
            return
        if row['reply_turn'] == message:
            self.schedules.agent_message_state(row['id'], 'replying', 'done')
            return
        found = self.access(row['authority_digest']) if row['authority_digest'] is not None else None
        if found is None:
            self.agent_message_failed(row, 'failed')
            return
        store = self.open_conversation(row['tenant'], authorize=found[1].authorize, resolve_key=found[1].resolve_key)
        try:
            turn = store.history_turn(row['subject'], row['target_conversation'], message, required=False,
                                      include_requests=False)
            answer = delivered_answer(turn) if turn is not None else None
            finished = bool(answer)
            if finished:
                store.agent_message_answered(row, answer)
        finally:
            store.close()
        if finished:
            self.changed({'tenant': row['tenant'], 'subject': row['subject'], 'workspace': row['workspace']},
                         row['conversation'])
        else:
            self.agent_message_failed(row, 'failed')

    def agent_messages_due(self):
        """ADR 0260: the messages and replies that can start, each under its own bound authority.
        A message past its 24 hours ends with the fixed note instead."""
        due, now = [], self.wall()
        for row in self.schedules.agent_message_rows():
            if now >= row['created'] + AGENT_MESSAGE_SECONDS:
                self.agent_message_failed(row, 'expired')
                continue
            if row['state'] not in ('pending', 'answered') or row['authority_digest'] is None:
                continue
            found = self.access(row['authority_digest'])
            if found is None:
                continue
            owner = found[0]['payload']['owner']
            if owner['subject'] == row['subject'] and owner['tenant'] == row['tenant']:
                due.append({'id': row['id'], 'state': row['state'], 'owner': owner})
        return due

    def agent_message_wake(self, request):
        """Write one delivered turn in the current conversation of the agent that takes it, and
        queue nothing here: the host queues it as read-only. A retry of the request repeats nothing."""
        row = self.schedules.agent_message(request['id'])
        if row is None or row['state'] not in ('pending', 'answered') or row['authority_digest'] is None:
            raise ProviderDenied('Agent message not due.')
        reply = row['state'] == 'answered'
        found = self.access(row['authority_digest'])
        if found is None:
            raise ProviderDenied('Agent message authority unavailable.')
        content, access = found
        owner = content['payload']['owner']
        if owner['subject'] != row['subject'] or owner['tenant'] != row['tenant']:
            raise ProviderDenied('Agent message owner conflicts.')
        bot = row['sender_bot'] if reply else row['target_bot']
        default = self.default_bot(owner)
        try:
            version = self.bots.current(owner, bot)['bot_version']
        except ProviderDenied:
            self.agent_message_failed(row, 'failed')  # A suspended agent takes no turn.
            raise
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            conversation = next((item for current, item, _ in store.active_rows(owner['subject'], default_bot=default)
                                 if current == bot), None)
            if conversation is None:
                conversation = store.create(owner['subject'], bot=None if bot == default else bot, default_bot=default)
            text = fitted(store.agent_message_text(row, reply=reply), MESSAGE_LIMIT)
            hop = None
            if reply:
                # ADR 0260 amendment 2026-11-12: a message sent from a reply turn adds one to its count.
                sent = store.history_turn(owner['subject'], row['conversation'], row['message'], required=False,
                                          include_requests=False)
                hop = min((sent or {}).get('hop', 0) + 1, AGENT_MESSAGE_HOPS)
            message = store.submit(owner['subject'], conversation, request['request'], text,
                                   origin='agent-reply' if reply else 'agent-message',
                                   agent=row['target_name'] if reply else row['sender_name'], hop=hop)
        finally:
            store.close()
        if reply:
            self.schedules.agent_message_reply_woken(row['id'], message)
        else:
            self.schedules.agent_message_woken(row['id'], conversation, message)
        self.changed(owner, conversation)
        self.consumer.check(content)
        return {'message': message, 'conversation': conversation, 'owner': owner, 'read_only': True,
                'session_digest': row['authority_digest'], 'bot_version': version,
                'permission_revision': content['payload']['permission_revision']}

    def end_finished_relays(self, now):
        """A routine that will never run or post again (its one run
        fired and finished, or it was missed, expired or removed) ends its room
        relay through the same end that a cancel uses, so it stops counting
        against the owner's relay limit and resolves any pause alert."""
        if self.rooms is None:
            return
        relays = self.rooms.open_relays()
        if relays:
            for schedule, reason in self.schedules.finished(relays, now).items():
                self.rooms.end_relay(schedule, reason, now=now)

    def continue_schedule(self, message, failure=None, **fields):
        return ConversationService._continue_schedule(self, message, failure, **fields)

    def _continue_schedule(self, message, failure=None, **fields):
        """ADR 0131: record one turn-paused alert for a paused scheduled turn.
        The amendment (2026-10-24) ended the automatic continuation; the
        member can press Continue. ``failure`` is the host's diagnostic code for
        a turn that ended without a terminal answer. The reply keeps the
        ``continued`` field of the wire shape, now always False."""
        chain = self.schedules.chain(message)
        if chain is None:
            return {'continued': False}
        row = chain['schedule']
        found = self.access(row['authority_digest']) if row['authority_digest'] is not None else None
        if found is None:
            return {'continued': False}
        content, access = found
        owner = content['payload']['owner']
        if owner['subject'] != row['subject'] or owner['tenant'] != row['tenant']:
            raise ProviderDenied('Schedule owner conflicts.')
        if failure in SCHEDULE_START_FAILURES:
            # A routine whose computer does not start backs off; the routine shows why.
            self.schedules.computer_not_started(message, now=self.wall())
            return {'continued': False}
        stops = schedule_stops()
        if stops is not None and failure in stops.FAILURES:
            # docs/editions.md: an extension's stop records why the run stopped and alerts its owner.
            return stops.stop(self, message, failure, row, owner, access, **fields)
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                  owner=owner)
        try:
            turn = store.history_turn(owner['subject'], row['conversation'], message, include_details=False,
                                      required=False)
            if turn is None:
                return {'continued': False}
            if row['stopped_reason'] is not None and turn.get('outcome') == 'completed':
                self.schedules.stopped(message, None)
            # A read without details names the ``stopped`` mark as ``final_round``.
            answered = bool(''.join(turn['chunks']))
            paused = (turn.get('final_round') is True or turn['outcome'] == 'round_limit'
                      or (failure in SCHEDULE_LIMIT_FAILURES and not answered))
            if not paused:
                return {'continued': False}
            relay = (LIMITS_RELAY_CLAUSE
                     if self.rooms is not None and self.rooms.relay_room_name(row['id']) is not None else '')
            alerted = store.record_paused_alert(owner['subject'], row['conversation'], message,
                paused_alert_text(LIMITS_ALERT, row, relay=relay))
        finally:
            store.close()
        if alerted:  # A repeated ask records nothing and moves no change counter.
            self.changed(owner, row['conversation'])
        return {'continued': False, 'alerted': alerted}

    # The world-wide repair pass ran on every schedule poll (every 5 s from
    # every workspace host), opening a store per owner. It only repairs
    # a reset interrupted between the two stores; the reset itself repairs
    # its own owner at once. Only an idle due poll is throttled: standing
    # publication, wake, and a poll with a due schedule always repair first.
    REPAIR_SECONDS = 30
    _repaired_at = None

    def carry_skills(self, owner, store, previous, conversation, bot):
        """A context reset keeps the previous conversation's attachments (ADR
        0122, 2026-10-02). The source must be this owner's conversation with the
        same bot; any other source copies nothing, as a missing one does, so the
        reset reveals nothing about it. An application guard, not a boundary."""
        if self.skills is None or previous == conversation:
            return []
        if not store.owned(owner['subject'], previous):
            return []
        default = (self.default_bot(owner)
                   if self.bots is not None and self.platform_bot_version is not None else None)
        if (store.bot_of(owner['subject'], previous) or default) != (bot or default):
            return []
        return self.skills.carry(owner, previous, conversation)

    def reconcile_schedules(self, owner=None, store=None, throttled=False):
        """Repair a reset interrupted between the content and schedule stores.

        A moved routine waits without an authority digest until the publisher
        enrolls its new conversation. This read is safe to repeat.
        """
        if self.schedules is None:
            return
        if owner is None:
            now = time.monotonic()
            if (throttled and self._repaired_at is not None
                    and now - self._repaired_at < self.REPAIR_SECONDS):
                return
            self._repaired_at = now
        rows_by_owner = {}
        for row in self.schedules.repairs():
            rows_by_owner.setdefault((row['tenant'], row['subject'], row['workspace']), []).append(row)
        owners = ([owner] if owner is not None else [
            {'tenant': tenant, 'subject': subject, 'workspace': workspace}
            for tenant, subject, workspace in rows_by_owner])
        for current_owner in owners:
            identity = (current_owner['tenant'], current_owner['subject'], current_owner['workspace'])
            current_store = store if owner is not None else self.open_conversation(
                current_owner['tenant'], authorize=lambda *args: False,
                resolve_key=lambda *args: None)
            try:
                default = (self.default_bot(current_owner)
                           if self.bots is not None and self.platform_bot_version is not None else None)
                active = {bot: conversation for bot, conversation, _ in current_store.active_rows(
                    current_owner['subject'], default_bot=default)}
                for row in rows_by_owner.get(identity, ()):
                    if not current_store.owned(current_owner['subject'], row['conversation']):
                        continue
                    bot = row['bot'] or current_store.bot_of(current_owner['subject'], row['conversation']) or default
                    target = active.get(bot)
                    if target and self.schedules.rebind(current_owner, row['id'], row['conversation'], target):
                        self.changed(current_owner, target)
            finally:
                if current_store is not store:
                    current_store.close()

    def version(self, owner, conversation):
        with self.versions_lock:
            return self.versions.get((owner['tenant'], owner['subject'], conversation), 0)

    # --- rooms (ADR 0133) ---------------------------------------------------

    def room_action(self, action, request, owner, content):
        """A member's room reads and posts, under their current login. The room
        store decides membership and audience from the publisher's copy; a room
        the member is not in answers as not found."""
        if self.rooms is None:
            raise ProviderDenied('Rooms unavailable.')
        if self.capabilities is not None and not self.capabilities['shared_publication']:
            raise ProviderDenied('Rooms are unavailable in this profile.')
        self.consumer.check(content)
        tenant, subject = owner['tenant'], owner['subject']
        if action == 'rooms':
            return [self.named_bots(tenant, room) for room in self.rooms.visible(tenant, subject)]
        if action == 'room_reviews':
            # ADR 0178: one queue of the owner's answers awaiting review, across rooms.
            return self.rooms.reviews(tenant, subject)
        identifier(request['room'])
        if action == 'room_changes':
            with self.versions_lock:
                return {'version': self.room_versions.get((tenant, request['room']), 0)}
        if action == 'room_history':
            result = self.rooms.history(tenant, subject, request['room'], now=self.wall(), **(
                {'limit': request['limit']} if 'limit' in request else {}))
            result['room'] = self.named_bots(tenant, result['room'])
            return result
        if action == 'room_routine':
            # ADR 0133, 2026-10-10: the bot owner approves or declines a room
            # routine; the owner or its creator cancels it.
            result = self.rooms.routine_decision(tenant, subject, request['room'], request['routine'],
                                                 request['decision'], now=self.wall())
            self.room_changed(tenant, request['room'])
            return result
        if action == 'room_folder':
            return self.rooms.folder(tenant, subject, request['room'])
        if action == 'room_file':
            # ADR 0145 as amended by ADR 0178: a preview from a post's file chip names the post.
            return self.rooms.file_part(tenant, subject, request['room'], request['name'], request['part'],
                                        post=request.get('post'))
        if action == 'room_context_chunk':
            import base64
            import binascii
            try:
                data = base64.b64decode(request['data'], validate=True) if type(request['data']) is str else None
            except (binascii.Error, ValueError):
                data = None
            if data is None:
                raise ProviderDenied('Invalid room file part.')
            return self.rooms.upload_chunk(tenant, subject, request['room'], request['room_bot'], request['upload'],
                                           request['offset'], data, now=self.wall())
        if action in ('room_context', 'room_context_file', 'room_context_file_remove'):
            # ADR 0133, 2026-10-10: only the bot's owner gives it context for a room.
            if action == 'room_context':
                result = self.rooms.set_context(tenant, subject, request['room'], request['room_bot'],
                                                request['notes'], now=self.wall())
            elif action == 'room_context_file':
                data = self.rooms.take_upload(tenant, subject, request['room'], request['room_bot'],
                                              request['upload'], request['size'], request['sha256'])
                result = self.rooms.add_context_file(tenant, subject, request['room'], request['room_bot'],
                                                     request['name'], data, now=self.wall(), upload=request['upload'])
            else:
                result = self.rooms.remove_context_file(tenant, subject, request['room'], request['room_bot'],
                                                        request['name'], now=self.wall())
            self.room_changed(tenant, request['room'])
            return result
        if action == 'room_consent':
            # ADR 0133: the owner's review of an answer that drew on their sources.
            self.rooms.require_member(tenant, subject, request['room'])
            result = self.rooms.consent(tenant, subject, request['turn'], request['decision'], now=self.wall(),
                                        room=request['room'])
            self.room_changed(tenant, request['room'], owner=subject)
            return result
        ask, asks = request.get('ask'), request.get('asks')
        if asks is not None and (type(asks) is not list or not asks):
            raise ProviderDenied('Invalid room agents.')
        names = {}
        for value in ([ask] if ask is not None else asks or []):
            # A mention names an accepted bot of the room; its owner's bot name
            # is the content service's record, shown on the answer.
            bot = self.rooms.bot_in(tenant, subject, request['room'], value)
            names[value] = self.bots.name_of(tenant, bot['bot']) if self.bots is not None else None
        post = self.rooms.post(tenant, subject, request['room'], request['request'], request['text'],
                               now=self.wall(), ask=ask, bot_name=names.get(ask), asks=asks,
                               bot_names=names if asks is not None else None, quote=request.get('quote'))
        self.room_changed(tenant, request['room'])
        return post

    def schedule_room(self, owner, request):
        """ADR 0133, 2026-10-11: the owner approves the room a private routine of
        this conversation posts to, for its members now, or cancels the routine."""
        if self.rooms is None:
            raise ProviderDenied('Rooms unavailable.')
        if self.capabilities is not None and not self.capabilities['shared_publication']:
            raise ProviderDenied('Rooms are unavailable in this profile.')
        identifier(request['schedule'])
        if not any(item['id'] == request['schedule'] for item in self.schedules.list(owner, request['conversation'])):
            raise ProviderDenied('Schedule not found.')
        if request['decision'] == 'cancel':
            self.schedules.cancel(owner, request['conversation'], request['schedule'], reason='owner')
            # The cancel stands even when the relay already ended or
            # never existed; ending it is the same idempotent end as schedule_cancel.
            self.rooms.end_relay(request['schedule'], 'canceled', now=self.wall())
            result = {'state': 'ended'}
        else:
            result = self.rooms.relay_decision(owner['tenant'], owner['subject'], request['schedule'],
                                               request['decision'], request.get('digest'), now=self.wall())
        self.changed(owner, request['conversation'])
        return result

    def room_share(self, action, request, owner, content, store):
        """ADR 0133, 2026-10-10: one finished answer of the member's own
        conversation, shared to a room they are in after they saw the exact
        text and the room's current members. The bot never shares on its own."""
        if self.rooms is None:
            raise ProviderDenied('Rooms unavailable.')
        if self.capabilities is not None and not self.capabilities['shared_publication']:
            raise ProviderDenied('Rooms are unavailable in this profile.')
        identifier(request['room'])
        identifier(request['conversation'])
        identifier(request['message'])
        default = (self.default_bot(owner) if self.bots is not None and self.platform_bot_version is not None else None)
        if not store.active(owner['subject'], request['conversation'], default_bot=default):
            raise ProviderDenied('Conversation not found.')
        record = store.history_turn(owner['subject'], request['conversation'], request['message'],
                                    include_details=False, required=False)
        from .conversations import published_answer  # An internal issue.
        text = published_answer(record) if record else ''
        if not text or record['outcome'] not in ('completed', 'unverified'):
            raise ProviderDenied('Only a finished answer can be shared.')
        if len(text.encode('utf-8')) > 8000:
            raise ProviderDenied('This answer is longer than a room post (8,000 bytes); ask the agent for a shorter one.')
        bot_name = 'an agent'
        if self.bots is not None:
            try:
                bot = self.turn_bot_version(owner, request['conversation'])
                bot_name = bot.get('name') or (self.bots.name_of(owner['tenant'], bot['bot']) if bot.get('bot') else None) or bot_name
            except ProviderDenied:
                pass
        if action == 'room_share_preview':
            result = {**self.rooms.share_preview(owner['tenant'], owner['subject'], request['room'], text),
                      'bot_name': bot_name}
        else:
            identifier(request['request'])
            result = self.rooms.share(owner['tenant'], owner['subject'], request['room'], request['request'], text,
                                      bot_name, request['digest'], now=self.wall())
            if result.get('posted'):
                self.room_changed(owner['tenant'], request['room'])
            elif result.get('changed'):
                # The refreshed preview still names the bot it is shared from.
                result['bot_name'] = bot_name
        self.consumer.check(content)
        return result

    def room_turns(self, action, request):
        """Room turns (ADR 0133). ``room.standing`` and ``room.bind`` are the
        publisher's: every unanswered turn gets an authority in the control
        plane, published like a schedule's, and the content service learns
        the digest and the fresh workspace it runs in. ``room.due`` and
        ``room.wake`` are the host's: a bound turn is written as one turn of a
        new conversation of the bot's owner, attributed to the room, and the
        host of that fresh workspace enqueues it under the authority.
        ``room.turn`` names the room turn of a message and the member who asked it (ADR 0178). ``room.payer`` is its
        former name with its former answer, kept for one release (R25; removal tracked in an internal issue)."""
        if action in ('room.turn', 'room.payer'):
            if set(request) != {'action', 'conversation', 'message'}:
                raise ProviderDenied('Content operation denied.')
            identifier(request['conversation'])
            identifier(request['message'])
            turn = (self.rooms.turn_for(request['conversation'], request['message'])
                    if self.rooms is not None else None)
            # ADR 0178: and the room turn, so its rounds count for that answer.
            asker, room_turn = (turn['asker'], turn['id']) if turn is not None else (None, None)
            return {'payer' if action == 'room.payer' else 'asker': asker, 'turn': room_turn}
        if self.rooms is None:
            raise ProviderDenied('Rooms unavailable.')
        if action == 'room.standing':
            if set(request) != {'action'}:
                raise ProviderDenied('Content operation denied.')
            # ADR 0133, 2026-10-10: a due room routine run becomes a room turn
            # here, so it gets its authority in the cycle that asks.
            for run in self.rooms.fire_due(self.wall()):
                self.room_changed(run['tenant'], run['room'])
            return self.rooms.standing(self.wall())
        if action == 'room.bind':
            if set(request) != {'action', 'turn', 'authority_digest', 'workspace'}:
                raise ProviderDenied('Content operation denied.')
            return self.rooms.bind(request['turn'], request['authority_digest'], request['workspace'])
        if action == 'room.ended':
            # The host's dispatch failed before the model finished: the turn is
            # closed as unanswered, and the room learns only that.
            if set(request) != {'action', 'message', 'failure'} or type(request['failure']) is not str:
                raise ProviderDenied('Content operation denied.')
            turn = self.rooms.turn_by_message(request['message'])
            if turn is None or turn['state'] not in ('running', 'consent'):
                return {'closed': False}
            self.rooms.failed(turn['id'], request['failure'][:64], now=self.wall())
            self.room_changed(turn['tenant'], turn['room'], owner=turn['owner'] if turn['state'] == 'consent' else None)
            return {'closed': True}
        if action == 'room.due':
            if set(request) != {'action'}:
                raise ProviderDenied('Content operation denied.')
            due = []
            for turn in self.rooms.due():
                found = self.access(turn['authority_digest'])
                if found is None:
                    continue
                payload = found[0]['payload']
                if (payload['owner']['subject'] != turn['owner'] or payload['owner']['tenant'] != turn['tenant']
                        or payload['owner']['workspace'] != turn['workspace']):
                    continue
                # ADR 0292: a turn whose profile names a skill may run its helper, so its host boots
                # the room computer up front instead of at the helper's first call.
                from .room_store import skill_names
                due.append({'id': turn['id'], 'owner': payload['owner'], 'session_digest': turn['authority_digest'],
                            'permission_revision': payload['permission_revision'], 'created': turn['created'],
                            **({'runs_helpers': True} if skill_names(turn['profile']) else {})})
            return due
        if action == 'room.finished':
            # The room store binds each turn to its fresh workspace, so this
            # names only room workspaces; the host deletes one only if it remains.
            if set(request) != {'action'}:
                raise ProviderDenied('Content operation denied.')
            return [{'turn': turn['id'], 'owner': {'tenant': turn['tenant'], 'subject': turn['owner'],
                                                   'workspace': turn['workspace']}}
                    for turn in self.rooms.finished_workspaces(self.wall())]
        if set(request) != {'action', 'turn', 'request'}:
            raise ProviderDenied('Content operation denied.')
        identifier(request['request'])
        turn = self.rooms.turn(request['turn'])
        if turn is None or turn['state'] != 'bound' or turn['authority_digest'] is None:
            raise ProviderDenied('Room turn not due.')
        found = self.access(turn['authority_digest'])
        if found is None:
            raise ProviderDenied('Room turn authority unavailable.')
        content, access = found
        owner = content['payload']['owner']
        if (owner['subject'] != turn['owner'] or owner['tenant'] != turn['tenant']
                or owner['workspace'] != turn['workspace']):
            raise ProviderDenied('Room turn owner conflicts.')
        # The host asks again every 5 seconds. A refused prompt writes nothing, and an
        # earlier attempt that stored its message is that wake's turn, so no attempt adds a conversation.
        prompt = self.rooms.prompt(turn)
        store = self.open_conversation(owner['tenant'], authorize=access.authorize, resolve_key=access.resolve_key,
                                  owner=owner)
        try:
            earlier = store.submitted(owner['subject'], request['request'])
            if earlier is not None:
                conversation, message = earlier
            else:
                conversation = store.create(owner['subject'], bot=turn['bot'], active=False)
                message = store.submit(owner['subject'], conversation, request['request'], prompt, origin='room')
        finally:
            store.close()
        self.rooms.woken(turn['id'], conversation, message)
        self.changed(owner, conversation)
        self.room_changed(turn['tenant'], turn['room'])
        self.consumer.check(content)
        bot_version = None
        if self.bots is not None:
            try:
                bot_version = self.turn_bot_version(owner, conversation)['bot_version']
            except ProviderDenied:
                bot_version = None
        return {'message': message, 'conversation': conversation, 'owner': owner,
                'session_digest': turn['authority_digest'],
                'permission_revision': content['payload']['permission_revision'], 'bot_version': bot_version}

    def named_bots(self, tenant, room):
        """The room's bots with their names, the content service's record, and (ADR 0178)
        each bot's model, icon and its owner's room turns of the last day against the bound."""
        from .room_store import TURNS_PER_ROOM_PER_DAY
        used = self.rooms.turns_used(room['id'], self.wall()) if self.rooms is not None else {}
        labels = (self.bots.activity_labels(tenant, sorted({bot['bot'] for bot in room['bots'] if bot.get('bot')}))
                  if self.bots is not None else {})
        room['bots'] = [{**bot, **({'name': self.bots.name_of(tenant, bot['bot']) or f"{bot['owner_name']}'s agent"}
                                   if self.bots is not None else {}),
                         'model': (labels.get(bot.get('bot')) or {}).get('model'),
                         'icon': (labels.get(bot.get('bot')) or {}).get('icon') or '',
                         'turns_used': used.get(bot['owner'], 0), 'turns_limit': TURNS_PER_ROOM_PER_DAY}
                        for bot in room['bots']]
        return room

    def room_changed(self, tenant, room, owner=None):
        """``owner`` names a subject whose review queue changed (ADR 0225)."""
        if self.stream_wake is not None:
            self.stream_wake.mark(room_key(tenant, room))
            if owner is not None:
                self.stream_wake.mark(owner_key({'tenant': tenant, 'subject': owner}))
        with self.versions_lock:
            key = (tenant, room)
            self.room_versions[key] = self.room_versions.get(key, 0) + 1
            if len(self.room_versions) > 4096:
                self.room_versions = dict(list(self.room_versions.items())[-2048:])

    # --- bots (ADR 0052) ---------------------------------------------------

    def default_bot(self, owner):
        """A member's default agent stays until ``erase_member_records`` deletes it, which
        forgets it here too, so its identifier is kept after the first answer. Later calls skip the
        bot store's write operation, which every request thread waited for. It grants nothing."""
        if self.bots is None or self.platform_bot_version is None:
            raise ProviderDenied('Agents unavailable.')
        key = (owner['tenant'], owner['subject'], self.platform_bot_version)
        found = self.default_bots.get(key)
        if found is None:
            # A miss and an erase take the lock, so a miss cannot keep an agent that an erase deleted.
            with self.default_bots_lock:
                found = self.default_bots.get(key)
                if found is None:
                    found = self.bots.default(owner, platform_version=self.platform_bot_version)
                    if len(self.default_bots) >= 65536:
                        self.default_bots.clear()
                    self.default_bots[key] = found
        return found

    def conversation_search(self, store, owner, request):
        """ADR 0204: the owner's current private contexts, newest first, whose bot the owner
        still has. A retired context, a room record, another member's conversation, and a
        conversation of a deleted or no longer shared bot are never read."""
        default = (self.default_bot(owner)
                   if self.bots is not None and self.platform_bot_version is not None else None)
        names = ({bot['id']: bot['name'] for bot in self.bots.list(owner)} if self.bots is not None else None)
        rows = [(bot, conversation) for bot, conversation, _ in store.active_rows(owner['subject'], default_bot=default)
                if names is None or bot in names]
        bots = {conversation: bot for bot, conversation in rows}
        page = store.search(owner['subject'], [conversation for _, conversation in rows], request['query'],
                            cursor=request.get('cursor'))
        for item in page['results']:
            bot = bots[item['conversation']]
            item.update(bot=bot, bot_name=names.get(bot) if names is not None else None)
        return page

    def alerts_since(self, request):
        """ADR 0097: finished turns past a cursor, for the notifier only. With
        ``source: routines``, the tenant's routine pause alerts (ADR 0133, 2026-10-11)."""
        if (self.role != 'content' or set(request) - {'source'} != {'action', 'tenant', 'after'}
                or request['action'] != 'alerts.since' or request.get('source', 'turns') not in ('turns', 'routines')
                or not (request['after'] is None or (type(request['after']) is int and request['after'] >= 0))):
            raise ProviderDenied('Invalid alert read.')
        tenant = identifier(request['tenant'])
        if not isinstance(self.consumer.authority(tenant), dict):
            raise ProviderDenied('Alert tenant unavailable.')
        if request.get('source') == 'routines':
            if self.rooms is None:
                return {'latest': 0, 'rows': []}
            return self.rooms.alert_rows(tenant, request['after'])
        try:
            store = self.open_conversation(tenant, authorize=lambda *args: False, resolve_key=lambda *args: None)
        except FileNotFoundError:
            # ADR 0097 amendment 2026-10-12: a served company whose store its
            # first chat has not created yet has no rows; the notifier starts
            # it at row 0, so that first chat's alerts are not skipped. This
            # read never creates the store (ADR 0107).
            return {'latest': 0, 'rows': []}
        except OSError:
            raise ProviderDenied('Alert tenant unavailable.') from None
        try:
            return store.alert_rows(request['after'])
        finally:
            store.close()

    def activity_signal(self, owner, conversation, run, *, tool=None, finished=False):
        """ADR 0178: a running turn's broker action is a signal for the activity view.
        It never fails the turn."""
        try:
            self.live_runs.signal(owner['tenant'], owner['subject'], conversation, run, tool=tool, finished=finished)
        except Exception:
            pass

    def activity_read(self, request):
        """ADR 0178: the company activity view. Metadata only: the state of each bot,
        its runs over the last hour, its latest tool name, and its next routine;
        never a message, tool argument, result, file, or screen. The login's
        session must carry the activity view standing; the tenant is the login's
        own. Nothing is written, and the viewed members are not told."""
        content = self.consumer.lookup(request['cookie'])
        value = self.consumer.check(content)
        if value.get('activity_view') is not True:
            raise ProviderDenied('Activity view read denied.')
        tenant = value['owner']['tenant']
        # ADR 0178: a history range up to the company's reach. The publisher sends a
        # reach that is not the default; until it could have, only the last hour shows.
        now = self.wall()
        started = self.__dict__.setdefault('activity_reach_since', now)
        reach = self.activity_reach.get(tenant, DEFAULT_REACH_DAYS if now - started >= REACH_WARMUP_SECONDS else None)
        wanted = request.get('range', WINDOW_SECONDS)
        if wanted not in RANGES:
            raise ProviderDenied('Invalid activity range.')
        window = min(wanted, max(WINDOW_SECONDS, (reach or 0) * 86400))
        with self.activity_lock:
            cached = self.activity_cache.get((tenant, window))
            if cached is None or now - cached[0] >= CACHE_SECONDS * (1 if window == WINDOW_SECONDS else 20):
                cached = self.activity_cache[(tenant, window)] = (now, self.activity_snapshot(tenant, now, window))
            result = json_copy(cached[1])
        self.consumer.check(content)
        # ADR 0195: the page shows Stop only to a login that may use it; the edge checks again.
        return {**result, 'reach_days': reach, **({'can_stop': True} if value.get('activity_stop') is True else {})}

    def run_usage(self, request):
        """docs/editions.md decision 2g: the tokens and the cost of the login's own runs, for the line under each
        answer in the open edition. The owner comes from the login, so a run of another member or company names
        nothing. Metadata only; no key and no content."""
        content = self.consumer.lookup(request['cookie'])
        owner = self.consumer.check(content)['owner']
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            runs = store.run_usage(owner['subject'], request['runs'])
        finally:
            store.close()
        self.consumer.check(content)
        return {'schema': 1, 'runs': runs}

    def activity_ack(self, request):
        """ADR 0178: an Activity viewer acknowledges one failed run of the own company.
        The bot keeps its failed state; the run leaves Needs attention for every viewer."""
        content = self.consumer.lookup(request['cookie'])
        value = self.consumer.check(content)
        if value.get('activity_view') is not True:
            raise ProviderDenied('Activity view read denied.')
        owner, bot, at = request['owner'], request['bot'], request['at']
        if (type(at) not in (int, float) or not 0 < at < 2**40 or not isinstance(owner, str)
                or not (bot is None or isinstance(bot, str))):
            raise ProviderDenied('Invalid activity acknowledgement.')
        tenant = value['owner']['tenant']
        store = self.open_conversation(tenant, authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            store.acknowledge_failure(owner, bot, at, self.wall() - WINDOW_SECONDS)
        finally:
            store.close()
        with self.activity_lock:
            for key in [key for key in self.activity_cache if key[0] == tenant]:
                del self.activity_cache[key]
        self.consumer.check(content)
        return {'acknowledged': True}

    def activity_stop_target(self, request):
        """ADR 0195: the one unfinished live run of a member's bot that an administrator
        saw start at ``since``, in the login's own tenant. The login's session must carry
        the stop standing. Nothing is written; the edge cancels. Another company's member, bot, or run is not found."""
        content = self.consumer.lookup(request['cookie'])
        value = self.consumer.check(content)
        if value.get('activity_view') is not True or value.get('activity_stop') is not True:
            raise ProviderDenied('Activity stop denied.')
        owner, bot, since = request['owner'], request['bot'], request['since']
        identifier(owner)
        if bot is not None:
            identifier(bot)
        if type(since) not in (int, float) or not 0 < since < 2**40:
            raise ProviderDenied('Invalid activity stop.')
        tenant = value['owner']['tenant']
        running = [run for run in self.live_runs.snapshot(tenant)
                   if run['subject'] == owner and abs(run['started'] - since) < STOP_SINCE_TOLERANCE]
        if running:
            store = self.open_conversation(tenant, authorize=lambda *args: False, resolve_key=lambda *args: None)
            try:
                bots = store.bots_of([(run['subject'], run['conversation']) for run in running])
            finally:
                store.close()
            running = [run for run in running if bots.get((run['subject'], run['conversation'])) == bot]
        if len(running) != 1:
            raise ProviderDenied('Run not found.')
        self.consumer.check(content)
        return {'run': running[0]['run'], 'conversation': running[0]['conversation']}

    def activity_snapshot(self, tenant, now, window=WINDOW_SECONDS):
        store = self.open_conversation(tenant, authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            history = store.activity_window(now - window)
            running = self.live_runs.snapshot(tenant)
            bots = store.bots_of([(run['subject'], run['conversation']) for run in running])
            live = [dict(run, bot=bots[(run['subject'], run['conversation'])]) for run in running]
            acknowledged = store.acknowledged(now - WINDOW_SECONDS)
        finally:
            store.close()
        scheduled = self.schedules.next_due(tenant, now, now + WINDOW_SECONDS) if self.schedules is not None else {}
        bots = bot_states(now, history['rows'], live, scheduled, window)
        named = sorted({item['bot'] for item in bots if item['bot']})
        labels = self.bots.activity_labels(tenant, named) if self.bots else {}
        # docs/editions.md: an extension may add fields of its own to the view, which its edge hook of
        # the read (``activity.reading``) takes off again; the open edition adds none.
        from .extensions import contribute
        added = contribute('activity.snapshot', service=self, tenant=tenant, bots=named)
        for item in bots:
            item['acknowledged'] = (item['state'] == 'failed'
                                    and (item['owner'], item['bot'], item['since']) in acknowledged)
            label = labels.get(item['bot']) if item['bot'] else None
            item['name'] = label['name'] if label else ('Assistant' if item['bot'] is None else None)
            item['model'] = label['model'] if label else None
        return {'schema': 1, 'at': now, 'window_seconds': window, 'step_seconds': STEP_SECONDS if window == WINDOW_SECONDS else window // 60,
                'lost_after_seconds': LOST_SECONDS, 'rules': dict(RULES), 'bots': bots,
                'history_limit': history['limit'], 'history_truncated': history['truncated'], **added}

    def conversation_bot(self, owner, conversation):
        """The bot a conversation runs under: its own, or the owner's default."""
        key = (owner['tenant'], owner['subject'], conversation)
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            if not store.owned(owner['subject'], conversation):
                raise ProviderDenied('Content access denied.')
            with self.versions_lock:
                bot = self.conversation_bots.get(key)
            if bot is None:
                bot = store.bot_of(owner['subject'], conversation)
                if bot is not None:
                    with self.versions_lock:
                        self.conversation_bots[key] = bot
                        if len(self.conversation_bots) > 4096:
                            self.conversation_bots = dict(list(self.conversation_bots.items())[-2048:])
        finally:
            store.close()
        return bot if bot is not None else self.default_bot(owner)

    def turn_bot_version(self, owner, conversation):
        """The version a new turn of this conversation runs under (ADR 0052): the
        bot's current version at admission. Refused while the bot is suspended."""
        bot = self.conversation_bot(owner, conversation)
        current = self.bots.current(owner, bot)
        return {'bot': bot, 'bot_version': current['bot_version'], 'name': current['name']}

    def suspend_bot(self, owner, bot, suspended=True):
        """The managed policy's bot-suspend (ADR 0052): dispatch of the bot's
        conversations stops (its versions are refused) and its pending schedules
        expire as bot-suspended; the definition and history remain."""
        if self.bots is None:
            raise ProviderDenied('Agents unavailable.')
        if suspended:
            self.bots.suspend(owner, bot)
            if self.schedules is not None:
                self.schedules.expire_bot(owner, bot, 'bot-suspended')
        else:
            self.bots.resume(owner, bot)
        return True

    def assistant_page_action(self, action, request, owner, content):
        """ADR 0209 phase 2: the run owner's page side of the answered calls.
        Only the owner's own calls are listed or answered; another member's
        call answers not found. A page call is answered with the control
        plane's signed answer, or failed when the control plane did not answer."""
        from .assistant_contract import AssistantContractError
        if self.bots is None:
            raise ProviderDenied('Assistant calls unavailable.')
        try:
            if action == 'assistant_calls':
                result = {'calls': self.bots.assistant_pending(owner)}
            elif action == 'assistant_result':
                answer = self.bots.assistant_accept(owner, request['answer'])
                result = {'call': answer['call'], 'state': 'answered'}
            else:
                result = {'call': request['call'], 'state': self.bots.assistant_fail(owner, request['call'])}
        except AssistantContractError as error:
            result = {'refused': error.code}
        self.consumer.check(content)
        return result

    def grant_bot(self, owner, conversation, bot_version, run=None):
        """The bot a grant's version belongs to, which must be the conversation's;
        returns the version record (instructions, tools) for the prompt.

        With ``run``, the version is checked (belongs, state, version) at the run's first effect and
        kept for the run (ADR 0052 amendment of 2026-11-12): a suspension refuses the bot's next
        dispatch and does not end a running turn. Ownership is checked with the version, at the run's
        first effect (ADR 0052 amendment of 2026-11-12, ownership): it never moves to another member."""
        if run is None:
            return self.bots.grant_version(owner, self.conversation_bot(owner, conversation), bot_version)
        key = (owner['tenant'], owner['subject'], conversation, run, bot_version)
        with self.versions_lock:
            granted = self.run_versions.get(key)
        if granted is None:
            granted = self.bots.grant_version(owner, self.conversation_bot(owner, conversation), bot_version)
            with self.versions_lock:
                self.run_versions[key] = granted
                if len(self.run_versions) > 4096:
                    self.run_versions = dict(list(self.run_versions.items())[-2048:])
        return json_copy(granted)

    def changed(self, owner, conversation):
        if self.turn_observer is not None:
            self.turn_observer.wake()
        if self.stream_wake is not None:
            self.stream_wake.mark(owner_key(owner))
        key = (owner['tenant'], owner['subject'], conversation)
        with self.versions_lock:
            self.versions[key] = self.versions.get(key, 0) + 1
            if len(self.versions) > 4096:
                self.versions = dict(list(self.versions.items())[-2048:])

    # A page read holds through one lapse of published freshness: the node
    # document is reissued every few seconds and each install refuses every
    # read for as long as enforcement takes (over a second on a busy host).
    # Two immediate attempts both met the window often enough that a saved
    # conversation opened with no history and no routines (the shared demo,
    # 2026-09-19, 141 refused reads in the hour after a restart). The page
    # is waiting, so the hold is short: a few windows, not the dispatcher's
    # minute.
    READ_HOLD_SECONDS = 6
    READ_HOLD_INTERVAL = .25

    def handle(self, request, uid):
        """Retry one read when publication replaces its session mid-operation,
        and hold it through a lapse of published freshness.

        The retry starts from the cookie lookup and repeats every authority and
        key check against the newly applied envelopes.
        Writes never replay here because their first attempt may have committed.
        """
        from .node_authority_runtime import held
        action = request.get('action') if isinstance(request, dict) else None
        if action not in self.REFRESHABLE_READS:
            return self._scoped_once(request, uid)
        # A replaced session (retryable by construction) and a freshness
        # lapse are both asked again; a final denial is raised as it stands.
        return held(lambda: self._scoped_once(request, uid),
                    wait=self.READ_HOLD_SECONDS, interval=self.READ_HOLD_INTERVAL)

    def _scoped_once(self, request, uid):
        """One attempt, whose checks share one node read (ADR 0249 amendment)."""
        scope = getattr(self.consumer, 'request_scope', None)
        with scope() if scope is not None else nullcontext():
            return self._handle_once(request, uid)

    _CONTENT_ACTION_FIELDS = MappingProxyType({
        'create': (frozenset({'action', 'cookie'}), frozenset({'action', 'cookie', 'bot'}),
                   frozenset({'action', 'cookie', 'previous'}), frozenset({'action', 'cookie', 'bot', 'previous'})),
        'ensure': (frozenset({'action', 'cookie'}), frozenset({'action', 'cookie', 'bot'})),
        'submit': (frozenset({'action', 'cookie', 'conversation', 'request', 'text'}),
                   frozenset({'action', 'cookie', 'conversation', 'request', 'text', 'attachments'}),
                   frozenset({'action', 'cookie', 'conversation', 'request', 'text', 'spoken'}),
                   frozenset({'action', 'cookie', 'conversation', 'request', 'text', 'attachments', 'spoken'})),
        'history': (frozenset({'action', 'cookie', 'conversation'}),),
        # ADR 0145: one stored part of a file a turn showed, for its owner.
        'shown_file': (frozenset({'action', 'cookie', 'conversation', 'message', 'file', 'part'}),
                       frozenset({'action', 'cookie', 'conversation', 'message', 'file', 'part', 'read'})),
        # ADR 0178: the versions of one workspace file the conversation showed.
        'shown_versions': (frozenset({'action', 'cookie', 'conversation', 'path'}),),
        # ADR 0189: the home files the conversation's bots read or wrote, as labels.
        'conversation_files': (frozenset({'action', 'cookie', 'conversation'}),),
        # ADR 0141: keep a new file's data key under the member's key, and
        # release it for the member's own preview.
        'attachment_wrap': (frozenset({'action', 'cookie', 'attachment', 'key', 'size', 'sha256'}),),
        'attachment_key': (frozenset({'action', 'cookie', 'attachment'}),),
        'history_page': (frozenset({'action', 'cookie', 'conversation', 'before', 'limit'}),),
        'feedback': (frozenset({'action', 'cookie', 'conversation', 'message', 'rating', 'comment'}),),
        # ADR 0202 amendment of 2026-10-21: the owner's title for their own conversation.
        'rename': (frozenset({'action', 'cookie', 'conversation', 'title'}),),
        # ADR 0204: the owner's search of their own current private conversations.
        'conversation_search': (frozenset({'action', 'cookie', 'query'}),
                                frozenset({'action', 'cookie', 'query', 'cursor'})),
        'learn_draft': (frozenset({'action', 'cookie', 'conversation', 'draft'}),),
        'learn_draft_close': (frozenset({'action', 'cookie', 'conversation', 'draft'}),),
        'changes': (frozenset({'action', 'cookie', 'conversation'}),),
        # The owner's earlier conversations with one bot, and reopening one.
        'past_conversations': (frozenset({'action', 'cookie', 'bot'}),
                               frozenset({'action', 'cookie', 'bot', 'before'})),
        'reopen_conversation': (frozenset({'action', 'cookie', 'conversation'}),),
        'conversations': (frozenset({'action', 'cookie'}), frozenset({'action', 'cookie', 'before'}),
                          frozenset({'action', 'cookie', 'bot'}), frozenset({'action', 'cookie', 'before', 'bot'})),
        'active': (frozenset({'action', 'cookie'}),),
        'schedules': (frozenset({'action', 'cookie', 'conversation'}),),
        'schedule_cancel': (frozenset({'action', 'cookie', 'conversation', 'schedule'}),),
        'schedule_pause': (frozenset({'action', 'cookie', 'conversation', 'schedule', 'paused'}),),
        # The owner edits a routine in place, after a preview.
        'schedule_preview': (frozenset({'action', 'cookie', 'conversation', 'schedule', 'spec', 'timezone'}),),
        'schedule_edit': (frozenset({'action', 'cookie', 'conversation', 'schedule', 'revision', 'spec', 'timezone'}),),
        'cancel': (frozenset({'action', 'cookie', 'conversation', 'message'}),),
        'bots': (frozenset({'action', 'cookie'}), frozenset({'action', 'cookie', 'assistants'})),
        # ADR 0209 phase 2: the run owner's page lists, answers, and fails its assistant calls.
        'assistant_calls': (frozenset({'action', 'cookie'}),),
        'assistant_result': (frozenset({'action', 'cookie', 'answer'}),),
        'assistant_unavailable': (frozenset({'action', 'cookie', 'call'}),),
        'bot_create': (frozenset({'action', 'cookie', 'name', 'instructions'}),
                       frozenset({'action', 'cookie', 'name', 'instructions', 'tools'}),
                       frozenset({'action', 'cookie', 'name', 'instructions', 'icon'}),
                       frozenset({'action', 'cookie', 'name', 'instructions', 'tools', 'icon'})),
        'bot_update': (frozenset({'action', 'cookie', 'bot', 'name', 'instructions'}),
                       frozenset({'action', 'cookie', 'bot', 'name', 'instructions', 'tools'}),
                       frozenset({'action', 'cookie', 'bot', 'name', 'instructions', 'icon'}),
                       frozenset({'action', 'cookie', 'bot', 'name', 'instructions', 'tools', 'icon'})),
        'bot_delete': (frozenset({'action', 'cookie', 'bot'}),),
        'bot_catalog_skills': (frozenset({'action', 'cookie', 'bot', 'on'}),),
        'bot_own_browser': (frozenset({'action', 'cookie', 'bot', 'on'}),),
        'bot_proposal': (frozenset({'action', 'cookie', 'proposal'}),),
        'bot_proposal_decide': (frozenset({'action', 'cookie', 'proposal', 'decision'}),),
        'bot_share': (frozenset({'action', 'cookie', 'bot', 'subject'}),),
        'bot_unshare': (frozenset({'action', 'cookie', 'bot', 'subject'}),),
        'turn_bot': (frozenset({'action', 'cookie', 'conversation'}),),
        'skill_install_prepare': (frozenset({'action', 'cookie', 'conversation', 'identifier'}),),
        # ADR 0133: the rooms the login's member is in.
        'rooms': (frozenset({'action', 'cookie'}),),
        'room_reviews': (frozenset({'action', 'cookie'}),),
        'room_history': (frozenset({'action', 'cookie', 'room'}), frozenset({'action', 'cookie', 'room', 'limit'})),
        'room_post': (frozenset({'action', 'cookie', 'room', 'request', 'text'}),
                      frozenset({'action', 'cookie', 'room', 'request', 'text', 'ask'}),
                      frozenset({'action', 'cookie', 'room', 'request', 'text', 'asks'}),
                      frozenset({'action', 'cookie', 'room', 'request', 'text', 'ask', 'quote'}),
                      frozenset({'action', 'cookie', 'room', 'request', 'text', 'asks', 'quote'})),
        'room_changes': (frozenset({'action', 'cookie', 'room'}),),
        'room_consent': (frozenset({'action', 'cookie', 'room', 'turn', 'decision'}),),
        'room_routine': (frozenset({'action', 'cookie', 'room', 'routine', 'decision'}),),
        # ADR 0133, 2026-10-10: sharing an answer, the room folder, owner context.
        'room_share_preview': (frozenset({'action', 'cookie', 'room', 'conversation', 'message'}),),
        'room_share': (frozenset({'action', 'cookie', 'room', 'conversation', 'message', 'request', 'digest'}),),
        # ADR 0133, 2026-10-11: the room a private routine posts to.
        'schedule_room': (frozenset({'action', 'cookie', 'conversation', 'schedule', 'decision'}),
                          frozenset({'action', 'cookie', 'conversation', 'schedule', 'decision', 'digest'})),
        'room_folder': (frozenset({'action', 'cookie', 'room'}),),
        'room_file': (frozenset({'action', 'cookie', 'room', 'name', 'part'}),
                      frozenset({'action', 'cookie', 'room', 'name', 'part', 'post'})),
        'room_context': (frozenset({'action', 'cookie', 'room', 'room_bot', 'notes'}),),
        'room_context_chunk': (frozenset({'action', 'cookie', 'room', 'room_bot', 'upload', 'offset', 'data'}),),
        'room_context_file': (frozenset({'action', 'cookie', 'room', 'room_bot', 'upload', 'name', 'size', 'sha256'}),),
        'room_context_file_remove': (frozenset({'action', 'cookie', 'room', 'room_bot', 'name'}),),
        'bot_skills': (frozenset({'action', 'cookie', 'bot'}),),
        'bot_skill_select': (frozenset({'action', 'cookie', 'bot', 'conversation', 'name'}),),
        'bot_skill_remove': (frozenset({'action', 'cookie', 'bot', 'name'}),),
        'bot_skill_catalog_select': (frozenset({'action', 'cookie', 'bot', 'scope', 'catalog_id', 'revision'}),
                                     frozenset({'action', 'cookie', 'bot', 'scope', 'catalog_id', 'revision',
                                                'replace'})),
        'bot_skill_catalog_remove': (frozenset({'action', 'cookie', 'bot', 'name'}),),
        # ADR 0202: the bot owner's personal selections; no bot_authoring.
        'bot_personal_skills': (frozenset({'action', 'cookie', 'bot'}),),
        'bot_personal_select': (frozenset({'action', 'cookie', 'bot', 'name', 'description'}),),
        'bot_personal_remove': (frozenset({'action', 'cookie', 'bot', 'name'}),),
        'personal_skill_forget': (frozenset({'action', 'cookie', 'name'}),),
        'skills': (frozenset({'action', 'cookie', 'conversation'}),),
        'skill_attach': (frozenset({'action', 'cookie', 'conversation', 'bundle'}),),
        'skill_detach': (frozenset({'action', 'cookie', 'conversation', 'name'}),),
        # ADR 0202 note 2026-10-21: a skill command attaches a personal skill name.
        'skill_personal_attach': (frozenset({'action', 'cookie', 'conversation', 'name', 'description'}),),
        'skill_personal_detach': (frozenset({'action', 'cookie', 'conversation', 'name'}),),
        # ADR 0178: the company activity view, for a login with its standing.
        'activity_state': (frozenset({'action', 'cookie'}), frozenset({'action', 'cookie', 'range'})),
        'activity_ack': (frozenset({'action', 'cookie', 'owner', 'bot', 'at'}),),
        # ADR 0195: the live run an administrator's Stop names, for the edge.
        'activity_stop_target': (frozenset({'action', 'cookie', 'owner', 'bot', 'since'}),),
        # docs/editions.md decision 2g: the open per-turn usage of the login's own runs.
        'run_usage': (frozenset({'action', 'cookie', 'runs'}),),
    })

    _HOST_ACTION_HANDLERS = MappingProxyType({
        **{name: 'wake' for name in (
            'schedule.due', 'schedule.wake', 'schedule.standing', 'schedule.bind', 'schedule.continue')},
        'message.due': '_handle_message_due',
        'message.wake': '_handle_message_wake',
        **{name: 'room_turns' for name in (
            'room.due', 'room.wake', 'room.ended', 'room.turn', 'room.payer', 'room.finished')},
        'run.bot': '_handle_run_bot',
    })

    _REQUEST_ONLY_CONTENT_HANDLERS = MappingProxyType({
        'activity_state': 'activity_read',
        'activity_ack': 'activity_ack',
        'activity_stop_target': 'activity_stop_target',
        'run_usage': 'run_usage',
    })

    _CONTENT_ACTION_HANDLERS = MappingProxyType({
        'changes': '_handle_changes',
        'skill_install_prepare': '_handle_skill_install_prepare',
        **{name: 'room_action' for name in (
            'rooms', 'room_reviews', 'room_history', 'room_post', 'room_changes', 'room_consent', 'room_routine',
            'room_folder', 'room_file', 'room_context', 'room_context_chunk', 'room_context_file',
            'room_context_file_remove')},
        **{name: 'assistant_page_action' for name in (
            'assistant_calls', 'assistant_result', 'assistant_unavailable')},
        **{name: '_handle_bot_action' for name in (
            'bots', 'bot_create', 'bot_update', 'bot_catalog_skills', 'bot_own_browser', 'bot_delete',
            'bot_share', 'bot_unshare', 'turn_bot', 'bot_proposal', 'bot_proposal_decide')},
        **{name: '_handle_schedule_action' for name in (
            'schedules', 'schedule_cancel', 'schedule_pause', 'schedule_room',
            'schedule_preview', 'schedule_edit')},
        **{name: '_handle_bot_personal_skill_action' for name in (
            'bot_personal_skills', 'bot_personal_select', 'bot_personal_remove', 'personal_skill_forget')},
        **{name: '_handle_bot_skill_action' for name in (
            'bot_skills', 'bot_skill_select', 'bot_skill_remove',
            'bot_skill_catalog_select', 'bot_skill_catalog_remove')},
        **{name: '_handle_personal_skill_attachment' for name in (
            'skill_personal_attach', 'skill_personal_detach')},
        **{name: '_handle_conversation_skill_action' for name in (
            'skills', 'skill_attach', 'skill_detach')},
    })

    _ACTIVE_CONVERSATION_ACTIONS = frozenset({
        'submit', 'cancel', 'feedback', 'rename', 'history', 'history_page',
        'shown_file', 'shown_versions', 'conversation_files', 'learn_draft', 'learn_draft_close',
    })

    _STORE_ACTION_HANDLERS = MappingProxyType({
        'create': '_handle_store_create',
        'ensure': '_handle_store_ensure',
        'submit': '_handle_store_submit',
        'cancel': '_handle_store_cancel',
        'feedback': '_handle_store_feedback',
        'rename': '_handle_store_rename',
        'conversation_search': 'conversation_search',
        'learn_draft': '_handle_store_learn_draft',
        'learn_draft_close': '_handle_store_learn_draft_close',
        'past_conversations': '_handle_store_past_conversations',
        'reopen_conversation': '_handle_store_reopen_conversation',
        'conversations': '_handle_store_conversations',
        'active': '_handle_store_active',
        'attachment_wrap': '_handle_store_attachment_wrap',
        'attachment_key': '_handle_store_attachment_key',
        'shown_file': 'shown_file_part',
        'shown_versions': '_handle_store_shown_versions',
        'conversation_files': '_handle_store_conversation_files',
        'history_page': '_handle_store_history_page',
        'history': '_handle_store_history',
    })

    def _handle_once(self, request, uid):
        if not isinstance(request, dict):
            raise ProviderDenied('Invalid service request.')
        action = request.get('action')
        if uid == self.publisher_uid:
            return self._handle_publisher_request(action, request)
        alerts_uid = getattr(self, 'alerts_uid', None)
        if alerts_uid is not None and uid == alerts_uid:
            return self._handle_alerts_request(action, request)
        if uid != self.caller_uid:
            raise ProviderDenied('Service caller denied.')
        if isinstance(action, str) and (host_handler := self._HOST_ACTION_HANDLERS.get(action)) is not None:
            return getattr(self, host_handler)(action, request)
        extension = self._validate_content_request(action, request)
        content, custody, owner, keys = self._admit_content_caller(request['cookie'])
        if extension is not None:
            return extension[1](self, request)
        if (request_handler := self._REQUEST_ONLY_CONTENT_HANDLERS.get(action)) is not None:
            return getattr(self, request_handler)(request)
        if (handler := self._CONTENT_ACTION_HANDLERS.get(action)) is not None:
            return getattr(self, handler)(action, request, owner, content)
        return self._handle_store_action(action, request, owner, content, custody, keys)

    def _default_bot_if_enabled(self, owner):
        if self.bots is not None and self.platform_bot_version is not None:
            return self.default_bot(owner)
        return None

    def _handle_publisher_request(self, action, request):
        # Node-backed content accepts no consumer session, snapshot or lease publication.
        added = publisher_request(action)
        if added is None and action == FORMER_RETENTION_SYNC:
            return self.former_retention_sync(request)
        if action not in PUBLISHER_ACTIONS and added is None:
            raise ProviderDenied('Node-backed content does not accept consumer publications.')
        if added is not None:
            return added(self, request)
        if self.role == 'content' and action in ('schedule.standing', 'schedule.bind'):
            return self.wake(action, request)
        if self.role == 'content' and action == 'room.sync':
            return self._handle_room_sync(request)
        if self.role == 'content' and action in ('room.standing', 'room.bind'):
            return self.room_turns(action, request)
        raise ProviderDenied('Publisher operation denied.')

    def _handle_room_sync(self, request):
        # ADR 0133: the publisher's copy of a company's rooms and members.
        # ADR 0178: and the company's activity history reach, sent with them.
        if set(request) - {'activity_reach_days'} != {'action', 'tenant', 'rooms'}:
            raise ProviderDenied('Room publication unavailable.')
        if 'activity_reach_days' in request:
            if request['activity_reach_days'] not in REACH_DAYS:
                raise ProviderDenied('Invalid activity reach.')
            self.activity_reach[identifier(request['tenant'])] = request['activity_reach_days']
        if self.rooms is None:
            if request['rooms']:
                raise ProviderDenied('Room publication unavailable.')
            return {'rooms': 0}
        result = self.rooms.sync(request['tenant'], request['rooms'], now=self.wall())
        # An open room re-reads its members and its routines' states (ADR 0133, 2026-10-10).
        for room in request['rooms']:
            self.room_changed(request['tenant'], room['id'])
        return result

    def _handle_alerts_request(self, action, request):
        if action == 'alerts.changes':
            return alert_changes(self.role == 'content', request)
        return self.alerts_since(request)

    def _handle_message_due(self, action, request):
        if set(request) != {'action'} or self.schedules is None:
            raise ProviderDenied('Content operation denied.')
        return self.agent_messages_due()

    def _handle_message_wake(self, action, request):
        if set(request) != {'action', 'id', 'request'} or self.schedules is None or self.bots is None:
            raise ProviderDenied('Content operation denied.')
        identifier(request['id'])
        identifier(request['request'])
        return self.agent_message_wake(request)

    def _handle_run_bot(self, action, request):
        # ADR 0083 amendment 2026-10-11: the host reads the bot an
        # authorized run's conversation runs under, to select its model.
        if set(request) != {'action', 'owner', 'conversation'}:
            raise ProviderDenied('Content operation denied.')
        from .admission_owner import owner_checked
        owner_checked(request['owner'])
        identifier(request['conversation'])
        bot = self.conversation_bot(request['owner'], request['conversation'])
        # ADR 0209 phase 2: the host builds an assistant turn from the bot's reserved kind.
        # The same read of the bot's row gives the owner's choice of an own browser session.
        kind, own_browser, name = (self.bots.run_facts(request['owner'], bot)
                                   if self.bots is not None and bot is not None else (None, False, None))
        from .skill_store import deferred_turn_selected
        deferred = bot is not None and deferred_turn_selected(self.consumer, request['owner'], bot)
        # An extension may add fields of its own from the same read of the bot (its display name); the open
        # edition adds none.
        from .extensions import contribute
        added = contribute('run.bot', bot=bot, name=name)
        if set(added) & {'bot', 'kind', 'deferred', 'own_browser'}:
            raise ProviderDenied('Content operation denied.')
        return {'bot': bot, **({'kind': kind} if kind is not None else {}),
                **({'deferred': True} if deferred else {}), **({'own_browser': True} if own_browser else {}),
                **added}

    def _validate_content_request(self, action, request):
        # docs/editions.md: a content request of an extension's chat action has its shapes and handler from the
        # ``chat_actions`` registry (:func:`extension_requests`); the open edition has none. An open request keeps
        # its own shapes.
        if not isinstance(action, str):
            raise ProviderDenied('Content operation denied.')
        extension = None if action in self._CONTENT_ACTION_FIELDS else extension_requests().get(action)
        if (extension is None and action not in self._CONTENT_ACTION_FIELDS
                or set(request) not in (extension[0] if extension is not None else self._CONTENT_ACTION_FIELDS[action])):
            raise ProviderDenied('Content operation denied.')
        return extension

    def _admit_content_caller(self, cookie):
        content = self.consumer.lookup(cookie)
        value = content['payload']
        custody = self.consumer.custody_access(content)
        owner = value['owner']
        keys = self.keys.get((owner['tenant'], owner['subject']))
        if keys is None and custody is not None and self.admit_key is not None:
            # An owner enrolled after the world started: their key is created
            # now, with the access reference of this login, which is also used
            # for subsequent key resolution. Whether the key source checks that
            # reference depends on the key source.
            keys = self.admit_key(owner, custody)
        if custody is None or keys is None:
            raise ProviderDenied('Content unavailable.')
        self.tenant_store(owner['tenant'])
        return content, custody, owner, keys

    def _handle_changes(self, action, request, owner, content):
        # The current login only; no key, no store, no audit: a number.
        identifier(request['conversation'])
        self.consumer.check(content)
        return {'version': self.version(owner, request['conversation'])}

    def _handle_skill_install_prepare(self, action, request, owner, content):
        from .skill_install_contract import install_identifier_checked, install_request_text
        from .skill_store import hub_install_offered
        install_identifier_checked(request['identifier'])
        identifier(request['conversation'])
        bot = self.conversation_bot(owner, request['conversation'])
        if self.bots is None:
            raise ProviderDenied('Skill installation is unavailable for this agent.')
        self.bots.require_owner(owner, bot)
        current = self.bots.current(owner, bot)
        if (not {'tool:terminal', 'tool:file'} <= set(self.skill_runtime_tools)
                or not hub_install_offered(self.consumer, owner)):
            raise ProviderDenied('Public skill installation is unavailable for this company or computer.')
        if current['tools'] is not None and 'skill_install' not in current['tools']:
            raise ProviderDenied('This agent does not offer public skill installation.')
        self.consumer.check(content)
        return {'text': install_request_text(request['identifier'])}

    def _handle_bot_action(self, action, request, owner, content):
        # The owner's bots (ADR 0052): host records, no conversation key.
        if (action in ('bot_share', 'bot_unshare') and self.capabilities is not None
                and not self.capabilities['shared_publication']):
            raise ProviderDenied('Agent sharing is unavailable in this profile.')
        if self.bots is None:
            if action == 'turn_bot':
                # A service without bots: the pinned version is every turn's.
                # A refusal below (suspended, deleted, unshared) is a denial the
                # host must not confuse with this, so it is an answer, not an error.
                return {'bot': None, 'bot_version': None, 'name': None}
            raise ProviderDenied('Agents unavailable.')
        self.default_bot(owner)
        if action == 'bots':
            # ADR 0209 phase 2: the trusted chat edge names the assistant kinds that the
            # control plane published for this member; each is created once, here.
            assistants = request.get('assistants', [])
            if assistants:
                self.bots.ensure_assistants(owner, assistants)
            result = self.bots.list(owner, assistants=tuple(assistants))
        elif action == 'bot_create':
            result = self.bots.create(owner, name=request['name'], instructions=request['instructions'],
                                      tools=request.get('tools'), icon=request.get('icon'))
        elif action == 'bot_update':
            result = self.bots.update(owner, request['bot'], name=request['name'], instructions=request['instructions'],
                                      **({'tools': request['tools']} if 'tools' in request else {}),
                                      **({'icon': request['icon']} if 'icon' in request else {}))
        elif action == 'bot_catalog_skills':
            # ADR 0270 amendment: a new version; its turns match unselected catalog skills.
            result = self.bots.update(owner, request['bot'], catalog_skills=request['on'])
        elif action == 'bot_own_browser':
            # ADR 0300 amendment, rule A4: the agent's later automated turns use its own session.
            result = self.bots.set_own_browser(owner, request['bot'], request['on'])
        elif action == 'bot_delete':
            result = self.bots.delete(owner, request['bot'])
            if self.schedules is not None:
                self.schedules.expire_bot(owner, request['bot'], 'bot-deleted')
        elif action == 'bot_share':
            # ADR 0010 row 3: the definition only, with a named subject of the
            # tenant; the recipient runs it on their own computer.
            result = self.bots.share(owner, request['bot'], request['subject'])
        elif action == 'bot_unshare':
            result = self.bots.unshare(owner, request['bot'], request['subject'])
        elif action == 'bot_proposal':
            # ADR 0052 amendment 2026-10-08: only the bot's owner sees or applies it.
            result = self.bots.instruction_proposal(owner, request['proposal'])
        elif action == 'bot_proposal_decide':
            if request['decision'] not in ('approve', 'decline'):
                raise ProviderDenied('Invalid proposal decision.')
            result = self.bots.decide_instruction_proposal(owner, request['proposal'],
                                                           request['decision'] == 'approve')
        else:
            identifier(request['conversation'])
            result = self.turn_bot_version(owner, request['conversation'])
            from .skill_store import deferred_turn_selected
            if deferred_turn_selected(self.consumer, owner, result['bot']):
                # ADR 0243: the page must not start this agent's computer while the member types.
                result = {**result, 'computer_on_demand': True}
        self.consumer.check(content)
        return result

    def _handle_schedule_action(self, action, request, owner, content):
        # The owner's view of the bot's pending schedules (ADR 0042): host
        # records, no conversation key. A cancel moves the change counter so
        # an open page refreshes.
        identifier(request['conversation'])
        if self.schedules is None:
            raise ProviderDenied('Scheduling unavailable.')
        # A foreign or missing conversation is refused as history refuses
        # it, not answered with an empty list.
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            default = self._default_bot_if_enabled(owner)
            if not store.active(owner['subject'], request['conversation'], default_bot=default):
                raise ProviderDenied('Content access denied.')
            self.reconcile_schedules(owner, store)
            if action == 'schedules':
                result = self._list_schedules(store, owner, request['conversation'])
        finally:
            store.close()
        if action == 'schedules':
            pass
        elif action == 'schedule_room':
            result = self.schedule_room(owner, request)
        elif action in ('schedule_preview', 'schedule_edit'):
            result = self._edit_schedule(action, owner, request)
        elif action == 'schedule_pause':
            # ADR 0042, 2026-10-12: only the owner pauses or resumes a routine.
            result = self.schedules.pause(owner, request['conversation'], request['schedule'], request['paused'],
                                          now=self.wall())
            if result['state'] != 'pending' and self.rooms is not None:
                self.rooms.end_relay(request['schedule'], 'ended-while-paused', now=self.wall())
            self.changed(owner, request['conversation'])
        else:
            result = self.schedules.cancel(owner, request['conversation'], request['schedule'], reason='owner')
            if self.rooms is not None:
                self.rooms.end_relay(request['schedule'], 'canceled', now=self.wall())
            self.changed(owner, request['conversation'])
        self.consumer.check(content)
        return result

    def _list_schedules(self, store, owner, conversation):
        result = self.schedules.list(owner, conversation)
        fired = self.schedules.latest_messages(owner, conversation)
        if fired:
            problems = store.routine_problems(owner['subject'], conversation, list(fired.values()))
            for item in result:
                message = fired.get(item['id'])
                if message is not None and message in problems:
                    item['problem'] = problems[message]
        if self.rooms is not None:
            # ADR 0133, 2026-10-11: where a routine posts, and whether its owner approved it.
            for item in result:
                if (room := self.rooms.relay_view(owner['tenant'], owner['subject'], item['id'])) is not None:
                    item['room'] = room
        return result

    def _edit_schedule(self, action, owner, request):
        # Only the owner's page edits a routine. A bound the
        # edit breaks is answered with its reason and field, for the form.
        try:
            if action == 'schedule_preview':
                result = {'routine': self.schedules.preview(
                    owner, request['conversation'], request['schedule'], request['spec'],
                    request['timezone'], now=self.wall())}
            else:
                result = self.schedules.edit(
                    owner, request['conversation'], request['schedule'], request['revision'],
                    request['spec'], request['timezone'], now=self.wall())
        except ScheduleRefused as exc:
            result = {'saved': False, 'refused': exc.member or SCHEDULE_EDIT_REFUSALS.get(
                exc.field, 'Check the routine settings.'), 'field': exc.field}
        if result.get('saved'):
            if self.rooms is not None:
                # The room posts and alerts name the routine as its owner does.
                self.rooms.relay_named(request['schedule'], result['routine'].get('name'))
            self.changed(owner, request['conversation'])
        return result

    def _handle_bot_personal_skill_action(self, action, request, owner, content):
        # ADR 0202: personal skills are files on the owner's computer; the host keeps
        # only the owner's per-bot selection. They are allowed under every profile.
        if self.skills is None or self.bots is None:
            raise ProviderDenied('Skills unavailable.')
        if action == 'personal_skill_forget':
            result = {'removed': self.skills.personal_forget(owner, request['name'])}
        else:
            self.bots.require_owner(owner, request['bot'])
            if action == 'bot_personal_skills':
                result = self.skills.bot_personal_list(owner, request['bot'])
            elif action == 'bot_personal_select':
                try:
                    result = self.skills.bot_personal_select(owner, request['bot'], request['name'],
                                                             request['description'])
                except SkillRefused as exc:
                    result = {'refused': str(exc)}
            else:
                result = self.skills.bot_personal_remove(owner, request['bot'], request['name'])
        self.consumer.check(content)
        return result

    def _handle_bot_skill_action(self, action, request, owner, content):
        if self.skills is None or self.bots is None:
            raise ProviderDenied('Skills unavailable.')
        self.bots.require_owner(owner, request['bot'])
        assistant = self.bots.kind_of(owner, request['bot'])
        if assistant is not None and action == 'bot_skills':
            result = self._assistant_bot_skills(owner, request['bot'])
        elif assistant is not None:
            # ADR 0241 amendment 2026-11-05: the assistant's Skills view holds these choices.
            result = {'refused': ASSISTANT_SKILLS_REFUSED}
        elif action == 'bot_skills':
            result = self._list_bot_skills(owner, request['bot'])
        elif action == 'bot_skill_select':
            result = self._select_bot_skill(owner, request)
        elif action == 'bot_skill_catalog_select':
            result = self._select_bot_catalog_skill(owner, request)
        elif action == 'bot_skill_catalog_remove':
            result = self.skills.bot_catalog_remove(owner, request['bot'], request['name'])
        else:
            result = self.skills.bot_remove(owner, request['bot'], request['name'])
        self.consumer.check(content)
        return result

    def _list_bot_skills(self, owner, bot):
        result = self.skills.bot_list(owner, bot)
        catalog_rows = self.skills.bot_catalog_list(owner, bot)
        if not catalog_rows:
            return result
        try:
            from .tool_catalog import RunOwner
            catalog = self.catalog_for(owner, bot)
            effective = catalog.effective_skills(
                RunOwner(owner['tenant'], owner['subject'], str(uuid4())), bot,
                None, self.skill_runtime_profile)
            available = {(item.scope, item.catalog_id, item.revision, item.digest): item
                         for item in effective if item.available}
            unread = False
            # A platform selection shows the newest revision it follows, so the page
            # offers no Update for it.
            from .skill_catalog_contract import BotSkillSelection

            def shown(row):
                stored = (row['scope'], row['catalog_id'], row['revision'], row['digest'])
                used = catalog.follow(BotSkillSelection(bot=bot, scope=row['scope'],
                    catalog_id=row['catalog_id'], revision=row['revision'], digest=row['digest']),
                    self.skill_runtime_profile)
                followed = (used.scope, used.catalog_id, used.revision, used.digest)
                return followed if followed in available else stored
        except (ProviderDenied, OSError, ValueError, TypeError):
            # A failed read says nothing about a revision. Only a read that
            # marks a selection unavailable lets the page select the current revision.
            available, unread = {}, True
            shown = lambda row: (row['scope'], row['catalog_id'], row['revision'], row['digest'])
        result += [{'name': row['name'], 'description': (
            available[key].description if key in available else
            'Skill details are temporarily unavailable.' if unread else 'Selected revision unavailable.'),
                    'identifier': f"{key[0]}:{key[1]}@{key[2]}",
                    'source': row['scope'], 'trust_level': 'verified' if key in available else 'unavailable',
                    'scan_verdict': 'safe' if key in available else 'unavailable',
                    'digest': key[3], 'selected': row['selected'],
                    'unavailable': key not in available and not unread}
                   for row in catalog_rows
                   for key in [shown(row)]]
        return result

    def _select_bot_skill(self, owner, request):
        identifier(request['conversation'])
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False,
                                       resolve_key=lambda *args: None)
        try:
            if not store.owned(owner['subject'], request['conversation']):
                raise ProviderDenied('Content access denied.')
        finally:
            store.close()
        try:
            if not hub_skills_offered(self.consumer, owner):
                # ADR 0157 item 4: no hub skill is selected for a bot under the profile.
                raise SkillRefused(HUB_SKILLS_OFF)
            return self.skills.bot_select(owner, request['bot'], request['conversation'], request['name'])
        except SkillRefused as exc:
            return {'refused': str(exc)}

    def _select_bot_catalog_skill(self, owner, request):
        if 'replace' in request and type(request['replace']) is not bool:
            raise ProviderDenied('Invalid skill selection.')
        try:
            from .tool_catalog import RunOwner
            catalog = (self.skill_catalog_authoring(owner, request['scope'], request['catalog_id'],
                                                     request['revision'])
                       if self.skill_catalog_authoring is not None
                       else self.catalog_for(owner, request['bot']))
            revision = catalog.available_revision(
                RunOwner(owner['tenant'], owner['subject'], str(uuid4())), request['bot'],
                None, self.skill_runtime_profile,
                request['scope'], request['catalog_id'], request['revision'])
            result = self.skills.bot_catalog_select(owner, request['bot'], revision,
                                                    replace=request.get('replace', False))
            # Readable at once, until the publisher's next snapshot holds it.
            if self.skill_catalog_authoring is not None:
                self.fresh_selections.record(owner, revision)
            return result
        except (ProviderDenied, SkillRefused, OSError, ValueError, TypeError) as exc:
            return {'refused': str(exc) if isinstance(exc, SkillRefused) else 'Skill not available.'}

    def _handle_personal_skill_attachment(self, action, request, owner, content):
        # ADR 0202 note 2026-10-21: a personal skill attached to the owner's own current
        # conversation with a bot that the owner created. The host keeps the name and the
        # description only; the bot reads the file with skill_view. An application guard.
        identifier(request['conversation'])
        if self.skills is None or self.bots is None:
            raise ProviderDenied('Skills unavailable.')
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            if action == 'skill_personal_detach':
                if not store.owned(owner['subject'], request['conversation']):
                    raise ProviderDenied('Content access denied.')
                bot = None
            else:
                # Only the owner's current private context: a retired context, a room
                # record, and another member's conversation are not found.
                default = (self.default_bot(owner) if self.platform_bot_version is not None else None)
                bot = next((current_bot for current_bot, current, _ in store.active_rows(
                    owner['subject'], default_bot=default) if current == request['conversation']), None)
                if bot is None:
                    raise ProviderDenied('Conversation not found.')
        finally:
            store.close()
        if action == 'skill_personal_detach':
            result = self.skills.personal_detach(owner, request['conversation'], request['name'])
        else:
            # A shared bot's recipient is refused here as for a foreign bot.
            self.bots.require_owner(owner, bot)
            try:
                result = self.skills.personal_attach(owner, request['conversation'], bot,
                                                     request['name'], request['description'])
            except SkillRefused as exc:
                result = {'refused': str(exc)}
        if not (isinstance(result, dict) and 'refused' in result):
            self.changed(owner, request['conversation'])
        self.consumer.check(content)
        return result

    def _handle_conversation_skill_action(self, action, request, owner, content):
        # The owner's attached skills (ADR 0091): host records, no
        # conversation key; a change moves the counter so the page refreshes.
        identifier(request['conversation'])
        if self.skills is None:
            raise ProviderDenied('Skills unavailable.')
        store = self.open_conversation(owner['tenant'], authorize=lambda *args: False, resolve_key=lambda *args: None)
        try:
            if not store.owned(owner['subject'], request['conversation']):
                raise ProviderDenied('Content access denied.')
        finally:
            store.close()
        if action == 'skills':
            result = self.skills.list(owner, request['conversation'])
            # ADR 0202 note 2026-10-21: then the personal skills attached by a skill command.
            hub = {item['name'] for item in result}
            result += [{'id': '', 'name': item['name'], 'description': item['description'], 'identifier': '',
                        'source': 'personal', 'trust_level': '', 'scan_verdict': '', 'digest': '',
                        'attached': item['attached']}
                       for item in self.skills.personal_attached(owner, request['conversation'])
                       if item['name'] not in hub]
        elif action == 'skill_attach':
            try:
                if not hub_skills_offered(self.consumer, owner):
                    # ADR 0157 item 4: no hub skill is attached under the profile.
                    raise SkillRefused(HUB_SKILLS_OFF)
                result = self.skills.attach(owner, request['conversation'], request['bundle'])
            except SkillRefused as exc:
                # A bound (already attached, too many): the page's own
                # message, as a schedule proposal's refusal is the model's.
                result = {'refused': str(exc)}
            else:
                self.changed(owner, request['conversation'])
        else:
            result = self.skills.detach(owner, request['conversation'], request['name'])
            self.changed(owner, request['conversation'])
        self.consumer.check(content)
        return result

    def _handle_store_action(self, action, request, owner, content, custody, keys):
        access = ConversationAccess(self.consumer, content, custody, keys, self.key_windows)

        def authorize(tenant, subject, operation, conversation, message=None):
            if action == 'cancel' and operation == 'finish' and message == request['message']:
                operation = 'history'
            return access.authorize(tenant, subject, operation, conversation, message)

        store = self.open_conversation(owner['tenant'], authorize=authorize, resolve_key=access.resolve_key,
                                       owner=owner)
        try:
            if action in ('room_share_preview', 'room_share'):
                # ADR 0133, 2026-10-10: a member shares one of their own bot's
                # answers; the room store decides membership and audience.
                return self.room_share(action, request, owner, content, store)
            if action in self._ACTIVE_CONVERSATION_ACTIONS:
                default = self._default_bot_if_enabled(owner)
                if not store.active(owner['subject'], request['conversation'], default_bot=default):
                    raise ProviderDenied('Conversation not found.')
            handler = self._STORE_ACTION_HANDLERS.get(action)
            if handler is None:
                raise ProviderDenied('Content operation denied.')
            result = getattr(self, handler)(store, owner, request)
            self.consumer.check(content)
            # Bound the private transport response; a shown file's part is the
            # one reply sized to the caller's largest frame (ADR 0145).
            from .model_protocol import MAX_FRAME_BYTES
            canonical_bytes(result, limit=MAX_FRAME_BYTES if action == 'shown_file' else
                            RPC_HISTORY_RESPONSE_LIMIT if action in ('history', 'history_page') else 65536)
            return result
        finally:
            store.close()

    def _transfer_context_state(self, owner, store, conversation, bot, *, previous=None):
        try:
            self.reconcile_schedules(owner, store)
        except (ProviderDenied, sqlite3.Error) as exc:
            # The content pointer has already committed. Let the owner
            # see the successful reset; standing/due reads repair the
            # second store before any old routine can wake.
            logging.getLogger(__name__).warning('Routine transfer pending: %s', type(exc).__name__)
        if previous is not None:
            try:
                self.carry_skills(owner, store, previous, conversation, bot)
            except (ProviderDenied, sqlite3.Error) as exc:
                # The reset has committed; the person reattaches.
                logging.getLogger(__name__).warning('Skill carry-over failed: %s', type(exc).__name__)

    def _create_or_ensure_conversation(self, store, owner, request, *, if_absent):
        bot = request.get('bot')
        if bot is not None:
            identifier(bot)
            if self.bots is None:
                raise ProviderDenied('Agents unavailable.')
            self.bots.current(owner, bot)  # the owner's or shared with them, not suspended or deleted
        elif self.bots is not None and self.platform_bot_version is not None:
            bot = self.default_bot(owner)
        if 'previous' in request:
            identifier(request['previous'])
        result = store.create(owner['subject'], bot, if_absent=if_absent,
                              default_bot=self._default_bot_if_enabled(owner))
        self._transfer_context_state(owner, store, result, bot, previous=request.get('previous'))
        return result

    def _handle_store_create(self, store, owner, request):
        return self._create_or_ensure_conversation(store, owner, request, if_absent=False)

    def _handle_store_ensure(self, store, owner, request):
        return self._create_or_ensure_conversation(store, owner, request, if_absent=True)

    def _handle_store_submit(self, store, owner, request):
        if 'spoken' in request and request['spoken'] is not True:
            raise ProviderDenied('Invalid spoken mark.')  # ADR 0305: true or absent
        result = store.submit(owner['subject'], request['conversation'], request['request'], request['text'],
                              attachments=request.get('attachments'), spoken=request.get('spoken', False))
        self.changed(owner, request['conversation'])
        return result

    def _handle_store_cancel(self, store, owner, request):
        store.finish(owner['subject'], request['conversation'], request['message'], 'canceled')
        if self.schedules is not None:
            self.schedules.agent_messages_cancel(request['message'])  # ADR 0260 section 5
        self.changed(owner, request['conversation'])
        return True

    def _handle_store_feedback(self, store, owner, request):
        result = store.record_feedback(owner['subject'], request['conversation'], request['message'],
                                       request['rating'], request['comment'])
        self.changed(owner, request['conversation'])
        return result

    def _handle_store_rename(self, store, owner, request):
        # Only the owner's current private context: a room record, a retired
        # context, and another member's conversation are not found above.
        result = store.rename(owner['subject'], request['conversation'], request['title'])
        self.changed(owner, request['conversation'])
        return result

    def _handle_store_learn_draft(self, store, owner, request):
        # ADR 0202 /learn: the owner's inactive draft, for the card under the reply.
        return store.skill_draft(owner['subject'], request['conversation'], request['draft'])

    def _handle_store_learn_draft_close(self, store, owner, request):
        # After the member's Save or Cancel. Closing saves nothing on the computer.
        result = store.close_skill_draft(owner['subject'], request['conversation'], request['draft'])
        self.changed(owner, request['conversation'])
        return result

    def _handle_store_past_conversations(self, store, owner, request):
        # Owner, 2026-11-03: the owner's own earlier conversations with one bot, which
        # New chat replaced; the store lists only this owner's records and skips room records.
        identifier(request['bot'])
        default = self._default_bot_if_enabled(owner)
        return store.past_conversations(owner['subject'], request['bot'], default_bot=default,
                                        before=request.get('before'))

    def _handle_store_reopen_conversation(self, store, owner, request):
        # The reopened conversation becomes its bot's current context; the one it replaces
        # stays the owner's record. Routines and selected skills move with the context, as a reset moves them.
        default = self._default_bot_if_enabled(owner)
        bot = store.bot_of(owner['subject'], request['conversation']) or default
        previous = next((current for current_bot, current, _ in store.active_rows(owner['subject'], default_bot=default)
                         if current_bot == bot), None)
        result = store.reopen(owner['subject'], request['conversation'], default_bot=default)
        carry_from = previous if previous is not None and previous != result else None
        self._transfer_context_state(owner, store, result, bot, previous=carry_from)
        self.changed(owner, result)
        return result

    def _handle_store_conversations(self, store, owner, request):
        # Chat lists only current contexts.
        default = self._default_bot_if_enabled(owner)
        return [dict(item, bot=item['bot'] or default)
                for item in store.conversation_list(owner['subject'], before=request.get('before'),
                                                    bot=request.get('bot'), default_bot=default)]

    def _handle_store_active(self, store, owner, request):
        default = self._default_bot_if_enabled(owner)
        return [{'bot': bot, 'conversation': conversation}
                for bot, conversation, _ in store.active_rows(owner['subject'], default_bot=default)]

    def _handle_store_attachment_wrap(self, store, owner, request):
        from .chat_attachments import key_bytes
        return store.wrap_attachment_key(owner['subject'], request['attachment'], key_bytes(request['key']),
                                         request['size'], request['sha256'])

    def _handle_store_attachment_key(self, store, owner, request):
        from .chat_attachments import key_value
        return {'key': key_value(store.own_attachment_key(owner['subject'], request['attachment']))}

    def _handle_store_shown_versions(self, store, owner, request):
        return store.shown_versions(owner['subject'], request['conversation'], request['path'])

    def _handle_store_conversation_files(self, store, owner, request):
        from .conversation_files import checked
        return checked(store.conversation_files(owner['subject'], request['conversation']))

    def _handle_store_history_page(self, store, owner, request):
        # ADR 0061: the owner's own read is the one read that carries feedback.
        return bounded_history_page(store.history_page(
            owner['subject'], request['conversation'], before=request['before'], limit=request['limit'],
            include_feedback=True), response_limit=RPC_HISTORY_RESPONSE_LIMIT)

    def _handle_store_history(self, store, owner, request):
        history = store.history(owner['subject'], request['conversation'], include_requests=True,
                                include_feedback=True)
        try:
            return bounded_history_response(history, response_limit=RPC_HISTORY_RESPONSE_LIMIT)
        except ProviderDenied:
            # The whole conversation no longer fits one reply: answer
            # with the newest turns that do, the last cut for display,
            # as the paged read does (a client on the unpaged read saw
            # "chat unavailable" for a long conversation, 2026-09-21).
            return bounded_history_page({'turns': history, 'next_before': None},
                                        response_limit=RPC_HISTORY_RESPONSE_LIMIT)['turns']
