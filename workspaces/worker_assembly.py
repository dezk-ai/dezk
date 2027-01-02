"""Composition of one published model worker from closed configuration.

The launcher script stays a thin entry point: it opens the guest channel, the
audit sink, and the host model gate, then calls `assemble` with those live
objects. Everything that decides *what* runs for a turn lives here, where it can
be unit-tested with fakes and extended by one lane without editing the script.

This module grants no authority. Every input is trusted host configuration or a
trusted live object supplied by the launcher; nothing here reads guest fields.
"""
from .image_features import image_features
from dataclasses import dataclass
import json
import sys
import threading
import time
from uuid import UUID

from .anthropic_model import AnthropicCredentialResolver
from .company_statement import verified_statement
from .service_rpc import rpc
from .errors import ProviderDenied
from .model_broker import ModelBroker
from .model_endpoint import endpoint_checked
from .model_family import Presentation
from .model_endpoint_transport import select_endpoint_profile, select_endpoint_transport
from .model_protocol import DEFAULT_RUN_SECONDS

# ADR 0200: a turn runs on a company-registered endpoint. The scripted
# local-tools fixture names no model; its mode is `scripted`. The worker's
# former `local` mode, its pinned residents and its protocol 1 path are
# removed (ADR 0200 amendment 2026-10-21).
TRANSPORTS = ('endpoint',)
SCRIPTED = 'scripted'

PROTOCOL_VERSIONS = (2,)


@dataclass(frozen=True)
class WorkerMode:
    protocol_version: int
    interactive: bool
    local_tools: bool
    delivery_checkpoint: bool
    # `endpoint`, or `scripted` for the scripted local-tools fixture.
    transport: str
    # The registered endpoint the `endpoint` transport serves this turn
    # (ADR 0076), as the registry answered it; None for the scripted fixture.
    endpoint: dict = None

    def needs_credential(self):
        """Whether this turn's transport sends a round-scoped provider key."""
        return self.endpoint is not None and self.endpoint.get('key') is not None


@dataclass(frozen=True)
class WorkerAssembly:
    mode: WorkerMode
    statement: dict
    profile: object
    transport: object
    broker: ModelBroker


def worker_mode(config):
    """Validate the closed mode flags before any live object is touched."""
    protocol_version = config.get('model_protocol_version')
    if type(protocol_version) is not int or protocol_version not in PROTOCOL_VERSIONS:
        raise ProviderDenied('Unsupported model protocol version.')
    interactive = config.get('interactive', False)
    if type(interactive) is not bool:
        raise ProviderDenied('Invalid interactive model fixture mode.')
    local_tools = config.get('local_tools', False)
    if type(local_tools) is not bool:
        raise ProviderDenied('Invalid local-tools fixture mode.')
    checkpoint = config.get('delivery_checkpoint', False)
    if type(checkpoint) is not bool:
        raise ProviderDenied('Invalid delivery checkpoint mode.')
    if local_tools and checkpoint:
        raise ProviderDenied('Delivery checkpoint conflicts with local-tools fixture mode.')
    if config.get('local_model') is not None:
        raise ProviderDenied('Unsupported model transport.')
    transport = config.get('model_transport')
    endpoint = config.get('model_endpoint')
    if local_tools:
        # The scripted fixture serves its own rounds and names no model.
        if transport is not None or endpoint is not None:
            raise ProviderDenied('The scripted local-tools fixture names no model.')
        return WorkerMode(protocol_version, interactive, local_tools, checkpoint, SCRIPTED)
    if transport not in TRANSPORTS or endpoint is None:
        raise ProviderDenied('Unsupported model transport.')
    endpoint = endpoint_checked(endpoint)
    if checkpoint and not delivery_checkpoint_endpoint(endpoint):
        # The fixture pause proves provider completion by the host model gate,
        # which only a loopback Ollama endpoint takes.
        raise ProviderDenied('The delivery checkpoint needs a loopback Ollama endpoint.')
    return WorkerMode(protocol_version, interactive, local_tools, checkpoint, transport, endpoint)


def delivery_checkpoint_endpoint(endpoint):
    """Whether the delivery fixture may pause this endpoint's answer: a
    loopback `ollama` endpoint, whose rounds hold the host model gate."""
    from .model_endpoint_transport import endpoint_is_loopback
    return endpoint['kind'] == 'ollama' and endpoint_is_loopback(endpoint)


def resolve_statement(config, *, now=None):
    """Prefer the signed published statement; accept the literal only when no envelope exists."""
    if 'company_statement_envelope' in config:
        key = config.get('issuer_public_key')
        if not isinstance(key, str):
            raise ProviderDenied('Issuer public key unavailable for the published statement.')
        try:
            public = bytes.fromhex(key)
        except ValueError as exc:
            raise ProviderDenied('Issuer public key unavailable for the published statement.') from exc
        return verified_statement(public, config['company_statement_envelope'],
                                  tenant=config['binding']['owner']['tenant'], now=now)
    statement = config.get('company_statement')
    if not isinstance(statement, dict):
        raise ProviderDenied('Company statement unavailable.')
    return statement


def select_profile(mode, *, scripted=None):
    """The scripted fixture's profile, or the registered endpoint's."""
    if mode.local_tools:
        if scripted is None:
            raise ProviderDenied('Scripted local-tools profile unavailable.')
        return scripted
    profile = select_endpoint_profile(mode.endpoint)
    # docs/editions.md: an extension's observer of model calls marks the profile; the open edition
    # gives none, so its profile is not marked.
    from .model_protocol import call_observer
    observer = call_observer()
    if observer is not None:
        observer.observe_profile(mode, profile)
    return profile


def model_prompt_cache(profile, endpoint):
    """ADR 0289: turn prompt caching on from the model's own setting, which replaced the
    host's tenant list (ADR 0045). Whether the profile then caches is its own rule."""
    if hasattr(profile, 'enable_prompt_cache') and endpoint is not None and endpoint.get('prompt_cache') is True:
        return profile.enable_prompt_cache()
    return False


