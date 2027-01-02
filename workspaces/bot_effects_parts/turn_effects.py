"""Effect request parsing, dispatch/store opening, channel effects, and turn lifecycle handlers."""

from contextlib import contextmanager

from . import _be

# dezk-ai/dezk#363: what conversation.search reads; `all` is the default.
SEARCH_KINDS = ('all', 'messages', 'work')
EFFECT_FIELDS = {
    'context': {'action', 'run'},
    'append': {'action', 'run', 'sequence', 'text'},
    'finish': {'action', 'run', 'outcome'},
    'agent.context': {'action', 'schema', 'run'},
    'agent.round': {'action', 'schema', 'run'},
    'steering.close': {'action', 'run'},
    'agent.sources': {'action', 'schema', 'run'},
    'agent.message': {'action', 'schema', 'run', 'round', 'call', 'target', 'text'},
    'agent.job': {'action', 'schema', 'run', 'round', 'call', 'tasks'},
    'agent.jobs': {'action', 'schema', 'run', 'round', 'call', 'operation', 'job', 'text'},
    'agent.note.read': {'action', 'schema', 'run', 'target'},
    'agent.note.write': {'action', 'schema', 'run', 'target', 'text'},
    'agent.note.import': {'action', 'schema', 'run', 'notes'},
    'agent.memory.take': {'action', 'schema', 'run', 'ready'},
    'agent.memory.save': {'action', 'schema', 'run', 'facts'},
    'agent.summary': {'action', 'schema', 'run', 'through', 'text'},
    'agent.plan': {'action', 'schema', 'run', 'todos'},
    'agent.question': {'action', 'schema', 'run', 'call', 'questions'},
    'agent.goal': {'action', 'schema', 'run', 'result', 'cost'},
    'agent.goal.propose': {'action', 'schema', 'run', 'round', 'call', 'goal', 'limits'},
    'agent.append': {'action', 'schema', 'run', 'round', 'sequence', 'origin', 'record'},
    'agent.answer': {'action', 'schema', 'run', 'round', 'sequence', 'answer_sequence', 'text'},
    'alignment': {'action', 'run', 'round', 'result'},
    'source': {'action', 'run', 'sequence', 'source'},
    'citations': {'action', 'run', 'citations'},
    'plugins': {'action', 'run', 'plugins'},
    'plugin_loads': {'action', 'run', 'loads'},
    'schedule.propose': {'action', 'run', 'spec'},
    'schedule.list': {'action', 'run'},
    'schedule.cancel': {'action', 'run', 'schedule'},
    'room.files.list': {'action', 'run'},
    'room.files.read': {'action', 'run', 'name', 'offset'},
    'room.files.write': {'action', 'run', 'name', 'content', 'append'},
    'room.skill.helper': {'action', 'run', 'skill', 'helper'},
    'room.files.stage': {'action', 'run', 'name', 'content', 'append', 'base'},
    'desktop.alert': {'action', 'run'},
    'routine.problem': {'action', 'run'},
    'egress.propose': {'action', 'run', 'destination', 'reason'},
    'egress.list': {'action', 'run'},
    'app.propose': {'action', 'run', 'name', 'port', 'command', 'cwd'},
    'app.run': {'action', 'run', 'name', 'port', 'command', 'cwd', 'owner_only'},
    'app.list': {'action', 'run'},
    'bot.propose_instructions': {'action', 'run', 'mode', 'text', 'reason'},
    'bot.propose_create': {'action', 'run', 'name', 'instructions', 'icon', 'reason'},
    'personal_skill.draft': {'action', 'run', 'name', 'description', 'text'},
    'conversation.search': {'action', 'run', 'query', 'limit'},
    'conversation.read': {'action', 'run', 'conversation', 'message', 'offset'},
    'voice.status': {'action', 'run'},
    'skill.list': {'action', 'run'},
    'skill.catalog.search': {'action', 'run', 'query', 'offset'},
    'skill.catalog.view': {'action', 'run', 'scope', 'catalog_id', 'revision', 'digest', 'file_path', 'offset'},
    'skill.catalog.read': {'action', 'run', 'name', 'file_path', 'offset'},
    'skill.view': {'action', 'run', 'name', 'file_path', 'offset'},
    'attachment.list': {'action', 'run'},
    'attachment.key': {'action', 'run', 'attachment'},
    'file.begin': {'action', 'run', 'name', 'title', 'size', 'sha256'},
    'file.chunk': {'action', 'run', 'offset', 'data'},
    'file.finish': {'action', 'run'},
    'agent.plugin': {'action', 'schema', 'run', 'name', 'revision'},
    # ADR 0209 phase 2: an assistant bot's answered calls and outside-content marks.
    'assistant.call': {'action', 'run', 'call', 'name', 'arguments', 'outside', 'held', 'key'},
    'assistant.poll': {'action', 'run', 'call'},
    'assistant.mark': {'action', 'run', 'kinds'},
    # docs/editions.md decision 2g: the open broker's usage of one model call of this turn.
    'turn.usage': {'action', 'run', 'record'},
}


