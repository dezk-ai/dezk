"""Request validation, caller admission, and action dispatch for ``ConversationService``."""

from types import MappingProxyType

from . import _cs


class DispatchMixin:
    """Request holding, admission, field shapes, and action dispatch tables."""

    _CONTENT_ACTION_FIELDS = MappingProxyType({
        'create': (frozenset({'action', 'cookie'}), frozenset({'action', 'cookie', 'bot'}),
                   frozenset({'action', 'cookie', 'previous'}), frozenset({'action', 'cookie', 'bot', 'previous'})),
        'ensure': (frozenset({'action', 'cookie'}), frozenset({'action', 'cookie', 'bot'})),
        'submit': (frozenset({'action', 'cookie', 'conversation', 'request', 'text'}),
                   frozenset({'action', 'cookie', 'conversation', 'request', 'text', 'attachments'}),
                   frozenset({'action', 'cookie', 'conversation', 'request', 'text', 'spoken'}),
                   frozenset({'action', 'cookie', 'conversation', 'request', 'text', 'voice_status'}),
                   frozenset({'action', 'cookie', 'conversation', 'request', 'text', 'attachments', 'spoken'}),
                   frozenset({'action', 'cookie', 'conversation', 'request', 'text', 'attachments', 'voice_status'}),
                   frozenset({'action', 'cookie', 'conversation', 'request', 'text', 'spoken', 'voice_status'}),
                   frozenset({'action', 'cookie', 'conversation', 'request', 'text', 'attachments', 'spoken', 'voice_status'})),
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
        'routine_inbox': (frozenset({'action', 'cookie'}),),
        'learn_draft': (frozenset({'action', 'cookie', 'conversation', 'draft'}),),
        'learn_draft_close': (frozenset({'action', 'cookie', 'conversation', 'draft'}),),
        # ADR 0317: the member's choice for one agent, and the undo of what one turn saved.
        'bot_memory_capture': (frozenset({'action', 'cookie', 'bot'}), frozenset({'action', 'cookie', 'bot', 'on'})),
        'memory_undo': (frozenset({'action', 'cookie', 'conversation', 'message'}),),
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
        'schedule_run_now': (frozenset({'action', 'cookie', 'conversation', 'schedule'}),),
        # The owner edits a routine in place, after a preview.
        'schedule_preview': (frozenset({'action', 'cookie', 'conversation', 'schedule', 'spec', 'timezone'}),),
        'schedule_edit': (frozenset({'action', 'cookie', 'conversation', 'schedule', 'revision', 'spec', 'timezone'}),),
        'schedule_create_paused': (frozenset({'action', 'cookie', 'conversation', 'spec', 'timezone'}),),
        # ADR 0316 section 3: the background jobs of the conversation's agent, and the member's stop of one.
        'jobs': (frozenset({'action', 'cookie', 'conversation'}),),
        'job_stop': (frozenset({'action', 'cookie', 'conversation', 'job'}),),
        # ADR 0316 amendment of 2026-12-28: the member's answer to the question of a background turn.
        'question_answer': (
            frozenset({'action', 'cookie', 'conversation', 'turn', 'question', 'text'}),
            frozenset({'action', 'cookie', 'conversation', 'turn', 'question', 'text', 'check_only'}),
        ),
        # ADR 0316 section 8: the agent's goal, and the member's decision on it.
        'goal': (frozenset({'action', 'cookie', 'conversation'}),),
        'goal_decide': (frozenset({'action', 'cookie', 'conversation', 'goal', 'decision'}),
                        frozenset({'action', 'cookie', 'conversation', 'goal', 'decision', 'runs', 'budget_micros'})),
        'cancel': (frozenset({'action', 'cookie', 'conversation', 'message'}),),
        'steer': (
            frozenset({'action', 'cookie', 'conversation', 'message', 'request', 'text'}),
            frozenset({'action', 'cookie', 'conversation', 'message', 'request', 'text', 'spoken'}),
        ),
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
        'bot_job_spend': (frozenset({'action', 'cookie', 'bot', 'micros'}),),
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
        # ADR 0243 section 5: the member's host notes for /memory and /remember.
        'note_read': (frozenset({'action', 'cookie', 'scope', 'bot'}),),
        'note_append': (frozenset({'action', 'cookie', 'scope', 'bot', 'text', 'date'}),),
        'note_save': (frozenset({'action', 'cookie', 'scope', 'bot', 'text', 'version'}),),
        # docs/editions.md decision 2g: the open per-turn usage of the login's own runs.
        'run_usage': (frozenset({'action', 'cookie', 'runs'}),),
    })

    _HOST_ACTION_HANDLERS = MappingProxyType({
        **{name: 'wake' for name in (
            'schedule.due', 'schedule.wake', 'schedule.standing', 'schedule.bind', 'schedule.continue')},
        'message.due': '_handle_message_due',
        'message.wake': '_handle_message_wake',
        **{name: '_handle_job' for name in ('job.due', 'job.wake', 'job.state', 'job.reports', 'job.report')},
        **{name: 'room_turns' for name in (
            'room.due', 'room.wake', 'room.ended', 'room.turn', 'room.finished')},
        'run.bot': '_handle_run_bot',
        'run.paused': 'run_paused',
        'run.failed': 'run_failed',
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
            'bots', 'bot_create', 'bot_update', 'bot_catalog_skills', 'bot_own_browser', 'bot_job_spend', 'bot_delete',
            'bot_share', 'bot_unshare', 'turn_bot', 'bot_proposal', 'bot_proposal_decide')},
        **{name: '_handle_schedule_action' for name in (
            'schedules', 'schedule_cancel', 'schedule_pause', 'schedule_run_now', 'schedule_room',
            'schedule_preview', 'schedule_edit', 'schedule_create_paused')},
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
        'submit', 'cancel', 'steer', 'feedback', 'rename', 'history', 'history_page',
        'shown_file', 'shown_versions', 'conversation_files', 'learn_draft', 'learn_draft_close',
        'jobs', 'job_stop', 'question_answer', 'goal', 'goal_decide', 'memory_undo',
    })

    _STORE_ACTION_HANDLERS = MappingProxyType({
        'create': '_handle_store_create',
        'ensure': '_handle_store_ensure',
        'submit': '_handle_store_submit',
        'cancel': '_handle_store_cancel',
        'steer': '_handle_store_steer',
        'feedback': '_handle_store_feedback',
        'jobs': '_handle_store_jobs',
        'job_stop': '_handle_store_job_stop',
        'question_answer': '_handle_store_question_answer',
        'goal': '_handle_store_goal',
        'goal_decide': '_handle_store_goal_decide',
        'rename': '_handle_store_rename',
        'conversation_search': 'conversation_search',
        'routine_inbox': 'routine_inbox',
        'learn_draft': '_handle_store_learn_draft',
        'learn_draft_close': '_handle_store_learn_draft_close',
        'bot_memory_capture': '_handle_store_bot_memory_capture',
        'memory_undo': '_handle_store_memory_undo',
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
        'note_read': '_handle_store_note_read',
        'note_append': '_handle_store_note_append',
        'note_save': '_handle_store_note_save',
    })

    def handle(self, request, uid):
        """Retry one read when publication replaces its session mid-operation,
        and hold it through a lapse of published freshness.

        The retry starts from the cookie lookup and repeats every authority and
        key check against the newly applied envelopes.
        Writes never replay here because their first attempt may have committed.
        """
        from ..node_authority_runtime import held
        action = request.get('action') if isinstance(request, dict) else None
        if action not in self.REFRESHABLE_READS:
            return self._scoped_once(request, uid)
        # A replaced session (retryable by construction) and a freshness
        # lapse are both asked again; a final denial is raised as it stands.
        return held(lambda: self._scoped_once(request, uid),
                    wait=self.READ_HOLD_SECONDS, interval=self.READ_HOLD_INTERVAL)

    def _scoped_once(self, request, uid):
        """One attempt, whose checks share one node read (ADR 0249 amendment)."""
        cs = _cs()
        scope = getattr(self.consumer, 'request_scope', None)
        with scope() if scope is not None else cs.nullcontext():
            return self._handle_once(request, uid)

    def _handle_once(self, request, uid):
        cs = _cs()
        if not isinstance(request, dict):
            raise cs.ProviderDenied('Invalid service request.')
        action = request.get('action')
        if uid == self.publisher_uid:
            return self._handle_publisher_request(action, request)
        alerts_uid = getattr(self, 'alerts_uid', None)
        if alerts_uid is not None and uid == alerts_uid:
            return self._handle_alerts_request(action, request)
        if uid != self.caller_uid:
            raise cs.ProviderDenied('Service caller denied.')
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

    def _handle_publisher_request(self, action, request):
        # Node-backed content accepts no consumer session, snapshot or lease publication.
        cs = _cs()
        added = cs.publisher_request(action)
        if action not in cs.PUBLISHER_ACTIONS and added is None:
            raise cs.ProviderDenied('Node-backed content does not accept consumer publications.')
        if added is not None:
            return added(self, request)
        if self.role == 'content' and action in ('schedule.standing', 'schedule.bind'):
            return self.wake(action, request)
        if self.role == 'content' and action == 'room.sync':
            return self._handle_room_sync(request)
        if self.role == 'content' and action in ('room.standing', 'room.bind'):
            return self.room_turns(action, request)
        raise cs.ProviderDenied('Publisher operation denied.')

    def _validate_content_request(self, action, request):
        # docs/editions.md: a content request of an extension's chat action has its shapes and handler from the
        # ``chat_actions`` registry (:func:`extension_requests`); the open edition has none. An open request keeps
        # its own shapes.
        cs = _cs()
        if not isinstance(action, str):
            raise cs.ProviderDenied('Content operation denied.')
        extension = None if action in self._CONTENT_ACTION_FIELDS else cs.extension_requests().get(action)
        if (extension is None and action not in self._CONTENT_ACTION_FIELDS
                or set(request) not in (extension[0] if extension is not None else self._CONTENT_ACTION_FIELDS[action])):
            raise cs.ProviderDenied('Content operation denied.')
        return extension

    def _admit_content_caller(self, cookie):
        cs = _cs()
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
            raise cs.ProviderDenied('Content unavailable.')
        self.tenant_store(owner['tenant'])
        return content, custody, owner, keys

    def _handle_changes(self, action, request, owner, content):
        # The current login only; no key, no store, no audit: a number.
        cs = _cs()
        cs.identifier(request['conversation'])
        self.consumer.check(content)
        return {'version': self.version(owner, request['conversation'])}