def turn_run_seconds(turn):
    """ADR 0024 amendment 2026-10-04: the run time of the model one resolved
    turn runs with, from the family presentation of the profile its worker
    builds; the default for a profile without one."""
    mode = WorkerMode(2, False, False, False, turn['transport'], endpoint_checked(turn['endpoint']))
    presentation = getattr(select_profile(mode), 'presentation', None)
    return presentation.run_limit if isinstance(presentation, Presentation) else DEFAULT_RUN_SECONDS


# sock_read_timeout limits the silence of a provider, not the length of a call: each part of an
# answer or of its thinking starts it again. After it, the same call is sent once more, so it stays
# below the shortest run deadline (MIN_RUN_SECONDS) and does not grow with a longer one: a turn
# would otherwise wait for a dead connection until no time is left for the second try.
def select_transport(mode, profile, *, gate, scripted=None, checkpoint=None, sock_read_timeout=270):
    if mode.local_tools:
        if scripted is None:
            raise ProviderDenied('Scripted local-tools transport unavailable.')
        return scripted
    # The registered endpoint's own transport; the host gate only for a
    # loopback Ollama endpoint (the endpoint module decides).
    transport = select_endpoint_transport(mode.endpoint, profile, gate=gate, sock_read_timeout=sock_read_timeout)
    if mode.delivery_checkpoint:
        if not callable(checkpoint):
            raise ProviderDenied('Delivery checkpoint factory unavailable.')
        transport = checkpoint(transport)
    return transport


def configured_model_credential(config, mode, *, resolve=rpc):
    """Build the direct-provider resolver from safe host configuration only."""
    kind = mode.endpoint['kind'] if mode.endpoint is not None else None
    uses_model_credential = kind in ('openai', 'bedrock')
    if config.get('model_credential') is not None and not uses_model_credential:
        raise ProviderDenied('Model credential configured for another transport.')
    if uses_model_credential and config.get('anthropic_credential') is not None:
        raise ProviderDenied('Anthropic credential configured for another transport.')
    value = config.get('model_credential' if uses_model_credential else 'anthropic_credential')
    if not mode.needs_credential():
        if value is not None:
            raise ProviderDenied('Anthropic credential configured for another transport.')
        return None
    fields = {'socket', 'uid', 'api_key_handle', 'provider_workspace', 'key_id', 'key_version'}
    if isinstance(value, dict) and 'registry' in value:
        # ADR 0199: an endpoint resolves exactly the named key version it binds;
        # a registry would answer the provider's default key instead. ADR 0200
        # removed the only route (`anthropic-direct`) that followed a registry.
        raise ProviderDenied('Registered endpoint keys must use their exact reference.')
    if (not isinstance(value, dict) or set(value) != fields
            or not isinstance(value['socket'], str) or not value['socket']
            or type(value['uid']) is not int or value['uid'] < 0
            or not isinstance(value['api_key_handle'], str)
            or not value['api_key_handle'].startswith('custody://')):
        raise ProviderDenied('Anthropic credential configuration unavailable.')
    try:
        handle = str(UUID(value['api_key_handle'][len('custody://'):]))
        tenant = config['binding']['owner']['tenant']
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ProviderDenied('Anthropic credential configuration unavailable.') from None
    value = dict(value)

    def custody_call(request):
        return resolve(value['socket'], request, expected_uid=value['uid'])

    binding_config = {
        'tenant': tenant,
        'handle': handle,
        'provider_workspace': value['provider_workspace'],
        'key_id': value['key_id'],
        'key_version': value['key_version'],
    }
    if kind == 'openai':
        from .openai_model import credential_resolver
        # The endpoint's kind and exact base URL choose the key provider: an
        # OpenAI API endpoint binds the `openai-api` key, any other `openai`
        # endpoint the OpenAI-compatible `openai` key.
        return credential_resolver(mode.endpoint)(binding_config, custody_call)
    if kind == 'bedrock':
        from urllib.parse import urlsplit
        from .aws_sigv4 import parse_bedrock_host, sts_host_for_bedrock_host
        from .bedrock_model import BedrockCredentialResolver
        host = urlsplit(mode.endpoint['base_url']).hostname
        region, _ = parse_bedrock_host(host)
        sts_host = sts_host_for_bedrock_host(host)
        return BedrockCredentialResolver(binding_config, custody_call, region=region, sts_host=sts_host)
    return AnthropicCredentialResolver(binding_config, custody_call)


def model_policy_adapter(wall=time.time):
    """The published-source policy context for model.respond; closed fields only."""
    def adapter(grant, metadata):
        now = wall()
        expires_at = min(grant['expires_at'], grant['run_deadline'])
        revision = grant['permission_revision'] + 1
        revisions = {'published-source': revision}
        return {
            'dispatch': grant['run'],
            'destination': {'provider': 'host-local', 'model': metadata['model']},
            'ceiling': ['model:respond'],
            'required_capability': 'model:respond',
            'restriction_revision': revision,
            'current_restriction_revision': revision,
            'policy_revisions': revisions,
            'current_policy_revisions': revisions,
            'policy_effect': 'allow',
            'evaluated_at': now,
            'expires_at': expires_at,
            'reevaluate_at': expires_at,
        }
    return adapter


# The executor numbers each cited read and names the call; the conversation store
# retains the citation with its read time.
SOURCE_RECORD_FIELDS = ('citation', 'provider', 'operation', 'dispatch')
# A web source may also carry its result's title and snippet (conversations.source_checked).
SOURCE_TEXT_FIELDS = ('title', 'snippet')
SOURCE_LIMIT = 64  # conversations.SOURCE_LIMIT
# ADR 0080: web results may take at most this many of a turn's source numbers,
# so connector reads always keep the rest; a repeated URL takes none.
WEB_SOURCE_CAP = 32


