"""Private content/publication transport for the controlled ADR 0021 profile.

Unix peer credentials authenticate distinct publisher and content-adapter
roles. This is not a public chat API, dispatch service, or model broker.

Domain mixins and helpers live under ``workspaces.conversation_service_parts``
and are composed or re-exported here.
"""
from contextlib import ExitStack, nullcontext as nullcontext
import functools
import json as json
import logging as logging
import os
import sqlite3 as sqlite3
import threading
from collections import OrderedDict
import copy
import time
from types import MappingProxyType
from uuid import uuid4 as uuid4

from .activity_state import (
    CACHE_SECONDS as CACHE_SECONDS,
    DEFAULT_REACH_DAYS as DEFAULT_REACH_DAYS,
    LOST_SECONDS as LOST_SECONDS,
    LiveRuns,
    RANGES as RANGES,
    REACH_DAYS as REACH_DAYS,
    REACH_WARMUP_SECONDS as REACH_WARMUP_SECONDS,
    RULES as RULES,
    STEP_SECONDS as STEP_SECONDS,
    STOP_SINCE_TOLERANCE as STOP_SINCE_TOLERANCE,
    WINDOW_SECONDS as WINDOW_SECONDS,
    bot_states as bot_states,
)
from .agent_message_tools import (
    AGENT_MESSAGE_HOPS as AGENT_MESSAGE_HOPS,
    FAILED_NOTE as FAILED_NOTE,
    delivered_answer as delivered_answer,
    fitted as fitted,
)
from .alert_changes import alert_changes as alert_changes
from .conversation_authority import (
    ConversationAccess as ConversationAccess,
    ConversationKeyWindows,
)
from .conversation_service_parts.bots_and_skills import BotAndSkillMixin as _BotAndSkillMixin
from .conversation_service_parts.dispatch import DispatchMixin as _DispatchMixin
from .conversation_service_parts.rooms_and_activity import RoomAndActivityMixin as _RoomAndActivityMixin
from .conversation_service_parts.schedules_and_messages import (
    LIMITS_ALERT as LIMITS_ALERT,
    LIMITS_RELAY_CLAUSE as LIMITS_RELAY_CLAUSE,
    SCHEDULE_EDIT_REFUSALS as SCHEDULE_EDIT_REFUSALS,
    SCHEDULE_LIMIT_FAILURES as SCHEDULE_LIMIT_FAILURES,
    SCHEDULE_START_FAILURES as SCHEDULE_START_FAILURES,
    ScheduleAndMessageMixin as _ScheduleAndMessageMixin,
    paused_alert_text as paused_alert_text,
)
from .conversation_service_parts.store_actions_and_history import (
    DISPLAY_CUT_NOTE as DISPLAY_CUT_NOTE,
    KEPT_RECORDS_LIMIT as KEPT_RECORDS_LIMIT,
    StoreActionsAndHistoryMixin as _StoreActionsAndHistoryMixin,
    _display_cut as _display_cut,
    _smallest_size as _smallest_size,
    bounded_history_page as bounded_history_page,
    bounded_history_response as bounded_history_response,
)
from .conversations import (
    MESSAGE_LIMIT as MESSAGE_LIMIT,
    ConversationStore as ConversationStore,
    KeyChecks,
    TranscriptChecks,
    identifier as identifier,
)
from .desktop_authority import canonical_bytes as canonical_bytes
from .errors import ProviderDenied
from .identifiers import json_copy as json_copy
from .schedule_store import (
    AGENT_MESSAGE_SECONDS as AGENT_MESSAGE_SECONDS,
    LABEL_LIMIT as LABEL_LIMIT,
    LATE_SECONDS as LATE_SECONDS,
    ScheduleRefused as ScheduleRefused,
    routine_label as routine_label,
    schedule_stops as schedule_stops,
)
from .service_rpc import (
    RPC_HISTORY_RESPONSE_LIMIT as RPC_HISTORY_RESPONSE_LIMIT,
    RPC_RESPONSE_LIMIT as RPC_RESPONSE_LIMIT,
    canonical as canonical,
)
from .skill_catalog_contract import ASSISTANT_SKILLS_REFUSED as ASSISTANT_SKILLS_REFUSED
from .skill_store import (
    HUB_SKILLS_OFF as HUB_SKILLS_OFF,
    SkillRefused as SkillRefused,
    hub_skills_offered as hub_skills_offered,
)
from .stream_wake import AUTHORITY_DUE, owner_key, room_key as room_key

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