def _parse_finish_options(request):
    """Extract and validate optional fields allowed on a ``finish`` effect request."""
    be = _be()
    opts = {
        'clarification': False,
        'clarification_questions': None,
        'stopped': None,
        'set_aside': None,
        'restarted': False,
        'working': None,
        'acknowledged': None,
        'steering_seen': None,
        'failure': None,
        'context_fill': None,
        'context_tokens': None,
        'correction': {},
        'work': None,
    }
    if 'work' in request:
        # dezk-ai/dezk#363: the turn's tool calls, as the model session tallied them, for the turn's work log entry.
        from ..work_log import tally_checked
        try:
            opts['work'] = tally_checked(request['work'])
        except ValueError:
            raise be.ProviderDenied('Invalid agent content operation.') from None
        request = {k: v for k, v in request.items() if k != 'work'}
    if 'clarification' in request:
        if request['clarification'] is not True:
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['clarification'] = True
        request = {k: v for k, v in request.items() if k != 'clarification'}
    if 'clarification_questions' in request:
        if not opts['clarification'] or request.get('outcome') != 'completed':
            raise be.ProviderDenied('Invalid agent content operation.')
        from ..hermes_clarification import validate_clarification_questions
        opts['clarification_questions'] = validate_clarification_questions(request['clarification_questions'])
        request = {k: v for k, v in request.items() if k != 'clarification_questions'}
    if 'stopped' in request:
        if request['stopped'] not in ('time', 'rounds', 'repeats', 'corrections'):
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['stopped'] = request['stopped']
        request = {k: v for k, v in request.items() if k != 'stopped'}
    if 'set_aside' in request:
        if type(request['set_aside']) is not int or not 1 <= request['set_aside'] <= 4096:
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['set_aside'] = request['set_aside']
        request = {k: v for k, v in request.items() if k != 'set_aside'}
    if 'restarted' in request:
        if request['restarted'] is not True or opts['set_aside'] is None:
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['restarted'] = True
        request = {k: v for k, v in request.items() if k != 'restarted'}
    if 'working' in request:
        if (type(request['working']) is not int or not 1 <= request['working'] <= 4096
                or request.get('outcome') != 'completed'):
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['working'] = request['working']
        request = {k: v for k, v in request.items() if k != 'working'}
    if 'acknowledged' in request:
        value = request['acknowledged']
        if (request.get('outcome') not in ('completed', 'round_limit')
                or type(value) is not dict
                or set(value) != {'records', 'pieces'}
                or any(type(value[name]) is not int or not 0 <= value[name] <= be.AGENT_RECORD_LIMIT for name in value)):
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['acknowledged'] = dict(value)
        request = {k: v for k, v in request.items() if k != 'acknowledged'}
    if 'steering_seen' in request:
        if (request.get('outcome') != 'completed' or type(request['steering_seen']) is not int
                or not 0 <= request['steering_seen'] <= 64):
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['steering_seen'] = request['steering_seen']
        request = {k: v for k, v in request.items() if k != 'steering_seen'}
    if 'failure' in request:
        from ..denials import CATALOG
        if request['failure'] not in CATALOG or request.get('outcome') != 'failed':
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['failure'] = request['failure']
        request = {k: v for k, v in request.items() if k != 'failure'}
    if 'context' in request:
        if (type(request['context']) is not int or not 0 <= request['context'] <= be.CONTEXT_PERCENT_LIMIT
                or request.get('outcome') != 'completed'):
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['context_fill'] = request['context']
        request = {k: v for k, v in request.items() if k != 'context'}
    if 'context_tokens' in request:
        if opts['context_fill'] is None:
            raise be.ProviderDenied('Invalid agent content operation.')
        from ..conversations import context_tokens_checked
        opts['context_tokens'] = context_tokens_checked(request['context_tokens'])
        request = {k: v for k, v in request.items() if k != 'context_tokens'}
    if 'corrected' in request:
        if request.get('outcome') != 'round_limit' or type(request['corrected']) is not bool:
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['correction']['corrected'] = request['corrected']
        request = {k: v for k, v in request.items() if k != 'corrected'}
    return request, opts


def _parse_effect_request(request):
    """Validate an effect request against closed schemas and strip optional action fields."""
    be = _be()
    fields = dict(be.EFFECT_FIELDS)
    # The run effects of a tool kind add their own closed requests; the open edition has none.
    extra = be.run_effects()
    if set(extra) & set(fields):
        from ..edition import EditionRefused
        raise EditionRefused('The run effects of the tool kind are malformed.')
    fields.update((name, set(value[0])) for name, value in extra.items())
    action = request['action']
    if action == 'finish':
        request, opts = be._parse_finish_options(request)
    else:
        opts = {
            'clarification': False,
            'clarification_questions': None,
            'stopped': None,
            'set_aside': None,
            'restarted': False,
            'working': None,
            'acknowledged': None,
            'steering_seen': None,
            'failure': None,
            'context_fill': None,
            'context_tokens': None,
            'correction': {},
            'work': None,
        }
    opts['round_start'] = 0
    if action == 'agent.round' and 'start' in request:
        if type(request['start']) is not int or not 0 <= request['start'] <= be.AGENT_RECORD_LIMIT:
            raise be.ProviderDenied('Invalid agent content operation.')
        opts['round_start'] = request['start']
        request = {k: v for k, v in request.items() if k != 'start'}
    # dezk-ai/dezk#363: a history search reads the turns' text, their work log entries, or both.
    opts['search_kind'] = 'all'
    if action == 'conversation.search' and 'kind' in request:
        if request['kind'] not in SEARCH_KINDS:
            raise be.ProviderDenied('Invalid conversation history search.')
        opts['search_kind'] = request['kind']
        request = {k: v for k, v in request.items() if k != 'kind'}
    # dezk-ai/dezk#363: a note read can also give the date and the conversation of each entry.
    opts['note_dated'] = False
    if action == 'agent.note.read' and 'dated' in request:
        if request['dated'] is not True:
            raise be.ProviderDenied('Invalid workspace note.')
        opts['note_dated'] = True
        request = {k: v for k, v in request.items() if k != 'dated'}
    opts['alert_text'] = None
    opts['alert_markdown'] = None
    opts['alert_severity'] = 'info'
    if action == 'desktop.alert':
        from ..desktop_alert_tools import (
            alert_markdown as checked_alert_markdown,
            alert_severity as checked_alert_severity,
            alert_text as checked_alert_text,
        )
        if 'text' in request:
            opts['alert_text'] = checked_alert_text(request['text'])
        if 'markdown' in request:
            opts['alert_markdown'] = checked_alert_markdown(request['markdown'])
        if 'severity' in request:
            opts['alert_severity'] = checked_alert_severity(request['severity'])
        request = {k: v for k, v in request.items() if k not in ('text', 'markdown', 'severity')}
    opts['problem_cat'] = opts['problem_cid'] = None
    if action == 'routine.problem':
        from ..routine_problem_tools import problem_call_id, problem_category, problem_summary, problem_tool
        opts['problem_cat'] = problem_category(request.get('category'))
        # The summary and the tool are checked here; the record keeps only the category and the call.
        problem_summary(request.get('summary'))
        if 'tool' in request:
            problem_tool(request['tool'])
        if 'call_id' in request:
            opts['problem_cid'] = problem_call_id(request['call_id'])
        request = {k: v for k, v in request.items() if k not in ('category', 'summary', 'tool', 'call_id')}
    # ADR 0178: a shown file may name its workspace path, which groups its versions.
    opts['shown_path'] = opts['shown_of'] = None
    if action == 'file.begin' and 'path' in request:
        opts['shown_path'] = request['path']
        request = {k: v for k, v in request.items() if k != 'path'}
    # The slides of a deck that this turn showed name the deck.
    if action == 'file.begin' and 'of' in request:
        opts['shown_of'] = request['of']
        request = {k: v for k, v in request.items() if k != 'of'}
    opts['skill_scope'] = None
    if action == 'skill.view' and 'scope' in request:
        from ..skill_catalog_contract import PLATFORM_GUIDE_NAME
        if (request['scope'] != 'platform'
                or request.get('name') != PLATFORM_GUIDE_NAME
                or request.get('file_path') not in (None, 'SKILL.md')):
            raise be.ProviderDenied('Invalid scoped guide read.')
        opts['skill_scope'] = 'platform'
        request = {key: value for key, value in request.items() if key != 'scope'}
    if (set(request) != fields[action]
            or (action.startswith('agent.')
                and (type(request['schema']) is not int or request['schema'] != 1))):
        raise be.ProviderDenied('Invalid agent content operation.')
    return action, request, extra, opts


