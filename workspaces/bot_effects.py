"""Published dispatch access to private conversation content and its keys.

The host model service names an admitted run, never an effective owner or prompt.
These content guards and the key source retain separate peer identities.
This module provides no public HTTP endpoint, model transport, or key lifecycle.
"""
from contextlib import ExitStack, contextmanager as contextmanager, nullcontext
import hashlib as hashlib
import json
import logging
import os
from pathlib import Path
import sys as sys
import threading
import time
from uuid import UUID as UUID, uuid4, uuid5 as uuid5

from .activity_state import tool_name as tool_name
from .conversation_service import PUBLISHER_ACTIONS, ConversationService, publisher_request, request_part
from .conversation_custody import ConversationKeys
from .agent_message_tools import message_prompt as message_prompt
from .connector_completion import (PROPOSAL_OUTCOME_NOTES as PROPOSAL_OUTCOME_NOTES,
                                   SILENT_RUN_NOTE as SILENT_RUN_NOTE, SPOKEN_NOTE as SPOKEN_NOTE)
from .conversations import (
    AGENT_RECORD_LIMIT as AGENT_RECORD_LIMIT,
    CONTEXT_PERCENT_LIMIT as CONTEXT_PERCENT_LIMIT,
    KEY_PAIR as KEY_PAIR,
    READ_ONLY_ORIGINS as READ_ONLY_ORIGINS,
    AgentMessageBusy as AgentMessageBusy,
    AgentJobBusy as AgentJobBusy,
    AgentMessageLimit as AgentMessageLimit,
    ConversationStore as ConversationStore,
    alignment_checked as alignment_checked,
    bounded_text,
    citations_checked as citations_checked,
    plugin_loads_checked as plugin_loads_checked,
    plugins_checked as plugins_checked,
    published_answer as published_answer,
    source_checked as source_checked,
)
from .content_delivery import ContentDeliveryBroker, lapsed as lapsed
from .desktop_authority import canonical_bytes as canonical_bytes
from .errors import ProviderDenied
from .timezones import zone as zone, zone_name as zone_name
from .model_protocol import (
    LEGACY_ANSWER_BYTES as LEGACY_ANSWER_BYTES,
    MAX_FRAME_BYTES as MAX_FRAME_BYTES,
    MAX_ROUNDS as MAX_ROUNDS,
)
from .model_runtime_clock import clock_rules as clock_rules, host_clock_checked as host_clock_checked
from .room_store import MEMORY_SOURCE as MEMORY_SOURCE, POST_LIMIT as POST_LIMIT