class ConversationService(
    _DispatchMixin,
    _ScheduleAndMessageMixin,
    _RoomAndActivityMixin,
    _BotAndSkillMixin,
    _StoreActionsAndHistoryMixin,
):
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

    REFRESHABLE_READS = frozenset({'history', 'history_page', 'changes', 'bots', 'bot_skills', 'bot_personal_skills',
                                  'schedules', 'turn_bot', 'skill_install_prepare', 'conversations', 'active', 'conversation_search', 'routine_inbox', 'past_conversations',
                                  'rooms', 'room_history', 'room_changes', 'jobs', 'goal', 'note_read'})

    # The world-wide repair pass ran on every schedule poll (every 5 s from
    # every workspace host), opening a store per owner. It only repairs
    # a reset interrupted between the two stores; the reset itself repairs
    # its own owner at once. Only an idle due poll is throttled: standing
    # publication, wake, and a poll with a due schedule always repair first.
    REPAIR_SECONDS = 30
    _repaired_at = None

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
        self._voice_status_lock, self._voice_status = threading.Lock(), OrderedDict()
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
            # ADR 0316 amendment of 2026-12-28: unfinished turns waiting for their AI provider to continue.
            self.waiting_turns = {}
            self.activity_cache = {}
            # ADR 0178: each company's activity history reach in days, as the publisher sent it.
            self.activity_reach = {}
            self.activity_lock = threading.Lock()
            self.store_lock = threading.Lock()  # ADR 0107: one runtime store creation at a time
            self._stores = stores.pop_all()

    def close(self):
        if self.key_windows is not None:
            self.key_windows.close()
        self._stores.close()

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

    VOICE_STATUS_MAX_ENTRIES = 1024

    def record_voice_status(self, owner, status):
        """Keep the latest ephemeral browser voice diagnostic snapshot in memory per owner."""
        from .voice_tools import validate_voice_status
        cleaned = validate_voice_status(status)
        key = (owner['tenant'], owner['subject'])
        entry = {'available': True, 'recorded_at': int(time.time()), 'status': cleaned}
        with self._voice_status_lock:
            self._voice_status[key] = entry
            self._voice_status.move_to_end(key)
            while len(self._voice_status) > self.VOICE_STATUS_MAX_ENTRIES:
                self._voice_status.popitem(last=False)

    def read_voice_status(self, owner):
        """Return the owner's latest in-memory browser voice diagnostic snapshot, or absent."""
        key = (owner['tenant'], owner['subject'])
        with self._voice_status_lock:
            entry = self._voice_status.get(key)
            if entry is None:
                return {'available': False, 'reason': 'No recent browser voice snapshot is available for this session.'}
            return copy.deepcopy(entry)

    def version(self, owner, conversation):
        with self.versions_lock:
            return self.versions.get((owner['tenant'], owner['subject'], conversation), 0)

    def authority_due(self):
        """Ask the publisher to publish the authority of a new job or agent message now, not at its next pass."""
        if self.stream_wake is not None:
            self.stream_wake.mark(AUTHORITY_DUE)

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


del (
    _BotAndSkillMixin,
    _DispatchMixin,
    _RoomAndActivityMixin,
    _ScheduleAndMessageMixin,
    _StoreActionsAndHistoryMixin,
)