def turn_source_recorders(session, wall):
    """The (connector, web) record_source pair of one turn over one shared
    sequence up to SOURCE_LIMIT. Past the limit, or past the web cap, a read is
    not recorded as a source and stays in the transcript."""
    numbers = iter(range(1, SOURCE_LIMIT + 1))
    web = {'count': 0, 'seen': set()}
    lock = threading.Lock()

    def _record_unlocked(grant, source):
        number = next(numbers, None)
        if number is None:
            return
        entry = {field: source[field] for field in SOURCE_RECORD_FIELDS}
        entry.update((field, source[field]) for field in SOURCE_TEXT_FIELDS if field in source)
        entry['read_at'] = wall()
        session.record_source(grant, number, entry)

    def record(grant, source):
        with lock:
            _record_unlocked(grant, source)

    def record_web(grant, source):
        with lock:
            if source['citation'] in web['seen'] or web['count'] >= WEB_SOURCE_CAP:
                return
            web['seen'].add(source['citation'])
            web['count'] += 1
            _record_unlocked(grant, source)
    return record, record_web


# The first image whose guest bridge accepts the proxy MCP tools Hermes registers.
# hermes-native-mcp-v1 images refuse them and would fail the turn.
NATIVE_MCP_LABEL = 'hermes-proxy-mcp-tools-v1'


def native_mcp_image(revision):
    """ADR 0230: whether the image a generation booted takes a turn's
    `mcp_servers`; an older guest refuses the field, so its turns reach no MCP server
    (slice 5e-4 removed the host MCP tools)."""
    return isinstance(revision, str) and NATIVE_MCP_LABEL in image_features(revision)


WORKSPACE_IMAGES_LABEL = 'workspace-images-v1'


def native_web_provider(config, mode):
    """ADR 0259: the company's search provider of the web tools that the host runs this turn,
    or None. The launcher names it only for a company that offers web search to this member.
    ``guest_web_search`` is ``{'provider', 'socket'}``: the socket is the web search service."""
    value = config.get('guest_web_search')
    if value is None or mode.protocol_version != 2:
        return None
    from .web_search_contract import PROVIDERS
    if (type(value) is not dict or set(value) != {'provider', 'socket'}
            or value['provider'] not in PROVIDERS
            or type(value['socket']) is not str or not value['socket']):
        raise ProviderDenied('Invalid guest web search provider.')
    provider = value['provider']
    # docs/editions.md: an extension may restrict the turn's model (``model.restrict``); a restricted turn gets no
    # host web search. An open tree has no hook, so nothing restricts it; a tree with extensions that lacks its hook
    # refuses the turn (audit 17 P2H-2), it never sends a protected turn's search to the provider.
    from .extensions import required_veto
    if required_veto('model.restrict', config=config) is not None:
        return None
    return provider


def host_web_tools_factory(config, record_web, headers=None):
    """ADR 0259: the factory of one run's host web tools. A provider round trip takes longer
    than a host service's usual answer."""
    socket_path = config['guest_web_search']['socket']

    def factory():
        from .web_search_tools import HostWebTools
        return HostWebTools(lambda request: rpc(socket_path, request, wait=30), record_web, headers)
    return factory


def workspace_images_image(revision):
    """ADR 0238: only an image with the local preparation/copy adapter takes the tool."""
    return isinstance(revision, str) and WORKSPACE_IMAGES_LABEL in image_features(revision)


HOST_LOOP_LABEL = 'hermes-tool-runner-v1'
# ADR 0243: this runner also passes a host call to the host, so a copy tool can stream a file.
RUNNER_HOST_CALLS_LABEL = 'hermes-tool-runner-v2'


def host_loop_image(revision):
    """Whether the booted guest image has the tool runner of ADR 0243."""
    return isinstance(revision, str) and HOST_LOOP_LABEL in image_features(revision)


# ADR 0243 section 5: this runner sends the member's note files once.
RUNNER_NOTES_LABEL = 'hermes-tool-runner-v4'


def runner_notes_image(revision):
    """Whether the booted guest's runner answers ``notes.export``."""
    return isinstance(revision, str) and RUNNER_NOTES_LABEL in image_features(revision)


# ADR 0243 section 6: this runner sends the project_context and skills_list reads.
RUNNER_CONTEXT_LABEL = 'hermes-tool-runner-v5'


def runner_context_image(revision):
    """Whether the booted guest's runner answers ``context.export``."""
    return isinstance(revision, str) and RUNNER_CONTEXT_LABEL in image_features(revision)


# ADR 0300: this runner serves several turns at once and takes each turn's name for the route proxy.
PARALLEL_TURNS_LABEL = 'hermes-parallel-turns-v1'


def parallel_turns_image(revision):
    """Whether the booted guest's runner serves several turns and takes ``turn_name``."""
    return isinstance(revision, str) and PARALLEL_TURNS_LABEL in image_features(revision)


# The computer stores the results of the formulas of an Excel file that file.show sends.
FILE_RESULTS_LABEL = 'file-show-results-v1'


def file_results_image(revision):
    """Whether the booted guest stores the missing formula results of a shown Excel file."""
    return isinstance(revision, str) and FILE_RESULTS_LABEL in image_features(revision)


def runner_host_calls_image(revision):
    """Whether the booted guest's runner passes host calls on."""
    return isinstance(revision, str) and RUNNER_HOST_CALLS_LABEL in image_features(revision)


def tool_kind_settings(broker, config):
    """docs/editions.md: the settings that each tool kind reads from the configuration of this turn and sets on its
    broker (its ``worker_settings``). The open edition has no tool kind, so it sets none."""
    from .extensions import registry
    for kind in registry('tools').entries():
        if 'worker_settings' in kind:
            kind['worker_settings'](broker, config)