from .bot_effects_parts.rooms_and_schedules import RoomsAndSchedulesMixin as _RoomsAndSchedulesMixin
from .bot_effects_parts.skills_and_plugins import SkillsAndPluginsMixin as _SkillsAndPluginsMixin
from .bot_effects_parts.transcript_notes import (
    CALL_NOTE_ENDING as CALL_NOTE_ENDING,
    CANCELED_REQUEST as CANCELED_REQUEST,
    CARRIED_NOTE_ENDING as CARRIED_NOTE_ENDING,
    CATALOG_SKILL_UNAVAILABLE as CATALOG_SKILL_UNAVAILABLE,
    EARLIER_TOOLS_OPENING as EARLIER_TOOLS_OPENING,
    EARLIER_TURNS_RECORDED as EARLIER_TURNS_RECORDED,
    GIVEN_BACK_BYTES as GIVEN_BACK_BYTES,
    KEPT_LIMIT as KEPT_LIMIT,
    KEPT_SECONDS as KEPT_SECONDS,
    PAUSED_DRAFT as PAUSED_DRAFT,
    RELAY_PARTIAL_MARK as RELAY_PARTIAL_MARK,
    SEARCH_TURN_LIMIT as SEARCH_TURN_LIMIT,
    SKILLS_READ_NOTE as SKILLS_READ_NOTE,
    SKILL_INDEX_DESCRIPTION as SKILL_INDEX_DESCRIPTION,
    SKILL_INDEX_ROWS as SKILL_INDEX_ROWS,
    SKILL_READ_TOOLS as SKILL_READ_TOOLS,
    TURN_CLOCK_LIMIT as TURN_CLOCK_LIMIT,
    UNANSWERED_REQUEST as UNANSWERED_REQUEST,
    UNCONFIRMED_REPLY as UNCONFIRMED_REPLY,
    WAITING_REQUEST as WAITING_REQUEST,
    EarlierTranscripts as EarlierTranscripts,
    _ORIGIN_UNKNOWN as _ORIGIN_UNKNOWN,
    _TURN_VALUES_LOCK as _TURN_VALUES_LOCK,
    _journal_takes,
    bounded_agent_context as bounded_agent_context,
    bounded_history_context as bounded_history_context,
    command_scripts as command_scripts,
    earlier_tools_note as earlier_tools_note,
    given_back_answer as given_back_answer,
    given_back_context as given_back_context,
    may_message as may_message,
    paused_draft as paused_draft,
    proposal_outcome_note as proposal_outcome_note,
    read_skills as read_skills,
    recorded_calls as recorded_calls,
    room_readable as room_readable,
    run_effects,
    searchable_answer as searchable_answer,
    stopped_turn_note as stopped_turn_note,
    stored_turn as stored_turn,
    turn_transcript as turn_transcript,
)
from .bot_effects_parts.turn_context import TurnContextMixin as _TurnContextMixin
from .bot_effects_parts.turn_effects import (
    EFFECT_FIELDS as EFFECT_FIELDS,
    TurnEffectsMixin as _TurnEffectsMixin,
    _EarlyEffectResult,
    _parse_effect_request,
    _parse_finish_options as _parse_finish_options,
)