class _EarlyEffectResult:
    """Wrapper for a handler result that returns from effect() without the trailing check/epilogue."""

    __slots__ = ('value',)

    def __init__(self, value):
        self.value = value


class TurnEffectsMixin:
    """Domain mixin for dispatch checks, external channel effects, and store-backed turn effects."""

    _DIRECT_EFFECT_HANDLERS = {
        'agent.goal': '_effect_agent_goal',
        'voice.status': '_effect_voice_status',
        'assistant.call': '_effect_assistant',
        'assistant.poll': '_effect_assistant',
        'assistant.mark': '_effect_assistant',
        'schedule.propose': '_effect_schedule',
        'schedule.list': '_effect_schedule',
        'schedule.cancel': '_effect_schedule',
        'room.skill.helper': '_effect_room_skill_helper',
        'room.files.list': '_effect_room_files',
        'room.files.read': '_effect_room_files',
        'room.files.write': '_effect_room_files',
        'room.files.stage': '_effect_room_files',
        'egress.propose': '_effect_egress',
        'egress.list': '_effect_egress',
        'bot.propose_instructions': '_effect_bot_propose_instructions',
        'bot.propose_create': '_effect_bot_propose_create',
        'app.propose': '_effect_app',
        'app.run': '_effect_app',
        'app.list': '_effect_app',
        'agent.plugin': '_effect_agent_plugin',
        'skill.catalog.search': '_effect_skill_catalog',
        'skill.catalog.view': '_effect_skill_catalog',
        'skill.catalog.read': '_effect_skill_catalog',
        'skill.list': '_effect_skill',
        'skill.view': '_effect_skill',
        'file.begin': '_effect_file_upload',
        'file.chunk': '_effect_file_upload',
    }

    _STORE_EFFECT_HANDLERS = {
        'desktop.alert': '_effect_desktop_alert',
        'routine.problem': '_effect_routine_problem',
        'personal_skill.draft': '_effect_personal_skill_draft',
        'file.finish': '_effect_file_finish',
        'attachment.list': '_effect_attachment',
        'attachment.key': '_effect_attachment',
        'conversation.search': '_effect_conversation_search',
        'conversation.read': '_effect_conversation_read',
        'agent.sources': '_effect_agent_sources',
        'agent.round': '_effect_agent_round',
        'steering.close': '_effect_steering_close',
        'context': '_effect_context',
        'agent.context': '_effect_context',
        'agent.append': '_effect_agent_append',
        'agent.note.import': '_effect_agent_note_import',
        'agent.memory.take': '_effect_agent_memory_take',
        'agent.memory.save': '_effect_agent_memory_save',
        'agent.summary': '_effect_agent_summary',
        'agent.plan': '_effect_agent_plan',
        'agent.question': '_effect_agent_question',
        'agent.note.read': '_effect_agent_note',
        'agent.note.write': '_effect_agent_note',
        'agent.answer': '_effect_agent_answer',
        'alignment': '_effect_turn_evidence',
        'source': '_effect_turn_evidence',
        'citations': '_effect_turn_evidence',
        'plugins': '_effect_turn_evidence',
        'plugin_loads': '_effect_turn_evidence',
        'append': '_effect_append',
        'finish': '_effect_finish',
    }

    def _effect_voice_status(self, action, request, grant, bot, opts):
        """ADR 0305: return the member's latest ephemeral in-memory browser voice diagnostic snapshot."""
        return self.content.read_voice_status(grant['owner'])

    def assistant_effect(self, action, request, owner, conversation, message, run, bot):
        """ADR 0209 phase 2: record an answered call of an assistant bot, read its
        state, or mark its conversation. Owner, conversation, and bot come from
        the run's grant, never from the request."""
        from ..assistant_contract import AssistantContractError
        be = _be()
        bots = getattr(self.content, 'bots', None)
        if bots is None or not bot.get('kind'):
            raise be.ProviderDenied('Assistant calls unavailable.')
        try:
            if action == 'assistant.call':
                if type(request['held']) is not bool:
                    raise be.ProviderDenied('Invalid assistant call.')
                event = bots.assistant_record(
                    owner, bot=bot['bot'], conversation=conversation, run=run, call=request['call'],
                    name=request['name'], arguments=request['arguments'], outside=request['outside'],
                    held=request['held'], key=request['key'])
                # An open assistant page lists the new call at its next read.
                self.content.changed(owner, conversation)
                return {'event': event}
            if action == 'assistant.poll':
                polled = bots.assistant_poll(owner, request['call'])
                answer = polled['answer']
                return {'state': polled['state'],
                        **({'status': answer['status'], 'content': answer['content']} if answer is not None else {})}
            return bots.assistant_mark(owner, conversation, request['kinds'])
        except AssistantContractError as error:
            raise be.ProviderDenied('Invalid assistant call.') from error

    def egress_effect(self, action, request, owner, bot, run):
        from ..connector_endpoint_registry import EGRESS_DESTINATION_LIMIT, EGRESS_REASON_LIMIT, egress_text
        be = _be()
        client = self.egress_client
        if client is None:
            raise be.ProviderDenied('Egress requests unavailable.')
        if action == 'egress.propose':
            try:
                destination = egress_text(request['destination'], EGRESS_DESTINATION_LIMIT)
                reason = egress_text(request['reason'], EGRESS_REASON_LIMIT)
            except be.ProviderDenied:
                return {'refused': 'invalid-arguments'}
            try:
                return client.egress_propose(owner['tenant'], owner['subject'], bot=bot, run=run,
                                             destination=destination, reason=reason)
            except (be.ProviderDenied, OSError, ValueError, TimeoutError):
                # The registry is unreachable or answered badly: the model reads
                # a closed refusal and tells the user; nothing was stored.
                return {'refused': 'unavailable'}
        try:
            return client.egress_list(owner['tenant'], owner['subject'])
        except (be.ProviderDenied, OSError, ValueError, TimeoutError):
            return []

    def follow_shares(self, owner, conversation, path, name, data):
        """ADR 0280 (owner, 2026-11-09): a shared link follows its file. The new version goes to
        the member's shares of this conversation and path; the control plane checks
        each update. A failure leaves the shares on their earlier version and the tool's result as it is."""
        be = _be()
        client = self.egress_client
        if client is None or not path or not hasattr(client, 'share_update'):
            return
        try:
            client.share_update(owner['tenant'], owner['subject'], conversation, path, name, data)
        except (be.ProviderDenied, OSError, ValueError, TimeoutError) as exc:
            be.logging.getLogger(__name__).warning('Shared link not updated: conversation=%s reason=%s',
                                                   conversation[:8], type(exc).__name__)

    def app_effect(self, action, request, owner, bot, run):
        """ADR 0138: a bot's request to publish an app; only the member approves it."""
        from ..app_contract import bot_request_checked, checked_owner_only
        be = _be()
        client = self.egress_client
        if client is None:
            return {'refused': 'unavailable'} if action in ('app.propose', 'app.run') else []
        if action in ('app.propose', 'app.run'):
            try:
                name, port, command, cwd = bot_request_checked(request['name'], request['port'], request['command'],
                                                               request['cwd'])
                values = {'name': name, 'port': port, 'command': command, 'cwd': cwd}
                if action == 'app.run':
                    values['owner_only'] = checked_owner_only(request['owner_only'])
            except be.ProviderDenied:
                return {'refused': 'invalid-arguments'}
            try:
                send = client.app_propose if action == 'app.propose' else client.app_run
                return send(owner['tenant'], owner['subject'], bot=bot, run=run, **values)
            except (be.ProviderDenied, OSError, ValueError, TimeoutError):
                return {'refused': 'unavailable'}
        try:
            return client.app_list(owner['tenant'], owner['subject'])
        except (be.ProviderDenied, OSError, ValueError, TimeoutError):
            return []

    def shown_uploads(self):
        from ..shown_files import ShownUploads
        if self._shown_uploads is None:
            # One instance only: an upload begun on a second one would be lost.
            with self._shown_uploads_lock:
                if self._shown_uploads is None:
                    self._shown_uploads = ShownUploads(_be().time.monotonic)
        return self._shown_uploads

    def _make_dispatch_check(self, run):
        """ADR 0282 decision 1: per-call dispatch check state shared by authorize, resolve and effect."""
        state = {'last': None, 'adjacent': False}

        def current():
            # The grant as the consumers hold it now, read and checked under
            # the authority's lock. The host renews a grant (a new sequence and
            # digest) while a turn runs; a record read once at the start of a
            # call was denied as replaced when the renewal landed during the
            # call (a finish in flight, four owners, 2026-09-15).
            state['adjacent'] = False
            state['last'] = self.authority.dispatch_record(run)
            return state['last']

        return state, current

    @contextmanager
    def _open_effect_store(self, action, owner, conversation, message, key, state, current):
        be = _be()

        def authorize(tenant, subject, operation, target, item=None):
            # ADR 0282 decision 1: a history read is not a step, so after the first check of
            # this call it uses that check; the response has its own check. A write checks.
            if operation != 'history' or item is not None or state['last'] is None:
                current()
                state['adjacent'] = True
            else:
                state['adjacent'] = False
            search_read = (action in ('conversation.search', 'conversation.read') and operation == 'history'
                           and item is None)
            # ADR 0243 section 5: a note is the member's, and the grant's owner is the member.
            if action in ('agent.note.read', 'agent.note.write', 'agent.note.import'):
                # The call may read its own turn's request, for the turn's origin.
                if operation == 'history':
                    return (tenant == owner['tenant'] and subject == owner['subject'] and target == conversation
                            and item is None)
                return (tenant == owner['tenant'] and subject == owner['subject'] and target == subject
                        and operation == ('note-read' if action == 'agent.note.read' else 'note-write'))
            # ADR 0317: a batch reads the member's own messages in this conversation only. A save adds to the
            # member's note and marks this turn.
            if action in ('agent.memory.take', 'agent.memory.save'):
                return (tenant == owner['tenant'] and subject == owner['subject']
                        and ((item is None and target == subject and operation in ('note-read', 'note-write'))
                             or (item is None and operation == 'history' and target == conversation)
                             or (action == 'agent.memory.save' and operation == 'append'
                                 and (target, item) == (conversation, message))))
            # ADR 0290: the run stores a summary for its own conversation only.
            if action == 'agent.summary':
                return (tenant == owner['tenant'] and subject == owner['subject'] and target == conversation
                        and ((item is None and operation in ('summary', 'history'))
                             or (operation == 'append' and item == message)))
            # dezk-ai/dezk#363: the run keeps the plan of its own conversation only.
            if action == 'agent.plan':
                return (tenant == owner['tenant'] and subject == owner['subject'] and target == conversation
                        and item is None and operation == 'plan')
            # ADR 0316 section 3: a note for a job goes to the hidden conversation of the one job that the handler
            # matched to this owner and agent (``agent_job_control``). It opens no other conversation.
            if action == 'agent.jobs' and operation == 'submit':
                return (tenant == owner['tenant'] and subject == owner['subject'] and item is None
                        and target is not None and target == state.get('job_conversation'))
            # A room turn's context reads the agent's own note that its owner shares with the room.
            if operation == 'note-read' and action in ('context', 'agent.context', 'agent.round'):
                return tenant == owner['tenant'] and subject == owner['subject'] and target == subject
            return (tenant == owner['tenant'] and subject == owner['subject']
                    and (target == conversation or search_read)
                    and ((operation == 'history' and item is None) or
                         (operation in ('append', 'finish') and item == message)))

        context_secret = None  # Owned by this invocation, never the service or session.

        def resolve(tenant, subject):
            nonlocal context_secret
            if tenant != owner['tenant'] or subject != owner['subject']:
                raise be.ProviderDenied('Conversation owner denied.')
            if action in ('agent.context', 'agent.round') and context_secret is not None:
                return context_secret
            # ADR 0227: `current()` checks the dispatch before each use, and the
            # window ends with the login, not with the 30-second grant. ADR 0282
            # decision 1: in ConversationStore.key() the authorize check just before
            # serves, because no step comes between them.
            record = state['last'] if be.KEY_PAIR.get() and state['adjacent'] else current()
            value, windows = record['payload'], self.content.key_windows
            released = False

            def release():
                nonlocal released
                released = True
                return key(tenant, subject, access=current())

            def login_end():
                return self.content.consumer.session(value['session_digest'])['payload']['expires_at_ms'] / 1000

            secret = release() if windows is None else windows.resolve(value, release, login_end)
            if released:
                current()
            if action in ('agent.context', 'agent.round'):
                context_secret = secret
            return secret

        store = self.content.open_conversation(owner['tenant'], authorize=authorize, resolve_key=resolve, owner=owner)
        try:
            yield store
        finally:
            context_secret = None
            store.close()

    def _effect_turn_usage(self, request, owner, conversation, message, run):
        # docs/editions.md decision 2g: metadata for the line under the answer, bound to the grant's owner,
        # conversation, turn and run. It is not content, so it needs no conversation key and no agent.
        store = self.content.open_conversation(owner['tenant'], authorize=lambda *args: False,
                                               resolve_key=lambda *args: None)
        try:
            store.record_turn_usage(owner['subject'], conversation, message, run, request['record'])
        finally:
            store.close()
        return True

    def _effect_assistant(self, action, request, grant, bot, opts):
        return self.assistant_effect(
            action, request, grant['owner'], grant['conversation'], grant['message'], request['run'], bot)

    def _effect_egress(self, action, request, grant, bot, opts):
        # ADR 0120: a request for network access, bound to this run's
        # tenant, subject, bot and run from the grant; the control plane's
        # registry records it and never changes a policy. The reviewer
        # already judged the call under 'automation'.
        return self.egress_effect(action, request, grant['owner'], bot['bot'], grant['run'])

    def _effect_bot_propose_instructions(self, action, request, grant, bot, opts):
        # ADR 0052 amendment 2026-10-08: a proposal for this run's own bot,
        # against the version the turn runs; only its owner applies it.
        be = _be()
        if self.content.bots is None:
            return be._EarlyEffectResult({'refused': 'unavailable'})
        try:
            return self.content.bots.propose_instructions(
                grant['owner'], bot['bot'], bot['bot_version'], request['text'], request['reason'],
                grant['conversation'], mode=request['mode'])
        except be.ProviderDenied as exc:
            reason = str(exc)
            return {'refused': 'not-your-bot' if reason == 'Agent not found.'
                    else 'changed' if 'changed since' in reason
                    else 'unchanged' if 'unchanged' in reason
                    else 'invalid'}

    def _effect_bot_propose_create(self, action, request, grant, bot, opts):
        # A proposal to create a new agent for this owner; nothing changes until approved.
        be = _be()
        if self.content.bots is None:
            return be._EarlyEffectResult({'refused': 'unavailable'})
        try:
            return self.content.bots.propose_create(
                grant['owner'], bot['bot'], bot['bot_version'],
                name=request['name'], instructions=request['instructions'],
                icon=request['icon'], reason=request['reason'],
                conversation=grant['conversation'])
        except be.ProviderDenied as exc:
            reason = str(exc)
            return {'refused': 'not-your-bot' if reason == 'Agent not found.'
                    else 'changed' if 'changed since' in reason
                    else 'too-many-pending' if 'Too many pending' in reason
                    else 'invalid'}

    def _effect_app(self, action, request, grant, bot, opts):
        # ADR 0138: an app request bound to this run's tenant, subject, bot and
        # run from the grant; the member approves it on the platform's page.
        return self.app_effect(action, request, grant['owner'], bot['bot'], grant['run'])

    def _effect_file_upload(self, action, request, grant, bot, opts):
        # ADR 0145: a shown file's bytes, held for this run until finish
        # encrypts them; no key is released for each chunk.
        uploads = self.shown_uploads()
        if action == 'file.begin':
            return uploads.begin(request['run'], request['name'], request['title'], request['size'],
                                 request['sha256'], opts['shown_path'], opts['shown_of'])
        return uploads.chunk(request['run'], request['offset'], request['data'])

    def _effect_desktop_alert(self, action, request, grant, bot, opts, store, current):
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        if self.delivery_broker is None:
            raise be.ProviderDenied('Trusted alert record audit is unavailable.')
        alert_text, alert_markdown, alert_severity = (
            opts['alert_text'], opts['alert_markdown'], opts['alert_severity'])
        digest = be.hashlib.sha256(be.canonical_bytes({
            'kind': 'bot-requested', 'conversation': conversation, 'message': message,
            'text': alert_text, 'markdown': alert_markdown, 'severity': alert_severity,
        })).hexdigest()
        return self.delivery_broker.record(
            grant, 'conversation.bot-alert', 1, 0, digest,
            ledger=store, effect=lambda: store.request_bot_alert(owner['subject'], conversation, message,
                                                                 alert_text, alert_markdown, alert_severity))

    def _effect_routine_problem(self, action, request, grant, bot, opts, store, current):
        from ..routine_problem_tools import MAX_REPORTS_PER_TURN
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        problem_cat, problem_cid = opts['problem_cat'], opts['problem_cid']
        turn_row = be.stored_turn(store, owner, conversation, message)
        if not isinstance(turn_row, dict) or turn_row.get('origin') != 'schedule':
            return {'reported': False, 'reason': 'not-scheduled'}
        result, newly_recorded = store.record_routine_problem(
            owner['subject'], conversation, message, problem_cat,
            call_id=problem_cid, limit=MAX_REPORTS_PER_TURN)
        if newly_recorded:
            # Closed, content-free operator telemetry; never logs tenant summary or tool text.
            print(f'routine-problem: category={problem_cat} count={result["count"]}',
                  file=be.sys.stderr, flush=True)
            self.content.changed(owner, conversation)
        return result

    def _effect_file_finish(self, action, request, grant, bot, opts, store, current):
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        name, title, data, path, of = self.shown_uploads().take(request['run'])
        result = store.record_shown_file(owner['subject'], conversation, message, name, title, data,
                                         path=path, of=of)
        if 'refused' not in result:
            self.content.changed(owner, conversation)  # an open page shows the card
            if of is None:
                self.follow_shares(owner, conversation, path, name, data)
        return result

    def _effect_attachment(self, action, request, grant, bot, opts, store, current):
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        if action == 'attachment.list':
            # ADR 0141: the admitted message's own attachment records, for
            # the fetch tool; names and digests, never bytes.
            return store.attachments(owner['subject'], conversation, message)
        # ADR 0141: one file's data key, only for a file the admitted
        # message carries; the worker decrypts it from the spool.
        from ..chat_attachments import key_value
        return {'key': key_value(store.turn_attachment_key(owner['subject'], conversation, message,
                                                           request['attachment']))}

    def _effect_agent_append(self, action, request, grant, bot, opts, store, current):
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        if (type(request['round']) is not int or not 1 <= request['round'] <= be.MAX_ROUNDS
                or type(request['sequence']) is not int
                or not 0 <= request['sequence'] < be.AGENT_RECORD_LIMIT):
            raise be.ProviderDenied('Invalid agent transcript position.')
        if self.delivery_broker is None:
            raise be.ProviderDenied('Trusted content record audit is unavailable.')
        wrapper = be.ConversationStore.agent_record(request['round'], request['origin'], request['record'])
        digest = be.hashlib.sha256(be.ConversationStore.agent_record_bytes(wrapper)).hexdigest()
        stored = self.delivery_broker.record(
            grant, 'conversation.agent-record', request['round'], request['sequence'], digest,
            ledger=store, effect=lambda: store.append_agent_record(
                owner['subject'], conversation, message, request['sequence'],
                request['round'], request['origin'], request['record']))
        return ({'schema': 1, 'message': message, 'generation': grant['generation'],
                 'round': request['round'], 'sequence': stored,
                 'transcript_end': stored + 1, 'origin': request['origin'],
                 'record_digest': digest}
                if stored == request['sequence'] else None)

    def _effect_agent_note_import(self, action, request, grant, bot, opts, store, current):
        from guest.hermes.tool_frames import FrameDenied, validate_notes_exported
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        try:
            notes = validate_notes_exported({'operation': 'notes.exported', 'schema': 1, 'complete': True,
                                             'notes': request['notes']})['notes']
        except FrameDenied as exc:
            raise be.ProviderDenied('Invalid workspace note.') from exc
        if not self.room_note_allowed(store, owner, conversation, message, None):
            raise be.ProviderDenied('Workspace note denied for a room turn.')
        return {'imported': store.note_import(
            owner['subject'], [(item['scope'], item['bot'], item['text']) for item in notes])}

    def _effect_agent_goal(self, action, request, grant, bot, opts):
        """ADR 0316 section 8: a goal's run gives its result, or its cost. The grant names the owner and the turn,
        and the turn names the run and the goal; the request names none of them."""
        schedules = self.content.schedules
        if schedules is not None and schedules.agent_goal_run_note(
                grant['owner'], bot['bot'], grant['message'], result=request['result'], cost=request['cost']):
            return {'recorded': True}
        return {'recorded': False, 'reason': 'not-a-goal-run'}

    def _effect_agent_plan(self, action, request, grant, bot, opts, store, current):
        # dezk-ai/dezk#363: the grant names the owner, the conversation, the turn and the agent; the request names only the plan.
        be = _be()
        if type(request['todos']) is not list:
            raise be.ProviderDenied('Invalid plan.')
        return store.store_plan(grant['owner']['subject'], grant['conversation'], grant['message'], bot['bot'],
                                request['todos'])

    def _effect_agent_question(self, action, request, grant, bot, opts, store, current):
        # ADR 0316 amendment of 2026-12-28: the grant names the turn. The host decides whether and until when it waits:
        # only a background job's or a routine's turn, and a routine that runs once only while its authority stands.
        from ..schedule_store import FIRED_GRACE_SECONDS
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        schedules, latest, shown = getattr(self.content, 'schedules', None), None, conversation
        job = None if schedules is None else schedules.agent_job_for_turn(message)
        if job is not None:
            shown = job['conversation']
        else:
            chain = None if schedules is None else schedules.chain(message)
            if chain is None:
                return {'until': None}
            if chain['schedule']['every'] is None:
                latest = (chain['schedule']['fired_at'] or 0) + FIRED_GRACE_SECONDS - 300
        until = store.question_ask(owner['subject'], conversation, message, request['call'], request['questions'],
                                   latest=latest, shown=shown)
        if until is not None:
            for changed in {conversation, shown}:
                self.content.changed(owner, changed)
        return {'until': until}

    def _effect_agent_summary(self, action, request, grant, bot, opts, store, current):
        # ADR 0290: the turns it covers must be earlier turns of the run's own conversation; the grant
        # names the conversation, and the request names only the last covered turn and the text.
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        if type(request['through']) is not str or type(request['text']) is not str:
            raise be.ProviderDenied('Invalid conversation summary.')
        history = store.history(owner['subject'], conversation, include_details=False)
        position = next((index for index, item in enumerate(history) if item['message'] == message), None)
        if (position is None or history[position].get('origin') == 'room'
                or request['through'] not in [item['message'] for item in history[:position]]):
            raise be.ProviderDenied('Conversation summary turn not found.')
        return store.store_summary(owner['subject'], conversation, request['through'], request['text'],
                                   turn=message)

    def _effect_agent_memory_take(self, action, request, grant, bot, opts, store, current):
        """ADR 0317: keep this turn's message for the next batch and give the batch when it is due: the
        member's own words, and what the agent's note and the profile already hold."""
        be = _be()
        from ..memory_capture import LEARNED, own_words
        from ..workspace_note_tools import parse_entries
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        if type(request['ready']) is not bool:
            raise be.ProviderDenied('Invalid memory capture.')
        if not self.captures_memory(store, owner, bot, self.stored_origin(store, owner, conversation, message)):
            return {'batch': None}
        messages = []
        for source, item, moment in store.take_memory_batch(owner['subject'], bot['bot'], conversation, message,
                                                            ready=request['ready']):
            try:
                turn = store.history_turn(owner['subject'], source, item, include_details=False, prior=False)
            except be.ProviderDenied:
                continue  # The conversation or the message was deleted or expired while it waited.
            words = own_words(turn['text']) if turn.get('origin') is None else ''
            if words:
                messages.append({'date': be.time.strftime('%Y-%m-%d', be.time.gmtime(moment)), 'text': words})
        if not messages:
            return {'batch': None}
        known = [entry.removeprefix(LEARNED) for scope, note in (('bot', bot['bot']), ('profile', ''))
                 for entry in parse_entries(store.note_read(owner['subject'], scope, note))]
        return {'batch': {'known': known, 'messages': messages}}

    def _effect_agent_memory_save(self, action, request, grant, bot, opts, store, current):
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        if not self.captures_memory(store, owner, bot, self.stored_origin(store, owner, conversation, message)):
            raise be.ProviderDenied('Memory capture denied.')
        return {'saved': store.save_learned(owner['subject'], bot['bot'], conversation, message, request['facts'])}

    def _effect_agent_note(self, action, request, grant, bot, opts, store, current):
        # ADR 0243 section 5. The grant names the member and the bot, never the request.
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        places = {'memory': ('bot', bot['bot']), 'user': ('profile', ''), 'shared': ('shared', ''),
                  **be.ConversationStore.CONTEXT_NOTES}
        if request['target'] not in places or (action == 'agent.note.write'
                                               and request['target'] == 'shared'):
            raise be.ProviderDenied('Invalid workspace note.')
        if not self.room_note_allowed(store, owner, conversation, message, request['target']):
            raise be.ProviderDenied('Workspace note denied for a room turn.')
        scope, note_bot = places[request['target']]
        # dezk-ai/dezk#363: an agent's own note and the profile keep the date and the conversation of each entry.
        dated = request['target'] in ('memory', 'user')
        if action == 'agent.note.read':
            if opts['note_dated']:
                if not dated:
                    raise be.ProviderDenied('Invalid workspace note.')
                text, dates = store.note_read(owner['subject'], scope, note_bot, dated=True)
                return {'text': text, 'dates': dates}
            return {'text': store.note_read(owner['subject'], scope, note_bot)}
        store.note_write(owner['subject'], scope, request['text'], note_bot,
                         conversation=conversation if dated else None)
        return {'saved': True}

    def _effect_agent_answer(self, action, request, grant, bot, opts, store, current):
        # One text piece is one delivery, for both of its rows.
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        if (type(request['round']) is not int or not 1 <= request['round'] <= be.MAX_ROUNDS
                or type(request['sequence']) is not int
                or not 0 <= request['sequence'] < be.AGENT_RECORD_LIMIT):
            raise be.ProviderDenied('Invalid agent transcript position.')
        if self.delivery_broker is None:
            raise be.ProviderDenied('Trusted content delivery admission is unavailable.')
        wrapper = be.ConversationStore.agent_record(request['round'], 'host-observed', {
            'type': 'message', 'role': 'assistant', 'content': request['text']})
        digest = be.hashlib.sha256(be.ConversationStore.agent_record_bytes(wrapper)).hexdigest()
        stored = self.delivery_broker.append(
            grant, request['answer_sequence'], request['text'],
            transcript={'round': request['round'], 'sequence': request['sequence'], 'digest': digest},
            ledger=store, recheck=lambda: current() is not None,
            recover=lambda: store.observe_delivery(owner['subject'], conversation, message,
                sequence=request['answer_sequence'], text=request['text']),
            effect=lambda: store.append_answer(
                owner['subject'], conversation, message, request['answer_sequence'],
                request['round'], request['sequence'], request['text']))
        return ({'schema': 1, 'message': message, 'generation': grant['generation'],
                 'round': request['round'], 'sequence': request['sequence'],
                 'transcript_end': request['sequence'] + 1, 'origin': 'host-observed',
                 'record_digest': digest}
                if stored == request['answer_sequence'] else None)

    def _effect_turn_evidence(self, action, request, grant, bot, opts, store, current):
        # Host-observed guard evidence and ADR 0035 / ADR 0096 turn metadata records.
        # None are model output, so they carry no delivery policy; the turn's reservation still bounds each.
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        if self.delivery_broker is None:
            raise be.ProviderDenied('Trusted content record audit is unavailable.')
        if action == 'alignment':
            value = be.alignment_checked(request['result'])
            op, round_no, sequence = 'conversation.alignment', request['round'], request['round']

            def write():
                return store.record_alignment(owner['subject'], conversation, message, request['round'], value)
        elif action == 'source':
            value = be.source_checked(request['source'])
            op, round_no, sequence = 'conversation.source', 1, request['sequence']

            def write():
                return store.record_source(owner['subject'], conversation, message, request['sequence'], value)
        elif action == 'citations':
            value = be.citations_checked(request['citations'])
            op, round_no, sequence = 'conversation.citations', 1, 0

            def write():
                return (store.claim_citations(owner['subject'], conversation, message, value), 0)[1]
        elif action == 'plugins':
            value = be.plugins_checked(request['plugins'])
            op, round_no, sequence = 'conversation.plugins', 1, 0

            def write():
                return (store.record_plugins(owner['subject'], conversation, message, value), 0)[1]
        else:
            value = be.plugin_loads_checked(request['loads'])
            op, round_no, sequence = 'conversation.plugin-loads', 1, 0

            def write():
                return (store.record_plugin_loads(owner['subject'], conversation, message, value), 0)[1]
        digest = be.hashlib.sha256(be.canonical_bytes(value)).hexdigest()
        return self.delivery_broker.record(
            grant, op, round_no, sequence, digest, ledger=store, effect=write) == sequence

    def _effect_append(self, action, request, grant, bot, opts, store, current):
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        if self.delivery_broker is None:
            raise _be().ProviderDenied('Trusted content delivery admission is unavailable.')
        return self.delivery_broker.append(
            grant, request['sequence'], request['text'],
            ledger=store, recheck=lambda: current() is not None,
            recover=lambda: store.observe_delivery(owner['subject'], conversation, message,
                sequence=request['sequence'], text=request['text']),
            effect=lambda: store.append(
                owner['subject'], conversation, message, request['sequence'], request['text']))

    def _effect_steering_close(self, action, request, grant, bot, opts, store, current):
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        return {'steering': store.close_steering(owner['subject'], conversation, message)}

    def _effect_finish(self, action, request, grant, bot, opts, store, current):
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        if self.delivery_broker is None:
            raise _be().ProviderDenied('Trusted content delivery admission is unavailable.')
        correction = opts['correction']
        return self.delivery_broker.finish(
            grant, request['outcome'], **correction,
            ledger=store, recheck=lambda: current() is not None,
            recover=lambda: store.observe_delivery(owner['subject'], conversation, message,
                outcome=request['outcome'], **correction),
            effect=lambda: (store.finish(
                owner['subject'], conversation, message, request['outcome'],
                clarification=opts['clarification'],
                **({'clarification_questions': opts['clarification_questions']}
                   if opts['clarification_questions'] is not None else {}),
                stopped=opts['stopped'], set_aside=opts['set_aside'],
                **({'restarted': True} if opts['restarted'] else {}),
                **({'working': opts['working']} if opts['working'] else {}),
                **({'failure': opts['failure']} if opts['failure'] else {}),
                **({'context': opts['context_fill']} if opts['context_fill'] is not None else {}),
                **({'context_tokens': opts['context_tokens']} if opts['context_tokens'] is not None else {}),
                **({'acknowledged': opts['acknowledged']} if opts['acknowledged'] else {}),
                **({'steering_seen': opts['steering_seen']} if opts['steering_seen'] is not None else {}),
                **({'work': opts['work']} if opts['work'] is not None else {}),
                **correction), True)[1])

    def _finalize_store_effect(self, action, request, grant, store, result):
        be = _be()
        owner, conversation, message = grant['owner'], grant['conversation'], grant['message']
        # ADR 0178: every broker action is a signal for the company activity view;
        # an agent record gives only its tool's name, never its arguments.
        # ADR 0317: post-finish memory capture runs after finish signaled the run ended.
        if action not in ('agent.memory.take', 'agent.memory.save'):
            self.content.activity_signal(owner, conversation, grant['run'],
                tool=be.tool_name(request.get('record')) if action == 'agent.append' else None,
                finished=action == 'finish')
        if action == 'finish':
            clear_waiting = getattr(self.content, 'clear_waiting', None)
            if callable(clear_waiting):
                clear_waiting(message)
        # The owner (2026-11-17): a step shows as it happens, so a recorded step moves the open page too.
        if (action in ('append', 'agent.append', 'agent.answer', 'finish', 'citations', 'source', 'plugins',
                       'plugin_loads')
                or (action == 'agent.memory.save' and isinstance(result, dict) and result.get('saved'))):
            self.content.changed(owner, conversation)
        if action == 'finish':
            # A room turn is submitted with origin 'room' and a schedule run with 'schedule'
            # (conversation_service), and only they have a room turn or a schedule chain. With no
            # origin kept for this turn, for example after a restart, both are read as before.
            with be._TURN_VALUES_LOCK:
                origin = self.__dict__.get('_turn_origins', {}).get(
                    (owner['subject'], conversation, message), be._ORIGIN_UNKNOWN)
            if origin in (be._ORIGIN_UNKNOWN, 'room'):
                self.publish_room_answer(store, owner, conversation, message)
            if origin in (be._ORIGIN_UNKNOWN, 'schedule'):
                self.publish_relay_answer(store, owner, conversation, message)
        if action not in ('agent.context', 'agent.round'):
            be.canonical_bytes(result)
        return result