def native_mcp_labels(config, mode):
    """The offered MCP labels this turn's guest reaches with its own MCP client (ADR 0230)."""
    labels = config.get('guest_native_mcp')
    if not labels or mode.protocol_version != 2:
        return frozenset()
    from guest.hermes.protocol import MAX_PROXY_MCP_SERVERS, MCP_LABEL
    if (not isinstance(labels, list) or len(labels) > MAX_PROXY_MCP_SERVERS
            or any(not isinstance(label, str) or MCP_LABEL.fullmatch(label) is None for label in labels)):
        raise ProviderDenied('Invalid guest MCP labels.')
    offered = config.get('host_connector_tools') or []
    offered = offered if isinstance(offered, list) else [offered]
    return frozenset(label for label in labels
                     if any(isinstance(entry, dict) and entry.get('provider') == 'mcp' and entry.get('label') == label
                            for entry in offered))


def native_mcp_tool_table(config, mode):
    """ADR 0230: Hermes's names of the offered operations of this turn's
    native MCP labels, each with the declaration the model sees (``native_mcp_tools``)."""
    from .connector_tool_config import native_mcp_tools
    native = native_mcp_labels(config, mode)
    offered = config.get('host_connector_tools') or []
    table = {}
    for entry in offered if isinstance(offered, list) else [offered]:
        if isinstance(entry, dict) and entry.get('provider') == 'mcp' and entry.get('label') in native:
            table.update(native_mcp_tools(entry, config.get('binding'), protocol_version=mode.protocol_version))
    return table


# The connector service gives up first (`HostCalls.WAIT_SECONDS`), so its refusal reaches the turn.
HOST_MCP_WAIT_SECONDS = 120
APPROVAL_SECONDS, APPROVAL_POLL_SECONDS = 240, 2
# A Cancel gives the turn 3 s to end before it stops the computer (CANCEL_IN_PLACE_SECONDS).
WITHDRAW_SECONDS = 2


def host_mcp_call(grant, tool, arguments, *, check, clock=time.monotonic, sleep=time.sleep,
                  sessions=None, sessions_lock=None, unattended=False):
    """ADR 0263: one remote MCP call, by the connector service. The grant names the run.

    A write that waits for the member repeats the same call, as the guest's wrapper does. The
    service sends an approved write at most once. `check` ends the wait when the turn is stopped.
    `unattended` says that no member started the turn, for the alert of a write that waits.
    """
    from .service_rpc import RPC_MAX_RESPONSE_LIMIT, rpc
    request = {'action': 'mcp.call', 'owner': dict(grant['owner']), 'dispatch': grant['run'],
               'label': tool['label'], 'tool': tool['tool'], 'arguments': arguments,
               **({'unattended': True} if unattended else {})}
    key = None
    cached = None
    if sessions is not None:
        key = (grant['owner']['tenant'], grant['owner']['subject'], grant['run'], tool['label'])
        if sessions_lock is not None:
            with sessions_lock:
                cached = sessions.get(key)
        else:
            cached = sessions.get(key)
        if cached is not None:
            request = {**request, 'opened': list(cached)}
    def _evict_cached():
        if key is None or cached is None:
            return
        if sessions_lock is not None:
            with sessions_lock:
                if sessions.get(key) == cached:
                    sessions.pop(key, None)
        elif sessions.get(key) == cached:
            sessions.pop(key, None)

    deadline = clock() + APPROVAL_SECONDS
    while True:
        try:
            answer = rpc(tool['socket'], request, wait=HOST_MCP_WAIT_SECONDS, response_limit=RPC_MAX_RESPONSE_LIMIT)
        except ProviderDenied:
            _evict_cached()
            raise
        opened = answer.get('opened')
        if (key is not None and isinstance(opened, (list, tuple)) and len(opened) == 2
                and (opened[0] is None or isinstance(opened[0], str))
                and isinstance(opened[1], str) and opened[1]):
            value = (opened[0], opened[1])
            if sessions_lock is not None:
                with sessions_lock:
                    sessions[key] = value
            else:
                sessions[key] = value
            cached = value
        elif key is not None and cached is not None:
            _evict_cached()
            cached = None
        if not answer.get('waiting'):
            return answer['result']
        if clock() >= deadline:
            return json.dumps({'error': 'Approval wait ended. Check the approval result before trying again.'})
        sleep(APPROVAL_POLL_SECONDS)
        check()
        request = {**request, 'opened': opened}


def _turn_host_mcp_call():
    """The remote MCP calls of one turn. ``call.end()`` is for the end of the turn, whatever ended it: it withdraws
    each write that can still wait for the member, so that nobody approves a request that no turn sends. A failed
    call alone withdraws nothing, because the turn can repeat it. A later attempt has its own run and repeats no
    call (ADR 0316), so it needs no request of this one."""
    sessions, lock, unanswered = {}, threading.Lock(), {}

    def call(grant, tool, arguments, *, check, clock=time.monotonic, sleep=time.sleep, unattended=False):
        key = None
        if tool.get('read') is not True:
            request = {'action': 'mcp.withdraw', 'owner': dict(grant['owner']), 'dispatch': grant['run'],
                       'label': tool['label'], 'tool': tool['tool'], 'arguments': arguments}
            key = json.dumps(request, sort_keys=True)
            unanswered[key] = tool['socket'], request
        result = host_mcp_call(grant, tool, arguments, check=check, clock=clock, sleep=sleep,
                               sessions=sessions, sessions_lock=lock, unattended=unattended)
        unanswered.pop(key, None)  # It has its answer, or its wait ran out and it expires.
        return result

    def end():
        from .service_rpc import rpc
        deadline = time.monotonic() + WITHDRAW_SECONDS
        while unanswered:
            _, (socket, request) = unanswered.popitem()
            try:
                rpc(socket, request, deadline=deadline)
            except Exception as exc:  # The request then expires on its own.
                print(f'approval-withdrawal: {type(exc).__name__}', file=sys.stderr, flush=True)
    call.end = end
    return call