class BotEffectsService(
    _SkillsAndPluginsMixin,
    _RoomsAndSchedulesMixin,
    _TurnContextMixin,
    _TurnEffectsMixin,
):
    # The activity journal of a tracked node effect service, an extension's (see ``_journal_takes``).
    activity_journal = None
    # The consumer roles that this class serves, and the class and the role of its content service. An extension's
    # subclass serves the further role that it gives (docs/editions.md, ``workspaces.bot_authority_service.role_classes``).
    ROLES = frozenset({'content'})
    content_class, content_role = ConversationService, 'content'

    def __init__(self, authority, config, *, initialize=False, keys=None,
                 delivery_broker=None, company_skills=None, egress_requests=None,
                 skill_catalog=None, skill_runtime_profile=None, activity_journal=None):
        self.authority, self.consumer, self.config = authority, authority.consumer, config
        self.activity_journal = activity_journal
        # docs/editions.md (amendment of 2026-11-26): an activity journal of the effects is the generation activity of an
        # extension, which checks this service's configuration and journal (workspaces.firecracker.node_groups). The
        # open edition has none and refuses a journal or a configuration that names one (fail closed); a tree with
        # extensions refuses without its node groups (``provided``).
        from .extensions import provided
        groups = provided('node_groups')
        if groups is None:
            if activity_journal is not None or config.get('fleet_activity') is not None:
                raise ProviderDenied('An effect activity journal is not offered in this edition.')
        else:
            groups.effect_service_activity(self, authority, config, activity_journal)
        # ADR 0092: the control plane's registry answers which company skills a
        # subject receives; None serves the conversation's own attachments only.
        registry = config.get('company_skills')
        if company_skills is None and registry is not None:
            if (not isinstance(registry, dict) or set(registry) != {'registry', 'registry_uid'}
                    or type(registry['registry']) is not str or type(registry['registry_uid']) is not int):
                raise ProviderDenied('Invalid company skill registry configuration.')
            from .connector_endpoint_registry import registry_client
            company_skills = registry_client(registry['registry'], registry['registry_uid'])
        self.company_skill_client = company_skills
        from .skill_catalog_snapshot import PROFILE
        if skill_runtime_profile is None:
            skill_runtime_profile = config.get('skill_runtime_profile')
        if (skill_catalog is not None and not callable(skill_catalog)) or (
                skill_runtime_profile is not None and (
                    type(skill_runtime_profile) is not str or not PROFILE.fullmatch(skill_runtime_profile))):
            raise ProviderDenied('Invalid skill catalog configuration.')
        self.catalog_publication = None
        if skill_catalog is None and skill_runtime_profile is not None and authority.consumer.role == 'content':
            from .skill_catalog_publication import LocalSkillCatalogPublication
            self.catalog_publication = LocalSkillCatalogPublication()
            skill_catalog = self.catalog_publication.current
        self.skill_catalog = skill_catalog
        self.skill_runtime_profile = skill_runtime_profile
        from .skill_catalog_contract import runtime_tools_checked
        self.skill_runtime_tools = runtime_tools_checked(config.get('skill_runtime_tools', ()))
        authoring = config.get('catalog_authoring')
        self.skill_catalog_authoring = None
        if authoring is not None:
            if (authority.consumer.role != 'content' or skill_runtime_profile is None
                    or not isinstance(authoring, dict) or set(authoring) != {'registry', 'registry_uid'}
                    or type(authoring['registry']) is not str or not authoring['registry']
                    or type(authoring['registry_uid']) is not int or authoring['registry_uid'] < 0):
                raise ProviderDenied('Invalid skill catalog authoring configuration.')
            from .connector_endpoint_registry import registry_client
            from .skill_catalog_snapshot import SkillCatalogSnapshot
            client = registry_client(authoring['registry'], authoring['registry_uid'])

            def exact_authoring(owner, scope, catalog_id, revision):
                teams, item = client.catalog_skill(owner['tenant'], owner['subject'], scope,
                                                   catalog_id, revision, self.skill_runtime_profile)
                return SkillCatalogSnapshot(tenant=owner['tenant'], subject=owner['subject'],
                                            active_teams=teams, capabilities=self.current_skill_capabilities(owner),
                                            runtime_tools=self.skill_runtime_tools, revisions=[item],
                                            selections=[], expires_at=time.time() + 5)

            self.skill_catalog_authoring = exact_authoring
        # ADR 0120: the same registry takes a bot's egress access request and
        # lists the subject's own; None refuses the egress effects.
        egress = config.get('egress_requests')
        if egress_requests is None and egress is not None:
            if (not isinstance(egress, dict) or set(egress) != {'registry', 'registry_uid'}
                    or type(egress['registry']) is not str or type(egress['registry_uid']) is not int):
                raise ProviderDenied('Invalid egress request registry configuration.')
            from .connector_endpoint_registry import registry_client
            egress_requests = registry_client(egress['registry'], egress['registry_uid'])
        self.egress_client = egress_requests
        self.company_plugin_files_cache = {}  # digest -> files, bounded (ADR 0096)
        role = self.consumer.role
        if (role not in self.ROLES or type(config['caller_uid']) is not int
                or config['caller_uid'] < 0):
            raise ProviderDenied('Unsupported agent effects role.')
        self.keys = {} if keys is None else dict(keys)
        if delivery_broker is not None and not isinstance(
                delivery_broker, ContentDeliveryBroker):
            raise ProviderDenied('Invalid content delivery broker.')
        self.delivery_broker = delivery_broker
        # ADR 0059: the declared profile's ceiling on the effects this service
        # serves (a closed map; None means every effect the service has).
        capabilities = config.get('capabilities')
        if capabilities is not None and (not isinstance(capabilities, dict) or set(capabilities) != {
                'schedules', 'shared_publication'} or not all(type(v) is bool for v in capabilities.values())):
            raise ProviderDenied('Invalid effects capability ceiling.')
        self.capabilities = capabilities
        self.key_root = None
        if keys is None:
            # docs/editions.md decision 4: the open edition reads conversation keys from LocalKeys. A key service of an
            # extension gives its own source (``request_part``); without one this refuses. Only an open tree takes
            # the local keys: a tree with extensions refuses them before any key is read.
            if 'local_keys' in config:
                from .edition import open_only
                open_only('Local conversation keys are only for the open edition.')
                from .local_keys import LocalKeys
                self.key_source = lambda: LocalKeys(config['local_keys'])
            else:
                further = request_part()
                if further is None:
                    raise ProviderDenied('Conversation key source required.')
                self.key_source = further.key_source(config)
            for envelope in config.get('keys', []):
                adapter = ConversationKeys(self.key_source(), envelope)
                owner = adapter.binding['owner']
                identity = owner['tenant'], owner['subject']
                if identity in self.keys:
                    raise ProviderDenied('Duplicate conversation key owner.')
                self.keys[identity] = adapter
            # Keys this service created at runtime for owners enrolled after
            # the world started (ADR 0059 test 1), kept beside the content so
            # a reopen serves them again; the start set stays authoritative.
            if role == 'content' and config.get('content_root'):
                self.key_root = Path(config['content_root']) / 'keys'
                for path in sorted(self.key_root.glob('*.json')) if self.key_root.is_dir() else []:
                    try:
                        adapter = ConversationKeys(self.key_source(), json.loads(path.read_text()))
                    except (OSError, ValueError, ProviderDenied):
                        continue
                    owner = adapter.binding['owner']
                    self.keys.setdefault((owner['tenant'], owner['subject']), adapter)
        self.admission_lock = threading.Lock()
        with ExitStack() as startup:
            if config.get('schedule_publication') is not None:
                raise ProviderDenied('Schedule publication is retired; remove it from the configuration.')
            self.content = self.content_class(self.consumer, publisher_uid=authority.publisher_uid,
                skill_runtime_tools=self.skill_runtime_tools,
                caller_uid=config['caller_uid'], role=self.content_role,
                content_root=config.get('content_root'), keys=self.keys,
                content_database=config.get('content_database'),
                platform_bot_version=config.get('bot_version'),
                capabilities=self.capabilities,
                skill_catalog=self.current_skill_catalog if skill_catalog is not None else None,
                skill_runtime_profile=skill_runtime_profile,
                skill_catalog_authoring=self.skill_catalog_authoring,
                # ADR 0097: the alert notifier's uid reads finished turns and nothing else.
                alerts_uid=config.get('alerts_uid') if role == 'content' else None,
                observer_target=config.get('observer_target'))
            startup.callback(self.content.close)
            if role == 'content' and self.key_root is not None:
                self.content.admit_key = self.admit_key
            if role == 'content':
                self.content.effects_service = self
            if role == 'content':
                if (type(config['broker_uid']) is not int or config['broker_uid'] < 0
                        or config['broker_uid'] in (authority.publisher_uid, authority.controller_uid, config['caller_uid'])):
                    raise ProviderDenied('Separate model and content caller identities required.')
                bounded_text(config['instructions'], 16384)
                if initialize:
                    for tenant in {tenant for tenant, subject in self.keys}:
                        self.content.tenant_store(tenant)

            startup.pop_all()

    def admit_key(self, owner, access):
        """Create the conversation key of an owner this service did not start
        with, with their published login as the access reference (a key source
        that checks access admits the create on that login alone), record its
        envelope for reopens, and serve it from now on. One create per owner, whatever the concurrency."""
        identity = owner['tenant'], owner['subject']
        with self.admission_lock:
            adapter = self.keys.get(identity)
            if adapter is not None:
                return adapter
            source = self.key_source()
            binding = {'class': 'conversation-key', 'owner': {'tenant': owner['tenant'], 'subject': owner['subject']},
                       'key_version': 1}
            envelope = source.create(str(uuid4()), binding, access=access)
            adapter = ConversationKeys(source, envelope)
            self.key_root.mkdir(mode=0o700, exist_ok=True)
            path = self.key_root / f"{owner['subject']}.json"
            temporary = path.with_suffix('.json.tmp')
            with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as handle:
                handle.write(json.dumps(envelope, sort_keys=True))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
            self.keys[identity] = adapter
            logging.getLogger(__name__).warning('Conversation key admitted at runtime: subject=%s', owner['subject'][:8])
            return adapter

    def turn_live(self, message):
        """Whether a run for this message still holds an unretired grant here.
        An earlier turn without a terminal record blocks its conversation only
        while its run is live; a turn whose run retired without finishing (a
        worker killed by a restart, a terminal write that lapsed) reads as
        failed, so the conversation goes on. Before this, one such turn
        refused every later turn of the conversation for good ("Earlier
        conversation turn is incomplete", 2026-09-19)."""
        live = getattr(self.consumer, 'live_message', None)
        if callable(live):
            # Node mode: the shared dispatch record is the one place a run is
            # live (the legacy grant table below does not exist there; reading
            # it raised inside agent.context and every later turn of a
            # conversation with an unfinished earlier turn was refused,
            # iteration 66, 2026-09-20).
            return bool(live(message))
        if type(message) is not str:
            return False
        with self.consumer.lock:
            # Filtered in SQL: no unretired grant of another message is decoded.
            return self.consumer.records.live_message(message)

    def turn_waiting(self, owner, conversation, message):
        """Whether an unfinished turn is waiting in the queue for its AI provider to continue."""
        waiting = getattr(self.content, 'turn_waiting', None)
        return bool(callable(waiting) and waiting(owner, conversation, message))

    _delivery_closed_at = None

    def maintain(self, now=None):
        """ADR 0275: at most each minute, finish the delivery reservations of the turns past their deadline."""
        now = time.time() if now is None else now
        if self.delivery_broker is None or (self._delivery_closed_at is not None
                                            and now - self._delivery_closed_at < 60):
            return 0
        self._delivery_closed_at = now
        return self.delivery_broker.close_expired(lambda tenant: self.content.open_conversation(
            tenant, authorize=lambda *args: False, resolve_key=lambda *args: None), now)

    # Admit agent transcript/answer lines from the model broker: AGENT_RECORD_BYTE_LIMIT (128 KiB),
    # 32 KiB non-ASCII tool_result (~99 KiB under ensure_ascii=True), or 64 KiB non-ASCII tool_call
    # arguments (~197 KiB) plus JSON envelope.
    BROKER_REQUEST_BYTES = 256 * 1024

    def peer_request_limit(self, uid):
        """Admit larger JSON lines from trusted content peers: catalog revisions from the publisher,
        and agent transcript/answer effects from the model broker."""
        from .skill_catalog_contract import CATALOG_REQUEST_BYTES
        limit = None
        if uid == self.authority.publisher_uid and self.consumer.role == 'content' and self.catalog_publication is not None:
            limit = CATALOG_REQUEST_BYTES
        if self.consumer.role == 'content' and uid == self.config.get('broker_uid'):
            limit = max(limit or 0, self.BROKER_REQUEST_BYTES)
        return limit

    def handle(self, request, uid):
        if type(uid) is not int or uid < 0 or not isinstance(request, dict):
            raise ProviderDenied('Invalid agent effect request.')
        action = request.get('action')
        # The generation activity actions of a tracked node effect service. docs/editions.md (amendment of 2026-11-26): an
        # extension gives them and names the actions that it takes; without one they refuse.
        if action == 'generation.describe' or self.activity_journal is not None and _journal_takes(action):
            from .firecracker import node_groups
            return node_groups().effect_handle(self, request, uid)
        if uid == self.authority.publisher_uid and action == 'session':
            # Retain the content and key source pair used by browser history.
            return self.content.handle(request, uid)
        if uid == self.authority.publisher_uid and (action in PUBLISHER_ACTIONS or publisher_request(action) is not None):
            # ADR 0053: the publisher keeps each pending schedule's authority.
            return self.content.handle(request, uid)
        if uid == self.authority.publisher_uid and type(action) is str and action.startswith('skill_catalog.'):
            if self.consumer.role != 'content' or self.catalog_publication is None:
                raise ProviderDenied('Skill catalog publication unavailable.')
            publication = self.catalog_publication
            if action == 'skill_catalog.subject_refs' and set(request) == {'action', 'tenant', 'subject'}:
                return self.content.skills.catalog_subject_refs(
                    {'tenant': request['tenant'], 'subject': request['subject']})
            if action == 'skill_catalog.begin' and set(request) == {
                    'action', 'tenant', 'subject', 'generation', 'active_teams',
                    'capabilities', 'expires_at', 'count'}:
                return publication.begin(**{key: value for key, value in request.items() if key != 'action'})
            if action == 'skill_catalog.add' and set(request) == {'action', 'token', 'revision'}:
                publication.add(request['token'], request['revision'])
                return True
            if action == 'skill_catalog.commit' and set(request) == {'action', 'token'}:
                return publication.commit(request['token'])
            if action == 'skill_catalog.confirm' and set(request) == {'action', 'token'}:
                return publication.confirm(request['token'])
            raise ProviderDenied('Skill catalog publication unavailable.')
        if self.consumer.role == 'content':
            if self.config.get('alerts_uid') is not None and uid == self.config['alerts_uid']:
                # ADR 0097: the content service admits only its alert reads for this uid.
                if action not in ('alerts.since', 'alerts.changes'):
                    raise ProviderDenied('Alert reader denied.')
                return self.content.handle(request, uid)
            if uid == self.config['caller_uid'] and action in (
                    'create', 'ensure', 'submit', 'steer', 'skill_install_prepare', 'history', 'history_page', 'shown_file', 'shown_versions', 'conversation_files', 'attachment_wrap', 'attachment_key', 'feedback', 'rename', 'conversation_search', 'learn_draft', 'learn_draft_close', 'memory_undo', 'changes', 'cancel', 'jobs', 'job_stop', 'question_answer', 'goal', 'goal_decide',
                    'event_triggers', 'event_trigger_create', 'event_trigger_pause', 'event_trigger_delete', 'event.receive', 'schedules', 'schedule_cancel', 'schedule_pause', 'schedule_room',
                    'schedule_preview', 'schedule_edit',
                    'schedule.due', 'schedule.wake', 'schedule.continue', 'message.due', 'message.wake',
                    'job.due', 'job.wake', 'job.state', 'job.reports', 'job.report', 'room.due', 'room.wake', 'room.ended', 'room.turn', 'room.finished', 'run.bot', 'run.paused', 'run.failed',
                    'conversations', 'active', 'past_conversations', 'reopen_conversation',
                    'bots', 'bot_create', 'bot_update', 'bot_catalog_skills', 'bot_own_browser', 'bot_job_spend', 'bot_memory_capture', 'bot_delete', 'bot_share', 'bot_unshare',
                    'turn_bot', 'bot_proposal', 'bot_proposal_decide',
                    'assistant_calls', 'assistant_result', 'assistant_unavailable',
                    'rooms', 'room_reviews', 'room_history', 'room_post', 'room_changes', 'room_consent', 'room_routine',
                    'room_share_preview', 'room_share', 'room_folder', 'room_file', 'room_context', 'room_context_chunk', 'room_context_file',
                    'room_context_file_remove',
                    'skills', 'skill_attach', 'skill_detach', 'bot_skills', 'bot_skill_select', 'bot_skill_remove',
                    'bot_skill_catalog_select', 'bot_skill_catalog_remove',
                    'bot_personal_skills', 'bot_personal_select', 'bot_personal_remove', 'personal_skill_forget',
                    'skill_personal_attach', 'skill_personal_detach',
                    'note_read', 'note_append', 'note_save',
                    'activity_state', 'activity_ack', 'activity_stop_target', 'run_usage'):
                return self.content.handle(request, uid)
            if uid == self.config['caller_uid'] and type(action) is str:
                # docs/editions.md: the content requests of an extension's chat actions come from the chat edge too;
                # the open edition has none.
                from .conversation_service import extension_requests
                if action in extension_requests():
                    return self.content.handle(request, uid)
            if uid == self.config['broker_uid'] and action in (
                    'context', 'append', 'finish', 'agent.context', 'agent.round', 'steering.close', 'agent.append', 'agent.answer', 'agent.sources',
                    'agent.note.read', 'agent.note.write', 'agent.note.import', 'agent.message', 'agent.job', 'agent.jobs', 'agent.summary',
                    'agent.memory.take', 'agent.memory.save', 'agent.plan', 'agent.question', 'agent.goal', 'agent.goal.propose',
                    'alignment', 'source', 'citations', 'plugins', 'plugin_loads', 'schedule.propose', 'schedule.list', 'schedule.cancel',
                    'room.files.list', 'room.files.read', 'room.files.write', 'room.files.stage', 'room.skill.helper',
                    'desktop.alert', 'routine.problem', 'egress.propose', 'egress.list', 'app.propose', 'app.run', 'app.list',
                    'bot.propose_instructions', 'personal_skill.draft',
                    'conversation.search', 'conversation.read', 'skill.list', 'skill.view', 'skill.catalog.search', 'skill.catalog.view', 'skill.catalog.read', 'agent.plugin', 'attachment.list', 'attachment.key',
                    'file.begin', 'file.chunk', 'file.finish',
                    'assistant.call', 'assistant.poll', 'assistant.mark', 'turn.usage') or (
                    uid == self.config['broker_uid'] and type(action) is str and action in run_effects()):
                # One effect reads its owner's node policy once (ADR 0249 note of 2026-11-12).
                scope = getattr(self.consumer, 'owner_scope', None)
                with scope() if scope is not None else nullcontext():
                    return self.effect(request)
        return self.authority.handle(request, uid)

    _shown_uploads = None
    _shown_uploads_lock = threading.Lock()

    def effect(self, request):
        action, request, extra, opts = _parse_effect_request(request)
        run = request['run']
        state, current = self._make_dispatch_check(run)
        # The authority validates the record once and returns that grant.
        _, grant = self.authority.checked_dispatch(run)
        activity = (self.activity_journal.effect(grant, action)
                    if self.activity_journal is not None else nullcontext())
        with activity:
            owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
            if action == 'turn.usage':
                result = self._effect_turn_usage(request, owner, conversation, message, run)
                current()
                return result
            # ADR 0052: the grant's version must be one of the conversation's bot's;
            # the platform's pinned version is the default bot's first.
            bot = self.content.grant_bot(owner, conversation, grant['bot_version'], run=run)
            if action in extra:
                # A run effect of a tool kind, bound to this run's tenant, subject, bot and run from the grant, never
                # to model-supplied identities (ADR 0118 amendment 2026-10-08).
                result = extra[action][1](self, action, request, owner, bot['bot'], grant['run'])
                current()
                return result
            direct = self._DIRECT_EFFECT_HANDLERS.get(action)
            if direct is not None:
                result = getattr(self, direct)(action, request, grant, bot, opts)
                if isinstance(result, _EarlyEffectResult):
                    return result.value
                current()
                return result
            key = self.keys.get((owner['tenant'], owner['subject']))
            if key is None:
                raise ProviderDenied('Conversation key unavailable.')
            with self._open_effect_store(action, owner, conversation, message, key, state, current) as store:
                if action == 'agent.message':
                    result = self.agent_message(grant, store, bot, request)
                    current()
                    return result
                if action == 'agent.job':
                    result = self.agent_job(grant, store, bot, request)
                    current()
                    return result
                if action == 'agent.goal.propose':
                    result = self.agent_goal_propose(grant, store, bot, request)
                    current()
                    return result
                if action == 'agent.jobs':
                    result = self.agent_job_control(grant, store, bot, request, state)
                    current()
                    return result
                handler = getattr(self, self._STORE_EFFECT_HANDLERS[action])
                result = handler(action, request, grant, bot, opts, store, current)
                if isinstance(result, _EarlyEffectResult):
                    return result.value
                current()
                return self._finalize_store_effect(action, request, grant, store, result)