def schedule_tools(config, *, session, mode):
    """The schedule host tools, only when the launcher enabled them.

    The executor's content effect is the live session's, so a routine is bound
    to this run's grant and nothing in configuration can name another owner.
    ADR 0230 slice 8: a private turn gets Hermes's own `cronjob_manage`
    name on the host schedule store; a room turn (ADR 0133) keeps the
    `schedule.*` tools of its room routines.
    """
    enabled = config.get('host_schedule_tools')
    if enabled is None or enabled is False:
        return None
    if enabled is not True:
        raise ProviderDenied('Invalid schedule tool configuration.')
    if mode.protocol_version != 2:
        raise ProviderDenied('Schedule tools require model protocol version 2.')
    from .routine_problem_tools import RoutineProblemToolExecutor, routine_problem_host_tools
    from .schedule_tools import CronjobToolExecutor, ScheduleToolExecutor, cronjob_host_tools, schedule_host_tools
    problem = routine_problem_host_tools(RoutineProblemToolExecutor(session.content))
    if config.get('room_turn') is None:
        return {**cronjob_host_tools(CronjobToolExecutor(session.content)), **problem}
    return {**schedule_host_tools(ScheduleToolExecutor(session.content)), **problem}


def agent_message_tools(config, *, session, mode):
    """ADR 0260: ``message_agent``. The broker declares it only for a turn with a roster."""
    if mode.protocol_version != 2:
        return None
    from .agent_message_tools import AgentMessageToolExecutor, agent_message_host_tools
    return agent_message_host_tools(AgentMessageToolExecutor(session.content))


def goal_tools(config, *, session, mode):
    """ADR 0316 section 8: the goal tool, where the host runs background jobs. The broker declares its proposal on a
    member's own turn and its report on a goal's run."""
    if mode.protocol_version != 2 or config.get('background_jobs') is not True or config.get('room_turn') is not None:
        return None
    from .goal_tools import GoalToolExecutor, goal_host_tools
    return goal_host_tools(GoalToolExecutor(session.content))


def room_file_tools(config, *, session, mode):
    """ADR 0133, 2026-10-10: the room folder tools, only in a room turn's
    workspace, where the launcher enables them."""
    enabled = config.get('host_room_file_tools', False)
    if enabled is False:
        return None
    if enabled is not True:
        raise ProviderDenied('Invalid room file tool configuration.')
    if mode.protocol_version != 2:
        return None
    from .room_file_tools import RoomFileToolExecutor, RoomSkillToolExecutor, room_file_host_tools, room_skill_host_tools
    # ADR 0292: room.skill.run streams through the room computer with the folder tools.
    return {**room_file_host_tools(RoomFileToolExecutor(session.content)),
            **room_skill_host_tools(RoomSkillToolExecutor(session.content))}


def conversation_history_tools(config, *, session, mode):
    """Expose owner-and-bot-scoped retained history through the content broker."""
    enabled = config.get('host_conversation_history_tools', False)
    if enabled is False:
        return None
    if enabled is not True:
        raise ProviderDenied('Invalid conversation history tool configuration.')
    if mode.protocol_version != 2:
        return None
    from .conversation_history_tools import (ConversationHistoryToolExecutor,
                                             conversation_history_host_tools)
    return conversation_history_host_tools(ConversationHistoryToolExecutor(session.content))


def voice_status_tools(config, *, session, mode):
    """Expose the member's ephemeral browser voice diagnostic snapshot through the content broker."""
    enabled = config.get('host_voice_status_tools', False)
    if enabled is False:
        return None
    if enabled is not True:
        raise ProviderDenied('Invalid voice status tool configuration.')
    if mode.protocol_version != 2:
        return None
    from .voice_tools import VoiceStatusToolExecutor, voice_status_host_tools
    return voice_status_host_tools(VoiceStatusToolExecutor(session.content))


def attachment_tools(config, *, session, mode):
    """ADR 0141: the member's attached files, fetched into the workspace."""
    spool = config.get('attachment_spool')
    if spool is None:
        return None
    if type(spool) is not str or not spool:
        raise ProviderDenied('Invalid attachment spool configuration.')
    if mode.protocol_version != 2:
        return None
    from pathlib import Path
    from .chat_attachments import AttachmentSpool, AttachmentToolExecutor, attachment_host_tools
    return attachment_host_tools(AttachmentToolExecutor(AttachmentSpool(Path(spool)), session.content))


def attachment_images_reader(table):
    """The attachment executor's image reader, when attachments are served."""
    if not table:
        return None
    from .chat_attachments import FETCH_TOOL, AttachmentToolExecutor
    executor = getattr(table[FETCH_TOOL]['execute'], '__self__', None)
    return executor.images if isinstance(executor, AttachmentToolExecutor) else None


def attached_skill_tools(config, *, session, mode):
    """Serve the conversation's attached skills (ADR 0091) through the content broker."""
    enabled = config.get('host_attached_skill_tools', False)
    if enabled is False:
        return None
    if enabled is not True:
        raise ProviderDenied('Invalid attached skill tool configuration.')
    if mode.protocol_version != 2:
        return None
    from .attached_skill_tools import AttachedSkillToolExecutor, attached_skill_host_tools
    return attached_skill_host_tools(AttachedSkillToolExecutor(session.content))


def extension_host_tools(config, *, session, mode):
    """docs/editions.md (amendment of 2026-11-26): the host tools of the tool kinds of a member turn (their ``host_tools``),
    in registry order. A kind gives None when the configuration names none of its tools, and it refuses a
    configuration of its tools that it cannot serve. The open edition registers none, so it adds no tool."""
    from .extensions import registry
    return merge_host_tools(*(kind['host_tools'](config, session=session, mode=mode)
                              for kind in registry('tools').entries()
                              if kind['surface'] == 'agent' and 'host_tools' in kind))


def file_show_tools(config, *, session, mode, profile=None):
    """ADR 0145: a guest-tools bot shows a workspace file in the chat; the
    pinned guest image streams it through the copy frames."""
    enabled = config.get('host_file_show_tools', False)
    images = config.get('host_workspace_image_tools', False)
    if type(images) is not bool:
        raise ProviderDenied('Invalid workspace image tool configuration.')
    if enabled is False:
        return None
    if enabled is not True:
        raise ProviderDenied('Invalid shown file tool configuration.')
    if mode.protocol_version != 2:
        return None
    from .shown_files import FileShowToolExecutor, file_show_host_tools
    tools = file_show_host_tools(FileShowToolExecutor(session.content))
    if images and config.get('room_turn') is None and getattr(profile, 'accepts_tool_images', False) is True:
        from .model_workspace_images import WorkspaceImageExecutor, workspace_image_host_tools
        tools.update(workspace_image_host_tools(WorkspaceImageExecutor()))
    return tools


def desktop_alert_tools(config, *, session, mode):
    enabled = config.get('host_desktop_alert_tools', False)
    if enabled is False:
        return None
    if enabled is not True or mode.protocol_version != 2:
        raise ProviderDenied('Invalid desktop alert tool configuration.')
    from .desktop_alert_tools import DesktopAlertToolExecutor, desktop_alert_host_tools
    return desktop_alert_host_tools(DesktopAlertToolExecutor(session.content))


def egress_tools(config, *, session, mode):
    """ADR 0120: egress.propose and egress.list as reviewed automation through the content broker."""
    enabled = config.get('host_egress_tools', False)
    if enabled is False:
        return None
    if enabled is not True:
        raise ProviderDenied('Invalid egress tool configuration.')
    if mode.protocol_version != 2:
        raise ProviderDenied('Egress tools require model protocol version 2.')
    from .egress_tools import EgressToolExecutor, egress_host_tools
    return egress_host_tools(EgressToolExecutor(session.content))


def bot_instruction_tools(config, *, session, mode):
    """ADR 0052 amendment 2026-10-08: bot.propose_instructions as reviewed automation."""
    enabled = config.get('host_bot_instruction_tools', False)
    if enabled is False:
        return None
    if enabled is not True:
        raise ProviderDenied('Invalid bot tool configuration.')
    if mode.protocol_version != 2:
        raise ProviderDenied('Bot tools require model protocol version 2.')
    from .bot_tools import BotToolExecutor, bot_host_tools
    return bot_host_tools(BotToolExecutor(session.content))


def personal_skill_tools(config, *, session, mode):
    """ADR 0202: personal_skills.draft as reviewed automation; it stores an inactive draft only."""
    enabled = config.get('host_personal_skill_tools', False)
    if enabled is False:
        return None
    if enabled is not True:
        raise ProviderDenied('Invalid personal skill tool configuration.')
    if mode.protocol_version != 2:
        raise ProviderDenied('Personal skill tools require model protocol version 2.')
    from .personal_skill_tools import PersonalSkillToolExecutor, personal_skill_host_tools
    return personal_skill_host_tools(PersonalSkillToolExecutor(session.content))


def app_tools(config, *, session, mode):
    """ADR 0138: app.publish and app.list as reviewed automation through the content broker."""
    enabled = config.get('host_app_tools', False)
    if enabled is False:
        return None
    if enabled is not True:
        raise ProviderDenied('Invalid app tool configuration.')
    if mode.protocol_version != 2:
        raise ProviderDenied('App tools require model protocol version 2.')
    from .app_tools import AppToolExecutor, app_host_tools
    return app_host_tools(AppToolExecutor(session.content))


def merge_host_tools(*tables):
    """One closed table; a name declared twice would let one lane shadow another."""
    merged = {}
    for table in tables:
        if not table:
            continue
        for name, entry in table.items():
            if name in merged:
                raise ProviderDenied('Host tool name declared by two lanes.')
            merged[name] = entry
    return merged or None


def build_broker(mode, *, session, ledger, profile, transport, policy_store=None,
                 policy_adapter=None, host_tools=None, observations=None, credential=None, audit,
                 wall=time.time, timing=None, review_modes=None, context_preload=False, attachment_images=None):
    """Wire the broker; v2-only collaborators are attached only for protocol 2."""
    v2 = mode.protocol_version == 2
    if v2 and (policy_store is None or policy_adapter is None):
        raise ProviderDenied('Model v2 policy store and adapter are required.')
    if not v2 and host_tools:
        raise ProviderDenied('Host tools require model protocol version 2.')
    if mode.needs_credential() and not callable(credential):
        raise ProviderDenied('Anthropic credential resolver unavailable.')
    if not mode.needs_credential() and credential is not None:
        raise ProviderDenied('Unexpected model credential resolver.')
    return ModelBroker(
        authorize=session.authorize, context=session.context,
        credential=credential or (lambda grant, request: None),
        append=session.append, finish_content=session.finish, audit=audit,
        ledger=ledger, profile=profile, transport=transport, wall=wall,
        agent_context=session.agent_context if v2 else None,
        agent_round=getattr(session, 'agent_round', None) if v2 else None,
        close_steering=getattr(session, 'close_steering', None) if v2 else None,
        agent_plugin=getattr(session, 'agent_plugin', None) if v2 else None,
        record_plugins=getattr(session, 'record_plugins', None) if v2 else None,
        record_plugin_loads=getattr(session, 'record_plugin_loads', None) if v2 else None,
        agent_append=session.agent_append if v2 else None,
        agent_answer=session.agent_answer if v2 else None,
        agent_review=session.agent_review if v2 else None,
        action_reviewer=session.action_reviewer if v2 else None,
        advisory_reviewer=getattr(session, 'advisory_reviewer', None) if v2 else None,
        policy_store=policy_store if v2 else None,
        policy_adapter=policy_adapter if v2 else None,
        record_alignment=session.record_alignment,
        observations=observations if v2 else None,
        host_tools=host_tools if v2 else None,
        timing=timing, review_modes=review_modes if v2 else None,
        context_preload=bool(context_preload and v2),
        attachment_images=attachment_images if v2 else None)


def assemble(config, *, session, ledger, audit, gate, policy_store=None, host_tools=None,
             scripted_profile=None, scripted_transport=None, checkpoint=None,
             policy_adapter=None, observations=None, credential=None, wall=time.time, now=None,
             timing=None):
    """Compose one worker from validated configuration and trusted live objects."""
    mode = worker_mode(config)
    # Note: a commercial tree refuses host calls without a provider entry check here, before any effect.
    from .tool_provenance import provider_entry_checks
    provider_entry_checks()
    statement = resolve_statement(config, now=now)
    configured_credential = (configured_model_credential(config, mode)
                             if credential is None or config.get('anthropic_credential') is not None or config.get('model_credential') is not None
                             else None)
    if credential is not None and configured_credential is not None:
        raise ProviderDenied('Conflicting model credential resolvers.')
    credential = credential or configured_credential
    profile = select_profile(mode, scripted=scripted_profile)
    model_prompt_cache(profile, mode.endpoint)
    transport = select_transport(mode, profile, gate=gate, scripted=scripted_transport,
                                 checkpoint=checkpoint)
    # Each lane contributes its own host tools; the broker sees one closed table.
    schedules = schedule_tools(config, session=session, mode=mode)
    room_files = room_file_tools(config, session=session, mode=mode)
    agent_messages = agent_message_tools(config, session=session, mode=mode)
    history = conversation_history_tools(config, session=session, mode=mode)
    voice = voice_status_tools(config, session=session, mode=mode)
    # One source sequence for the turn; web results are capped inside it.
    connector_sources, web_sources = turn_source_recorders(session, wall)
    # ADR 0230: the guest's own web tools reach the company's provider
    # through the route proxy; the host has no web_search tool.
    web_provider = native_web_provider(config, mode)
    skills = attached_skill_tools(config, session=session, mode=mode)
    attached_files = attachment_tools(config, session=session, mode=mode)
    extended = extension_host_tools(config, session=session, mode=mode)
    shown_files = file_show_tools(config, session=session, mode=mode, profile=profile)
    desktop_alerts = desktop_alert_tools(config, session=session, mode=mode)
    egress = egress_tools(config, session=session, mode=mode)
    apps = app_tools(config, session=session, mode=mode)
    instructions = bot_instruction_tools(config, session=session, mode=mode)
    learned = personal_skill_tools(config, session=session, mode=mode)
    assistant = assistant_config(config, mode)
    if assistant is not None:
        # ADR 0209 phase 2: an assistant bot has no browser, connector, MCP, plugin,
        # schedule, alert, device, egress, app, or write tool. It keeps its own
        # conversations and the company-library skills, and its answered tools.
        from .assistant_tools import AnsweredExecutor, assistant_host_tools, SHARED_HOST_TOOLS
        if host_tools:
            raise ProviderDenied('An assistant turn takes no browser tools.')
        executor = AnsweredExecutor(session.content, kind=assistant['kind'], key=assistant['key'])
        skills = {name: entry for name, entry in (skills or {}).items() if name in SHARED_HOST_TOOLS} or None
        tools = merge_host_tools(history, voice, skills, assistant_host_tools(executor, assistant['kind']))
        broker = build_broker(
            mode, session=session, ledger=ledger, profile=profile, transport=transport,
            policy_store=policy_store,
            policy_adapter=policy_adapter or (model_policy_adapter(wall) if mode.protocol_version == 2 else None),
            host_tools=tools, observations=observations, credential=credential, audit=audit, wall=wall,
            timing=timing, review_modes=config.get('review_modes'), context_preload=False,
            attachment_images=None)
        broker.assistant = {'kind': assistant['kind'], 'summary': assistant['summary'], 'executor': executor}
        set_round_settings(broker, config, mode)
        set_turn_usage(broker, config, session)
        # The Admin assistant searches the web through the company's provider; each result
        # marks the conversation as outside content (ADR 0209 section 4).
        from .assistant_contract import ADMIN
        if web_provider is not None and assistant['kind'] == ADMIN:
            from .web_search_contract import assistant_web_tools
            broker.native_web_tools = assistant_web_tools(web_provider)
            broker.host_web_tools_factory = host_web_tools_factory(config, web_sources, broker.request_headers)
        host_loop_settings(broker, config, session)
        return WorkerAssembly(mode, statement, profile, transport, broker)
    # ADR 0266 and docs/editions.md: the host calls of a connector kind; the open edition has none, and it refuses a
    # turn that names one.
    from .connector_manifest import assemble_host_calls
    kind_calls = assemble_host_calls(config, mode)
    # ADR 0296: browser screenshots for a model that reads images in tool results.
    from .model_workspace_images import browser_vision_tools
    vision = browser_vision_tools(host_tools, profile) or None
    tools = merge_host_tools(host_tools, vision, schedules, room_files, agent_messages, history, voice, skills, attached_files,
                             extended, shown_files, desktop_alerts, egress, apps,
                             instructions, learned, goal_tools(config, session=session, mode=mode))
    broker = build_broker(
        mode, session=session, ledger=ledger, profile=profile, transport=transport,
        policy_store=policy_store,
        policy_adapter=policy_adapter or (model_policy_adapter(wall) if mode.protocol_version == 2 else None),
        host_tools=tools, observations=observations, credential=credential, audit=audit, wall=wall,
        timing=timing, review_modes=config.get('review_modes'),
        # ADR 0024 amendment 2026-10-07: a real model's new conversation starts
        # from the workspace context; a scripted profile keeps its own round one.
        context_preload=scripted_profile is None,
        # ADR 0141 amendment 2026-10-09: a vision model sees the message's images.
        attachment_images=attachment_images_reader(attached_files))
    set_round_settings(broker, config, mode)
    set_turn_usage(broker, config, session)
    # The room turn this run answers, or None for a private turn; a room turn never delegates.
    room_turn = config.get('room_turn')
    if room_turn is not None:
        from .conversations import identifier
        identifier(room_turn)
    # ADR 0230: the labels the turn names for the guest's own MCP client.
    broker.native_mcp_labels = tuple(sorted(native_mcp_labels(config, mode)))
    tool_kind_settings(broker, config)
    host_loop_settings(broker, config, session)
    broker.native_mcp_tools = native_mcp_tool_table(config, mode)
    broker.host_mcp_call = _turn_host_mcp_call()
    broker.host_mcp_labels = frozenset(config.get('host_mcp_labels') or ())
    if kind_calls is not None:
        kind_calls(broker, connector_sources)
    # ADR 0230: Hermes's own web tools of the company's provider.
    if web_provider is not None:
        from .web_search_contract import native_web_tools
        broker.native_web_tools = native_web_tools(web_provider)
        broker.host_web_tools_factory = host_web_tools_factory(config, web_sources, broker.request_headers)
    # ADR 0243 section 7: the host runs the children. The launcher names delegation only for a
    # guest-tools bot and a private turn; a room turn never delegates.
    delegation = config.get('guest_delegation', False)
    if type(delegation) is not bool:
        raise ProviderDenied('Invalid guest delegation flag.')
    broker.delegation = delegation and mode.protocol_version == 2 and room_turn is None
    return WorkerAssembly(mode, statement, profile, transport, broker)


# The settings of each round of a turn that a ``round.admit`` hook may give.
ROUND_SETTINGS = frozenset({'round_limits', 'turn_route', 'request_headers'})


def round_settings(config, mode):
    """The settings of each round of the turn (docs/editions.md amendment of 2026-11-26): the terms of each round's
    reservation (``round_limits``, ``workspaces.model_broker.ModelBroker.round_limits``) and the route that admits
    each round (``turn_route``), and further headers for each model and search request of the turn
    (``request_headers``, ``workspaces.provider_headers``). An extension gives them from the turn configuration
    and mode (the ``round.admit`` hooks). A setting that no hook gives has its open value: no terms, no route and
    no header, so the broker admits each round with no class check. A configuration whose stored key names a limit or a routing entry that no hook admits
    refuses (``NotOffered``), and so does an unknown setting.
    The settings come from the turn and the launcher, never from the guest.
    One registry read, with no database query."""
    from .edition import EditionRefused
    from .extensions import NotOffered, required_contribution
    from .provider_headers import headers_checked
    # Audit 17 (P2H-15): a tree with extensions that lacks a round.admit hook refuses; it never drops the fields.
    settings = required_contribution('round.admit', config=config, mode=mode)
    if not isinstance(settings, dict) or not ROUND_SETTINGS.issuperset(settings):
        raise EditionRefused('A round.admit hook gives an unknown setting.')
    # R18-27 (Codex review item 4b): a setting that a hook gives as None counts as not given.
    if (settings.get('round_limits') is None and config.get('spend_caps') is not None
            or settings.get('turn_route') is None and config.get('sovereign') is not None):
        raise NotOffered()
    return {'round_limits': None, 'turn_route': None, **settings,
            'request_headers': headers_checked(settings.get('request_headers'))}


def set_round_settings(broker, config, mode):
    """Set the turn's round settings (:func:`round_settings`) on the broker."""
    for name, value in round_settings(config, mode).items():
        setattr(broker, name, value)
    # Only the OpenAI-compatible transport takes further headers, so another provider never gets them.
    if hasattr(getattr(broker, 'transport', None), 'request_headers'):
        broker.transport.request_headers = broker.request_headers


def set_turn_usage(broker, config, session):
    """docs/editions.md decision 2g: an open worker gives each model call's tokens to the per-turn usage record of
    the content service, with the company's own rates (``company_rates``) that the node published. Another worker
    sets no record; the target of its round records checks its configuration. No database query."""
    if config.get('edition') != 'open':
        return
    from .model_prices import company_rates_checked
    broker.turn_rates = company_rates_checked(config.get('company_rates') or {})
    broker.turn_usage = getattr(session, 'record_turn_usage', None)


def host_loop_settings(broker, config, session):
    """ADR 0243: what the booted image's runner can do, for an agent and an assistant bot alike."""
    broker.host_loop_image = config.get('host_loop_image') is True
    broker.runner_host_calls = config.get('runner_host_calls') is True
    broker.runner_notes = config.get('runner_notes') is True
    broker.runner_context = config.get('runner_context') is True
    broker.turn_name = config.get('parallel_turns_image') is True
    broker.file_results = config.get('file_results_image') is True
    broker.note_session = session if callable(getattr(session, 'note_read', None)) else None
    # ADR 0316 section 3: the host runs background jobs for this workspace only where it set this.
    broker.job_content = (session.content if config.get('background_jobs') is True
                          and callable(getattr(session, 'content', None)) else None)


def assistant_config(config, mode):
    """ADR 0209 phase 2: the turn's assistant entry from the chat host, or None
    for every other bot. The kind comes from the bot record, the summary and
    the run owner's call key from the published model settings; never from the guest."""
    value = config.get('assistant')
    if value is None:
        return None
    from .assistant_contract import AssistantContractError, key_checked, kinds, summary_checked
    try:
        # Every assistant bot turn is interactive: no routine entry (ADR 0209 section 7).
        if not isinstance(value, dict) or set(value) != {'kind', 'key', 'summary'} or value['kind'] not in kinds():
            raise AssistantContractError('invalid')
        key_checked(value['key'])
        summary = summary_checked({value['kind']: value['summary']})[value['kind']]
    except (AssistantContractError, KeyError, TypeError):
        raise ProviderDenied('Invalid assistant configuration.') from None
    if mode.protocol_version != 2:
        raise ProviderDenied('Assistant turns require model protocol version 2.')
    return {'kind': value['kind'], 'key': value['key'], 'summary': summary}
